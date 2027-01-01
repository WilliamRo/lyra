// One delegated tooltip for the board, including controls added by live updates.
(() => {
  'use strict';
  const doc = document;
  const hintSelector = '[data-tip], [title]:not(iframe, abbr)';
  const overlays = 'dialog[open], [role="menu"]:not([hidden]), [role="listbox"]:not([hidden])';
  const noHover = matchMedia('(hover: none)');
  const tip = doc.getElementById('lyra-tip') || doc.createElement('div');
  const content = doc.createElement('span');
  const text = doc.createElement('span');
  const key = doc.createElement('kbd');
  tip.id = 'lyra-tip';
  tip.setAttribute('role', 'tooltip');
  tip.hidden = true;
  // Task #258 R5: a modal dialog sits in the top layer, above anything in the body. The tip is a manual popover,
  // shown last so it is on top; without popover support it moves into the open dialog that holds its anchor.
  const layered = typeof tip.showPopover === 'function';
  if (layered) tip.popover = 'manual';
  content.append(text, key);
  tip.replaceChildren(content);
  if (!tip.parentNode) doc.body.append(tip);

  let anchor, described, focusTarget, showTimer, leaveTimer, x, y, touch = false;
  let lastVisible = -Infinity, frame = 0, renderedKey = '';

  function nameOf(el) {
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    return ids.map(id => doc.getElementById(id)?.textContent || '').join(' ').trim()
      || el.getAttribute('aria-label') || el.labels?.[0]?.textContent.trim()
      || el.getAttribute('alt') || el.textContent.trim();
  }
  function migrate(el) {
    if (!el.matches('[title]:not(iframe, abbr)') || !el.dataset) return;
    const value = el.getAttribute('title');
    el.removeAttribute('title');
    el.dataset.tip = value;
    if (value && el.matches('button, a[href], input, select, textarea, [role="button"], [role="img"]') && !nameOf(el)) {
      el.setAttribute('aria-label', value);
    }
  }
  function trigger(el) {
    const node = el?.closest?.(hintSelector);
    if (node) migrate(node);
    return node?.dataset.tip ? node : null;
  }
  function describe(el) {
    if (described === el) return;
    if (described) {
      const ids = (described.getAttribute('aria-describedby') || '').split(/\s+/).filter(id => id && id !== tip.id);
      if (ids.length) described.setAttribute('aria-describedby', ids.join(' '));
      else described.removeAttribute('aria-describedby');
    }
    described = el;
    if (el) {
      const ids = new Set((el.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean));
      el.setAttribute('aria-describedby', [...ids.add(tip.id)].join(' '));
    }
  }
  function hide() {
    clearTimeout(showTimer);
    clearTimeout(leaveTimer);
    cancelAnimationFrame(frame);
    if (!tip.hidden) lastVisible = performance.now();
    if (!tip.hidden) tip.hidden = true;
    if (layered && tip.matches(':popover-open')) tip.hidePopover();
    tip.style.left = tip.style.top = '';
    text.textContent = key.textContent = '';
    renderedKey = '';
    describe(null);
    activeChanges.disconnect();
    anchor = focusTarget = null;
  }
  const clamp = (n, lo, hi) => Math.max(lo, Math.min(n, hi));
  const setStyle = (prop, val) => { if (tip.style.getPropertyValue(prop) !== val) tip.style.setProperty(prop, val); };
  function position(box, sideBox) {
    const root = doc.documentElement;
    const full = tip.classList.contains('full-hint');
    if (full) {
      const room = (sideBox ? root.clientHeight : Math.max(box.top, root.clientHeight - box.bottom)) - 16;
      setStyle('--tip-room', Math.max(0, Math.floor(room)) + 'px');
    }
    let {width: w, height: h} = tip.getBoundingClientRect();
    const cx = box.left + box.width / 2, cy = box.top + box.height / 2;
    let x, y, side;
    if (sideBox && sideBox.right + 8 + w <= root.clientWidth - 8) {
      x = sideBox.right + 8; y = cy - h / 2; side = 'right';
    } else {
      if (full && sideBox) {
        const room = Math.max(box.top, root.clientHeight - box.bottom) - 16;
        setStyle('--tip-room', Math.max(0, Math.floor(room)) + 'px');
        ({width: w, height: h} = tip.getBoundingClientRect());
      }
      x = cx - w / 2; y = box.top - h - 8; side = 'above';
      if (y < 8) { y = box.bottom + 8; side = 'below'; }
    }
    x = clamp(x, 8, root.clientWidth - w - 8);
    y = clamp(y, 8, root.clientHeight - h - 8);
    const lx = x + 'px', ly = y + 'px';
    if (tip.style.left !== lx) tip.style.left = lx;
    if (tip.style.top !== ly) tip.style.top = ly;
    setStyle('--arrow-x', clamp(cx - x, 10, w - 10) + 'px');
    setStyle('--arrow-y', clamp(cy - y, 10, h - 10) + 'px');
    if (tip.dataset.side !== side) tip.dataset.side = side;
  }
  // data-tip-clip: only while the text is clipped, and never over a row whose popover is open (Task #257).
  function unclipped(el) {
    return el.hasAttribute('data-tip-clip') && (!!el.closest('.is-pop-open') ||
      (el.scrollHeight <= el.clientHeight + 1 && el.scrollWidth <= el.clientWidth + 1));
  }
  function blocked() {
    return !anchor?.isConnected || !anchor.dataset.tip || !anchor.getClientRects().length || noHover.matches ||
      unclipped(anchor) || Array.from(doc.querySelectorAll(overlays)).some(el => el.getClientRects().length && !el.contains(anchor));
  }
  function show(switched) {
    if (blocked()) { hide(); return; }
    const label = anchor.dataset.tip.trim();
    const full = anchor.hasAttribute('data-tip-full');
    const clip = anchor.hasAttribute('data-tip-clip');
    const hash = anchor.matches('.md-hash');
    const ref = anchor.matches('.md-msg-ref');
    const shortcut = anchor.getAttribute('aria-keyshortcuts') || '';
    const suffix = ' (' + shortcut + ')';
    const body = shortcut && label.endsWith(suffix) ? label.slice(0, -suffix.length) : label;
    const nextKey = [body, shortcut, +full, +clip, +hash, +ref].join('\0');
    const sameAnchor = !switched && !tip.hidden && nextKey === renderedKey;
    const target = focusTarget || anchor;
    describe(shortcut || body !== nameOf(target) ? target : null);
    if (sameAnchor) return;
    renderedKey = nextKey;
    tip.classList.toggle('full-hint', full);
    tip.classList.toggle('clip-hint', clip);
    tip.classList.toggle('hash-hint', hash);
    tip.classList.toggle('ref-hint', ref);
    if (text.textContent !== body) text.textContent = body;
    if (key.hidden !== !shortcut) key.hidden = !shortcut;
    if (key.textContent !== shortcut) key.textContent = shortcut;
    if (tip.hidden) {
      tip.hidden = false;
      if (layered) tip.showPopover();
      else {
        const host = anchor.closest('dialog[open]') || doc.body;
        if (tip.parentNode !== host) host.append(tip);
      }
      content.scrollTop = 0;
    } else if (switched) {
      content.scrollTop = 0;
    }
    cancelAnimationFrame(frame);
    // Images, fonts and live rows can move the trigger even when nobody scrolls.
    const sidebar = anchor.closest('.conv-list-wrap, #pane-agents');
    const sideTarget = sidebar ? (anchor.closest('.conv-row, .needs-item, .agent-row, .rail-card') || anchor) : null;
    let previous = '';
    function follow() {
      const box = anchor.getBoundingClientRect(), sideBox = sideTarget?.getBoundingClientRect();
      const bounds = [box.x, box.y, box.width, box.height, sideBox?.right].join();
      if (bounds !== previous) { previous = bounds; position(box, sideBox); }
      if (!tip.hidden) frame = requestAnimationFrame(follow);
    }
    follow();
  }
  // Watch overlay visibility and the current hint.
  const activeChanges = new MutationObserver(records => {
    if (blocked()) reanchor();
    else if (!tip.hidden && records.some(r => r.target === anchor)) show();
  });
  function watch() {
    activeChanges.disconnect();
    activeChanges.observe(doc.body, {subtree: true, attributes: true, attributeFilter: ['open', 'hidden']});
    activeChanges.observe(anchor, {attributes: true, attributeFilter: ['data-tip', 'data-tip-full', 'aria-keyshortcuts', 'hidden']});
  }
  function reanchor() {
    if (tip.hidden || anchor.isConnected) return hide();
    anchor = trigger(focusTarget ? (focusTarget = doc.activeElement)
      : typeof doc.elementFromPoint === 'function' && doc.elementFromPoint(x, y));
    if (!anchor) return hide();
    watch();
    show(true);
  }
  function schedule(node, focused) {
    clearTimeout(leaveTimer);
    if (!node || noHover.matches || touch) { hide(); return; }
    if (node === anchor && focused === focusTarget) return;
    if (!tip.hidden && !focused) {
      clearTimeout(showTimer);
      anchor = node;
      focusTarget = null;
      if (blocked()) return hide();
      watch();
      tip.classList.add('is-warm');
      show(true);
      return;
    }
    hide();
    anchor = node;
    focusTarget = focused;
    if (blocked()) return hide();
    watch();
    const delay = focused ? 150 : performance.now() - lastVisible < 800 ? 0 : 450;
    tip.classList.toggle('is-warm', delay === 0);
    showTimer = setTimeout(show, delay);
  }

  doc.querySelectorAll('[title]').forEach(migrate);
  new MutationObserver(records => {
    for (const r of records) {
      if (r.type === 'attributes') { migrate(r.target); continue; }
      for (const n of r.addedNodes) {
        if (n.nodeType !== 1) continue;
        if (n.hasAttribute('title')) migrate(n);
        n.querySelectorAll('[title]').forEach(migrate);
      }
    }
    if (anchor && blocked()) reanchor();
  }).observe(doc.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['title']});

  function trackPointer(e) { x = e.clientX; y = e.clientY; }
  doc.addEventListener('pointermove', trackPointer, {passive: true});
  doc.addEventListener('pointerover', e => {
    trackPointer(e);
    touch = e.pointerType === 'touch';
    schedule(trigger(e.target), null);
  }, {passive: true});
  doc.addEventListener('pointerout', e => {
    if (!anchor || !anchor.contains(e.target) || anchor.contains(e.relatedTarget)) return;
    const next = !tip.hidden && !focusTarget && !touch && !noHover.matches ? trigger(e.relatedTarget) : null;
    if (next && !unclipped(next)) {
      clearTimeout(leaveTimer);
      leaveTimer = setTimeout(hide, 0);
      return;
    }
    hide();
  });
  doc.addEventListener('focusin', e => {
    if (e.target.matches(':focus-visible')) schedule(trigger(e.target), e.target);
  });
  doc.addEventListener('focusout', e => {
    if (focusTarget === e.target) hide();
  });
  doc.addEventListener('keydown', e => {
    touch = false;
    if (e.key === 'Escape' && anchor) {
      const visible = !tip.hidden;
      hide();
      if (visible) { e.preventDefault(); e.stopImmediatePropagation(); }
    }
    if (tip.hidden || !tip.classList.contains('full-hint') || e.target !== anchor ||
        e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || content.scrollHeight <= content.clientHeight) return;
    const page = content.clientHeight;
    const top = {PageDown: content.scrollTop + page, PageUp: content.scrollTop - page,
      Home: 0, End: content.scrollHeight}[e.key];
    if (typeof top === 'number') {
      e.preventDefault(); e.stopImmediatePropagation();
      content.scrollTop = top;
    }
  }, true);
  doc.addEventListener('pointerdown', e => { touch = e.pointerType === 'touch'; hide(); }, true);
  doc.addEventListener('click', hide, true);
  doc.addEventListener('scroll', e => { if (e.target !== content) hide(); }, true);
  window.addEventListener('resize', hide);
  window.addEventListener('lyra:zoom-change', hide);
  window.addEventListener('blur', hide);
  noHover.addEventListener('change', hide);
  window.LyraTooltip = {
    triggerNow(node, focused, px, py) {
      if (typeof px === 'number') { x = px; y = py; }
      touch = false;
      schedule(trigger(node), focused || null);
    },
    hide,
  };
})();
