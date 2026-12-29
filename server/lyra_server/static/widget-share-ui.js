/* Owner-only, loaded on the first Share to Web gesture. All values in this
   dialog, including one-time codes, are discarded with the dialog. */
(function (root) {
  'use strict';
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = 'wsu-' + cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function button(text, act, fn, style = 'ghost') {
    const b = el('button', '', text);
    b.className = style + ' ctl-face';
    b.dataset.share = act;
    b.type = fn ? 'button' : 'submit';
    b.onclick = fn;
    return b;
  }
  const time = seconds => new Date(seconds * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  const link = share => new URL(share.url, location.origin).href;
  function generate() {
    const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';
    let code = '';
    while (code.length < 8) {
      const byte = crypto.getRandomValues(new Uint8Array(1))[0];
      if (byte < 256 - 256 % chars.length) code += chars[byte % chars.length];
    }
    return code;
  }

  function open({ dlg, body, foot }, { mid, api }) {
    dlg.classList.add('wsu-dialog');
    const title = dlg.querySelector('h2'), sub = dlg.querySelector('.lw-dlg-sub');
    const name = sub?.textContent;
    const widget = '/api/v1/widgets/' + mid + '/shares', index = '/api/v1/widget-shares';
    const status = el('div', 'status');
    status.setAttribute('role', 'status');
    let all = false, busy = false, rows = [], sequence = 0;
    const nav = button('Public Shares', 'all', () => { all = !all; load(); });
    foot.append(status, nav);

    function note(text, bad = false) {
      status.classList.toggle('is-error', bad);
      status.textContent = text;
    }
    function copy(label, act, text) {
      return button(label, act, async () => {
        try {
          await navigator.clipboard.writeText(text);
          note('Copied.');
        } catch (_) { note('Select the text and copy it manually.', true); }
      });
    }
    function field(parent, name, control, id) {
      const label = el('label', '', name);
      label.htmlFor = control.id = 'wsu-' + id;
      parent.append(label, control);
    }
    function codeField(form, generateIfBlank) {
      const group = el('div', 'code');
      const control = el('input');
      control.type = 'text';
      control.autocomplete = 'off';
      control.spellcheck = false;
      control.autocapitalize = 'none';
      control.setAttribute('autocorrect', 'off');
      control.enterKeyHint = 'go';
      control.placeholder = generateIfBlank ? 'Blank generates a code' : '4–32 characters';
      control.required = !generateIfBlank;
      field(form, 'Access code', control, 'code');
      form.append(group);
      const generateButton = button('Generate', 'generate', () => {
        const value = generate();
        control.focus();
        control.select();
        // Keep replacement in the field's native undo history where supported.
        if (document.activeElement !== control || !document.execCommand?.('insertText', false, value)) control.value = value;
        control.select();
      });
      generateButton.onpointerdown = e => {
        if (document.activeElement === control) e.preventDefault();
      };
      control.addEventListener('compositionstart', () => { generateButton.disabled = true; });
      control.addEventListener('compositionend', () => { generateButton.disabled = false; });
      group.append(control, generateButton);
      return control;
    }
    function expiryField(form) {
      const choice = el('select');
      for (const [key, text] of [['24h', '24 hours'], ['7d', '7 days'], ['30d', '30 days'],
        ['custom', 'Custom date and time'], ['never', 'No expiry']]) choice.add(new Option(text, key));
      choice.value = '7d';
      field(form, 'Expires in', choice, 'expiry');
      const date = el('input');
      date.type = 'datetime-local';
      date.setAttribute('aria-label', 'Expiration in local time');
      date.hidden = true;
      choice.onchange = () => {
        date.required = choice.value === 'custom';
        date.hidden = !date.required;
      };
      form.append(date);
      return () => choice.value === 'custom' ? { expires_at: Math.floor(new Date(date.value).getTime() / 1000) }
        : { expires_in: choice.value };
    }

    // Render the editor in place of the list. A long list can never push the
    // confirmation below another share or leave two active code fields.
    function editor(kind, share, back) {
      const [label, hint] = {
        create: ['Create link', 'Anyone with the link and code can view the published widget, its public data and bound images. Later edits stay in chat until you publish again.'],
        rotate: ['Rotate code', 'This signs out current visitors. The link stays the same.'],
        expiry: ['Save expiry', 'The new period starts now. Extending an expired link makes it available again.'],
        refresh: ['Update published snapshot', 'Replace this snapshot with the current widget, public data and bound images. The link and code stay the same.'],
        revoke: ['Revoke link', 'This permanently disables the link and signs out current visitors.'],
      }[kind];
      const form = el('form', 'editor');
      if (share) form.append(el('h3', '', share.title_snapshot), el('p', 'link', link(share)));
      form.append(el('p', 'hint', hint));
      const code = ['create', 'rotate'].includes(kind) ? codeField(form, kind === 'create') : null;
      const expiry = ['create', 'expiry'].includes(kind) ? expiryField(form) : null;
      const actions = el('div', 'actions');
      if (share) actions.append(button('Cancel', 'cancel', back));
      actions.append(button(label, 'confirm-' + kind, null, kind === 'revoke' ? 'danger' : 'primary'));
      form.append(actions);
      form.onsubmit = async e => {
        e.preventDefault();
        if (busy) return;
        const payload = expiry ? expiry() : {};
        if (code && (code.required || code.value)) {
          const value = code.value;
          if (value.trim() !== value || !/^[^\p{C}\p{Zl}\p{Zp}]{4,32}$/u.test(value)) {
            note('Use 4–32 printable characters with no outer spaces.', true);
            code.focus();
            return;
          }
          payload.passcode = value;
        }
        if ('expires_at' in payload && !(payload.expires_at > Date.now() / 1000)) {
          note('Choose a future date and time.', true);
          return;
        }
        const patch = kind === 'rotate' || kind === 'expiry';
        const path = share ? index + '/' + share.id + (patch ? '' : '/' + kind) : widget;
        busy = nav.disabled = form.inert = true;
        note('Saving…');
        try {
          const result = await api(patch ? 'PATCH' : 'POST', path, payload);
          if (!dlg.open) return;
          const updated = result.share;
          rows = [updated, ...rows.filter(r => r.id !== updated.id)];
          render(code ? { id: updated.id, code: result.passcode ?? payload.passcode } : null);
          note({ create: 'Link created.', rotate: 'Code changed.', refresh: 'Snapshot updated.',
            expiry: 'Expiry updated.', revoke: 'Link revoked.' }[kind]);
        } catch (error) {
          if (error.data?.error === 'share_snapshot_incomplete' && dlg.open) {
            // The link expired and lost media while the editor was open. Reload metadata only.
            await load();
            body.querySelector('[data-id="' + share.id + '"] [data-share="refresh"]')?.focus();
            note('Renewal failed. Update the published snapshot first.', true);
            return;
          }
          note(({ bad_passcode: 'Choose a different printable code.', bad_expiry: 'Choose a valid future time.',
            share_revoked: 'This link was revoked.', widget_cancelled: 'This widget is unavailable.' })[error.data?.error]
            || 'Could not confirm the change. Check Public Shares before retrying.', true);
        } finally {
          busy = nav.disabled = form.inert = false;
        }
      };
      return form;
    }

    function entry(share, code) {
      const row = el('section', 'row');
      row.dataset.id = share.id;
      const heading = el('div', 'heading');
      const state = el('span', 'state', { active: 'Active', expired: 'Expired', revoked: 'Revoked' }[share.status]);
      row.dataset.status = share.status;
      heading.append(el('h3', '', share.title_snapshot), state);
      const address = link(share);
      const views = share.view_count + (share.view_count === 1 ? ' view' : ' views');
      const last = share.last_accessed_at ? 'Last viewed ' + time(share.last_accessed_at) : 'Never viewed';
      const expiry = share.expires_at ? (share.status === 'expired' ? 'Expired ' : 'Expires ') + time(share.expires_at) : 'No expiry';
      row.append(heading, el('p', 'link', address), el('p', 'meta', views + ' · ' + last),
        el('p', 'meta', share.revoked_at ? 'Revoked ' + time(share.revoked_at) : expiry));
      if (share.status === 'revoked') return row;
      if (code) {
        const receipt = el('div', 'receipt');
        receipt.append(el('span', '', 'Access code · shown once'), el('strong', '', code),
          copy('Copy code', 'copy-code', code), copy('Copy link & code', 'copy-both', address + '\nAccess code: ' + code));
        row.append(receipt);
      }
      const actions = el('div', 'actions');
      function edit(kind, text, target = actions, style = 'ghost') {
        const b = button(text, kind, () => {
          note('');
          const form = editor(kind, share, () => {
            render();
            body.querySelector('[data-id="' + share.id + '"] [data-share="' + kind + '"]')?.focus();
          });
          body.replaceChildren(form);
          body.scrollTop = 0;
          form.querySelector('input,select,button').focus();
        }, style);
        target.append(b);
      }
      actions.append(copy('Copy link', 'copy-link', address));
      edit('rotate', 'Rotate code');
      if (!share.snapshot_incomplete || share.status !== 'expired') edit('expiry', 'Change expiry');
      edit('revoke', 'Revoke', actions, 'danger');
      if (share.widget_cancelled) {
        row.append(el('p', 'hint', share.snapshot_incomplete ? 'Snapshot incomplete. The original is unavailable for updates.'
          : 'Original unavailable. The published copy is still stored.'));
      } else {
        const changed = share.stale_snapshot || share.snapshot_incomplete;
        const published = el('div', changed ? 'stale' : 'published');
        const message = share.snapshot_incomplete ? 'Snapshot incomplete. Update it before renewing this link.'
          : share.stale_snapshot ? 'Unpublished changes' : 'Published ' + time(share.snapshot_updated_at);
        published.append(el('span', '', message));
        edit('refresh', 'Update published snapshot', published, changed ? 'primary' : 'ghost');
        row.append(published);
      }
      row.append(actions);
      return row;
    }
    function render(receipt) {
      note('');
      body.replaceChildren();
      if (!all && !receipt) body.append(editor('create'));
      if (receipt && !all) body.append(button('New link', 'new', () => render(), 'ghost'));
      if (rows.length && !all && !receipt) body.append(el('h3', 'caption', 'Links for this widget'));
      for (const share of rows) body.append(entry(share, receipt?.id === share.id ? receipt.code : null));
      if (!rows.length && all) body.append(el('p', 'hint', 'No public links yet.'));
      body.scrollTop = 0;
      if (receipt) body.querySelector('[data-share="copy-code"]')?.focus({ preventScroll: true });
    }
    async function load() {
      const seq = ++sequence;
      title.textContent = all ? 'Public Shares' : 'Share to Web';
      if (sub) sub.textContent = all ? 'All published widget links' : name;
      nav.textContent = all ? 'Back to widget' : 'Public Shares';
      note('');
      body.replaceChildren(el('p', 'hint', 'Loading links…'));
      try {
        const data = await api('GET', all ? index : widget);
        if (seq !== sequence || !dlg.open) return;
        rows = data.shares;
        render();
      } catch (_) {
        if (seq === sequence && dlg.open) body.replaceChildren(el('p', 'hint', 'Could not load links.'), button('Retry', 'retry', load));
      }
    }
    dlg.addEventListener('close', () => { sequence++; body.replaceChildren(); }, { once: true });
    load();
  }
  root.LyraWidgetShare = { open };
})(window);
