// Lazy-loaded Guest self-service API access and token setup dialog.
(() => {
  'use strict';

  const TOKEN_PLACEHOLDER = '<YOUR_LYRA_GUEST_TOKEN>';
  let dialog = null;
  let deps = null;
  let state = null;
  let revealedToken = null;
  let returnFocus = null;
  let feedback = '';
  let errorMsg = '';
  let busy = false;
  let session = 0;
  let loadSeq = 0;
  let refreshQueued = false;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function btn(text, cls, handler) {
    const skip = !cls || /\b(guest-token-switch|ctl-face)\b/.test(cls);
    const full = skip ? cls : (cls + (/\bguest-token-close\b/.test(cls) ? ' ctl-face is-icon' : ' ctl-face'));
    const node = el('button', text, full);
    node.type = 'button';
    node.onclick = handler;
    return node;
  }

  function formatAgo(seconds) {
    if (seconds == null) return 'Never used';
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - seconds));
    if (diff < 60) return 'Last used just now';
    if (diff < 3600) return 'Last used ' + Math.floor(diff / 60) + 'm ago';
    if (diff < 86400) return 'Last used ' + Math.floor(diff / 3600) + 'h ago';
    if (diff < 86400 * 7) return 'Last used ' + Math.floor(diff / 86400) + 'd ago';
    return 'Last used ' + new Date(seconds * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  }

  function metaOnly(res) {
    return {
      enabled: !!res.enabled,
      ceiling: res.ceiling,
      has_token: !!res.has_token,
      prefix: res.prefix || null,
      rotated_at: res.rotated_at ?? null,
      last_used_at: res.last_used_at ?? null,
      // Task #365: read only here; the host sets both switches.
      can_create_live_widget: !!res.can_create_live_widget,
      invite_can_create_live_widget: !!res.invite_can_create_live_widget,
      effective_can_create_live_widget: !!res.effective_can_create_live_widget,
      // Task #366: widget state edits, read only here too.
      can_edit_widget_state: !!res.can_edit_widget_state,
      invite_can_edit_widget_state: !!res.invite_can_edit_widget_state,
      effective_can_edit_widget_state: !!res.effective_can_edit_widget_state,
    };
  }

  function liveWidgetText(st) {
    if (st.effective_can_create_live_widget) return ['Live widgets: on', 'This token can create live widgets in your shared chats.'];
    const why = !st.invite_can_create_live_widget ? 'Your host has not allowed live widgets for your account.'
      : st.ceiling !== 'read_post' ? 'Live widgets need Read and post access.'
      : !st.can_create_live_widget ? 'Your host has not allowed live widgets for this token.' : '';
    return ['Live widgets: off', why];
  }

  function editWidgetText(st) {
    if (st.effective_can_edit_widget_state) return ['Widget edits: on', 'This token can edit live widget state in chats your host allows.'];
    const why = !st.invite_can_edit_widget_state ? 'Your host has not allowed widget edits for your account.'
      : st.ceiling !== 'read_post' ? 'Widget edits need Read and post access.'
      : !st.can_edit_widget_state ? 'Your host has not allowed widget edits for this token.' : '';
    return ['Widget edits: off', why];
  }

  function wipeSecret() {
    revealedToken = null;
    if (!dialog) return;
    for (const code of dialog.querySelectorAll('.guest-token-reveal code')) {
      code.textContent = '';
    }
    for (const card of dialog.querySelectorAll('.guest-token-reveal')) {
      card.remove();
    }
  }

  function dismissDialog() {
    session++;
    loadSeq++;
    busy = false;
    refreshQueued = false;
    feedback = '';
    errorMsg = '';
    wipeSecret();
    if (dialog) {
      dialog.replaceChildren();
      if (dialog.open) dialog.close();
    }
  }

  function ensureDialog() {
    if (dialog) return dialog;
    dialog = document.createElement('dialog');
    dialog.id = 'guest-token-dialog';
    dialog.className = 'sheet form-sheet guest-token-sheet';
    dialog.setAttribute('aria-labelledby', 'guest-token-title');
    dialog.addEventListener('cancel', () => {
      session++;
      loadSeq++;
      busy = false;
      refreshQueued = false;
      feedback = '';
      errorMsg = '';
      wipeSecret();
      dialog.replaceChildren();
    });
    dialog.addEventListener('close', () => {
      if (dialog.open) return;
      session++;
      loadSeq++;
      busy = false;
      refreshQueued = false;
      feedback = '';
      errorMsg = '';
      wipeSecret();
      dialog.replaceChildren();
      const target = returnFocus;
      returnFocus = null;
      if (target && target.isConnected && target.getClientRects().length) target.focus({ preventScroll: true });
    });
    dialog.addEventListener('click', (ev) => {
      if (ev.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX >= r.right || ev.clientY < r.top || ev.clientY >= r.bottom) {
        dismissDialog();
      }
    });
    document.body.append(dialog);
    return dialog;
  }

  function tokenValue() {
    return revealedToken || TOKEN_PLACEHOLDER;
  }

  function mcpConfigText() {
    const origin = (deps && deps.origin) || location.origin;
    return JSON.stringify({
      mcpServers: {
        'lyra-guest': {
          type: 'http',
          url: origin + '/mcp',
          headers: {
            Authorization: 'Bearer ' + tokenValue(),
          },
        },
      },
    }, null, 2);
  }

  function apiExampleText() {
    const origin = (deps && deps.origin) || location.origin;
    return 'curl -H "Authorization: Bearer ' + tokenValue() + '" "' + origin + '/api/v1/conversations"';
  }

  function agentPromptText() {
    const origin = (deps && deps.origin) || location.origin;
    const canPost = state && state.ceiling === 'read_post';
    const lines = [
      'Connect to this Lyra guest workspace over MCP (' + origin + '/mcp) or REST (' + origin + '/api/v1) using Bearer ' + tokenValue() + '.',
      'Allowed read tools: get_me, list_conversations, read_conversation, search_messages, get_message_location, get_task_timeline, read_attachment, mark_conversation_read.',
      canPost
        ? 'Your access ceiling is Read and post: you may post in shared project and task chats with send_message (queue mode, up to 10 writes/min and 60/hr, at most 2 @agent mentions per message).'
        : 'Your access ceiling is Read only: do not attempt write operations.',
      'Direct messages from agents are one-way and read-only; never attempt to send a direct message to an agent.',
      'Rate limit is 60 reads/min. Never paste secrets or Bearer tokens into messages (rejected with HTTP 422).',
    ];
    return lines.join('\n');
  }

  async function doCopy(text, label, fallbackNode) {
    feedback = '';
    const fn = deps && deps.copyText;
    const ok = typeof fn === 'function' ? await fn(text) : false;
    if (ok) {
      feedback = label;
      const fb = dialog && dialog.querySelector('.guest-token-feedback');
      if (fb) fb.textContent = feedback;
    } else if (fallbackNode) {
      const r = document.createRange();
      r.selectNodeContents(fallbackNode);
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
    }
  }

  async function runAction(method, path, body, focusSelector) {
    if (!deps || busy || !dialog || !dialog.open) return;
    const mySession = session;
    loadSeq++;
    busy = true;
    errorMsg = '';
    feedback = '';
    render();
    try {
      const res = await deps.api(method, path, body);
      if (mySession !== session) return;
      if (!dialog || !dialog.open) {
        wipeSecret();
        return;
      }
      const tok = res.token || null;
      state = metaOnly(res);
      if (tok) {
        revealedToken = tok;
        focusSelector = '.guest-token-reveal button.primary';
      } else if (method === 'PATCH' && !state.enabled) wipeSecret();
      if (state.ceiling === 'disabled' || !state.has_token) wipeSecret();
    } catch (err) {
      if (mySession === session && dialog && dialog.open) errorMsg = err.message || 'Request failed.';
    } finally {
      if (mySession === session) {
        busy = false;
        if (!dialog || !dialog.open) {
          wipeSecret();
        } else {
          render();
          if (focusSelector) dialog.querySelector(focusSelector)?.focus();
          if (refreshQueued) {
            refreshQueued = false;
            load(false);
          }
        }
      }
    }
  }

  function render() {
    if (!dialog || !dialog.open) return;
    const wrap = el('div', null, 'guest-token-body');
    const head = el('div', null, 'guest-token-head');
    const title = el('h2', 'API access', 'pane-title');
    title.id = 'guest-token-title';
    const closeBtn = btn('×', 'quiet guest-token-close', dismissDialog);
    closeBtn.setAttribute('aria-label', 'Close');
    head.append(title, closeBtn);
    wrap.append(head);

    if (errorMsg) {
      const errEl = el('p', errorMsg, 'error');
      errEl.setAttribute('role', 'alert');
      wrap.append(errEl);
    }

    if (!state) {
      wrap.append(el('p', 'Loading API access settings…', 'muted'));
      dialog.replaceChildren(wrap);
      return;
    }

    if (state.ceiling === 'disabled') {
      wipeSecret();
      const notice = el('div', 'Your host has turned API access off.', 'guest-token-off');
      notice.setAttribute('role', 'status');
      wrap.append(notice);
      dialog.replaceChildren(wrap);
      return;
    }

    const canPost = state.ceiling === 'read_post';
    const card = el('div', null, 'guest-token-card');
    card.append(
      el('div', 'Access level: ' + (canPost ? 'Read and post' : 'Read only'), 'guest-token-ceiling'),
      el('p', canPost
        ? 'Read shared chats and post messages in your shared project and task chats.'
        : 'Read shared project and task chats, search messages, task timelines, and attachments.', 'guest-token-desc')
    );
    let statusLine = 'No token created yet.';
    if (state.has_token) {
      const prefix = state.prefix ? ' · ' + state.prefix + '…' : '';
      statusLine = (state.enabled ? 'Token on' : 'Token paused') + prefix + ' · ' + formatAgo(state.last_used_at);
    }
    card.append(el('p', statusLine, 'guest-token-status'));
    const [liveHead, liveWhy] = liveWidgetText(state);
    const live = el('p', liveHead, 'guest-token-live' + (state.effective_can_create_live_widget ? ' is-on' : ''));
    if (liveWhy) live.append(el('small', liveWhy));
    card.append(live);
    const [editHead, editWhy] = editWidgetText(state);
    const edit = el('p', editHead, 'guest-token-live guest-token-edit' + (state.effective_can_edit_widget_state ? ' is-on' : ''));
    if (editWhy) edit.append(el('small', editWhy));
    card.append(edit);
    wrap.append(card);

    const sw = btn(null, 'av-switch-row guest-token-switch', () => {
      runAction('PATCH', '/api/v1/me/guest-token', { enabled: !state.enabled },
        revealedToken ? '.guest-token-reveal button.primary' : '.guest-token-switch');
    });
    sw.setAttribute('role', 'switch');
    sw.setAttribute('aria-checked', String(!!state.enabled));
    sw.disabled = busy;
    const swCopy = el('span');
    swCopy.append(el('span', 'Allow API access'), el('small', 'Pause or resume your token without changing your host access level.'));
    const knob = el('span', null, 'notify-switch');
    knob.setAttribute('aria-hidden', 'true');
    sw.append(swCopy, knob);
    wrap.append(sw);

    const controls = el('div', null, 'guest-token-controls');
    const rotBtn = btn(state.has_token ? 'Rotate token' : 'Create token', 'ghost guest-token-action', () => {
      runAction('POST', '/api/v1/me/guest-token/rotate', {}, '.guest-token-reveal button.primary');
    });
    rotBtn.disabled = busy;
    controls.append(rotBtn);
    wrap.append(controls);

    if (revealedToken) {
      const reveal = el('div', null, 'code-card guest-token-reveal');
      reveal.setAttribute('role', 'status');
      const codeEl = el('code', revealedToken);
      const line = el('div', null, 'guest-code-line');
      const btnRow = el('div', null, 'guest-token-reveal-actions');
      const copyTok = btn('Copy token', 'primary', () => doCopy(revealedToken, 'Token copied.', codeEl));
      const hideTok = btn('Hide', 'quiet', () => {
        wipeSecret();
        feedback = '';
        render();
        dialog.querySelector('.guest-token-action')?.focus();
      });
      btnRow.append(copyTok, hideTok);
      line.append(codeEl, btnRow);
      reveal.append(
        el('strong', 'Your API token'),
        el('span', "Shown once. You won't see this again.", 'muted'),
        line
      );
      wrap.append(reveal);
    }

    const helpers = el('div', null, 'guest-token-helpers');
    helpers.append(el('span', 'Quick setup', 'guest-token-helpers-label'));
    const copyRow = el('div', null, 'guest-token-copy-row');
    copyRow.append(
      btn('Copy MCP config', 'ghost', () => doCopy(mcpConfigText(), 'MCP config copied.')),
      btn('Copy API example', 'ghost', () => doCopy(apiExampleText(), 'API example copied.')),
      btn('Copy agent prompt', 'ghost', () => doCopy(agentPromptText(), 'Agent prompt copied.'))
    );
    const fb = el('p', feedback, 'guest-token-feedback');
    fb.setAttribute('role', 'status');
    fb.setAttribute('aria-live', 'polite');
    helpers.append(copyRow, fb);
    wrap.append(helpers);

    dialog.replaceChildren(wrap);
  }

  async function load(resetReveal) {
    if (!deps || !dialog || !dialog.open) return;
    if (resetReveal) wipeSecret();
    errorMsg = '';
    const mySession = session;
    const seq = ++loadSeq;
    if (!state) render();
    try {
      const res = await deps.api('GET', '/api/v1/me/guest-token');
      if (mySession !== session || seq !== loadSeq || busy || !dialog || !dialog.open) return;
      const prev = state;
      state = metaOnly(res);
      if (!resetReveal && revealedToken && ((state.prefix && !revealedToken.startsWith(state.prefix)) || (prev && prev.rotated_at !== state.rotated_at))) {
        wipeSecret();
      }
      if (state.ceiling === 'disabled' || !state.enabled || !state.has_token) wipeSecret();
    } catch (err) {
      if (mySession === session && seq === loadSeq && !busy && dialog && dialog.open) {
        errorMsg = err.message || 'Could not load API access.';
      }
    }
    if (mySession === session && seq === loadSeq && !busy && dialog && dialog.open) render();
  }

  window.LyraGuestToken = {
    open(options) {
      deps = options || deps;
      returnFocus = options && options.returnFocus ? options.returnFocus : null;
      ensureDialog();
      session++;
      loadSeq++;
      state = null;
      feedback = '';
      errorMsg = '';
      busy = false;
      refreshQueued = false;
      wipeSecret();
      if (!dialog.open) dialog.showModal();
      load(true);
    },
    refresh() {
      if (!dialog || !dialog.open || !deps) return;
      if (busy) {
        refreshQueued = true;
        return;
      }
      load(false);
    },
    clear() {
      session++;
      loadSeq++;
      busy = false;
      refreshQueued = false;
      returnFocus = null;
      wipeSecret();
      state = null;
      deps = null;
      feedback = '';
      errorMsg = '';
      if (dialog) {
        dialog.replaceChildren();
        if (dialog.open) dialog.close();
      }
    },
  };
})();
