// Only loaded on sign-in pages. Keep the board and standalone forms in sync.
'use strict';

function bindSigninControls(form, chooseRole) {
  const user = form.elements.username, pass = form.elements.password;
  const submit = form.querySelector('[type=submit]');
  const roles = [...form.querySelectorAll('[data-login-role]')];
  const error = form.querySelector('[role=alert]');
  for (const field of [user, pass]) {
    field.setAttribute('autocapitalize', 'none');
    field.setAttribute('autocorrect', 'off');
    field.spellcheck = false;
    field.enterKeyHint = field === user ? 'next' : 'go';
  }

  // Keep the reveal button outside the label, leaving any password hint below it.
  const group = document.createElement('div'), box = document.createElement('div');
  const label = pass.parentNode, reveal = document.createElement('button');
  group.className = 'login-password';
  box.className = 'login-secret';
  label.htmlFor = pass.id;
  label.replaceWith(group);
  group.append(label, box);
  box.append(pass, reveal);
  const hint = label.querySelector('small');
  if (hint) group.append(hint);
  reveal.type = 'button';
  reveal.id = 'login-reveal';
  reveal.setAttribute('aria-controls', pass.id);
  function mask(hidden = true) {
    const type = hidden ? 'password' : 'text';
    if (pass.type !== type) {
      const {selectionStart, selectionEnd, selectionDirection} = pass;
      pass.type = type;
      pass.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
    }
    reveal.textContent = hidden ? 'Show' : 'Hide';
    reveal.setAttribute('aria-label', reveal.textContent + ' password');
  }
  mask();
  reveal.addEventListener('click', () => mask(pass.type !== 'password'));
  document.addEventListener('visibilitychange', () => { if (document.hidden) mask(); });
  window.addEventListener('pagehide', () => mask());
  form.addEventListener('submit', () => mask(), true);
  for (const b of [reveal, submit, ...roles]) {
    b.addEventListener('pointerdown', ev => {
      if (document.activeElement === user || document.activeElement === pass) ev.preventDefault();
    });
  }
  for (const b of roles) {
    b.addEventListener('click', () => chooseRole(b.dataset.loginRole));
    b.addEventListener('keydown', ev => {
      if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
      ev.preventDefault();
      const next = roles.find(other => other !== b);
      next.click();
      next.focus();
    });
  }
  function select(role) {
    mask();
    for (const b of roles) {
      const selected = b.dataset.loginRole === role;
      b.setAttribute('aria-checked', String(selected));
      b.tabIndex = selected ? 0 : -1;
    }
  }
  function busy(pending, title = 'Sign in') {
    submit.disabled = pending;
    submit.setAttribute('aria-busy', String(pending));
    submit.textContent = pending ? 'Signing in…' : title;
  }
  function showError(err, fallback) {
    const code = err.data?.error;
    let message = fallback || 'Sign-in failed. Please try again.';
    if (code === 'bad_credentials') {
      pass.value = '';
      message = 'Username or password is incorrect.';
      if (form.id === 'wa-login' && roles.length) message += ' Check that Owner or Guest is right.';
    } else if (err.status === 429) {
      const seconds = Number(err.data?.retry_after);
      message = 'Too many attempts. ' + (Number.isFinite(seconds) && seconds > 0
        ? 'Try again in ' + Math.ceil(seconds) + (seconds <= 1 ? ' second.' : ' seconds.') : 'Try again later.');
    } else if (err.code === 'timeout' || err.name === 'TimeoutError') {
      message = 'Sign-in timed out. Please try again.';
    } else if (err.name === 'AbortError') {
      message = 'Sign-in was interrupted. Please try again.';
    } else if (err.name === 'TypeError' || !navigator.onLine) {
      message = 'Unable to connect. Check your internet connection and try again.';
    }
    error.textContent = message;
    error.hidden = false;
  }
  return {select, busy, showError};
}
