// Sign-in, guest signup/reset and self-host instructions. Loaded only on the signed-out screen.
'use strict';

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
  $('login-sub').textContent = loginStates[state][0] + (owner && /^(127\.0\.0\.1|\[::1\]|(lyra\.)?localhost)$/.test(location.hostname)
    ? ' Set up with Quick Start? Ask your agent to run its “open” command.' : '');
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
    window.LyraBrand?.bumpAuth?.();            // Task #340: another tab's pending boot preload is now stale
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

// Task #509: DOM/pagination/form teardown for sign-out and 401 transitions (zero cross-bundle globals).
function resetSessionUI() {
  document.querySelectorAll('select').forEach((sel) => sel.dispatchEvent(new Event('lyra-select-dismiss', { bubbles: true })));
  S.lastEventId = S.seenEventId = S.convsEventId = null; S.board = S.conv = S.msgsConvId = S.replyTo = null;
  Object.assign(S.conn, { up: false, attempt: 0, retryAt: 0, wasDown: false, quiet: false, downSince: null, lastBeat: 0, replayEnds: 0 });
  $('conn-banner').hidden = true;
  S.msgs = []; S.convs = []; S.people = []; S.staged = []; S.optimistic = []; S.needs = []; S.needsKeys = null; S.needsKey = null;
  S.failed = new Map(); S.dismissedFailed = null;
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
  guestsJump = pendingFocusGuestId = null;
  if ($('compose-route')) { delete $('compose-route').dataset.tip; delete $('compose-route').dataset.route; }
  closeTransientMenusForZoom();
  _zapClear(['compose-attachments', 'conv-menu', 'agent-menu', 'msg-menu', 'ref-choice-menu', 'task-prio-menu', 'conv-overflow-menu', 'unread-menu', 'toasts', 'org-memory-host', 'sv-kind', 'sv-status', 'lifecycle-body', 'members-heading', 'members-subtitle', 'members-options', 'members-notice', 'members-body', 'av-preview-face']);
  _zapClear(['reply-to', 'guest-needs', 'needs', 'pinned-bar', 'pinned-popover', 'project-guests-popover', 'qs-pager', 'qs-list', 'av-mcp'], true);
  if ($('qs-list')) $('qs-list').hidden = false;
  _zapHide(['pinned-backdrop', 'project-guests-backdrop', 'members-add-tray']);
  $('hash-menu')?.querySelectorAll('.hash-menu-header span, .hash-menu-header code').forEach((n) => { n.textContent = ''; });
  _zapText(['unread-note', 'sv-error', 'host-dialog-host', 'host-error', 'pool-dialog-detected', 'pool-dialog-error', 'av-preview-name', 'av-preview-handle', 'av-error']);
  favorites.reset();
  S.focusedAgentId = null;
  S.lastEditable = null;
  rosterReorderUI?.cancelDrag();
  setColdZoomArm(false);
  viewportZoomUI?.reset({ silent: true }); S.zoomScale = 1;
  Object.assign(S, { rosterDrag: { active: false }, rosterRenderPending: false, rosterReorderMode: false, rosterOrderSaving: 0, rosterOrderPending: null, rosterOrderGen: (S.rosterOrderGen || 0) + 1, rosterOrderConfirmed: null, pendingRosterFocusKey: null });
  $('pane-agents')?.classList.remove('is-reorder-mode');
  S.dmPage = 1; S.pinnedPage = 1; S.teamPage = 1; S.groupPage = 1; S.taskPages = {};
  S.controlPage = 1; S.projectsPage = 1; S.needsPage = 1;
  S.poolsPage = 1; S.poolsLoosePage = 1; S.poolMemberPages = {}; S.pendingProjectPageId = null; S.revokedAdminPage = 1;
  S.agentPages = { hosts: 1, groups: {}, pools: {}, revoked: 1 };
  S.qs.page = 1; S.qs.sel = 0;
  S.qs.msgSeq = (S.qs.msgSeq || 0) + 1;
  S.qs.widgetSeq = (S.qs.widgetSeq || 0) + 1;
  S.qs.remoteSeq = (S.qs.remoteSeq || 0) + 1;
  clearTimeout(S.qs.remoteTimer);
  clearTimeout(S.qs.msgTimer);
  clearTimeout(S.qs.widgetTimer);
  if (S.qs.msgAbort) { S.qs.msgAbort.abort(); S.qs.msgAbort = null; }
  if (S.qs.widgetAbort) { S.qs.widgetAbort.abort(); S.qs.widgetAbort = null; }
  S.qs.all = []; S.qs.items = []; S.qs.msgs = []; S.qs.msgQ = ''; S.qs.widgets = []; S.qs.widgetQ = '';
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
  if (recentViews) recentViews.seed(null);
  if (jumplist) jumplist.clear();
  if (chatTabs) chatTabs.clear();
  cancelChatTabDrag(false);
  activeChatTabKey = null;
  convScrollPos.clear();
  lastScrolledChatTabKey = null;
  renderChatTabs();
  storageSnapshot = null;
  safeResetMemoryCitations();
  const omToasts = $('org-memory-dialog')?.querySelector('.toasts');
  if (omToasts) clear(omToasts);
  resetRefTipCaches();
  closeRefChoiceMenu(false);
  hashChips.reset();
  if (commentsUI) commentsUI.resetConv(true);
  if (pinsUI) pinsUI.reset();
  S.pinsCache.clear();
  S.pinsSeq += 1;
  S.rx.writes.clear(); S.rx.probe.clear(); S.rx.shown.clear(); S.rx.inflight.clear();
  const r = S.resync;
  clearTimeout(r.timer);
  clearTimeout(r.replayTimer);
  r.pending = false; r.inflight = false; r.again = false; r.attempt = 0; r.initial = false; r.mode = null; r.replayTimer = null; r.dirty = null;
  clearTimeout(S.pending.timer);
  S.pending.dirty = emptyDirty();
  S.pending.since = 0;
  editingServer = null;
  $('server-form')?.reset();
  $('host-form')?.reset();
  $('pool-rename-form')?.reset();
  $('avatar-form')?.reset();
  if ($('lifecycle-body')) delete $('lifecycle-body').dataset.messageId;
  if ($('avatar-dialog')?.open) $('avatar-dialog').close();
  if ($('pool-dialog') && $('pool-dialog').open) $('pool-dialog').close();
  S.menuHost = null;
  if (agentMemoryDrawer) agentMemoryDrawer.reset();
  S.agentDiagOpen.clear();
}
