// Lyra viewport-zoom.js: desktop-only cursor-anchored magnifier zoom (100%-300%),
// top-layer dialog/popover scaling, auto-pan on open/focus, and Space/middle-drag ROI pan.
(function (root) {
  'use strict';

  var HINT_KEY = 'zoom_pan_hint_shown';
  var HINT_MS = 4000;
  var SPACE_GUARD_SEL = [
    'input',
    'textarea',
    'select',
    '.lyra-select',
    '[contenteditable]:not([contenteditable="false"])',
    '[role="textbox"]',
    '[role="searchbox"]',
    '[role="combobox"]',
    '[role="listbox"]',
    '[role="menu"]',
    '[role="menuitem"]',
    '[role="menuitemcheckbox"]',
    '[role="menuitemradio"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="switch"]',
    '[role="slider"]',
    '[role="spinbutton"]',
    'iframe',
    // Task #440: a floating or Full View card's chrome no longer blocks Space (so Space can pan over it); its
    // buttons, links and disclosures still keep Space for themselves.
    '.lw-card button',
    '.lw-card a[href]',
    '.lw-card summary',
    '.lw-card [role="button"]',
    '#imgpop-dialog',
    'dialog.is-gantt',
    '#th-gantt',
    '.tg-root',
  ].join(', ');

  var math = {
    MIN: 1,
    MAX: 3,
    SNAP_EPS: 0.02,
    WHEEL_K: 0.0022,
    WHEEL_CLAMP: 240,
    WHEEL_INERTIA_MS: 220,
    WHEEL_INERTIA_EXTEND_GAP_MS: 60,
    WHEEL_INERTIA_MAX_MS: 800,
    PAN_THRESHOLD_PX: 5,
    ZOOM_ARM_WATCHDOG_MS: 2000,

    initial: function () {
      return { scale: 1, tx: 0, ty: 0 };
    },

    clamp: function (v, lo, hi) {
      return Math.max(lo, Math.min(hi, v));
    },

    wheelDelta: function (ev) {
      var dy = Number(ev && ev.deltaY) || 0;
      if (ev && ev.deltaMode === 1) dy *= 16;
      else if (ev && ev.deltaMode === 2) dy *= 240;
      return math.clamp(dy, -math.WHEEL_CLAMP, math.WHEEL_CLAMP);
    },

    clampPan: function (tx, ty, scale, vw, vh) {
      if (!(scale > 1)) return { tx: 0, ty: 0 };
      var minX = Math.min(0, (Number(vw) || 0) * (1 - scale));
      var minY = Math.min(0, (Number(vh) || 0) * (1 - scale));
      return {
        tx: math.clamp(tx, minX, 0),
        ty: math.clamp(ty, minY, 0),
      };
    },

    zoomAt: function (st, nextScale, px, py, vw, vh) {
      var cur = st || math.initial();
      var s = math.clamp(Number(nextScale) || 1, math.MIN, math.MAX);
      if (s <= math.MIN || (s < cur.scale && s <= math.MIN + math.SNAP_EPS)) {
        return { scale: 1, tx: 0, ty: 0 };
      }
      var curScale = cur.scale > 0 ? cur.scale : 1;
      var wx = (px - cur.tx) / curScale;
      var wy = (py - cur.ty) / curScale;
      var p = math.clampPan(px - wx * s, py - wy * s, s, vw, vh);
      return { scale: s, tx: p.tx, ty: p.ty };
    },

    wheelZoom: function (st, ev, vw, vh) {
      var cur = st || math.initial();
      var dy = math.wheelDelta(ev);
      if (!dy) return { scale: cur.scale, tx: cur.tx, ty: cur.ty };
      var factor = Math.exp(-dy * math.WHEEL_K);
      return math.zoomAt(cur, cur.scale * factor, Number(ev && ev.clientX) || 0, Number(ev && ev.clientY) || 0, vw, vh);
    },

    panBy: function (st, dx, dy, vw, vh) {
      var cur = st || math.initial();
      if (!(cur.scale > 1)) return { scale: 1, tx: 0, ty: 0 };
      var p = math.clampPan(cur.tx + (Number(dx) || 0), cur.ty + (Number(dy) || 0), cur.scale, vw, vh);
      return { scale: cur.scale, tx: p.tx, ty: p.ty };
    },

    topLayerTransform: function (st, left, top) {
      var cur = st || math.initial();
      var s = Number(cur.scale) || 1;
      var l = Number(left) || 0;
      var t = Number(top) || 0;
      return {
        scale: s,
        tx: (Number(cur.tx) || 0) + (s - 1) * l,
        ty: (Number(cur.ty) || 0) + (s - 1) * t,
      };
    },

    screenToWorldRect: function (rect, st) {
      if (!rect) return null;
      var cur = st || math.initial();
      var s = Number(cur.scale) || 1;
      var tx = Number(cur.tx) || 0;
      var ty = Number(cur.ty) || 0;
      if (!(s > 1)) {
        return {
          left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom,
          width: rect.width != null ? rect.width : rect.right - rect.left,
          height: rect.height != null ? rect.height : rect.bottom - rect.top,
        };
      }
      var l = (rect.left - tx) / s;
      var t = (rect.top - ty) / s;
      var r = (rect.right - tx) / s;
      var b = (rect.bottom - ty) / s;
      return { left: l, top: t, right: r, bottom: b, width: r - l, height: b - t };
    },

    panDeltaForRect: function (rect, vw, vh, margin, mode) {
      if (!rect || !(vw > 0) || !(vh > 0)) return { dx: 0, dy: 0 };
      var m = Number(margin) || 0;
      var rw = rect.width != null ? rect.width : (rect.right - rect.left);
      var rh = rect.height != null ? rect.height : (rect.bottom - rect.top);
      if (!(rw > 0) || !(rh > 0)) return { dx: 0, dy: 0 };

      if (mode === 'dialog') {
        var iw = Math.max(0, Math.min(vw, rect.right) - Math.max(0, rect.left));
        var ih = Math.max(0, Math.min(vh, rect.bottom) - Math.max(0, rect.top));
        if ((iw * ih) / (rw * rh) >= 0.5) return { dx: 0, dy: 0 };
        var ddx = 0;
        var ddy = 0;
        if (rw <= vw - 2 * m) {
          if (rect.left < m) ddx = m - rect.left;
          else if (rect.right > vw - m) ddx = (vw - m) - rect.right;
        } else {
          ddx = (vw - rw) / 2 - rect.left;
        }
        if (rh <= vh - 2 * m) {
          if (rect.top < m) ddy = m - rect.top;
          else if (rect.bottom > vh - m) ddy = (vh - m) - rect.bottom;
        } else if (rect.top > 0 || rect.bottom < vh) {
          ddy = -rect.top;
        }
        return { dx: ddx, dy: ddy };
      }

      var dx = 0;
      var dy = 0;
      if (rw <= vw - 2 * m) {
        if (rect.left < m) dx = m - rect.left;
        else if (rect.right > vw - m) dx = (vw - m) - rect.right;
      } else if (rect.left > vw - m) {
        dx = m - rect.left;
      } else if (rect.right < m) {
        dx = (vw - m) - rect.right;
      }
      if (rh <= vh - 2 * m) {
        if (rect.top < m) dy = m - rect.top;
        else if (rect.bottom > vh - m) dy = (vh - m) - rect.bottom;
      } else if (rect.top > vh - m) {
        dy = m - rect.top;
      } else if (rect.bottom < m) {
        dy = (vh - m) - rect.bottom;
      }
      return { dx: dx, dy: dy };
    },

    isSpacePanGuarded: function (el) {
      if (!el) return false;
      if (el.isContentEditable) return true;
      if (el.closest) {
        var hit = el.closest(SPACE_GUARD_SEL);
        if (hit) return true;
      }
      if (el.getAttribute && el.getAttribute('contenteditable') != null &&
          String(el.getAttribute('contenteditable')).toLowerCase() !== 'false') {
        return true;
      }
      return false;
    },

    isZoomModifierEvent: function (ev, isMac) {
      if (!ev || ev.ctrlKey || ev.shiftKey) return false;
      if (isMac) return (!!ev.metaKey && !ev.altKey) || (!!ev.altKey && !ev.metaKey);
      return !!ev.altKey && !ev.metaKey;
    },

    isZoomArmKey: function (ev, isMac) {
      if (!ev || ev.isComposing || ev.ctrlKey || ev.shiftKey) return false;
      var isAltKey = ev.key === 'Alt';
      var isMetaKey = ev.key === 'Meta';
      if (!isAltKey && !(isMac && isMetaKey)) return false;
      var alt = !!ev.altKey || isAltKey;
      var meta = !!ev.metaKey || isMetaKey;
      if (isMac) return (alt && !meta) || (meta && !alt);
      return alt && !meta;
    },

    isZoomWheel: function (ev, isMac) {
      return math.isZoomModifierEvent(ev, isMac);
    },

    isPanWheel: function (ev) {
      return !!(ev && !ev.altKey && !ev.metaKey && !ev.ctrlKey);
    },

    wheelPanDelta: function (ev, vw, vh) {
      var dx = Number(ev && ev.deltaX) || 0;
      var dy = Number(ev && ev.deltaY) || 0;
      if (ev && ev.deltaMode === 1) {
        dx *= 16;
        dy *= 16;
      } else if (ev && ev.deltaMode === 2) {
        dx *= Number(vw) || 800;
        dy *= Number(vh) || 600;
      }
      return {
        dx: math.clamp(-dx, -math.WHEEL_CLAMP, math.WHEEL_CLAMP),
        dy: math.clamp(-dy, -math.WHEEL_CLAMP, math.WHEEL_CLAMP),
      };
    },

    wheelAxisDir: function (dx, dy) {
      var ax = Math.abs(dx || 0);
      var ay = Math.abs(dy || 0);
      if (!ax && !ay) return '';
      if (ax > ay) return dx > 0 ? '+x' : '-x';
      return dy > 0 ? '+y' : '-y';
    },

    isResetKey: function (ev, isMac) {
      if (!ev || ev.isComposing || ev.ctrlKey || ev.shiftKey) return false;
      var isZero = ev.key === '0' || ev.code === 'Digit0' || ev.code === 'Numpad0';
      if (!isZero) return false;
      if (isMac) return (!!ev.metaKey && !ev.altKey) || (!!ev.altKey && !ev.metaKey);
      return !!ev.altKey && !ev.metaKey;
    },

    formatPercent: function (scale) {
      return Math.round((Number(scale) || 1) * 100) + '%';
    },
  };

  var activeInstance = null;

  function isExcludedTarget(el) {
    return !!(el && el.closest && el.closest('#imgpop-dialog, dialog.is-gantt, #th-gantt, .tg-root, .lw-card.is-dock'));
  }

  function isExcludedDialog(dlg) {
    return !dlg || dlg.id === 'imgpop-dialog' || (dlg.classList && dlg.classList.contains('is-gantt'));
  }

  function create(opts) {
    var o = opts || {};
    var doc = o.document || root.document;
    var target = o.target || (doc && doc.getElementById('main'));
    var hud = o.hud || (doc && doc.getElementById('zoom-hud'));
    var pctEl = o.pctEl || (doc && doc.getElementById('zoom-hud-pct'));
    var resetBtn = o.resetBtn || (doc && doc.getElementById('zoom-hud-reset'));
    var statusEl = o.statusEl || (doc && doc.getElementById('zoom-hud-status'));
    var isEnabled = typeof o.isEnabled === 'function' ? o.isEnabled : function () { return true; };
    var isBlocked = typeof o.isBlocked === 'function' ? o.isBlocked : function () { return false; };

    var nav = root.navigator || {};
    var plat = (nav.userAgentData && nav.userAgentData.platform) || nav.platform || nav.userAgent || '';
    var isMac = /mac|iphone|ipad|ipod/i.test(plat);

    var hudHomeParent = hud ? hud.parentNode : null;
    var hudHomeNext = hud ? hud.nextSibling : null;
    var hintEl = null;
    var hintTimer = 0;

    if (hud && doc && typeof doc.createElement === 'function') {
      hintEl = hud.querySelector('.zoom-hud-hint');
      if (!hintEl) {
        hintEl = doc.createElement('span');
        hintEl.className = 'zoom-hud-hint';
        hintEl.textContent = isMac ? 'Hold Space and drag or swipe to pan' : 'Hold Space and drag or scroll to pan';
        hintEl.hidden = true;
        hud.insertBefore(hintEl, resetBtn || null);
      }
      if (typeof hud.showPopover === 'function') {
        hud.popover = 'manual';
      }
    }
    if (resetBtn) {
      resetBtn.setAttribute('data-tip', isMac
        ? 'Pan: Space + drag or swipe, or middle-drag \u00b7 \u23250 / \u23180 resets'
        : 'Pan: Space + drag or wheel, or middle-drag \u00b7 Alt+0 resets');
    }

    var st = math.initial();
    var settleTimer = 0;
    var rafId = 0;
    var pan = null;
    var spaceArmed = false;
    var spaceArmSource = null;   // Task #440: 'host' (this document's Space) or 'widget' (a frame reported it)
    var spaceArmFrame = null;    // the frame that armed, while spaceArmSource is 'widget'
    var frameGateTimer = 0;
    var wheelPanActive = false;
    var wheelPanned = false;
    var lastWheelPanAt = 0;
    var lastWheelAxisDir = '';
    var wheelPanTimer = 0;
    var wheelInertiaStart = 0;
    var wheelInertiaUntil = 0;
    var wheelInertiaLastAt = 0;
    var wheelInertiaDir = '';
    var pendingClickAfterPan = false;
    var deferredClickBound = false;
    var suppressAuxUntil = 0;
    var suppressClickUntil = 0;
    var altUsedForZoom = false;
    var zoomArmed = false;
    var zoomArmTimer = 0;
    var armMoveBound = false;
    var destroyed = false;
    var syncing = false;
    var transformedEls = typeof Set === 'function' ? new Set() : null;
    var openDialogStack = [];
    var topObserver = null;
    var resizeObs = null;

    function clearZoomArmTimer() {
      if (zoomArmTimer) {
        clearTimeout(zoomArmTimer);
        zoomArmTimer = 0;
      }
    }

    function unbindArmMove() {
      if (!armMoveBound) return;
      armMoveBound = false;
      root.removeEventListener('pointermove', onArmPointerMove, true);
    }

    function onArmPointerMove(ev) {
      if (!zoomArmed) return;
      if (math.isZoomModifierEvent(ev, isMac)) {
        if (ev.isTrusted) setZoomArm(true);
      } else {
        setZoomArm(false);
      }
    }

    function setZoomArm(on, armOpts) {
      clearZoomArmTimer();
      if (!destroyed && on && isEnabled() && !isBlocked() && !isExcludedModalOpen()) {
        zoomArmed = true;
        if (doc && doc.documentElement && doc.documentElement.classList) {
          doc.documentElement.classList.add('lw-zoom-armed');
        }
        if (!armMoveBound) {
          armMoveBound = true;
          root.addEventListener('pointermove', onArmPointerMove, { passive: true, capture: true });
        }
        zoomArmTimer = setTimeout(function () {
          zoomArmTimer = 0;
          setZoomArm(false);
        }, math.ZOOM_ARM_WATCHDOG_MS);
        return true;
      }
      zoomArmed = false;
      if (!on && armOpts && armOpts.altReleased) altUsedForZoom = false;
      unbindArmMove();
      if (doc && doc.documentElement && doc.documentElement.classList) {
        doc.documentElement.classList.remove('lw-zoom-armed');
      }
      return false;
    }

    function isTopLayerNode(n) {
      return !!(n && n.nodeType === 1 && n !== hud &&
        (n.tagName === 'DIALOG' || (n.classList &&
          (n.classList.contains('work-pop') ||
           (n.classList.contains('lw-card') &&
            (n.classList.contains('is-expanded') ||
             (n.classList.contains('is-floating') && !n.classList.contains('is-dock') &&
              !n.classList.contains('is-staged') && !n.classList.contains('is-minimized'))))))));
    }

    function nodeTouchesTopLayer(n) {
      return isTopLayerNode(n) ||
        !!(n && n.nodeType === 1 && n !== hud && n.querySelector &&
          n.querySelector('dialog, .work-pop, .lw-card.is-expanded, .lw-card.is-floating:not(.is-dock):not(.is-staged):not(.is-minimized)'));
    }

    function syncOpenDialogStack() {
      var pruned = [];
      for (var i = 0; i < openDialogStack.length; i++) {
        var prev = openDialogStack[i];
        if (prev && prev.isConnected && prev.open && !isExcludedDialog(prev)) pruned.push(prev);
      }
      openDialogStack = pruned;
      var openDlgs = getOpenZoomableDialogs();
      var newlyOpened = [];
      for (var j = 0; j < openDlgs.length; j++) {
        if (openDialogStack.indexOf(openDlgs[j]) === -1) {
          openDialogStack.push(openDlgs[j]);
          newlyOpened.push(openDlgs[j]);
        }
      }
      return newlyOpened;
    }

    function isExcludedModalOpen() {
      return !!(doc && doc.querySelector && doc.querySelector('#imgpop-dialog[open], dialog[open].is-gantt'));
    }

    function isOtherDragActive() {
      if (!doc) return false;
      var de = doc.documentElement;
      var b = doc.body;
      if (de && de.classList && de.classList.contains('is-drawer-resizing')) return true;
      if (b && b.classList && (b.classList.contains('is-roster-dragging') || b.classList.contains('is-resizing') || b.classList.contains('is-lw-dragging'))) return true;
      return !!(doc.querySelector && doc.querySelector('.chat-tabs-list.is-reordering .chat-tab.is-dragging'));
    }

    function clearHintTimer() {
      if (hintTimer) {
        clearTimeout(hintTimer);
        hintTimer = 0;
      }
    }

    function hideHint() {
      clearHintTimer();
      if (hintEl) hintEl.hidden = true;
    }

    function maybeShowFirstHint() {
      if (!hintEl || !hintEl.hidden) return;
      var shown = false;
      try {
        if (root.sessionStorage && root.sessionStorage.getItem(HINT_KEY) === '1') shown = true;
      } catch (_e) { /* ignore storage restrictions */ }
      if (shown) return;
      try {
        if (root.sessionStorage) root.sessionStorage.setItem(HINT_KEY, '1');
      } catch (_e) { /* ignore */ }
      hintEl.hidden = false;
      clearHintTimer();
      hintTimer = setTimeout(function () {
        hintTimer = 0;
        if (hintEl) hintEl.hidden = true;
      }, HINT_MS);
    }

    function isHudPopoverOpen() {
      return !!(hud && hud.matches && typeof hud.showPopover === 'function' && hud.matches(':popover-open'));
    }

    function hideHudPopover() {
      if (!hud || typeof hud.hidePopover !== 'function') return;
      try {
        if (isHudPopoverOpen()) hud.hidePopover();
      } catch (_e) { /* ignore */ }
    }

    function showHudPopover() {
      if (!hud || typeof hud.showPopover !== 'function') return;
      try {
        if (!isHudPopoverOpen()) hud.showPopover();
      } catch (_e) { /* ignore */ }
    }

    function restoreHudHome() {
      if (!hud || !hudHomeParent) return;
      if (hud.parentNode === hudHomeParent) return;
      hideHudPopover();
      if (hudHomeNext && hudHomeNext.parentNode === hudHomeParent) {
        hudHomeParent.insertBefore(hud, hudHomeNext);
      } else {
        hudHomeParent.appendChild(hud);
      }
    }

    function getOpenZoomableDialogs() {
      if (!doc || !doc.querySelectorAll) return [];
      var all = doc.querySelectorAll('dialog[open]');
      var list = [];
      for (var i = 0; i < all.length; i++) {
        if (!isExcludedDialog(all[i])) list.push(all[i]);
      }
      return list;
    }

    function getZoomableTopLayers() {
      if (!doc || !doc.querySelectorAll) return [];
      var list = [];
      var dlgs = doc.querySelectorAll('dialog[open]');
      for (var i = 0; i < dlgs.length; i++) {
        if (!isExcludedDialog(dlgs[i])) list.push(dlgs[i]);
      }
      var pops = doc.querySelectorAll('.work-pop:not([hidden])');
      for (var j = 0; j < pops.length; j++) {
        if (!isExcludedTarget(pops[j])) list.push(pops[j]);
      }
      var widgets = doc.querySelectorAll('.lw-card.is-expanded, .lw-card.is-floating:not(.is-dock):not(.is-staged):not(.is-minimized)');
      for (var k = 0; k < widgets.length; k++) {
        var w = widgets[k];
        var isOpen = false;
        try {
          isOpen = !!(w.matches && w.matches(':popover-open'));
        } catch (_e) { /* ignore synthetic DOM without :popover-open */ }
        if (isOpen && !isExcludedTarget(w)) list.push(w);
      }
      return list;
    }

    function clearElementTransform(el) {
      if (!el || !el.style) return;
      if (el.style.transform) el.style.transform = '';
      if (el.style.transformOrigin) el.style.transformOrigin = '';
      if (resizeObs) {
        try { resizeObs.unobserve(el); } catch (_e) { /* ignore */ }
      }
    }

    function clearAllTopLayerTransforms() {
      if (!transformedEls) return;
      transformedEls.forEach(function (el) {
        clearElementTransform(el);
      });
      transformedEls.clear();
      if (resizeObs) {
        try { resizeObs.disconnect(); } catch (_e) { /* ignore */ }
      }
    }

    function syncHudLayer(repromote) {
      if (!hud) return;
      if (!(st.scale > 1) || !isEnabled() || isBlocked() || isExcludedModalOpen()) {
        hideHudPopover();
        if (!hud.hidden) hud.hidden = true;
        restoreHudHome();
        return;
      }
      syncOpenDialogStack();
      var desiredHost = openDialogStack.length ? openDialogStack[openDialogStack.length - 1] : (hudHomeParent || (doc && doc.body));
      var hostChanged = !!(desiredHost && hud.parentNode !== desiredHost);
      if (hostChanged) {
        hideHudPopover();
        if (desiredHost === hudHomeParent && hudHomeNext && hudHomeNext.parentNode === hudHomeParent) {
          hudHomeParent.insertBefore(hud, hudHomeNext);
        } else {
          desiredHost.appendChild(hud);
        }
      }
      if (hud.hidden) hud.hidden = false;
      if (repromote && !hostChanged && isHudPopoverOpen() && (!doc || !hud.contains || !hud.contains(doc.activeElement))) {
        hideHudPopover();
      }
      showHudPopover();
    }

    function clearSettle() {
      if (settleTimer) {
        clearTimeout(settleTimer);
        settleTimer = 0;
      }
    }

    function clearWheelInertia() {
      wheelInertiaStart = 0;
      wheelInertiaUntil = 0;
      wheelInertiaLastAt = 0;
      wheelInertiaDir = '';
      if (frameGateTimer || (doc && doc.body && doc.body.classList.contains('is-viewport-pan-inertia'))) clearFrameGate();
    }

    function clearWheelPanTimer() {
      if (wheelPanTimer) {
        clearTimeout(wheelPanTimer);
        wheelPanTimer = 0;
      }
    }

    function endWheelPan(clearAll) {
      clearWheelPanTimer();
      wheelPanActive = false;
      if (doc && doc.body) doc.body.classList.remove('is-viewport-wheel-panning');
      if (clearAll) {
        wheelPanned = false;
        lastWheelPanAt = 0;
        lastWheelAxisDir = '';
        clearWheelInertia();
      }
    }

    function scheduleSettle() {
      clearSettle();
      if (!(st.scale > 1) || pan || wheelPanActive) return;
      // Settle onto a 2D translate() matrix after motion stops so Retina/HiDPI re-rasterizes crisp vectors.
      settleTimer = setTimeout(function () {
        settleTimer = 0;
        if (!destroyed && !pan && !wheelPanActive && st.scale > 1) applyTransform(false);
      }, 120);
    }

    function notifyChange() {
      try {
        root.dispatchEvent(new Event('lyra:zoom-change'));
      } catch (_e) { /* ignore */ }
    }

    function formatMatrix(tx, ty, s, immediate3d) {
      var rtx = Math.round(tx * 100) / 100;
      var rty = Math.round(ty * 100) / 100;
      var rs = Math.round(s * 10000) / 10000;
      return immediate3d
        ? ('translate3d(' + rtx + 'px, ' + rty + 'px, 0) scale(' + rs + ')')
        : ('translate(' + rtx + 'px, ' + rty + 'px) scale(' + rs + ')');
    }

    function applyTransform(immediate3d) {
      clearSettle();
      if (!target) return;
      if (!(st.scale > 1)) {
        st = math.initial();
        if (target.style.transform) target.style.transform = '';
        if (target.style.transformOrigin) target.style.transformOrigin = '';
        clearAllTopLayerTransforms();
        disarmSpace();
        endWheelPan(true);
        hideHint();
        if (doc && doc.documentElement) doc.documentElement.classList.remove('is-viewport-zoomed');
        if (doc && doc.body) doc.body.classList.remove('is-viewport-panning');
        syncHudLayer();
        if (pctEl && pctEl.textContent !== '100%') pctEl.textContent = '100%';
      } else {
        var rootMat = formatMatrix(st.tx, st.ty, st.scale, immediate3d);
        if (target.style.transformOrigin !== '0 0' && target.style.transformOrigin !== '0px 0px') {
          target.style.transformOrigin = '0 0';
        }
        if (target.style.transform !== rootMat) target.style.transform = rootMat;

        syncOpenDialogStack();
        var live = getZoomableTopLayers();
        var liveAdded = false;
        if (transformedEls) {
          transformedEls.forEach(function (prevEl) {
            if (live.indexOf(prevEl) === -1) {
              clearElementTransform(prevEl);
              transformedEls.delete(prevEl);
            }
          });
        }
        for (var i = 0; i < live.length; i++) {
          var el = live[i];
          if (el.tagName === 'DIALOG' && openDialogStack.indexOf(el) === -1) openDialogStack.push(el);
          var isNewEl = !(transformedEls && transformedEls.has(el));
          if (isNewEl) liveAdded = true;
          var m = math.topLayerTransform(st, el.offsetLeft || 0, el.offsetTop || 0);
          var elMat = formatMatrix(m.tx, m.ty, m.scale, immediate3d);
          if (el.style.transformOrigin !== '0 0' && el.style.transformOrigin !== '0px 0px') {
            el.style.transformOrigin = '0 0';
          }
          if (el.style.transform !== elMat) el.style.transform = elMat;
          if (transformedEls) transformedEls.add(el);
          if (resizeObs && isNewEl) {
            try { resizeObs.observe(el); } catch (_e) { /* ignore */ }
          }
        }

        if (doc && doc.documentElement && !doc.documentElement.classList.contains('is-viewport-zoomed')) {
          doc.documentElement.classList.add('is-viewport-zoomed');
        }
        var nextPct = math.formatPercent(st.scale);
        if (pctEl && pctEl.textContent !== nextPct) pctEl.textContent = nextPct;
        syncHudLayer(liveAdded);
        if (immediate3d) scheduleSettle();
      }
      if (typeof o.onScaleChange === 'function') o.onScaleChange(st.scale);
    }

    function syncTopLayer(panForNewDialogs) {
      if (destroyed || syncing) return;
      syncing = true;
      try {
        if (!isEnabled() || isBlocked() || isExcludedModalOpen()) {
          setZoomArm(false);
          if (pan) endPan('cancel');
          endWheelPan(true);
        }
        var newlyOpened = syncOpenDialogStack();
        if (st.scale > 1) {
          applyTransform(!!(pan || settleTimer));
          if (panForNewDialogs !== false && newlyOpened.length && isEnabled() && !isBlocked() && !isExcludedModalOpen()) {
            var targetDlg = newlyOpened[newlyOpened.length - 1];
            if (typeof targetDlg.getBoundingClientRect === 'function') {
              var delta = math.panDeltaForRect(targetDlg.getBoundingClientRect(), root.innerWidth, root.innerHeight, 16, 'dialog');
              if (Math.abs(delta.dx) > 1 || Math.abs(delta.dy) > 1) {
                st = math.panBy(st, delta.dx, delta.dy, root.innerWidth, root.innerHeight);
                applyTransform(false);
                notifyChange();
              }
            }
          }
        } else {
          syncHudLayer();
          clearAllTopLayerTransforms();
        }
      } finally {
        syncing = false;
      }
    }

    function armSpace(source, frame) {
      spaceArmSource = source || 'host';
      spaceArmFrame = frame || null;
      if (spaceArmed) return;
      spaceArmed = true;
      if (doc && doc.body) doc.body.classList.add('is-viewport-pan-ready');
    }

    function disarmSpace() {
      spaceArmSource = null;
      spaceArmFrame = null;
      if (!spaceArmed && !(doc && doc.body && doc.body.classList.contains('is-viewport-pan-ready'))) {
        spaceArmed = false;
        return;
      }
      spaceArmed = false;
      if (doc && doc.body) doc.body.classList.remove('is-viewport-pan-ready');
    }

    // Task #440: after a widget-armed wheel pan, widget frames stay unpointable for the momentum window, so the
    // trackpad's coasting never scrolls the widget under the pointer.
    function clearFrameGate() {
      if (frameGateTimer) { clearTimeout(frameGateTimer); frameGateTimer = 0; }
      if (doc && doc.body) doc.body.classList.remove('is-viewport-pan-inertia');
    }
    function holdFrameGate() {
      if (doc && doc.body) doc.body.classList.add('is-viewport-pan-inertia');
      if (frameGateTimer) clearTimeout(frameGateTimer);
      var check = function () {
        frameGateTimer = 0;
        var now = Date.now();
        if (wheelInertiaUntil && now < wheelInertiaUntil && now < wheelInertiaStart + math.WHEEL_INERTIA_MAX_MS) {
          frameGateTimer = setTimeout(check, Math.max(16, wheelInertiaUntil - now + 10));
          return;
        }
        clearFrameGate();
      };
      frameGateTimer = setTimeout(check, math.WHEEL_INERTIA_MS + 10);
    }

    function reset(rOpts) {
      setZoomArm(false);
      endPan('cancel');
      endWheelPan(true);
      clearDeferredClick();
      disarmSpace();
      pendingClickAfterPan = false;
      suppressClickUntil = 0;
      var wasZoomed = st.scale > 1;
      st = math.initial();
      applyTransform(false);
      if (wasZoomed) {
        notifyChange();
        if (rOpts && rOpts.announce && statusEl) {
          statusEl.textContent = '';
          statusEl.textContent = 'Viewport zoom reset to 100%';
        }
      }
    }

    function applyWheelEvent(evLike) {
      if (destroyed || !isEnabled() || isBlocked() || isExcludedModalOpen()) return false;
      if (pan) endPan('cancel');
      if (evLike && evLike.altKey) altUsedForZoom = true;
      var wasOne = !(st.scale > 1);
      var next = math.wheelZoom(st, evLike, root.innerWidth, root.innerHeight);
      if (next.scale === st.scale && next.tx === st.tx && next.ty === st.ty) return false;
      st = next;
      if (typeof o.onInteractionStart === 'function') o.onInteractionStart();
      if (wasOne && st.scale > 1) maybeShowFirstHint();
      applyTransform(true);
      notifyChange();
      return true;
    }

    function onWheel(ev) {
      if (destroyed) return;
      if (zoomArmed) {
        if (math.isZoomWheel(ev, isMac)) {
          if (ev.isTrusted && isEnabled() && !isBlocked() && !isExcludedModalOpen()) setZoomArm(true);
        } else {
          setZoomArm(false);
        }
      }
      if (!isEnabled()) return;
      if (isBlocked() || isExcludedModalOpen() || isExcludedTarget(ev.target)) {
        endWheelPan(true);
        return;
      }
      if (math.isZoomWheel(ev, isMac)) {
        if (!Number(ev.deltaY)) return;
        endWheelPan(true);
        ev.preventDefault();
        ev.stopPropagation();
        applyWheelEvent(ev);
        return;
      }
      if (!(st.scale > 1) || !math.isPanWheel(ev)) return;
      if (pan) {
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      var wae = doc && doc.activeElement;
      // A frame that armed Space keeps focus while it pans the board; any other guarded focus still disarms.
      if (math.isSpacePanGuarded(wae) && !(spaceArmed && spaceArmSource === 'widget' && wae === spaceArmFrame)) {
        disarmSpace();
        endWheelPan(true);
        return;
      }
      var now = Date.now();
      if (spaceArmed && !isOtherDragActive()) {
        ev.preventDefault();
        ev.stopPropagation();
        var d = math.wheelPanDelta(ev, root.innerWidth, root.innerHeight);
        if (d.dx || d.dy) {
          var firstMove = !wheelPanned;
          wheelPanned = true;
          wheelPanActive = true;
          lastWheelPanAt = now;
          lastWheelAxisDir = math.wheelAxisDir(d.dx, d.dy);
          clearWheelInertia();
          hideHint();
          if (doc && doc.body) doc.body.classList.add('is-viewport-wheel-panning');
          if (firstMove) {
            if (typeof o.onInteractionStart === 'function') o.onInteractionStart();
            notifyChange();
          }
          var next = math.panBy(st, d.dx, d.dy, root.innerWidth, root.innerHeight);
          if (next.tx !== st.tx || next.ty !== st.ty) {
            st = next;
            applyTransform(true);
            notifyChange();
          }
          clearWheelPanTimer();
          wheelPanTimer = setTimeout(function () {
            wheelPanTimer = 0;
            wheelPanActive = false;
            if (doc && doc.body) doc.body.classList.remove('is-viewport-wheel-panning');
            if (!destroyed && !pan && st.scale > 1) applyTransform(false);
          }, 120);
        }
        return;
      }
      if (wheelInertiaUntil) {
        if (now >= wheelInertiaUntil || now >= wheelInertiaStart + math.WHEEL_INERTIA_MAX_MS ||
            (now - wheelInertiaLastAt) > math.WHEEL_INERTIA_EXTEND_GAP_MS) {
          clearWheelInertia();
          return;
        }
        var id = math.wheelPanDelta(ev, root.innerWidth, root.innerHeight);
        var dir = math.wheelAxisDir(id.dx, id.dy);
        if (dir && wheelInertiaDir && dir !== wheelInertiaDir) {
          clearWheelInertia();
          return;
        }
        ev.preventDefault();
        ev.stopPropagation();
        wheelInertiaLastAt = now;
        wheelInertiaUntil = Math.min(wheelInertiaStart + math.WHEEL_INERTIA_MAX_MS, now + math.WHEEL_INERTIA_MS);
      }
    }

    function onMouseDown(ev) {
      if (destroyed || !(st.scale > 1)) return;
      if (!isEnabled() || isBlocked() || isExcludedModalOpen()) return;
      if (ev.target && ev.target.closest && (ev.target.closest('#zoom-hud') || isExcludedTarget(ev.target))) return;
      if (ev.button === 1) {
        // Block Windows/Linux middle-click autoscroll circle while preserving <5px stationary auxclick actions.
        ev.preventDefault();
      } else if (spaceArmed && ev.button === 0) {
        ev.preventDefault();
      }
    }

    function flushPan() {
      rafId = 0;
      if (!pan || !pan.moved) return;
      st = math.panBy({ scale: st.scale, tx: pan.startTx, ty: pan.startTy }, pan.lastDx, pan.lastDy, root.innerWidth, root.innerHeight);
      applyTransform(true);
      notifyChange();
    }

    var externalPanBound = false;

    function onExternalFallbackPointerUp(ev) {
      if (!pan || pan.kind !== 'external') return;
      if (ev && typeof ev.button === 'number' && ev.button !== 1) return;
      endPan('cancel');
    }

    function onExternalFallbackCancel() {
      if (!pan || pan.kind !== 'external') return;
      endPan('cancel');
    }

    function onExternalFallbackPointerDown() {
      if (!pan || pan.kind !== 'external') return;
      endPan('cancel');
    }

    function bindExternalPanFallback() {
      if (externalPanBound) return;
      externalPanBound = true;
      root.addEventListener('pointerup', onExternalFallbackPointerUp, true);
      root.addEventListener('mouseup', onExternalFallbackPointerUp, true);
      root.addEventListener('pointercancel', onExternalFallbackCancel, true);
      root.addEventListener('pointerdown', onExternalFallbackPointerDown, true);
    }

    function unbindExternalPanFallback() {
      if (!externalPanBound) return;
      externalPanBound = false;
      root.removeEventListener('pointerup', onExternalFallbackPointerUp, true);
      root.removeEventListener('mouseup', onExternalFallbackPointerUp, true);
      root.removeEventListener('pointercancel', onExternalFallbackCancel, true);
      root.removeEventListener('pointerdown', onExternalFallbackPointerDown, true);
    }

    function unbindPanListeners() {
      root.removeEventListener('pointermove', onPointerMove, true);
      root.removeEventListener('pointerup', onPointerUp, true);
      root.removeEventListener('pointercancel', onPointerCancel, true);
      unbindExternalPanFallback();
    }

    function clearDeferredClick() {
      if (!deferredClickBound) return;
      deferredClickBound = false;
      root.removeEventListener('pointerup', onDeferredPointerUp, true);
      root.removeEventListener('pointercancel', onDeferredPointerCancel, true);
    }

    function onDeferredPointerUp(ev) {
      if (ev && ev.button !== 0) return;
      clearDeferredClick();
      pendingClickAfterPan = false;
      suppressClickUntil = Math.max(suppressClickUntil, Date.now() + 400);
    }

    function onDeferredPointerCancel() {
      clearDeferredClick();
      pendingClickAfterPan = false;
      suppressClickUntil = 0;
    }

    function endPan(reason) {
      if (!pan) return;
      unbindPanListeners();
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      if (pan.moved && pan.kind !== 'external') {
        st = math.panBy({ scale: st.scale, tx: pan.startTx, ty: pan.startTy }, pan.lastDx, pan.lastDy, root.innerWidth, root.innerHeight);
        applyTransform(true);
        notifyChange();
      }
      var wasMoved = pan.moved;
      var kind = pan.kind;
      var endCb = pan.onEnd;
      pan = null;
      if (doc && doc.body) doc.body.classList.remove('is-viewport-panning');
      if (endCb) {
        try { endCb(reason === 'cancel'); } catch (_e) { /* ignore */ }
      }
      if (reason === 'cancel') {
        pendingClickAfterPan = false;
        suppressClickUntil = 0;
        clearDeferredClick();
        if (kind === 'space') disarmSpace();
      } else if (wasMoved) {
        if (kind === 'middle' && reason === 'pointerup') {
          suppressAuxUntil = Date.now() + 400;
        } else if (kind === 'space' && reason === 'pointerup') {
          pendingClickAfterPan = false;
          suppressClickUntil = Date.now() + 400;
          clearDeferredClick();
        } else if (kind === 'space' && reason === 'spaceup') {
          pendingClickAfterPan = true;
          suppressClickUntil = Date.now() + 400;
          clearDeferredClick();
          deferredClickBound = true;
          root.addEventListener('pointerup', onDeferredPointerUp, true);
          root.addEventListener('pointercancel', onDeferredPointerCancel, true);
        }
      } else {
        clearDeferredClick();
      }
      if (st.scale > 1) scheduleSettle();
    }

    function beginExternalPan(onEnd) {
      if (destroyed || !(st.scale > 1)) return false;
      if (!isEnabled() || isBlocked() || isExcludedModalOpen() || isOtherDragActive()) return false;
      endPan('cancel');
      endWheelPan(true);
      hideHint();
      pan = {
        kind: 'external',
        mask: 0,
        id: null,
        startX: 0,
        startY: 0,
        startTx: st.tx,
        startTy: st.ty,
        moved: false,
        lastDx: 0,
        lastDy: 0,
        onEnd: typeof onEnd === 'function' ? onEnd : null,
      };
      bindExternalPanFallback();
      return true;
    }

    function moveExternalPan(dx, dy) {
      if (destroyed || !pan || pan.kind !== 'external') return false;
      if (!(st.scale > 1) || !isEnabled() || isBlocked() || isExcludedModalOpen() || isOtherDragActive()) {
        endPan('cancel');
        return false;
      }
      var nx = Number(dx);
      var ny = Number(dy);
      if (!isFinite(nx) || !isFinite(ny)) return false;
      if (!pan.moved) {
        if (Math.hypot(nx, ny) < math.PAN_THRESHOLD_PX) return false;
        pan.moved = true;
        if (doc && doc.body) doc.body.classList.add('is-viewport-panning');
        if (typeof o.onInteractionStart === 'function') o.onInteractionStart();
        notifyChange();
      }
      pan.lastDx = nx;
      pan.lastDy = ny;
      var next = math.panBy({ scale: st.scale, tx: pan.startTx, ty: pan.startTy }, nx, ny, root.innerWidth, root.innerHeight);
      if (next.tx !== st.tx || next.ty !== st.ty) {
        st = next;
        applyTransform(true);
        notifyChange();
      }
      return true;
    }

    function endExternalPan(cancel) {
      if (!pan || pan.kind !== 'external') return false;
      endPan(cancel ? 'cancel' : 'pointerup');
      return true;
    }

    function onPointerDown(ev) {
      if (destroyed) return;
      if (ev.isTrusted && altUsedForZoom && !ev.altKey) altUsedForZoom = false;
      if (zoomArmed && !math.isZoomModifierEvent(ev, isMac)) setZoomArm(false);
      clearWheelInertia();
      if (!(st.scale > 1)) return;
      if (ev.pointerType && ev.pointerType !== 'mouse' && ev.pointerType !== 'pen') return;
      if (!spaceArmed && ev.button === 0) {
        pendingClickAfterPan = false;
        suppressClickUntil = 0;
        clearDeferredClick();
      }
      if (!isEnabled() || isBlocked() || isExcludedModalOpen() || isOtherDragActive()) return;
      if (ev.target && ev.target.closest && (ev.target.closest('#zoom-hud') || isExcludedTarget(ev.target))) return;

      var kind = null;
      var mask = 0;
      if (ev.button === 1) {
        kind = 'middle';
        mask = 4;
        suppressAuxUntil = 0;
      } else if (spaceArmed && ev.button === 0) {
        if (ev.target && ev.target.closest && ev.target.closest('.drawer-resize-handle')) return;
        kind = 'space';
        mask = 1;
        suppressClickUntil = 0;
        pendingClickAfterPan = false;
        clearDeferredClick();
        ev.preventDefault();
        ev.stopPropagation();
      } else {
        return;
      }

      endPan('cancel');
      endWheelPan(true);
      hideHint();
      pan = {
        kind: kind,
        mask: mask,
        id: ev.pointerId,
        startX: ev.clientX,
        startY: ev.clientY,
        startTx: st.tx,
        startTy: st.ty,
        moved: false,
        lastDx: 0,
        lastDy: 0,
      };
      if (kind === 'space' && doc && doc.body) {
        doc.body.classList.add('is-viewport-panning');
      }
      root.addEventListener('pointermove', onPointerMove, { passive: false, capture: true });
      root.addEventListener('pointerup', onPointerUp, true);
      root.addEventListener('pointercancel', onPointerCancel, true);
    }

    function onPointerMove(ev) {
      if (!pan || ev.pointerId !== pan.id) return;
      if (ev.isTrusted && ev.pointerType === 'mouse' && typeof ev.buttons === 'number' && (ev.buttons & pan.mask) === 0) {
        endPan('cancel');
        return;
      }
      var dx = ev.clientX - pan.startX;
      var dy = ev.clientY - pan.startY;
      if (!pan.moved) {
        if (Math.hypot(dx, dy) < math.PAN_THRESHOLD_PX) return;
        pan.moved = true;
        if (doc && doc.body) doc.body.classList.add('is-viewport-panning');
        if (typeof o.onInteractionStart === 'function') o.onInteractionStart();
        notifyChange();
      }
      ev.preventDefault();
      pan.lastDx = dx;
      pan.lastDy = dy;
      if (!rafId) rafId = requestAnimationFrame(flushPan);
    }

    function onPointerUp(ev) {
      if (!pan || ev.pointerId !== pan.id) return;
      endPan('pointerup');
    }

    function onPointerCancel(ev) {
      disarmSpace();
      clearDeferredClick();
      pendingClickAfterPan = false;
      suppressClickUntil = 0;
      if (!pan || ev.pointerId !== pan.id) return;
      endPan('cancel');
    }

    function onAuxClick(ev) {
      if (ev.button === 1 && Date.now() < suppressAuxUntil) {
        suppressAuxUntil = 0;
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
    }

    function onClickCapture(ev) {
      if (destroyed) return;
      if (hud && hud.contains && hud.contains(ev.target)) return;
      if (!spaceArmed && !(pan && pan.kind === 'space') && ev.detail === 0) return;
      if (spaceArmed || (pan && pan.kind === 'space') || pendingClickAfterPan || Date.now() < suppressClickUntil) {
        if (!spaceArmed && !(pan && pan.kind === 'space')) {
          pendingClickAfterPan = false;
          suppressClickUntil = 0;
          clearDeferredClick();
        }
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
    }

    function onKeyDown(ev) {
      if (destroyed) return;
      if (ev.code !== 'Space' && ev.key !== ' ') clearWheelInertia();
      if (ev.isTrusted) {
        if (altUsedForZoom && ev.key !== 'Alt' && !ev.altKey) altUsedForZoom = false;
        if (isEnabled() && !isBlocked() && !isExcludedModalOpen() && math.isZoomArmKey(ev, isMac)) {
          setZoomArm(true);
        } else if (zoomArmed) {
          setZoomArm(false);
        }
      }
      if (!(st.scale > 1)) return;
      if (!isEnabled() || isBlocked() || isExcludedModalOpen()) return;
      if (math.isResetKey(ev, isMac)) {
        ev.preventDefault();
        ev.stopPropagation();
        reset({ announce: true });
        return;
      }
      if (ev.code === 'Space' || ev.key === ' ') {
        if (ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
        if (isOtherDragActive() || isExcludedTarget(ev.target)) return;
        if (math.isSpacePanGuarded(doc && doc.activeElement) || math.isSpacePanGuarded(ev.target)) return;
        if (ev.repeat && !spaceArmed) {
          ev.preventDefault();
          ev.stopPropagation();
          return;
        }
        ev.preventDefault();
        ev.stopPropagation();
        armSpace('host');
      }
    }

    function onKeyUp(ev) {
      if (ev.isTrusted && zoomArmed && (ev.key === 'Alt' || (isMac && ev.key === 'Meta'))) {
        setZoomArm(false);
      }
      if (altUsedForZoom && ev.key === 'Alt') {
        altUsedForZoom = false;
        ev.preventDefault();
      }
      if (ev.code === 'Space' || ev.key === ' ') releaseSpace(ev);
    }

    // Space let go, from this document's keyup or reported by the widget frame that armed it (Task #440).
    function releaseSpace(ev) {
      var now = Date.now();
      var shouldGuard = !!(wheelPanned && (now - lastWheelPanAt) <= math.WHEEL_INERTIA_MS);
      var prevLast = lastWheelPanAt;
      var prevDir = lastWheelAxisDir;
      var fromWidget = spaceArmSource === 'widget';
      if (ev && (spaceArmed || (pan && pan.kind === 'space'))) {
        ev.preventDefault();
        ev.stopPropagation();
      }
      disarmSpace();
      endWheelPan(true);
      if (shouldGuard) {
        wheelInertiaStart = now;
        wheelInertiaUntil = now + math.WHEEL_INERTIA_MS;
        wheelInertiaLastAt = prevLast;
        wheelInertiaDir = prevDir;
        if (fromWidget) holdFrameGate();
      }
      if (pan && pan.kind === 'space') {
        endPan('spaceup');
      } else if (shouldGuard && st.scale > 1) {
        scheduleSettle();
      }
    }

    // Task #440: while a widget frame has focus its Space keys never reach this document, so a frame that leaves
    // Space alone reports it held and let go. Only the frame holding focus can arm, and only on a zoomed board.
    function setExternalSpaceArm(on, eo) {
      var xo = eo || {};
      if (destroyed) return false;
      if (on) {
        var fr = xo.frame || null;
        if (!fr || !doc || doc.activeElement !== fr) return false;
        if (!(st.scale > 1) || !isEnabled() || isBlocked() || isExcludedModalOpen() || isOtherDragActive()) return false;
        armSpace('widget', fr);
        return true;
      }
      if (spaceArmSource !== 'widget' || (xo.frame && spaceArmFrame && xo.frame !== spaceArmFrame)) return false;
      if (xo.keyup) {
        releaseSpace(null);
      } else {
        disarmSpace();
        endWheelPan(true);
        if (pan && pan.kind === 'space') endPan('cancel');
      }
      return true;
    }

    function onFocusIn(ev) {
      if (destroyed) return;
      var el = ev.target;
      if (math.isSpacePanGuarded(el) || isExcludedTarget(el)) {
        var wasArmed = spaceArmed || wheelPanActive || !!wheelInertiaUntil;
        disarmSpace();
        endWheelPan(true);
        if (wasArmed || isExcludedTarget(el)) return;
      }
      if (!(st.scale > 1) || !isEnabled() || isBlocked() || isExcludedModalOpen() || pan || spaceArmed) return;
      if (!el || !doc || el === doc.body || el === doc.documentElement || el.tagName === 'DIALOG') return;
      if (hud && hud.contains && hud.contains(el)) return;
      if (el.closest && el.closest('.select-menu')) return;
      if (el.closest && el.closest('.lw-no-zoom-pan')) return;
      if (isExcludedTarget(el)) return;
      var hostDlg = el.closest ? el.closest('dialog[open]') : null;
      if (hostDlg && isExcludedDialog(hostDlg)) return;
      syncTopLayer(true);
      if (!(st.scale > 1) || typeof el.getBoundingClientRect !== 'function') return;
      var r = el.getBoundingClientRect();
      if (!r.width || !r.height) return;
      var delta = math.panDeltaForRect(r, root.innerWidth, root.innerHeight, 16, 'focus');
      if (Math.abs(delta.dx) > 1 || Math.abs(delta.dy) > 1) {
        st = math.panBy(st, delta.dx, delta.dy, root.innerWidth, root.innerHeight);
        applyTransform(false);
        notifyChange();
      }
    }

    function onDialogCloseCapture(ev) {
      if (destroyed) return;
      var dlg = ev.target;
      if (hud && dlg && dlg.contains && dlg.contains(hud)) restoreHudHome();
      clearElementTransform(dlg);
      if (transformedEls) transformedEls.delete(dlg);
      var idx = openDialogStack.indexOf(dlg);
      if (idx !== -1) openDialogStack.splice(idx, 1);
      disarmSpace();
      endWheelPan(true);
      if (pan && pan.kind === 'space') endPan('cancel');
      syncTopLayer(false);
    }

    function onTopLayerSync() {
      syncTopLayer(true);
    }

    function onResize() {
      if (destroyed) return;
      if (!isEnabled()) {
        setZoomArm(false);
        if (st.scale > 1) reset({ silent: true });
        return;
      }
      if (st.scale > 1) {
        var clamped = math.clampPan(st.tx, st.ty, st.scale, root.innerWidth, root.innerHeight);
        st.tx = clamped.tx;
        st.ty = clamped.ty;
        applyTransform(false);
        notifyChange();
      }
    }

    function onBlur() {
      setZoomArm(false);
      altUsedForZoom = false;
      pendingClickAfterPan = false;
      suppressClickUntil = 0;
      clearDeferredClick();
      disarmSpace();
      endWheelPan(true);
      endPan('cancel');
    }

    function onWindowLeave(ev) {
      if (!ev || ev.relatedTarget == null) clearWheelInertia();
    }

    function onVisibilityChange() {
      if (doc && doc.hidden) {
        setZoomArm(false);
        altUsedForZoom = false;
        pendingClickAfterPan = false;
        suppressClickUntil = 0;
        clearDeferredClick();
        disarmSpace();
        endWheelPan(true);
        endPan('cancel');
      }
    }

    function isFocusableVisible(el) {
      if (!el || el.hidden || el.disabled) return false;
      if (hud && (el === hud || (hud.contains && hud.contains(el)))) return false;
      if (el.closest && el.closest('[hidden], [inert]')) return false;
      if (el.getAttribute && el.getAttribute('aria-hidden') === 'true') return false;
      if (typeof el.tabIndex === 'number' && el.tabIndex < 0) return false;
      if (typeof root.getComputedStyle === 'function') {
        var cs = root.getComputedStyle(el);
        if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) return false;
      }
      if (typeof el.getClientRects === 'function' && !el.getClientRects().length) return false;
      return true;
    }

    function focusDialogControl(dlg) {
      if (!dlg || !doc) return false;
      var sel = 'button:not([disabled]), [href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
      var nodes = dlg.querySelectorAll ? dlg.querySelectorAll(sel) : [];
      for (var i = 0; i < nodes.length; i++) {
        var el = nodes[i];
        if (!isFocusableVisible(el)) continue;
        if (typeof el.focus === 'function') el.focus({ preventScroll: true });
        if (doc.activeElement === el || (dlg.contains && dlg.contains(doc.activeElement) && doc.activeElement !== doc.body)) {
          return true;
        }
      }
      var heading = dlg.querySelector ? dlg.querySelector('[tabindex="-1"]') : null;
      if (heading && !(heading.closest && heading.closest('[hidden]')) && typeof heading.focus === 'function') {
        heading.focus({ preventScroll: true });
        if (doc.activeElement === heading) return true;
      }
      if (typeof dlg.focus === 'function') dlg.focus({ preventScroll: true });
      return !!(dlg.contains && dlg.contains(doc.activeElement));
    }

    function onResetClick(ev) {
      if (ev) ev.stopPropagation();
      var prevDialog = hud && hud.closest ? hud.closest('dialog[open]') : null;
      reset({ announce: true });
      if (prevDialog && prevDialog.open && doc) {
        focusDialogControl(prevDialog);
      } else if (doc && resetBtn && doc.activeElement === resetBtn) {
        resetBtn.blur();
      }
    }

    syncOpenDialogStack();
    if (typeof root.ResizeObserver === 'function') {
      resizeObs = new root.ResizeObserver(function () {
        if (!destroyed && st.scale > 1 && !syncing) applyTransform(!!pan);
      });
    }
    if (typeof root.MutationObserver === 'function' && doc && doc.body) {
      topObserver = new root.MutationObserver(function (records) {
        var relevant = false;
        for (var i = 0; i < records.length && !relevant; i++) {
          var rec = records[i];
          if (hud && (rec.target === hud || (hud.contains && hud.contains(rec.target)))) continue;
          if (rec.type === 'attributes') {
            if (isTopLayerNode(rec.target)) relevant = true;
          } else if (rec.type === 'childList') {
            for (var a = 0; a < rec.addedNodes.length && !relevant; a++) {
              if (nodeTouchesTopLayer(rec.addedNodes[a])) relevant = true;
            }
            for (var r = 0; r < rec.removedNodes.length && !relevant; r++) {
              if (nodeTouchesTopLayer(rec.removedNodes[r])) relevant = true;
            }
          }
        }
        if (relevant) syncTopLayer(true);
      });
      topObserver.observe(doc.body, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ['open', 'hidden', 'class'],
      });
    }

    root.addEventListener('wheel', onWheel, { passive: false, capture: true });
    root.addEventListener('mousedown', onMouseDown, { passive: false, capture: true });
    root.addEventListener('pointerdown', onPointerDown, true);
    root.addEventListener('auxclick', onAuxClick, true);
    root.addEventListener('click', onClickCapture, true);
    root.addEventListener('keydown', onKeyDown, true);
    root.addEventListener('keyup', onKeyUp, true);
    root.addEventListener('lyra:top-layer-sync', onTopLayerSync);
    root.addEventListener('resize', onResize);
    root.addEventListener('blur', onBlur);
    root.addEventListener('mouseout', onWindowLeave);
    if (doc) {
      doc.addEventListener('focusin', onFocusIn, true);
      doc.addEventListener('close', onDialogCloseCapture, true);
      doc.addEventListener('visibilitychange', onVisibilityChange);
      if (doc.documentElement) doc.documentElement.addEventListener('pointerleave', onWindowLeave);
    }
    if (resetBtn) resetBtn.addEventListener('click', onResetClick);

    var api = {
      adoptWheel: applyWheelEvent,
      setZoomArm: setZoomArm,
      isZoomArmed: function () { return zoomArmed; },
      beginExternalPan: beginExternalPan,
      moveExternalPan: moveExternalPan,
      endExternalPan: endExternalPan,
      reset: reset,
      syncTopLayer: syncTopLayer,
      getState: function () { return { scale: st.scale, tx: st.tx, ty: st.ty }; },
      isZoomed: function () { return st.scale > 1; },
      isPanning: function () { return !!((pan && pan.moved) || wheelPanActive); },
      isSpaceArmed: function () { return spaceArmed; },
      setExternalSpaceArm: setExternalSpaceArm,
      destroy: function () {
        if (destroyed) return;
        setZoomArm(false);
        destroyed = true;
        clearSettle();
        hideHint();
        endPan('cancel');
        unbindExternalPanFallback();
        endWheelPan(true);
        clearDeferredClick();
        disarmSpace();
        clearFrameGate();
        if (topObserver) {
          topObserver.disconnect();
          topObserver = null;
        }
        root.removeEventListener('wheel', onWheel, { passive: false, capture: true });
        root.removeEventListener('mousedown', onMouseDown, { passive: false, capture: true });
        root.removeEventListener('pointerdown', onPointerDown, true);
        root.removeEventListener('auxclick', onAuxClick, true);
        root.removeEventListener('click', onClickCapture, true);
        root.removeEventListener('keydown', onKeyDown, true);
        root.removeEventListener('keyup', onKeyUp, true);
        root.removeEventListener('lyra:top-layer-sync', onTopLayerSync);
        root.removeEventListener('resize', onResize);
        root.removeEventListener('blur', onBlur);
        root.removeEventListener('mouseout', onWindowLeave);
        if (doc) {
          doc.removeEventListener('focusin', onFocusIn, true);
          doc.removeEventListener('close', onDialogCloseCapture, true);
          doc.removeEventListener('visibilitychange', onVisibilityChange);
          if (doc.documentElement) doc.documentElement.removeEventListener('pointerleave', onWindowLeave);
        }
        if (resetBtn) resetBtn.removeEventListener('click', onResetClick);
        st = math.initial();
        applyTransform(false);
        openDialogStack.length = 0;
        if (activeInstance === api) activeInstance = null;
      },
    };
    activeInstance = api;
    return api;
  }

  root.LyraViewportZoom = {
    version: '2.0.0',
    math: math,
    getActiveState: function () {
      return activeInstance ? activeInstance.getState() : math.initial();
    },
    // Task #440: lazy widgets.js forwards a widget frame's Space here (app.js stays untouched).
    setExternalSpaceArm: function (on, opts) {
      return activeInstance ? activeInstance.setExternalSpaceArm(on, opts) : false;
    },
    create: create,
  };
})(typeof window !== 'undefined' ? window : globalThis);
