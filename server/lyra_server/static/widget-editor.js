// Task #413: Lazy in-widget Editor & Reopen dialogs (loaded on demand by widgets.js).
(function (root) {
  'use strict';

  const DRAFT_PREFIX = 'lyra.widgetEditorDraft.v1:';
  const LEASE_RENEW_MS = 60000;
  const TITLE_MAX = 100;
  const SUMMARY_MAX = 500;
  const PUBLIC_MAX_BYTES = 16384;
  const HTML_MAX_BYTES = 262144;
  const enc = typeof TextEncoder !== 'undefined' ? new TextEncoder() : null;
  const utf8Bytes = (s) => (enc ? enc.encode(String(s)).length : unescape(encodeURIComponent(String(s))).length);
  const FIELD_DEFS = [
    ['title', 'title', 'Title'],
    ['summary', 'summary', 'Summary'],
    ['public', 'publicText', 'State'],
    ['html', 'html', 'HTML'],
  ];

  let seqId = 0;
  let activeEditor = null;

  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'text') n.textContent = String(v);
        else if (k === 'class') n.className = String(v);
        else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
        else n.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (const c of kids.flat()) {
      if (c == null || c === false) continue;
      n.append(typeof c === 'string' ? document.createTextNode(c) : c);
    }
    return n;
  }

  function isVisible(n) {
    return !!(n && n.isConnected && n.getClientRects && n.getClientRects().length);
  }

  function isTabbable(n) {
    if (!isVisible(n) || n.disabled) return false;
    if (n.getAttribute('aria-disabled') === 'true' || n.getAttribute('aria-hidden') === 'true') return false;
    if (n.closest('[aria-hidden="true"], [inert], [hidden]')) return false;
    if (n.tabIndex < 0) return false;
    return typeof getComputedStyle !== 'function' || getComputedStyle(n).visibility !== 'hidden';
  }

  function isTopDialog(dlg) {
    const open = document.querySelectorAll('dialog[open]');
    return open.length > 0 && open[open.length - 1] === dlg;
  }

  function trapDialogTab(dlg) {
    const onKey = (ev) => {
      if (!dlg.open || !dlg.isConnected) {
        root.removeEventListener('keydown', onKey, true);
        return;
      }
      if (!isTopDialog(dlg)) return;
      if (ev.key !== 'Tab' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || ev.keyCode === 229) return;
      const stops = Array.from(dlg.querySelectorAll('button, input, textarea, select, a[href], [tabindex]')).filter(isTabbable);
      if (!stops.length) return;
      ev.preventDefault();
      ev.stopPropagation();
      const cur = stops.indexOf(document.activeElement);
      const next = cur < 0
        ? (ev.shiftKey ? stops.length - 1 : 0)
        : (cur + (ev.shiftKey ? -1 : 1) + stops.length) % stops.length;
      stops[next].focus({ preventScroll: true });
    };
    root.addEventListener('keydown', onKey, true);
    dlg.addEventListener('close', () => root.removeEventListener('keydown', onKey, true), { once: true });
  }

  function draftPrefixForWidget(orgKey, viewerId, mid) {
    return DRAFT_PREFIX
      + encodeURIComponent(String(orgKey || 'local')) + ':'
      + encodeURIComponent(String(viewerId == null ? '0' : viewerId)) + ':'
      + String(mid) + ':';
  }

  function draftKey(orgKey, viewerId, mid, baseRev) {
    return draftPrefixForWidget(orgKey, viewerId, mid) + String(baseRev);
  }

  function readDraft(orgKey, viewerId, mid, curRev) {
    try {
      const exactKey = draftKey(orgKey, viewerId, mid, curRev);
      const exact = localStorage.getItem(exactKey);
      if (exact) return { key: exactKey, data: JSON.parse(exact), stale: false };
      const pref = draftPrefixForWidget(orgKey, viewerId, mid);
      let best = null;
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (!k || !k.startsWith(pref)) continue;
        const raw = localStorage.getItem(k);
        if (!raw) continue;
        const data = JSON.parse(raw);
        if (!best || (Number(data.savedAt) || 0) > (Number(best.data.savedAt) || 0)) {
          best = { key: k, data, stale: Number(data.baseRev) !== Number(curRev) };
        }
      }
      return best;
    } catch (_e) {
      return null;
    }
  }

  function saveDraft(orgKey, viewerId, mid, baseRev, payload) {
    try {
      const pref = draftPrefixForWidget(orgKey, viewerId, mid);
      const drop = [];
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (k && k.startsWith(pref) && k !== pref + String(baseRev)) drop.push(k);
      }
      for (const k of drop) localStorage.removeItem(k);
      localStorage.setItem(draftKey(orgKey, viewerId, mid, baseRev), JSON.stringify(payload));
    } catch (_e) { /* quota / private */ }
  }

  function removeWidgetDrafts(orgKey, viewerId, mid) {
    try {
      const pref = draftPrefixForWidget(orgKey, viewerId, mid);
      const drop = [];
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (k && k.startsWith(pref)) drop.push(k);
      }
      for (const k of drop) localStorage.removeItem(k);
    } catch (_e) { /* private */ }
  }

  function clearDraftsForSignOut(pid) {
    try {
      const wantViewer = pid == null ? null : encodeURIComponent(String(pid));
      const drop = [];
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (!k || !k.startsWith(DRAFT_PREFIX)) continue;
        if (wantViewer == null) {
          drop.push(k);
        } else {
          const parts = k.slice(DRAFT_PREFIX.length).split(':');
          if (parts.length >= 4 && parts[1] === wantViewer) drop.push(k);
        }
      }
      for (const k of drop) localStorage.removeItem(k);
    } catch (_e) { /* private */ }
  }

  function fmtTime(epochSec) {
    const n = Number(epochSec);
    if (!Number.isFinite(n) || n <= 0) return '';
    try {
      return new Date(n * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } catch (_e) {
      return '';
    }
  }

  function personLabel(p, fallback) {
    if (!p) return fallback || 'someone else';
    return p.display_name || p.handle || fallback || 'someone else';
  }

  function errMsg(e, fallback) {
    if (e && e.data && typeof e.data.message === 'string' && e.data.message) return e.data.message;
    if (e && typeof e.message === 'string' && e.message) return e.message;
    return fallback;
  }

  function errCode(e) {
    return e && e.data && typeof e.data.error === 'string' ? e.data.error : '';
  }

  function prettyJson(v) {
    try { return JSON.stringify(v === undefined ? {} : v, null, 2); }
    catch (_e) { return '{}'; }
  }

  async function copyToClipboard(text, ctx) {
    if (ctx && typeof ctx.copyText === 'function') {
      ctx.copyText(text);
      return;
    }
    try { await navigator.clipboard.writeText(text); } catch (_e) { /* ignore */ }
  }

  function buildDraftText(vals, showPublic, showHtml) {
    const parts = [`Title: ${vals.title}`, `Summary: ${vals.summary}`];
    if (showPublic) parts.push(`--- Public State (JSON) ---\n${vals.publicText}`);
    if (showHtml) parts.push(`--- HTML ---\n${vals.html}`);
    return parts.join('\n\n');
  }

  function fieldNamesText(set) {
    return FIELD_DEFS.filter(([f]) => set.has(f)).map(([, , label]) => label).join(', ');
  }

  // ---- Task #433: widgets that share code. Names come only from what the server lets this viewer read. ----
  const OP_DONE = {
    sync: 'Shared code synced.',
    detach: 'This copy no longer shares its code.',
    detach_all: 'Copies no longer share this code.',
  };

  // Server messages are sentences; a bare error code is not something to show.
  function sayErr(e, fallback) {
    const m = errMsg(e, '');
    return m && !/^[a-z0-9_]+$/.test(m) ? m : fallback;
  }

  function chatName(c, viewerId) {
    if (c.title) return c.title;
    if (c.kind === 'task') return 'Task chat';
    if (c.kind === 'project') return 'Project chat';
    const who = (c.members || []).filter((m) => String(m.id) !== String(viewerId)).map((m) => m.display_name || m.handle).filter(Boolean);
    return who.join(' and ') || 'Direct message';
  }

  function sharedChatsText(sc) {
    const names = Array.from(new Set((sc.chats || []).map((c) => c.conversation_title || 'a direct message')));
    if (sc.hidden_copies) names.push('other chats');
    if (!names.length) return '';
    const last = names.pop();
    return 'Also used in ' + (names.length ? names.join(', ') + ' and ' : '') + last + '.';
  }

  function smallDialog(W, ctx, cls, title, sub) {
    const back = document.activeElement;
    const id = 'lw-share-' + (++seqId);
    const dlg = el('dialog', { class: 'lw-dlg ' + cls, 'aria-labelledby': id + '-t' });
    const heading = el('h2', { class: 'lw-dlg-title', id: id + '-t', tabindex: '-1', text: title });
    const body = el('div', { class: 'lw-dlg-body' });
    const foot = el('div', { class: 'lw-dlg-foot' });
    const err = el('p', { class: 'lw-dlg-err', role: 'alert', hidden: true });
    const cancel = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: () => dlg.close() });
    foot.append(err, cancel);
    dlg.append(el('div', { class: 'lw-dlg-head' },
      el('div', { class: 'lw-dlg-titles' }, heading, sub ? el('p', { class: 'lw-dlg-sub', text: sub }) : null),
      el('button', { type: 'button', class: 'lw-dlg-x ctl-face is-icon', 'aria-label': 'Close', onclick: () => dlg.close() },
        ctx.ico ? ctx.ico('close') : '×')), body, foot);
    // Listed with the card's other dialogs, so signing out or losing the widget closes it: it names the viewer's chats.
    const entry = { dlg };
    W.dialogs = Object.assign(W.dialogs || {}, { [cls]: entry });
    dlg.addEventListener('close', () => {
      dlg.remove();
      if (W.dialogs && W.dialogs[cls] === entry) delete W.dialogs[cls];
      const target = isVisible(back) ? back : (isVisible(W.moreBtn) ? W.moreBtn : null);
      if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
    }, { once: true });
    document.body.append(dlg);
    dlg.showModal();
    trapDialogTab(dlg);
    heading.focus({ preventScroll: true });
    return { id, dlg, body, foot, cancel, say(msg) { err.textContent = msg || ''; err.hidden = !msg; } };
  }

  // Task #455: a widget that stopped sharing cannot join again, so both choices ask first. sc: the sharing as last read.
  function confirmStop(W, ctx, op, sc, run) {
    const all = op === 'detach_all', copies = (sc && sc.chats) || [], hidden = !!(sc && sc.hidden_copies);
    const d = smallDialog(W, ctx, 'lw-stopall-dlg', all ? 'Stop sharing all copies?' : 'Stop sharing this copy?');
    const rest = !hidden && copies.length === 1 ? ' The other copy stops sharing too, because it would be the only one left.'
      : sc && sc.is_original ? ' The other copies keep sharing without this original, and only people who can edit all of them can update them together.' : '';
    d.body.append(el('p', { class: 'lw-share-note', text: all
      ? `Every copy keeps the code it has now${hidden ? ', including copies in chats you can’t read' : ''}. Later changes stay in the chat where they are made.`
      : `This widget keeps the code it has now. Later changes to the shared code won’t reach it, and it can’t join again.${rest}` }));
    const go = el('button', { type: 'button', class: 'danger ctl-face lw-stopall-go', text: all ? 'Stop sharing all' : 'Stop sharing' });
    go.addEventListener('click', () => { d.dlg.close(); run(); });
    d.foot.append(go);
  }

  const postCodeOp = (W, op) => W.api('POST', `/api/v1/messages/${W.mid}/widget/code`, { op });

  function sharedCodeOp(W, ctx, op) {
    const run = async () => {
      let res = null;
      try {
        res = await postCodeOp(W, op);
        ctx.toast(OP_DONE[op]);
      } catch (e) {
        ctx.toast(sayErr(e, 'Could not change code sharing.'));
      }
      ctx.afterShared(W, res);
    };
    if (op === 'sync') run();
    else confirmStop(W, ctx, op, (W.codeInfo || W.state || {}).shared_code, run);
  }

  function openLink(W, ctx) {
    const viewerId = ctx.viewerId(), live = W.m.widget.mode === 'live', source = ctx.convId(W);
    const authored = (W.state && W.state.title) || W.m.widget.title || '';
    const copies = new Set((((W.codeInfo || W.state || {}).shared_code || {}).chats || []).map((c) => c.conversation_id));
    const d = smallDialog(W, ctx, 'lw-link-dlg', 'Use in another chat',
      live ? 'Adds a copy that shares this code and keeps its own state.' : 'Adds a copy that shares this code.');
    const listId = d.id + '-list';
    const search = el('input', {
      type: 'search', id: d.id + '-q', class: 'lw-input lw-link-q', placeholder: 'Search chats', autocomplete: 'off', spellcheck: 'false',
      role: 'combobox', 'aria-expanded': 'true', 'aria-autocomplete': 'list', 'aria-controls': listId,
    });
    const list = el('div', { id: listId, class: 'lw-link-list', role: 'listbox', 'aria-label': 'Chats' });
    const empty = el('p', { class: 'lw-dlg-empty lw-link-empty', role: 'status', text: 'Loading your chats…' });
    const runBox = el('div', { class: 'lw-ed-field', hidden: true });
    const title = el('input', {
      type: 'text', id: d.id + '-title', class: 'lw-input lw-link-title', maxlength: String(TITLE_MAX), placeholder: authored,
      autocomplete: 'off', spellcheck: 'false',
    });
    const field = (label, forId, ...kids) => el('div', { class: 'lw-ed-field' }, el('label', { class: 'lw-ed-label', for: forId, text: label }), ...kids);
    d.body.append(field('Chat', search.id, search, list, empty), runBox, field('Title (optional)', title.id, title,
      live ? el('p', { class: 'lw-ed-help', text: 'The copy starts with empty state. Give it its own title if this one describes the current state.' }) : null));
    const add = el('button', { type: 'button', class: 'primary ctl-face lw-link-go', text: 'Add to chat', disabled: true });
    d.foot.append(add);

    let chats = null, shown = [], active = -1, picked = null, controller = '', busy = false, key = '', keySig = '';
    const meta = (c) => [c.kind === 'project' ? 'Project' : c.kind === 'task' ? `Task #${c.task_id}` : 'Direct',
      copies.has(c.id) ? 'has a copy' : ''].filter(Boolean).join(' · ');
    const sync = () => { add.disabled = busy || !picked || (live && !controller); };
    const mark = () => {
      [...list.children].forEach((n, i) => {
        n.classList.toggle('is-active', i === active);
        n.setAttribute('aria-selected', String(shown[i] === picked));
      });
      const at = list.children[active];
      if (at) { search.setAttribute('aria-activedescendant', at.id); at.scrollIntoView({ block: 'nearest' }); }
      else search.removeAttribute('aria-activedescendant');
    };
    const paintRun = () => {
      controller = '';
      runBox.replaceChildren();
      runBox.hidden = !live || !picked;
      if (runBox.hidden) return;
      const agents = (picked.members || []).filter((m) => m.kind === 'agent' && m.status === 'admitted');
      if (!agents.length) {
        runBox.append(el('p', { class: 'lw-ed-help lw-link-none', role: 'status',
          text: 'No agent is in this chat, and a live widget needs one to run it. Add an agent there first, or choose another chat.' }));
        return;
      }
      const same = agents.find((m) => m.id === ctx.controllerId(W));
      const first = same || (agents.length === 1 ? agents[0] : null);
      controller = first ? String(first.id) : '';
      const sel = el('select', { id: d.id + '-run', class: 'lw-link-run' },
        first ? null : el('option', { value: '', text: 'Choose an agent' }),
        agents.map((m) => el('option', { value: String(m.id), text: m.display_name || m.handle })));
      sel.value = controller;
      sel.addEventListener('change', () => { controller = sel.value; d.say(''); sync(); });
      runBox.append(el('label', { class: 'lw-ed-label', for: sel.id, text: 'Agent that runs it' }), sel);
    };
    const pick = (i) => {
      if (busy || !shown[i]) return;
      active = i;
      if (picked !== shown[i]) { picked = shown[i]; d.say(''); paintRun(); }
      mark();
      sync();
    };
    const paint = () => {
      const q = search.value.trim().toLowerCase();
      shown = (chats || []).filter((c) => !q || c.name.toLowerCase().includes(q) || meta(c).toLowerCase().includes(q));
      // A chat the filter hides is no longer chosen: the button must never add to one that is not on screen.
      if (picked && !shown.includes(picked)) { picked = null; paintRun(); sync(); }
      active = shown.length ? Math.max(0, shown.indexOf(picked)) : -1;
      list.replaceChildren(...shown.map((c, i) => {
        const row = el('div', { class: 'lw-link-row', role: 'option', id: `${listId}-${i}`, 'data-conv-id': c.id },
          el('span', { class: 'lw-link-name', text: c.name }), el('span', { class: 'lw-link-meta', text: meta(c) }));
        row.addEventListener('click', () => pick(i));
        return row;
      }));
      list.hidden = !shown.length;
      empty.hidden = !!shown.length;
      if (chats) empty.textContent = q ? 'No chat matches.' : 'No other chat you can post in.';
      mark();
    };
    search.addEventListener('input', paint);
    search.addEventListener('keydown', (ev) => {
      if (ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey) return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        if (!shown.length) return;
        active = (active + (ev.key === 'ArrowDown' ? 1 : shown.length - 1)) % shown.length;
        mark();
      } else if (ev.key === 'Enter') pick(active);
      else return;
      ev.preventDefault();
      ev.stopPropagation();
    });
    add.addEventListener('click', async () => {
      if (add.disabled) return;
      const to = picked, own = title.value.trim();
      const body = { link_widget_message_id: W.mid, mode: live ? 'live' : 'static' };
      if (own) body.title = own;
      if (live) body.controller_principal_id = Number(controller);
      // A retry of the same request keeps its id, so a lost answer never adds the widget twice.
      const sig = JSON.stringify([to.id, body]);
      if (sig !== keySig) { keySig = sig; key = 'link-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12); }
      busy = true;
      d.say('');
      add.setAttribute('aria-busy', 'true');
      sync();
      try {
        await W.api('POST', `/api/v1/conversations/${to.id}/widgets`, Object.assign({ client_msg_id: key }, body));
      } catch (e) {
        busy = false;
        add.removeAttribute('aria-busy');
        sync();
        d.say(sayErr(e, 'Could not add the widget to that chat.'));
        if (errCode(e).startsWith('shared_code_')) ctx.afterShared(W);
        return;
      }
      d.dlg.close();
      ctx.toast(`Added to ${to.name}.`);
      ctx.afterShared(W);
    });
    title.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); add.click(); }
    });
    // On touch the keyboard would cover the list it searches.
    if (!root.matchMedia || !root.matchMedia('(pointer: coarse)').matches) search.focus({ preventScroll: true });
    W.api('GET', '/api/v1/conversations').then((r) => {
      chats = ((r && r.conversations) || []).filter((c) => c.id !== source && !c.read_only && !ctx.convReadOnly(c.id))
        .map((c) => Object.assign({ name: chatName(c, viewerId) }, c));
      paint();
    }, (e) => { empty.textContent = sayErr(e, 'Could not load your chats. Close this and try again.'); });
    list.hidden = true;
  }

  function openEdit(W, ctx) {
    if (activeEditor && activeEditor.dlg && activeEditor.dlg.open) {
      if (activeEditor.mid === W.mid) {
        activeEditor.heading.focus({ preventScroll: true });
        return;
      }
      activeEditor.forceClose();
    }

    const back = document.activeElement;
    const mid = W.mid;
    const orgKey = (ctx && typeof ctx.orgKey === 'function') ? ctx.orgKey() : (root.location ? root.location.origin : 'local');
    const viewerId = (ctx && typeof ctx.viewerId === 'function') ? ctx.viewerId() : null;
    const id = 'lw-ed-' + (++seqId);

    const dlg = el('dialog', { class: 'lw-dlg lw-editor-dlg', 'aria-labelledby': id + '-t' });
    const heading = el('h2', { class: 'lw-dlg-title', id: id + '-t', tabindex: '-1', text: 'Edit widget' });
    const sub = el('p', { class: 'lw-dlg-sub', text: 'Loading widget…' });
    const closeBtn = el('button', {
      type: 'button', class: 'lw-dlg-x ctl-face is-icon', 'aria-label': 'Close',
      onclick: () => requestClose(),
    }, ctx.ico ? ctx.ico('close') : '×');
    const body = el('div', { class: 'lw-dlg-body lw-ed-body' });
    const foot = el('div', { class: 'lw-dlg-foot lw-ed-foot' });
    dlg.append(el('div', { class: 'lw-dlg-head' }, el('div', { class: 'lw-dlg-titles' }, heading, sub), closeBtn), body, foot);

    const bannerBox = el('div', { class: 'lw-ed-banners' });
    const errEl = el('p', { class: 'lw-dlg-err', role: 'alert', hidden: true });
    const unsavedBar = el('div', { class: 'lw-ed-unsaved', role: 'alertdialog', 'aria-label': 'Unsaved changes', hidden: true });
    const keepBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Keep editing' });
    const discardBtn = el('button', { type: 'button', class: 'quiet lw-ed-discard ctl-face', text: 'Discard changes' });
    unsavedBar.append(el('span', { class: 'lw-ed-unsaved-msg', text: 'You have unsaved changes.' }), keepBtn, discardBtn);

    const cancelBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: () => requestClose() });
    const saveBtn = el('button', { type: 'button', class: 'primary ctl-face lw-ed-save', text: 'Save', disabled: true });
    foot.append(errEl, unsavedBar, cancelBtn, saveBtn);

    let closed = false;
    let loading = true;
    let saving = false;
    let isLive = W.m && W.m.widget && W.m.widget.mode === 'live';
    let canState = false;
    let canCode = false;
    let canTakeover = false;
    let canCollab = false;
    let baseRev = Number((W.state && W.state.rev) || (W.m && W.m.widget && W.m.widget.rev) || 1);
    let baseSha = W.sha || (W.state && W.state.bundle_sha256) || '';
    let baseCustomName = (W.state && W.state.custom_name) || (W.m && W.m.widget && W.m.widget.custom_name) || null;
    let activeBot = null;
    let baseline = { title: '', summary: '', publicText: '{}', html: '' };
    let origBase = { title: '', summary: '', publicText: '{}', html: '' };
    let dirtyFields = new Set();
    let conflicts = new Set();
    let conflictLatest = {};
    let leaseToken = null;
    let leaseTimer = 0;
    let locked = false;
    let lockReleased = false;
    let lockInfo = null;
    let displaced = false;
    let confirmingTakeover = false;
    let offlineFrozen = (typeof navigator !== 'undefined' && navigator.onLine === false)
      || !!(ctx && typeof ctx.isConnected === 'function' && !ctx.isConnected());
    let offlineRecovered = false;
    let rebaseRev = null;
    let rebaseWho = '';
    let endedExternally = false;
    let activeTab = 'state';
    let wrapOn = false;
    let draftNotice = null;
    let restoringDraft = false;
    let shared = null;                     // Task #433: null while this widget's code is its own
    let codeScope = 'shared';
    let sharedTimer = 0;

    const titleIn = el('input', {
      type: 'text', id: id + '-title', class: 'lw-input lw-ed-input', maxlength: String(TITLE_MAX),
      autocomplete: 'off', spellcheck: 'false',
    });
    const renameNote = el('p', { class: 'lw-ed-help', hidden: true });
    const sumIn = el('textarea', {
      id: id + '-sum', class: 'lw-input lw-ed-summary', maxlength: String(SUMMARY_MAX), rows: '2',
    });
    const sumCount = el('span', { class: 'lw-ed-count tnum', text: '0/' + SUMMARY_MAX });

    const tabBar = el('div', { class: 'lw-ed-tabs', role: 'tablist', 'aria-label': 'Editor sections' });
    const tabStateBtn = el('button', {
      type: 'button', role: 'tab', id: id + '-tab-state', class: 'lw-ed-tab ctl-face',
      'aria-controls': id + '-panel-state', 'aria-selected': 'false', text: 'State',
    });
    const tabHtmlBtn = el('button', {
      type: 'button', role: 'tab', id: id + '-tab-html', class: 'lw-ed-tab ctl-face',
      'aria-controls': id + '-panel-html', 'aria-selected': 'false', text: 'HTML',
    });
    const wrapBtn = el('button', {
      type: 'button', class: 'quiet lw-ed-wrap ctl-face', 'aria-pressed': 'false', text: 'Wrap',
    });
    const collabBtn = el('button', {
      type: 'button', class: 'quiet lw-ed-collab ctl-face', text: 'Collaborators…', hidden: true,
    });
    const toolbar = el('div', { class: 'lw-ed-toolbar' }, tabBar, el('div', { class: 'lw-ed-tools' }, wrapBtn, collabBtn));

    const stateIn = el('textarea', {
      id: id + '-state', class: 'lw-input lw-ed-code', rows: '12', spellcheck: 'false', autocapitalize: 'off',
      autocomplete: 'off', autocorrect: 'off', 'aria-label': 'Public state JSON',
    });
    const stateMeta = el('div', { class: 'lw-ed-meta tnum' });
    const statePanel = el('div', {
      id: id + '-panel-state', class: 'lw-ed-panel', role: 'tabpanel', 'aria-labelledby': id + '-tab-state', hidden: true,
    }, stateIn, stateMeta);

    const botWarn = el('div', { class: 'lw-ed-banner is-warn', role: 'alert', hidden: true });
    const sharedBox = el('section', { class: 'lw-ed-shared', 'aria-label': 'Shared code', hidden: true });
    const htmlIn = el('textarea', {
      id: id + '-html', class: 'lw-input lw-ed-code', rows: '12', spellcheck: 'false', autocapitalize: 'off',
      autocomplete: 'off', autocorrect: 'off', 'aria-label': 'Widget HTML source',
    });
    const htmlMeta = el('div', { class: 'lw-ed-meta tnum' });
    const htmlPanel = el('div', {
      id: id + '-panel-html', class: 'lw-ed-panel', role: 'tabpanel', 'aria-labelledby': id + '-tab-html', hidden: true,
    }, botWarn, sharedBox, htmlIn, htmlMeta);

    const inputsByField = { title: titleIn, summary: sumIn, public: stateIn, html: htmlIn };

    const fieldsBox = el('div', { class: 'lw-ed-fields' },
      el('div', { class: 'lw-ed-field' },
        el('div', { class: 'lw-ed-label-row' }, el('label', { class: 'lw-ed-label', for: id + '-title', text: 'Authored title' })),
        titleIn, renameNote),
      el('div', { class: 'lw-ed-field' },
        el('div', { class: 'lw-ed-label-row' }, el('label', { class: 'lw-ed-label', for: id + '-sum', text: 'Summary' }), sumCount),
        sumIn),
      toolbar, statePanel, htmlPanel);
    body.append(bannerBox, fieldsBox);

    function currentVals() {
      return {
        title: titleIn.value,
        summary: sumIn.value,
        publicText: stateIn.value,
        html: htmlIn.value,
      };
    }

    function fieldAllowed(f) {
      if (f === 'public') return isLive && canState;
      if (f === 'html') return canCode;
      return true;
    }

    function isDirty() {
      if (loading) return false;
      for (const f of dirtyFields) {
        if (fieldAllowed(f)) return true;
      }
      for (const f of conflicts) {
        if (fieldAllowed(f)) return true;
      }
      return false;
    }

    function clearFieldInvalid() {
      for (const inp of Object.values(inputsByField)) inp.removeAttribute('aria-invalid');
    }

    function showErr(msg, badInput) {
      clearFieldInvalid();
      if (msg && badInput) badInput.setAttribute('aria-invalid', 'true');
      errEl.textContent = msg || '';
      errEl.hidden = !msg;
    }

    function stopLeaseTimer() {
      if (leaseTimer) { clearInterval(leaseTimer); leaseTimer = 0; }
    }

    function startLeaseTimer() {
      stopLeaseTimer();
      leaseTimer = setInterval(() => {
        if (closed || !leaseToken || locked || displaced || offlineFrozen || endedExternally) {
          stopLeaseTimer();
          return;
        }
        renewLease();
      }, LEASE_RENEW_MS);
    }

    async function releaseLease() {
      stopLeaseTimer();
      const tok = leaseToken;
      leaseToken = null;
      if (!tok) return;
      try {
        await W.api('DELETE', `/api/v1/messages/${mid}/widget/lease`, { lease_token: tok });
      } catch (_e) { /* best effort */ }
    }

    function persistDraft() {
      if (loading || restoringDraft) return;
      if (!isDirty()) {
        removeWidgetDrafts(orgKey, viewerId, mid);
        return;
      }
      const v = currentVals();
      saveDraft(orgKey, viewerId, mid, baseRev, {
        title: v.title,
        summary: v.summary,
        publicText: v.publicText,
        html: v.html,
        dirty: Array.from(dirtyFields),
        conflicts: Array.from(conflicts),
        conflictLatest: Object.assign({}, conflictLatest),
        baseSnapshot: {
          title: origBase.title,
          summary: origBase.summary,
          publicText: origBase.publicText,
          html: origBase.html,
        },
        tab: activeTab,
        wrap: wrapOn,
        codeScope,
        savedAt: Date.now(),
        baseRev,
      });
    }

    function updateMetaAndWarnings() {
      sumCount.textContent = `${sumIn.value.length}/${SUMMARY_MAX}`;
      if (isLive && canState) {
        const bytes = utf8Bytes(stateIn.value);
        let ok = true;
        try { JSON.parse(stateIn.value); } catch (_e) { ok = false; }
        stateMeta.textContent = `${bytes.toLocaleString()} / ${PUBLIC_MAX_BYTES.toLocaleString()} B UTF-8${ok ? '' : ' · Invalid JSON'}`;
        stateMeta.classList.toggle('is-bad', !ok || bytes > PUBLIC_MAX_BYTES);
      }
      if (canCode) {
        const bytes = utf8Bytes(htmlIn.value);
        htmlMeta.textContent = `${bytes.toLocaleString()} / ${HTML_MAX_BYTES.toLocaleString()} B UTF-8`;
        htmlMeta.classList.toggle('is-bad', !htmlIn.value.trim() || bytes > HTML_MAX_BYTES);
        const htmlChanged = dirtyFields.has('html') && htmlIn.value !== baseline.html;
        if (isLive && activeBot && htmlChanged) {
          botWarn.textContent = `Saving changed HTML will revoke the active Widget Bot (${activeBot.label || 'Widget Bot'}).`;
          botWarn.hidden = false;
        } else {
          botWarn.hidden = true;
        }
      }
    }

    function htmlDirty() {
      return canCode && dirtyFields.has('html') && htmlIn.value !== baseline.html;
    }

    // Where new HTML goes: 'shared', 'this', '' (behind: sync or pick "Only here" first) or null when nothing is shared.
    function scopeNow() {
      if (!shared) return null;
      if (!shared.can_update_shared) return 'this';
      return shared.behind && codeScope !== 'this' ? '' : codeScope;
    }

    function renderShared() {
      const at = document.activeElement, act = at && sharedBox.contains(at) ? at.dataset.edAct : null;
      sharedBox.hidden = !shared;
      sharedBox.replaceChildren();
      if (!shared) return;
      const off = saving || offlineFrozen || endedExternally;
      const btn = (name, cls, text, fn) => el('button', { type: 'button', class: cls + ' ctl-face', 'data-ed-act': name, text, disabled: off, onclick: fn });
      const all = shared.can_update_shared;
      sharedBox.append(el('div', { class: 'lw-ed-shared-head' },
        el('div', { class: 'lw-ed-shared-what' }, el('b', { text: 'Shared code' }), el('span', { text: sharedChatsText(shared) })),
        el('div', { class: 'lw-ed-banner-acts' },
          btn('detach', 'quiet', 'Stop sharing this copy', () => confirmStop(W, ctx, 'detach', shared, () => runShared('detach'))),
          all ? btn('detach_all', 'quiet lw-ed-discard', 'Stop sharing all copies…',
            () => confirmStop(W, ctx, 'detach_all', shared, () => runShared('detach_all'))) : null)));
      if (shared.behind) {
        sharedBox.append(el('div', { class: 'lw-ed-banner is-warn' },
          el('span', { text: 'This copy is behind the shared code. Sync it before you change the HTML everywhere.' }),
          el('div', { class: 'lw-ed-banner-acts' }, btn('sync', 'quiet', 'Sync now', () => runShared('sync')))));
      }
      if (!all) {
        sharedBox.append(el('p', { class: 'lw-ed-help',
          text: 'Only people who can edit the original can update every copy. New HTML is saved here, and this copy stops sharing.' }));
      } else {
        const now = scopeNow();
        const opt = (value, name, help, disabled) => {
          const radio = el('input', { type: 'radio', name: id + '-scope', value, 'data-ed-act': 'scope-' + value, disabled: off || disabled });
          radio.checked = now === value;
          radio.addEventListener('change', () => { codeScope = value; showErr(''); persistDraft(); syncReadOnly(); });
          return el('label', { class: 'lw-ed-scope-opt' + (disabled ? ' is-off' : '') }, radio,
            el('span', { class: 'lw-ed-scope-text' }, el('b', { text: name }), el('small', { text: help })));
        };
        sharedBox.append(el('fieldset', { class: 'lw-ed-scope' }, el('legend', { class: 'sr-only', text: 'Where to save new HTML' }),
          opt('shared', 'Update everywhere', 'Every active copy gets this HTML. Bots running those copies stop.', shared.behind),
          opt('this', 'Only here (stops sharing)', 'Changes this copy and separates it from the others.')));
      }
      if (act) {
        const next = sharedBox.querySelector(`[data-ed-act="${act}"]:not(:disabled)`);
        (next || (htmlIn.disabled ? heading : htmlIn)).focus({ preventScroll: true });
      }
    }

    async function refreshShared() {
      let st;
      try { st = await W.api('GET', `/api/v1/messages/${mid}/widget`); } catch (_e) { return; }
      if (closed || loading) return;
      const next = (st.can_edit_code && st.shared_code) || null;
      if (JSON.stringify(next) === JSON.stringify(shared)) return;
      shared = next;
      renderShared();
      syncReadOnly();
    }

    async function runShared(op) {
      if (saving || loading) return;
      saving = true;                       // the event for our own sync is ours, not someone else's edit
      showErr('');
      syncReadOnly();
      renderShared();
      let res = null, failed = '';
      try { res = await postCodeOp(W, op); } catch (e) { failed = sayErr(e, 'Could not change code sharing.'); }
      saving = false;
      if (closed) { if (res) ctx.afterShared(W, res); return; }
      if (!res) { await refreshShared(); renderShared(); syncReadOnly(); showErr(failed); return; }
      ctx.toast(OP_DONE[op]);
      ctx.afterShared(W, res);
      if (op === 'sync') { await reviewLatest(); return; }
      shared = res.shared_code || null;
      renderShared();
      syncReadOnly();
    }

    function syncReadOnly() {
      const ro = loading || saving || locked || displaced || offlineFrozen || endedExternally || !leaseToken || (!canState && !canCode);
      titleIn.disabled = ro;
      sumIn.disabled = ro;
      stateIn.disabled = ro || !isLive || !canState;
      htmlIn.disabled = ro || !canCode;
      const scope = htmlDirty() ? scopeNow() : null;
      saveBtn.disabled = ro || rebaseRev != null || conflicts.size > 0 || !isDirty() || scope === '';
      saveBtn.textContent = scope === 'this' ? 'Save here (stops sharing)' : scope === 'shared' ? 'Update everywhere' : 'Save';
      const modeLbl = isLive ? 'Live' : 'Static';
      const status = endedExternally ? 'Ended'
        : offlineFrozen ? 'Offline'
          : locked ? 'Locked'
            : displaced ? 'Displaced'
              : leaseToken ? 'Editing'
                : 'Read-only';
      sub.textContent = `${modeLbl} · rev ${baseRev} · ${status}`;
    }

    function setTab(next) {
      if (next === 'state' && !(isLive && canState)) next = 'html';
      if (next === 'html' && !canCode) next = 'state';
      activeTab = next;
      const showState = isLive && canState && next === 'state';
      const showHtml = canCode && next === 'html';
      tabStateBtn.setAttribute('aria-selected', String(showState));
      tabStateBtn.tabIndex = showState ? 0 : -1;
      tabHtmlBtn.setAttribute('aria-selected', String(showHtml));
      tabHtmlBtn.tabIndex = showHtml ? 0 : -1;
      statePanel.hidden = !showState;
      htmlPanel.hidden = !showHtml;
    }

    function resolveConflictsUseLatest() {
      for (const [f, vk] of FIELD_DEFS) {
        if (!conflicts.has(f)) continue;
        const lv = conflictLatest[vk];
        inputsByField[f].value = lv;
        origBase[vk] = lv;
        dirtyFields.delete(f);
        conflicts.delete(f);
      }
      conflictLatest = {};
      draftNotice = dirtyFields.size ? `Conflicts cleared using latest server values. Kept edits: ${fieldNamesText(dirtyFields)}.` : null;
      showErr('');
      persistDraft();
      updateMetaAndWarnings();
      renderBanners();
      syncReadOnly();
    }

    function resolveConflictsKeepMine() {
      for (const [f, vk] of FIELD_DEFS) {
        if (!conflicts.has(f)) continue;
        origBase[vk] = baseline[vk];
        conflicts.delete(f);
      }
      conflictLatest = {};
      draftNotice = `Keeping your edits for ${fieldNamesText(dirtyFields)} over latest rev ${baseRev}.`;
      showErr('');
      persistDraft();
      updateMetaAndWarnings();
      renderBanners();
      syncReadOnly();
    }

    function mergeDraftWithLatest(draftVals, draftDirtySet, draftBase, latestVals) {
      conflicts.clear();
      conflictLatest = {};
      const nextDirty = new Set();
      for (const [f, vk] of FIELD_DEFS) {
        const lv = latestVals[vk];
        if (!fieldAllowed(f) || !draftDirtySet.has(f)) {
          inputsByField[f].value = lv;
          origBase[vk] = lv;
          continue;
        }
        const uv = typeof draftVals[vk] === 'string' ? draftVals[vk] : lv;
        const ov = (draftBase && typeof draftBase[vk] === 'string') ? draftBase[vk] : lv;
        if (lv === uv) {
          inputsByField[f].value = lv;
          origBase[vk] = lv;
        } else if (lv === ov) {
          inputsByField[f].value = uv;
          origBase[vk] = lv;
          nextDirty.add(f);
        } else {
          inputsByField[f].value = uv;
          origBase[vk] = ov;
          nextDirty.add(f);
          conflicts.add(f);
          conflictLatest[vk] = lv;
        }
      }
      dirtyFields = nextDirty;
      baseline = Object.assign({}, latestVals);
      rebaseRev = null;
      rebaseWho = '';
      if (conflicts.size > 0) {
        draftNotice = `Conflict on ${fieldNamesText(conflicts)} — changed on server at rev ${baseRev}. Choose Use latest or Keep mine before saving.`;
      } else if (dirtyFields.size > 0) {
        draftNotice = `Latest revision loaded; untouched fields updated and your edits (${fieldNamesText(dirtyFields)}) preserved.`;
      } else {
        draftNotice = null;
      }
    }

    function retryAfterOffline() {
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        showErr('Still offline. Reconnect before retrying.');
        return;
      }
      offlineFrozen = false;
      offlineRecovered = false;
      showErr('');
      reviewLatest();
    }

    function renderBanners() {
      bannerBox.replaceChildren();
      let focusConfirm = false;
      if (endedExternally) {
        bannerBox.append(el('div', { class: 'lw-ed-banner is-err', role: 'alert' },
          el('span', { text: 'This widget has ended. Your draft is saved locally.' }),
          el('div', { class: 'lw-ed-banner-acts' },
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Copy draft', onclick: () => copyDraft() }))));
      } else if (offlineFrozen) {
        const msg = offlineRecovered
          ? 'Connection restored. Click Retry editing to resume with a fresh edit lock.'
          : 'You are offline. Saving is paused; your local draft is saved locally.';
        bannerBox.append(el('div', { class: 'lw-ed-banner is-warn', role: 'alert' },
          el('span', { text: msg }),
          el('div', { class: 'lw-ed-banner-acts' },
            isDirty() ? el('button', { type: 'button', class: 'quiet ctl-face', text: 'Copy draft', onclick: () => copyDraft() }) : null,
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Retry editing', onclick: () => retryAfterOffline() }))));
      } else if (confirmingTakeover) {
        const who = personLabel(lockInfo && lockInfo.holder);
        const confirmBtn = el('button', {
          type: 'button', class: 'quiet lw-ed-takeover-confirm ctl-face', text: 'Confirm takeover',
          onclick: () => {
            confirmingTakeover = false;
            acquireLease(true);
          },
        });
        bannerBox.append(el('div', { class: 'lw-ed-banner is-err', role: 'alertdialog', 'aria-label': 'Confirm editing takeover' },
          el('span', { text: `Take over editing from ${who}? ${who}'s session will become read-only while keeping their local draft.` }),
          el('div', { class: 'lw-ed-banner-acts' },
            el('button', {
              type: 'button', class: 'quiet lw-ed-takeover-cancel ctl-face', text: 'Cancel',
              onclick: () => { confirmingTakeover = false; renderBanners(); },
            }),
            confirmBtn)));
        focusConfirm = confirmBtn;
      } else if (displaced) {
        const who = personLabel(lockInfo && lockInfo.holder);
        const acts = [
          el('button', { type: 'button', class: 'quiet ctl-face', text: 'Copy draft', onclick: () => copyDraft() }),
          el('button', { type: 'button', class: 'quiet ctl-face', text: 'Review latest', onclick: () => reviewLatest() }),
          el('button', { type: 'button', class: 'quiet ctl-face', text: 'Retry editing', onclick: () => acquireLease(false) }),
        ];
        if (canTakeover) {
          acts.push(el('button', {
            type: 'button', class: 'quiet lw-ed-takeover ctl-face', text: 'Take over',
            onclick: () => { confirmingTakeover = true; renderBanners(); },
          }));
        }
        bannerBox.append(el('div', { class: 'lw-ed-banner is-warn', role: 'alert' },
          el('span', { text: `Editing moved to ${who}. Your local draft is kept safe.` }),
          el('div', { class: 'lw-ed-banner-acts' }, acts)));
      } else if (locked) {
        const who = personLabel(lockInfo && lockInfo.holder);
        const exp = lockInfo && lockInfo.expires_at ? ` · expires ${fmtTime(lockInfo.expires_at)}` : '';
        const acts = [];
        if (isDirty() || draftNotice) {
          acts.push(el('button', { type: 'button', class: 'quiet ctl-face', text: 'Copy draft', onclick: () => copyDraft() }));
        }
        acts.push(el('button', { type: 'button', class: 'quiet ctl-face', text: 'Retry editing', onclick: () => acquireLease(false) }));
        if (canTakeover) {
          acts.push(el('button', {
            type: 'button', class: 'quiet lw-ed-takeover ctl-face', text: 'Take over',
            onclick: () => { confirmingTakeover = true; renderBanners(); },
          }));
        }
        bannerBox.append(el('div', { class: 'lw-ed-banner is-warn', role: 'alert' },
          el('span', { text: `Being edited by ${who}${exp}.` }),
          el('div', { class: 'lw-ed-banner-acts' }, acts)));
      } else if (lockReleased && !leaseToken) {
        bannerBox.append(el('div', { class: 'lw-ed-banner is-info', role: 'status' },
          el('span', { text: 'The edit lock was released. Click Retry editing to start editing.' }),
          el('div', { class: 'lw-ed-banner-acts' },
            isDirty() ? el('button', { type: 'button', class: 'quiet ctl-face', text: 'Copy draft', onclick: () => copyDraft() }) : null,
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Retry editing', onclick: () => acquireLease(false) }))));
      } else if (rebaseRev != null) {
        const by = rebaseWho ? ` by ${rebaseWho}` : '';
        bannerBox.append(el('div', { class: 'lw-ed-banner is-warn', role: 'alert' },
          el('span', { text: `Changed${by} at rev ${rebaseRev}. Review latest before saving; your local draft is kept safe.` }),
          el('div', { class: 'lw-ed-banner-acts' },
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Copy draft', onclick: () => copyDraft() }),
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Review latest', onclick: () => reviewLatest() }))));
      }
      if (conflicts.size > 0) {
        bannerBox.append(el('div', { class: 'lw-ed-banner is-err lw-ed-conflict', role: 'alert' },
          el('span', { text: draftNotice || `Conflict on ${fieldNamesText(conflicts)}. Choose Use latest or Keep mine.` }),
          el('div', { class: 'lw-ed-banner-acts' },
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Use latest', onclick: () => resolveConflictsUseLatest() }),
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Keep mine', onclick: () => resolveConflictsKeepMine() }),
            el('button', { type: 'button', class: 'quiet ctl-face', text: 'Copy draft', onclick: () => copyDraft() }))));
      } else if (draftNotice) {
        bannerBox.append(el('div', { class: 'lw-ed-banner is-info', role: 'status' },
          el('span', { text: draftNotice }),
          el('div', { class: 'lw-ed-banner-acts' },
            el('button', {
              type: 'button', class: 'quiet ctl-face', text: 'Discard draft',
              onclick: () => {
                removeWidgetDrafts(orgKey, viewerId, mid);
                draftNotice = null;
                dirtyFields.clear();
                conflicts.clear();
                conflictLatest = {};
                origBase = Object.assign({}, baseline);
                titleIn.value = baseline.title;
                sumIn.value = baseline.summary;
                stateIn.value = baseline.publicText;
                htmlIn.value = baseline.html;
                showErr('');
                updateMetaAndWarnings();
                renderBanners();
                syncReadOnly();
              },
            }))));
      }
      if (focusConfirm) focusConfirm.focus({ preventScroll: true });
    }

    function copyDraft() {
      const txt = buildDraftText(currentVals(), isLive && canState, canCode);
      copyToClipboard(txt, ctx);
      if (ctx && typeof ctx.toast === 'function') ctx.toast('Draft copied.');
    }

    async function acquireLease(takeover) {
      if (offlineFrozen) {
        showErr('You are offline. Reconnect before retrying.');
        return false;
      }
      const scope = canCode ? 'code' : 'state';
      showErr('');
      try {
        const res = await W.api('POST', `/api/v1/messages/${mid}/widget/lease`, takeover ? { scope, takeover: true } : { scope });
        if (closed) {
          try { await W.api('DELETE', `/api/v1/messages/${mid}/widget/lease`, { lease_token: res.lease_token }); } catch (_e) { /* ignore */ }
          return false;
        }
        leaseToken = res.lease_token;
        locked = false;
        lockReleased = false;
        displaced = false;
        confirmingTakeover = false;
        lockInfo = null;
        startLeaseTimer();
        renderBanners();
        syncReadOnly();
        return true;
      } catch (e) {
        if (closed) return false;
        if (errCode(e) === 'edit_locked') {
          locked = true;
          lockReleased = false;
          confirmingTakeover = false;
          leaseToken = null;
          stopLeaseTimer();
          lockInfo = (e && e.data) || null;
          renderBanners();
          syncReadOnly();
          return false;
        }
        if (errCode(e) === 'widget_ended') {
          endedExternally = true;
          confirmingTakeover = false;
          leaseToken = null;
          stopLeaseTimer();
          renderBanners();
          syncReadOnly();
          return false;
        }
        showErr(errMsg(e, 'Could not acquire edit lock.'));
        return false;
      }
    }

    async function renewLease() {
      if (!leaseToken || closed) return;
      try {
        const scope = canCode ? 'code' : 'state';
        await W.api('POST', `/api/v1/messages/${mid}/widget/lease`, { scope, lease_token: leaseToken });
      } catch (e) {
        if (closed) return;
        stopLeaseTimer();
        leaseToken = null;
        confirmingTakeover = false;
        persistDraft();
        if (errCode(e) === 'edit_locked') {
          displaced = true;
          lockInfo = (e && e.data) || { holder: null };
        } else if (errCode(e) === 'widget_ended') {
          endedExternally = true;
        } else {
          offlineFrozen = true;
          offlineRecovered = false;
        }
        renderBanners();
        syncReadOnly();
      }
    }

    async function loadFresh(keepDraft) {
      const prevVals = keepDraft ? currentVals() : null;
      const prevDirty = keepDraft ? new Set(dirtyFields) : null;
      const prevOrigBase = keepDraft ? Object.assign({}, origBase) : null;
      loading = true;
      syncReadOnly();
      let st;
      try {
        st = await W.api('GET', `/api/v1/messages/${mid}/widget`);
      } catch (e) {
        if (closed) return false;
        loading = false;
        showErr(errMsg(e, 'Could not load widget.'));
        syncReadOnly();
        return false;
      }
      if (closed) return false;
      isLive = st.mode === 'live';
      canState = !!st.can_edit_state;
      canCode = !!st.can_edit_code;
      canTakeover = !!st.can_takeover_lease;
      canCollab = isLive && !!st.can_manage_collaborators;
      baseRev = Number(st.rev) || 1;
      baseSha = st.bundle_sha256 || '';
      baseCustomName = st.custom_name || null;
      shared = (canCode && st.shared_code) || null;
      activeBot = (st.bot && (st.bot.status === 'active' || st.bot.status === 'online' || st.bot.status === 'offline')) ? st.bot : null;
      endedExternally = isLive && !!st.ended;

      let html = '';
      if (canCode) {
        try {
          const b = await W.api('GET', `/api/v1/messages/${mid}/widget/bundle?sha256=${baseSha}`);
          html = (b && typeof b.html === 'string') ? b.html : '';
        } catch (e) {
          if (closed) return false;
          loading = false;
          showErr(errMsg(e, 'Could not load widget HTML.'));
          syncReadOnly();
          return false;
        }
      }
      if (closed) return false;

      const latestVals = {
        title: st.title || '',
        summary: st.summary || '',
        publicText: prettyJson(st.public),
        html,
      };
      baseline = Object.assign({}, latestVals);
      if (baseCustomName) {
        renameNote.textContent = `Shared display name "${baseCustomName}" currently overrides this authored title in chat, pins, and Atrium.`;
        renameNote.hidden = false;
      } else {
        renameNote.hidden = true;
      }
      tabBar.replaceChildren();
      if (isLive && canState) tabBar.append(tabStateBtn);
      if (canCode) tabBar.append(tabHtmlBtn);
      wrapBtn.hidden = !(canCode || (isLive && canState));
      collabBtn.hidden = !canCollab;

      const saved = keepDraft ? null : readDraft(orgKey, viewerId, mid, baseRev);
      restoringDraft = true;
      if (keepDraft) {
        mergeDraftWithLatest(prevVals, prevDirty, prevOrigBase, latestVals);
      } else if (saved && saved.data) {
        const dData = saved.data;
        const dBase = (dData.baseSnapshot && typeof dData.baseSnapshot === 'object') ? dData.baseSnapshot : null;
        const dDirty = new Set();
        if (Array.isArray(dData.dirty)) {
          for (const f of dData.dirty) if (FIELD_DEFS.some(([k]) => k === f)) dDirty.add(f);
        } else {
          const cmp = dBase || latestVals;
          for (const [f, vk] of FIELD_DEFS) {
            if (typeof dData[vk] === 'string' && dData[vk] !== cmp[vk]) dDirty.add(f);
          }
        }
        const dConflicts = new Set();
        if (Array.isArray(dData.conflicts)) {
          for (const f of dData.conflicts) if (FIELD_DEFS.some(([k]) => k === f)) dConflicts.add(f);
        }
        wrapOn = !!dData.wrap;
        if (dData.codeScope === 'this') codeScope = 'this';      // never widen a restored draft to every chat
        if (saved.stale) {
          mergeDraftWithLatest(dData, dDirty, dBase || latestVals, latestVals);
        } else {
          conflicts.clear();
          conflictLatest = {};
          origBase = Object.assign({}, latestVals);
          dirtyFields = new Set();
          for (const [f, vk] of FIELD_DEFS) {
            if (fieldAllowed(f) && dConflicts.has(f) && typeof dData[vk] === 'string' && dData[vk] !== latestVals[vk]) {
              inputsByField[f].value = dData[vk];
              if (dBase && typeof dBase[vk] === 'string') origBase[vk] = dBase[vk];
              dirtyFields.add(f);
              conflicts.add(f);
              conflictLatest[vk] = latestVals[vk];
            } else if (fieldAllowed(f) && dDirty.has(f) && typeof dData[vk] === 'string' && dData[vk] !== latestVals[vk]) {
              inputsByField[f].value = dData[vk];
              dirtyFields.add(f);
            } else {
              inputsByField[f].value = latestVals[vk];
            }
          }
          if (conflicts.size > 0) {
            draftNotice = `Conflict on ${fieldNamesText(conflicts)} — changed on server at rev ${baseRev}. Choose Use latest or Keep mine before saving.`;
          } else {
            draftNotice = dirtyFields.size ? 'Restored unsaved draft.' : null;
          }
        }
        setTab(dData.tab || (isLive && canState ? 'state' : 'html'));
      } else {
        origBase = Object.assign({}, latestVals);
        dirtyFields.clear();
        conflicts.clear();
        conflictLatest = {};
        titleIn.value = latestVals.title;
        sumIn.value = latestVals.summary;
        stateIn.value = latestVals.publicText;
        htmlIn.value = latestVals.html;
        draftNotice = null;
        setTab(isLive && canState ? 'state' : 'html');
      }
      restoringDraft = false;
      applyWrap();
      loading = false;
      renderShared();
      updateMetaAndWarnings();
      persistDraft();
      if (!endedExternally && !offlineFrozen && (canState || canCode) && !leaseToken) {
        await acquireLease(false);
      } else {
        renderBanners();
        syncReadOnly();
      }
      return true;
    }

    async function reviewLatest() {
      const ok = await loadFresh(true);
      if (!ok) return;
      renderBanners();
      syncReadOnly();
    }

    function applyWrap() {
      wrapBtn.setAttribute('aria-pressed', String(wrapOn));
      stateIn.classList.toggle('is-wrap', wrapOn);
      htmlIn.classList.toggle('is-wrap', wrapOn);
    }

    async function doSave() {
      if (saving || loading || locked || displaced || offlineFrozen || endedExternally || !leaseToken || rebaseRev != null || conflicts.size > 0) return;
      showErr('');
      const v = currentVals();
      const bodyObj = { expected_rev: baseRev, lease_token: leaseToken };

      if (dirtyFields.has('title') && v.title !== baseline.title) {
        if (!v.title.trim() || v.title.length > TITLE_MAX) {
          showErr(`Title must be between 1 and ${TITLE_MAX} characters.`, titleIn);
          titleIn.focus({ preventScroll: true });
          return;
        }
        bodyObj.title = v.title;
      }
      if (dirtyFields.has('summary') && v.summary !== baseline.summary) {
        if (!v.summary.trim() || v.summary.length > SUMMARY_MAX) {
          showErr(`Summary must be between 1 and ${SUMMARY_MAX} characters.`, sumIn);
          sumIn.focus({ preventScroll: true });
          return;
        }
        bodyObj.summary = v.summary;
      }
      if (isLive && canState && dirtyFields.has('public') && v.publicText !== baseline.publicText) {
        let parsed;
        try { parsed = JSON.parse(v.publicText); }
        catch (_e) {
          setTab('state');
          showErr('Public state must be valid JSON.', stateIn);
          stateIn.focus({ preventScroll: true });
          return;
        }
        if (utf8Bytes(JSON.stringify(parsed)) > PUBLIC_MAX_BYTES) {
          setTab('state');
          showErr(`Public state exceeds ${PUBLIC_MAX_BYTES.toLocaleString()} bytes UTF-8.`, stateIn);
          stateIn.focus({ preventScroll: true });
          return;
        }
        bodyObj.public = parsed;
      }
      if (canCode && dirtyFields.has('html') && v.html !== baseline.html) {
        if (!v.html.trim()) {
          setTab('html');
          showErr('HTML cannot be empty.', htmlIn);
          htmlIn.focus({ preventScroll: true });
          return;
        }
        if (utf8Bytes(v.html) > HTML_MAX_BYTES) {
          setTab('html');
          showErr(`HTML exceeds ${HTML_MAX_BYTES.toLocaleString()} bytes UTF-8.`, htmlIn);
          htmlIn.focus({ preventScroll: true });
          return;
        }
        bodyObj.html = v.html;
      }
      const changeKeys = Object.keys(bodyObj).filter((k) => k !== 'expected_rev' && k !== 'lease_token');
      if (!changeKeys.length) {
        showErr('No changes to save.');
        return;
      }

      saving = true;
      syncReadOnly();
      if (bodyObj.html !== undefined) {
        // Linking a widget sends no event to its original. Without this look, HTML typed for one chat could go to others.
        const seen = shared;
        let st = null, failed = null;
        try {
          st = await W.api('GET', `/api/v1/messages/${mid}/widget`);
          if (!(Number(st && st.rev) > 0)) throw { status: 200 };        // answered, but not with a widget
        } catch (e) { failed = e || {}; }
        if (closed) return;
        if (failed) {
          // Not knowing is not "unshared": without a scope the server sends new HTML to every copy.
          saving = false;
          if (!failed.status) {
            offlineFrozen = true;
            offlineRecovered = false;
            stopLeaseTimer();
            leaseToken = null;
          }
          persistDraft();
          renderBanners();
          renderShared();
          syncReadOnly();
          const paused = 'Could not check code sharing status. Save paused — try again.';
          showErr(failed.data && failed.data.message ? sayErr(failed, paused) : paused);
          return;
        }
        shared = (st.can_edit_code && st.shared_code) || null;
        if (shared && (!seen || seen.behind !== shared.behind || seen.can_update_shared !== shared.can_update_shared)) {
          saving = false;
          setTab('html');
          renderShared();
          syncReadOnly();
          showErr('Code sharing changed while you were editing. Check where to save, then save again.');
          return;
        }
        if (shared) bodyObj.code_scope = scopeNow();
      }
      let res;
      try {
        res = await W.api('PATCH', `/api/v1/messages/${mid}/widget`, bodyObj);
      } catch (e) {
        saving = false;
        const code = errCode(e);
        if (code === 'edit_locked') {
          displaced = true;
          stopLeaseTimer();
          leaseToken = null;
          lockInfo = (e && e.data) || null;
          persistDraft();
        } else if (code === 'stale_rev') {
          rebaseRev = (e && e.data && e.data.current_rev) || (baseRev + 1);
          rebaseWho = '';
          persistDraft();
        } else if (code === 'widget_ended') {
          endedExternally = true;
          stopLeaseTimer();
          leaseToken = null;
          persistDraft();
        } else if (!e || !e.status) {
          offlineFrozen = true;
          offlineRecovered = false;
          stopLeaseTimer();
          leaseToken = null;
          persistDraft();
        } else if (code.startsWith('shared_code_')) {
          refreshShared();
        }
        showErr(errMsg(e, 'Could not save widget.'));
        renderBanners();
        renderShared();
        syncReadOnly();
        return;
      }
      saving = false;
      leaseToken = null;
      stopLeaseTimer();
      removeWidgetDrafts(orgKey, viewerId, mid);
      forceClose();
      if (ctx && typeof ctx.toast === 'function') ctx.toast('Widget saved.');
      if (ctx && typeof ctx.afterSave === 'function') ctx.afterSave(W, res);
    }

    function requestClose() {
      if (isDirty() && !endedExternally) {
        unsavedBar.hidden = false;
        keepBtn.focus({ preventScroll: true });
        return;
      }
      forceClose();
    }

    function forceClose() {
      if (closed) return;
      closed = true;
      stopLeaseTimer();
      clearTimeout(sharedTimer);
      if (activeEditor === handle) activeEditor = null;
      releaseLease();
      if (dlg.open) dlg.close();
      dlg.remove();
      const target = isVisible(W.moreBtn) ? W.moreBtn : (isVisible(back) ? back : null);
      if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
    }

    keepBtn.addEventListener('click', () => {
      unsavedBar.hidden = true;
      heading.focus({ preventScroll: true });
    });
    discardBtn.addEventListener('click', () => {
      removeWidgetDrafts(orgKey, viewerId, mid);
      forceClose();
    });
    saveBtn.addEventListener('click', () => doSave());
    tabStateBtn.addEventListener('click', () => { setTab('state'); persistDraft(); });
    tabHtmlBtn.addEventListener('click', () => { setTab('html'); persistDraft(); });
    wrapBtn.addEventListener('click', () => { wrapOn = !wrapOn; applyWrap(); persistDraft(); });
    collabBtn.addEventListener('click', () => {
      persistDraft();
      if (ctx && typeof ctx.openCollaborators === 'function') ctx.openCollaborators(W);
    });

    function onFieldInput(f, vk) {
      unsavedBar.hidden = true;
      showErr('');
      let bannerChanged = false;
      const val = inputsByField[f].value;
      if (conflicts.has(f)) {
        const latestVal = (vk in conflictLatest) ? conflictLatest[vk] : baseline[vk];
        if (val === latestVal) {
          conflicts.delete(f);
          delete conflictLatest[vk];
          origBase[vk] = baseline[vk];
          dirtyFields.delete(f);
          bannerChanged = true;
          if (conflicts.size > 0) {
            draftNotice = `Conflict on ${fieldNamesText(conflicts)} — changed on server at rev ${baseRev}. Choose Use latest or Keep mine before saving.`;
          } else {
            draftNotice = dirtyFields.size ? `Conflicts cleared. Kept edits: ${fieldNamesText(dirtyFields)}.` : null;
          }
        } else {
          dirtyFields.add(f);
        }
      } else if (val !== origBase[vk]) {
        dirtyFields.add(f);
      } else {
        dirtyFields.delete(f);
      }
      updateMetaAndWarnings();
      persistDraft();
      if (bannerChanged) renderBanners();
      syncReadOnly();
    }

    titleIn.addEventListener('input', () => onFieldInput('title', 'title'));
    sumIn.addEventListener('input', () => onFieldInput('summary', 'summary'));
    stateIn.addEventListener('input', () => onFieldInput('public', 'publicText'));
    htmlIn.addEventListener('input', () => onFieldInput('html', 'html'));

    const onOffline = () => {
      if (closed || endedExternally) return;
      offlineFrozen = true;
      offlineRecovered = false;
      confirmingTakeover = false;
      stopLeaseTimer();
      leaseToken = null;
      persistDraft();
      renderBanners();
      syncReadOnly();
    };
    const onOnline = () => {
      if (closed || !offlineFrozen) return;
      offlineRecovered = true;
      renderBanners();
      syncReadOnly();
    };
    root.addEventListener('offline', onOffline);
    root.addEventListener('online', onOnline);

    const onEsc = (ev) => {
      if (!dlg.open || !dlg.isConnected) {
        root.removeEventListener('keydown', onEsc, true);
        return;
      }
      if (!isTopDialog(dlg) || ev.key !== 'Escape' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || ev.keyCode === 229) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (confirmingTakeover) {
        confirmingTakeover = false;
        renderBanners();
        return;
      }
      requestClose();
    };
    root.addEventListener('keydown', onEsc, true);
    dlg.addEventListener('close', () => {
      root.removeEventListener('keydown', onEsc, true);
      root.removeEventListener('offline', onOffline);
      root.removeEventListener('online', onOnline);
    }, { once: true });
    dlg.addEventListener('cancel', (ev) => {
      ev.preventDefault();
      requestClose();
    });
    dlg.addEventListener('close', () => {
      if (!closed) {
        closed = true;
        stopLeaseTimer();
        if (activeEditor === handle) activeEditor = null;
        releaseLease();
        dlg.remove();
      }
    });

    const handle = {
      mid,
      dlg,
      heading,
      forceClose,
      onConnectionChange(up) {
        if (up) onOnline();
        else onOffline();
      },
      onLeaseEvent(d) {
        if (closed || Number(d.message_id) !== Number(mid)) return;
        const hId = d.holder && d.holder.id;
        if (d.action === 'released') {
          if (!leaseToken) {
            locked = false;
            lockInfo = null;
            confirmingTakeover = false;
            lockReleased = true;
            renderBanners();
            syncReadOnly();
          }
          return;
        }
        if (viewerId != null && hId != null && String(hId) !== String(viewerId)) {
          confirmingTakeover = false;
          lockReleased = false;
          if (leaseToken) {
            stopLeaseTimer();
            leaseToken = null;
            displaced = true;
            persistDraft();
          } else {
            locked = true;
          }
          lockInfo = d;
          renderBanners();
          syncReadOnly();
        }
      },
      onWidgetUpdate(d) {
        if (closed || saving || Number(d.message_id) !== Number(mid)) return;
        if (d.ended) {
          endedExternally = true;
          confirmingTakeover = false;
          stopLeaseTimer();
          leaseToken = null;
          persistDraft();
          renderBanners();
          syncReadOnly();
          return;
        }
        if (d.rev && Number(d.rev) > baseRev) {
          rebaseRev = Number(d.rev);
          rebaseWho = personLabel(d.last_edited_by, '');
          persistDraft();
          renderBanners();
          syncReadOnly();
        }
        // At most two looks a second, however often a bot updates the widget.
        if (canCode && !sharedTimer) sharedTimer = setTimeout(() => { sharedTimer = 0; refreshShared(); }, 500);
      },
    };
    activeEditor = handle;
    document.body.append(dlg);
    dlg.showModal();
    trapDialogTab(dlg);
    heading.focus({ preventScroll: true });
    loadFresh(false);
  }

  function openReopen(W, ctx) {
    const back = document.activeElement;
    const mid = W.mid;
    const id = 'lw-reopen-' + (++seqId);
    const dlg = el('dialog', { class: 'lw-dlg lw-reopen-dlg', 'aria-labelledby': id + '-t' });
    const heading = el('h2', { class: 'lw-dlg-title', id: id + '-t', tabindex: '-1', text: 'Reopen widget' });
    const closeBtn = el('button', {
      type: 'button', class: 'lw-dlg-x ctl-face is-icon', 'aria-label': 'Close',
      onclick: () => dlg.close(),
    }, ctx.ico ? ctx.ico('close') : '×');
    const body = el('div', { class: 'lw-dlg-body' });
    const foot = el('div', { class: 'lw-dlg-foot' });

    const note = el('p', {
      class: 'lw-reopen-note',
      text: 'This starts a clean session and wakes the controller agent. Deleted private states, bot checkpoints, revoked bots, rejected actions, and dropped deliveries stay cleared.',
    });
    let resetPublic = false;
    const resetBtn = el('button', {
      type: 'button', role: 'switch', class: 'lw-collab-all lw-reopen-reset',
      'aria-checked': 'false',
      onclick: () => {
        resetPublic = !resetPublic;
        resetBtn.setAttribute('aria-checked', String(resetPublic));
      },
    }, el('span', { class: 'lw-collab-all-label', text: 'Reset public state' }),
      el('span', { class: 'notify-switch', 'aria-hidden': 'true' }));
    const errEl = el('p', { class: 'lw-dlg-err', role: 'alert', hidden: true });
    body.append(note, resetBtn);

    const cancelBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: () => dlg.close() });
    const confirmBtn = el('button', { type: 'button', class: 'primary ctl-face lw-reopen-go', text: 'Reopen' });
    foot.append(errEl, cancelBtn, confirmBtn);
    dlg.append(el('div', { class: 'lw-dlg-head' }, el('div', { class: 'lw-dlg-titles' }, heading), closeBtn), body, foot);

    let busy = false;
    confirmBtn.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      errEl.hidden = true;
      const rev = Number((W.state && W.state.rev) || (W.m && W.m.widget && W.m.widget.rev) || 1);
      try {
        const res = await W.api('POST', `/api/v1/messages/${mid}/widget/reopen`, {
          expected_rev: rev, reset_public: resetPublic,
        });
        dlg.close();
        if (ctx && typeof ctx.toast === 'function') ctx.toast('Widget reopened.');
        if (ctx && typeof ctx.afterReopen === 'function') ctx.afterReopen(W, res);
      } catch (e) {
        busy = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        errEl.textContent = errMsg(e, 'Could not reopen widget.');
        errEl.hidden = false;
        if (ctx && typeof ctx.onReopenError === 'function') ctx.onReopenError(W, e);
      }
    });

    dlg.addEventListener('close', () => {
      dlg.remove();
      const target = isVisible(W.moreBtn) ? W.moreBtn : (isVisible(back) ? back : null);
      if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
    }, { once: true });

    document.body.append(dlg);
    dlg.showModal();
    trapDialogTab(dlg);
    heading.focus({ preventScroll: true });
  }

  function onLeaseEvent(d) {
    if (activeEditor && d) activeEditor.onLeaseEvent(d);
  }

  function onWidgetUpdate(d) {
    if (activeEditor && d) activeEditor.onWidgetUpdate(d);
  }

  function onConnectionChange(up) {
    if (activeEditor && typeof activeEditor.onConnectionChange === 'function') activeEditor.onConnectionChange(up);
  }

  root.LyraWidgetEditor = {
    openEdit,
    openReopen,
    openLink,
    sharedCodeOp,
    onLeaseEvent,
    onWidgetUpdate,
    onConnectionChange,
    clearDraftsForSignOut,
  };
})(typeof window !== 'undefined' ? window : globalThis);
