// Lyra chat-tabs-drag.js: pointer drag-to-reorder with edge auto-scroll and keyboard navigation/reorder for #chat-tabs.
// Lazy since Task #500: loads on first tab drag, tab keyboard navigation or desktop idle.
(function (root) {
  'use strict';

  function announceChatTabMove(title, index, total) {
    const st = $('chat-tabs-status');
    if (st) st.textContent = `${title} moved to position ${index + 1} of ${total}`;
  }

  function cleanupChatTabDrag(drag) {
    if (!drag) return;
    if (drag.rafId) cancelAnimationFrame(drag.rafId);
    window.removeEventListener('pointermove', onChatTabDragMove);
    window.removeEventListener('pointerup', onChatTabDragEnd);
    window.removeEventListener('pointercancel', onChatTabDragCancel);
    window.removeEventListener('keydown', onChatTabDragKey, true);
    window.removeEventListener('blur', onChatTabDragCancel);
    try { drag.li.releasePointerCapture?.(drag.pointerId); } catch (_e) { /* ignore */ }
    const listEl = $('chat-tabs-list');
    if (listEl) listEl.classList.remove('is-reordering');
    drag.li.classList.remove('is-dragging');
    for (const it of drag.items) it.el.style.transform = '';
  }

  function cancelChatTabDrag(rerender = true) {
    if (!chatTabDrag) return;
    const drag = chatTabDrag;
    const wasActive = drag.active;
    chatTabDrag = null;
    cleanupChatTabDrag(drag);
    if (wasActive) suppressChatTabClickUntil = Date.now() + 250;
    if (rerender && (wasActive || chatTabsRenderPending)) renderChatTabs();
  }

  function updateChatTabDragLayout(drag) {
    const listEl = $('chat-tabs-list');
    if (!listEl || !drag.active) return;
    const deltaX = (drag.lastX - drag.startX) / (drag.scale || viewportScale()) + (listEl.scrollLeft - drag.startScrollLeft);
    const clamped = Math.max(drag.minDelta, Math.min(drag.maxDelta, deltaX));
    drag.li.style.transform = `translate3d(${clamped}px, 0, 0)`;
    const dragLeft = drag.origLeft + clamped;
    const dragRight = dragLeft + drag.origWidth;
    let target = drag.origIdx;
    if (clamped > 0) {
      for (let i = drag.origIdx + 1; i < drag.items.length; i++) {
        if (dragRight > drag.items[i].left + drag.items[i].width / 2) target = i;
      }
    } else if (clamped < 0) {
      for (let i = drag.origIdx - 1; i >= 0; i--) {
        if (dragLeft < drag.items[i].left + drag.items[i].width / 2) target = i;
      }
    }
    drag.curIdx = target;
    for (let i = 0; i < drag.items.length; i++) {
      if (i === drag.origIdx) continue;
      let shift = 0;
      if (target > drag.origIdx && i > drag.origIdx && i <= target) shift = -drag.slotStride;
      else if (target < drag.origIdx && i >= target && i < drag.origIdx) shift = drag.slotStride;
      drag.items[i].el.style.transform = shift ? `translate3d(${shift}px, 0, 0)` : '';
    }
  }

  function tickChatTabAutoScroll() {
    const drag = chatTabDrag;
    if (!drag || !drag.active || !drag.autoScrollDir) {
      if (drag) drag.rafId = 0;
      return;
    }
    const listEl = $('chat-tabs-list');
    if (!listEl) { drag.rafId = 0; return; }
    const maxScroll = Math.max(0, listEl.scrollWidth - listEl.clientWidth);
    const next = Math.max(0, Math.min(maxScroll, listEl.scrollLeft + drag.autoScrollDir * 8));
    if (next === listEl.scrollLeft) {
      drag.autoScrollDir = 0;
      drag.rafId = 0;
      return;
    }
    listEl.scrollLeft = next;
    updateChatTabDragLayout(drag);
    drag.rafId = requestAnimationFrame(tickChatTabAutoScroll);
  }

  function updateChatTabAutoScroll(drag, clientX) {
    const listEl = $('chat-tabs-list');
    if (!listEl || listEl.scrollWidth <= listEl.clientWidth) {
      drag.autoScrollDir = 0;
      return;
    }
    const r = listEl.getBoundingClientRect();
    const edge = 36;
    const maxScroll = listEl.scrollWidth - listEl.clientWidth;
    if (clientX < r.left + edge && listEl.scrollLeft > 0) drag.autoScrollDir = -1;
    else if (clientX > r.right - edge && listEl.scrollLeft < maxScroll) drag.autoScrollDir = 1;
    else drag.autoScrollDir = 0;
    if (drag.autoScrollDir && !drag.rafId) drag.rafId = requestAnimationFrame(tickChatTabAutoScroll);
  }

  function activateDrag(drag) {
    const listEl = $('chat-tabs-list');
    if (!listEl) { cancelChatTabDrag(false); return false; }
    const nodes = Array.from(listEl.querySelectorAll('.chat-tab'));
    const origIdx = nodes.indexOf(drag.li);
    if (origIdx === -1 || nodes.length < 2) { cancelChatTabDrag(false); return false; }
    const scrollLeft = listEl.scrollLeft;
    const sc = viewportScale();
    drag.scale = sc;
    drag.items = nodes.map((el) => {
      const r = el.getBoundingClientRect();
      return { el, key: el.dataset.tabKey, left: r.left / sc + scrollLeft, width: r.width / sc };
    });
    const gap = drag.items.length > 1 ? Math.max(0, drag.items[1].left - (drag.items[0].left + drag.items[0].width)) : 4;
    drag.origIdx = origIdx;
    drag.curIdx = origIdx;
    drag.origLeft = drag.items[origIdx].left;
    drag.origWidth = drag.items[origIdx].width;
    drag.slotStride = drag.origWidth + gap;
    drag.startScrollLeft = scrollLeft;
    const first = drag.items[0];
    const last = drag.items[drag.items.length - 1];
    drag.minDelta = first.left - drag.origLeft;
    drag.maxDelta = (last.left + last.width) - (drag.origLeft + drag.origWidth);
    drag.active = true;
    listEl.classList.add('is-reordering');
    drag.li.classList.add('is-dragging');
    try { drag.li.setPointerCapture?.(drag.pointerId); } catch (_e) { /* ignore */ }
    return true;
  }

  function onChatTabDragMove(ev) {
    const drag = chatTabDrag;
    if (!drag || ev.pointerId !== drag.pointerId) return;
    drag.lastX = ev.clientX;
    if (!drag.active) {
      if (Math.abs(ev.clientX - drag.startX) < 6) return;
      if (!activateDrag(drag)) return;
    }
    ev.preventDefault();
    updateChatTabAutoScroll(drag, ev.clientX);
    updateChatTabDragLayout(drag);
  }

  function onChatTabDragEnd(ev) {
    const drag = chatTabDrag;
    if (!drag || ev.pointerId !== drag.pointerId) return;
    const wasActive = drag.active;
    const key = drag.key;
    const origIdx = drag.origIdx;
    const targetIdx = drag.curIdx;
    const targetKey = drag.items[targetIdx]?.key || null;
    chatTabDrag = null;
    cleanupChatTabDrag(drag);
    if (!wasActive) return;
    suppressChatTabClickUntil = Date.now() + 250;
    if (targetIdx !== origIdx && chatTabs && targetKey) {
      const dest = chatTabs.indexOf(targetKey);
      if (dest !== -1) chatTabs.move(key, dest);
    }
    renderChatTabs();
  }

  function onChatTabDragCancel() {
    cancelChatTabDrag(true);
  }

  function onChatTabDragKey(ev) {
    if (ev.key === 'Escape' && chatTabDrag) {
      if (chatTabDrag.active) {
        ev.preventDefault();
        ev.stopPropagation();
      }
      cancelChatTabDrag(true);
    }
  }

  function startPointerDrag(pointerId, key, li, startX, lastX) {
    cancelChatTabDrag(false);
    chatTabDrag = {
      pointerId,
      key,
      li,
      startX,
      lastX,
      active: false,
      origIdx: -1,
      curIdx: -1,
      origLeft: 0,
      origWidth: 0,
      slotStride: 0,
      minDelta: 0,
      maxDelta: 0,
      startScrollLeft: 0,
      items: [],
      rafId: 0,
      autoScrollDir: 0,
    };
    window.addEventListener('pointermove', onChatTabDragMove);
    window.addEventListener('pointerup', onChatTabDragEnd);
    window.addEventListener('pointercancel', onChatTabDragCancel);
    window.addEventListener('keydown', onChatTabDragKey, true);
    window.addEventListener('blur', onChatTabDragCancel);
  }

  function adoptPointer(buf) {
    if (!buf || buf.cancelled || !canUseChatTabs() || !chatTabs || chatTabs.size() < 2) return;
    const listEl = $('chat-tabs-list');
    const li = buf.li?.isConnected ? buf.li : listEl?.querySelector(`.chat-tab[data-tab-key="${CSS.escape(buf.key)}"]`);
    if (!li) return;
    startPointerDrag(buf.pointerId, buf.key, li, buf.startX, buf.lastX);
    if (Math.abs(buf.lastX - buf.startX) >= 6 && activateDrag(chatTabDrag)) {
      updateChatTabAutoScroll(chatTabDrag, buf.lastX);
      updateChatTabDragLayout(chatTabDrag);
    }
    if (buf.released) onChatTabDragEnd({ pointerId: buf.pointerId });
  }

  function handleKey(ev) {
    const nav = $('chat-tabs');
    if (ev.altKey && ev.shiftKey && !ev.ctrlKey && !ev.metaKey && (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight')) {
      const tabEl = ev.target?.closest?.('.chat-tab');
      if (!tabEl || !chatTabs) return;
      const key = tabEl.dataset.tabKey;
      const listEl = $('chat-tabs-list');
      const renderedKeys = Array.from(listEl.querySelectorAll('.chat-tab')).map((el) => el.dataset.tabKey);
      const curIdx = renderedKeys.indexOf(key);
      const nextIdx = curIdx + (ev.key === 'ArrowRight' ? 1 : -1);
      if (ev.preventDefault) ev.preventDefault();
      if (curIdx === -1 || nextIdx < 0 || nextIdx >= renderedKeys.length) return;
      const title = tabEl.querySelector('.chat-tab-title')?.textContent || '';
      const dest = chatTabs.indexOf(renderedKeys[nextIdx]);
      if (dest !== -1 && chatTabs.move(key, dest)) {
        renderChatTabs();
        announceChatTabMove(title, nextIdx, renderedKeys.length);
      }
      return;
    }
    if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
    const openBtn = ev.target?.closest?.('.chat-tab-open');
    if ((ev.key === 'Delete' || ev.key === 'Backspace') && openBtn) {
      const key = openBtn.closest('.chat-tab')?.dataset.tabKey;
      if (key) { if (ev.preventDefault) ev.preventDefault(); closeChatTab(key, true); }
      return;
    }
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) return;
    const items = Array.from(nav.querySelectorAll('.ct-nav-btn:not(:disabled), .chat-tab-open'));
    if (!items.length) return;
    const i = items.indexOf(ev.target);
    if (i === -1) return;
    if (ev.preventDefault) ev.preventDefault();
    if (ev.key === 'Home') items[0].focus();
    else if (ev.key === 'End') items[items.length - 1].focus();
    else items[(i + (ev.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length].focus();
  }

  $('chat-tabs-list').addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 || !canUseChatTabs() || !chatTabs || chatTabs.size() < 2) return;
    if (ev.target?.closest?.('.chat-tab-close, .ct-nav, .ct-nav-btn')) return;
    const li = ev.target?.closest?.('.chat-tab');
    if (!li || !li.dataset.tabKey) return;
    startPointerDrag(ev.pointerId, li.dataset.tabKey, li, ev.clientX, ev.clientX);
  });
  $('chat-tabs').addEventListener('keydown', handleKey);

  root.LyraChatTabsDrag = {
    cancel: cancelChatTabDrag,
    adoptPointer,
    handleKey,
  };
})(window);
