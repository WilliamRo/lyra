// Touch-only list back. The browser owns scrolling, pinch and any edge gesture it cancels.
(function (root) {
  'use strict';

  // null = idle. Only a locked pointerup can produce a commit. Terminal states
  // ignore further input while the two cards settle.
  function step(s, ev, scale, reduced) {
    const { type, pointerId, clientX: x, clientY: y, timeStamp: t } = ev;
    if (!s) {
      if (type !== 'pointerdown' || ev.pointerType !== 'touch' || !ev.isPrimary || scale > 1.02) return null;
      return { pointerId, x, y, t, dx: 0, peak: 0, last: t, velocity: 0, locked: false };
    }
    if (s.done) return s;
    const finish = commit => s.locked ? { ...s, done: true, commit, ms: reduced ? 0 : 180 } : null;
    if (scale > 1.02 || type === 'pointercancel' || type === 'touchcancel' || type === 'pointerdown') {
      return finish(false);
    }
    if (pointerId !== s.pointerId) return s;
    const dx = x - s.x, dy = Math.abs(y - s.y);
    if (!s.locked) {
      if (type !== 'pointermove' || t - s.t > 400) return null;
      if (Math.max(Math.abs(dx), dy) < 5) return s; // tolerate initial jitter
      if (dx <= 1.5 * dy) return null;
      if (dx < 10) return s;
    }
    // A lift usually repeats the last coordinate. Age out a flick after a pause.
    const velocity = dx === s.dx ? s.velocity : (dx - s.dx) / Math.max(1, t - s.last);
    if (type === 'pointerup') {
      const flick = dx >= 40 && velocity >= .5 && t - s.last <= 100;
      // Ignore finger roll at lift. Measure a reversal from the peak, regardless of sample rate.
      const reversed = s.peak - dx >= 20;
      return finish(!reversed && (dx >= s.width * .35 || flick));
    }
    return { ...s, locked: true, dx, peak: Math.max(s.peak, dx), last: dx === s.dx ? s.last : t, velocity };
  }

  function blocked() {
    return S.ts.open || hasFloatingOverlayOpen() || !root.getSelection()?.isCollapsed ||
      document.querySelector('#pinned-backdrop:not([hidden]), #comment-pill:not([hidden]), ' +
        '.work-pop:not([hidden]), .hash-pop:not([hidden]), [popover]:is(:popover-open)');
  }

  // A joined org's thread (Task #341) offers its header and message list; a Home chat its own surfaces.
  const LOCAL_SURFACE = '#conv-header, #task-strip, #pinned-bar, #messages';
  const REMOTE_SURFACE = '#ext-thread-view .ext-thread-head, #ext-thread-view .ext-thread-scroll';

  const STAGED_PREVIEW_SEL = '.lw-card.is-stage-inline.is-phone-preview:not(.is-expanded):not(.is-floating):not(.is-staged):not(.is-dock)';
  const BLOCKED_WIDGET_SEL = 'input, textarea, select, [contenteditable], .lw-menu, .lw-min-tray, ' +
    '.lw-card:not(.is-phone-preview), .lw-card:is(.is-expanded, .is-floating, .is-staged, .is-dock)';

  function resolveTarget(el) {
    const staged = el?.closest?.(STAGED_PREVIEW_SEL);
    if (!staged) return el;
    if (el.closest('input, textarea, select, [contenteditable], .lw-menu')) return null;
    const anc = staged._lw?.inlineAnchor;
    return (anc && anc.isConnected) ? anc : null;
  }

  function surface(el, remote) {
    if (!el || !el.closest?.(remote ? REMOTE_SURFACE : LOCAL_SURFACE) ||
        el.closest(BLOCKED_WIDGET_SEL)) return false;    // Task #351 / #459: interactive widgets own their gestures; phone previews swipe
    // Even at scrollLeft = 0 the nested scroller owns the entire gesture.
    for (; el && !el.matches('.conv-view'); el = el.parentElement) {
      if (el.scrollWidth > el.clientWidth + 1 && /^(auto|scroll)$/.test(getComputedStyle(el).overflowX)) return false;
    }
    return !!el;
  }

  let installed = false;
  function install() {
    if (installed) return;
    installed = true;
    const grid = document.querySelector('.chats');
    const view = grid.querySelector('.conv-view');
    const list = grid.querySelector('.conv-list-wrap');
    const scale = () => root.visualViewport?.scale || 1;
    let drag = null, frame = 0, timer = 0, suppressUntil = 0;
    // Joined threads clear S.conv. Their gesture holds the {org, chat, mount} it started on instead.
    const fed = () => root.LyraFederation;
    const remoteToken = () => (!S.conv && fed()?.swipeThreadToken?.()) || null;

    function sameChat() {
      if (!drag) return !!S.conv || !!remoteToken();
      if (drag.remote) return !!fed()?.sameThreadToken?.(remoteToken(), drag.remote);
      return !!S.conv && drag.chat === S.conv && drag.chatId === S.conv.id;
    }

    function current() {
      return grid.classList.contains('swipe-ready') && !mqWide.matches && scale() <= 1.02 && sameChat() &&
        currentTab() === 'chats' && grid.dataset.view === 'thread' &&
        !$('main').hidden && !document.hidden;
    }

    function notifySwipeSync(settling) {
      root.dispatchEvent(new CustomEvent('lyra:swipe-sync', { detail: { swiping: !!drag?.locked, settling: !!settling } }));
    }

    function reset() {
      clearTimeout(timer);
      cancelAnimationFrame(frame);
      const wasLocked = !!drag?.locked;
      if (wasLocked) {
        if (view.hasPointerCapture(drag.pointerId)) view.releasePointerCapture(drag.pointerId);
        grid.classList.remove('is-swiping', 'is-settling');
        for (const prop of ['--swipe-x', '--swipe-shade', '--swipe-time']) grid.style.removeProperty(prop);
        list.inert = false;
      }
      drag = null;
      if (wasLocked) notifySwipeSync(false);
    }

    function ready() {
      const enabled = !mqWide.matches && scale() <= 1.02 &&
        !document.documentElement.classList.contains('is-viewport-zoomed');
      grid.classList.toggle('swipe-ready', enabled);
      if (!enabled) reset();
    }

    function paint(x) {
      const offset = Math.max(0, Math.min(x, drag.width));
      grid.style.setProperty('--swipe-x', offset + 'px');
      grid.style.setProperty('--swipe-shade', String(.2 * (1 - offset / drag.width)));
      notifySwipeSync(grid.classList.contains('is-settling'));
    }

    function tick() {
      if (!current()) return reset();
      if (!drag.done) paint(drag.dx);
      frame = requestAnimationFrame(tick);
    }

    function settle() {
      suppressUntil = performance.now() + 500;
      const end = () => {
        const back = drag.commit && current() && !blocked();
        const remote = drag.remote;
        reset();
        if (!back) return;
        if (remote) fed()?.swipeCloseThread?.(remote);
        else goBackToList();
      };
      if (!drag.ms) return end();
      grid.style.setProperty('--swipe-time', drag.ms + 'ms');
      grid.classList.add('is-settling');
      paint(drag.commit ? drag.width : 0);
      timer = setTimeout(end, drag.ms);
    }

    function track(ev) {
      if (!drag) return;
      if (drag.done) {
        if (drag.commit && (ev.type === 'touchcancel' || ev.type === 'pointercancel')) reset();
        return;
      }
      if (!current()) return reset();
      const wasLocked = drag.locked;
      drag = step(drag, ev, scale(), reducedMotion());
      if (!drag) return reset();
      if (drag.done) return settle();
      if (!wasLocked && drag.locked) {
        if (blocked()) return reset();
        try { view.setPointerCapture(drag.pointerId); } catch (_) { return reset(); }
        root.LyraLongPress?.instance?.cancel();
        list.inert = true;
        grid.classList.add('is-swiping');
        tick();
      }
    }

    function down(ev) {
      if (drag) return track(ev);
      suppressUntil = 0;
      if (ev.pointerType !== 'touch' || !ev.isPrimary) return;
      const target = resolveTarget(ev.target);
      if (!target || !view.contains(target)) return;
      const remote = remoteToken();
      if (!current() || !surface(target, !!remote) || blocked()) return;
      drag = step(null, ev, scale());
      if (drag) {
        drag.width = view.offsetWidth;
        if (remote) drag.remote = remote;
        else {
          drag.chat = S.conv;
          drag.chatId = S.conv.id;
        }
      }
    }

    function suppress(ev) {
      if (drag?.locked || (ev.detail && performance.now() < suppressUntil)) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
    }

    // Observe starts before outside-tap handlers can dismiss a blocking menu.
    root.addEventListener('pointerdown', down, true);
    document.addEventListener('touchstart', ev => {
      if (drag && !drag.done && ev.touches.length > 1) track({ type: 'touchcancel' });
    }, { capture: true, passive: true });
    for (const type of ['pointermove', 'pointerup', 'pointercancel', 'touchcancel']) {
      document.addEventListener(type, track, true);
    }
    view.addEventListener('lostpointercapture', ev => {
      if (ev.target === view && drag?.locked && !drag.done && ev.pointerId === drag.pointerId) reset();
    });
    root.addEventListener('mousedown', suppress, true);
    root.addEventListener('click', suppress, true);
    for (const type of ['blur', 'pagehide', 'popstate']) root.addEventListener(type, reset);
    document.addEventListener('visibilitychange', reset);
    new MutationObserver(() => {
      if (drag && !current()) reset();
    }).observe(grid, { attributes: true, attributeFilter: ['data-view'] });
    mqWide.addEventListener('change', ready);
    root.visualViewport?.addEventListener('resize', ready);
    root.addEventListener('lyra:zoom-change', ready);
    ready();
  }

  root.LyraChatSwipe = { step, install };
})(typeof window !== 'undefined' ? window : globalThis);
