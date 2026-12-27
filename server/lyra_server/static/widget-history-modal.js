/* A preview uses the board's isolated shell, never a card, live state, MessageChannel or capability. */
(function (root) {
  'use strict';
  function node(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function action(label, fn, primary) {
    const b = node('button', (primary ? 'primary' : 'ghost') + ' ctl-face', label);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }

  // Executed only inside the opaque sandbox. Supply empty initial values to render the layout.
  function previewOnly(theme) {
    const state = { public: {}, private: null, recent_chat: [], my_action: null, ended: false };
    const viewport = { width: innerWidth, height: innerHeight, preview: true };
    const doc = document.documentElement;
    doc.dataset.theme = theme.scheme;
    doc.style.colorScheme = theme.scheme;
    for (const [key, value] of Object.entries(theme.tokens)) doc.style.setProperty('--lw-' + key, value);
    Object.defineProperty(window, 'LyraWidget', { value: Object.freeze({
      version: 1, features: {}, state, viewport, viewer: null,
      onState(cb) { cb(state); }, onTheme(cb) { cb(theme); }, onViewport(cb) { cb(viewport); },
      onRestore() {}, resize() {}, expand() {}, save() {},
      act() { return Promise.reject({ code: 'read_only', message: 'Preview is read-only.' }); },
    }) });
  }

  function open({ dlg, body, foot, close }, { mid, api, shell, css, csp, resolveTheme, restored }) {
    const base = '/api/v1/messages/' + mid + '/widget/';
    dlg.classList.add('wh-dialog');
    const sub = dlg.querySelector('.lw-dlg-sub');
    const status = node('p', 'wh-status', 'Loading versions…');
    status.setAttribute('role', 'status');
    const list = node('ol', 'wh-timeline');
    list.setAttribute('aria-label', 'Versions, newest first');
    body.append(status, list);
    foot.append(node('span', '', 'Retaining up to 30 code snapshots · Restoring preserves state and records'));
    let panel, trigger, boot, busy = false;
    function clearPanel(focus) {
      if (boot) root.removeEventListener('message', boot);
      boot = null;
      if (panel) panel.remove();
      panel = null;
      if (trigger) {
        trigger.setAttribute('aria-expanded', 'false');
        if (focus) trigger.focus({ preventScroll: true });
      }
      trigger = null;
    }
    dlg.addEventListener('close', () => clearPanel(false), { once: true });
    dlg.addEventListener('cancel', (e) => {
      if (panel) { e.preventDefault(); if (!busy) clearPanel(true); }
    });
    function expand(row, button) {
      const same = trigger === button;
      clearPanel(same);
      if (same) return null;
      trigger = button;
      button.setAttribute('aria-expanded', 'true');
      panel = node('section', 'wh-panel');
      row.append(panel);
      return panel;
    }
    async function preview(row, button, version) {
      const slot = expand(row, button);
      if (!slot) return;
      const label = 'Read-only preview of v' + version.seq + ' — interactive writes disabled';
      const banner = node('div', 'wh-banner', label);
      slot.append(banner);
      try {
        const bundle = await api('GET', base + 'revisions/' + version.seq + '/bundle');
        if (!dlg.open || slot !== panel) return;
        if (bundle.sha256 !== version.bundle_sha256) throw new Error('Version changed. Reopen version history.');
        const frame = node('iframe', 'wh-frame');
        frame.title = label;
        frame.inert = true;
        frame.tabIndex = -1;
        frame.setAttribute('sandbox', 'allow-scripts');
        frame.referrerPolicy = 'no-referrer';
        boot = (ev) => {
          if (!dlg.open || panel !== slot || ev.source !== frame.contentWindow ||
              ev.origin !== 'null' || ev.data?.type !== 'lw:shell') return;
          root.removeEventListener('message', boot);
          boot = null;
          const theme = JSON.stringify(resolveTheme()).replace(/</g, '\\u003c');
          const html = '<!doctype html><html><head><meta charset="utf-8">' +
            '<meta http-equiv="Content-Security-Policy" content="' + csp + '">' +
            '<style>' + css + '</style><script>(' + previewOnly.toString() + ')(' + theme + ');</script></head>' +
            bundle.html;
          ev.source.postMessage({ type: 'lw:boot', html }, '*');
        };
        root.addEventListener('message', boot);
        frame.src = shell;
        slot.append(frame);
        slot.scrollIntoView({ block: 'nearest' });
      } catch (e) {
        if (slot === panel) banner.textContent = e.message || 'Preview unavailable.';
      }
    }

    function confirmRestore(row, button, version, data) {
      const slot = expand(row, button);
      if (!slot) return;
      const linked = !data.linked ? '' : data.linked_count == null ? ' All active linked cards will update.'
        : ' All ' + data.linked_count + ' linked cards will update.';
      const question = node('p', '', 'Restore v' + version.seq +
        ' as a new revision? Only code changes — state and records are preserved.' + linked);
      question.id = dlg.getAttribute('aria-labelledby') + '-question';
      const cancel = action('Cancel', () => clearPanel(true));
      const approve = action('Confirm restore', async () => {
        if (busy || panel !== slot) return;
        busy = true;
        const controls = list.querySelectorAll('button');
        controls.forEach((b) => { b.disabled = true; });
        approve.textContent = 'Restoring…';
        try {
          await api('POST', base + 'rollback', { expected_rev: data.rev, target_seq: version.seq });
          if (dlg.open) dlg.close();
          restored();
        } catch (e) {
          if (!dlg.open) return;
          clearPanel(false);
          await load(e.code === 'stale_rev' || e.error === 'stale_rev'
            ? 'This widget changed. Review the latest versions before restoring.'
            : e.message || 'Could not restore this version.');
        } finally { busy = false; }
      }, true);
      approve.setAttribute('aria-describedby', question.id);
      const actions = node('div', 'wh-actions');
      actions.append(cancel, approve);
      slot.append(question, actions);
      cancel.focus({ preventScroll: true });
      slot.scrollIntoView({ block: 'nearest' });
    }

    function entry(v, data) {
      const row = node('li', 'wh-row');
      row.dataset.seq = v.seq;
      const head = node('div', 'wh-head');
      head.append(node('code', 'wh-version', 'v' + v.seq));
      if (v.current) {
        row.setAttribute('aria-current', 'true');
        head.append(node('span', 'wh-badge wh-current', 'Current'));
      }
      if (v.restored_from_seq) head.append(node('span', 'wh-badge', 'Restored from v' + v.restored_from_seq));
      const time = new Date(v.created_at * 1000).toLocaleString('en', {
        month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit',
      });
      const size = v.raw_bytes < 1024 ? v.raw_bytes + ' B' : (v.raw_bytes / 1024).toFixed(1) + ' KB';
      const meta = node('div', 'wh-meta', [v.actor_label, time, size, ''].join(' · '));
      meta.append(node('code', '', v.bundle_sha256.slice(0, 8)));
      row.append(head, node('p', 'wh-note', v.change_note || v.summary || v.title), meta);
      if (!v.current) {
        const actions = node('div', 'wh-actions');
        const add = (label, fn, primary) => {
          const b = action(label, () => fn(row, b, v, data), primary);
          b.setAttribute('aria-expanded', 'false');
          actions.append(b);
        };
        add('Preview', preview);
        if (v.can_restore) add('Restore', confirmRestore, true);
        row.append(actions);
      }
      return row;
    }

    async function load(message) {
      try {
        const data = await api('GET', base + 'revisions');
        if (!dlg.open) return;
        sub.textContent = data.title;
        if (data.linked) sub.append(node('span', 'wh-badge', data.linked_count == null
          ? 'Linked' : 'Linked · ' + data.linked_count + ' cards'));
        list.replaceChildren(...data.revisions.map((v) => entry(v, data)));
        status.textContent = message || '';
      } catch (e) {
        list.replaceChildren();
        status.textContent = e.message || 'Could not load version history.';
      }
      if (message && dlg.open) close.focus();
      body.scrollTop = 0;
    }
    load();
  }
  root.LyraWidgetHistory = { open };
})(window);
