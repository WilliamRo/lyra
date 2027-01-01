// Full Access uses the main textarea only. No DOM scraping, storage of grants,
// receipts or diffs, or automatic dispatch. The Owner's normal submit path owns Send.
'use strict';
window.LyraLiveComposer = function ({ session, control, protect, resting, note }) {
  const box = $('compose-body'), form = $('composer');
  const always = !control;  // Task #561: one grant covers the draft too, so there is no switch.
  const drafts = new Map(), edits = new Map(), KEPT = 'lyra.screen.edits';
  // That grant outlives a reload. So do the Owner's text, saved as usual, and the credit for an agent's edit. The
  // credit stays in this tab, because all tabs share the saved drafts.
  if (always) {
    try { for (const [id, list] of JSON.parse(sessionStorage.getItem(KEPT)) || []) edits.set(id, list); } catch (_) { /* unreadable */ }
    sessionStorage.removeItem(KEPT);
    window.addEventListener('pagehide', () => {
      rollback();  // What is not settled goes, and what the Owner has typed meanwhile is saved.
      if (edits.size) sessionStorage.setItem(KEPT, JSON.stringify([...edits], (k, value) => k === 'review' ? undefined : value));
      else sessionStorage.removeItem(KEPT);
    });
  }
  let requested, sharing, snapshot, revision = 0, selection, tentative, hold = 0, timer, drawn;
  const share = h('button', { type: 'button', role: 'switch', class: 'fa-switch',
    'aria-checked': 'false', 'aria-describedby': 'share-status', onclick: toggle },
    h('b', { text: 'Share draft' }), h('span', { class: 'fa-track' }, h('i')));
  const status = h('span', { id: 'share-status' });
  const row = h('div', { class: 'fa-share', hidden: true }, share, status);
  const change = h('div', { class: 'fa-change', hidden: true, 'aria-live': 'polite' });
  const hint = h('div', { class: 'fa-hold', hidden: true, role: 'status' });
  box.before(row, change);
  box.after(hint);
  const cid = () => S.conv?.id;
  const last = (id = cid()) => edits.get(id)?.at(-1);
  const active = () => {
    const s = session(), c = S.conv;
    if (!s || s.paused || !c?.id || c.read_only || c.id !== S.msgsConvId || !threadVisible() ||
        form.hidden || !box.getClientRects().length) return null;
    if (c.kind === 'owner_agent' ? recipientAgent()?.id === s.agent.id :
      ['task', 'project'].includes(c.kind) && groupInfo().members.some(m => m.id === s.agent.id)) return s;
    return null;
  };
  const armed = () => always ? !!active() : !!requested && requested === cid() && active()?.armed_conversation_id === requested;

  function stop() {
    requested = sharing = snapshot = null;
    rollback();
    sync();
  }
  function leave() {
    const hadAccess = requested && session() && !session().paused;
    stop();
    if (hadAccess) control('unshare');
  }

  async function toggle() {
    if (requested) return leave();
    if (!protect() || !active() || TY.ime || S.sending || sharing) return;
    requested = cid();
    const request = sharing = {};
    sync();
    await control('share', { conversation_id: requested });
    if (request === sharing) {
      sharing = null;
      sync();
      if (armed()) saveDraft();
    }
  }

  function sync() {
    const s = active();
    if (requested && (!s || requested !== cid())) {
      leave();
      return;
    }
    if (!sharing && requested && !armed()) requested = snapshot = null;
    const on = armed(), edit = last(), guests = $('draft-guests');
    const count = on && !guests.hidden ? parseInt(guests.textContent, 10) : 0;
    const label = s?.agent.display_name || '';
    const stamp = [cid(), label, !!s, on, !!sharing, count, edit?.id, edit?.start < 0, !!tentative].join('/');
    if (stamp === drawn) return;
    drawn = stamp;
    keepMessagesAtEnd(() => {
      row.hidden = always || !s;
      share.disabled = !!sharing;
      share.setAttribute('aria-checked', String(on));
      form.classList.toggle('fa-armed', on && !always);
      status.className = count ? 'fa-caution' : on ? 'fa-live' : '';
      if (count) status.replaceChildren(icon('warn', 16), guests.textContent + ' can read sent messages');
      else if (on) status.replaceChildren(h('i'), 'Live with ' + label);
      else status.replaceChildren(icon('info', 14), sharing ? 'Connecting…' : 'Only you can see this draft');
      change.hidden = !edit;
      change.replaceChildren();
      if (edit) {
        const text = t => t.length > 90 ? t.slice(0, 89) + '…' : t;
        const undo = h('button', { type: 'button', class: 'fa-undo', onclick: undoLast, disabled: !!tentative },
          icon('rotateCcw', 15), 'Undo');
        undo.onpointerdown = e => { if (document.activeElement === box) e.preventDefault(); };
        change.append(h('div', { class: 'fa-diff' }, icon('edit', 14), h('b', { text: edit.name }),
          h('del', { text: text(edit.old) }), '→', h('ins', { text: text(edit.text) || 'Deleted' })));
        if (edit.wakes.length) {
          const names = edit.wakes.map(handle => '@' + handle);
          change.append(h('span', { class: 'fa-wakes', title: names.join(' ') }, icon('bell', 14),
            'Also wakes ' + names[0] + (names.length > 1 ? ' +' + (names.length - 1) : '')));
        }
        if (always && count) change.append(h('span', { class: 'fa-guests' }, icon('warn', 14), guests.textContent + ' can read sent messages'));
        change.append(undo);
      }
      autoGrow();
      sendOff();
    });
  }

  // As in the proposal editor, preserve a range by position, never by searching
  // for a possibly identical copy elsewhere. A deletion leaves a zero-width seam.
  box.addEventListener('beforeinput', e => {
    selection = { from: box.selectionStart, to: box.selectionEnd, deleting: e.inputType?.startsWith('delete') };
  });
  function track(edit, value, range) {
    if (!edit || edit.last === value || edit.start < 0) return;
    const old = edit.last, start = edit.start, end = start + edit.text.length;
    const delta = value.length - old.length;
    if (range?.deleting && delta < 0) {
      range.from = box.selectionStart;
      range.to = range.from - delta;
    }
    const left = value.endsWith(old.slice(start)), right = value.startsWith(old.slice(0, end));
    if (range && range.from < end && range.to > start) edit.start = -1;
    else if (left && (!right || (range ? range.to <= start : box.selectionStart <= start + delta))) edit.start += delta;
    else if (!right) {
      // Programmatic wraps can add both a prefix and a suffix in one operation.
      const at = !range && old ? value.indexOf(old) : -1;
      edit.start = at >= 0 && at === value.lastIndexOf(old) ? start + at : -1;
    }
    edit.last = value;
  }
  // The saved text may be another one by now: sent, cleared or rewritten in another tab. The credit goes with its text.
  function verify(text) {
    const edit = last();
    if (!edit || text === edit.last) return;
    if (edit.last && text.includes(edit.last)) track(edit, text);
    else edits.delete(cid());
  }
  box.addEventListener('input', () => {
    revision++;
    snapshot = null;
    const edit = tentative || last();
    if (!edit) { selection = null; return; }
    // Manually restoring the exact prior text also removes the contribution.
    if (!tentative && edit.start >= 0 && box.value === edit.last.slice(0, edit.start) + edit.old +
        edit.last.slice(edit.start + edit.text.length)) retire(edit);
    else track(edit, box.value, selection);
    selection = null;
    if (!box.value && !tentative) edits.delete(cid());
    if (edit.review) {
      edit.review.dirty = true;
      requestAnimationFrame(reviewScroll);
    }
    sync();
    sendOff();
  });

  function replace(start, length, text) {
    const y = box.scrollTop, direction = box.selectionDirection;
    const adjust = pos => pos <= start ? pos : pos >= start + length ? pos + text.length - length : start + text.length;
    const from = adjust(box.selectionStart), to = adjust(box.selectionEnd);
    box.setRangeText(text, start, start + length, 'preserve');
    box.setSelectionRange(from, to, direction);
    box.scrollTop = y;
    selection = snapshot = null;
    revision++;
  }
  function renderEdit() {
    hold = performance.now() + 700;
    clearTimeout(timer);
    timer = setTimeout(sendOff, 710);
    closeMention();
    sync();
    saveDraft();
    autoGrow();
    renderRoute();
    sendOff();
  }
  function rollback() {
    const edit = tentative;
    tentative = null;
    if (!edit || edit.cid !== cid()) return;
    track(edit, box.value);
    if (edit.start >= 0) replace(edit.start, edit.text.length, edit.old);
    renderEdit();
  }
  function undoLast() {
    const edit = last();
    if (TY.ime || tentative || !edit || S.sending) return;
    track(edit, box.value);
    if (edit.start >= 0) replace(edit.start, edit.text.length, edit.old);
    else toast('Your changes were kept. The edited range was already changed.');
    retire(edit);
    renderEdit();
  }
  function retire(edit) {
    edits.get(cid()).pop();
    track(last(), box.value);
    snapshot = null;
    api('POST', '/api/v1/screen/undo', { conversation_id: cid(), live_edit_id: edit.id }, {}, { timeoutMs: 4500 })
      .catch(() => toast('Undo applied here. The edit receipt could not be retired.'));
  }

  // Measure wrapping with a same-width, non-interactive mirror. Keep the text
  // anchored at the Owner's scroll position until they review a hidden change.
  function measure(edit) {
    const style = getComputedStyle(box), mirror = h('div');
    mirror.style.cssText = 'position:fixed;visibility:hidden;inset:0 auto auto 0;box-sizing:border-box';
    for (const key of ['font', 'lineHeight', 'letterSpacing', 'padding', 'whiteSpace', 'overflowWrap', 'wordBreak', 'tabSize'])
      mirror.style[key] = style[key];
    mirror.style.width = box.clientWidth + 'px';
    const mark = h('span', { text: edit.text || '\u200b' });
    mirror.append(box.value.slice(0, edit.start), mark, box.value.slice(edit.start + edit.text.length));
    document.body.append(mirror);
    const bounds = mark.getBoundingClientRect();
    edit.review = { top: bounds.top, bottom: bounds.bottom };
    mirror.remove();
  }
  function review(edit) {
    if (!edit?.review || !box.clientHeight) return;
    const range = edit.review, y = box.scrollTop;
    if (box.scrollHeight <= box.clientHeight + 1) edit.review = null;
    else if (edit.start < 0) {
      if (y + box.clientHeight + 1 >= box.scrollHeight) edit.review = null;
    }
    else {
      if (y <= range.top + 1 && y + box.clientHeight >= range.top) range.seen = true;
      if (range.seen && y + box.clientHeight + 1 >= range.bottom) edit.review = null;
    }
  }
  function blocked() {
    const edit = last();
    const message = tentative ? 'Applying edit…' : performance.now() < hold ? 'Send unlocks in 0.7 s' :
      edit?.review ? 'Scroll to review the edit before sending' : '';
    if (hint.textContent !== message) {
      hint.hidden = !message;
      hint.replaceChildren(...(message ? [icon('clock', 14), message] : []));
    }
    return !!message;
  }
  function reviewScroll() {
    const edit = last();
    if (edit?.review) {
      if (edit.review.dirty && edit.start >= 0) measure(edit);
      review(edit);
      sendOff();
    }
  }
  box.addEventListener('scroll', reviewScroll);
  new ResizeObserver(reviewScroll).observe(box);

  function wakes(text) {
    if (!inGroup()) return [recipientAgent()?.handle].filter(Boolean);
    const { members, leaderId } = groupInfo();
    const reply = S.replyTo?.sender;
    return B.groupRoute(text, members, leaderId, reply?.kind === 'agent' ? reply.handle : null,
      groupHumans(S.conv)).targets.map(a => a.handle);
  }
  function capture() {
    const text = box.value;
    return { conversation_id: cid(), rev: revision, text, selection: [box.selectionStart, box.selectionEnd],
      reply_target_id: S.replyTo?.id || null,
      attachment_names: S.staged.map(item => (item.image?.filename || item.name || '').split(/[\\/]/).pop()),
      wake_handles: wakes(text) };
  }
  function same(a, b) {
    return a && a.conversation_id === b.conversation_id && a.rev === b.rev && a.text === b.text &&
      a.reply_target_id === b.reply_target_id && JSON.stringify(a.attachment_names) === JSON.stringify(b.attachment_names);
  }
  function gate(edit) {
    if (!protect() || !armed()) return { at: 'private' };
    const rest = resting();
    const typing = rest.idle_ms < 2500 || rest.composing || rest.pointer_down || S.sending || tentative ||
      (edit && last()?.review);
    return { at: 'chat', conversation_id: cid(), ...rest, status: typing ? 'typing' : 'ok' };
  }
  async function exchange(action, current, post) {
    const edit = action === 'composer_edit', claim = gate(edit);
    if (claim.status === 'ok' && edit) {
      const source = capture();
      if (same(snapshot, source)) claim.composer = source;
      else claim.status = 'changed';
    }
    const cmd = await post('claim', claim);
    if (!current() || cmd.acknowledged === false || cmd.action !== action) return;
    const ack = gate(edit), target = cmd.target;
    if (ack.status !== 'ok' || ack.conversation_id !== target.conversation_id)
      return post('ack', { ...ack, status: ack.status === 'typing' ? 'typing' : 'changed' });
    const before = capture();
    if (!edit) {
      const reply = await post('ack', { ...ack, composer: before });
      if (reply.acknowledged && current() && armed()) {
        snapshot = before;
        note('Read your draft');
      }
      return;
    }

    const { old_text: old, new_text: text } = target;
    const start = before.text.indexOf(old);
    if (!same(claim.composer, before) || target.rev !== before.rev || !old || start < 0 ||
        start !== before.text.lastIndexOf(old) || !current())
      return post('ack', { ...ack, status: 'changed' });
    const record = tentative = { start, old, text, cid: cid(), name: active().agent.display_name };
    replace(start, old.length, text);
    record.last = box.value;
    sendOff();
    try {
      const after = capture();
      const reply = await post('ack', { ...ack, composer: after });
      if (!reply.acknowledged || !reply.live_edit_id || tentative !== record || !current() || !armed()) return;
      tentative = null;
      record.id = reply.live_edit_id;
      record.wakes = after.wake_handles.filter(a => !before.wake_handles.includes(a));
      const list = edits.get(cid()) || [];
      list.push(record);
      edits.set(cid(), list);
      renderEdit();
      if (record.start >= 0 && box.scrollHeight > box.clientHeight + 1) {
        measure(record);
        review(record);
        sendOff();
      }
      note('Edited your draft');
    } finally {
      if (tentative === record) rollback();
    }
  }

  if (always) verify(box.value);  // The first chat was opened before this file was loaded.

  // Keep shared draft changes in this tab across chat switches, including after Stop.
  // Receipts are separate from ordinary proposal data and never serialized in a draft.
  return {
    sync, stop, leave, blocked, exchange, ready: () => !!active(),
    reset() {
      if (drafts.has(draftKey()) || last() || armed()) {
        clearTimeout(TY.draft);
        TY.draft = 0;
      }
      stop();
      drafts.clear();
      edits.clear();
      clearTimeout(timer);
      hold = 0;
      sync();
    },
    load(key) {
      if (always) verify(store.drafts.load(key)?.text || '');
      return drafts.get(key);
    },
    save(key, draft) {
      if (always) return !!tentative;  // An edit that may still be taken back is not saved.
      if (!armed() && !tentative && !last() && !drafts.has(key)) return false;
      if (!tentative) drafts.set(key, draft);
      $('draft-hint').textContent = 'This tab only';
      return true;
    },
    credit() {
      const edit = last();
      return edit && box.value.trim() ? { live_edit_id: edit.id } : null;
    },
    sent(entry, unchanged) {
      if (unchanged || cid() !== entry.conversation_id) drafts.delete(entry.draftKey);
      if (entry.proposal?.live_edit_id) edits.delete(entry.conversation_id);
      sync();
    },
    stale(mark, id = cid()) {
      if (last(id)?.id === mark.live_edit_id) edits.delete(id);
      if (id === cid()) sync();
    },
  };
};
