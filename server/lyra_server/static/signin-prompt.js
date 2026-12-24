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
