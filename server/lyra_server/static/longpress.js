// Lyra longpress.js: touch long-press bridge that dispatches cancelable contextmenu events.
// Covers menu-bearing surfaces on touch devices without hijacking inputs, links, content images,
// active text selections, or scrolling, and deduplicates against native Android contextmenu.
(function (root) {
  'use strict';

  var HOLD_MS = 480;
  var MOVE_PX = 10;
  var NATIVE_SUPPRESS_MS = 350;
  var CLICK_SUPPRESS_MS = 1000;

  var ATTACH_TARGET_SELECTOR = '.image-strip img, .staged-image img, .staged-image .staged-uploading, .md-att-ref';

  var MENU_SELECTOR = [
    '.conv-main[aria-haspopup="menu"]',
    '.agent-main',
    '.agent-work',
    '.rail-card[data-host]',
    '.pool-member',
    '[data-agent-avatar-id]',
    '.msg[data-msg-id]',
    '.md-hash',
    '.md-att-ref',
    '.image-strip img',
    '.staged-image img',
    '.staged-image .staged-uploading',
    '.proj-mem-row[data-memory-id]',
  ].join(', ');

  var EXCLUDED_SELECTOR = 'input, textarea, select, [contenteditable], [contenteditable="true"], a[href], img, .roster-grip, #pane-agents.is-reorder-mode, #pane-agents.is-reorder-mode *, .atrium-bar, .atrium-bar *, .atrium-pop, .atrium-pop *';

  function hasTextSelection(win) {
    var sel = win && win.getSelection && win.getSelection();
    return !!(sel && !sel.isCollapsed);
  }

  function isExcludedTarget(el) {
    if (!el || !el.closest) return true;
    if (el.closest('.ctx-menu, [role="menu"]')) return true;
    if (el.closest(ATTACH_TARGET_SELECTOR)) return false;
    if (el.closest(EXCLUDED_SELECTOR)) return true;
    return false;
  }

  function install(doc, win, opts) {
    var d = doc || document;
    var w = win || window;
    var o = opts || {};
    var holdMs = Number(o.holdMs) || HOLD_MS;
    var movePx = Number(o.movePx) || MOVE_PX;
    var nativeSuppressMs = Number(o.nativeSuppressMs) || NATIVE_SUPPRESS_MS;
    var clickSuppressMs = Number(o.clickSuppressMs) || CLICK_SUPPRESS_MS;

    var press = null;
    var inSynthetic = false;
    var suppressNativeUntil = 0;
    var suppressRelease = false;
    var suppressReleaseTimer = null;

    function clearReleaseSuppression() {
      suppressRelease = false;
      if (suppressReleaseTimer) {
        w.clearTimeout(suppressReleaseTimer);
        suppressReleaseTimer = null;
      }
    }

    function armReleaseSuppression() {
      clearReleaseSuppression();
      suppressRelease = true;
      suppressReleaseTimer = w.setTimeout(function () {
        suppressRelease = false;
        suppressReleaseTimer = null;
      }, clickSuppressMs);
    }

    function cancelPress() {
      if (press) {
        w.clearTimeout(press.timer);
        press = null;
      }
    }

    function resolveLiveTarget(target, x, y, msgId) {
      if (target && target.isConnected) return target;
      if (!d.elementFromPoint) return null;
      var live = d.elementFromPoint(x, y);
      if (!live || !live.isConnected || isExcludedTarget(live) || !live.closest(MENU_SELECTOR)) return null;
      if (msgId) {
        var liveMsg = live.closest('.msg[data-msg-id]');
        if (!liveMsg || liveMsg.getAttribute('data-msg-id') !== msgId) return null;
      }
      return live;
    }

    function fire(state) {
      press = null;
      var target = resolveLiveTarget(state.target, state.x, state.y, state.msgId);
      if (!target) return;
      if (hasTextSelection(w)) return;
      var ev = new w.MouseEvent('contextmenu', {
        bubbles: true,
        cancelable: true,
        view: w,
        clientX: state.x,
        clientY: state.y,
        button: 2,
        buttons: 2,
      });
      inSynthetic = true;
      var notCancelled = true;
      try {
        notCancelled = target.dispatchEvent(ev);
      } finally {
        inSynthetic = false;
      }
      if (!notCancelled) {
        suppressNativeUntil = Date.now() + nativeSuppressMs;
        armReleaseSuppression();
      }
    }

    function startPress(ev, startedAt) {
      // A fresh tap/click begins: never block the user's next tap on a menu item or outside dismiss.
      clearReleaseSuppression();
      if (ev.pointerType !== 'touch') {
        cancelPress();
        return;
      }
      if (!ev.isPrimary || press) {
        // Multi-touch cancels any pending long-press.
        cancelPress();
        return;
      }
      var msgId = ev.msgId || (ev.target && ev.target.closest && ev.target.closest('.msg[data-msg-id]') && ev.target.closest('.msg[data-msg-id]').getAttribute('data-msg-id')) || null;
      var target = startedAt != null ? resolveLiveTarget(ev.target, ev.clientX, ev.clientY, msgId) : ev.target;
      if (!target || !target.isConnected || !target.closest || isExcludedTarget(target)) return;
      if (hasTextSelection(w)) return;
      if (!target.closest(MENU_SELECTOR)) return;
      var elapsed = startedAt != null ? Math.max(0, Date.now() - startedAt) : 0;
      var remaining = Math.max(0, holdMs - elapsed);
      var state = {
        pointerId: ev.pointerId,
        target: target,
        msgId: msgId,
        x: ev.clientX,
        y: ev.clientY,
        timer: null,
      };
      state.timer = w.setTimeout(function () { fire(state); }, remaining);
      press = state;
    }

    function onPointerDown(ev) {
      startPress(ev, null);
    }

    function onPointerMove(ev) {
      if (!press || ev.pointerId !== press.pointerId) return;
      if (Math.hypot(ev.clientX - press.x, ev.clientY - press.y) > movePx) cancelPress();
    }

    function onPointerEnd(ev) {
      if (!press) return;
      if (ev.pointerId == null || ev.pointerId === press.pointerId) cancelPress();
    }

    function onTouchStart(ev) {
      if (ev.touches && ev.touches.length > 1) cancelPress();
    }

    function onCancel() {
      cancelPress();
    }

    function onContextMenu(ev) {
      if (inSynthetic) return;
      if (press) {
        // Native browser contextmenu (e.g. Android) beat our timer: let it proceed once.
        cancelPress();
        return;
      }
      if (Date.now() < suppressNativeUntil) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
    }

    function onMouseDown(ev) {
      if (!suppressRelease) return;
      ev.preventDefault();
      ev.stopPropagation();
    }

    function onClick(ev) {
      if (!suppressRelease || ev.detail === 0) return;
      clearReleaseSuppression();
      ev.preventDefault();
      ev.stopImmediatePropagation();
    }

    d.addEventListener('pointerdown', onPointerDown, true);
    d.addEventListener('pointermove', onPointerMove, true);
    d.addEventListener('pointerup', onPointerEnd, true);
    d.addEventListener('pointercancel', onPointerEnd, true);
    d.addEventListener('touchstart', onTouchStart, { capture: true, passive: true });
    d.addEventListener('touchcancel', onCancel, true);
    d.addEventListener('scroll', onCancel, true);
    d.addEventListener('contextmenu', onContextMenu, true);
    d.addEventListener('mousedown', onMouseDown, true);
    d.addEventListener('click', onClick, true);
    w.addEventListener('blur', onCancel);
    d.addEventListener('visibilitychange', onCancel);

    return {
      adopt: function (pending) {
        if (pending) startPress(pending, pending.startedAt);
      },
      cancel: cancelPress,
      uninstall: function () {
        cancelPress();
        clearReleaseSuppression();
        d.removeEventListener('pointerdown', onPointerDown, true);
        d.removeEventListener('pointermove', onPointerMove, true);
        d.removeEventListener('pointerup', onPointerEnd, true);
        d.removeEventListener('pointercancel', onPointerEnd, true);
        d.removeEventListener('touchstart', onTouchStart, true);
        d.removeEventListener('touchcancel', onCancel, true);
        d.removeEventListener('scroll', onCancel, true);
        d.removeEventListener('contextmenu', onContextMenu, true);
        d.removeEventListener('mousedown', onMouseDown, true);
        d.removeEventListener('click', onClick, true);
        w.removeEventListener('blur', onCancel);
        d.removeEventListener('visibilitychange', onCancel);
      },
    };
  }

  var api = {
    HOLD_MS: HOLD_MS,
    MOVE_PX: MOVE_PX,
    MENU_SELECTOR: MENU_SELECTOR,
    EXCLUDED_SELECTOR: EXCLUDED_SELECTOR,
    install: install,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.LyraLongPress = api;
    if (typeof document !== 'undefined' && typeof window !== 'undefined') {
      root.LyraLongPress.instance = install(document, window);
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
