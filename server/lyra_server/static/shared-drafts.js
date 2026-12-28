// Only the Owner can insert a proposal.
'use strict';
window.LyraSharedDrafts = function ({ S, TY, $, api, icon, toast, saveDraft, sendOff, typedFrame, closeMention, layout }) {
  const box = $('compose-body'), slip = $('draft-slip'), warning = $('draft-guests');
  const send = $('compose-send'), held = new Set();
  let cid, proposal, accepted, undo, expiry, restTimer, noticeTimer, recent, occupied;
  let sequence = 0, lastKey = -Infinity, restingUntil = 0, blockedPress = false;
  const active = () => S.role === 'owner' && !S.conv?.read_only
    && ['project', 'task', 'owner_agent'].includes(S.conv?.kind) ? S.conv.id : null;
  const resting = () => performance.now() < restingUntil;
  function endRest() {
    if (resting()) restTimer = setTimeout(endRest, Math.ceil(restingUntil - performance.now()));
    else sendOff();
  }
  const same = (a, b) => a && b && a.id === b.id && a.version === b.version;
  const busy = () => S.sending || held.size || TY.ime || performance.now() - lastKey < 2500;
  let editor;

  send.addEventListener('pointerdown', ev => held.add(ev.pointerId));
  function release(ev) {
    // Hold through submit.
    setTimeout(() => held.delete(ev.pointerId), 0);
  }
  window.addEventListener('pointerup', release, true);
  window.addEventListener('pointercancel', release, true);
  window.addEventListener('blur', () => held.clear());
  box.addEventListener('keydown', ev => {
    if (ev.isComposing || ev.key === 'Backspace' || ev.key === 'Delete'
        || (!ev.ctrlKey && !ev.metaKey && (ev.key.length === 1 || ev.key === 'Enter'))) lastKey = performance.now();
  });
  slip.addEventListener('pointerdown', ev => {
    if (!ev.target.closest('button')) return;
    // Avoid ending IME on blur.
    blockedPress = busy();
    if (document.activeElement === box) ev.preventDefault();
  });

  function draw() { layout(renderSlip); }

  function renderSlip() {
    slip.replaceChildren();
    slip.hidden = true;
    if (!cid || cid !== active() || !(proposal || accepted)) return;
    if (!editor) {
      ensureComposerExtras().then(ui => {
        editor ||= ui.bindDraftSlip(box, slip, { insert, restore, dismiss });
        window.LyraScreen?.offer();
        draw();
      }, () => toast('Could not load draft controls'));
      return;
    }
    occupied = !!box.value;
    editor.render(accepted, undo, recent, same(proposal, accepted) ? null : proposal, occupied);
    slip.hidden = !slip.childElementCount;
  }

  let readers, updateReaders, pending;
  warning.addEventListener('pointerdown', ev => {
    if (document.activeElement === box) ev.preventDefault();
  });
  warning.onclick = () => {
    pending = !pending;
    const cancel = () => { pending = false; };
    for (const type of ['pointerdown', 'keydown']) document.addEventListener(type, cancel, { once: true });
    guests(S.conv);
  };
  function guests(chat) {
    readers = S.role === 'owner' && chat && chat.kind !== 'human_dm' && !chat.read_only
      ? [...new Map([...(chat.guests || []), ...(chat.members || []).filter(m => m.kind === 'guest')]
        .filter(m => !m.status || m.status === 'admitted').map(m => [m.id, m])).values()] : [];
    const count = readers.length ? readers.length + (readers.length === 1 ? ' guest' : ' guests') : '';
    if (warning.textContent !== count) {
      warning.hidden = !count;
      warning.replaceChildren(...(count ? [icon('eye', 16), count, icon('chevron', 13)] : []));
    }
    if (updateReaders) return updateReaders(readers);
    if (!count) pending = false;
    else ensureComposerExtras().then(ui => {
      updateReaders ||= ui.bindGuestReaders(readers, pending);
    }, () => {
      if (pending) toast('Could not load guest list');
      pending = false;
    });
  }

  async function refresh() {
    const ticket = ++sequence;
    if (!cid || cid !== active()) return;
    try {
      const data = await api('GET', '/api/v1/conversations/' + cid + '/draft');
      if (ticket !== sequence || cid !== active()) return;
      clearTimeout(expiry);
      proposal = data.draft;
      window.LyraScreen?.offer();
      if (proposal) {
        const delay = Math.max(0, (proposal.expires_at - data.server_time) * 1000);
        expiry = setTimeout(() => { proposal = null; draw(); }, delay);
      }
      draw();
    } catch (err) {
      if (ticket === sequence) {
        if (err.status) proposal = null;
        draw();
      }
    }
  }

  async function dismiss(p) {
    if (p !== proposal || cid !== active()) return;
    const chat = cid;
    try {
      await api('POST', '/api/v1/conversations/' + chat + '/draft/dismiss', { id: p.id, if_version: p.version });
      if (chat === cid && same(proposal, p)) { proposal = null; draw(); }
    } catch (err) {
      if (chat === cid) { toast(err.message, 'bad'); refresh(); }
    }
  }

  function canChange(ev) {
    if (!cid || cid !== active()) return false;
    if (!busy() && !(ev.detail && blockedPress)) return true;
    toast('Finish typing, then try again in a moment.');
    return false;
  }

  function changed() {
    restingUntil = performance.now() + 700;
    clearTimeout(restTimer);
    restTimer = setTimeout(endRest, 700);
    clearTimeout(noticeTimer);
    recent = !!accepted;
    if (recent) noticeTimer = setTimeout(() => { recent = false; draw(); }, 5000);
    closeMention();
    saveDraft();
    draw();
    sendOff();
    typedFrame();
  }

  let original;
  function composer() {
    if (TY.ime || S.sending || held.size || S.staged.length || S.replyTo) return 'in_use';
    return !box.value ? 'empty' : accepted && original === box.value ? 'agent_draft' : 'in_use';
  }

  function place(match) {
    if (editor && !busy() && cid && cid === active() && proposal && match(proposal, accepted, composer()))
      insert(null, proposal, !!box.value, false);
  }

  function insert(ev, p, occupied, appended) {
    if ((ev && !canChange(ev)) || proposal !== p || occupied !== !!box.value) return;
    undo = editor.accept(p.text, appended, !ev);
    original = appended ? null : box.value;
    accepted = { id: p.id, version: p.version, name: p.display_name, appended };
    changed();
  }

  function restore(ev) {
    if (!canChange(ev)) return;
    if (undo) editor.undo(undo, accepted.appended, same(proposal, accepted) && proposal);
    accepted = undo = original = null;
    changed();
  }

  function input() {
    if (editor?.editing) return;
    editor?.track(undo);
    lastKey = performance.now();
    if (!box.value && accepted) {
      accepted = undo = null;
      draw();
    } else if (proposal && !same(proposal, accepted) && !!box.value !== occupied) {
      draw();
    }
  }

  function reset() {
    ++sequence;
    cid = proposal = accepted = undo = original = null;
    recent = false;
    lastKey = -Infinity;
    restingUntil = 0;
    clearTimeout(restTimer);
    clearTimeout(expiry);
    clearTimeout(noticeTimer);
    layout(() => {
      renderSlip();
      guests(null);
    });
  }

  function sync(saved) {
    if ((active() || null) !== cid || saved !== undefined) {
      reset();
      cid = active() || null;
      if (cid && box.value && saved) {
        const { before, ...mark } = saved;
        accepted = mark;
        undo = before && { ...before, last: box.value };
      }
      // Legacy snapshots need the matching proposal before presenting Undo.
      if (!undo || undo.span) draw();
      refresh();
    } else if (proposal && !same(proposal, accepted) && !!box.value !== occupied) draw();
    guests(S.conv);
    apiDraft.live?.sync();
  }

  function retire(mark, stale) {
    if (same(mark, proposal)) proposal = null;
    if (same(mark, accepted)) {
      accepted = undo = null;
      recent = false;
      clearTimeout(noticeTimer);
      if (stale) saveDraft();
    }
    draw();
    if (stale) refresh();
  }

  const mark = () => cid && cid === active() && box.value ? accepted : null;
  function local() {
    if (!mark()) return null;
    editor?.track(undo); // Programmatic edits may save without firing input.
    return { ...accepted, before: undo };
  }
  const apiDraft = { place, composer, reset, sync, refresh, input, local,
    resting: () => resting() || apiDraft.live?.blocked(),
    mark: () => apiDraft.live?.credit() || mark(),
    sent: retire, stale: m => m.live_edit_id ? apiDraft.live.stale(m) : retire(m, true) };
  return apiDraft;
};
