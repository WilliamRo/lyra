// Task #567 Wave A: lazy-loaded client execution for floating window control,
// allowlisted board/widget shortcuts, and revision-checked .md-q answer staging.
// Generic mouse/keyboard/chalk exclusion over .md-q remains untouched; Submit,
// Defer, and Withdraw stay strictly Owner-only (enforced here and via isTrusted).
'use strict';
window.LyraScreenInteract = function ({ nav, scene, chalk, ui, agent, closed }) {
  const NOTE_KEY = '$note';
  const MAX_TEXT = 500;
  const FRAME_KEYS = ['conv_id', 'msg_id', 'bundle_sha256', 'frame_gen'];
  const BOARD_KEYS = new Set(['H', 'W', 'F', 'C', 'Escape']);
  const WIDGET_KEYS = new Set([
    'D', 'A', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
    'Home', 'End', 'PageUp', 'PageDown', 'Space', 'Escape',
    '0', '1', '2', '3', '4', '5', '6', '7', '8', '9',
  ]);
  const BAD_CTRL_RE = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/;

  const agentName = (id) => {
    const byId = id != null && typeof agentById === 'function' ? agentById(id) : null;
    const a = byId || (typeof agent === 'function' ? agent() : null);
    return (a && (a.display_name || a.handle)) || 'Agent';
  };
  const cardKey = (mid, idx) => mid + ':' + idx;
  const bumpRev = () => (typeof nextQcardRev === 'function' ? nextQcardRev() : (S.qcardRevSeq = (S.qcardRevSeq || 0) + 1));
  const cloneAnswers = (ans, spec) => {
    const out = {};
    for (const q of (spec && spec.questions) || []) {
      const a = ans && ans[q.id];
      out[q.id] = {
        picks: Array.isArray(a?.picks) ? a.picks.slice() : [],
        otherOn: !!a?.otherOn,
        other: typeof a?.other === 'string' ? a.other : '',
        text: typeof a?.text === 'string' ? a.text : '',
      };
    }
    if (typeof ans?.[NOTE_KEY] === 'string' && ans[NOTE_KEY]) out[NOTE_KEY] = ans[NOTE_KEY];
    return out;
  };
  const validNoteString = (s) => {
    if (typeof s !== 'string' || s.length > MAX_TEXT || BAD_CTRL_RE.test(s)) return false;
    if (typeof s.isWellFormed === 'function' && !s.isWellFormed()) return false;
    return true;
  };

  function resolveWidgetCard(ref) {
    const mid = ref && ref.msg_id;
    if (!Number.isSafeInteger(mid) || mid <= 0) return null;
    const staged = nav.widgetCard(mid);
    if (staged) return staged;
    const active = scene.card();
    if (active && Number(active.dataset.widgetMid) === mid) return active;
    return null;
  }

  function checkBinding(card, ref) {
    if (!ref || typeof ref !== 'object') return { ok: false, reason: 'unavailable', frame: null };
    const f = widgetsUI?.agentFrame(card);
    if (!f) return { ok: false, reason: 'stale', frame: null };
    if (f.local_files) return { ok: false, reason: 'protected', frame: f };
    for (const k of FRAME_KEYS) {
      if (ref[k] == null || f[k] !== ref[k]) return { ok: false, reason: 'stale', frame: f };
    }
    return { ok: true, frame: f };
  }

  // ---- 1. Floating widget window management (move / resize / center / maximize / restore) ----
  async function windowOp(args, current) {
    if (!current()) return { reason: 'unavailable' };
    if (!widgetsUI || typeof widgetsUI.agentWindow !== 'function') return { reason: 'unsupported' };
    const ref = args.widget && typeof args.widget === 'object' ? args.widget : null;
    const card = resolveWidgetCard(ref);
    if (!card) return { reason: 'view_not_found' };
    const bound = checkBinding(card, ref);
    if (!bound.ok) return { reason: bound.reason };
    const cap = document.getElementById('screen-capsule')?.getBoundingClientRect();
    const capBottom = cap && cap.height && cap.top < innerHeight / 2 ? Math.ceil(cap.bottom + 8) : 0;
    const safeTop = Math.max(scene.stage().top, capBottom);
    const res = widgetsUI.agentWindow(card, { verb: args.verb, rect: args.rect, safeTop });
    ui.place();
    chalk.stir();
    if (!res || !res.ok) return { reason: (res && res.reason) || 'unavailable' };
    return { ok: true, result: { state: res.state, rect: res.rect } };
  }

  // ---- 2. Allowlisted board & widget keyboard shortcuts ----
  function isTypingEl(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.isContentEditable) return true;
    const tag = el.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
  }

  function closeTopBoardSurface() {
    if (widgetsUI?.isLiveListOpen?.()) { widgetsUI.closeLiveListMenu(); return true; }
    const hostMenu = $('host-menu');
    if (hostMenu && !hostMenu.hidden) { closeHostMenu(false); return true; }
    const agentMenu = $('agent-menu');
    if (agentMenu && !agentMenu.hidden) { closeAgentMenu(false); return true; }
    if (S.ts?.open) { closeThreadSearch(false, true); return true; }
    if (document.querySelector('.lw-card.is-expanded')) { widgetsUI?.leaveFullView(); return true; }
    const dialog = nav.top();
    if (dialog) {
      if (dialog.matches('dialog.calendar')) { window.LyraCalendar?.reset(); return true; }
      if (dialog.matches('.float-shell')) { commentsUI?.hide(); return true; }
      if (dialog.matches('#task-history-dialog, #qs-dialog, #work-drawer, #imgpop-dialog')) { dialog.close(); return true; }
      return false;
    }
    return true;
  }

  async function keyOp(args, current) {
    if (!current()) return { reason: 'unavailable' };
    if (args.ctrlKey || args.metaKey || args.altKey || args.shiftKey) return { reason: 'unsupported' };
    const target = args.target;
    const rawKey = typeof args.key === 'string' ? args.key : '';
    if (target === 'board') {
      if (!BOARD_KEYS.has(rawKey)) return { reason: 'unsupported' };
      const ae = document.activeElement;
      if (ae && (ae.closest?.('.md-q, .screen-capsule, #compose-send') || (rawKey !== 'Escape' && isTypingEl(ae)))) {
        return { reason: 'owner_active' };
      }
      if (rawKey === 'Escape') {
        const ok = closeTopBoardSurface();
        ui.place();
        chalk.stir();
        return ok ? { ok: true } : { reason: 'owner_dialog' };
      }
      if (rawKey === 'C') {
        if (S.role !== 'owner' || typeof openCalendar !== 'function') return { reason: 'unsupported' };
        if (nav.top()?.matches('dialog.calendar')) return { ok: true };
        if (nav.top()) return { reason: 'owner_dialog' };
        await openCalendar();
        if (!current()) return { reason: 'unavailable' };
        ui.place();
        return { ok: true };
      }
      if (nav.top()) return { reason: 'owner_dialog' };
      if (rawKey === 'H') {
        if (typeof toggleSidebar !== 'function' || isGuest()) return { reason: 'unsupported' };
        toggleSidebar();
        ui.place();
        chalk.stir();
        return { ok: true };
      }
      if (rawKey === 'W') {
        if (!threadVisible() || !S.conv || S.conv.id == null) return { reason: 'chat_not_open' };
        if (args.conversation_id != null && S.conv.id !== args.conversation_id) return { reason: 'stale' };
        const extView = $('ext-thread-view');
        if (extView && !extView.hidden) return { reason: 'protected' };
        if (widgetsUI?.isLiveListOpen?.()) { widgetsUI.closeLiveListMenu(false); ui.place(); return { ok: true }; }
        const cid = S.conv.id;
        await ensureWidgets();
        if (!current() || !threadVisible() || !S.conv || S.conv.id !== cid ||
            (args.conversation_id != null && S.conv.id !== args.conversation_id)) return { reason: 'unavailable' };
        const hdr = $('conv-header');
        const anchor = hdr?.querySelector('.conv-widgets-btn, .conv-face-btn, .task-badge-btn, .conv-overflow-btn') || { x: 24, y: 96 };
        openLiveWidgets(anchor, cid, { triggerEl: document.body });
        ui.place();
        return { ok: true };
      }
      if (rawKey === 'F') {
        if (!threadVisible() || !S.conv || S.conv.id == null) return { reason: 'chat_not_open' };
        if (args.conversation_id != null && S.conv.id !== args.conversation_id) return { reason: 'stale' };
        openThreadSearch();
        ui.place();
        return { ok: true };
      }
      return { reason: 'unsupported' };
    }
    if (target === 'widget') {
      if (!WIDGET_KEYS.has(rawKey)) return { reason: 'unsupported' };
      const ref = args.widget && typeof args.widget === 'object' ? args.widget : null;
      const card = resolveWidgetCard(ref);
      if (!card) return { reason: 'view_not_found' };
      const bound = checkBinding(card, ref);
      if (!bound.ok) return { reason: bound.reason };
      if (widgetsUI?.holdsText?.(card)) return { reason: 'owner_writing' };
      if (!widgetsUI || typeof widgetsUI.agentKey !== 'function') return { reason: 'unsupported' };
      const normKey = rawKey === 'Space' ? ' ' : rawKey;
      const res = await widgetsUI.agentKey(card, { key: normKey });
      if (!current()) return { reason: 'unavailable' };
      if (!res) return { reason: 'unavailable' };
      if (res.secret) return { reason: 'protected' };
      if (res.busy) return { reason: 'owner_active' };
      if (!res.ok) return { reason: 'unavailable' };
      ui.place();
      chalk.stir();
      return { ok: true };
    }
    return { reason: 'unsupported' };
  }

  // ---- 3. Revision-checked .md-q question-card staging (Owner-only Submit/Defer/Withdraw) ----
  function activeQuestionCard(mid, idx) {
    if (closed()) return { reason: closed() };
    if (!threadVisible() || !S.conv || S.conv.read_only || S.conv.kind === 'agent_agent') {
      return { reason: 'chat_not_open' };
    }
    const row = msgNode(mid);
    const cardEl = row && row.querySelector('.md-q.is-active[data-q-index="' + CSS.escape(String(idx)) + '"]');
    if (!cardEl || !cardEl.getClientRects().length) return { reason: 'view_not_found' };
    const vp = $('messages')?.getBoundingClientRect();
    const r = cardEl.getBoundingClientRect();
    if (!vp || !r.height || r.bottom <= vp.top || r.top >= vp.bottom) return { reason: 'view_not_found' };
    const q = S.qcards.get(cardKey(mid, idx));
    if (!q || q.state !== 'active' || !q.spec || q.spec.can_answer !== 'owner') return { reason: 'view_not_found' };
    if (q.busy) return { reason: 'owner_active' };
    if (typeof q.draft === 'string' && q.draft.trim()) return { reason: 'owner_writing' };
    if (TY.ime || cardEl.contains(document.activeElement)) return { reason: 'owner_active' };
    if (!Number.isSafeInteger(q.rev) || q.rev < 1) q.rev = bumpRev();
    return { cardEl, q };
  }

  function questionDraftOp(args, current) {
    if (!current()) return { reason: 'unavailable' };
    const mid = args.message_id;
    const idx = args.card_index;
    if (!Number.isSafeInteger(mid) || mid <= 0 || !Number.isSafeInteger(idx) || idx < 0) return { reason: 'unavailable' };
    const found = activeQuestionCard(mid, idx);
    if (found.reason) return { reason: found.reason };
    const { cardEl, q } = found;
    const verb = args.verb;
    if (verb === 'read') {
      // Never include answer text, choices, or notes in the ACK.
      return { ok: true, result: { rev: q.rev } };
    }
    if (verb !== 'patch') return { reason: 'unsupported' };
    if (!Number.isSafeInteger(args.expected_rev) || args.expected_rev !== q.rev) {
      return { reason: 'stale' };
    }
    const specList = q.spec.questions || [];
    const nextAnswers = cloneAnswers(q.answers, q.spec);
    const stagedQids = new Set();
    let stagedNote = false;

    if (args.selections !== undefined) {
      if (!Array.isArray(args.selections) || args.selections.length < 1 || args.selections.length > 12) {
        return { reason: 'unavailable' };
      }
      const seenQ = new Set();
      for (const item of args.selections) {
        if (!item || typeof item !== 'object') return { reason: 'unavailable' };
        const qi = item.question_index;
        const picks = item.picks;
        if (!Number.isSafeInteger(qi) || qi < 0 || qi >= specList.length || seenQ.has(qi)) return { reason: 'unavailable' };
        seenQ.add(qi);
        const specQ = specList[qi];
        if (!specQ || specQ.type === 'text') return { reason: 'unavailable' };
        const opts = Array.isArray(specQ.options) ? specQ.options : [];
        if (!Array.isArray(picks) || picks.length > 12) return { reason: 'unavailable' };
        if (specQ.type === 'choice' && picks.length > 1) return { reason: 'unavailable' };
        const seenP = new Set();
        const mapped = [];
        for (const p of picks) {
          if (!Number.isSafeInteger(p) || p < 0 || p >= opts.length || seenP.has(p)) return { reason: 'unavailable' };
          seenP.add(p);
          mapped.push(opts[p]);
        }
        const prev = nextAnswers[specQ.id] || { picks: [], otherOn: false, other: '', text: '' };
        const clearOther = specQ.type === 'choice' && mapped.length > 0;
        nextAnswers[specQ.id] = {
          picks: mapped,
          otherOn: clearOther ? false : !!prev.otherOn,
          other: clearOther ? '' : (prev.other || ''),
          text: prev.text || '',
        };
        stagedQids.add(specQ.id);
      }
    }
    if (args.note !== undefined) {
      if (!validNoteString(args.note)) return { reason: 'unavailable' };
      if (!cardEl.querySelector('.md-q-notes-input')) return { reason: 'unsupported' };
      nextAnswers[NOTE_KEY] = args.note;
      stagedNote = true;
    }
    if (!stagedQids.size && !stagedNote) return { reason: 'unavailable' };

    // Final recheck immediately before mutating card state.
    const recheck = activeQuestionCard(mid, idx);
    if (recheck.reason || recheck.q !== q || q.rev !== args.expected_rev) {
      return { reason: recheck.reason || 'stale' };
    }

    if (!q.undoPrev) q.undoPrev = cloneAnswers(q.answers, q.spec);
    applyQuestionAnswers(q.answers, nextAnswers, q.spec, 2);
    q.rev = bumpRev();
    q.error = '';
    const prevStaged = q.agentStaged;
    const mergedQids = [...new Set([...(prevStaged?.qids || []), ...stagedQids])];
    q.agentStaged = { by: agentName(args.agent_id), qids: mergedQids, note: !!(prevStaged?.note || stagedNote) };
    saveQuestionCardDraft(mid, idx, q);
    cardEl._mdqSync?.();
    window.LyraScreenInteract.paintStaged(cardEl, q, mid, idx);
    // Never include answer text, choices, or notes in the ACK.
    return { ok: true, result: { rev: q.rev } };
  }

  return { window: windowOp, key: keyOp, questionDraft: questionDraftOp };
};
window.LyraScreenInteract.paintStaged = function paintStaged(cardEl, card, mid, idx) {
  if (!cardEl) return;
  delete cardEl.dataset.agentStaged;
  cardEl.querySelectorAll('[data-agent-staged]').forEach((el) => delete el.dataset.agentStaged);
  cardEl.querySelector('.md-q-staged-bar')?.remove();
  const st = card?.agentStaged;
  if (!st?.by) return;
  cardEl.dataset.agentStaged = '1';
  for (const qid of st.qids || []) {
    cardEl.querySelectorAll(`.md-q-row[data-qid="${CSS.escape(qid)}"] .md-q-opt[aria-checked="true"]:not(.is-other)`).forEach((b) => {
      b.dataset.agentStaged = '1';
    });
  }
  const n = st.note && cardEl.querySelector('.md-q-notes-input');
  if (n) n.dataset.agentStaged = '1';
  const bar = h('div', { class: 'md-q-staged-bar', role: 'status' },
    h('span', { class: 'md-q-staged-text', text: `Drafted by ${st.by} — review before submitting` }),
    card.undoPrev ? h('button', {
      type: 'button',
      class: 'md-q-staged-undo ctl-face is-compact',
      disabled: !!card.busy,
      onclick(ev) {
        if (!ev.isTrusted || card.busy || !card.undoPrev) return;
        const prev = card.undoPrev;
        card.undoPrev = card.agentStaged = null;
        applyQuestionAnswers(card.answers, prev, card.spec, 2);
        card.rev = nextQcardRev();
        saveQuestionCardDraft(mid, idx, card);
        cardEl._mdqSync?.();
        paintStaged(cardEl, card, mid, idx);
      },
    }, 'Undo') : null);
  cardEl.insertBefore(bar, cardEl.querySelector('.md-q-foot'));
};
