// Lyra touch-selection.js: touch-only double-tap word selection and single-tap selection menu (Copy / Comment...).
// Lazy since Task #500: desktop fine-pointer users never load it; touch devices load it at idle or on the first
// touch inside messages (with early-tap adoption so the very first tap or double-tap is never dropped).
(function (root) {
  'use strict';

  const DOUBLE_TAP_MS = 340;
  const DOUBLE_TAP_DIST = 28;
  const TAP_MAX_MS = 360;
  const SEL_TAP_MAX_MS = 450;
  const MOVE_PX = 10;
  const SEL_SLOP = 10;
  const COMPAT_SUPPRESS_MS = 450;
  const EXCLUDED_SEL = 'a, button, input, textarea, select, label, summary, [role="button"], [role="link"], ' +
    '[contenteditable], .md-msg-ref, .md-att-ref, .md-hash, .md-code-copy, .md-code-head, .lw-card, ' +
    '.comment-count, .rx-pill, .msg-head, .msg-foot, .image-strip, .file-list, .ctx-menu, [role="menu"]';

  let wordSeg = null;
  let pendingSelTap = null;
  let pendingClearTap = null;
  let pendingTap = null;
  let lastTap = null;
  let touchMenuSeq = 0;
  let suppressTouchEnd = false;
  let suppressCompat = false;
  let suppressTimer = null;
  let suppressHeaderClick = null;

  function clearSuppress() {
    suppressTouchEnd = false;
    suppressCompat = false;
    if (suppressTimer) { clearTimeout(suppressTimer); suppressTimer = null; }
  }

  function armSuppress() {
    clearSuppress();
    suppressTouchEnd = true;
    suppressCompat = true;
    suppressTimer = setTimeout(() => {
      suppressTouchEnd = false;
      suppressCompat = false;
      suppressTimer = null;
    }, COMPAT_SUPPRESS_MS);
  }

  function elemOf(node) {
    if (!node) return null;
    return node.nodeType === 1 ? node : node.parentElement;
  }

  const SEL_BAD_SEL = '.comment-count, .msg-head, .msg-foot, .rx-row, input, textarea, select';

  function validSelectionRange(box, range) {
    if (!range || range.collapsed) return null;
    const sEl = elemOf(range.startContainer), eEl = elemOf(range.endContainer);
    if (!sEl || !eEl || !box.contains(sEl) || !box.contains(eEl)) return null;
    const sMsg = sEl.closest('.msg[data-msg-id]'), eMsg = eEl.closest('.msg[data-msg-id]');
    if (!sMsg || !eMsg || sMsg !== eMsg) return null;
    const msgId = Number(sMsg.dataset.msgId);
    if (!Number.isFinite(msgId) || msgId <= 0) return null;
    if (sEl.closest(SEL_BAD_SEL) || eEl.closest(SEL_BAD_SEL)) return null;
    if (!sEl.closest('.msg-body, .md-q') || !eEl.closest('.msg-body, .md-q')) return null;
    return { msgEl: sMsg, msgId };
  }

  function activeMsgSelection(box) {
    const sel = window.getSelection && window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount < 1) return null;
    const range = sel.getRangeAt(0);
    const info = validSelectionRange(box, range);
    if (!info) return null;
    const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0 || r.height > 0);
    if (!rects.length) return null;
    return { range, rects, msgEl: info.msgEl, msgId: info.msgId };
  }

  function pointInRects(x, y, rects, slop) {
    for (let i = 0; i < rects.length; i++) {
      const r = rects[i];
      if (x >= r.left - slop && x <= r.right + slop && y >= r.top - slop && y <= r.bottom + slop) return true;
    }
    return false;
  }

  function findWordBounds(text, offset) {
    const len = text.length;
    if (!len) return null;
    const pos = Math.min(Math.max(0, offset), len - 1);
    if (typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function') {
      if (!wordSeg) wordSeg = new Intl.Segmenter(undefined, { granularity: 'word' });
      const segs = Array.from(wordSeg.segment(text));
      const at = (p) => segs.find((s) => p >= s.index && p < s.index + s.segment.length) || null;
      let hit = at(pos);
      if ((!hit || !hit.isWordLike) && offset > 0) {
        const prev = at(offset - 1);
        if (prev && prev.isWordLike) hit = prev;
      }
      if ((!hit || !hit.isWordLike) && pos + 1 < len) {
        const next = at(pos + 1);
        if (next && next.isWordLike) hit = next;
      }
      if (hit && hit.isWordLike) return [hit.index, hit.index + hit.segment.length];
    }
    const isWord = (ch) => /[\p{L}\p{N}_]/u.test(ch);
    const isCjk = (ch) => /[\u3400-\u9FFF\uF900-\uFAFF\u3040-\u30FF\uAC00-\uD7AF]/.test(ch);
    let i = pos;
    if (!isWord(text[i]) && i > 0 && isWord(text[i - 1])) i--;
    if (!isWord(text[i]) && i + 1 < len && isWord(text[i + 1])) i++;
    if (!isWord(text[i])) return null;
    if (isCjk(text[i])) {
      let s = i, e = i + 1;
      while (s > 0 && isCjk(text[s - 1]) && i - s < 2) s--;
      while (e < len && isCjk(text[e]) && e - s < 4) e++;
      return [s, e];
    }
    let s = i, e = i + 1;
    while (s > 0 && isWord(text[s - 1])) s--;
    while (e < len && isWord(text[e])) e++;
    return [s, e];
  }

  function probeTextCaret(bodyEl, x, y) {
    const pos = document.caretPositionFromPoint?.(x, y) || document.caretRangeFromPoint?.(x, y);
    if (!pos) return null;
    let node = pos.offsetNode || pos.startContainer;
    let offset = pos.offset ?? pos.startOffset ?? 0;
    if (!node) return null;
    if (node.nodeType === 1) {
      const kids = node.childNodes;
      const cand = kids[offset] || kids[offset - 1] || null;
      if (cand && cand.nodeType === 3) {
        offset = cand === kids[offset] ? 0 : cand.nodeValue.length;
        node = cand;
      } else {
        return null;
      }
    }
    if (node.nodeType !== 3 || !node.nodeValue) return null;
    const parent = node.parentElement;
    if (!parent || !bodyEl.contains(parent) || parent.closest(EXCLUDED_SEL + ', .katex-mathml')) return null;
    const probe = document.createRange();
    const len = node.nodeValue.length;
    const a = Math.max(0, Math.min(offset, len - 1));
    probe.setStart(node, a);
    probe.setEnd(node, Math.min(len, a + 1));
    const pr = probe.getBoundingClientRect();
    if (!pr || (!pr.width && !pr.height)) return null;
    if (x < pr.left - 28 || x > pr.right + 28 || y < pr.top - 20 || y > pr.bottom + 20) return null;
    return { node, offset };
  }

  function resolveTextCaret(bodyEl, x, y) {
    const direct = probeTextCaret(bodyEl, x, y);
    if (direct) return direct;
    // Near the top edge of line 1, caretPositionFromPoint can snap upward into .msg-head
    // or hit .msg-sender-btn::after's bottom overhang.
    const br = bodyEl.getBoundingClientRect();
    if (br.height > 4 && y >= br.top - 10 && y <= br.top + 10) {
      return probeTextCaret(bodyEl, x, Math.min(br.bottom - 1, br.top + Math.min(10, br.height / 2)));
    }
    return null;
  }

  function bodyUnderSenderOverhang(msgEl, t, x, y) {
    if (!msgEl || !t || !t.closest('.msg-sender-btn')) return null;
    const bodyEl = msgEl.querySelector(':scope > .bubble > .msg-body');
    if (!bodyEl) return null;
    const br = bodyEl.getBoundingClientRect();
    if (!br || br.height <= 0 || x < br.left || x > br.right || y < br.top || y > br.bottom) return null;
    if (typeof document.elementsFromPoint === 'function') {
      const stack = document.elementsFromPoint(x, y);
      for (let i = 0; i < stack.length; i++) {
        const el = stack[i];
        if (el.closest('.msg-head, .msg-sender-btn, .msg-avatar-btn')) continue;
        if (!bodyEl.contains(el)) return null;
        if (el.closest(EXCLUDED_SEL)) return null;
        return bodyEl;
      }
      return null;
    }
    return bodyEl;
  }

  function selectWordAtPoint(bodyEl, x, y, isExt) {
    const caret = resolveTextCaret(bodyEl, x, y);
    if (!caret) return false;
    const bounds = findWordBounds(caret.node.nodeValue, caret.offset);
    if (!bounds) return false;
    const range = document.createRange();
    range.setStart(caret.node, bounds[0]);
    range.setEnd(caret.node, bounds[1]);
    const sel = window.getSelection && window.getSelection();
    if (!sel) return false;
    sel.removeAllRanges();
    sel.addRange(range);
    if (isExt) window.LyraFederation?.ensureActiveComments?.();
    else ensureComments().catch(() => {});
    return !sel.isCollapsed;
  }

  async function openTouchSelectionMenu(tap, seq) {
    if (tap.isExt) {
      if (seq !== touchMenuSeq || tap.session !== S.session || tap.navigation !== S.navigation) return;
      if (!tap.msgEl.isConnected || anyDialogOpen() || window.LyraFederation?.isCommentSheetOpen?.()) return;
      if (!tap.range.startContainer.isConnected || !tap.range.endContainer.isConnected) return;
      try {
        const sel = window.getSelection && window.getSelection();
        if (sel && sel.isCollapsed) {
          sel.removeAllRanges();
          sel.addRange(tap.range.cloneRange());
        }
      } catch (_e) {}
      await window.LyraFederation?.openTouchSelectionMenu?.({
        ...tap,
        isStale: () => seq !== touchMenuSeq || tap.session !== S.session || tap.navigation !== S.navigation || anyDialogOpen(),
      });
      return;
    }
    try { await ensureComments(); } catch (_e) { /* Copy still works if comments failed */ }
    if (seq !== touchMenuSeq || tap.session !== S.session || tap.navigation !== S.navigation) return;
    if (!S.conv || S.conv.id !== tap.convId || !tap.msgEl.isConnected) return;
    if (anyDialogOpen() || commentsUI?.isSheetOpen?.()) return;
    if (!tap.range.startContainer.isConnected || !tap.range.endContainer.isConnected) return;
    const box = $('messages');
    if (!box || !box.contains(tap.msgEl)) return;
    try {
      const sel = window.getSelection && window.getSelection();
      if (sel && sel.isCollapsed) {
        sel.removeAllRanges();
        sel.addRange(tap.range.cloneRange());
      }
    } catch (_e) {}
    const fakeSel = { isCollapsed: false, rangeCount: 1, getRangeAt: () => tap.range };
    let selCtx = MOD.comments ? MOD.comments.resolveSelectionContext(fakeSel, box, tap.msgId) : null;
    if (!selCtx) {
      const quoteText = String(tap.range.toString() || '').trim();
      if (!quoteText) return;
      selCtx = { messageId: tap.msgId, msgEl: tap.msgEl, anchorKind: 'body', quoteText, range: tap.range };
    }
    const cur = currentMsg(selCtx.messageId) || { id: selCtx.messageId };
    const ev = {
      type: 'touch-selection',
      clientX: tap.x,
      clientY: tap.y,
      target: tap.msgEl,
      currentTarget: tap.msgEl,
      preventDefault() {},
      stopPropagation() {},
    };
    openMsgSelectionMenu(ev, cur, selCtx);
  }

  function cancelPending() {
    pendingSelTap = null;
    pendingClearTap = null;
    pendingTap = null;
  }

  function handlePointerDown(ev, forcedActive) {
    clearSuppress();
    const prevHeaderGuard = suppressHeaderClick;
    suppressHeaderClick = null;
    touchMenuSeq++;
    if (ev.pointerType !== 'touch' || !ev.isPrimary) {
      cancelPending();
      lastTap = null;
      return;
    }
    if ($('main')?.hidden || anyDialogOpen() || commentsUI?.isSheetOpen?.() || window.LyraFederation?.isCommentSheetOpen?.()) {
      cancelPending();
      lastTap = null;
      return;
    }
    const t = elemOf(ev.target);
    if (!t || !t.closest || t.closest('#msg-menu, #comment-pill, .ctx-menu, [role="menu"]')) {
      cancelPending();
      lastTap = null;
      return;
    }
    if (!$('msg-menu')?.hidden || document.querySelector('.ext-msg-menu:not([hidden])')) {
      cancelPending();
      lastTap = null;
      return;
    }
    const isExt = !!window.LyraFederation?.hasActiveThread?.();
    const box = isExt ? document.querySelector('#ext-thread-view .ext-msg-list') : $('messages');
    if (!box || !box.contains(t)) {
      cancelPending();
      lastTap = null;
      return;
    }
    const validForced = forcedActive && forcedActive.range && validSelectionRange(box, forcedActive.range)
      ? forcedActive : null;
    const active = validForced || activeMsgSelection(box);
    if (active) {
      pendingTap = null;
      lastTap = null;
      if (pointInRects(ev.clientX, ev.clientY, active.rects, SEL_SLOP)) {
        pendingClearTap = null;
        pendingSelTap = {
          pointerId: ev.pointerId,
          x: ev.clientX,
          y: ev.clientY,
          t: ev.ts || Date.now(),
          range: active.range.cloneRange(),
          msgEl: active.msgEl,
          msgId: active.msgId,
          convId: isExt ? null : (S.conv?.id ?? null),
          isExt,
          threadKey: isExt ? (document.getElementById('ext-thread-view')?.dataset?.threadKey || null) : null,
          session: ev.session || S.session,
          navigation: ev.navigation != null ? ev.navigation : S.navigation,
        };
        window.LyraLongPress?.instance?.cancel?.();
        if (isExt) {
          window.LyraFederation?.ensureActiveComments?.();
        } else {
          ensureComments().catch(() => {});
          MOD.lazy?.load('chat-menus').catch(() => {});
        }
      } else {
        pendingSelTap = null;
        pendingClearTap = { pointerId: ev.pointerId, x: ev.clientX, y: ev.clientY, t: ev.ts || Date.now() };
      }
      return;
    }
    pendingSelTap = null;
    pendingClearTap = null;
    const msgEl = t.closest('.msg[data-msg-id]');
    let bodyEl = msgEl ? t.closest('.msg-body') : null;
    const overhangBody = !bodyEl ? bodyUnderSenderOverhang(msgEl, t, ev.clientX, ev.clientY) : null;
    if (overhangBody) bodyEl = overhangBody;
    const tapTime = ev.ts || Date.now();
    const headBoundaryTap2 = !!(
      !bodyEl && msgEl && lastTap && lastTap.msgEl === msgEl && lastTap.isExt === isExt &&
      t.closest('.msg-head, .msg-sender-btn, .msg-avatar-btn') &&
      tapTime - lastTap.t <= DOUBLE_TAP_MS &&
      Math.hypot(ev.clientX - lastTap.x, ev.clientY - lastTap.y) <= DOUBLE_TAP_DIST
    );
    if (headBoundaryTap2) {
      window.LyraLongPress?.instance?.cancel?.();
      suppressHeaderClick = (prevHeaderGuard && prevHeaderGuard.msgEl === msgEl && tapTime <= prevHeaderGuard.until)
        ? prevHeaderGuard
        : { msgEl, until: tapTime + COMPAT_SUPPRESS_MS };
      pendingTap = {
        pointerId: ev.pointerId,
        x: ev.clientX,
        y: ev.clientY,
        t: tapTime,
        msgEl,
        bodyEl: lastTap.bodyEl,
        isExt,
        selectX: lastTap.x,
        selectY: lastTap.y,
      };
      return;
    }
    if (!msgEl || !bodyEl || (!overhangBody && t.closest(EXCLUDED_SEL))) {
      pendingTap = null;
      lastTap = null;
      return;
    }
    const msgId = Number(msgEl.dataset.msgId);
    const hitHighlight = isExt
      ? window.LyraFederation?.hasHighlightAt?.(ev, msgId)
      : commentsUI?.hasHighlightAt?.(ev, msgId);
    if (hitHighlight) {
      pendingTap = null;
      lastTap = null;
      return;
    }
    if (overhangBody) {
      window.LyraLongPress?.instance?.cancel?.();
      suppressHeaderClick = { msgEl, until: tapTime + COMPAT_SUPPRESS_MS };
    } else if (prevHeaderGuard && prevHeaderGuard.msgEl === msgEl && tapTime <= prevHeaderGuard.until) {
      suppressHeaderClick = prevHeaderGuard;
    }
    pendingTap = {
      pointerId: ev.pointerId,
      x: ev.clientX,
      y: ev.clientY,
      t: tapTime,
      msgEl,
      bodyEl,
      isExt,
    };
  }

  function handlePointerUp(ev) {
    if (ev.pointerType !== 'touch') return;
    const nowMs = ev.ts || Date.now();
    if (pendingSelTap && ev.pointerId === pendingSelTap.pointerId) {
      const tap = pendingSelTap;
      pendingSelTap = null;
      if (nowMs - tap.t <= SEL_TAP_MAX_MS && Math.hypot(ev.clientX - tap.x, ev.clientY - tap.y) <= MOVE_PX) {
        armSuppress();
        const seq = ++touchMenuSeq;
        openTouchSelectionMenu(tap, seq);
      }
      return;
    }
    if (pendingClearTap && ev.pointerId === pendingClearTap.pointerId) {
      const tap = pendingClearTap;
      pendingClearTap = null;
      if (nowMs - tap.t <= TAP_MAX_MS && Math.hypot(ev.clientX - tap.x, ev.clientY - tap.y) <= MOVE_PX) {
        const sel = window.getSelection && window.getSelection();
        if (sel && !sel.isCollapsed) sel.removeAllRanges();
      }
      return;
    }
    if (pendingTap && ev.pointerId === pendingTap.pointerId) {
      const tap = pendingTap;
      pendingTap = null;
      if (nowMs - tap.t > TAP_MAX_MS || Math.hypot(ev.clientX - tap.x, ev.clientY - tap.y) > MOVE_PX) {
        lastTap = null;
        return;
      }
      if (lastTap && lastTap.bodyEl === tap.bodyEl &&
          nowMs - lastTap.t <= DOUBLE_TAP_MS &&
          Math.hypot(ev.clientX - lastTap.x, ev.clientY - lastTap.y) <= DOUBLE_TAP_DIST) {
        lastTap = null;
        suppressHeaderClick = null;
        window.LyraLongPress?.instance?.cancel?.();
        const sx = tap.selectX != null ? tap.selectX : ev.clientX;
        const sy = tap.selectY != null ? tap.selectY : ev.clientY;
        if (selectWordAtPoint(tap.bodyEl, sx, sy, tap.isExt) || tap.selectX != null) {
          armSuppress();
        }
      } else if (tap.selectX != null) {
        lastTap = null;
        armSuppress();
      } else {
        lastTap = { x: ev.clientX, y: ev.clientY, t: nowMs, msgEl: tap.msgEl, bodyEl: tap.bodyEl, isExt: tap.isExt };
        suppressHeaderClick = { msgEl: tap.msgEl, until: nowMs + COMPAT_SUPPRESS_MS };
      }
    }
  }

  document.addEventListener('pointerdown', (ev) => handlePointerDown(ev, null), true);
  document.addEventListener('pointermove', (ev) => {
    if (pendingSelTap && ev.pointerId === pendingSelTap.pointerId &&
        Math.hypot(ev.clientX - pendingSelTap.x, ev.clientY - pendingSelTap.y) > MOVE_PX) {
      pendingSelTap = null;
    }
    if (pendingClearTap && ev.pointerId === pendingClearTap.pointerId &&
        Math.hypot(ev.clientX - pendingClearTap.x, ev.clientY - pendingClearTap.y) > MOVE_PX) {
      pendingClearTap = null;
    }
    if (pendingTap && ev.pointerId === pendingTap.pointerId &&
        Math.hypot(ev.clientX - pendingTap.x, ev.clientY - pendingTap.y) > MOVE_PX) {
      pendingTap = null;
      lastTap = null;
    }
  }, true);
  document.addEventListener('pointerup', handlePointerUp, true);

  document.addEventListener('touchend', (ev) => {
    if (suppressTouchEnd) {
      suppressTouchEnd = false;
      if (ev.cancelable) ev.preventDefault();
      return;
    }
    // Order-independent WebKit guard: if touchend precedes pointerup on a matched selection tap
    // or double-tap, cancel default release behavior before Safari collapses selection or zooms.
    const ct = ev.changedTouches && ev.changedTouches[0];
    if (!ct || !ev.cancelable) return;
    const nowMs = Date.now();
    if (pendingSelTap && nowMs - pendingSelTap.t <= SEL_TAP_MAX_MS &&
        Math.hypot(ct.clientX - pendingSelTap.x, ct.clientY - pendingSelTap.y) <= MOVE_PX) {
      ev.preventDefault();
    } else if (pendingTap && lastTap && lastTap.bodyEl === pendingTap.bodyEl &&
        nowMs - pendingTap.t <= TAP_MAX_MS && nowMs - lastTap.t <= DOUBLE_TAP_MS &&
        Math.hypot(ct.clientX - pendingTap.x, ct.clientY - pendingTap.y) <= MOVE_PX &&
        Math.hypot(ct.clientX - lastTap.x, ct.clientY - lastTap.y) <= DOUBLE_TAP_DIST) {
      ev.preventDefault();
    }
  }, { capture: true, passive: false });

  document.addEventListener('touchstart', (ev) => {
    if (ev.touches && ev.touches.length > 1) {
      cancelPending();
      lastTap = null;
      suppressHeaderClick = null;
    }
  }, { capture: true, passive: true });

  for (const type of ['pointercancel', 'touchcancel', 'contextmenu']) {
    document.addEventListener(type, () => {
      cancelPending();
      suppressHeaderClick = null;
      if (type === 'contextmenu') lastTap = null;
    }, true);
  }
  document.addEventListener('scroll', () => {
    if (pendingSelTap || pendingTap) {
      cancelPending();
      lastTap = null;
    }
    suppressHeaderClick = null;
  }, true);
  document.addEventListener('mousedown', (ev) => {
    if (!suppressCompat) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
  }, true);
  document.addEventListener('click', (ev) => {
    if (ev.detail === 0) return;
    if (suppressCompat) {
      clearSuppress();
      ev.preventDefault();
      ev.stopImmediatePropagation();
      return;
    }
    if (suppressHeaderClick) {
      const guard = suppressHeaderClick;
      const t = elemOf(ev.target);
      if (Date.now() > guard.until) {
        suppressHeaderClick = null;
      } else if (t && t.closest('.msg-sender-btn, .msg-avatar-btn') && guard.msgEl.contains(t)) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        return;
      }
    }
  }, true);
  window.addEventListener('blur', () => { cancelPending(); lastTap = null; suppressHeaderClick = null; clearSuppress(); });
  document.addEventListener('visibilitychange', () => { cancelPending(); lastTap = null; suppressHeaderClick = null; clearSuppress(); });

  // Replay early touch events buffered while this module was loading (Task #500).
  function adopt(events) {
    if (!Array.isArray(events) || !events.length) return;
    for (const item of events) {
      if (item.session !== S.session || item.navigation !== S.navigation) continue;
      if (item.kind === 'down') {
        handlePointerDown(item, item.activeSel || null);
      } else if (item.kind === 'up') {
        handlePointerUp(item);
      } else if (item.kind === 'cancel') {
        cancelPending();
        lastTap = null;
      }
    }
  }

  root.LyraTouchSelection = { adopt };
})(window);
