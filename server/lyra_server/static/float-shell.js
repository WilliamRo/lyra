// Native-content window. Never re-parent an iframe through this shell.
(function (root) {
  'use strict';
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));
  function place(bounds, anchor, w, h) {
    const {left, top, right, bottom} = bounds;
    const a = anchor || {left: right, top, right, bottom: top};
    const choices = [[a.right + 12, a.top], [a.left - w - 12, a.top],
      [a.left, a.bottom + 12], [a.left, a.top - h - 12]];
    let best, cost = Infinity;
    for (const [x, y] of choices) {
      const l = clamp(x, left, right - w), t = clamp(y, top, bottom - h);
      const overlap = Math.max(0, Math.min(l + w, a.right + 12) - Math.max(l, a.left - 12))
        * Math.max(0, Math.min(t + h, a.bottom + 12) - Math.max(t, a.top - 12));
      if (overlap < cost) { best = {x: l, y: t}; cost = overlap; }
      if (!cost) break;
    }
    return best;
  }

  // Run at window capture, before the board's document-level Tab shortcuts.
  function cycleTab(container, e) {
    if (e.key !== 'Tab' || e.altKey || e.ctrlKey || e.metaKey || e.defaultPrevented ||
        e.isComposing || e.keyCode === 229 || e.target.matches?.('textarea[aria-activedescendant]')) return;
    const all = Array.from(container.querySelectorAll('button, textarea, input, select, summary, a[href], [tabindex]'))
      .filter(n => n.tabIndex >= 0 && !n.matches(':disabled') && !n.closest('[inert],[hidden],[aria-hidden="true"]')
        && n.getClientRects().length && root.getComputedStyle(n).visibility === 'visible');
    e.preventDefault(); e.stopImmediatePropagation();
    if (!all.length) return;
    const i = all.indexOf(container.ownerDocument.activeElement);
    const next = i < 0 ? (e.shiftKey ? all.length - 1 : 0) : (i + (e.shiftKey ? -1 : 1) + all.length) % all.length;
    all[next].focus({preventScroll: true});
    all[next].scrollIntoView({block: 'nearest', inline: 'nearest'});
  }

  function createFloat({title, body, minW = 300, minH = 240, persistKey, onClose, stepOut, composer, onMove, onLayout, overWidget}) {
    const doc = body.ownerDocument;
    const shell = doc.createElement('dialog');
    shell.className = 'float-shell';
    shell.setAttribute('aria-label', title);
    const header = doc.createElement('header');
    const headerLeft = doc.createElement('div');
    headerLeft.className = 'float-head-left';
    const label = doc.createElement('strong');
    label.textContent = title;
    headerLeft.append(label);
    const headerActions = doc.createElement('div');
    headerActions.className = 'float-head-actions';
    const close = doc.createElement('button'), grip = doc.createElement('button');
    close.type = 'button';
    close.className = 'quiet ctl-face float-close';
    close.setAttribute('aria-label', 'Close comments');
    close.setAttribute('title', 'Close');
    close.textContent = '\u00d7';
    headerActions.append(close);
    grip.type = 'button';
    grip.className = 'float-grip';
    grip.setAttribute('aria-label', 'Resize with arrow keys');
    header.tabIndex = -1;
    header.append(headerLeft, headerActions);
    shell.append(header, body, grip);
    doc.body.append(shell);
    // Let native board overlays keep their own positioning and keyboard handlers.
    // Promote only existing, visible menus. A closed popover is display:none,
    // so restore the original attribute state as soon as the menu closes.
    const promoted = new Set();
    const layers = '.ctx-menu, #toasts';
    function demote(n) {
      if (n.matches(':popover-open')) n.hidePopover();
      n.removeAttribute('popover');
      n.classList.remove('float-overlay');
      promoted.delete(n);
    }
    function keepOverlaysAbove(raise = false) {
      for (const n of promoted) {
        if (raise || !n.isConnected || n.hidden || !n.children.length) demote(n);
      }
      for (const n of doc.querySelectorAll(layers)) {
        if (n.hidden || !n.children.length || n.hasAttribute('popover') || !n.getClientRects().length) continue;
        n.classList.add('float-overlay');
        n.setAttribute('popover', 'manual');
        n.showPopover();
        promoted.add(n);
      }
    }
    const ac = new AbortController();
    const listen = (el, type, f, capture = false) => el?.addEventListener(type, f, {capture, signal: ac.signal});
    const vv = root.visualViewport;
    let rect = {w: 380, h: 420}, anchor, trigger, manual = false, phone, drag, suspended, opened = false;
    try {
      const size = JSON.parse(root.sessionStorage.getItem(persistKey));
      if (size && Number.isFinite(size.w) && Number.isFinite(size.h)) rect = {w: size.w, h: size.h};
    } catch (_) {}
    function remember() {
      try { root.sessionStorage.setItem(persistKey, JSON.stringify({w: rect.w, h: rect.h})); } catch (_) {}
    }
    function bounds() {
      const x = vv?.offsetLeft || 0, y = vv?.offsetTop || 0;
      const style = root.getComputedStyle(shell);
      const safe = side => parseFloat(style.getPropertyValue('--float-' + side)) || 0;
      const left = x + safe('left'), top = y + safe('top');
      const right = x + (vv?.width || root.innerWidth) - safe('right');
      let bottom = y + (vv?.height || root.innerHeight) - safe('bottom');
      const bar = (composer?.() || doc.getElementById('composer'))?.getBoundingClientRect();
      if (!phone && bar?.height && bar.top > top + minH && bar.top < bottom) bottom = bar.top - 6;
      return {left, right, top, bottom};
    }
    function hide() {
      if (shell.open) shell.close();
      if (shell.matches(':popover-open')) shell.hidePopover();
    }
    function layout() {
      if (!opened) return;
      onMove?.();
      const narrow = root.innerWidth < 640;
      const exp = doc.querySelector('.lw-card.is-expanded');
      const blocked = narrow && !!exp && !(overWidget && overWidget(exp));
      if (phone !== narrow || suspended !== blocked) {
        const focused = shell.contains(doc.activeElement) ? doc.activeElement : null;
        hide();
        phone = narrow;
        suspended = blocked;
        shell.toggleAttribute('data-phone', phone);
        if (phone) shell.removeAttribute('popover');
        else shell.setAttribute('popover', 'manual');
        if (!blocked) {
          if (phone) { header.autofocus = true; shell.showModal(); header.autofocus = false; }
          else shell.showPopover();
          if (focused?.getClientRects().length) focused.focus({preventScroll: true});
        }
      }
      if (blocked) return;
      const b = bounds();
      const w = b.right - b.left, h = b.bottom - b.top;
      let r = {w, h, x: b.left, y: b.top};
      if (!phone) {
        rect.w = clamp(rect.w, Math.min(w, minW), w);
        rect.h = clamp(rect.h, Math.min(h, minH), h);
        if (rect.x == null) Object.assign(rect, place(b, anchor, rect.w, rect.h));
        rect.x = clamp(rect.x, b.left, b.right - rect.w);
        rect.y = clamp(rect.y, b.top, b.bottom - rect.h);
        r = rect;
      }
      Object.assign(shell.style, {left: r.x + 'px', top: r.y + 'px', width: r.w + 'px', height: r.h + 'px'});
      onLayout?.();
    }
    function closeWindow(restore = true) {
      if (!opened) return;
      opened = false;
      onMove?.();
      ac.abort();
      observer.disconnect();
      promoted.forEach(demote);
      ro?.disconnect();
      hide();
      shell.remove();
      if (restore && trigger?.isConnected) trigger.focus({preventScroll: true});
      onClose?.();
    }
    function track(el, resize) {
      listen(el, 'pointerdown', e => {
        if (phone || !e.isPrimary || e.button !== 0 || (!resize && e.target.closest('button,input,select,a'))) return;
        e.preventDefault();
        onMove?.();
        el.setPointerCapture(e.pointerId);
        drag = {...rect, id: e.pointerId, sx: e.clientX, sy: e.clientY};
      });
      listen(el, 'pointermove', e => {
        if (!drag || drag.id !== e.pointerId || phone) return;
        const x = e.clientX - drag.sx, y = e.clientY - drag.sy;
        manual = true;
        if (resize) {
          const b = bounds();
          rect.w = Math.min(b.right - rect.x, drag.w + x);
          rect.h = Math.min(b.bottom - rect.y, drag.h + y);
        } else { rect.x = drag.x + x; rect.y = drag.y + y; }
        layout();
      });
      listen(el, 'lostpointercapture', () => { drag = null; if (resize) remember(); });
    }
    track(grip, true);
    track(header, false);
    listen(grip, 'keydown', e => {
      const moves = {ArrowRight: [16, 0], ArrowLeft: [-16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16]};
      const v = moves[e.key];
      if (!v) return;
      e.preventDefault();
      onMove?.();
      rect.w += v[0]; rect.h += v[1]; manual = true;
      layout(); remember();
    });
    listen(shell, 'pointerdown', () => {
      if (phone || !shell.matches(':popover-open') || shell.querySelector('[role=listbox]:popover-open, [role=menu]:popover-open, #comment-mention-list')) return;
      const ae = doc.activeElement;
      shell.hidePopover();
      shell.showPopover();
      keepOverlaysAbove(true);
      if (shell.contains(ae) && doc.activeElement !== ae) ae.focus({preventScroll: true});
    }, true);
    listen(close, 'click', () => closeWindow());
    listen(shell, 'cancel', e => { e.preventDefault(); if (!stepOut?.()) closeWindow(); });
    listen(root, 'keydown', e => {
      if (suspended || e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
      if (!shell.contains(e.target) && e.target !== trigger && e.target !== doc.body) return;
      if (doc.querySelector('dialog[open]:not(.float-shell), .ctx-menu.float-overlay:popover-open')) return;
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopImmediatePropagation();
        if (!stepOut?.()) closeWindow();
      } else if (!shell.querySelector('[role="menu"]:popover-open, [role="listbox"]:popover-open')) {
        cycleTab(shell, e);
      }
    }, true);
    listen(root, 'resize', layout);
    listen(vv, 'resize', layout);
    listen(vv, 'scroll', layout);
    listen(root, 'lyra:kb', layout);
    const ro = root.ResizeObserver && new ResizeObserver(layout);
    const bar = composer?.() || doc.getElementById('composer');
    if (bar) ro?.observe(bar);
    const observer = new MutationObserver(entries => {
      if (entries.some(e => e.target.classList?.contains('lw-card') ||
          Array.from(e.removedNodes).some(n => n.matches?.('.lw-card.is-expanded')))) layout();
      if (entries.some(e => e.target.matches?.(layers) ||
          Array.from(e.addedNodes).some(n => n.matches?.(layers))) ||
          Array.from(promoted).some(n => !n.isConnected)) keepOverlaysAbove();
    });
    observer.observe(doc.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'hidden']});
    return {shell, header, headerLeft, headerActions, closeBtn: close, close: closeWindow, show(at, back) {
      trigger = back || trigger; anchor = at;
      if (!manual) rect.x = null;
      opened = true; layout(); keepOverlaysAbove(true);
      if (!suspended) header.focus({preventScroll: true});
    }};
  }
  root.LyraFloatShell = {createFloat, place, cycleTab};
})(typeof window === 'undefined' ? globalThis : window);
