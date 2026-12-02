// Lyra board, Wave 2 (UI_DESIGN_V2.md, schema v6). Every node is built with createElement /
// createTextNode; no HTML string is ever parsed. Modules loaded first: LyraBrand (head),
// LyraMarkdown, LyraImgPop, LyraStore, LyraAvatar, LyraLifecycle, LyraBoard, LyraWorldMap.
'use strict';

// Owner-only controls share event wiring but never enter a signed-in guest's workspace.
const ownerControls = document.createDocumentFragment();
const $ = (id) => document.getElementById(id) || ownerControls.getElementById(id);
const MOD = {
  md: window.LyraMarkdown || null, pop: window.LyraImgPop || null, store: window.LyraStore || null,
  av: window.LyraAvatar || null, life: window.LyraLifecycle || null, brand: window.LyraBrand || null,
  map: window.LyraWorldMap || null, rx: window.LyraReactions || null,
};
const B = window.LyraBoard;          // pure board rules (board.js)
const ownerStore = MOD.store ? MOD.store.create() : null;
let store = ownerStore;
const mqDesktop = window.matchMedia('(min-width: 960px)');
const mqWide = window.matchMedia('(min-width: 1200px)');
const mqDark = window.matchMedia('(prefers-color-scheme: dark)');
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
const TASK_STATES = [['open', 'Open'], ['in_progress', 'In progress'], ['in_review', 'In review'],
  ['blocked', 'Blocked'], ['done', 'Done'], ['cancelled', 'Cancelled']];
const PROJECT_STATES = [['active', 'Active'], ['paused', 'Paused'], ['completed', 'Completed'], ['archived', 'Archived']];
const PRIORITIES = [[0, 'Low'], [1, 'Normal'], [2, 'High'], [3, 'Urgent']];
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
  offline: { label: 'offline', cls: '', rank: 7 },
};

// Stage 4B control plane: how an agent can be woken (agent_controls.wake_kind).
const WAKE_KINDS = { none: 'None', claim_wait: 'Claim wait', tmux: 'tmux', desktop_thread: 'Desktop thread',
  command: 'Command', webhook: 'Webhook' };
const SERVER_STATUS_LABEL = { active: 'Active', maintenance: 'Maintenance', offline: 'Offline', retired: 'Retired' };
const SERVER_KIND_LABEL = { server: 'Server', pc: 'PC', bastion: 'Bastion', proxy: 'Proxy' };

const S = {
  role: null, me: null, board: null, convs: [], conv: null, msgs: [], msgsConvId: null, replyTo: null, view: null,
  es: null, lastEventId: null,
  conn: { up: false, attempt: 0, timer: null, tick: null, retryAt: 0, wasDown: false, lastBeat: 0 },
  sending: false, staged: [], navigation: 0, optimistic: [], readInFlight: {}, composeMode: 'queue', composeModes: ['queue'],
  cache: new Map(),
  memoryCollapsed: new Map(),
  modelDraft: {}, modelNote: {}, modelBusy: {},
  pending: { board: false, convs: false, conv: false, timer: null }, receiptNodes: new Map(),
  qs: { items: [], all: [], sel: 0 }, needs: [], needsKeys: null, needsKey: null, failed: new Map(), notifyConvs: new Map(),
  noticeWatermarks: new Map(), noticeEpoch: 0, noticeSeeded: false, noticeDrain: Promise.resolve(),
  questions: [], questionKeys: null, questionsExpanded: false, currentQuestionKey: null,
  questionFetch: { seq: 0, committed: 0, timer: null, pendingOpens: new Set() },
  questionMessages: new Map(), questionNotices: new Map(),
  audio: null, menuHost: null, seenEventId: null, session: new AbortController(), pendingUploads: new Map(),
  resync: { pending: false, inflight: false, again: false, attempt: 0, timer: null, latest: null, dirty: null },
  // Snapshot versions: a read takes a number when it starts and commits only if no newer read of
  // the same resource has committed, so a late, older response can never overwrite newer state.
  snap: { board: { started: 0, committed: 0 }, convs: { started: 0, committed: 0 }, msgs: { started: 0, committed: 0 } },
  // Question cards: per "messageId:blockIndex", the owner's answers and submit state survive re-renders.
  qcards: new Map(),
  // @mention autocomplete in group chats.
  mention: { open: false, items: [], sel: 0, q: null },
  groupPage: 1,
  // Senate Servers tab (GET /api/v1/servers; hidden on 403).
  servers: { list: [], loaded: false, forbidden: false, seq: 0, text: '', status: 'all', selectedId: null, hoverId: null,
    error: '', timer: null },
  // Stage 4F: the open thread holds one contiguous window of its history (see freshWindow).
  win: null,
  // The message (and optional question card) a jump landed on: highlighted briefly, even across a re-render.
  jump: { id: null, cardIndex: null, at: 0, seq: 0 },
  // In-thread search ("Search chat").
  ts: { open: false, q: '', results: [], sel: 0, seq: 0, timer: null, loading: false, error: '', shown: false, abort: null },
  // Stage 5E reactions, per message id: writes (Map emoji -> { desired, sent, settled }: one request in
  // flight per emoji, coalesced), a sequence per single-message re-read so only the newest commits, the
  // newest re-read's list (latest: { at, reactions }, so an older transcript read never undoes it), and
  // the message whose actions a tap opened.
  // shown: per message, the start and list of the newest read already shown (single-message or transcript);
  // inflight: start times of reads still out (Map start -> count), so no record they need is pruned;
  // keepMs: how long records are kept otherwise (tests shorten it).
  rx: { writes: new Map(), probe: new Map(), shown: new Map(), inflight: new Map(), keepMs: 120000, tapped: null },
  msgMenu: null,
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
  if (MOD.md) return MOD.md.render(text, opts || {});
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

function avatar(p, size, opts) {
  const square = !!(opts && opts.shape === 'square');
  const el = MOD.av ? MOD.av.el(p, size, opts || {})
    : h('span', { class: 'avatar avatar-' + (size || 'md') + (square ? ' is-square' : ''),
      'aria-hidden': 'true' }, (p && (p.display_name || p.handle) || '?').slice(0, 1).toUpperCase());
  return square ? el : tagAgentAvatar(el, p);
}

// LyraAvatar.stack() draws the first two people in order; tag each, so either one opens its own agent menu.
function avatarStack(people, size) {
  const wrap = MOD.av.stack(people, size);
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

// Presence dot for an agent: detached (hollow amber) is never shown as online or offline.
function presenceDot(a) {
  if (!a || (a.status && a.status !== 'admitted')) return null;
  const p = a.presence || {};
  if (p.effective_status === 'detached') return 'detached';
  return p.online ? 'on' : 'off';
}

// --- toasts: short confirmations and errors that float above everything else -------------
document.addEventListener('lyra-select-option-removed', () => toast('The selected option is no longer available.'));
function toast(text, kind, action) {
  const box = $('toasts');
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
  const signals = [S.session.signal];
  if (extra.signal) signals.push(extra.signal);
  if (extra.timeoutMs) {
    const ac = new AbortController();
    signals.push(ac.signal);
    timer = setTimeout(() => ac.abort(), extra.timeoutMs);
  }
  opts.signal = signals.length === 1 ? signals[0] : anySignal(signals);
  let res;
  try { res = await fetch(path, opts); } finally { clearTimeout(timer); }
  let data = {};
  try { data = await res.json(); } catch (_e) { data = {}; }
  if (res.status === 401 && !path.startsWith('/api/v1/auth/')) showLogin(isGuest());
  if (!res.ok) {
    const err = new Error(data.message || data.error || `HTTP ${res.status}`);
    err.status = res.status; err.data = data;
    throw err;
  }
  return data;
}

function isGuest() { return S.role === 'guest'; }

let previousPrincipal = null;
function showLogin(ended = false) {
  const guest = isGuest();
  if (S.me) previousPrincipal = S.me.principal_id;
  if (guest) history.replaceState(null, '', '/guest');
  for (const d of document.querySelectorAll('dialog[open]')) d.close();
  S.role = null; S.me = null; delete document.body.dataset.role;
  S.lastEventId = S.seenEventId = null; S.board = S.conv = S.msgsConvId = S.replyTo = null;
  S.msgs = []; S.convs = []; S.staged = []; S.optimistic = []; S.needs = []; S.needsKeys = null; S.needsKey = null;
  S.questions = []; S.questionKeys = null; S.questionsExpanded = false; S.currentQuestionKey = null;
  closeResolvedQuestionNotices(new Set());
  S.navigation++; S.win = freshWindow(S.win.gen + 1); S.qcards.clear(); resetNoticeStream(); S.noticeWatermarks.clear();
  for (const id of ['messages','conv-list','projects','roster-groups','conv-header','guest-identity']) clear($(id));
  renderTaskStrip(null);
  $('compose-body').value = '';
  // Drafts and view state stay in localStorage, so the same thread returns after sign-in.
  // The ended session's work stops: no resync retries, no requests still in flight.
  stopEvents();
  closeNotifyMenu(false);
  if (document.getElementById('guest-admin-content')) window.LyraGuestAdmin.clear();
  favorites.reset();
  clearProjectMemory();
  S.cache.clear();                            // transcripts never outlive the session
  S.rx.writes.clear(); S.rx.probe.clear(); S.rx.shown.clear(); S.rx.inflight.clear(); S.rx.tapped = null;
  const r = S.resync;
  clearTimeout(r.timer);
  r.pending = false; r.inflight = false; r.again = false; r.attempt = 0; r.initial = false; r.dirty = null;
  clearTimeout(S.pending.timer);
  S.pending.board = S.pending.convs = S.pending.conv = false;
  S.session.abort();
  S.session = new AbortController();
  if ($('avatar-dialog').open) $('avatar-dialog').close();
  AV.session += 1;
  AV.target = AV.draft = null;
  endTaskHistory();                           // never left open over the sign-in card (it sits in the top layer)
  $('main').hidden = true;
  $('login').hidden = false;
  showLoginState(loginFromUrl(), true);
  if (guest && ended) {
    $('login-error').textContent = 'Your guest access ended. Ask the owner for a new invite code.';
    $('login-error').hidden = false;
  }
}

function renderIdentityChip() {
  const chip = $('guest-identity');
  const face = viewer();
  const hint = face.display_name + ', ' + face.kind + '. Change your avatar.';
  chip.hidden = false;
  chip.disabled = !S.board;
  chip.setAttribute('aria-label', hint);
  chip.dataset.tip = hint;
  chip.replaceChildren(avatar(face, 'sm'), h('span', {class: 'me-name', text: face.display_name}));
}
$('guest-identity').addEventListener('click', () => startAvatarDialog('self', viewer()));

async function boot() {
  try {
    const r = await api('GET', '/api/v1/auth/me');
    S.me = r.user;
    S.role = S.me.role === 'guest' ? 'guest' : 'owner';
    document.body.dataset.role = S.role;
    store = isGuest() && MOD.store ? MOD.store.create(null, { namespace: 'guest-' + S.me.principal_id }) : ownerStore;
    $('qs-input').placeholder = isGuest() ? 'Jump to a chat, section or message…' : 'Jump to an agent, chat, section or message…';
    $('qs-input').setAttribute('aria-label', isGuest() ? 'Search conversations, sections and messages' : 'Search agents, conversations, sections and messages');
    renderIdentityChip();
    if (isGuest()) {
      const selectors = ['.tab-agents', '#tab-questions', '.tab[data-tab=senate]', '.tab[data-tab=guests]', '#pane-agents',
        '#pane-senate', '#pane-guests', '#sidebar-toggle', '#notifyToggle', '#notify-menu', '#notify-status', '#conv-menu', '#agent-menu',
        '#host-menu', '#compose-mode', '#compose-mode-static'];
      for (const node of document.querySelectorAll(selectors.join(','))) ownerControls.append(node);
    }
  } catch (_e) { showLogin(); return; }
  $('login').hidden = true;
  $('main').hidden = false;
  try {
    await refreshAll(true);
    if (currentTab() === 'guests') window.LyraGuestAdmin.open(api, S.board.projects);
  } catch (e) {
    if (e.status === 401 || e.name === 'AbortError') return;      // the sign-in card is showing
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
  document.body.append(ta);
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
    if (previousPrincipal != null && previousPrincipal !== result.user.principal_id) location.reload();
    else await boot();
  } catch (e) {
    if (seq !== loginAttempt) return;
    const code = e.data && e.data.error;
    const messages = { bad_credentials: 'Username or password is incorrect.',
      invalid_code: state === 'reset' ? 'That reset code has expired or was already used. Ask the owner for a new code.'
        : 'That code has expired or was already used. Ask the owner for a new invite.' };
    $('login-error').textContent = messages[code] || e.message;
    $('login-error').hidden = false;
    $('login-pass').value = '';
    $(code === 'invalid_code' ? 'login-code' : code === 'bad_username' ? 'login-user' : 'login-pass').focus();
  } finally { if (seq === loginAttempt) $('login-submit').disabled = false; }
});

$('logout').addEventListener('click', async () => {
  try { await api('POST', '/api/v1/auth/logout', {}); } catch (_e) { /* ignore */ }
  showLogin();
});

// =============================================================================
// View state, theme, tabs and sidebar
// =============================================================================

function viewCtx() {
  const b = S.board || {};
  return {
    desktop: mqDesktop.matches,
    convIds: S.board ? S.convs.map((c) => c.id) : null,
    agentIds: S.board ? (b.agents || []).map((a) => a.id) : null,
    machineIds: S.board ? (b.hosts || []).map((x) => x.host).concat(['__unknown__']) : null,
    providerIds: null,
    poolIds: S.board ? (b.pools || []).map((p) => p.id) : null,
    projectIds: S.board ? (b.projects || []).map((p) => p.id) : null,
  };
}

function loadView() {
  S.view = store ? store.view.load(viewCtx()) : {
    activeTab: 'chats', agentGroupMode: 'machine', expandedAgentIds: [], expandedMachineIds: [],
    expandedProviderIds: [], expandedPoolIds: [], selectedConvId: null, pendingAgentId: null,
    activeProjectId: null, projectStatusFilter: 'all', taskStatusFilter: 'all', mobileChatView: 'list',
    projectView: 'list', theme: null, sidebarCollapsed: false, sidebarWidth: SIDEBAR.initial, notify: false,
    quotaAlertDismissed: [], quotaAlertReportTimes: {}, mutedAgentIds: [], groupMentionsOnly: true, groupNotificationOverrides: {} };
}

function saveView() {
  if (!store || !S.view) return;
  const { groupMentionsOnly, groupNotificationOverrides, quotaAlertDismissed, quotaAlertReportTimes, ...changes } = S.view;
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
  if (S.board) renderRoleBadges();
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

function setTab(tab) {
  if (isGuest() && !['chats','projects'].includes(tab)) return;
  S.view.activeTab = tab;
  saveView();
  renderTabs();
  if (tab === 'guests') window.LyraGuestAdmin.open(api, S.board?.projects || []);
  if (tab === 'chats') {
    maybeMarkRead();
    autoGrow();                                    // the pane is visible again: measure the draft
    requestAnimationFrame(() => autoGrow());
  }
}

function renderTabs() {
  const tab = currentTab();
  document.querySelectorAll('.tab').forEach((b) => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('active', on);
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  syncChatsTabPopup();
  document.querySelectorAll('.pane').forEach((p) => p.classList.toggle('active', p.dataset.pane === tab));
  $('pane-chats').querySelector('.chats').dataset.view = S.view.mobileChatView === 'thread' && S.conv ? 'thread' : 'list';
  $('projects').dataset.view = S.view.projectView === 'detail' && activeProject() ? 'detail' : 'list';
  syncProjectMemory();
}

// Task #26: a click (or tap, or Enter) on the Chats tab while already on Chats opens the Unread quick list;
// from another tab it still just switches to Chats.
document.querySelectorAll('.tab').forEach((b) => b.addEventListener('click', () => {
  if (b.dataset.tab === 'chats' && currentTab() === 'chats') {
    if (S.unreadMenu) closeUnreadMenu(true);
    else openUnreadMenu({ back: b });
    return;
  }
  setTab(b.dataset.tab);
}));
mqDesktop.addEventListener('change', () => { renderTabs(); autoGrow(); });
mqWide.addEventListener('change', () => { renderTabs(); maybeMarkRead(); });

// --- collapsible and resizable sidebar ---------------------------------------

// The sidebar never takes more than 42% of the window (CSS clamps with min(var, 42vw) as well).
function sidebarMax() { return Math.max(SIDEBAR.min, Math.min(SIDEBAR.max, Math.floor(window.innerWidth * 0.42))); }

function applySidebar() {
  const collapsed = isGuest() || !!S.view.sidebarCollapsed;
  $('layout').classList.toggle('sidebar-collapsed', collapsed);
  document.documentElement.style.setProperty('--sidebar-w', S.view.sidebarWidth + 'px');
  const t = $('sidebar-toggle');
  t.setAttribute('aria-expanded', String(!collapsed));
  t.dataset.tip = collapsed ? 'Show agents sidebar (H)' : 'Hide agents sidebar (H)';
  const r = $('sidebar-resizer');
  r.setAttribute('aria-valuemax', String(sidebarMax()));
  r.setAttribute('aria-valuenow', String(Math.min(S.view.sidebarWidth, sidebarMax())));
}

function toggleSidebar() {
  if (isGuest()) return;
  if (!mqDesktop.matches) { setTab(currentTab() === 'agents' ? 'chats' : 'agents'); return; }
  const collapsing = !S.view.sidebarCollapsed;
  if (collapsing && $('pane-agents').contains(document.activeElement)) $('sidebar-toggle').focus();
  S.view.sidebarCollapsed = collapsing;
  saveView();
  applySidebar();
}

function setSidebarWidth(w, persist) {
  S.view.sidebarWidth = Math.max(SIDEBAR.min, Math.min(sidebarMax(), Math.round(w)));
  applySidebar();
  if (persist) saveView();
}

window.addEventListener('resize', () => { if (S.view) applySidebar(); });

$('sidebar-toggle').addEventListener('click', toggleSidebar);
(function wireResizer() {
  const r = $('sidebar-resizer');
  let startX = 0; let startW = 0;
  const move = (ev) => setSidebarWidth(startW + (ev.clientX - startX), false);
  const up = (ev) => {
    r.releasePointerCapture(ev.pointerId);
    r.classList.remove('is-dragging');
    document.body.classList.remove('is-resizing');
    r.removeEventListener('pointermove', move);
    r.removeEventListener('pointerup', up);
    r.removeEventListener('pointercancel', up);
    saveView();
  };
  r.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    startX = ev.clientX;
    startW = $('pane-agents').getBoundingClientRect().width;
    r.setPointerCapture(ev.pointerId);
    r.classList.add('is-dragging');
    document.body.classList.add('is-resizing');
    r.addEventListener('pointermove', move);
    r.addEventListener('pointerup', up);
    r.addEventListener('pointercancel', up);
  });
  r.addEventListener('dblclick', () => setSidebarWidth(SIDEBAR.initial, true));
  r.addEventListener('keydown', (ev) => {
    const step = ev.shiftKey ? 48 : 16;
    const keys = { ArrowLeft: -step, ArrowRight: step };
    if (keys[ev.key]) { ev.preventDefault(); setSidebarWidth(S.view.sidebarWidth + keys[ev.key], true); }
    else if (ev.key === 'Home') { ev.preventDefault(); setSidebarWidth(SIDEBAR.min, true); }
    else if (ev.key === 'End') { ev.preventDefault(); setSidebarWidth(sidebarMax(), true); }
  });
})();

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
  if (updateBaseline || S.questionKeys == null) S.questionKeys = nextKeys;
  if (S.currentQuestionKey && !nextKeys.has(S.currentQuestionKey)) S.currentQuestionKey = null;
  syncConvOpenQuestions();
  return true;
}

async function loadBoard(passive = false) {
  const v = S.snap.board;
  const seq = ++v.started;
  const questionSeq = ++S.questionFetch.seq;
  const dismissedBeforeRead = !isGuest() && quotaPreferences();
  const board = await api('GET', passiveRead('/api/v1/board', passive));
  if (seq <= v.committed) return false;
  v.committed = seq;
  S.board = board;
  renderIdentityChip();
  if (Array.isArray(board.questions_open)) {
    if (!commitQuestions(questionSeq, board.questions_open, S.resync.pending)) board.questions_open = S.questions;
  }
  if (dismissedBeforeRead) reconcileQuotaDismissals(board, dismissedBeforeRead);
  favorites.snapshot(board.favorites);
  if (MOD.av && MOD.av.setRoleBadges) MOD.av.setRoleBadges(board.role_badges);
  renderMembers();
  if (S.lastEventId == null && board.last_event_id != null) S.lastEventId = String(board.last_event_id);
  return true;
}

async function loadConvs(passive = false) {
  const v = S.snap.convs;
  const seq = ++v.started;
  const r = await api('GET', passiveRead('/api/v1/conversations', passive));
  if (seq <= v.committed) return false;
  v.committed = seq;
  S.convs = r.conversations || [];
  renderMembers();
  if (S.questionKeys != null) syncConvOpenQuestions();
  if (isGuest()) {
    const allowed = new Set(S.convs.map(c => c.id));
    for (const id of S.cache.keys()) if (!allowed.has(id)) S.cache.delete(id);
    if (S.conv && !allowed.has(S.conv.id)) closeUnsharedChat();
  }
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
    if (!committed) S.questionKeys = new Set(S.questions.map(B.questionKey));
  }
  if (!committed) return false;
  if (!o.quiet) {
    if (!isGuest()) { renderNeeds(); renderTitle(); }
    renderConvList();
    if ($('fav-dialog').open) favorites.paint();
  }
  return true;
}

function scheduleQuestions(event) {
  const r = S.resync;
  if (r.pending) {
    const d = r.dirty || (r.dirty = { board: false, convs: false, conv: false, questions: false });
    d.questions = true;
    return;
  }
  const pending = S.questionFetch.pendingOpens;
  if (event && Number.isSafeInteger(event.message_id) && Number.isSafeInteger(event.card_index)) {
    const key = B.questionKey(event);
    if (event.op === 'closed') pending.delete(key);
    if (event.op === 'open' && S.questionKeys && !S.questionKeys.has(key)) pending.add(key);
  }
  clearTimeout(S.questionFetch.timer);
  S.questionFetch.timer = setTimeout(() => {
    loadQuestions({ openKeys: Array.from(pending), epoch: S.noticeEpoch, passive: true }).catch(() => {});
  }, 250);
}

async function refreshAll(initial) {
  // Board first: its last_event_id is the SSE cursor, so everything after it replays on connect.
  // Conversations are read after that cursor, never before it, so no message can slip between them.
  const epoch = S.noticeEpoch;
  await loadBoard(!initial);
  await loadConvs(!initial);
  const cutoff = S.convs.map(c => [c.id, c.last?.id || 0]);
  if (!initial) await loadQuestions({ passive: true, quiet: true });
  if (initial || !S.view) {
    loadView();
    if (isGuest() && initial) {
      S.view.activeTab = 'chats'; S.view.mobileChatView = 'list'; S.view.selectedConvId = S.view.pendingAgentId = null;
    }
    if (isGuest()) { S.view.groupMentionsOnly = false; S.view.groupNotificationOverrides = {}; }
    applyTheme(); applySidebar(); renderNotifyToggle();
  }
  renderTabs();
  renderAgents();
  renderConvList();
  renderProjects();
  renderSenate();
  renderTitle();
  loadServers().catch(() => {});          // the Servers tab; never blocks or fails the board load
  if (initial) {
    if (S.view.selectedConvId != null) await openConv(S.view.selectedConvId, { restore: true, propagate: true });
    else if (S.view.pendingAgentId != null) {
      const a = agentById(S.view.pendingAgentId);
      if (a) openWith(a, { restore: true }); else renderThread();
    } else {
      renderThread();
      if (isGuest()) {
        const list = $('conv-list');
        list.tabIndex = -1;
        (list.querySelector('.conv-group-toggle') || list).focus({preventScroll: true});
      }
    }
  } else if (S.conv && S.conv.id) {
    await reloadConv({ propagate: true, passive: true });      // a failed transcript reload fails the resync too
  } else {
    renderThread();
  }
  // After a reconnect or reset, lines may have been added while no event could arrive: re-read an open
  // timeline too (only its list is redrawn; the draft, kind, focus and caret stay).
  if (!initial && TH.taskId != null && $('task-history-dialog').open) loadTaskHistory(true);
  if (!S.noticeSeeded && S.noticeEpoch === epoch) {
    for (const [id, last] of cutoff) S.noticeWatermarks.set(id, Math.max(last, S.noticeWatermarks.get(id) || 0));
    S.noticeSeeded = true;
  }
}

function schedule(flags) {
  const p = S.pending;
  p.board = p.board || !!flags.board;
  p.convs = p.convs || !!flags.convs;
  p.conv = p.conv || !!flags.conv;
  clearTimeout(p.timer);
  p.timer = setTimeout(runRefresh, 200);
}

async function runRefresh() {
  const p = S.pending;
  const want = { board: p.board, convs: p.convs, conv: p.conv };
  p.board = p.convs = p.conv = false;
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
  const key = (c) => JSON.stringify([(c.members || []).map((m) => [m.id, m.handle, m.display_name, m.kind]), c.title || null]);
  const before = key(S.conv);
  if (meta.members) S.conv.members = meta.members;
  if (meta.title) S.conv.title = meta.title;
  return key(S.conv) !== before;
}

function projectFacesKey() {
  return JSON.stringify(((S.board && S.board.projects) || []).map((p) => [p.id, p.name, p.avatar || null]));
}

async function refreshWanted(want, propagate) {
  const faces = projectFacesKey();
  const previousQuestions = S.questions;
  const [gotBoard, gotConvs, gotQuestions] = await Promise.all([
    want.board ? loadBoard(true) : false,
    want.convs ? loadConvs(true) : false,
    want.questions ? loadQuestions({ passive: true, quiet: true }) : false,
  ]);
  if (gotBoard || gotConvs || gotQuestions) syncConvOpenQuestions();
  if (gotBoard || gotConvs) renderProjects();
  if (gotBoard) { renderSenate(); paintProjectAvatarRow(); }
  // A board-only refresh can change project faces or the question badges on chat rows and favorites.
  const questionsChanged = gotBoard && (previousQuestions.length !== S.questions.length ||
    previousQuestions.some((q, i) => B.questionKey(q) !== B.questionKey(S.questions[i])));
  if (gotConvs || gotQuestions || questionsChanged || (gotBoard && projectFacesKey() !== faces)) renderConvList();
  if (want.convs && !S.resync.pending) await notifyNewMessages();
  if (gotBoard || gotConvs) applyPrincipals();
  if (gotConvs && syncOpenConv()) {
    renderThreadHeader();
    renderComposer();
    if (S.mention.open) updateMention();
  }
  if (S.board && (gotBoard || gotConvs || gotQuestions)) renderAgents();
  if (gotBoard || gotConvs || gotQuestions) renderTitle();
  if ((gotQuestions || questionsChanged) && $('fav-dialog').open) favorites.paint();
  if ((want.conv || want.board) && S.conv && S.conv.id) await reloadConv({ propagate, passive: true });
  else if (gotBoard && S.conv) { renderThreadHeader(); renderComposer(); }
}

// SSE invalidations: during a resync they are kept and applied before the board is declared current.
function invalidate(flags) {
  const r = S.resync;
  if (r.pending) {
    const d = r.dirty || (r.dirty = { board: false, convs: false, conv: false, questions: false });
    d.board = d.board || !!flags.board;
    d.convs = d.convs || !!flags.convs;
    d.conv = d.conv || !!flags.conv;
    d.questions = d.questions || !!flags.questions;
    return;
  }
  schedule(flags);
}

// --- SSE: cursor seeded from /board, reset reloads, tick watchdog, reconnect banner --------

const EVENT_TYPES = ['favorite', 'presence', 'principal', 'guest_scope', 'invite', 'pool', 'host', 'project', 'message', 'message_state',
  'message_progress', 'reaction', 'question', 'conversation', 'server', 'role_policy', 'role_badge', 'memory', 'memory_read', 'reset', 'tick'];

function stopEvents() {
  if (S.es) { S.es.close(); S.es = null; }
  clearTimeout(S.conn.timer);
  clearInterval(S.conn.tick);
}

function connectEvents() {
  stopEvents();
  const url = '/api/v1/events' + (S.lastEventId ? '?last=' + encodeURIComponent(S.lastEventId) : '');
  const es = new EventSource(passiveRead(url));
  S.es = es;
  S.conn.lastBeat = Date.now();
  es.onopen = () => {
    const recovered = S.conn.wasDown;
    S.conn.attempt = 0;
    S.conn.wasDown = false;
    S.conn.lastBeat = Date.now();
    setConn(true);
    if (recovered) {
      if (!S.resync.pending) showBanner('Back online. Refreshing…', true);
      startResync(null);
    } else if (!S.resync.pending) {
      $('conn-banner').hidden = true;        // never hides a pending resync's error banner
    }
  };
  es.onerror = () => dropConnection(es);      // also covers failures before the stream ever opened
  if (isGuest()) {
    es.addEventListener('signed-out', () => { if (es === S.es) showLogin(true); });
    es.addEventListener('workspace', () => { if (es === S.es) { invalidate({board:true, convs:true, conv:true}); scheduleQuestions(); } });
    es.addEventListener('task_history', ev => { if (es === S.es) onEvent('project', ev); });
  }
  for (const t of EVENT_TYPES) es.addEventListener(t, (ev) => { if (es === S.es) onEvent(t, ev); });
}

function dropConnection(es) {
  if (es) es.close();
  if (!es || S.es === es) S.es = null;
  resetNoticeStream();
  S.conn.wasDown = true;
  setConn(false);
  planReconnect();          // the banner shows now and the retry is scheduled no matter what follows
  // A bounded session check runs alongside: a 401 shows the sign-in card (api() handles it and
  // stops the retries); a stalled or failed check is simply abandoned.
  api('GET', passiveRead('/api/v1/auth/me'), undefined, {}, { timeoutMs: 5000 }).catch(e => {
    if (e.status === 401 && isGuest()) showLogin(true);
  });
}

// Reload the board after a reset or a reconnect. The cursor only moves once the reload worked;
// failures retry with backoff behind the banner.
async function startResync(latest, opts) {
  const r = S.resync;
  const o = opts || {};
  if (latest != null) r.latest = String(latest);
  if (o.initial) r.initial = true;          // the first snapshot never loaded: restore the view on success
  r.pending = true;
  S.cache.clear();                          // events may have been missed: no cached tail is trusted
  invalidateProjectMemory();
  setConn(S.conn.up);
  if (o.failedOnce) { retryResync(); return; }
  if (r.inflight) { r.again = true; return; }
  clearTimeout(r.timer);
  r.inflight = true;
  const session = S.session;
  try {
    r.dirty = null;                         // the full reload below covers everything seen so far
    await refreshAll(r.initial);
    if (session !== S.session) return;      // signed out meanwhile
    r.initial = false;                      // the view is restored; later loops are plain reloads
    // Events that arrived during the reload: apply them (and any that arrive meanwhile) before the
    // board counts as current. Only then does the cursor move and the badge read "live".
    while (r.dirty && !r.again) {
      const flags = Object.assign({}, r.dirty);
      r.dirty = null;
      if (S.conv && S.conv.id != null) flags.conv = true;
      await refreshWanted(flags, true);
      if (session !== S.session) return;
    }
    r.inflight = false;
    if (r.again) { r.again = false; startResync(null); return; }
    r.pending = false;
    if (S.conn.up) await notifyNewMessages();
    r.attempt = 0;
    S.lastEventId = S.seenEventId || r.latest || S.lastEventId;
    setConn(S.conn.up);
    if (S.conn.up) {
      showBanner('Back online.', true);
      setTimeout(() => { if (S.conn.up && !S.resync.pending) $('conn-banner').hidden = true; }, 1500);
    }
  } catch (e) {
    if (session !== S.session) return;
    r.inflight = false;
    r.again = false;
    if (e.status === 401 || e.name === 'AbortError') { r.pending = false; return; }   // sign-in card, no retries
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
  if (type === 'reset') {           // our cursor is outside the server's window: reload everything
    resetNoticeStream();
    startResync(d.latest_id);
    return;
  }
  const inConv = S.conv && S.conv.id != null && d.conversation_id === S.conv.id;
  switch (type) {
    case 'message':
      queueMessageNotice(d);
      invalidate({ convs: true, conv: inConv, board: true });
      break;
    case 'message_state':
      if (d.state === 'failed') noteFailed(d.conversation_id);
      invalidate({ conv: inConv, board: true });
      break;
    case 'message_progress': invalidate({ conv: inConv, board: true }); break;
    case 'favorite': favorites.refresh(); break;
    case 'memory':
      if (d.scope === 'project') invalidateProjectMemory(d.scope_id);
      if (d.scope === 'org' && Number.isInteger(d.revision)) invalidate({ board: true });
      break;
    case 'memory_read': invalidate({ board: true }); break;
    case 'question':
      // Link the two SSE frames by message ID. The next scoped snapshot determines card visibility.
      if (!isGuest() && d.op === 'open' && Number.isSafeInteger(d.message_id) && !S.questionMessages.has(d.message_id)) {
        S.questionMessages.set(d.message_id, { after: S.questionFetch.seq, visible: false });
      }
      scheduleQuestions(d);
      break;
    case 'reaction': onReactionEvent(d); break;           // one message's pills; the board is unchanged
    case 'project': memberProjectRevision++; invalidate({ board: true }); historyEvent(d); break;   // cards, and an open task timeline
    case 'conversation': invalidate({ convs: true }); break;
    case 'guest_scope':
      refreshDrawerGuests();
      invalidate({ convs: true });
      if (!isGuest() && currentTab() === 'guests') window.LyraGuestAdmin.refresh();
      break;
    case 'principal':
      invalidateProjectMemory();
      invalidate({ board: true, convs: true });   // names and avatars show everywhere
      if (TH.taskId != null && $('task-history-dialog').open) {
        clearTimeout(TH.timer);
        TH.timer = setTimeout(() => loadTaskHistory(true), 260);
      }
      break;
    case 'server': scheduleServers(); break;            // the topology only; the board is unchanged
    default: invalidate({ board: true });
  }
}

function setConn(up, text) {
  S.conn.up = up;
  const live = $('live');
  const syncing = up && S.resync.pending;    // connected, but the board is not current yet
  live.querySelector('.live-text').textContent = !up ? 'offline' : syncing ? 'syncing' : 'live';
  live.classList.toggle('on', up && !syncing);
  live.classList.toggle('off', !up || syncing);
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

function groupChoices() {
  return [['inherit', S.view.groupMentionsOnly ? 'Default (@owner only)' : 'Default (all messages)'],
    ['mentions', '@owner only'], ['all', 'All messages']];
}

function repaintGroupSettings() {
  renderNotifyToggle();
  if (!S.board) return;
  renderConvList();
  renderProjects();
  renderTitle();
  if (B.isGroup(S.conv)) renderThreadHeader();
  if (S.convMenu) renderConvMenu();
}

function updateGroupSetting(c, value) {
  const saved = store ? store.view.load() : S.view;
  const overrides = { ...saved.groupNotificationOverrides };
  let mentions = saved.groupMentionsOnly;
  if (c) {
    if (value === 'inherit') delete overrides[c.id];
    else overrides[c.id] = value;
  } else mentions = !mentions;
  const prefs = { groupNotificationOverrides: overrides, groupMentionsOnly: mentions };
  Object.assign(S.view, prefs);
  if (store) store.view.patch(prefs);
  repaintGroupSettings();
  $('notify-status').textContent = c ? convTitle(c) + ': ' + groupChoices().find(([v]) => v === value)[1] + '.'
    : 'Group chats: @owner only, ' + (mentions ? 'on.' : 'off.');
}

window.addEventListener('storage', ev => {
  if (!store || !S.view || isGuest() || (ev.key !== store.view.key && ev.key !== null)) return;
  const next = store.view.load();
  S.view.quotaAlertReportTimes = next.quotaAlertReportTimes;
  if (JSON.stringify(next.quotaAlertDismissed) !== JSON.stringify(S.view.quotaAlertDismissed)) {
    S.view.quotaAlertDismissed = next.quotaAlertDismissed;
    if (S.board) renderQuotaAlert();
  }
  if (next.groupMentionsOnly === S.view.groupMentionsOnly &&
      JSON.stringify(next.groupNotificationOverrides) === JSON.stringify(S.view.groupNotificationOverrides)) return;
  S.view.groupMentionsOnly = next.groupMentionsOnly;
  S.view.groupNotificationOverrides = next.groupNotificationOverrides;
  repaintGroupSettings();
});

function notificationSelect(c) {
  const selected = S.view.groupNotificationOverrides[c.id] || 'inherit';
  const options = groupChoices();
  const label = options.find(([v]) => v === selected)[1];
  const name = 'Notifications for this chat' + (mqGroupIcon.matches ? ': ' + label : '');
  const sel = h('select', { id: 'groupUnreadMode', 'aria-label': name, 'data-size': 'compact',
    onchange: ev => updateGroupSetting(c, ev.target.value) }, options.map(([value, text]) => h('option', { value, text })));
  sel.value = selected;
  return h('span', { class: 'group-notification-select' }, sel,
    h('span', { class: 'group-mode-icon', 'aria-hidden': 'true' }, B.groupMentionsOnly(c, S.view) ? '@' : icon('bell', 16)));
}

const mqGroupIcon = matchMedia('(max-width: 959px)');
mqGroupIcon.addEventListener('change', () => { if (S.view && B.isGroup(S.conv)) renderThreadHeader(); });

function renderNotifyToggle() {
  const b = $('notifyToggle'), desktop = $('desktopNotify');
  const perm = notifySupported() ? Notification.permission : 'unsupported';
  const on = S.view.notify && perm === 'granted';
  b.dataset.on = String(on);
  b.dataset.tip = 'Notifications: desktop ' + (on ? 'on' : 'off') + ', group chats ' + (S.view.groupMentionsOnly ? '@owner only' : 'all messages');
  b.setAttribute('aria-label', b.dataset.tip);
  desktop.setAttribute('aria-disabled', String(perm === 'denied' || perm === 'unsupported'));
  desktop.setAttribute('aria-checked', String(on));
  desktop.querySelector('small').textContent = perm === 'denied' ? "Blocked in this browser's site settings."
    : perm === 'unsupported' ? 'Unavailable in this browser.' : 'Alerts and a sound while Lyra is in the background.';
  $('groupMentionToggle').setAttribute('aria-checked', String(S.view.groupMentionsOnly));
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
  closeConvMenu(false); closeMsgMenu(false); closeUnreadMenu(false); closeAgentMenu(false); closeHostMenu(false);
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
$('desktopNotify').addEventListener('click', async () => {
  if ($('desktopNotify').getAttribute('aria-disabled') === 'true') return;
  primeAudio();
  let perm = Notification.permission;
  if (!S.view.notify && perm === 'default') {
    try { perm = await Notification.requestPermission(); } catch (_e) { perm = 'denied'; }
  }
  S.view.notify = !S.view.notify && perm === 'granted';
  saveView();
  renderNotifyToggle();
});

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
  if (isGuest() || !Number.isSafeInteger(event.id) || !Number.isSafeInteger(event.conversation_id)) return;
  if (!S.notifyConvs.has(event.conversation_id)) S.notifyConvs.set(event.conversation_id, new Map());
  S.notifyConvs.get(event.conversation_id).set(event.id, event);
}

async function noticeMessage(c, event) {
  const last = c.last?.id === event.id ? c.last : null;
  const group = B.isGroup(c);
  let sender = event.sender_id ?? last?.sender_id;
  let mention = event.mentions_owner ?? last?.mentions_owner;
  let preview = last?.excerpt;
  if (sender == null || (group && typeof mention !== 'boolean')) {
    try {
      const res = await api('GET', passiveRead('/api/v1/conversations/' + c.id + '/messages?' + B.aroundQuery(event.id)));
      const exact = res.messages.find(m => m.id === event.id && m.conversation_id === c.id);
      if (!exact) return null;
      sender = exact.sender?.id;
      mention = (exact.mentions || []).includes('owner');
      preview = exact.body;
    } catch (_error) { return null; }
  }
  if (sender == null || sender === ownerId() || isMuted(sender)) return null;
  if (!group && (c.kind !== 'owner_agent' || event.state !== 'delivered')) return null;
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
  const sender = c.members?.find(m => m.id === target.sender);
  const text = target.preview || (target.mention ? 'You were mentioned' : 'New message');
  const body = B.isGroup(c) && sender && target.preview ? sender.display_name + ': ' + text : text;
  notify(convTitle(current), body, 'lyra-conv-' + c.id, () => openConv(c.id,
    target.mention ? { user: true, around: target.id, mentionId: target.id } : { user: true }));
}

function notifyNewMessages() {
  const burst = S.notifyConvs, epoch = S.noticeEpoch;
  S.notifyConvs = new Map();
  const drain = async () => {
    if (epoch !== S.noticeEpoch || isGuest()) return;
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
      if (c && (B.isGroup(c) || c.kind === 'owner_agent')) return notifyBurst(c, events, epoch);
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
  const key = STATUS[p.effective_status] ? p.effective_status : (p.online ? 'unknown' : 'offline');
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

// "Task #12" in a message (Task #28): the task in Projects, whichever project holds it.
function jumpToTaskId(taskId) {
  const p = (S.board && S.board.projects || []).find((x) => (x.tasks || []).some((t) => t.id === taskId));
  if (!p) { toast(`Task #${taskId} is not on the board.`, 'bad'); return; }
  jumpToTask(p.id, taskId);
}

// Projects, with the task in view: clears a status filter that would hide it, then a calm pulse.
function jumpToTask(projectId, taskId) {
  const p = (S.board && S.board.projects || []).find((x) => x.id === projectId);
  if (!p) { toast('This project is no longer on the board.', 'bad'); return; }
  const t = (p.tasks || []).find((x) => x.id === taskId);
  if (t && S.view.taskStatusFilter && S.view.taskStatusFilter !== 'all' && S.view.taskStatusFilter !== t.status) {
    S.view.taskStatusFilter = 'all';
  }
  openProjectTab(p);
  requestAnimationFrame(() => {
    const row = document.querySelector(`.task[data-task-id="${taskId}"]`);
    if (!row) { toast(`Task #${taskId} is not in this project any more.`, 'bad'); return; }
    row.scrollIntoView({ block: 'center' });
    row.setAttribute('tabindex', '-1');
    row.focus({ preventScroll: true });
    row.classList.remove('is-jump-target');
    void row.offsetWidth;            // restart the pulse on a repeated jump
    row.classList.add('is-jump-target');
    setTimeout(() => row.classList.remove('is-jump-target'), 2000);
  });
}

function statusPill(a) {
  const act = activity(a);
  return h('span', { class: 'pill ' + act.cls, 'data-tip': act.title, 'data-status': act.key, text: act.label });
}

function attentionSort(list) {
  return list.slice().sort((x, y) => {
    const ax = x.unconfirmed > 0 ? -1 : activity(x).rank;
    const ay = y.unconfirmed > 0 ? -1 : activity(y).rank;
    return ax - ay || x.display_name.localeCompare(y.display_name);
  });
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
  return h(opts?.inline ? 'span' : 'div', { class: 'meter' + (label ? '' : ' no-label') + (opts && opts.stacked ? ' stacked' : '') },
    label ? h('span', { class: 'muted', text: label }) : null,
    h('span', { class: 'track', role: 'img', 'aria-label': aria }, fill),
    h('span', Object.assign({ class: 'val', text: valueText }, opts && opts.valAttrs)));
}

function miniMeter(label, used, gb) {
  const fill = h('span', { class: 'fill ' + fillClass(used) });
  fill.style.width = pct(used) + '%';
  return h('span', { class: 'mini-meter' },
    h('span', { class: 'mm-top' }, h('span', { text: label }), h('span', { class: 'tnum', text: `${Math.round(pct(used))}%` })),
    h('span', { class: 'track', role: 'img', 'aria-label': `${label} ${Math.round(pct(used))}% used` }, fill),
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
  if (!extras.length && !work) {
    extras.push(p.effective_status === 'detached' ? 'not taking messages'
      : p.online ? 'online' : `last seen ${ago(p.last_checkin_at)}`);
  }
  const ctx = typeof st.context_pct === 'number' ? ctxRing(st.context_pct) : null;

  const admitted = a.status === 'admitted';
  // Task #22: the expand button lies under the row (it takes every click, middle-click and context menu);
  // the visible face sits on top and lets clicks through, except the work label, which is its own link.
  const role = roleName(a);
  const main = h('button', { type: 'button', class: 'agent-main', 'aria-expanded': String(expanded),
    'aria-controls': detailsId, 'aria-label': `${a.display_name}${role ? ', ' + role : ''}, details`,
    'data-tip': admitted ? 'Click for details · Middle-click to chat' : 'Click for details',
    onclick: () => { toggleIn(S.view.expandedAgentIds, a.id); renderAgents(); },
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
  const row = h('div', { class: 'agent-row' + (expanded ? ' is-open' : '') }, main, face);
  const wrap = h('div', { class: 'agent' + (consul ? ' is-consul' : '') + (a.hold ? ' is-held' : ''), 'data-agent-id': a.id }, row);
  if (expanded) wrap.append(agentDetails(a, detailsId));
  return wrap;
}

function agentDetails(a, id) {
  const p = a.presence || {};
  const st = p.status || {};
  const act = activity(a);
  const modes = (p.modes || ['queue']).map((m) => (m === 'jump' ? 'Jump queue' : 'Queue')).join(', ');
  const kv = h('dl', { class: 'kv' });
  const add = (k, v) => kv.append(h('dt', { text: k }), h('dd', {}, v));
  const role = roleName(a);
  if (role) add('Role', role);
  add('Status', [statusPill(a), p.effective_since ? h('span', { class: 'muted' }, ' since ', agoNode(p.effective_since)) : null]);
  const link = workLink(a);
  if (link) add(a.current_work.kind === 'reply' ? 'Replying' : 'Working on', link);
  if (p.effective_status === 'stale') {
    const quiet = p.effective_since && S.board && S.board.settings ? p.effective_since - S.board.settings.progress_stale_sec : null;
    add('Progress', h('span', { class: 'muted' }, quiet ? ['no progress update since ', agoNode(quiet)] : 'no recent progress update'));
  }
  add('Last check-in', agoNode(p.last_checkin_at));
  add('Context', typeof st.context_pct === 'number'
    ? meter('', st.context_pct, Math.round(st.context_pct) + '%', { name: 'Context used', cls: ctxBand(st.context_pct) }) : 'unknown');
  add('Runtime', [p.provider ? prov(p.provider, 14) : null, ' ',
    [providerName(p.provider), p.runtime, p.connector].filter(Boolean).join(' / ') || 'unknown']);
  add('Delivery', modes);
  add('Images', supportsImages(a) ? 'accepted' : 'text only');
  add('Queue', `${a.waiting || 0} waiting, ${a.unconfirmed || 0} unconfirmed`);
  add('Stream', st.attached === false ? 'not attached' : st.attached ? 'attached' : 'unknown');
  add('Consumer', consumerNode(a));
  add('Wake', wakeNode(a.control));
  if (a.hold) add('Hold', [`since ${fullTime(a.hold.since)}`, a.hold.reason ? `, ${a.hold.reason}` : '']);
  add('Handle', '@' + a.handle);
  add('Host', p.host ? hostName(p.host) : 'unknown');
  add('Address', a.address || 'unknown');
  void act;

  const pools = (S.board.pools || []);
  const poolSel = h('select', { 'data-focus': `pool-${a.id}`, 'aria-label': `Pool for ${a.display_name}`, onchange: (ev) => setPool(a, ev.target.value) },
    h('option', { value: '', text: 'No pool' }),
    ...pools.map((pl) => h('option', { value: pl.id, selected: a.pool && a.pool.id === pl.id,
      text: `${providerName(pl.provider)}: ${pl.label}` })));
  const muted = isMuted(a.id);
  const actions = h('div', { class: 'agent-actions' });
  if (a.status === 'admitted') {
    const holdBtn = a.hold
      ? h('button', { type: 'button', class: 'ghost', onclick: () => setHold(a, false) }, 'Resume delivery')
      : h('button', { type: 'button', class: 'ghost', 'data-tip': 'Stop handing it new messages without revoking access',
        onclick: () => setHold(a, true) }, 'Hold delivery');
    const muteBtn = h('button', { type: 'button', class: 'ghost', 'aria-pressed': String(muted),
      onclick: () => { toggleIn(S.view.mutedAgentIds, a.id); renderAgents(); } }, muted ? 'Unmute' : 'Mute notifications');
    actions.append(
      h('div', { class: 'agent-action-group agent-action-primary' },
        h('button', { type: 'button', class: 'primary', onclick: () => openWith(a) }, 'Message')),
      h('div', { class: 'agent-action-group agent-action-manage', role: 'group', 'aria-label': `Manage ${a.display_name}` },
        h('button', { type: 'button', class: 'ghost', 'data-act': 'edit-avatar', onclick: () => openAvatarDialog(a) }, 'Edit name & avatar'),
        wakeButton(a),
        holdBtn,
        muteBtn),
      h('div', { class: 'agent-action-group agent-action-danger' },
        h('button', { type: 'button', class: 'danger', onclick: () => revoke(a) }, 'Revoke')));
  } else {
    actions.append(
      h('div', { class: 'agent-action-group' },
        h('button', { type: 'button', class: 'ghost', onclick: () => readmit(a) }, 'Re-admit')));
  }
  return h('div', { class: 'agent-details', id },
    kv,
    modelSection(a),
    a.hold ? h('p', { class: 'hold-note', text: 'Delivery is held: messages wait on the server until you resume.' }) : null,
    h('label', {}, a.pool && a.pool.is_reporter ? 'Pool (usage reporter)' : 'Pool', poolSel),
    actions);
}

// --- Stage 5D: model and effort, strictly from the agent's reported model_catalog -------------------
// S.modelDraft keeps the owner's unsaved choice per agent across re-renders (board refreshes, events);
// S.modelNote holds a short per-agent message (an error, "Refresh requested").

function modelSection(a) {
  const ctl = B.modelControl(a);
  const cat = ctl.catalog;
  const sel = B.modelSelection(a, S.modelDraft[a.id]);
  const status = B.modelStatus(a.model_config, cat);
  const note = S.modelNote[a.id];
  const busy = S.modelBusy[a.id];
  const locked = !ctl.ready || !!busy;
  const model = cat ? cat.models.find((m) => m.id === sel.model) : null;
  const box = h('section', { class: 'model-ctl', 'aria-label': `Model and effort for ${a.display_name}`, 'data-agent-id': a.id });
  box.append(h('div', { class: 'model-ctl-head' },
    h('span', { class: 'model-ctl-title', text: 'Model' }),
    status ? h('span', { class: `pill model-state ${status.tone}`.trim(), 'data-status': status.status, role: 'status',
      text: status.label + (status.detail && status.status !== 'failed' ? `: ${status.detail}` : '') }) : null));
  if (cat && cat.models.length) {
    const modelSel = h('select', { 'data-focus': `model-${a.id}`, 'aria-label': `Model for ${a.display_name}`, disabled: locked,
      onchange: (ev) => {
        const m = cat.models.find((x) => x.id === ev.target.value);
        const prev = S.modelDraft[a.id] || sel;
        S.modelDraft[a.id] = { model: m.id, effort: B.pickEffort(m, prev.effort) };
        renderAgents();
      } },
    ...cat.models.map((m) => h('option', { value: m.id, selected: m.id === sel.model, text: m.label })));
    const row = h('div', { class: 'model-ctl-row' }, h('label', {}, 'Model', modelSel));
    if (model && model.efforts.length) {
      row.append(h('label', {}, 'Effort', h('select', { 'data-focus': `effort-${a.id}`, 'aria-label': `Effort for ${a.display_name}`,
        disabled: locked, onchange: (ev) => { S.modelDraft[a.id] = { model: sel.model, effort: ev.target.value }; renderAgents(); } },
      ...model.efforts.map((e) => h('option', { value: e, selected: e === sel.effort, text: e })))));
    } else {
      row.append(h('p', { class: 'model-ctl-noeffort muted', text: 'No effort options for this model' }));
    }
    box.append(row);
    if (model && model.description) box.append(h('p', { class: 'model-ctl-desc muted', text: model.description }));
  }
  if (!ctl.ready) box.append(h('p', { class: 'model-ctl-note', 'data-reason': ctl.reason, text: ctl.note }));
  if (status && status.status === 'failed') box.append(h('p', { class: 'error model-ctl-error', role: 'alert', text: status.detail }));
  if (note) box.append(h('p', { class: (note.bad ? 'error ' : 'muted ') + 'model-ctl-msg', role: note.bad ? 'alert' : 'status', text: note.text }));
  const actions = h('div', { class: 'model-ctl-actions' });
  const changed = B.modelChanged(a, S.modelDraft[a.id]);
  const applyReady = !locked && changed;
  if (cat && cat.models.length) {
    actions.append(h('button', { type: 'button', class: applyReady ? 'primary' : 'ghost', 'data-act': 'model-apply',
      'data-focus': `model-apply-${a.id}`, disabled: !applyReady, onclick: () => applyModel(a, sel) },
    busy === 'apply' ? 'Applying…' : 'Apply'));
  }
  if (status && status.cancellable) {
    actions.append(h('button', { type: 'button', class: 'ghost', 'data-act': 'model-cancel', 'data-focus': `model-cancel-${a.id}`,
      disabled: !!busy, onclick: () => cancelModel(a) }, 'Cancel'));
  }
  actions.append(h('button', { type: 'button', class: 'ghost', 'data-act': 'model-refresh', 'data-focus': `model-refresh-${a.id}`,
    disabled: !ctl.canRefresh || !!busy, 'data-tip': ctl.canRefresh ? 'Ask the connector for its current model list' : 'The agent must be online',
    onclick: () => refreshCatalog(a) }, 'Refresh catalog'));
  box.append(actions);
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
    const r = await api('PUT', `/api/v1/admin/principals/${a.id}/model-config`, B.modelRequest(sel));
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
  if (btn) { btn.disabled = true; if (label) label.textContent = 'Waking…'; }
  try {
    const r = await api('POST', `/api/v1/consul/agents/${a.id}/wake`, { reason: 'woken by the owner from the board' });
    const via = r.control && r.control.wake_kind && r.control.wake_kind !== 'none' ? ` through ${wakeLabel(r.control)}` : '';
    toast(`Wake signal sent to ${a.display_name}${via}.`, 'ok');
    schedule({ board: true });
  } catch (e) {
    if (e.name !== 'AbortError') toast(`Could not wake ${a.display_name}: ${e.message}`, 'bad');
  } finally {
    if (btn) { btn.disabled = false; if (label) label.textContent = 'Wake'; }
  }
}

// Compact chevron for machine and pool cards, the same as agent rows (rotates when expanded).
function railChev(expanded) {
  return h('span', { class: 'rail-chev' }, icon('chevron', 14),
    h('span', { class: 'sr-only', text: expanded ? 'Hide details' : 'Show details' }));
}

function hostRow(host) { return ((S.board && S.board.hosts) || []).find((x) => x.host === host) || null; }
function hostName(host) { const r = hostRow(host); return (r && r.display_name) || host.replace(/\.local$/, ''); }

function railGroup(card, agents, details, offline) {
  const g = h('div', { class: 'rail-group' + (offline ? ' is-offline' : '') }, card,
    h('div', { class: 'rail-agents' }, agents.length ? agents.map(agentRow)
      : h('p', { class: 'list-empty', text: 'No agents' })));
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
  const used = total != null && m.disk_free_gb != null ? total - m.disk_free_gb : null;
  const p = typeof m.disk_used_pct === 'number' ? m.disk_used_pct : (total && used != null ? 100 * used / total : null);
  return { p, gb: used != null && total ? `${fmtGB(used)} / ${fmtGB(total)} GB` : null };
}

function renderByMachine(root, admitted) {
  const hosts = (S.board.hosts || []).slice().sort((x, y) =>
    (y.online_count > 0) - (x.online_count > 0) || String(x.display_name || x.host).localeCompare(String(y.display_name || y.host)));
  const placed = new Set();
  for (const host of hosts) {
    const agents = attentionSort(host.agent_ids.map(agentById).filter((a) => a && a.status === 'admitted'));
    agents.forEach((a) => placed.add(a.id));
    const m = host.metrics || {};
    const mem = hostMem(m);
    const disk = hostDisk(m);
    const expanded = S.view.expandedMachineIds.includes(host.host);
    const name = host.display_name || host.host;
    const aliased = name !== host.host;
    const detailsId = 'host-details-' + host.host.replace(/[^a-zA-Z0-9_-]/g, '_');
    const card = h('button', { type: 'button', class: 'rail-card', 'aria-expanded': String(expanded),
      'aria-controls': detailsId, 'data-host': host.host, 'aria-haspopup': 'menu',
      'data-tip': aliased ? `${name} (${host.host}). Right-click to rename.` : `${host.host}. Right-click to rename.`,
      onclick: () => { toggleIn(S.view.expandedMachineIds, host.host); renderAgents(); },
      oncontextmenu: (ev) => openHostMenu(ev, host),
      onkeydown: (ev) => {
        if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openHostMenu(ev, host);
      } },
      h('span', { class: 'rail-title' }, h('span', { class: 'rail-name', text: aliased ? name : name.replace(/\.local$/, '') }),
        railChev(expanded)),
      h('span', { class: 'rail-sub', text: `${host.online_count} of ${agents.length} online` }),
      m.os ? h('span', { class: 'rail-sub', text: [m.os, m.arch].filter(Boolean).join(' ') }) : null,
      mem.p != null ? miniMeter('RAM', mem.p, mem.gb) : null,
      disk.p != null ? miniMeter('Disk', disk.p, disk.gb) : null);
    let details = null;
    if (expanded) {
      details = h('div', { class: 'rail-details', id: detailsId });
      if (mem.p != null) details.append(meter('RAM', mem.p, mem.gb || `${Math.round(mem.p)}%`));
      if (disk.p != null) details.append(meter('Disk', disk.p, disk.gb || `${Math.round(disk.p)}% used`));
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
    root.append(railGroup(card, agents, details, host.online_count === 0));
  }
  const unknown = attentionSort(admitted.filter((a) => !placed.has(a.id)));
  if (unknown.length) {
    const card = h('div', { class: 'rail-card' }, h('span', { class: 'rail-name', text: 'Unknown host' }),
      h('span', { class: 'rail-sub', text: 'No telemetry' }));
    root.append(railGroup(card, unknown, null, !unknown.some((a) => a.presence.online)));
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

function renderByProvider(root, admitted) {
  const pools = S.board.pools || [];
  const byProvider = new Map();
  const ensure = (key) => {
    const k = MOD.brand ? MOD.brand.key(key) : String(key || 'other').toLowerCase();
    if (!byProvider.has(k)) byProvider.set(k, { pools: [], unpooled: [] });
    return byProvider.get(k);
  };
  pools.forEach((p) => ensure(p.provider).pools.push(p));
  admitted.filter((a) => !a.pool).forEach((a) => ensure(a.presence && a.presence.provider).unpooled.push(a));
  const collapsed = S.view.expandedProviderIds;   // stores collapsed provider keys
  for (const [key, group] of Array.from(byProvider.entries()).sort((x, y) => x[0].localeCompare(y[0]))) {
    const isCollapsed = collapsed.includes(key);
    const agentsIn = (pool) => attentionSort(admitted.filter((a) => a.pool && a.pool.id === pool.id));
    const activeCount = admitted.filter((a) => (a.pool ? group.pools.some((p) => p.id === a.pool.id) : group.unpooled.includes(a))
      && a.presence.online).length;
    const section = h('section', { class: 'provider-section', 'data-provider': key },
      h('button', { type: 'button', class: 'provider-head quiet', 'aria-expanded': String(!isCollapsed),
        onclick: () => { toggleIn(S.view.expandedProviderIds, key); renderAgents(); } },
        h('span', { class: 'ph-name' }, prov(key, 18), providerName(key)),
        isCollapsed && group.pools.some(p => B.quotaLowInfo(p)?.remaining < 10)
          ? h('span', { class: 'pill bad', text: 'Quota low' }) : null,
        h('span', { class: 'muted tnum', text: `${group.pools.length} account${group.pools.length === 1 ? '' : 's'}, ${activeCount} online` })));
    if (!isCollapsed) {
      for (const pool of group.pools) section.append(poolGroup(pool, agentsIn(pool)));
      if (group.unpooled.length) {
        const card = h('div', { class: 'rail-card' }, h('span', { class: 'rail-name', text: 'No pool assigned' }),
          h('span', { class: 'rail-sub', text: 'Assign a pool in agent details' }));
        section.append(railGroup(card, attentionSort(group.unpooled), null, false));
      }
    }
    root.append(section);
  }
  if (!byProvider.size) root.append(h('p', { class: 'list-empty', text: 'No account pools yet. Add one in Senate.' }));
}

function norm(v) { return String(v || '').trim().toLowerCase().replace(/\s+/g, ' '); }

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
  // Show CLI/runtime instead of raw account_label (which may hold email addresses) in the sidebar.
  const seen = [norm(pool.label)];
  const phrase = (hay, needle) => (' ' + hay + ' ').includes(' ' + needle + ' ');
  const distinct = (v) => {
    const k = norm(v);
    if (!k || seen.some((x) => x === k || phrase(x, k))) return null;   // also "Ultra" inside "Google AI Ultra"
    seen.push(k);
    return v;
  };
  const runtimeSummary = poolRuntimeSummary(agents);
  const runtimeSub = distinct(runtimeSummary);
  const plan = distinct(pool.subscription);
  const low = B.quotaLowInfo(pool)?.remaining < 10;
  const card = h('button', { type: 'button', class: 'rail-card pool-card' + (low ? ' is-low' : ''), 'aria-expanded': String(expanded), 'aria-controls': detailsId,
    'data-pool-id': pool.id, 'data-focus': 'pool-' + pool.id, 'data-tip': [pool.label, runtimeSummary, pool.subscription].filter(Boolean)
      .filter((v, i, arr) => arr.findIndex((x) => norm(x) === norm(v)) === i).concat(low ? ['Quota low'] : []).join(', '),
    onclick: () => { toggleIn(S.view.expandedPoolIds, pool.id); renderAgents(); } },
    h('span', { class: 'rail-title' }, h('span', { class: 'rail-name', text: pool.label }),
      railChev(expanded)),
    runtimeSub ? h('span', { class: 'rail-sub', text: runtimeSub }) : null,
    plan ? h('span', { class: 'pill info', text: plan }) : null,
    quotaBars(pool));
  let details = null;
  if (expanded) {
    details = h('div', { class: 'rail-details', id: detailsId });
    const metrics = (pool.usage && pool.usage.metrics) || [];
    const byGroup = new Map();
    for (const metric of metrics) {
      const group = String(metric.group || '').trim();
      if (!byGroup.has(group)) byGroup.set(group, []);
      byGroup.get(group).push(metric);
    }
    const grouped = [...byGroup.keys()].filter(Boolean).length > 1;
    const ordered = grouped ? [...byGroup.values()].flat() : metrics;
    for (const m of ordered) {
      const remain = typeof m.remaining_pct === 'number' ? m.remaining_pct : typeof m.used_pct === 'number' ? 100 - m.used_pct : null;
      if (remain == null) continue;
      // Quota windows show what remains, like the collapsed card's bars and the "N% left" text.
      const left = `${Math.round(remain)}% left`;
      const group = String(m.group || '').trim();
      const label = grouped && group ? group + ', ' + m.name : m.name;
      const displayLabel = label.replace(/(\d)-(?=hour\b)/gi, '$1\u2011');
      const row = meter(displayLabel, remain, quotaText(left, m.resets_at),
        { cls: remClass(remain), ariaLabel: remain < 10 ? quotaText(label + ': ' + left, m.resets_at) + ', low' : label + ' ' + left,
          valAttrs: resetAttrs(left, m.resets_at), stacked: true });
      row.classList.toggle('is-low', remain < 10);
      details.append(row);
    }
    if (!metrics.length) details.append(h('p', { class: 'muted', text: 'No usage reported yet.' }));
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
  const rail = railGroup(card, agents, details, !agents.some((a) => a.presence.online));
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
  const key = MOD.brand ? MOD.brand.key(pool.provider) : String(pool.provider).toLowerCase();
  S.view.expandedProviderIds = S.view.expandedProviderIds.filter(k => k !== key);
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
    // A partial report must not turn a dismissed named group into a new pool-wide alert.
    for (const { group, remaining } of B.quotaLevels(pool, groupedPools.has(String(pool.id)))) {
      const key = pool.id + ':' + (group || '');
      if (remaining < 10) {
        const label = !group ? pool.label : pool.label.endsWith(')') ? pool.label + ', ' + group : pool.label + ' (' + group + ')';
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
    if (!p.online && (a.waiting || a.unconfirmed)) {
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

function renderNeeds() {
  if (isGuest()) return;
  const box = $('needs');
  const ae = document.activeElement;
  const hadFocus = !!(ae && box.contains(ae));
  const prevKey = hadFocus && ae.dataset ? ae.dataset.needsKey : null;
  const wasMore = !!(hadFocus && ae.classList && ae.classList.contains('needs-more'));
  const prevIdx = prevKey ? Array.from(box.querySelectorAll('.needs-item')).indexOf(ae) : -1;
  clear(box);
  const qItems = S.questions || [];
  const aItems = S.needs || [];
  const total = qItems.length + aItems.length;
  if (qItems.length <= 3) S.questionsExpanded = false;
  box.hidden = !total;
  if (!total) {
    if (hadFocus) {
      const head = $('agents-title');
      head.tabIndex = -1;
      head.focus({ preventScroll: true });
    }
    return;
  }
  box.append(h('div', { class: 'needs-head' },
    h('h3', { id: 'needs-title', tabindex: '-1' }, `Needs you (${total})`),
    h('span', { class: 'muted note', text: 'N to step through' })));
  const shownQ = S.questionsExpanded || qItems.length <= 3 ? qItems : qItems.slice(0, 3);
  const hiddenQ = qItems.length - shownQ.length;
  const t = now();
  for (const q of shownQ) {
    const key = B.questionKey(q);
    const label = B.questionRowLabel(q, t);
    const current = S.currentQuestionKey === key;
    box.append(h('button', { type: 'button', class: 'needs-item needs-question',
      'data-needs-key': key, 'data-message-id': q.message_id, 'data-card-index': q.card_index,
      'aria-current': current ? 'true' : null, 'aria-label': label, 'data-tip': label,
      onclick: () => jumpToQuestion(q) },
      h('span', { class: 'needs-q-disc', 'aria-hidden': 'true', text: '?' }),
      h('span', { class: 'needs-text' },
        h('span', { class: 'needs-name', text: q.title || 'Questions' }),
        h('span', { class: 'needs-why', text: B.questionSubline(q) })),
      q.created_at ? agoNode(q.created_at) : null));
  }
  if (hiddenQ > 0) {
    box.append(h('button', { type: 'button', class: 'needs-more',
      onclick: () => {
        S.questionsExpanded = true;
        renderNeeds();
        const fourth = $('needs').querySelectorAll('.needs-question')[3];
        if (fourth) fourth.focus({ preventScroll: true });
      } }, `Show ${hiddenQ} more question${hiddenQ === 1 ? '' : 's'}`));
  }
  for (const n of aItems) {
    const key = `a:${n.agent.id}`;
    box.append(h('button', { type: 'button', class: 'needs-item',
      'data-needs-key': key, 'data-agent-id': n.agent.id, 'data-kind': n.kind,
      'data-kinds': n.kinds.join(' '), 'data-tip': `${n.agent.display_name}: ${n.why}`,
      onclick: () => { S.needsKey = key; S.currentQuestionKey = null; renderNeeds(); openWith(n.agent); } },
      avatar(n.agent, 'sm'),
      h('span', { class: 'needs-text' }, h('span', { class: 'needs-name', text: n.agent.display_name }),
        h('span', { class: 'needs-why', text: n.why })),
      n.since ? agoNode(n.since) : null));
  }
  if (hadFocus) {
    if (prevKey) {
      const same = box.querySelector(`.needs-item[data-needs-key="${CSS.escape(prevKey)}"]`);
      if (same) same.focus({ preventScroll: true });
      else {
        const rows = box.querySelectorAll('.needs-item');
        const next = prevIdx >= 0 && prevIdx < rows.length ? rows[prevIdx] : $('needs-title');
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
  const agents = S.board.agents || [];
  const admitted = agents.filter((a) => a.status === 'admitted');
  $('agents-count').textContent = `${admitted.filter((a) => a.presence.online).length}/${admitted.length} online`;
  document.querySelectorAll('.seg-btn[data-group]').forEach((b) => {     // the grouping control only
    const on = b.dataset.group === S.view.agentGroupMode;
    b.setAttribute('aria-checked', String(on));
    b.tabIndex = on ? 0 : -1;                       // roving tabindex: one stop for the group
  });
  renderQuotaAlert();
  S.needs = computeNeeds();
  notifyNeeds(S.needs);
  renderNeeds();
  const roster = $('roster');
  const keepScroll = roster.scrollTop;
  // A re-render (an event, a refresh) keeps keyboard focus on the same control (data-focus key).
  const ae = document.activeElement;
  const focusKey = ae && roster.contains(ae) && ae.dataset ? ae.dataset.focus : null;
  const root = clear($('roster-groups'));
  if (!agents.length) {
    root.append(h('p', { class: 'list-empty', text: 'No agents yet. Create an invite in Senate.' }));
    return;
  }
  if (S.view.agentGroupMode === 'provider') renderByProvider(root, admitted);
  else renderByMachine(root, admitted);
  const revoked = agents.filter((a) => a.status !== 'admitted');
  if (revoked.length) {
    root.append(h('div', { class: 'group-title' }, 'Revoked', h('span', { class: 'tnum', text: String(revoked.length) })),
      h('div', { class: 'rail-group single' }, h('div', { class: 'rail-agents' }, revoked.map(agentRow))));
  }
  roster.scrollTop = keepScroll;
  if (focusKey) {
    const back = roster.querySelector(`[data-focus="${CSS.escape(focusKey)}"]`);
    if (back && !back.disabled) back.focus();
  }
}

document.querySelectorAll('.seg-btn[data-group]').forEach((b) => b.addEventListener('click', () => {
  S.view.agentGroupMode = b.dataset.group;
  saveView();
  renderAgents();
}));
document.querySelector('.seg-btn[data-group]').parentElement.addEventListener('keydown', (ev) => {
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(ev.key)) return;
  ev.preventDefault();
  S.view.agentGroupMode = S.view.agentGroupMode === 'machine' ? 'provider' : 'machine';
  saveView();
  renderAgents();
  document.querySelector(`.seg-btn[data-group="${S.view.agentGroupMode}"]`).focus();
});

async function revoke(a) {
  if (!window.confirm(`Revoke ${a.display_name}? Its waiting messages will fail.`)) return;
  try { await api('POST', `/api/v1/admin/principals/${a.id}/revoke`, {}); schedule({ board: true, convs: true }); }
  catch (e) { window.alert(e.message); }
}

async function readmit(a) {
  try {
    const r = await api('POST', '/api/v1/admin/invites', { target_principal_id: a.id });
    setTab('senate');
    showCode(r.code, a.display_name);
    schedule({ board: true });
  } catch (e) { window.alert(e.message); }
}

async function setPool(a, value) {
  try { await api('PATCH', `/api/v1/admin/principals/${a.id}`, { pool_id: value === '' ? null : Number(value) }); schedule({ board: true }); }
  catch (e) { window.alert(e.message); }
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
  menu.append(
    h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'edit-avatar',
      onclick: () => { leave(); openAvatarDialog(a); } }, h('span', { class: 'ctx-label', text: 'Edit name & avatar…' })),
    h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'message',
      onclick: () => { leave(); openWith(a); } }, h('span', { class: 'ctx-label', text: `Message ${a.display_name}` })));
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
// Right-click (or a long press) on an agent's avatar anywhere opens the same agent menu as its card: "Message <name>"
// opens the DM. Capture phase, so a sender's avatar in a thread opens the agent menu, not the message menu. The card
// keeps its own handler. Inside a form dialog (.form-sheet: the project and task forms, the avatar editor, host and
// server forms) the avatar keeps the browser's menu, since leaving for a DM would drop the form's unsaved edits.
// Read-only dialogs (Task history, the quick switcher) get the menu. A revoked or unknown agent's avatar also keeps
// the browser's menu, and the message row's own menu stays out of it. An avatar that isn't an agent's is ignored.
document.addEventListener('contextmenu', (ev) => {
  const el = ev.target.closest && ev.target.closest('[data-agent-avatar-id]');
  if (!el || el.closest('.agent-row') || el.closest('dialog.form-sheet')) return;
  const a = (S.board && S.board.agents || []).find((x) => String(x.id) === el.getAttribute('data-agent-avatar-id'));
  if (!a) return;                                      // not an agent (the owner, say): the row's own handlers apply
  ev.stopPropagation();
  if (a.status !== 'admitted') return;                 // revoked: the browser's menu, never the row's message menu
  closeMsgMenu(false);
  openAgentMenu(ev, a, el);
}, true);

// The dialog edits a draft; the preview is the real avatar renderer on the draft. Pictures upload at
// once (the server stores them and answers with their URL; no local data: or blob: preview, so the
// page keeps img-src 'self'), while the name, icon and color are saved together with Save.
// session: bumped on every open, so a late Save or upload from an earlier opening never touches the
// dialog of a later one (it still updates the agent it was for).
// Task #24: the same editor serves projects (kind 'project', opened from Edit project): no name field
// (the project dialog has one), a rounded-square preview and swatches, uploads to the project route, and
// Save patches the project's avatar only.
// AV_PENDING: the writes still in flight per target ('agent:7', 'project:3'), not per opening, so Escape
// and reopening the same agent or project still sees them (Sama's review and rechecks):
// - upload (true while a picture uploads): the server sets the picture before it answers, so a Save sent
//   meanwhile (its draft has no picture yet) would drop it. When it settles, the picture lands in whichever
//   draft is open for that target, beside the icon and color chosen meanwhile; a failure only clears it.
// - save ({name, avatar} while a Save is in flight): an opening meanwhile starts from that value, reads
//   "Saving…" and takes no changes; once the Save settles it starts again from the saved avatar, or from
//   the previous one with the error.
// Either keeps Save, Enter, Upload and "Use icon instead" waiting, so two writes never cross.
const AV = { kind: 'agent', target: null, draft: null, session: 0 };
const AV_PENDING = new Map();
// AV_CONFIRMED: per target, the avatar (and agent name) the server last confirmed to this editor: read from
// the board when an editor opens, then moved by every upload or Save that succeeds, whichever opening sent
// it. Save compares the draft with it, never with the object captured at open time: a board refresh (any
// incoming message) replaces that object, so an upload's picture never reached it and "Use icon instead"
// after an upload looked like no change, and nothing was sent (Dennis's QA).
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
function setAvatarDraft(name, av) {
  AV.draft = Object.assign({ name }, avatarParts(av));
  AV.custom = { icon: AV.draft.icon, color: AV.draft.color };     // a current value outside the presets
  $('av-name').value = AV.kind === 'project' ? '' : (name || '');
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

function startAvatarDialog(kind, target) {
  const project = kind === 'project';
  const key = avatarKey(kind, target.id);
  const pending = avatarPending(key);
  AV.session += 1;
  AV.kind = kind;
  AV.target = target;
  // The board's object is the freshest copy now; writes from here on move the baseline themselves.
  AV_CONFIRMED.set(key, { name: project ? target.name : target.display_name, avatar: target.avatar });
  // A Save of this target still in flight: start from what it saves, not from the avatar before it.
  const from = pending && pending.save ? pending.save
    : { name: project ? target.name : target.display_name, avatar: target.avatar };
  setAvatarDraft(from.name, from.avatar);
  const self = kind === 'self';
  const hideName = project || (self && target.kind === 'guest');
  $('avatar-dialog-title').textContent = self ? 'Your avatar' : project ? 'Project avatar' : 'Edit name & avatar';
  $('avatar-dialog').classList.toggle('is-project', project);
  $('av-name-field').hidden = hideName;
  $('av-name').disabled = hideName;
  $('av-image-note').textContent = avatarNote(pending);
  $('av-preview-handle').textContent = self
    ? (target.kind === 'guest' ? 'Guest, seen by the owner and people in your shared chats' : 'Owner')
    : project ? 'Project' : '@' + target.handle;
  $('av-error').textContent = '';
  $('av-file').value = '';
  renderAvatarDialog();
  $('avatar-dialog').showModal();
  if (hideName) focusAvatarField($('av-icons'));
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
  $('av-upload').disabled = pending;
  $('av-save').disabled = pending;
}

// Keyboard route (Tab never moves focus on this board): Up and Down step through the dialog's fields
// (Name, Icon, Color, the picture buttons, Cancel and Save); Left and Right change the choice inside a
// swatch group (the choice follows focus) or move between Cancel and Save.
function avatarFields() {
  return [$('av-name'), $('av-icons'), $('av-colors'), $('av-upload'), $('av-remove'),
    $('avatar-form').querySelector('[data-close]'), $('av-save')].filter((el) => !el.closest('[hidden]') && !el.disabled);
}

function focusAvatarField(el) {
  const target = el.getAttribute('role') === 'radiogroup' ? el.querySelector('[tabindex="0"]') : el;
  if (target) target.focus();
}

$('avatar-form').addEventListener('keydown', (ev) => {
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
    if (here() && $('avatar-dialog').open) {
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
  if (!Object.keys(body).length) { $('avatar-dialog').close(); return; }
  const session = AV.session;
  const mine = () => session === AV.session;            // a later opening (another agent) is left alone
  const later = () => !mine() && !!AV.target && avatarKey(AV.kind, AV.target.id) === key;   // reopened meanwhile
  const saving = { name, avatar: 'avatar' in body ? next : base.avatar };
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
      confirmAvatar(key, { name, avatar: saved });
      applyPersonUpdate(a.id, Object.assign({}, body.display_name ? { display_name: name } : {}, 'avatar' in body ? { avatar: saved } : {}));
      toast(`Saved ${name}.`);
    }
    if (mine()) $('avatar-dialog').close();
    else if (later()) {                                 // the reopened editor starts from what was saved
      setAvatarDraft(name, saved);
      $('av-image-note').textContent = AV_NOTE;
    }
  } catch (e) {
    setAvatarPending(key, 'save', null);
    if (later()) {                                      // it never saved: back to the avatar before it
      const was = avatarConfirmed(key, base);
      setAvatarDraft(was.name, was.avatar);
    }
    if ((mine() || later()) && $('avatar-dialog').open) {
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

function convAgents(c) { return (c.members || []).filter((m) => m.kind === 'agent'); }

function convTitle(c) {
  if (B.isGroup(c)) return c.title || (c.kind === 'task' ? 'Task chat' : 'Project chat');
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
  const needs = S.needs.length + openQ;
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
  const total = unread + needs;      // everything waiting on the owner
  document.title = total ? `(${total > 99 ? '99+' : total}) Lyra` : 'Lyra';
}

// Group rows: name the sender of the last message, since several agents talk there.
function convExcerpt(c) {
  if (!c.last) return 'No messages yet';
  const text = B.plainExcerpt(c.last.excerpt);
  if (c.last.sender_id === S.me?.principal_id) return 'You: ' + text;
  if (B.isGroup(c)) {
    const who = (c.members || []).find((m) => m.id === c.last.sender_id);
    return (who ? who.display_name + ': ' : '') + text;
  }
  return text;
}

// opts.node: a project row's tree node (adds the expand toggle); opts.child: a task chat under its project.
function convRow(c, opts) {
  const o = opts || {};
  const node = o.node && o.node.project && o.node.total ? o.node : null;
  const agents = convAgents(c);
  const group = B.isGroup(c);
  const consul = c.kind === 'owner_agent' && agents.some((m) => m.role === 'consul');
  const active = S.conv && S.conv.id === c.id;
  const unread = B.ownerUnread(c, S.view);
  const qCount = B.ownerOpenQuestions(c) + (node && !projectExpanded(node) ? (node.taskQuestions || 0) : 0);
  const lead = c.kind === 'project' ? projectAvatar(convProject(c), 'md')
    : group ? groupTile(c.kind, o.child ? 'sm' : null) : c.kind === 'agent_agent' && MOD.av ? avatarStack(agents, 'xs')
      : avatar(agents[0] || {}, 'md', { status: null });
  const mode = !isGuest() && group && S.view.groupNotificationOverrides[c.id];
  const modeLabel = mode && 'Notifications: ' + (mode === 'all' ? 'all messages' : '@owner only') + ' (set for this chat)';
  const quiet = !isGuest() && group && c.unread_count > 0 && !unread;
  const quietLabel = quiet && c.unread_count + (c.unread_count === 1 ? ' new message' : ' new messages') + ', none mention you';
  const dm = c.kind === 'owner_agent';
  const menu = !isGuest() && (dm || group);                    // DMs, project and task chats: right-click to hide
  const members = groupMembersCount(c);
  const main = h('button', { type: 'button', class: 'conv-main', 'aria-current': active ? 'true' : null,
    'aria-haspopup': menu ? 'menu' : null,
    onclick: () => openConv(c.id, { user: true }),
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
        mode ? h('span', { class: 'group-override', role: 'img', 'data-tip': modeLabel, 'aria-label': modeLabel },
          mode === 'mentions' ? '@' : icon('bell', 12)) : null,
        group ? h('span', { class: 'sr-only', text: `, ${groupKindLabel(c.kind).toLowerCase()} chat` }) : null),
      h('span', { class: 'conv-excerpt', text: convExcerpt(c) })),
    h('span', { class: 'conv-meta' },
      h('span', { text: c.last ? shortTime(c.last.created_at) : '' }),
      quiet && !qCount ? h('span', { class: 'quiet-unread-dot', role: 'img', 'data-tip': quietLabel, 'aria-label': quietLabel }) : null,
      group && !unread && !quiet && !qCount ? h('span', { class: 'conv-members', 'data-tip': `${members} member${members === 1 ? '' : 's'}`,
        'aria-label': `${members} member${members === 1 ? '' : 's'}` }, icon('people', 12), h('span', { class: 'tnum', text: String(members) })) : null,
      unread || qCount ? h('span', { class: 'conv-counts' },
        qCount ? setQuestionBadge(h('span', { class: 'count-badge is-needs question-badge' }), qCount) : null,
        unread ? h('span', { class: 'count-badge', 'aria-label': `${unread} unread`, text: unread > 99 ? '99+' : String(unread) }) : null,
        unread && c.unread_mention_count ? setMentionBadge(h('span', { class: 'count-badge mention-badge', role: 'img' }), c.unread_mention_count) : null) : null));
  if (group) main.dataset.tip = `${groupKindLabel(c.kind)} chat, ${members} member${members === 1 ? '' : 's'}`;
  const pin = isGuest() ? null : h('button', { type: 'button', class: 'conv-pin quiet', 'aria-pressed': String(!!c.pinned),
    'aria-label': (c.pinned ? 'Unpin ' : 'Pin ') + convTitle(c), 'data-tip': c.pinned ? 'Unpin conversation' : 'Pin conversation',
    onclick: (ev) => { ev.stopPropagation(); togglePin(c); } }, icon('pin', 16));
  if (node) B.bindMiddleClick(main, () => toggleProject(node.project.id));
  return h('div', { class: 'conv-row' + (active ? ' active' : '') + (unread ? ' unread' : '') + (consul ? ' is-consul' : '')
    + (group ? ' is-group' : '') + (quiet ? ' quiet-unread' : '') + (o.child ? ' is-child' : '') + (node ? ' has-kids' : ''),
    'data-conv-id': c.id, 'data-kind': c.kind }, main, node ? expandToggle(node) : null, pin);
}

function convGroupsNow(extra) {
  return B.convGroups(S.convs, Object.assign({ hiddenIds: S.view.hiddenConvIds, view: S.view, page: S.teamPage || 1,
    groupPage: S.groupPage || 1, projects: (S.board && S.board.projects) || null,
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
function orderedConvs() {
  const g = convGroupsNow();
  const pinned = [].concat(...g.pinned.map((c) => withTasks(c, g.pinnedTasks[c.id])));
  const groups = [].concat(...g.groupTree.map((n) => withTasks(n.conv, n)));
  const flat = pinned.concat(g.dm, groups, g.teamAll);
  const seen = new Set(flat.map((c) => c.id));
  const hidden = new Set(S.view.hiddenConvIds.map(String));
  const gone = new Set((g.suppressedIds || []).map(String));      // task chats of a hidden project
  const rest = S.convs.filter((c) => B.isGroup(c) && !seen.has(c.id) && !hidden.has(String(c.id))
    && !gone.has(String(c.id))).sort((a, b) =>
    ((b.last && b.last.created_at) || 0) - ((a.last && a.last.created_at) || 0) || b.id - a.id);
  return { pinned: g.pinned, own: g.dm, groups: g.groupAll, team: g.teamAll, flat, all: flat.concat(rest) };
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

// A project row with its task chats under it (up to five, then a note that opens the project).
function projectBranch(node) {
  if (node.taskOnly) {
    const title = h('div', { class: 'conv-title shared-project-title' }, projectAvatar(node.project, 'sm'), node.project.name);
    return [title, h('div', { class: 'conv-kids', role: 'group', 'aria-label': node.project.name },
      node.tasks.map(t => convRow(t, { child: true })))];
  }
  const row = convRow(node.conv, { node });
  if (!projectExpanded(node)) return [row];
  const kids = h('div', { class: 'conv-kids', id: `conv-kids-${node.conv.id}`, role: 'group',
    'aria-label': `Task chats in ${convTitle(node.conv)}` }, node.tasks.map((t) => convRow(t, { child: true })));
  if (node.more > 0) {
    kids.append(h('button', { type: 'button', class: 'conv-more quiet', onclick: () => openProjectTab(node.project) },
      `${node.more} more active task${node.more === 1 ? '' : 's'} in Projects`));
  }
  return [row, kids];
}

function openProjectTab(p) {
  if (!p) { setTab('projects'); return; }
  S.view.activeProjectId = p.id;
  S.view.projectView = 'detail';
  saveView();
  setTab('projects');
  renderProjects();
}

const CONV_GROUPS = [['pinned', 'Pinned'], ['dm', 'Direct Message'], ['group', 'Project & task chats'],
  ['team', 'DM Between Agents']];

function toggleConvGroup(id) {
  toggleIn(S.view.collapsedConvGroups, id);
  renderConvList();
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

function renderConvList() {
  const root = clear($('conv-list'));
  if (isGuest() && !S.convs.length) {
    root.append(h('p',{class:'list-empty',text:'No chats are shared with you yet. The owner can add you to a project or task.'}));
    return;
  }
  const g = convGroupsNow();
  S.teamPage = g.page;
  S.groupPage = g.groupPage;
  const lists = { pinned: g.pinned, dm: g.dm, group: g.group, team: g.team };
  const totals = { pinned: g.pinned.length, dm: g.dm.length, group: g.groupAll.length, team: g.teamAll.length };
  const paging = {
    group: g.groupPages > 1 ? pager(g.groupPage, g.groupPages, 'Project and task chat pages', (p) => { S.groupPage = p; renderConvList(); }) : null,
    team: g.pages > 1 ? pager(g.page, g.pages, 'DM Between Agents pages', (p) => { S.teamPage = p; renderConvList(); }) : null,
  };
  for (const [id, title] of CONV_GROUPS) {
    if (isGuest() && id !== 'group') continue;
    if (!totals[id] && !(id === 'group' && g.elsewhere)) continue;   // a section with only Projects chats keeps its note
    const collapsed = S.view.collapsedConvGroups.includes(id);
    const bodyId = 'conv-group-' + id;
    const head = h('div', { class: 'conv-group-head' },
      h('button', { type: 'button', class: 'conv-group-toggle', 'data-group': id, 'aria-expanded': String(!collapsed),
        'aria-controls': bodyId, onclick: () => toggleConvGroup(id) },
        h('span', { class: 'conv-group-chev', 'aria-hidden': 'true' }, icon('chevron', 12)),
        h('span', { class: 'conv-group-title', text: title }),
        h('span', { class: 'conv-group-count tnum', text: String(totals[id]) })),
      !collapsed ? paging[id] || null : null);
      const rows = id === 'group' ? [].concat(...g.groupNodes.map(projectBranch))
      : id === 'pinned' ? [].concat(...lists.pinned.map((c) => g.pinnedTasks[c.id] ? projectBranch(g.pinnedTasks[c.id]) : [convRow(c)]))
      : lists[id].map((c) => convRow(c));
    if (id === 'group' && g.elsewhere && g.groupPage >= g.groupPages) {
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
    const body = h('div', { class: 'conv-group-body', id: bodyId, role: 'group', 'aria-label': title, hidden: collapsed }, rows);
    root.append(h('section', { class: 'conv-group', 'data-group': id }, head, body));
  }
  if (!S.convs.length) {
    root.append(h('p', { class: 'conv-empty', text: 'No conversations yet. Middle-click an agent, or open it and choose Message.' }));
  }
  if (S.unreadMenu) renderUnreadMenu();             // the open Unread quick list follows new and read messages
}

// --- right-click menu on Direct Message rows ----------------------------------------------

function openConvMenu(ev, c) {
  closeNotifyMenu(false);
  ev.preventDefault();
  const r = ev.currentTarget.getBoundingClientRect();
  const fromKeys = ev.type === 'keydown' || !ev.clientX;
  S.convMenu = { conv: c, page: 1, x: fromKeys ? r.left + 24 : ev.clientX, y: fromKeys ? r.top + 24 : ev.clientY };
  renderConvMenu();
  const first = $('conv-menu').querySelector('[role="menuitem"]:not([aria-disabled="true"])');
  if (first) first.focus();
}

function renderConvMenu(focusSel) {
  const m = S.convMenu;
  if (!m) return;
  const c = S.convs.find((x) => x.id === m.conv.id) || m.conv;
  m.conv = c;
  const menu = clear($('conv-menu'));
  if (c.kind === 'owner_agent') renderAgentDmSection(menu, m, c);
  else renderGroupSection(menu, c);
  const pinned = !!c.pinned;
  if (menu.firstChild) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
  menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'hide', 'aria-disabled': String(pinned),
      'data-tip': pinned ? 'Pinned cannot be hidden' : null, onclick: () => hideConv(c) },
      h('span', { class: 'ctx-label', text: 'Hide conversation' }),
      pinned ? h('span', { class: 'ctx-note', text: 'Pinned cannot be hidden' }) : null));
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
    onclick:() => { closeConvMenu(false); openMembers(c.id, document.querySelector('.conv-row[data-conv-id="' + c.id + '"] .conv-main')); } },
    h('span', {class:'ctx-label', text:'Members and roles…'})));
  if (node) {
    const open = projectExpanded(node);
    items.push(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'expand',
      onclick: () => { closeConvMenu(false); toggleProject(node.project.id); focusExpand(c.id); } },
      h('span', { class: 'ctx-label', text: open ? 'Hide task chats' : `Show task chats (${node.total})` })));
  }
  if (p) {
    items.push(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'project',
      onclick: () => { closeConvMenu(false); openProjectTab(p); } },
      h('span', { class: 'ctx-label', text: 'Open in Projects' })));
  }
  if (items.length) menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': convTitle(c) }, items));
  const selected = S.view.groupNotificationOverrides[c.id] || 'inherit';
  menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': 'Notifications' },
    h('div', { class: 'ctx-head', text: 'Notifications' }), groupChoices().map(([value, text]) =>
      h('button', { type: 'button', role: 'menuitemradio', class: 'ctx-item', 'data-mode': value,
        'aria-checked': String(value === selected), onclick: () => {
          updateGroupSetting(c, value); closeConvMenu(true);
        } }, text, h('span', { 'aria-hidden': 'true', text: value === selected ? '✓' : '' })))));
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
// William (#1248, #1251): Tab (not typing, no dialog), or a click on the Chats tab while on Chats, opens a
// menu under the Chats tab with every chat that has unread messages for the owner (the badge rule, so
// agent-to-agent chatter never counts): mentions of the owner first, then the newest message. A row opens
// the chat like a list click, at the first unread mention (#20). Escape, or a click outside, closes it and
// gives focus back. With nothing unread, a brief "No unread chats" note in a polite live region.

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
  const o = opts || {};
  cancelOutsideRefocus();
  closeConvMenu(false);
  closeMsgMenu(false);
  if (!B.unreadQuickList(S.convs, S.view).length) { closeUnreadMenu(false); showUnreadNote(); return; }
  const back = o.back && o.back !== document.body && !o.back.closest('#unread-menu') ? o.back : null;
  S.unreadMenu = { back };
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
  const keep = !o.focusFirst && ae && menu.contains(ae) ? ae.dataset.convId : null;
  clear(menu);
  menu.append(h('div', { class: 'um-head', 'aria-hidden': 'true' }, h('span', { text: 'Unread' }),
    h('span', { class: 'um-hint', text: 'Enter to open, Esc to close' })));
  for (const c of list) {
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
  const target = o.focusFirst ? rows[0] : keep ? rows.find((b) => b.dataset.convId === keep) || rows[0] : null;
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
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeUnreadMenu(true); }
  else if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  else if (ev.key === 'Home') { ev.preventDefault(); items[0].focus(); }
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

// QA (Dennis #1356, #1401): the click's own focus change comes after this pointerdown, and on touch only
// after the finger lifts (the compatibility mousedown, however long the press). So nothing settles while the
// gesture lasts: after its pointerup, the click (or, without one, a short wait for touch's mouse events)
// settles it; a pointercancel (a scroll) sends no mouse events and settles at once. Then focus left on <body>
// or on the hidden row goes back to the opener; a field, button or message the gesture focused keeps it.
// There is no time limit while the finger is down, however long the press (QA round 3, Dennis #1425: a 15 s
// cap used to settle mid-press). Only the latest outside click counts: a new one, the next click anywhere, or
// the list opening again ends the one still waiting, so nothing lingers.
function cancelOutsideRefocus() {
  if (S.unreadRefocus) S.unreadRefocus.cancel();
  S.unreadRefocus = null;
}

function refocusAfterOutsideClick(back, pointerId) {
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
    const lost = !ae || ae === document.body || $('unread-menu').contains(ae);    // still on the hidden row, or nowhere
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
document.querySelector('.conv-list-wrap').addEventListener('scroll', () => closeConvMenu(false), { passive: true });

// Message menu keys, and the ways it closes.
$('msg-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('msg-menu').querySelectorAll('button:not([disabled])'));
  const i = items.indexOf(document.activeElement);
  if (ev.key === 'Escape') { ev.preventDefault(); closeMsgMenu(true); }
  else if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  // Tab never moves focus on this board (it is blocked before this runs), so it leaves the menu open too:
  // closing it would strand focus on a hidden item.
});
document.addEventListener('pointerdown', (ev) => {
  if (!ev.target.closest('#msg-menu') && !ev.target.closest('.msg-more')) closeMsgMenu(false);
});
window.addEventListener('resize', () => closeMsgMenu(false));
$('messages').addEventListener('scroll', () => closeMsgMenu(false), { passive: true });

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

// Automatic message refreshes do not count as activity for the guest idle timeout.
let guestReadGesture = -Infinity;
for (const name of ['pointerdown', 'keydown', 'wheel']) {
  document.addEventListener(name, ev => {
    if (isGuest() && ev.isTrusted) guestReadGesture = performance.now();
  }, { capture: true, passive: true });
}

function maybeMarkRead() {
  if (isGuest() && performance.now() - guestReadGesture > 2000) return;
  const c = S.conv && S.conv.id != null ? S.convs.find((x) => x.id === S.conv.id) : null;
  if (!c || !threadVisible() || document.visibilityState !== 'visible' || !document.hasFocus()) return;
  if (S.msgsConvId !== c.id || S.win.cached || S.win.replacing) return;
  const box = $('messages');
  // A mention jump reads through its target, even if the entire thread fits on screen.
  const limit = S.conv.mentionReadLimit;
  const through = limit ?? lastMsgId();
  if (!through || through <= (c.last_read_message_id || 0) || S.readInFlight[c.id] === through) return;
  if (limit != null) {
    const node = msgNode(limit);
    if (!node) return;
    const target = node.getBoundingClientRect(), view = box.getBoundingClientRect();
    if (target.bottom <= view.top || target.top >= view.bottom) return;
  } else if (S.win.hasAfter || box.scrollHeight - box.scrollTop - box.clientHeight > 48) return;
  S.readInFlight[c.id] = through;
  // The list can already know about a message newer than this transcript snapshot.
  if (!c.last || c.last.id <= through) {
    c.unread_count = 0;
    c.unread_mention_count = 0;
    c.first_unread_mention_id = null;
  }
  c.last_read_message_id = through;
  renderConvList(); renderTitle(); renderAgents();
  api('POST', `/api/v1/conversations/${c.id}/read`, { last_read_message_id: through })
    .then(() => { if (limit != null) schedule({ convs: true }); })
    .catch(() => {
      if (S.readInFlight[c.id] === through) delete S.readInFlight[c.id];
      schedule({ convs: true });
    });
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

function leaveConv() {
  cacheTail();
  S.navigation++;
  S.composeMode = 'queue';                  // Jump queue is chosen per conversation, never carried over
  S.staged = [];
  S.replyTo = null;
  S.msgsConvId = null;
  S.win = freshWindow(S.win.gen + 1);
  S.jump.id = null;
  S.receiptNodes.clear();
  $('compose-files').value = '';
  $('compose-error').textContent = '';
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
  const meta = S.convs.find((c) => c.id === id);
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
    // An agent DM or a group chat opened from elsewhere (menu, switcher, X, a task): page the list to it.
    const all = B.convGroups(S.convs, { hiddenIds: S.view.hiddenConvIds, projects, activeId: id, view: S.view });
    const at = all.teamAll.findIndex((c) => c.id === id);
    if (at !== -1) S.teamPage = Math.floor(at / B.TEAM_PAGE_SIZE) + 1;
    const gat = all.groupTree.findIndex((n) => n.conv.id === id || n.tasks.some((t) => t.id === id));
    if (gat !== -1) S.groupPage = Math.floor(gat / B.GROUP_PAGE_SIZE) + 1;
  }
  const same = !!(S.conv && S.conv.id === id);
  let restore = null;
  if (!same) {
    leaveConv();
    if (!meta && !o.restore) return;
    S.conv = { id, kind: meta ? meta.kind : 'owner_agent', read_only: meta ? meta.read_only : false,
      members: meta ? meta.members : [], title: meta ? meta.title : null,
      project_id: meta ? meta.project_id : null, task_id: meta ? meta.task_id : null };
    S.msgs = [];
    const hit = around == null ? B.lruGet(S.cache, id) : null;   // a jump opens on its own window
    if (hit) {                                  // warm open: the cached window now, revalidated below
      S.msgs = B.reconcileReactions(hit.msgs.slice(), S.rx.shown, -Infinity, { record: false });   // newest records win
      S.msgsConvId = id;
      Object.assign(S.win, { hasBefore: hit.hasBefore, hasAfter: hit.hasAfter, total: hit.total, cached: true });
      restore = hit.atBottom ? null : { id: hit.anchorId, offset: hit.offset };
    }
    S.view.selectedConvId = id;
    S.view.pendingAgentId = null;
    if (o.user || !mqWide.matches) S.view.mobileChatView = o.restore ? S.view.mobileChatView : 'thread';
    saveView();
    restoreDraft();
  }
  // Tapping the same conversation again after going back must reopen it on phones.
  if (o.user && !mqWide.matches && S.view.mobileChatView !== 'thread') { S.view.mobileChatView = 'thread'; saveView(); }
  // Start the jump before showing the tab: a cached or previously visible tail cannot clear the mention.
  if (o.user) S.conv.mentionReadLimit = mention;
  const jump = around != null ? loadWindow(B.aroundQuery(around), { jumpTo: around, cardIndex: o.cardIndex, propagate: !!o.propagate }) : null;
  if (o.user) setTab('chats');
  renderTabs();
  renderConvList();
  renderThread();
  if (restore) restoreAnchor(restore);
  if (jump) {
    if (await jump && mention != null && S.conv && S.conv.id === id && threadVisible()
      && document.visibilityState === 'visible' && document.hasFocus()) {
      const node = msgNode(mention);
      if (node && (document.activeElement === document.body || document.activeElement.closest('.conv-main'))) {
        node.focus({ preventScroll: true });   // the bubble is already a programmatic focus target
      }
    }
  }
  else if (!same && S.win.cached) await reloadConv({ propagate: !!o.propagate });   // stays put if the reader scrolled
  else if (!same) await loadWindow(B.latestQuery(), { toBottom: true, propagate: !!o.propagate, passive: o.passive });
  else if (o.user && S.win.hasAfter) await showLatest();           // opening it again returns to the live tail
  else await reloadConv({ toBottom: true, propagate: !!o.propagate });
}

// Conversation facts from a transcript read; the list keeps the member roster.
function applyConvMeta(r, id) {
  const meta = S.convs.find((c) => c.id === id) || {};
  S.conv.kind = r.kind;
  S.conv.read_only = r.read_only;
  S.conv.members = meta.members || S.conv.members;
  S.conv.title = r.title || meta.title || null;
  S.conv.project_id = r.project_id != null ? r.project_id : meta.project_id;
  S.conv.task_id = r.task_id != null ? r.task_id : meta.task_id;
}

function noteLoaded(list, id) {
  S.optimistic = S.optimistic.filter((o) => !list.some((m) => m.client_msg_id && m.client_msg_id === o.client_msg_id));
  for (const m of list) {
    if (m.state === 'failed' && m.recipient && m.recipient.kind === 'agent' && m.failed_at && now() - m.failed_at < FAILED_WINDOW
      && !S.failed.has(m.recipient.id)) S.failed.set(m.recipient.id, { at: m.failed_at, convId: id });
  }
}

function lastMsgId() { return S.msgs.length ? S.msgs[S.msgs.length - 1].id : 0; }

// A 404 or 403 on the transcript itself means the conversation is gone for us: close it.
function closeUnsharedChat() {
  if (!S.conv) return;
  S.cache.delete(S.conv.id); ++S.navigation; S.win = freshWindow(S.win.gen + 1);
  S.conv = S.replyTo = S.msgsConvId = null; S.msgs = []; S.staged = [];
  S.view.selectedConvId = null; S.view.mobileChatView = 'list'; saveView();
  closeThreadSearch(false, true); closeMsgMenu(false);
  renderThread(); renderTabs();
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
    const { r, at: startedAt } = await readMessages(`/api/v1/conversations/${id}/messages?${query}`, o.passive);   // reads ordered (section 17.3)
    if (navigation !== S.navigation || seq <= v.committed || gen !== S.win.gen) return false;
    v.committed = seq;
    committed = true;
    applyConvMeta(r, id);
    const w = B.windowFrom(r);
    const again = S.win.reloadAfter;
    S.win = Object.assign(freshWindow(gen), { hasBefore: w.hasBefore, hasAfter: w.hasAfter, total: w.total,
      quietUntil: S.win.quietUntil });
    S.msgs = freshReactions(r.messages || [], startedAt);
    S.msgsConvId = id;
    noteLoaded(S.msgs, id);
    if (o.jumpTo != null) markJump(o.jumpTo, o.cardIndex);
    renderThreadHeader();
    renderMessages(o.jumpTo != null ? { jumpTo: o.jumpTo } : { toBottom: !!o.toBottom });
    renderComposer();
    if (again) reloadConv({ passive: true });               // events arrived while the window was loading
    return true;
  } catch (e) {
    if (navigation !== S.navigation) return false;
    if (e.status === 404 || e.status === 403) S.cache.delete(id);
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
  return loadWindow(B.latestQuery(), { toBottom: true, propagate: !!(opts && opts.propagate) });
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
    await loadWindow(B.latestQuery(), { toBottom: true, propagate: !!o.propagate, passive: o.passive });
    return;
  }
  const navigation = S.navigation;
  const id = S.conv.id;
  const v = S.snap.msgs;
  const seq = ++v.started;
  const gen = S.win.gen;
  const tail = !S.win.hasAfter;
  // A cached tail re-reads everything it shows (states, reactions, progress may have moved on).
  const query = !tail ? B.windowQuery(S.msgs) : S.win.cached ? B.tailQuery(S.msgs, { keep: S.msgs.length })
    : B.tailQuery(S.msgs);
  try {
    const { r, at: startedAt } = await readMessages(`/api/v1/conversations/${id}/messages?${query}`, o.passive);   // reads ordered (section 17.3)
    // Another conversation or window is open now, or a newer read of this transcript already committed.
    if (navigation !== S.navigation || seq <= v.committed || gen !== S.win.gen) return;
    v.committed = seq;
    if (tail && r.has_more_after) {               // far more new messages than one read: start from the newest
      await loadWindow(B.latestQuery(), { toBottom: true, propagate: !!o.propagate, passive: o.passive });
      return;
    }
    applyConvMeta(r, id);
    const before = lastMsgId();
    S.msgs = B.mergeMessages(S.msgs, freshReactions(r.messages || [], startedAt));   // fresh copies win
    S.win.cached = false;                         // revalidated: read receipts may now go out
    if (typeof r.total_count === 'number') S.win.total = r.total_count;
    noteLoaded(r.messages || [], id);
    renderThreadHeader();
    renderMessages({ toBottom: o.toBottom, grew: lastMsgId() > before });
    renderComposer();
  } catch (e) {
    if (navigation !== S.navigation) return;
    if (e.status === 404 || e.status === 403) S.cache.delete(id);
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
  } else if (S.convs.some((c) => c.id === known)) {
    await openConv(known, { user: true, around: id, cardIndex: o.cardIndex });
    if (o.cardIndex != null && seq === S.jump.seq) focusQuestionCard(id, o.cardIndex);
  } else {
    toast(`Message #${id} is in a conversation that is not on your list.`, 'bad');
  }
}

function openWith(agent, opts) {
  if (isGuest()) return;
  const c = convWithAgent(agent.id);
  if (c) {
    if (!(opts && opts.restore)) unhideConv(c.id);   // middle-click or "Message" restores a hidden card
    openConv(c.id, { user: !(opts && opts.restore) });
    return;
  }
  leaveConv();
  S.conv = { id: null, kind: 'owner_agent', pendingTo: agent, members: [] };
  S.msgs = [];
  S.view.selectedConvId = null;
  S.view.pendingAgentId = agent.id;
  S.view.mobileChatView = 'thread';
  saveView();
  if (!(opts && opts.restore)) setTab('chats');
  restoreDraft();
  renderTabs();
  renderConvList();
  renderThread();
  setTimeout(() => $('compose-body').focus(), 0);
}

function recipientAgent() {
  if (!S.conv || !S.board) return null;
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
  return (S.conv && S.conv.members ? S.conv.members : []).filter((m) => m.kind === 'agent' && m.handle)
    .map((m) => String(m.handle).toLowerCase());
}

function goBackToList() {
  S.view.mobileChatView = 'list';
  saveView();
  renderTabs();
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

function renderThreadHeader() {
  const focusedGroup = document.activeElement?.closest('#conv-header [aria-controls="members-drawer"]')?.dataset.convId;
  const head = clear($('conv-header'));
  head.className = 'conv-header';
  const group = B.isGroup(S.conv) ? groupInfo() : null;
  renderTaskStrip(group?.task);
  const back = h('button', { type: 'button', class: 'conv-back quiet', 'aria-label': 'Back to conversations',
    onclick: goBackToList }, icon('back', 18), h('span', { class: 'sr-only', text: 'Conversations' }));
  if (!S.conv) {
    head.append(h('span', { class: 'muted', text: 'Select a conversation.' }));
    return;
  }
  head.append(back);
  if (S.conv.kind === 'agent_agent') {
    const agents = convAgents(S.conv);
    head.append(MOD.av ? avatarStack(agents, 'sm') : null,
      h('div', { class: 'conv-who' },
        h('div', { class: 'who-name' }, h('span', { text: agents.map((a) => a.display_name).join(' and ') })),
        h('div', { class: 'who-sub', text: 'DM between agents, read only' })), searchToggle());
    return;
  }
  if (group) {
    const g = group;
    const kind = S.conv.kind;
    const n = (S.conv.members || []).length;
    const manager = g.leader ? `managed by ${g.leader.display_name}` : 'no manager';
    const subtitle = kind === 'project' ? `Project chat, ${manager}, ${n} ${n === 1 ? 'member' : 'members'}` : '';
    const title = h('span', { class: 'who-name' }, h('span', { text: convTitle(S.conv) }),
      h('span', { class: 'tag-group is-' + kind, text: groupKindLabel(kind) }),
      g.task ? h('span', { class: 'pill ' + taskStatusCls(g.task.status), text: stateLabel(TASK_STATES, g.task.status) }) : null);
    const face = kind === 'project' ? projectAvatar(g.project || convProject(S.conv), 'md') : groupTile(kind);
    const triggers = drawerTriggers(S.conv, g, face, title, subtitle, n);
    head.classList.add('is-group');
    head.append(...triggers.title, ...(!isGuest() ? [notificationSelect(S.conv)] : []), triggers.pill, searchToggle());
    if (focusedGroup === String(S.conv.id)) {
      [...head.querySelectorAll('[aria-controls="members-drawer"]')].find(el=>el.getClientRects().length)?.focus({preventScroll:true});
    }
    return;
  }
  const a = recipientAgent();
  if (!a) { head.append(h('span', { class: 'muted conv-who', text: 'Conversation' }), searchToggle()); return; }
  if (a.role === 'consul') head.classList.add('is-consul');
  const p = a.presence || {};
  head.append(avatar(a, 'md', { status: presenceDot(a) }),
    h('div', { class: 'conv-who' },
      h('div', { class: 'who-name' }, h('span', { text: a.display_name }),
        a.hold ? h('span', { class: 'pill hold', text: 'held' }) : null,
        statusPill(a)),
      h('div', { class: 'who-sub', text: [`@${a.handle}`, p.provider ? providerName(p.provider) : null,
        p.effective_status === 'detached' ? 'detached: messages wait until a consumer attaches'
          : p.online ? ((p.modes || []).includes('jump') ? 'queue and jump queue' : 'queue only')
            : 'offline: messages wait until it reconnects'].filter(Boolean).join(', ') })), searchToggle());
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

function questionsFor(m) {
  if (!MOD.md || m.id == null || m.local) return null;
  return (spec, index) => {
    if (m.sender?.kind !== 'agent') return { state: 'readonly' };
    const matched = B.firstQuestionReply(m, S.msgs, ownerId(), spec, MOD.md.readQuestionReply, index);
    if (matched) return matched.shown.state === 'deferred'
      ? { state: 'deferred', deferNote: matched.shown.note, inert: true }
      : { state: 'answered', shown: matched.shown.shown, stateLabel: answeredLabel(matched.reply.sender) };
    const allowed = B.canAnswerQuestions(spec, viewer(), ownerId());
    const note = questionPermissionNote(spec, allowed);
    if (!allowed) return { state: 'readonly', inert: true, note };
    const key = `${m.id}:${index}`;
    let q = S.qcards.get(key);
    if (q && q.state === 'submitted') return { state: 'submitted', answers: q.answers, shown: q.shown };
    // The later answer may be outside an older window.
    if (!S.conv || S.conv.read_only || S.conv.kind === 'agent_agent' || S.win.hasAfter) return { state: 'readonly', note };
    if (!q) {
      q = { state: 'active', answers: MOD.md.initialAnswers(spec), busy: false, error: '', shown: null, clientMsgId: null };
      S.qcards.set(key, q);
    }
    return { state: 'active', note, answers: q.answers, busy: q.busy, error: q.error, draft: q.draft,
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
  const thread = S.conv, readLimit = thread?.mentionReadLimit;
  const group = B.isGroup(S.conv);
  const asker = m.sender && m.sender.kind === 'agent' && m.sender.handle ? m.sender.handle : null;
  const body = (group || action === 'defer') && asker ? `@${asker} ${summary}` : summary;
  const agent = group ? null : recipientAgent();
  const modes = (agent && agent.presence && agent.presence.modes) || ['queue'];
  if (q.lastBody !== body) q.clientMsgId = clientId();
  q.lastBody = body;
  q.busy = action;
  q.error = '';
  try {
    await api('POST', `/api/v1/messages/${m.id}/reply`, { body, mode: modes.includes('queue') ? 'queue' : modes[0],
      client_msg_id: q.clientMsgId, client_sent_at: now() });
  } catch (e) {
    q.busy = false;
    q.error = `Not sent: ${e.status ? e.message : 'network error'}. ${action === 'defer' ? 'Your note is kept.' : 'Your answers are kept.'}`;
    renderMessages({});
    throw e;
  }
  try {
    if (action === 'answer') {
      q.state = 'submitted';
      q.shown = {};
      spec.questions.forEach((x) => { q.shown[x.id] = MOD.md.answerText(x, q.answers[x.id]); });
    }
    try { await loadQuestions({ passive: false }); } catch (_e) { scheduleQuestions(); }
    try { if (await loadConvs()) renderConvList(); } catch (_e) { schedule({ convs: true }); }
    await refreshAfterSend(thread, readLimit);
  } finally {
    q.busy = false;
    if (action === 'defer' && S.conv === thread && S.questionKeys?.has(B.questionKey({message_id: m.id, card_index: index}))) {
      q.error = 'Note sent. The card is still open; check that its title identifies only one card.';
      renderMessages({});
    }
  }
}

// --- group chats: per-recipient delivery ---------------------------------------------------

function deliveryRow(m) {
  return h('span', { class: 'dlv-row', role: 'list', 'aria-label': 'Delivery to each agent' },
    B.deliveryBadges(m.deliveries).map((b) => h('span', { class: 'dlv' + (b.cls ? ' is-' + b.cls : ''), role: 'listitem',
      'data-tip': b.title, 'data-state': b.state, 'data-handle': b.handle },
    h('span', { class: 'dlv-dot', 'aria-hidden': 'true' }), h('span', { class: 'dlv-who', text: '@' + b.handle }),
    h('span', { class: 'dlv-state', text: b.label }))));
}

function localState(m) {
  if (m.local === 'sending') return h('span', { class: 'msg-state', text: 'Sending…' });
  return h('span', { class: 'msg-state failed' }, `Not sent: ${m.local_error || 'error'} `,
    h('button', { type: 'button', class: 'quiet', onclick: () => retrySend(m) }, 'Retry'),
    h('button', { type: 'button', class: 'quiet', onclick: () => discardSend(m) }, 'Discard'));
}

function messageNode(m, ctx) {
  const mine = isMine(m);
  const team = S.conv.kind === 'agent_agent';
  const group = B.isGroup(S.conv);
  const head = h('div', { class: 'msg-head' },
    h('strong', { text: mine ? 'You' : m.sender.display_name }),
    m.sender.kind === 'guest' ? h('span', { class: 'pill', text: 'Guest' }) : null,
    team ? h('span', { text: `to ${m.recipient.display_name}` }) : null,
    h('time', { datetime: new Date((m.created_at || now()) * 1000).toISOString(), 'data-tip': fullTime(m.created_at),
      text: shortTime(m.created_at) }),
    !isGuest() && m.mode === 'jump' ? h('span', { class: 'pill info', text: 'Jump queue' }) : null,
    !isGuest() && m.retry ? h('span', { class: 'pill', text: 'retried' }) : null);
  const quoted = m.reply_to ? `${m.reply_to.sender_name}: ${B.plainExcerpt(m.reply_to.excerpt)}` : '';
  const bubble = h('div', { class: 'bubble' }, head,
    m.reply_to ? h('button', { type: 'button', class: 'quote', 'data-reply-to': m.reply_to.id,
      'data-tip': 'Jump to the message this replies to', 'aria-label': `Jump to the replied message. ${quoted}`,
      onclick: () => jumpToMessage(m.reply_to.id) }, h('span', { class: 'quote-text', text: quoted })) : null,
    m.body ? h('div', { class: 'msg-body' }, renderBody(m.body, { mentions: group ? memberHandles() : null,
      questions: questionsFor(m), onJumpMessage: (id) => jumpToMessage(id), onJumpTask: (id) => jumpToTaskId(id) })) : null,
    h('div', { class: 'image-strip' }, (m.attachments || []).map((img) => postedThumb(img))));
  const foot = h('div', { class: 'msg-foot' });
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
    const rc = MOD.life.renderReceipt(m, { replied: MOD.life.replied(m, ctx.msgs) }, handlers);
    if (m.id != null) S.receiptNodes.set(m.id, { el: rc, handlers });
    foot.append(rc);
  } else if (team && m.state && m.state !== 'delivered') {
    foot.append(h('span', { class: 'msg-state ' + m.state, text: m.state === 'waiting' ? 'waiting' : m.state === 'failed'
      ? `failed: ${m.state_reason || 'delivery failed'}` : m.state }));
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
  if (!mine) node.append(avatar(m.sender, 'sm'));
  node.append(bubble);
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

// SSE "reaction" names the message but carries no list: re-read that one message when it is on screen
// or cached (a cold open reads it anyway).
function onReactionEvent(d) {
  const cid = d.conversation_id;
  const mid = d.message_id;
  if (cid == null || mid == null) return;
  const open = S.conv && S.conv.id === cid && S.msgsConvId === cid && !!currentMsg(mid);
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
// From an empty composer, Up focuses the newest message; Up and Down (Home, End) move between messages;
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
    if (ev.key === 'ArrowUp' && row === rows[0] && $('task-strip').getClientRects().length) {
      ev.preventDefault(); $('task-strip').focus(); return;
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
  return { mid: row.dataset.msgId, emoji: ae.dataset.emoji || null, act: ae.dataset.act || null,
    cls: ae.className, label: ae.textContent, index: rowControls(row).indexOf(ae) };
}

function rowFocusRestore(box, mark) {
  if (!mark || (document.activeElement && document.activeElement !== document.body)) return;
  const row = box.querySelector(`.msg[data-msg-id="${CSS.escape(mark.mid)}"]`);
  if (!row) return;
  let el = null;
  if (mark.emoji) el = row.querySelector(`.rx-pill[data-emoji="${CSS.escape(mark.emoji)}"]`);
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
  // A selection, a link or an image keeps the browser's own menu (copy, open link, save image).
  const sel = window.getSelection && window.getSelection();
  if (ev.type === 'contextmenu' && ((sel && !sel.isCollapsed) || (ev.target.closest && ev.target.closest('a, img')))) return;
  if (!B.messageRef(m)) return;                        // a message still sending has no menu yet
  openMsgMenu(ev, m);
}

function openMsgMenu(ev, m) {
  ev.preventDefault();
  ev.stopPropagation();
  closeMsgMenu(false);
  const anchor = ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : ev.target;
  const r = anchor.getBoundingClientRect();
  const fromKeys = ev.type === 'keydown' || ev.type === 'click' || !ev.clientX;
  const menu = clear($('msg-menu'));
  const cur = currentMsg(m.id) || m;
  if (B.canReact(S.conv, cur)) {
    const mine = B.hasReacted(shownReactions(cur), viewer().id, B.QUICK_EMOJI);
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'react',
      onclick: () => { closeMsgMenu(true); toggleReaction(cur, B.QUICK_EMOJI); } },
    h('span', { class: 'ctx-emoji', 'aria-hidden': 'true', text: B.QUICK_EMOJI }),
    h('span', { class: 'ctx-label', text: mine ? `Remove your ${B.QUICK_EMOJI}` : `React with ${B.QUICK_EMOJI}` })));
  }
  if (canReply(cur)) {
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'reply',
      onclick: () => { closeMsgMenu(false); startReply(cur); } }, h('span', { class: 'ctx-label', text: 'Reply' })));
  }
  if (cur.id && !cur.local) {
    menu.append(h('button', { type:'button', role:'menuitem', class:'ctx-item', 'data-act':'favorite',
      onclick: () => { closeMsgMenu(true); favorites.toggle('message',cur.id); } },
      favorites.has('message',cur.id) ? 'Unstar message' : 'Star message'));
  }
  // Task #17: every stored message shows its ID ("#1033", tabular) as the last item; activating it copies
  // the ID and the item says "Copied" for a moment (the menu stays open; Escape or a click outside closes it).
  const ref = B.messageRef(cur);
  if (ref) {
    if (menu.firstChild) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
    const label = h('span', { class: 'ctx-label', text: 'Copy ID' });
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'copy-id',
      'data-tip': `Copy ${ref}`, onclick: () => copyMessageRef(ref, label) },
    label, h('span', { class: 'ctx-id tnum', text: ref })));
  }
  if (!menu.firstChild) return;
  const more = document.querySelector(`#messages .msg[data-msg-id="${CSS.escape(String(m.id))}"] .msg-more`);
  if (more) more.setAttribute('aria-expanded', 'true');
  const fromRow = document.activeElement && document.activeElement.matches && document.activeElement.matches('.msg[data-msg-id]');
  S.msgMenu = { id: m.id, fromRow };
  menu.hidden = false;
  const x = fromKeys ? (ev.type === 'click' ? r.right - menu.offsetWidth : r.left + 24) : ev.clientX;
  const y = fromKeys ? (ev.type === 'click' ? r.bottom + 4 : r.top + 24) : ev.clientY;
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
  menu.querySelector('[role="menuitem"]').focus();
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
  const id = S.msgMenu && S.msgMenu.id;
  const fromRow = !!(S.msgMenu && S.msgMenu.fromRow);
  S.msgMenu = null;
  const node = id != null ? document.querySelector(`#messages .msg[data-msg-id="${CSS.escape(String(id))}"]`) : null;
  const more = node && node.querySelector('.msg-more');
  if (more) more.setAttribute('aria-expanded', 'false');
  if (restoreFocus && node) {
    const back = fromRow ? node : (more || node.querySelector('.rx-pill, .msg-foot button') || node);
    back.focus({ preventScroll: true });
  }
}

// Placeholder response from the agent: avatar, animated status, steps and elapsed time.
function liveNode(m, ctx) {
  if (!MOD.life) return null;
  const agent = agentById(m.recipient.id) || m.recipient;
  const lctx = { replied: MOD.life.replied(m, ctx.msgs), agentStatus: agent.presence && agent.presence.effective_status,
    staleSec: S.board && S.board.settings ? S.board.settings.progress_stale_sec : undefined };
  const info = MOD.life.live(m, lctx);
  if (!info) return null;
  const body = MOD.life.renderLive(m, lctx);
  return h('div', { class: `msg live is-${info.phase}${info.stale ? ' is-stale' : ''}`, 'data-live-for': m.id },
    avatar(agent, 'sm'),
    h('div', { class: 'bubble', 'aria-label': `${agent.display_name} is responding` },
      h('div', { class: 'msg-head' }, h('strong', { text: agent.display_name }),
        h('span', { class: 'live-tag', text: info.phase === 'input_required' ? 'waiting for you' : 'live' })),
      body));
}

// An image in a posted message: click zooms; where this chat can be written to, a middle-click puts
// "[Attachment #id: name]" at the composer's caret, like a staged thumbnail.
function postedThumb(image) {
  const img = thumb(image);
  if (S.conv && !S.conv.read_only && S.conv.kind !== 'agent_agent') {
    img.dataset.tip = 'Click to zoom · Middle-click to insert a reference';
    B.bindMiddleClick(img, () => {
      insertAttachmentRef({ image, name: image.filename || 'Image' });
      $('compose-body').focus();
    });
  }
  return img;
}

function thumb(image, opts) {
  const url = '/api/v1/attachments/' + Number(image.id);
  const img = h('img', { alt: image.filename || 'Image', loading: 'lazy', width: 120, height: 72 });
  if (opts && opts.onError) img.addEventListener('error', () => opts.onError(img), { once: true });
  img.src = isGuest() ? url + '?passive=1' : url;
  if (MOD.pop) MOD.pop.enhance(img);
  return img;
}

// A re-render (any refresh) must not steal focus from a question card being answered.
function focusMark(box) {
  const ae = document.activeElement;
  if (!ae || !box.contains(ae)) return null;
  const host = ae.closest('.msg[data-msg-id]');
  const card = ae.closest('.md-q');
  if (!host || !card) return null;
  if (ae === card) return { mid: host.getAttribute('data-msg-id'), qi: card.getAttribute('data-q-index'), card: true };
  if (!ae.dataset || !ae.dataset.focus) return null;
  return { mid: host.getAttribute('data-msg-id'), qi: card.getAttribute('data-q-index'), key: ae.dataset.focus,
    start: typeof ae.selectionStart === 'number' ? ae.selectionStart : null, end: ae.selectionEnd };
}

function focusRestore(box, mark) {
  if (!mark) return;
  const cardSel = `.msg[data-msg-id="${CSS.escape(mark.mid)}"] .md-q[data-q-index="${CSS.escape(String(mark.qi))}"]`;
  const el = mark.card ? box.querySelector(cardSel) : box.querySelector(`${cardSel} [data-focus="${CSS.escape(mark.key)}"]`);
  if (!el || el.disabled || el.hidden) return;
  el.focus({ preventScroll: true });
  if (mark.start != null && el.setSelectionRange) { try { el.setSelectionRange(mark.start, mark.end); } catch (_e) { /* ignore */ } }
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

function renderMessages(opts) {
  const box = $('messages');
  const o = opts || {};
  const wasNear = nearBottom(box);
  const top = box.scrollTop;
  const mark = focusMark(box);
  const rowMark = rowFocusMark(box);
  clear(box);
  S.receiptNodes.clear();
  if (!S.conv) {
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
  if (edge) box.append(edge);
  const ctx = { msgs: S.msgs };
  for (const m of all) box.append(messageNode(m, ctx));
  if (S.conv.kind === 'owner_agent' && tail) {
    for (const m of S.msgs) {
      if (m.recipient && m.recipient.kind === 'agent' && m.progress) {
        const n = liveNode(m, ctx);
        if (n) box.append(n);
      }
    }
  }
  S.win.quietUntil = Math.max(S.win.quietUntil, Date.now() + 200);     // our own scrolling below
  if (o.keepTop) {
    box.scrollTop = B.prependScrollTop(o.keepTop.beforeTop, o.keepTop.beforeHeight, box.scrollHeight);
  } else if (o.jumpTo != null && msgNode(o.jumpTo)) {
    scrollToMessage(o.jumpTo, { smooth: false });
  } else if (tail && !o.keep && (o.toBottom || (wasNear && S.conv.mentionReadLimit == null))) {
    box.scrollTop = box.scrollHeight;
    $('new-pill').hidden = true;
  } else {
    box.scrollTop = top;
    if (o.grew && tail) $('new-pill').hidden = false;
  }
  renderLatestPill();
  focusRestore(box, mark);
  rowFocusRestore(box, rowMark);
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
  resumeThreadReads();
  const box = $('messages');
  box.scrollTo({ top: box.scrollHeight, behavior: reducedMotion() ? 'auto' : 'smooth' });
  $('new-pill').hidden = true;
  setTimeout(maybeMarkRead, 300);
});
$('latest-pill').addEventListener('click', () => { resumeThreadReads(); showLatest(); });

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
  try { await api('POST', `/api/v1/admin/messages/${m.id}/retry`, {}); await reloadConv(); }
  catch (e) { window.alert(e.message); }
}

async function cancelMessage(m) {
  $('compose-error').textContent = '';
  try {
    await api('POST', `/api/v1/messages/${m.id}/cancel`, { reason: 'cancelled by the owner' });
  } catch (e) {
    $('compose-error').textContent = e.data && e.data.error === 'message_claimed'
      ? 'Too late to cancel: the agent already picked up this message.' : `Could not cancel: ${e.message}`;
  }
  await reloadConv();
  schedule({ board: true });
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
    [r.progress_phase ? `Progress: ${r.progress_phase.replace('_', ' ')}` : 'Progress', r.progress_updated_at],
    ['Reply received', r.replied_at]];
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
  // Uploads still running for this draft come back as their own placeholders (Send stays disabled).
  for (const item of (S.pendingUploads.get(key) || [])) {
    if (!item.removed && !S.staged.includes(item)) S.staged.push(item);
  }
  $('draft-hint').textContent = d && (d.text || d.attachments.length) ? 'Draft restored' : '';
  autoGrow();
}

function attachmentMeta(img, name) {
  return { id: img.id, filename: img.filename || name, mime_type: img.mime_type, size_bytes: img.size_bytes };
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
  store.drafts.save(key, { text: $('compose-body').value, replyToId: S.replyTo ? S.replyTo.id : null,
    mode: composeMode(), attachments });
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
// iOS keeps the layout viewport (and 100dvh) at full height when the keyboard opens and scrolls the page
// instead, so the header slides off the top and a dark gap opens under the composer. On touch devices
// whose visual viewport becomes much shorter than the layout viewport (not a pinch zoom), the app follows
// the visual viewport: --app-h and --app-top on <html> (CSSOM, never a style attribute) and data-kb="1",
// which the stylesheet turns into a fixed, keyboard-tall shell. Android Chrome resizes the layout itself
// (interactive-widget=resizes-content) and desktops never shrink, so neither ever enters this state.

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

function modeLabel(m) { return m === 'jump' ? 'Jump queue' : 'Queue'; }

// The delivery mode is a two-way toggle (a radio group) when the agent advertises both modes.
function renderModeToggle() {
  const seg = $('compose-mode');
  const modes = S.composeModes || ['queue'];
  const show = !inGroup() && modes.length >= 2;
  seg.hidden = !show;
  if (!show) { clear(seg); return; }
  // Same modes: update the radios in place, so a focused radio keeps focus (and arrow keys keep working).
  const now = Array.from(seg.children).map((b) => b.dataset.mode);
  if (now.join() === modes.join()) {
    for (const b of seg.children) {
      const on = b.dataset.mode === S.composeMode;
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on ? 0 : -1;
    }
    return;
  }
  const hadFocus = seg.contains(document.activeElement);
  clear(seg);
  for (const m of modes) {
    const on = m === S.composeMode;
    seg.append(h('button', { type: 'button', role: 'radio', class: 'seg-btn' + (m === 'jump' ? ' is-jump' : ''),
      'data-mode': m, 'aria-checked': String(on), tabindex: on ? '0' : '-1',
      'data-tip': m === 'jump' ? 'Deliver ahead of queued messages, once the agent is idle' : 'Deliver in order after earlier messages',
      onclick: () => pickMode(m, false) }, modeLabel(m)));
  }
  if (hadFocus) { const b = seg.querySelector('[aria-checked="true"]'); if (b) b.focus(); }
}

function pickMode(m, focus) {
  if (!(S.composeModes || []).includes(m) || inGroup()) return;
  S.composeMode = m;
  S.draftMode = m;
  saveDraft();
  renderModeToggle();
  if (focus) { const b = $('compose-mode').querySelector(`[data-mode="${m}"]`); if (b) b.focus(); }
}

// The mode a send from this composer uses: group chats always queue.
function composeMode() { return inGroup() ? 'queue' : S.composeMode || 'queue'; }

function renderComposer() {
  const ro = !S.conv || S.conv.read_only || S.conv.kind === 'agent_agent';
  $('read-only').hidden = !(S.conv && ro);
  $('read-only').textContent = B.readOnlyNote(S.conv);
  $('composer').hidden = ro;
  if (ro) { closeMention(); return; }
  resolveReply();
  const group = inGroup();
  const agent = recipientAgent();
  // Group chats send in the queue: several recipients may advertise different modes.
  const modes = group ? ['queue'] : (agent && agent.presence && agent.presence.modes) || ['queue'];
  const prev = S.composeMode;
  S.composeModes = modes;
  S.composeMode = group ? 'queue'
    : S.draftMode && modes.includes(S.draftMode) ? S.draftMode : (modes.includes(prev) ? prev : modes[0]);
  renderModeToggle();
  // Group chats always queue and show no control; a DM with one mode shows it as a quiet chip.
  $('compose-mode-static').hidden = group || modes.length >= 2;
  $('compose-mode-static').textContent = modeLabel(modes[0]);
  $('compose-body').placeholder = group ? 'Message the chat, @ to mention (Ctrl+Enter to send)' : 'Write a message (Ctrl+Enter to send)';
  renderRoute();
  if (!group) closeMention();
  const rt = clear($('reply-to'));
  rt.hidden = !S.replyTo;
  if (S.replyTo) {
    const excerpt = S.replyTo.body ? B.plainExcerpt(S.replyTo.body).slice(0, 120) : ((S.replyTo.attachments || []).length ? '[Image]' : '');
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

// "Default: @dario" (no mention: the leader gets it), "To: @alpha @beta", or no recipient at all.
function renderRoute() {
  const el = $('compose-route');
  if (!inGroup()) { el.hidden = true; clear(el); return; }
  const g = groupInfo();
  const replyHandle = S.replyTo && !S.replyTo.pending && S.replyTo.sender && S.replyTo.sender.kind === 'agent'
    ? S.replyTo.sender.handle : null;
  const r = B.groupRoute($('compose-body').value, g.members, g.leaderId, replyHandle);
  const role = S.conv.kind === 'task' ? 'task leader' : 'project manager';
  clear(el);
  el.hidden = false;
  el.dataset.route = r.kind;
  if (r.kind === 'mentions') {
    el.append(h('span', { class: 'route-label', text: 'To:' }), ...r.targets.map((t) => h('span', { class: 'route-who', text: '@' + t.handle })));
    el.dataset.tip = `Only the mentioned agents receive this message (${r.targets.map((t) => t.display_name).join(', ')})`;
  } else if (r.kind === 'leader') {
    el.append(h('span', { class: 'route-label', text: 'Default:' }), h('span', { class: 'route-who', text: '@' + r.leader.handle }));
    el.dataset.tip = `Without an @mention, ${r.leader.display_name} (the ${role}) receives this message`;
  } else {
    el.append(h('span', { class: 'route-label', text: 'No recipient:' }), h('span', { text: '@mention an agent' }));
    el.dataset.tip = `No ${role} to fall back on: mention an agent, or the message is only posted`;
  }
  if (r.unknown.length) el.append(h('span', { class: 'route-unknown', text: r.unknown.map((x) => '@' + x).join(' ') + ' not in this chat' }));
}

function updateMention() {
  const ta = $('compose-body');
  if (!inGroup() || ta.selectionStart !== ta.selectionEnd) { closeMention(); return; }
  const q = B.mentionQuery(ta.value, ta.selectionStart);
  const items = q ? B.mentionCandidates(groupInfo().members, q.query, null, { agentById }) : [];   // all members sorted by load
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
    const live = agentById(p.id) || p;
    list.append(h('li', { id: 'mention-opt-' + i, role: 'option', class: 'mention-item', 'aria-selected': String(i === m.sel),
      'data-handle': p.handle,
      onpointerdown: (ev) => { ev.preventDefault(); pickMention(i); },
      onmousemove: () => { if (m.sel !== i) { m.sel = i; renderMention(); } } },
    avatar(p, 'xs', { status: presenceDot(live) }),
    h('span', { class: 'mention-name', text: p.display_name }),
    h('span', { class: 'mention-handle', text: '@' + p.handle }),
    loadBadges(live),
    p.id === g.leaderId ? h('span', { class: 'mention-tag', text: S.conv.kind === 'task' ? 'leader' : 'manager' }) : null));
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
  const text = `${n} agent${n === 1 ? '' : 's'} to mention, ${m.items[m.sel].display_name} selected`;
  if ($('mention-status').textContent !== text) $('mention-status').textContent = text;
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

// Middle-click on an uploaded thumbnail: "[Attachment #id: name]" at the caret, then keep typing.
function insertAttachmentRef(item) {
  if (!item.image) return;                          // still uploading
  B.insertAtSelection($('compose-body'), B.attachmentRef(item.image, item.name));
  autoGrow();
  saveDraft();
  renderImages();
}

function setAttachTip(text) {
  $('compose-attach-tip').setAttribute('data-tip', text);
  $('compose-attach').setAttribute('aria-label', text);
}

// A restored image that fails to load is only dropped when the server says it is gone (404 or
// 410); network errors and 5xx keep it in the draft with a retry.
async function attachmentStatus(id) {
  try {
    const r = await fetch(passiveRead('/api/v1/attachments/' + Number(id)), { credentials: 'same-origin', cache: 'no-store' });
    return r.status;
  } catch (_e) { return 0; }
}

async function onDraftImageError(item, img) {
  // Ignore thumbnails a re-render already replaced, and check each item once at a time.
  if ((img && !img.isConnected) || item.checking || item.removed) return;
  item.checking = true;
  const status = await attachmentStatus(item.image.id);
  item.checking = false;
  if (status === 404 || status === 410) {
    item.removed = true;
    const i = S.staged.indexOf(item);
    if (i !== -1) S.staged.splice(i, 1);
    removeFromStoredDraft(item.draftKey, item.image.id);
    if (draftKey() === item.draftKey) {
      renderImages();
      $('compose-error').textContent = `${item.name} is no longer on the server and was removed from the draft.`;
    }
    return;
  }
  item.broken = true;
  if (S.staged.includes(item)) renderImages();
}

// Images: the DM agent must accept them; in a group chat every recipient of this message must.
function imagesAllowed() {
  // Guest snapshots omit agent capabilities. The shared upload route validates the chat grant.
  if (isGuest()) return inGroup() && !S.conv.read_only;
  if (!inGroup()) return supportsImages(recipientAgent());
  const g = groupInfo();
  const replyHandle = S.replyTo && !S.replyTo.pending && S.replyTo.sender && S.replyTo.sender.kind === 'agent'
    ? S.replyTo.sender.handle : null;
  const r = B.groupRoute($('compose-body').value, g.members, g.leaderId, replyHandle);
  return r.targets.length > 0 && r.targets.every((t) => supportsImages(agentById(t.id)));
}

function renderImages() {
  const allowed = imagesAllowed();
  const group = inGroup();
  const note = $('compose-image-note');
  const attach = $('compose-attach');
  // aria-disabled keeps the control focusable, so keyboard and touch users still get the tooltip.
  attach.setAttribute('aria-disabled', String(!allowed || S.sending));
  setAttachTip(allowed ? `Attach image (up to ${B.mbLabel(B.attachmentLimit(S.board && S.board.settings))})`
    : group ? 'Text only: every recipient must accept images' : 'Text only: this agent does not accept images');
  // Staged or restored images stay in the draft; they just cannot be sent while images are off.
  note.hidden = !(S.conv && !allowed && S.staged.length);
  note.textContent = group ? 'A recipient of this message does not accept images. Remove them or change the @mentions.'
    : 'This agent does not accept images right now. Remove them or send when it does.';
  const strip = clear($('compose-attachments'));
  for (const item of S.staged) {
    let tile;
    if (!item.image) tile = h('span', { class: 'staged-uploading', text: 'Uploading…' });
    else if (item.broken) {
      tile = h('button', { type: 'button', class: 'staged-uploading staged-retry', 'data-tip': `${item.name} could not be loaded`,
        onclick: () => { item.broken = false; renderImages(); } }, 'Could not load. Retry');
    } else {
      tile = thumb(item.image, { onError: item.restored ? (img) => onDraftImageError(item, img) : null });
      tile.dataset.tip = 'Click to zoom · Middle-click to insert a reference';
      B.bindMiddleClick(tile, () => insertAttachmentRef(item));
    }
    strip.append(h('div', { class: 'staged-image', 'data-attachment-id': item.image ? item.image.id : null }, tile,
      h('button', { type: 'button', class: 'remove', disabled: S.sending, 'aria-label': 'Remove ' + item.name,
        onclick: () => {
          item.removed = true;
          S.staged.splice(S.staged.indexOf(item), 1);
          saveDraft();
          renderImages();
        } }, '×')));
  }
  $('compose-send').disabled = S.sending || S.staged.some((item) => !item.image) || (!allowed && S.staged.length > 0)
    || !($('compose-body').value.trim() || S.staged.length);
  renderFitChip();
}

async function stageImages(files) {
  const error = $('compose-error');
  if (!S.conv || S.conv.read_only || !imagesAllowed()) {
    error.textContent = inGroup() ? 'Image sending is off: a recipient of this message is text only.'
      : 'Image sending is disabled for this agent (text only).';
    return;
  }
  if (S.sending) return;
  error.textContent = '';
  const staged = S.staged;
  const settings = S.board.settings || {};
  if (staged.length + files.length > (settings.max_attachments_per_message || 4)) {
    error.textContent = 'You can attach up to ' + (settings.max_attachments_per_message || 4) + ' images.';
    return;
  }
  const key = draftKey();
  for (const file of files) {
    const limit = B.attachmentLimit(settings);         // 10 MB at most
    if (!file.size) { error.textContent = `${file.name} is empty.`; continue; }
    if (file.size > limit) { error.textContent = `${file.name} exceeds the ${B.mbLabel(limit)} attachment limit.`; continue; }
    const item = { name: file.name, token: clientId(), draftKey: key };
    staged.push(item);
    trackUpload(item);
    renderImages();
    const uploadPath = '/api/v1/attachments' + (isGuest() ? '?conversation_id=' + S.conv.id : '');
    api('POST', uploadPath, file, { 'X-Filename': encodeURIComponent(file.name) })
      .then((r) => {
        item.image = r.attachment;
        untrackUpload(item);
        if (item.removed) return;
        if (draftKey() === item.draftKey) {             // on that chat now (even after A -> B -> A)
          if (!S.staged.includes(item)) S.staged.push(item);
          saveDraft();
        } else {
          addToStoredDraft(item.draftKey, item);         // the owner moved on: keep it in that draft
        }
      })
      .catch((e) => {
        untrackUpload(item);
        if (draftKey() === item.draftKey && S.staged.includes(item)) {
          S.staged.splice(S.staged.indexOf(item), 1);
          error.textContent = e.name === 'AbortError' ? '' : e.message;
        }
      }).finally(() => { if (draftKey() === item.draftKey) renderImages(); });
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
    if (!imagesAllowed()) {
      const note = $('compose-image-note');   // touch screens have no hover: say it in the composer too
      note.textContent = inGroup() ? 'Text only: every recipient must accept images' : 'Text only: this agent does not accept images';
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
  const modes = S.composeModes || [];
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(ev.key) || modes.length < 2) return;
  ev.preventDefault();
  const i = modes.indexOf(S.composeMode);
  const step = ev.key === 'ArrowLeft' || ev.key === 'ArrowUp' ? -1 : 1;
  pickMode(modes[(i + step + modes.length) % modes.length], true);
});
window.addEventListener('resize', autoGrow);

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
  if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
    closeMention();
    ev.preventDefault();
    if (!$('compose-send').disabled) $('composer').requestSubmit();
    return;
  }
  // Up in an empty box enters the thread at the newest message (keyboard route, section 8).
  if (ev.key === 'ArrowUp' && !ev.shiftKey && !ev.altKey && !ev.ctrlKey && !ev.metaKey && $('compose-body').value === '') {
    const rows = threadRows();
    if (rows.length) { ev.preventDefault(); focusRow(rows[rows.length - 1]); }
    else if ($('task-strip').getClientRects().length) { ev.preventDefault(); $('task-strip').focus(); }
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
  const agent = group ? null : recipientAgent();
  if (!group && !agent) return;
  // Sending the same text again after a failure retries that message (same client id).
  const failed = S.optimistic.find((x) => x.local === 'send_failed' && x.body === $('compose-body').value && !S.staged.length
    && (group ? x.group && x.conversation_id === S.conv.id : x.agent_id === agent.id));
  if (failed) { retrySend(failed); return; }
  // A group message is routed by the server (@mentions or the leader); a DM names its agent.
  const entry = Object.assign(baseEntry(composeMode()), group
    ? { group: true, recipient: null, agent_id: null }
    : { recipient: { id: agent.id, kind: 'agent', display_name: agent.display_name }, agent_id: agent.id });
  S.optimistic.push(entry);
  if (S.win.hasAfter) showLatest();          // reading an older window: the sent message belongs at the tail
  sendEntry(entry);
});

// The fields every optimistic send shares.
function baseEntry(mode) {
  return {
    local: 'sending', id: null, client_msg_id: clientId(), client_sent_at: now(), body: $('compose-body').value,
    attachment_ids: S.staged.map((item) => item.image.id), attachments: S.staged.map((item) => item.image),
    mode, reply_to_id: S.replyTo ? S.replyTo.id : null,
    reply_to: S.replyTo ? { id: S.replyTo.id, sender_name: S.replyTo.sender ? S.replyTo.sender.display_name : '',
      excerpt: B.plainExcerpt(S.replyTo.body || '').slice(0, 160) } : null,
    created_at: now(), sender: { id: S.me.principal_id, kind: isGuest() ? 'guest' : 'owner', display_name: S.me.display_name || 'You' },
    conversation_id: S.conv.id, draftKey: draftKey(),
  };
}

async function sendEntry(entry) {
  const thread = S.conv, readLimit = thread?.mentionReadLimit;
  entry.local = 'sending';
  S.sending = true;
  renderMessages({ toBottom: true });
  renderImages();
  const payload = { body: entry.body, mode: entry.mode, attachment_ids: entry.attachment_ids,
    client_msg_id: entry.client_msg_id, client_sent_at: entry.client_sent_at };
  try {
    // Group chats post to the conversation (the server routes by @mention or to the leader);
    // a reply keeps its reply_to in any conversation.
    const r = entry.reply_to_id
      ? await api('POST', `/api/v1/messages/${entry.reply_to_id}/reply`, payload)
      : entry.group ? await api('POST', `/api/v1/conversations/${entry.conversation_id}/messages`, payload)
        : await api('POST', '/api/v1/messages', Object.assign({ to: entry.agent_id }, payload));
    S.optimistic.splice(S.optimistic.indexOf(entry), 1);
    // Clear the composer and the draft only after the server accepted the message.
    if (store && entry.draftKey) {
      const convKey = store.drafts.key({ convId: r.message.conversation_id });
      store.drafts.migrate(entry.draftKey, convKey);
    }
    const sameConv = S.conv && ((S.conv.id != null && S.conv.id === r.message.conversation_id)
      || (S.conv.pendingTo && S.conv.pendingTo.id === entry.agent_id));
    if (sameConv && $('compose-body').value === entry.body) {
      $('compose-body').value = '';
      $('draft-hint').textContent = '';
      S.staged = [];
      S.replyTo = null;
    }
    S.sending = false;
    // The message is accepted; a failed list refresh must not turn it into "Not sent".
    try { if (await loadConvs()) renderConvList(); } catch (_e) { schedule({ convs: true }); }
    if (sameConv && S.conv === thread && S.conv.id == null) {
      S.conv.id = r.message.conversation_id;
      S.conv.pendingTo = null;
      S.view.selectedConvId = S.conv.id;
      S.view.pendingAgentId = null;
      saveView();
    }
    if (sameConv) await refreshAfterSend(thread, readLimit);
  } catch (e) {
    entry.local = 'send_failed';
    entry.local_error = e.status ? e.message : 'network error';
    S.sending = false;
    $('compose-error').textContent = `Not sent: ${entry.local_error}. Your text is still in the box.`;
    renderMessages({ toBottom: true });
  } finally {
    S.sending = false;
    renderComposer();
  }
}

function retrySend(entry) {
  $('compose-error').textContent = '';
  sendEntry(entry);
}

function discardSend(entry) {
  S.optimistic.splice(S.optimistic.indexOf(entry), 1);
  $('compose-error').textContent = '';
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
  return { in_progress: 'info', in_review: 'info', blocked: 'bad', done: 'ok' }[status] || '';
}

// --- Stage 4C: project and task group chats --------------------------------------------------

function openGroupChat(convId) {
  if (convId == null || !S.convs.some((c) => c.id === convId)) {
    toast('This chat is not ready yet. Try again in a moment.', 'bad');
    schedule({ convs: true });
    return;
  }
  openConv(convId, { user: true, reveal: true });     // explicit, from Projects: a hidden project comes back
}

// A chat button for a project or task: the chat icon, an optional label and the unread count.
function chatButton(convId, name, opts) {
  if (isGuest() && !S.convs.some(c => c.id === convId)) return null;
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
  for (const k of ['done', 'in_review', 'in_progress', 'blocked', 'cancelled']) {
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
  S.memoryCollapsed.clear();
  projectMemory.panel = null;
}

function memoryRow(entry) {
  const author = entry.author;
  const editor = entry.updated_by || author;
  const identity = S.board.owner?.id === editor.id ? { ...S.board.owner, kind: 'owner' } : agentById(editor.id);
  const person = { ...identity, ...editor };
  const revised = entry.version > 1;
  const date = revised ? entry.updated_at || entry.created_at : entry.created_at;
  const who = person.display_name || person.handle;
  const originalAuthor = revised && editor.id !== author.id ? ' (added by ' + (author.display_name || author.handle) + ')' : '';
  const tip = (revised ? 'Revised by ' : 'Added by ') + who + ', ' + fullTime(date) + originalAuthor;
  const proposed = entry.status === 'proposed';
  return h('li', { class: 'proj-mem-row' + (proposed ? ' proposed' : '') },
    avatar(person, 'xs', { title: tip }),
    h('span', { class: 'proj-mem-text', text: entry.body }),
    h('span', { class: 'proj-mem-meta', 'data-tip': tip },
      proposed ? h('span', { class: 'pill warn', text: 'Proposed' }) : null,
      who + ' · ', agoNode(date)));
}

function setMemoryOpen(panel) {
  const collapsed = S.memoryCollapsed.get(panel.id);
  const open = collapsed == null ? mqDesktop.matches && panel.hasRows : !collapsed;
  panel.toggle.setAttribute('aria-expanded', String(open));
  panel.body.hidden = !open;
}

function paintMemory(panel) {
  const item = projectMemory.cache.get(panel.id);
  const data = item?.data;
  const entries = data?.entries || [];
  const active = entries.filter(e => e.status === 'active');
  const proposed = entries.filter(e => e.status === 'proposed' && (data.can_curate || e.author?.id === S.me?.principal_id));
  panel.hasRows = !!(active.length || proposed.length);
  const top = panel.list.scrollTop;
  panel.count.replaceChildren();
  if (panel.hasRows) {
    panel.count.append(h('span', { class: 'proj-mem-badge', 'data-tip': active.length + ' active, ' + proposed.length + ' proposed', text: String(active.length) }));
    if (proposed.length) panel.count.append(h('span', { class: 'proj-mem-proposals', text: '· ' + proposed.length + ' proposed' }));
  }
  panel.usage.replaceChildren();
  if (item?.error) {
    const retrying = !!projectMemory.request;
    panel.statusText.textContent = retrying ? 'Loading project memory… ' : 'Could not load project memory. ';
    panel.retry.setAttribute('aria-disabled', String(retrying));
    if (!panel.retry.parentNode) panel.status.append(panel.statusText, panel.retry);
    panel.status.hidden = false;
  } else {
    if (document.activeElement === panel.retry) panel.toggle.focus({ preventScroll: true });
    panel.status.hidden = true;
    panel.status.replaceChildren();
  }
  if (!data && !item?.error) {
    panel.usage.append(h('span', { class: 'proj-mem-loading', role: 'status', text: 'Loading project memory…' }));
  }
  if (data) {
    const used = data.used * 100 / data.cap;
    const amount = data.used.toLocaleString('en-US') + ' / ' + data.cap.toLocaleString('en-US') + ' chars';
    panel.usage.append(meter('', used, amount, { inline: true, cls: used >= 95 ? 'bad' : used >= 80 ? 'warn' : 'accent', ariaLabel: amount }));
  }
  panel.list.replaceChildren(...active.concat(proposed).map(memoryRow));
  panel.list.hidden = !panel.hasRows;
  panel.empty.hidden = panel.hasRows || (!data && !!item?.error);
  panel.empty.textContent = data ? 'No notes yet.' : 'Loading project memory…';
  setMemoryOpen(panel);
  panel.list.scrollTop = top;
}

function projectMemorySection(p) {
  let panel = projectMemory.panel;
  if (panel?.id !== p.id) {
    cancelMemoryRequest();
    const count = h('span', { class: 'proj-mem-count' });
    const usage = h('span', { class: 'proj-mem-usage' });
    const id = 'project-memory-' + p.id;
    const toggle = h('button', { type: 'button', class: 'proj-mem-toggle', 'aria-controls': id,
      onclick: () => {
        S.memoryCollapsed.set(p.id, toggle.getAttribute('aria-expanded') === 'true');
        setMemoryOpen(panel);
      } }, icon('chevron', 14), h('strong', { text: 'Memory' }), count, usage);
    const status = h('div', { class: 'proj-mem-status', role: 'status' });
    const statusText = document.createTextNode('');
    const retry = h('button', { type: 'button', class: 'quiet proj-mem-retry', text: 'Retry',
      onclick: () => { if (!projectMemory.request) invalidateProjectMemory(p.id); } });
    const list = h('ul', { class: 'proj-mem-list' });
    const empty = h('p', { class: 'proj-mem-empty', text: 'No notes yet.' });
    const hint = h('p', { class: 'proj-mem-hint' });
    const body = h('div', { id }, list, empty, hint);
    const section = h('section', { class: 'proj-memory', 'aria-label': 'Project memory' }, toggle, status, body);
    panel = { id: p.id, section, toggle, count, usage, status, statusText, retry, list, empty, hint, body };
    projectMemory.panel = panel;
    paintMemory(panel);
  }
  panel.hint.textContent = p.pm ? 'Read-only. To change a note, ask the PM (' + p.pm.display_name + ') in the project chat.'
    : 'Read-only. To change a note, ask in the project chat.';
  return panel.section;
}

function invalidateProjectMemory(id) {
  for (const [pid, item] of projectMemory.cache) {
    if (id == null || id === pid) item.dirty = true;
  }
  if (id == null || id === projectMemory.panel?.id) {
    cancelMemoryRequest();
    syncProjectMemory();
  }
}

async function syncProjectMemory() {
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
  return { task: task ? task.dataset.taskId : null, card: card ? card.dataset.projectId : null,
    act: ae.dataset.act || null, tag: ae.tagName, cls: ae.className, label: ae.textContent };
}

function projectsFocusRestore(root, mark) {
  if (!mark || (document.activeElement && document.activeElement !== document.body)) return;
  const host = mark.task ? root.querySelector(`.task[data-task-id="${CSS.escape(mark.task)}"]`)
    : mark.card ? root.querySelector(`.proj-card[data-project-id="${CSS.escape(mark.card)}"]`) : null;
  if (!host) return;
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

function renderProjects() {
  if (!S.board) return;
  const mark = projectsFocusMark($('projects'));
  const oldPanel = projectMemory.panel;
  const memoryFocus = oldPanel && oldPanel.section.contains(document.activeElement) ? document.activeElement : null;
  const memoryScroll = oldPanel?.list.scrollTop;
  const root = clear($('projects'));
  const projects = S.board.projects || [];
  const filter = S.view.projectStatusFilter;
  const list = h('div', { class: 'proj-list' },
    h('div', { class: 'proj-toolbar' }, h('h2', { class: 'pane-title', text: 'Projects' }),
      addButton('New project', () => openProjectDialog(null))),
    h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter projects by status' },
      [['all', 'All']].concat(PROJECT_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter',
        'aria-pressed': String(filter === k), onclick: () => { S.view.projectStatusFilter = k; saveView(); renderProjects(); } }, label))));
  const shown = projects.filter((p) => filter === 'all' || p.status === filter);
  if (!shown.length) list.append(h('p', { class: 'list-empty', text: projects.length ? 'No projects with this status.' : isGuest() ? 'No projects are shared with you yet.' : 'No projects yet.' }));
  for (const p of shown) {
    const counts = taskCounts(p);
    const active = S.view.activeProjectId === p.id;
    // The card opens the project (click, or Enter on its main button); the chat button and a
    // middle-click open the project chat.
    const card = h('div', { class: 'proj-card' + (active ? ' active' : ''), 'data-project-id': p.id,
      'data-tip': p.conversation_id != null ? 'Click for tasks · Middle-click for the project chat' : null,
      onclick: () => { S.view.activeProjectId = p.id; S.view.projectView = 'detail'; saveView(); renderProjects(); renderTabs(); } },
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
  const detail = h('div', { class: 'proj-detail' });
  const p = activeProject();
  if (!p) {
    detail.append(h('div', { class: 'conv-empty-state' }, h('div', {},
      h('h2', { class: 'pane-title', text: 'Projects and tasks' }),
      h('p', { text: isGuest() ? 'Choose a project to see its tasks.' : 'Choose a project to see its tasks, or create one.' }))));
  } else {
    detail.append(projectDetail(p));
  }
  root.append(list, detail);
  root.dataset.view = S.view.projectView === 'detail' && p ? 'detail' : 'list';
  if (oldPanel?.section.isConnected) {
    oldPanel.list.scrollTop = memoryScroll;
    if (memoryFocus?.isConnected) memoryFocus.focus({ preventScroll: true });
  }
  syncProjectMemory();
  projectsFocusRestore(root, mark);
  syncOpenHistory();
}

function guestTaskNote(p) {
  return isGuest() && p.access === 'task' ? h('span', { class: 'muted', text: 'Only the tasks shared with you' }) : null;
}

function projectDetail(p) {
  const tf = S.view.taskStatusFilter;
  const counts = taskCounts(p);
  const frag = document.createDocumentFragment();
  frag.append(h('div', { class: 'proj-head' },
    h('div', { class: 'proj-head-top' },
      h('button', { type: 'button', class: 'proj-back conv-back quiet', 'aria-label': 'Back to projects',
        onclick: () => { S.view.projectView = 'list'; saveView(); renderTabs(); } }, icon('back', 18)),
      projectAvatar(p, 'md'), h('h2', { class: 'pane-title', text: p.name }), projectPill(p.status),
      chatButton(p.conversation_id, `${p.name} project`, { cls: 'ghost', text: 'Project chat' }),
      isGuest() && p.access === 'task' ? null : favorites.button('project', p.id, p.name),
      isGuest() ? null : h('button', { type: 'button', class: 'ghost', onclick: () => openProjectDialog(p) }, 'Edit project')),
    guestTaskNote(p), p.description ? h('div', { class: 'msg-body' }, renderBody(p.description)) : null,
    h('div', { class: 'people' },
      h('span', { class: 'project-manager' }, p.pm ? 'Manager' : null, projectManager(p.pm)),
      h('span', { class: 'project-members' }, `Members (${p.members.length})`, projectMemberRow(p, 6))),
    countBar(counts)));
  if (S.role === 'owner') frag.append(projectMemorySection(p));
  frag.append(h('div', { class: 'proj-toolbar' },
    h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter tasks by status' },
      [['all', 'All']].concat(TASK_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter',
        'aria-pressed': String(tf === k), onclick: () => { S.view.taskStatusFilter = k; saveView(); renderProjects(); } },
        label + (k === 'all' ? '' : ` ${counts[k] || 0}`)))),
    addButton('New task', () => openTaskDialog(p, null),
      p.members.length ? null : 'Add members before creating tasks')));
  // Task #33 (William): the most recently active task first, whatever its status (the filter chips narrow it).
  const tasks = p.tasks.filter((t) => tf === 'all' || t.status === tf)
    .sort(byTaskActivity);
  const list = h('div', { class: 'tasks' });
  if (!tasks.length) list.append(h('p', { class: 'list-empty', text: p.tasks.length ? 'No tasks with this status.' : 'No tasks yet.' }));
  for (const t of tasks) {
    const statusSel = isGuest() ? h('span', { class: 'pill ' + taskStatusCls(t.status), text: stateLabel(TASK_STATES, t.status) }) : h('select', { 'data-focus': `task-status-${t.id}`, 'aria-label': `Status of ${t.title}`, onchange: (ev) => changeTaskStatus(p, t, ev.target) },
      TASK_STATES.map(([k, label]) => h('option', { value: k, selected: t.status === k, text: label })));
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
  return frag;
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
let conflictTask = null;
let taskProject = null;

function openProjectDialog(p) {
  editingProject = p;
  $('project-dialog-title').textContent = p ? 'Edit project' : 'New project';
  $('pf-submit').textContent = p ? 'Save project' : 'Create project';
  $('pf-name').value = p ? p.name : '';
  $('pf-desc').value = p ? (p.description || '') : '';
  const statusSel = clear($('pf-status'));
  PROJECT_STATES.forEach(([k, label]) => statusSel.append(h('option', { value: k, selected: (p ? p.status : 'active') === k, text: label })));
  statusSel.disabled = !p;
  const agents = (S.board.agents || []).filter((a) => a.status === 'admitted');
  setMemberPicker('pf-members', agents, p?.members || [], p?.pm_principal_id, false);
  paintProjectAvatarRow();
  $('pf-error').textContent = '';
  $('project-dialog').showModal();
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

$('project-form').addEventListener('keydown', (ev) => {
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing || $('pf-avatar-row').hidden) return;
  const id = ev.target.id;
  const next = ev.key === 'ArrowDown' ? (id === 'pf-name' ? $('pf-avatar') : id === 'pf-avatar' ? $('pf-desc') : null)
    : ev.key === 'ArrowUp' && id === 'pf-avatar' ? $('pf-name') : null;
  if (next) { ev.preventDefault(); next.focus(); }
});

// Back from the avatar editor to Edit project: its preview shows the saved avatar, focus on the button.
$('avatar-dialog').addEventListener('close', () => {
  if (AV.kind !== 'project' || $('avatar-dialog').open || !$('project-dialog').open) return;
  paintProjectAvatarRow();
  $('pf-avatar').focus();
});

$('project-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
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

function openTaskDialog(p, t, preset) {
  taskDialogSeq += 1;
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
  setMemberPicker('tf-assignees', p.members, t?.assignees || [], t ? taskLeaderId(t) : null, !!t);
  $('tf-error').textContent = '';
  $('task-dialog').showModal();
  if (preset && preset.status === 'blocked') $('tf-blocked').focus(); else $('tf-title').focus();
}

$('tf-status').addEventListener('change', syncBlockedField);

$('task-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const { ids, lead } = memberPickers.get('tf-assignees');
  if (!ids.length) { $('tf-error').textContent = 'Select at least one project member.'; return; }
  if (lead == null || !ids.includes(lead)) { $('tf-error').textContent = 'Choose a new leader'; return; }
  const body = { title: $('tf-title').value.trim(), description: $('tf-desc').value.trim() || null,
    status: $('tf-status').value, priority: Number($('tf-priority').value), assignee_ids: ids,
    leader_principal_id: lead };
  if (!body.title) { $('tf-error').textContent = 'Enter a task title.'; return; }
  if (body.status === 'blocked') body.blocked_reason = $('tf-blocked').value.trim() || null;
  const seq = taskDialogSeq;
  const task = editingTask;
  const project = taskProject;
  try {
    if (task) {
      await api('PATCH', `/api/v1/tasks/${task.id}`, Object.assign({ expected_version: editingTaskVersion }, body));
    } else {
      await api('POST', `/api/v1/projects/${project.id}/tasks`, body);
    }
    schedule({ board: true });
    if (seq === taskDialogSeq) $('task-dialog').close();     // never closes a dialog opened since
  } catch (e) {
    if (seq !== taskDialogSeq) return;
    if (e.data && e.data.error === 'version_conflict') await showTaskConflict(seq);
    else $('tf-error').textContent = e.message;
  }
});
$('task-dialog').addEventListener('close', () => { taskDialogSeq += 1; });

// --- Stage 5F: task timeline ---------------------------------------------------------------
// A task card shows its current work (the newest timeline row) and a History button; the History
// dialog reads the whole timeline (GET /tasks/<id>/history) and keeps it live through SSE "project"
// events for that task. It only reads: agents write the timeline (POST /tasks/<id>/history).

const TH = { taskId: null, projectId: null, title: '', entries: [], people: [], load: 0, abort: null, loading: false, error: '',
  timer: null, loadedOnce: false, fromChat: false };

// The session ended: drop every trace of the open timeline and close it without returning focus to the card.
function endTaskHistory() {
  if (TH.abort) TH.abort.abort();
  clearTimeout(TH.timer);
  TH.load += 1;
  Object.assign(TH, { taskId: null, projectId: null, title: '', entries: [], people: [], abort: null, loading: false, error: '',
    loadedOnce: false });
  clear($('th-list'));
  $('th-task').textContent = '';
  $('th-status').textContent = '';
  if ($('task-history-dialog').open) $('task-history-dialog').close();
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
  if (ev.key !== 'ArrowDown' || ev.shiftKey || ev.altKey || ev.ctrlKey || ev.metaKey) return;
  ev.preventDefault();
  const first = threadRows()[0];
  if (first) focusRow(first); else focusComposer();
});

function openTaskHistory(p, t, fromChat = false) {
  if (TH.abort) TH.abort.abort();
  TH.load += 1;
  Object.assign(TH, { taskId: t.id, projectId: p.id, title: t.title, entries: [], people: [], loading: true, error: '', abort: null,
    loadedOnce: false, fromChat });
  $('th-task').textContent = `${t.title} · ${p.name}`;
  renderTaskHistory();
  $('task-history-dialog').showModal();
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
    const r = await api('GET', passiveRead(`/api/v1/tasks/${tid}/history`, passive), undefined, {}, { signal: ctl.signal });
    if (seq !== TH.load || tid !== TH.taskId || !$('task-history-dialog').open) return;
    TH.entries = r.history || [];
    TH.people = r.people || [];
    TH.error = '';
  } catch (e) {
    if (e.name === 'AbortError' || seq !== TH.load || tid !== TH.taskId) return;
    if (isGuest() && (e.status === 403 || e.status === 404)) { endTaskHistory(); return; }
    TH.error = e.status === 404 ? 'This task no longer exists.' : `Could not load the history: ${e.message || 'network error'}`;
  }
  TH.loading = false;
  TH.abort = null;
  renderTaskHistory();
  if (!TH.error) syncOpenHistory(false);                // the board moved on while this read was out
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

// Only the timeline list is redrawn. On the first load, or when the reader is at the newest entry, it
// shows the newest entry; a reader who scrolled up keeps their place.
function renderTaskHistory() {
  const box = $('th-list');
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
  const top = box.scrollTop;
  clear(box);
  const items = B.timeline(TH.entries);
  const merged = historyPeopleState();
  const fresh = (p) => (p && p.id != null && merged.byId.get(String(p.id))) || agentById(p && p.id) || p;
  box.setAttribute('aria-busy', TH.loading && !items.length ? 'true' : 'false');
  if (!items.length) {
    box.append(h('li', { class: 'th-empty', text: TH.loading ? 'Loading the timeline…' : TH.error ? ''
      : 'No history yet. This task predates the timeline; changes and milestones from now on appear here.' }));
  }
  for (const { entry: e, current } of items) {
    // Task #21: who did the work, as avatars on the rail (named in the byline); who posted it, on the right
    // of the byline, only when that is not simply the one worker. Task #46 resolves latest avatars + retired state.
    const ppl = B.entryPeople(e);
    const workers = ppl.workers.map(fresh);
    const poster = ppl.poster ? fresh(ppl.poster) : null;
    const posterRetired = poster ? personRetired(poster) : false;
    box.append(h('li', { class: 'th-item is-' + e.kind + (current ? ' is-current' : ''), 'data-history-id': e.id,
      'aria-current': current ? 'step' : null },
    h('span', { class: 'th-who' + (workers.length > 1 ? ' is-many' : ''), 'aria-hidden': 'true' },
      workers.length ? workers.slice(0, 3).map((w) => avatar(w, 'sm', { retired: personRetired(w) })) : h('span', { class: 'th-dot' })),
    h('div', { class: 'th-body' },
      h('div', { class: 'th-meta' },
        current ? h('span', { class: 'pill info th-current', text: 'Current' }) : null,
        h('span', { class: 'pill th-kind-pill', text: B.historyKindLabel(e.kind) }),
        e.status ? h('span', { class: 'th-status', text: stateLabel(TASK_STATES, e.status) }) : null,
        h('time', { datetime: new Date((e.created_at || 0) * 1000).toISOString(), 'data-tip': fullTime(e.created_at),
          text: fullTime(e.created_at) })),
      h('p', { class: 'th-summary' }, ...renderHistoryText(e.summary, merged.list)),
      // A handoff saved with a note or other changes is its own line, from the row's data (Task #21 QA).
      B.handoffLine(e) ? h('p', { class: 'th-handoff' }, ...renderHandoffNodes(e.handoff, fresh)) : null,
      e.detail ? h('p', { class: 'th-detail' }, ...renderHistoryText(e.detail, merged.list)) : null,
      workers.length || (ppl.showPoster && poster) ? h('div', { class: 'th-byline' },
        workers.length ? h('span', { class: 'th-workers' }, ...renderWorkerNames(workers)) : null,
        ppl.showPoster && poster ? h('span', { class: 'th-posted' + (posterRetired ? ' is-retired' : ''),
          'data-tip': posterRetired ? `${personLabel(poster)} (Retired)` : null },
        h('span', { class: 'th-posted-label', text: 'Posted by' }),
        avatar(poster, 'xs', { retired: posterRetired }),
        h('span', { class: 'th-poster-name', text: personLabel(poster) })) : null)
        : null)));
  }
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
  if (isGuest() && !historyTask()) { endTaskHistory(); return; }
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

$('task-history-dialog').addEventListener('close', () => {
  // The close event is queued: when the dialog was already reopened (another task's History right after
  // Escape), this event belongs to the previous opening and must not touch the new one.
  if ($('task-history-dialog').open) return;
  const tid = TH.taskId;
  if (TH.abort) TH.abort.abort();
  TH.load += 1;
  clearTimeout(TH.timer);
  Object.assign(TH, { taskId: null, projectId: null, abort: null, loading: false, loadedOnce: false });
  // Back to the card's History button (the card may have been redrawn while the dialog was open).
  const back = TH.fromChat ? (tid != null && $('task-strip').dataset.taskId === String(tid) ? $('task-strip') : null)
    : tid != null ? document.querySelector(`.task[data-task-id="${tid}"] [data-act="history"]`) : null;
  if (back) back.focus();
});

// Keyboard route (Tab never moves focus on this board): the dialog opens on the timeline, where Up, Down,
// PageUp, PageDown, Home and End scroll it; Down at its end (or from anywhere below) reaches Close, Up from
// Close returns to the timeline; Escape closes and returns to the card's History button.
$('task-history-dialog').addEventListener('keydown', (ev) => {
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp')) return;
  const list = $('th-list');
  const close = $('task-history-dialog').querySelector('[data-close]');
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
  try {
    if (await loadBoard()) { renderAgents(); renderProjects(); renderSenate(); }   // else a newer board is already in
  } catch (e) {
    if (seq === taskDialogSeq) $('tf-error').textContent = `This task changed elsewhere and the latest version could not be loaded: ${e.message}`;
    return;
  }
  if (seq !== taskDialogSeq) return;          // the owner moved on to another task meanwhile
  const latest = editingTask && findTask(editingTask.id);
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

document.querySelectorAll('dialog [data-close]').forEach((b) => b.addEventListener('click', () => b.closest('dialog').close()));

// =============================================================================
// Senate: Consul, invites, pools, server storage
// =============================================================================

function listRow(...kids) { return h('div', { class: 'list-row' }, ...kids); }

function renderSenate() {
  if (isGuest()) return;
  if (!S.board) return;
  renderSenateTabs();
  renderRoleBadges();
  syncGovNav();
  renderConsul();
  renderSenators();
  renderRoles();
  renderControl();
  renderAdmin();
  renderStorage(S.board.server_storage);
}

// Role badge edits stay in the preview until the owner saves them.
const BADGE_FIELDS = { face: 'Face color', ink: 'Glyph color', rim: 'Edge color' };
const badgeDrafts = new Map();
let badgeFormKey = '';
let savingBadge = false;

function renderRoleBadges() {
  const badges = S.board && S.board.role_badges;
  $('role-badge-section').hidden = !badges || !MOD.av || !MOD.av.setRoleBadges;
  if ($('role-badge-section').hidden) return;
  const role = $('badge-role').value;
  const draft = badgeDrafts.get(role) || badges[role];
  const key = JSON.stringify([role, draft, badges[role], savingBadge, effectiveTheme()]);
  if (key === badgeFormKey) return;
  badgeFormKey = key;
  const glyph = $('badge-glyph');
  if (!glyph.options.length) {
    for (const value of MOD.av.badgeGlyphs) glyph.append(h('option', { value, text: value[0].toUpperCase() + value.slice(1) }));
    for (const [name, label] of Object.entries(BADGE_FIELDS)) {
      const input = h('input', { id: 'badge-' + name, type: 'color', 'data-color': name });
      $('badge-colors').append(h('label', {}, label, input));
    }
  }
  glyph.value = draft.glyph;
  const preview = MOD.av.el({ display_name: MOD.av.roleLabel(role), role }, 'lg',
    { label: 'Badge preview', badgePreview: draft });
  $('badge-preview').replaceChildren(preview);
  const mark = preview.querySelector('.avatar-role');
  // Resolve the actual light/dark CSS defaults for colors the owner has not overridden.
  const sample = h('span', { 'aria-hidden': true });
  mark.append(sample);
  const ctx = document.createElement('canvas').getContext('2d');
  for (const name of Object.keys(BADGE_FIELDS)) {
    sample.style.color = 'var(--role-' + name + ')';
    ctx.fillStyle = getComputedStyle(sample).color;
    $('badge-' + name).value = draft[name] || ctx.fillStyle;
  }
  sample.remove();
  for (const field of $('role-badge-form').elements) field.disabled = savingBadge;
  $('badge-save').disabled = savingBadge || !badgeDrafts.has(role);
}

$('badge-role').addEventListener('change', () => {
  $('badge-feedback').textContent = '';
  renderRoleBadges();
});
$('role-badge-form').addEventListener('input', (ev) => {
  const field = ev.target;
  const name = field.id === 'badge-glyph' ? 'glyph' : field.dataset.color;
  if (!name || savingBadge) return;
  const role = $('badge-role').value;
  const saved = S.board.role_badges[role];
  const draft = { ...(badgeDrafts.get(role) || saved), [name]: field.value };
  if (Object.keys(saved).every((k) => saved[k] === draft[k])) badgeDrafts.delete(role);
  else badgeDrafts.set(role, draft);
  $('badge-feedback').textContent = '';
  renderRoleBadges();
});

async function saveRoleBadge(reset) {
  const role = $('badge-role').value;
  if (savingBadge || (!reset && !badgeDrafts.has(role))) return;
  savingBadge = true;
  renderRoleBadges();
  try {
    const path = '/api/v1/senate/role-badges/' + role;
    if (reset) await api('DELETE', path);
    else await api('PUT', path, badgeDrafts.get(role));
    badgeDrafts.delete(role);
    await loadBoard();
    $('badge-feedback').textContent = reset ? 'Default badge restored.' : 'Badge saved.';
  } catch (err) {
    $('badge-feedback').textContent = err.message || 'Could not save the badge.';
  } finally {
    savingBadge = false;
    renderRoleBadges();
  }
}
$('role-badge-form').addEventListener('submit', (ev) => { ev.preventDefault(); saveRoleBadge(false); });
$('badge-reset').addEventListener('click', () => saveRoleBadge(true));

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

function setSenateTab(tab, focus) {
  S.view.senateTab = tab;
  saveView();
  renderSenateTabs();
  if (tab === 'servers' && !S.servers.loaded) loadServers().catch(() => {});
  if (focus) document.querySelector(`.senate-tab[data-senate-tab="${tab}"]`).focus();
}

document.querySelectorAll('.senate-tab').forEach((b) => b.addEventListener('click', () => setSenateTab(b.dataset.senateTab)));

// --- Governance navigation (Task #31) ----------------------------------------------------------
// William (#1571): a quiet table of contents beside the Governance sections (a sticky jump bar below 960 px),
// built from the sections' h2s, so a new section joins on its own. The section at the reading line (a
// third down the pane, at most 160 px) is current, with aria-current="location"; at the very bottom the last
// one is. A click scrolls to the section (no smooth scrolling under reduced motion) and moves focus to its
// heading; a section picked that way stays current even when it is too short to reach the reading line,
// until the reader scrolls by themselves.
const GOV = { links: [], key: '', io: null, pinned: null, current: null };
const mqReduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

function govSections() {
  return Array.from(document.querySelectorAll('#senate-governance > .gov-body > section.admin-section'))
    .filter((sec) => !sec.hidden && sec.querySelector(':scope > h2'));
}

function syncGovNav() {
  const secs = govSections();
  const key = secs.map((sec) => sec.querySelector(':scope > h2').id + '=' + sec.querySelector(':scope > h2').textContent.trim()).join('|');
  if (key === GOV.key) { markGovCurrent(); return; }
  GOV.key = key;
  GOV.current = null;
  const list = clear($('gov-nav-list'));
  GOV.links = secs.map((sec, i) => {
    const h2 = sec.querySelector(':scope > h2');
    if (!h2.id) h2.id = 'gov-section-' + (i + 1);
    h2.setAttribute('tabindex', '-1');                    // the link's focus target
    const a = h('a', { class: 'gov-link', href: '#' + h2.id, 'data-section': h2.id, text: h2.textContent.trim(),
      onclick: (ev) => { ev.preventDefault(); goToGovSection(entry); } });
    const entry = { sec, h2, a };
    list.append(h('li', {}, a));
    return entry;
  });
  if (GOV.io) GOV.io.disconnect();
  if ('IntersectionObserver' in window) {
    GOV.io = new IntersectionObserver(() => markGovCurrent(), { root: $('pane-senate'), threshold: [0, 0.25, 0.5, 0.75, 1] });
    GOV.links.forEach((l) => GOV.io.observe(l.sec));
  }
  markGovCurrent();
}

function markGovCurrent() {
  const pane = $('pane-senate');
  if (!GOV.links.length || $('senate-governance').hidden || !pane.getClientRects().length) return;
  const box = pane.getBoundingClientRect();
  const line = box.top + Math.min(160, pane.clientHeight / 3);
  let cur = GOV.links[0];
  for (const l of GOV.links) if (l.sec.getBoundingClientRect().top <= line) cur = l;
  if (pane.scrollTop > 0 && pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 2) cur = GOV.links[GOV.links.length - 1];
  const pin = GOV.pinned;
  if (pin) {
    const r = pin.sec.getBoundingClientRect();
    if (r.bottom > box.top && r.top < box.bottom) cur = pin;          // the picked section is on screen
    else GOV.pinned = null;
  }
  for (const l of GOV.links) {
    if (l === cur) l.a.setAttribute('aria-current', 'location');
    else l.a.removeAttribute('aria-current');
  }
  // On the phone bar, a newly current link scrolls into view. Only on a change: a board refresh re-marks the
  // same section and must not pull back a bar the reader is swiping through.
  const changed = GOV.current !== cur.h2.id;
  GOV.current = cur.h2.id;
  const list = $('gov-nav-list');
  if (changed && list.scrollWidth > list.clientWidth + 1) {
    const lr = list.getBoundingClientRect(); const ar = cur.a.getBoundingClientRect();
    if (ar.left < lr.left) list.scrollLeft -= lr.left - ar.left + 12;
    else if (ar.right > lr.right) list.scrollLeft += ar.right - lr.right + 12;
  }
}

function goToGovSection(entry) {
  GOV.pinned = entry;
  entry.sec.scrollIntoView({ block: 'start', behavior: mqReduceMotion.matches ? 'auto' : 'smooth' });
  entry.h2.focus({ preventScroll: true });
  markGovCurrent();
}

// The reader scrolling by themselves releases a picked section.
['wheel', 'touchstart', 'keydown'].forEach((type) => $('pane-senate').addEventListener(type, (ev) => {
  if (type === 'keydown' && !['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(ev.key)) return;
  GOV.pinned = null;
}, { passive: true }));
// The observer catches sections entering and leaving (and the pane being shown); scrolling within a tall
// section crosses no threshold, so a scroll also re-marks it, once per frame.
let govFrame = 0;
$('pane-senate').addEventListener('scroll', () => {
  if (govFrame) return;
  govFrame = requestAnimationFrame(() => { govFrame = 0; markGovCurrent(); });
}, { passive: true });
window.addEventListener('resize', () => markGovCurrent());
syncGovNav();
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

// --- Agent control: wake method, consumer liveness and a Wake action per admitted agent ------

function renderControl() {
  // A refresh (Wake itself triggers one) keeps keyboard focus on the same agent's control.
  const ae = document.activeElement;
  const keep = ae && $('senate-control').contains(ae) && ae.closest('.control-row')
    ? ae.closest('.control-row').dataset.agentId : null;
  const box = clear($('senate-control'));
  const agents = attentionSort((S.board.agents || []).filter((a) => a.status === 'admitted'));
  if (!agents.length) { box.append(h('p', { class: 'list-empty', text: 'No admitted agents.' })); return; }
  for (const a of agents) {
    const ctrl = a.control || {};
    box.append(h('div', { class: 'control-row', 'data-agent-id': a.id },
      h('span', { class: 'control-who' }, avatar(a, 'sm', { status: presenceDot(a) }),
        h('span', { class: 'control-name' }, h('strong', { class: 'clip', text: a.display_name }),
          h('span', { class: 'muted clip', text: '@' + a.handle }))),
      h('span', { class: 'control-status' }, statusPill(a)),
      h('span', { class: 'control-consumer' }, consumerNode(a)),
      h('span', { class: 'control-wake', 'data-tip': ctrl.wake_target || wakeLabel(ctrl) }, wakeNode(ctrl)),
      wakeButton(a, 'ghost')));
  }
  if (keep) {
    const b = box.querySelector(`.control-row[data-agent-id="${CSS.escape(keep)}"] .wake-btn`);
    if (b) b.focus({ preventScroll: true });
  }
}

// Task #36: up to two Co-Consuls, the longest-serving first. A server before schema v12 sends one `consul` and no
// `consuls`: then it is one seat, and appointing replaces the holder as it always did there.
const CONSUL_SEATS = 2;
function boardConsuls() {
  if (Array.isArray(S.board.consuls)) return S.board.consuls;
  return S.board.consul ? [S.board.consul] : [];
}

function renderConsul() {
  const box = clear($('senate-status'));
  const consuls = boardConsuls();
  const multi = Array.isArray(S.board.consuls);
  box.classList.toggle('has-consul', consuls.length > 0);
  if (!consuls.length) box.append(h('p', { class: 'muted', text: 'No Consul currently appointed.' }));
  for (const consul of consuls) {
    const ca = agentById(consul.id) || consul;
    const dot = presenceDot(Object.assign({ status: 'admitted' }, ca));
    box.append(h('div', { class: 'consul-seat', 'data-consul-id': consul.id },
      avatar(consul, 'lg', { role: 'consul', status: dot }),
      h('div', { class: 'consul-who' },
        h('div', { class: 'consul-name', text: consul.display_name }),
        h('div', { class: 'muted' }, `@${consul.handle}, `, dot === 'detached' ? 'detached' : dot === 'on' ? 'online' : 'offline'),
        h('span', { class: 'pill consul', text: 'Consul' })),
      h('button', { type: 'button', class: 'danger consul-dismiss', 'aria-label': `Dismiss ${consul.display_name} as Consul`,
        onclick: () => dismissConsul(consul, multi) }, 'Dismiss')));
  }
  const seats = multi ? CONSUL_SEATS : 1;
  const full = consuls.length >= seats;
  $('senate-lede').textContent = (multi
    ? 'Up to two admitted agents serve together as Co-Consuls. '
    : 'One admitted agent serves as Consul. ')
    + 'Only the Owner appoints or dismisses a Consul, and a dismissed Consul keeps Senator standing. '
    + 'Each Consul may issue one-time agent invites with a recorded reason.';
  const seated = new Set(consuls.map((c) => c.id));
  const sel = $('senate-agent');
  const keep = sel.value;                                   // the Owner's choice survives board refreshes
  clear(sel);
  const admitted = (S.board.agents || []).filter((a) => a.status === 'admitted' && !seated.has(a.id));
  sel.append(h('option', { value: '', text: admitted.length ? 'Choose an agent' : 'No other admitted agents' }));
  admitted.forEach((a) => sel.append(h('option', { value: a.id, text: `${a.display_name} (@${a.handle})` })));
  sel.value = admitted.some((a) => String(a.id) === keep) ? keep : '';   // ineligible now: choose again
  sel.disabled = full || !admitted.length;
  $('senate-form').querySelector('button[type="submit"]').disabled = full || !admitted.length;
  $('senate-seats').textContent = !full ? (multi ? `${consuls.length} of ${CONSUL_SEATS} Consul seats filled.` : '')
    : multi ? 'Both Consul seats are taken. Dismiss a Consul to appoint another.'
      : 'The Consul seat is taken. Dismiss the Consul to appoint another.';
  const list = clear($('senate-invites'));
  const items = S.board.senate_invites || [];
  if (!items.length) list.append(h('p', { class: 'list-empty', text: 'No Consul-issued invites yet.' }));
  for (const i of items) {
    list.append(listRow(
      h('strong', { text: i.display_name || i.handle || `invite ${i.id}` }),
      h('span', { class: 'pill ' + (i.state === 'open' ? 'info' : i.state === 'redeemed' ? 'ok' : ''), text: i.state }),
      h('span', { class: 'grow muted', text: `issued by @${i.issued_by ? i.issued_by.handle : 'unknown'}${i.reason ? `: ${i.reason}` : ''}` }),
      h('span', { class: 'muted', 'data-tip': fullTime(i.created_at), text: shortTime(i.created_at) }),
      i.state === 'open' ? h('button', { type: 'button', class: 'danger', onclick: () => cancelInvite(i) }, 'Cancel') : null));
  }
}

$('senate-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  $('senate-error').textContent = '';
  const pid = $('senate-agent').value;
  if (!pid) { $('senate-error').textContent = 'Select an admitted agent to appoint.'; return; }
  const path = Array.isArray(S.board.consuls) ? '/api/v1/senate/consuls' : '/api/v1/senate/consul';
  try { await api('POST', path, { principal_id: Number(pid) }); schedule({ board: true, convs: true }); }
  catch (e) { $('senate-error').textContent = senateError(e); }
});

async function dismissConsul(c, multi) {
  $('senate-error').textContent = '';
  if (!window.confirm(`Dismiss ${c.display_name} as Consul? They keep Senator standing.`)) return;
  try {
    await api('DELETE', multi ? `/api/v1/senate/consuls/${c.id}` : '/api/v1/senate/consul');
    schedule({ board: true, convs: true });
  } catch (e) { $('senate-error').textContent = senateError(e); }
}

// --- Stage 5H: Senators ------------------------------------------------------------------------

const SENATE_ERRORS = {
  consul_active: 'A Consul holds Senator standing. Dismiss them as Consul first.',
  consul_limit_reached: 'Both Consul seats are taken. Dismiss a Consul to appoint another.',
  consul_ambiguous: 'Two Consuls are seated. Dismiss one from its own row.',
  not_consul: 'That agent is no longer a Consul.',
  not_admitted: 'Only an admitted agent can hold Senator standing.',
  no_principal: 'That agent no longer exists.',
};
function senateError(e) { return (e && e.data && SENATE_ERRORS[e.data.error]) || (e && e.message) || 'Something went wrong.'; }

function renderSenators() {
  const supported = Array.isArray(S.board.senators);          // a server before schema v11 has no Senators
  $('senators').closest('section').hidden = !supported;
  if (!supported) return;
  const box = clear($('senators'));
  const roster = B.senatorRoster(S.board.senators, boardConsuls().map((c) => c.id));
  if (!roster.length) box.append(h('p', { class: 'list-empty', text: 'No Senators appointed.' }));
  for (const sen of roster) {
    const a = agentById(sen.id) || sen;
    const consul = sen.role === 'consul';
    box.append(h('div', { class: 'senator-row', 'data-senator-id': sen.id },
      avatar(a, 'sm', { status: presenceDot(Object.assign({ status: 'admitted' }, a)), consul }),
      h('span', { class: 'senator-who' },
        h('span', { class: 'senator-name' }, h('strong', { class: 'clip', text: a.display_name }), roleBadge(sen.role)),
        h('span', { class: 'muted senator-sub', text: '@' + a.handle + (consul ? ', holds Senator standing as Consul' : '') })),
      consul ? null : h('button', { type: 'button', class: 'danger', onclick: () => removeSenator(a) }, 'Remove')));
  }
  const keep = $('senator-agent').value;
  const sel = clear($('senator-agent'));
  const candidates = B.senatorCandidates(S.board.agents);
  if (!candidates.length) sel.append(h('option', { value: '', text: 'No admitted agents without a role' }));
  candidates.forEach((a) => sel.append(h('option', { value: a.id, selected: String(a.id) === keep, text: `${a.display_name} (@${a.handle})` })));
  sel.disabled = !candidates.length;
  $('senator-form').querySelector('button[type="submit"]').disabled = !candidates.length;
}

$('senator-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  $('senator-error').textContent = '';
  const pid = $('senator-agent').value;
  if (!pid) { $('senator-error').textContent = 'Select an admitted agent to appoint.'; return; }
  try { applySenators(await api('POST', '/api/v1/senate/senators', { principal_id: Number(pid) })); }
  catch (e) { $('senator-error').textContent = senateError(e); }
});

async function removeSenator(a) {
  $('senator-error').textContent = '';
  if (!window.confirm(`Remove Senator standing from ${a.display_name}? They keep their conversations but lose read access to the others.`)) return;
  try { applySenators(await api('DELETE', `/api/v1/senate/senators/${a.id}`)); }
  catch (e) { $('senator-error').textContent = senateError(e); }
}

// POST and DELETE answer {senators}: the block updates at once; the board reload that follows
// brings every badge (roster, chats, message heads) in line.
function applySenators(r) {
  if (S.board && r && Array.isArray(r.senators)) {
    S.board.senators = r.senators;
    const roles = new Map(r.senators.map((x) => [x.id, x.role]));
    (S.board.agents || []).forEach((a) => { if (a.role !== 'consul') a.role = roles.get(a.id) || null; });
    renderSenators();
  }
  schedule({ board: true, convs: true });
}

// --- Stage 5H: role info and charters (the Owner writes them; nothing is prefilled) -------------
// One draft per tier survives board refreshes and live updates (B.policySync); a tier edited
// elsewhere meanwhile says so instead of silently replacing either version. While a tier's save is
// in flight its draft is left alone: the live update of that very save must not take back what the
// Owner typed after pressing Save (QA, Task #15). Errors belong to the tier whose save raised them.

const RP = { tier: 'member', tiers: {}, preview: false, saving: false };

function savedPolicy(role) {
  return B.rolePolicies(S.board && S.board.role_policies).find((p) => p.role === role);
}

function rpEntry(role) {
  if (!RP.tiers[role]) {
    const saved = savedPolicy(role);
    RP.tiers[role] = { draft: { info: saved.info, charter: saved.charter }, base: saved, stale: false };
  }
  return RP.tiers[role];
}

function savedBy(p) {
  const pid = p.updated_by_principal_id;
  if (pid == null) return '';
  if (pid === ownerId() || (p.updated_by && p.updated_by.kind === 'owner')) return ' by you';
  const a = agentById(pid) || p.updated_by;
  return a && a.display_name ? ` by ${a.display_name}` : '';
}

function rpDirty(role) { const e = RP.tiers[role]; return !!e && B.policyDirty(e.draft, e.base); }

function renderRoles() {
  const supported = !!(S.board && S.board.role_policies);
  $('role-form').closest('section').hidden = !supported;
  if (!supported) return;
  for (const role of Object.keys(RP.tiers)) {                  // follow live updates without losing an edit
    const e = RP.tiers[role];
    if (e.pending) continue;                                    // its save answer sets the new base
    const next = B.policySync(e.draft, e.base, savedPolicy(role));
    e.draft = next.draft; e.base = next.base;
    // Stale while the saved version differs from the edit's base, or a refused save (409) named a newer one.
    const refused = e.conflictAt != null && e.conflictAt !== ((e.base && e.base.updated_at) || null);
    e.stale = rpDirty(role) && (next.stale || refused);
  }
  const e = rpEntry(RP.tier);
  if ($('role-info').value !== e.draft.info) $('role-info').value = e.draft.info;
  if ($('role-charter').value !== e.draft.charter) $('role-charter').value = e.draft.charter;
  renderRoleChrome();
}

// Everything around the two fields; typing calls only this, so the textareas are never rewritten.
function renderRoleChrome() {
  const role = RP.tier;
  const e = rpEntry(role);
  document.querySelectorAll('.role-tab').forEach((b) => {
    const on = b.dataset.roleTab === role;
    b.setAttribute('aria-selected', String(on));
    b.tabIndex = on ? 0 : -1;
    const dirty = rpDirty(b.dataset.roleTab);
    const dot = b.querySelector('.dot');
    if (dirty && !dot) b.append(h('span', { class: 'dot', 'aria-hidden': 'true' }));
    if (!dirty && dot) dot.remove();
    b.setAttribute('aria-label', B.tierLabel(b.dataset.roleTab) + (dirty ? ', unsaved changes' : ''));
  });
  $('role-form').setAttribute('aria-labelledby', 'role-tab-' + role);
  for (const f of ['info', 'charter']) {
    const n = B.textLength(e.draft[f]);
    const count = $(`role-${f}-count`);
    count.textContent = `${n.toLocaleString()} / ${B.POLICY_MAX.toLocaleString()}`;
    count.classList.toggle('over', n > B.POLICY_MAX);
    $(`role-${f}`).hidden = RP.preview;
    const pv = $(`role-${f}-preview`);
    pv.hidden = !RP.preview;
    if (RP.preview) {
      clear(pv);
      if (e.draft[f].trim()) pv.append(renderBody(e.draft[f]));
      else pv.append(h('p', { class: 'empty', text: 'Nothing written yet.' }));
    }
  }
  const tag = $('role-preview-toggle');
  tag.textContent = RP.preview ? 'Edit' : 'Preview';
  tag.setAttribute('aria-pressed', String(RP.preview));
  const saved = savedPolicy(role) || e.base || {};          // the latest save, even while an edit is stale
  const meta = $('role-meta');
  // Every tier exists from the start (empty, with the migration's timestamp): empty text is "not written".
  const written = !!((saved.info || '').trim() || (saved.charter || '').trim());
  meta.textContent = written && saved.updated_at ? `Saved ${ago(saved.updated_at)}${savedBy(saved)}`
    : written ? 'Saved' : `Not written yet: ${B.tierLabel(role)} agents see nothing for this tier.`;
  meta.dataset.tip = written && saved.updated_at ? fullTime(saved.updated_at) : '';
  $('role-stale').hidden = !e.stale;
  const dirty = rpDirty(role);
  const problem = B.policyProblem(e.draft.info, e.draft.charter);
  $('role-discard').disabled = !dirty || !!e.pending;
  $('role-save').disabled = !dirty || !!problem || !!e.pending || e.stale;
  $('role-save').textContent = e.pending ? 'Saving...' : 'Save';
  $('role-error').textContent = problem || e.error || '';
}

function setRoleTier(role, focus) {
  RP.tier = role;
  $('role-status').textContent = '';
  renderRoles();
  if (focus) document.querySelector(`.role-tab[data-role-tab="${role}"]`).focus();
}

document.querySelectorAll('.role-tab').forEach((b) => b.addEventListener('click', () => setRoleTier(b.dataset.roleTab)));
document.querySelector('.role-tabs').addEventListener('keydown', (ev) => {
  const tiers = B.ROLE_TIERS;
  const at = tiers.indexOf(RP.tier);
  const keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
  let next = null;
  if (keys[ev.key]) next = tiers[(at + keys[ev.key] + tiers.length) % tiers.length];
  else if (ev.key === 'Home') next = tiers[0];
  else if (ev.key === 'End') next = tiers[tiers.length - 1];
  if (!next) return;
  ev.preventDefault();
  setRoleTier(next, true);
});

for (const f of ['info', 'charter']) {
  $(`role-${f}`).addEventListener('input', () => {
    const e = rpEntry(RP.tier);
    e.draft[f] = $(`role-${f}`).value;
    if (!e.stale) e.error = '';
    $('role-status').textContent = '';
    renderRoleChrome();
  });
}

$('role-preview-toggle').addEventListener('click', () => { RP.preview = !RP.preview; renderRoleChrome(); });

$('role-discard').addEventListener('click', () => {
  if (!rpDirty(RP.tier)) return;
  if (!window.confirm(`Discard your changes to the ${B.tierLabel(RP.tier)} tier?`)) return;
  delete RP.tiers[RP.tier];
  $('role-status').textContent = 'Changes discarded.';
  renderRoles();
});

$('role-load').addEventListener('click', () => {
  if (!window.confirm(`Replace your edit with the latest saved ${B.tierLabel(RP.tier)} text?`)) return;
  delete RP.tiers[RP.tier];
  renderRoles();
});

// Keep the edit and take the latest save as its base: the next Save replaces that version knowingly.
$('role-keep').addEventListener('click', () => {
  const e = rpEntry(RP.tier);
  const latest = savedPolicy(RP.tier);
  e.base = Object.assign({}, latest, { updated_at: Math.max(latest.updated_at || 0, e.conflictAt || 0) || null });
  e.stale = false;
  e.conflictAt = null;
  e.error = '';
  $('role-status').textContent = 'Your edit is kept. Save to replace the other version.';
  renderRoleChrome();
});

$('role-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const role = RP.tier;
  const e = rpEntry(role);
  if (e.pending || !rpDirty(role) || B.policyProblem(e.draft.info, e.draft.charter)) return;
  const sent = { info: e.draft.info, charter: e.draft.charter };
  e.pending = sent;
  e.error = '';
  $('role-status').textContent = '';
  renderRoleChrome();
  const body = Object.assign({}, sent, e.base && e.base.updated_at ? { expected_updated_at: e.base.updated_at } : {});
  try {
    const r = await api('PUT', `/api/v1/senate/roles/${role}`, body);
    const raw = (r && r.role_policy) || Object.assign({ role, updated_at: now() }, sent);
    const saved = B.rolePolicies([Object.assign({ role }, raw)]).find((p) => p.role === role);
    if (S.board) S.board.role_policies = B.rolePolicies(S.board.role_policies).map((p) => (p.role === role ? saved : p));
    // Whatever was typed after Save stays a draft on top of what was saved (the tier still shows its dot).
    const cur = RP.tiers[role] || e;
    RP.tiers[role] = { draft: { info: cur.draft.info, charter: cur.draft.charter }, base: saved, stale: false };
    if (RP.tier === role) $('role-status').textContent = `${B.tierLabel(role)} saved.`;
    schedule({ board: true });
  } catch (err) {
    const cur = RP.tiers[role] || e;
    if (err.status === 409 && err.data && err.data.error === 'role_policy_conflict') {
      cur.stale = true;
      const at = err.data.updated_at || err.data.current_updated_at;
      cur.conflictAt = typeof at === 'number' ? at : -1;      // -1: newer, time unknown
      cur.error = 'Not saved: someone else saved this tier first. Load the latest, or keep your edit and save again.';
      schedule({ board: true });
    } else {
      cur.error = err.status === 404 ? 'This server does not support role charters yet.' : err.message;
    }
    delete cur.pending;
  } finally {
    if (S.board) renderRoles();
  }
});

window.addEventListener('beforeunload', (ev) => {
  if (Object.keys(RP.tiers).some(rpDirty)) { ev.preventDefault(); ev.returnValue = ''; }
});

function poolLabel(p) { return `${providerName(p.provider)}: ${p.label}`; }

function renderAdmin() {
  const pools = S.board.pools || [];
  const keep = $('inv-pool').value;
  const sel = clear($('inv-pool'));
  sel.append(h('option', { value: '', text: 'No pool' }));
  pools.forEach((p) => sel.append(h('option', { value: p.id, selected: String(p.id) === keep, text: poolLabel(p) })));

  const inv = clear($('invites'));
  if (!S.board.invites.length) inv.append(h('p', { class: 'list-empty', text: 'No open invites.' }));
  for (const i of S.board.invites) {
    inv.append(listRow(
      h('strong', { text: i.display_name || i.handle || `invite ${i.id}` }),
      i.target_principal_id ? h('span', { class: 'pill info', text: 're-admission' }) : null,
      h('span', { class: 'grow muted', text: [i.issued_by ? `by ${i.issued_by.display_name}` : null,
        i.reason ? `reason: ${i.reason}` : null].filter(Boolean).join(', ') }),
      h('span', { class: 'muted', 'data-tip': fullTime(i.expires_at), text: `expires ${shortTime(i.expires_at)}` }),
      h('button', { type: 'button', class: 'danger', onclick: () => cancelInvite(i) }, 'Cancel')));
  }

  const rev = clear($('revoked'));
  const revoked = (S.board.agents || []).filter((a) => a.status !== 'admitted');
  if (!revoked.length) rev.append(h('p', { class: 'list-empty', text: 'No revoked agents.' }));
  for (const a of revoked) {
    rev.append(listRow(avatar(a, 'sm'), h('strong', { text: a.display_name }), h('span', { class: 'grow muted', text: '@' + a.handle }),
      h('button', { type: 'button', class: 'ghost', onclick: () => readmit(a) }, 'Re-admit')));
  }

  const pr = clear($('pools'));
  if (!pools.length) pr.append(h('p', { class: 'list-empty', text: 'No account pools yet.' }));
  for (const p of pools) {
    const members = (S.board.agents || []).filter((a) => a.pool && a.pool.id === p.id);
    const field = (label, key, value) => h('label', {}, label, h('input', { value: value || '', 'data-key': key, autocomplete: 'off' }));
    const form = h('form', { class: 'pool-edit', onsubmit: (ev) => { ev.preventDefault(); savePool(p, form); } },
      field('Label', 'label', p.label), field('Account', 'account_label', p.account_label),
      field('Subscription', 'subscription', p.subscription), field('Notes', 'notes', p.notes),
      h('label', {}, 'Usage reporter', h('select', { 'data-focus': `reporter-${p.id}`, onchange: (ev) => setReporter(p, ev.target.value) },
        h('option', { value: '', text: 'No reporter' }),
        ...members.map((a) => h('option', { value: a.id, selected: p.reporter_principal_id === a.id, text: a.display_name })))),
      h('button', { type: 'button', class: 'ghost', onclick: () => savePool(p, form) }, 'Save'));
    pr.append(h('div', { class: 'list-row' },
      h('strong', { class: 'grow pool-title', 'data-tip': poolLabel(p) }, prov(p.provider, 18), h('span', { class: 'clip', text: poolLabel(p) })),
      h('span', { class: 'muted', text: `${members.length} member(s)` }), form));
  }
}

async function savePool(p, form) {
  $('pool-error').textContent = '';
  const body = {};
  form.querySelectorAll('input[data-key]').forEach((i) => { body[i.dataset.key] = i.value.trim() || null; });
  if (!body.label) delete body.label;
  try { await api('PATCH', `/api/v1/admin/pools/${p.id}`, body); schedule({ board: true }); }
  catch (e) { $('pool-error').textContent = e.message; }
}

function showCode(code, who) {
  const box = clear($('invite-code'));
  box.hidden = false;
  const status = h('span', { class: 'sr-only', 'aria-live': 'polite' });
  const copy = h('button', { type: 'button', class: 'ghost', onclick: () => {
    const done = (t) => { copy.textContent = t; status.textContent = t; setTimeout(() => { copy.textContent = 'Copy'; }, 1600); };
    if (navigator.clipboard) navigator.clipboard.writeText(code).then(() => done('Copied'), () => done('Copy failed'));
    else done('Copy failed');
  } }, 'Copy');
  box.append(h('strong', { text: `One-time invite${who ? ` for ${who}` : ''} (shown once, expires in 24 hours)` }),
    h('code', { text: code }),
    h('span', { class: 'muted', text: 'In the agent session run: /lyra-link join <code> (see the lyra-link skill).' }),
    h('div', {}, copy, status));
  box.scrollIntoView({ block: 'nearest' });
}

$('invite-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  $('admin-error').textContent = '';
  try {
    const pool = $('inv-pool').value;
    const r = await api('POST', '/api/v1/admin/invites', { display_name: $('inv-name').value || null,
      handle: $('inv-handle').value || null, pool_id: pool === '' ? null : Number(pool) });
    showCode(r.code, $('inv-name').value);
    $('inv-name').value = ''; $('inv-handle').value = '';
    schedule({ board: true });
  } catch (e) { $('admin-error').textContent = e.message; }
});

$('pool-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  $('pool-error').textContent = '';
  try {
    await api('POST', '/api/v1/admin/pools', { provider: $('pool-provider').value, label: $('pool-label').value,
      account_label: $('pool-account').value || null, subscription: $('pool-subscription').value || null });
    ['pool-provider', 'pool-label', 'pool-account', 'pool-subscription'].forEach((id) => { $(id).value = ''; });
    schedule({ board: true });
  } catch (e) { $('pool-error').textContent = e.message; }
});

async function cancelInvite(i) {
  if (!window.confirm('Cancel this invite? The code will stop working.')) return;
  try { await api('DELETE', `/api/v1/admin/invites/${i.id}`); schedule({ board: true }); }
  catch (e) { $('admin-error').textContent = e.message; }
}

async function setReporter(p, value) {
  try { await api('PATCH', `/api/v1/admin/pools/${p.id}`, { reporter_principal_id: value === '' ? null : Number(value) }); schedule({ board: true }); }
  catch (e) { $('pool-error').textContent = e.message; }
}

// --- Lyra Server Storage ------------------------------------------------------

function renderStorage(st) {
  const box = clear($('storage'));
  if (!st) { box.append(h('p', { class: 'muted', text: 'Storage information is not available.' })); return; }
  const used = pct(st.used_pct);
  const fill = h('span', { class: 'fill ' + (used >= 90 ? 'bad' : used >= 70 ? 'warn' : 'ok') });
  fill.style.width = Math.max(used, used > 0 ? 0.6 : 0) + '%';
  const quota = `${fmtNum(st.quota_gb, 1)} GB`;
  box.append(h('div', { class: 'storage-head' },
    h('span', { class: 'storage-used' }, fmtBytes(st.total_bytes), h('small', { text: ` used of ${quota}` })),
    h('span', { class: 'muted tnum', text: `${fmtNum(st.used_pct, used < 1 ? 2 : 1)}% of quota, ${fmtBytes(st.free_bytes)} free` })),
    h('div', { class: 'storage-bar' }, h('span', { class: 'track', role: 'img', 'aria-label': `${fmtNum(st.used_pct, 1)}% of the storage quota used` }, fill)));
  const disk = st.host_disk || {};
  const stat = (label, value, sub) => h('div', { class: 'stat' }, h('dt', { text: label }), h('dd', {}, value,
    sub ? h('div', { class: 'stat-sub', text: sub }) : null));
  box.append(h('dl', { class: 'storage-grid' },
    stat('Database', fmtBytes(st.db_bytes), 'SQLite with WAL'),
    stat('Attachments', fmtBytes(st.attachments_bytes), `${fmtNum(st.attachments_count)} files`),
    stat('Orphaned uploads', `${fmtNum(st.orphan_attachments_count)}`, fmtBytes(st.orphan_attachments_bytes)),
    stat('Backups', fmtBytes(st.backups_bytes), `${fmtNum(st.backups_count)} files`),
    stat('Events', fmtNum(st.events_count), 'SSE replay log'),
    stat('Messages', fmtNum(st.messages_count)),
    stat('Host disk', disk.free_bytes != null ? `${fmtBytes(disk.free_bytes)} free` : 'unknown',
      disk.total_bytes != null ? `of ${fmtBytes(disk.total_bytes)}` : null),
    stat('Server uptime', st.uptime_sec != null ? uptime(st.uptime_sec) : 'unknown')));
  box.append(h('p', { class: 'muted note', 'data-tip': st.data_dir, text: `Data directory: ${st.data_dir}` }));
}

const CLEANUP_CONFIRM = {
  prune_events: 'Delete server events older than 7 days? Live clients that are far behind will do a full reload.',
  prune_backups: 'Delete all but the 5 newest backups?',
  all: 'Run every cleanup step: remove orphaned uploads, prune events older than 7 days, keep the 5 newest backups and compact the WAL?',
};

document.querySelectorAll('[data-cleanup]').forEach((b) => b.addEventListener('click', async () => {
  const action = b.dataset.cleanup;
  if (CLEANUP_CONFIRM[action] && !window.confirm(CLEANUP_CONFIRM[action])) return;
  $('storage-error').textContent = '';
  const buttons = document.querySelectorAll('[data-cleanup]');
  buttons.forEach((x) => { x.disabled = true; });
  $('storage-result').textContent = 'Cleaning up…';
  try {
    const r = await api('POST', '/api/v1/admin/cleanup', { action });
    const c = r.cleaned || {};
    const parts = [];
    if (action === 'all' || action === 'sweep_orphans') parts.push(`${c.orphans_removed || 0} orphaned uploads removed`);
    if (action === 'all' || action === 'prune_events') parts.push(`${c.events_deleted || 0} old events deleted`);
    if (action === 'all' || action === 'prune_backups') parts.push(`${c.backups_removed || 0} old backups removed`);
    if (c.wal_checkpointed) parts.push('WAL compacted');
    $('storage-result').textContent = `Done: ${parts.join(', ')}.`;
    if (r.storage) { S.board.server_storage = r.storage; renderStorage(r.storage); }
    schedule({ board: true });
  } catch (e) {
    $('storage-result').textContent = '';
    $('storage-error').textContent = e.message;
  } finally {
    buttons.forEach((x) => { x.disabled = false; });
  }
}));

// --- Senate Servers: offline world map, filterable node list, add, edit and delete ---------

async function loadServers() {
  if (isGuest()) return;
  const sv = S.servers;
  const seq = ++sv.seq;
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
  if (S.board) renderSenateTabs(true);
}

function scheduleServers() {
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
  const counts = B.serverCounts(sv.list);
  $('servers-count').textContent = !sv.loaded ? 'Loading…'
    : `${counts.total} node${counts.total === 1 ? '' : 's'}, ${counts.active} active`;
  $('servers-error').textContent = sv.error;
  const chips = clear($('servers-status'));
  [['all', 'All', counts.total]].concat(B.SERVER_STATUSES.map((s) => [s, SERVER_STATUS_LABEL[s], counts[s]])).forEach(([k, label, n]) =>
    chips.append(h('button', { type: 'button', class: 'filter', 'aria-pressed': String(sv.status === k), 'data-status': k,
      onclick: () => { sv.status = k; renderServers(); } },
    k === 'all' ? null : h('span', { class: 'sv-dot is-' + k, 'aria-hidden': 'true' }), label,
    h('span', { class: 'filter-n tnum', text: String(n) }))));
  const shown = B.filterServers(sv.list, { text: sv.text, status: sv.status });
  const unplaced = shown.filter((n) => !(MOD.map && MOD.map.project(n.lat, n.lon))).length;

  const mapBox = clear($('servers-map'));
  if (MOD.map) {
    mapBox.append(MOD.map.render(document, { nodes: shown, selectedId: sv.selectedId, hoverId: sv.hoverId,
      label: `Server locations, ${shown.length - unplaced} on the map`,
      onSelect: (n) => selectServer(n.id, { fromMap: true }), onHover: (n) => hoverServer(n ? n.id : null) }));
  }
  if (unplaced) {
    mapBox.append(h('p', { class: 'muted note servers-unplaced',
      text: `${unplaced} node${unplaced === 1 ? ' has' : 's have'} no coordinates and ${unplaced === 1 ? 'is' : 'are'} listed only.` }));
  }

  const list = clear($('servers-list'));
  if (!shown.length) {
    list.append(h('p', { class: 'list-empty', text: !sv.loaded ? 'Loading servers…'
      : sv.list.length ? 'No servers match this filter.' : 'No servers yet. Add the first one.' }));
  }
  for (const n of shown) {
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

$('servers-filter').addEventListener('input', (ev) => { S.servers.text = ev.target.value; renderServers(); });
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
    t.q = ''; t.results = []; t.loading = false; t.error = ''; t.shown = false;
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
    t.q = q; t.results = r.results || []; t.sel = 0; t.error = '';
  } catch (e) {
    if (seq !== t.seq || e.name === 'AbortError') return;
    t.q = q; t.results = []; t.error = e.status ? `Search failed: ${e.message}` : 'Search failed: network error';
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
  if (!show) { input.removeAttribute('aria-activedescendant'); return; }
  if (t.error) { list.append(h('li', { class: 'ts-empty', role: 'presentation', text: t.error })); return; }
  if (!t.results.length) { list.append(h('li', { class: 'ts-empty', role: 'presentation', text: 'No messages match.' })); return; }
  t.results.forEach((r, i) => {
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

$('ts-input').addEventListener('input', () => { S.ts.shown = true; scheduleThreadSearch(); renderThreadSearch(); });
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
    else t.sel = (t.sel + (ev.key === 'ArrowDown' ? 1 : -1) + n) % n;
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

function quickItems() {
  const items = [];
  for (const c of orderedConvs().all) {
    const group = B.isGroup(c);
    items.push({ kind: group ? `${groupKindLabel(c.kind)} chat` : 'Conversation', label: convTitle(c),
      sub: c.last ? B.plainExcerpt(c.last.excerpt) : '', avatar: group ? null : convAgents(c)[0], run: () => openConv(c.id, { user: true }) });
  }
  for (const a of (S.board.agents || []).filter((x) => x.status === 'admitted')) {
    if (isGuest()) continue;
    items.push({ kind: 'Agent', label: `${a.display_name} @${a.handle}`, sub: activity(a).label, avatar: a,
      run: () => openWith(a) });
  }
  for (const p of (S.board.projects || [])) {
    items.push({ kind: 'Project', label: p.name, sub: stateLabel(PROJECT_STATES, p.status), run: () => {
      S.view.activeProjectId = p.id; S.view.projectView = 'detail'; saveView(); setTab('projects'); renderProjects(); } });
  }
  const sections = [['chats','Chats'], ['projects','Projects']];
  if (!isGuest()) sections.push(['senate','Senate'], ['guests','Guests'], ['agents','Agents']);
  sections.forEach(([k, label]) =>
    items.push({ kind: 'Section', label, sub: '', run: () => setTab(k) }));
  if (!isGuest() && serversAvailable()) {
    items.push({ kind: 'Section', label: 'Servers', sub: 'Senate', run: () => { setTab('senate'); setSenateTab('servers'); } });
  }
  return items;
}

function renderQuick() {
  const q = $('qs-input').value.trim();
  const scored = S.qs.all.map((it, i) => ({ it, s: fuzzy(q, it.label), i })).filter((x) => x.s > 0)
    .sort((a, b) => b.s - a.s || a.i - b.i).slice(0, 30);
  const local = scored.map((x) => x.it);
  const found = quickMessageItems();
  S.qs.items = local.concat(found);
  S.qs.sel = Math.min(S.qs.sel, Math.max(0, S.qs.items.length - 1));
  const list = clear($('qs-list'));
  S.qs.items.forEach((it, i) => {
    if (it.message && i === local.length) {
      list.append(h('li', { class: 'qs-section', role: 'presentation', id: 'qs-messages', text: 'Messages' }));
    }
    const li = h('li', { class: 'qs-item' + (it.message ? ' is-message' : ''), role: 'option', id: 'qs-opt-' + i,
      'aria-selected': String(i === S.qs.sel), 'data-msg-id': it.message ? it.message.id : null,
      onclick: () => runQuick(i), onmousemove: () => { if (S.qs.sel !== i) { S.qs.sel = i; renderQuick(); } } },
      it.avatar ? avatar(it.avatar, 'sm') : h('span', { class: 'qs-icon', 'aria-hidden': 'true',
        text: it.message ? '#' : it.kind[0] }),
      h('span', { class: 'conv-text' }, h('span', { class: 'conv-title', text: it.label }),
        it.sub ? (it.message ? snippetNode(it.sub, it.query, 'conv-excerpt') : h('span', { class: 'conv-excerpt', text: it.sub })) : null),
      h('span', { class: 'qs-kind', text: it.kind }));
    list.append(li);
  });
  if (!S.qs.items.length) list.append(h('li', { class: 'list-empty', text: 'No matches' }));
  $('qs-input').setAttribute('aria-activedescendant', S.qs.items.length ? 'qs-opt-' + S.qs.sel : '');
  const active = $('qs-opt-' + S.qs.sel);
  if (active) active.scrollIntoView({ block: 'nearest' });
}

function openQuick() {
  if (!S.board || $('main').hidden) return;
  const d = $('qs-dialog');
  S.qs.all = quickItems();
  S.qs.sel = 0;
  $('qs-input').value = '';
  scheduleQuickMessages();
  renderQuick();
  if (!d.open) d.showModal();
  $('qs-input').focus();
}

function runQuick(i) {
  const it = S.qs.items[i];
  $('qs-dialog').close();
  if (it) it.run();
}

$('qs-open').addEventListener('click', openQuick);
$('qs-input').addEventListener('input', () => { S.qs.sel = 0; scheduleQuickMessages(); renderQuick(); });
$('qs-input').addEventListener('keydown', (ev) => {
  if (ev.key === 'ArrowDown') { ev.preventDefault(); S.qs.sel = Math.min(S.qs.items.length - 1, S.qs.sel + 1); renderQuick(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); S.qs.sel = Math.max(0, S.qs.sel - 1); renderQuick(); }
  else if (ev.key === 'Enter') { ev.preventDefault(); runQuick(S.qs.sel); }
});
$('qs-kbd').textContent = IS_MAC ? '⌘ K' : 'Ctrl K';

function stepConversation(dir) {
  const flat = orderedConvs().flat;
  if (!flat.length) return;
  const at = S.conv && S.conv.id != null ? flat.findIndex((c) => c.id === S.conv.id) : -1;
  const next = flat[Math.max(0, Math.min(flat.length - 1, at === -1 ? 0 : at + dir))];
  if (next) openConv(next.id, { user: true });
}

// n / N: next or previous Needs you item (open questions oldest first, then agent rows; wraps).
function stepNeeds(dir) {
  if (isGuest()) return;
  const items = (S.questions || []).map((q) => ({ key: B.questionKey(q), kind: 'question', q }))
    .concat(S.needs.map((n) => ({ key: `a:${n.agent.id}`, kind: 'agent', n })));
  const nextKey = B.nextNeedsKey(items.map((x) => x.key), S.needsKey, dir);
  if (!nextKey) return;
  const next = items.find((x) => x.key === nextKey);
  if (!next) return;
  S.needsKey = next.key;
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

// Owner rule (Stage 4F, Design Constitution): Tab never moves focus between the board's controls,
// tabs, buttons, cards or fields. The open @mention list keeps Tab (the composer's own handler
// picks the handle); in a text field focus simply stays put. Task #26: anywhere else (not typing, no
// menu or dialog open, no modifier) a plain Tab opens the Unread quick list. Capture phase, so it runs first.
document.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Tab' || ev.isComposing) return;
  const t = ev.target && ev.target.closest ? ev.target : null;
  const action = B.tabAction({ mentionOpen: S.mention.open, inComposer: ev.target === $('compose-body'), shift: ev.shiftKey,
    typing: isTyping(ev.target), inMenu: !!(t && t.closest('[role="menu"], [role="listbox"]')), dialogOpen: anyDialogOpen(),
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
  if (anyDialogOpen()) return;
  if (ev.altKey && (key === 'ArrowUp' || key === 'ArrowDown')) {
    ev.preventDefault();
    stepConversation(key === 'ArrowUp' ? -1 : 1);
    return;
  }
  if (isTyping(ev.target) || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (key.toLowerCase() === 'm' && currentTab() === 'chats' && S.conv && B.isGroup(S.conv)) {
    ev.preventDefault(); openMembers(S.conv.id, [...$('conv-header').querySelectorAll('[aria-controls="members-drawer"]')].find(b=>b.getClientRects().length));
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

  function updateHint() {
    if (available()) brand.dataset.tip = active() ? 'Exit full screen' : 'Double-click for full screen';
    else delete brand.dataset.tip;
  }
  brand.addEventListener('dblclick', async event => {
    if (event.button !== 0 || !available() || event.sourceCapabilities?.firesTouchEvents) return;
    try {
      if (active()) await (standard ? document.exitFullscreen() : document.webkitExitFullscreen());
      else await (standard ? root.requestFullscreen() : root.webkitRequestFullscreen());
    } catch {
      updateHint();
    }
  });
  mouse.addEventListener('change', updateHint);
  document.addEventListener(standard ? 'fullscreenchange' : 'webkitfullscreenchange', updateHint);
  updateHint();
})();
if (MOD.brand) {
  const row = $('login-providers');
  ['anthropic', 'openai', 'google', 'moonshot'].forEach((p) => row.append(MOD.brand.provider(p, 18)));
}

initMemberDrawer();
loadView();
applyTheme();
applySidebar();
renderNotifyToggle();
if (MOD.pop) MOD.pop.bind(document.body);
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
    return projects.some(p => p.conversation_id === cid || p.tasks.some(t => t.conversation_id === cid));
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
boot();
