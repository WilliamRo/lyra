// Lyra viewport-zoom.js: desktop-only cursor-anchored magnifier zoom (100%-300%)
// and clamped middle-drag ROI panning over #main.
(function (root) {
  'use strict';

  var math = {
    MIN: 1,
    MAX: 3,
    SNAP_EPS: 0.02,
    WHEEL_K: 0.0022,
    WHEEL_CLAMP: 240,
    PAN_THRESHOLD_PX: 5,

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

    isZoomWheel: function (ev, isMac) {
      if (!ev || ev.ctrlKey || ev.shiftKey) return false;
      if (isMac) return (!!ev.metaKey && !ev.altKey) || (!!ev.altKey && !ev.metaKey);
      return !!ev.altKey && !ev.metaKey;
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

  function isExcludedTarget(el) {
    return !!(el && el.closest && el.closest('#imgpop-dialog, #th-gantt, .tg-root, .work-pop'));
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

    var st = math.initial();
    var settleTimer = 0;
    var rafId = 0;
    var pan = null;
    var suppressAuxUntil = 0;
    var altUsedForZoom = false;
    var destroyed = false;

    function clearSettle() {
      if (settleTimer) {
        clearTimeout(settleTimer);
        settleTimer = 0;
      }
    }

    function scheduleSettle() {
      clearSettle();
      if (!(st.scale > 1) || pan) return;
      // Settle onto a 2D translate() matrix after motion stops so Retina/HiDPI re-rasterizes crisp vectors.
      settleTimer = setTimeout(function () {
        settleTimer = 0;
        if (!destroyed && !pan && st.scale > 1) applyTransform(false);
      }, 120);
    }

    function notifyChange() {
      try {
        root.dispatchEvent(new Event('lyra:zoom-change'));
      } catch (_e) { /* ignore */ }
    }

    function applyTransform(immediate3d) {
      clearSettle();
      if (!target) return;
      if (!(st.scale > 1)) {
        st = math.initial();
        target.style.transform = '';
        target.style.transformOrigin = '';
        if (doc && doc.documentElement) doc.documentElement.classList.remove('is-viewport-zoomed');
        if (doc && doc.body) doc.body.classList.remove('is-viewport-panning');
        if (hud) hud.hidden = true;
        if (pctEl) pctEl.textContent = '100%';
      } else {
        var tx = Math.round(st.tx * 100) / 100;
        var ty = Math.round(st.ty * 100) / 100;
        var sc = Math.round(st.scale * 10000) / 10000;
        target.style.transformOrigin = '0 0';
        target.style.transform = immediate3d
          ? ('translate3d(' + tx + 'px, ' + ty + 'px, 0) scale(' + sc + ')')
          : ('translate(' + tx + 'px, ' + ty + 'px) scale(' + sc + ')');
        if (doc && doc.documentElement) doc.documentElement.classList.add('is-viewport-zoomed');
        if (pctEl) pctEl.textContent = math.formatPercent(st.scale);
        if (hud) hud.hidden = false;
        if (immediate3d) scheduleSettle();
      }
      if (typeof o.onScaleChange === 'function') o.onScaleChange(st.scale);
    }

    function reset(rOpts) {
      endPan(false);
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
      if (destroyed || !isEnabled() || isBlocked()) return false;
      if (pan) endPan(false);
      if (evLike && evLike.altKey) altUsedForZoom = true;
      var next = math.wheelZoom(st, evLike, root.innerWidth, root.innerHeight);
      if (next.scale === st.scale && next.tx === st.tx && next.ty === st.ty) return false;
      st = next;
      if (typeof o.onInteractionStart === 'function') o.onInteractionStart();
      notifyChange();
      applyTransform(true);
      return true;
    }

    function onWheel(ev) {
      if (destroyed || !isEnabled() || isBlocked()) return;
      if (!math.isZoomWheel(ev, isMac)) return;
      if (isExcludedTarget(ev.target)) return;
      if (!Number(ev.deltaY)) return;
      ev.preventDefault();
      applyWheelEvent(ev);
    }

    function onMouseDown(ev) {
      if (destroyed || !(st.scale > 1) || ev.button !== 1) return;
      if (!isEnabled() || isBlocked()) return;
      if (ev.target && ev.target.closest && (ev.target.closest('#zoom-hud') || isExcludedTarget(ev.target))) return;
      // Block Windows/Linux middle-click autoscroll circle while preserving <5px stationary auxclick actions.
      ev.preventDefault();
    }

    function flushPan() {
      rafId = 0;
      if (!pan || !pan.moved) return;
      st = math.panBy({ scale: st.scale, tx: pan.startTx, ty: pan.startTy }, pan.lastDx, pan.lastDy, root.innerWidth, root.innerHeight);
      applyTransform(true);
    }

    function unbindPanListeners() {
      root.removeEventListener('pointermove', onPointerMove, true);
      root.removeEventListener('pointerup', onPointerUp, true);
      root.removeEventListener('pointercancel', onPointerCancel, true);
    }

    function endPan(fromPointerUp) {
      if (!pan) return;
      unbindPanListeners();
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      if (pan.moved) {
        st = math.panBy({ scale: st.scale, tx: pan.startTx, ty: pan.startTy }, pan.lastDx, pan.lastDy, root.innerWidth, root.innerHeight);
        applyTransform(true);
      }
      var wasMoved = pan.moved;
      pan = null;
      if (doc && doc.body) doc.body.classList.remove('is-viewport-panning');
      if (wasMoved && fromPointerUp) suppressAuxUntil = Date.now() + 400;
      if (st.scale > 1) scheduleSettle();
    }

    function onPointerDown(ev) {
      if (destroyed || !(st.scale > 1) || ev.button !== 1) return;
      if (ev.pointerType && ev.pointerType !== 'mouse' && ev.pointerType !== 'pen') return;
      if (!isEnabled() || isBlocked()) return;
      if (ev.target && ev.target.closest && (ev.target.closest('#zoom-hud') || isExcludedTarget(ev.target))) return;
      suppressAuxUntil = 0;
      endPan(false);
      pan = {
        id: ev.pointerId,
        startX: ev.clientX,
        startY: ev.clientY,
        startTx: st.tx,
        startTy: st.ty,
        moved: false,
        lastDx: 0,
        lastDy: 0,
      };
      root.addEventListener('pointermove', onPointerMove, { passive: false, capture: true });
      root.addEventListener('pointerup', onPointerUp, true);
      root.addEventListener('pointercancel', onPointerCancel, true);
    }

    function onPointerMove(ev) {
      if (!pan || ev.pointerId !== pan.id) return;
      if (ev.isTrusted && ev.pointerType === 'mouse' && typeof ev.buttons === 'number' && (ev.buttons & 4) === 0) {
        endPan(false);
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
      endPan(true);
    }

    function onPointerCancel(ev) {
      if (!pan || ev.pointerId !== pan.id) return;
      endPan(false);
    }

    function onAuxClick(ev) {
      if (ev.button === 1 && Date.now() < suppressAuxUntil) {
        suppressAuxUntil = 0;
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
    }

    function onKeyDown(ev) {
      if (destroyed || !(st.scale > 1)) return;
      if (!isEnabled() || isBlocked()) return;
      if (!math.isResetKey(ev, isMac)) return;
      ev.preventDefault();
      ev.stopPropagation();
      reset({ announce: true });
    }

    function onKeyUp(ev) {
      if (altUsedForZoom && ev.key === 'Alt') {
        altUsedForZoom = false;
        ev.preventDefault();
      }
    }

    function onResize() {
      if (destroyed) return;
      if (!isEnabled()) {
        if (st.scale > 1) reset({ silent: true });
        return;
      }
      if (st.scale > 1) {
        var clamped = math.clampPan(st.tx, st.ty, st.scale, root.innerWidth, root.innerHeight);
        st.tx = clamped.tx;
        st.ty = clamped.ty;
        applyTransform(false);
      }
    }

    function onBlur() {
      altUsedForZoom = false;
      endPan(false);
    }

    function onVisibilityChange() {
      if (doc && doc.hidden) {
        altUsedForZoom = false;
        endPan(false);
      }
    }

    function onResetClick() {
      reset({ announce: true });
      if (doc && resetBtn && doc.activeElement === resetBtn) resetBtn.blur();
    }

    root.addEventListener('wheel', onWheel, { passive: false, capture: true });
    root.addEventListener('mousedown', onMouseDown, { passive: false, capture: true });
    root.addEventListener('pointerdown', onPointerDown, true);
    root.addEventListener('auxclick', onAuxClick, true);
    root.addEventListener('keydown', onKeyDown, true);
    root.addEventListener('keyup', onKeyUp, true);
    root.addEventListener('resize', onResize);
    root.addEventListener('blur', onBlur);
    if (doc) doc.addEventListener('visibilitychange', onVisibilityChange);
    if (resetBtn) resetBtn.addEventListener('click', onResetClick);

    return {
      adoptWheel: applyWheelEvent,
      reset: reset,
      getState: function () { return { scale: st.scale, tx: st.tx, ty: st.ty }; },
      isZoomed: function () { return st.scale > 1; },
      isPanning: function () { return !!(pan && pan.moved); },
      destroy: function () {
        if (destroyed) return;
        destroyed = true;
        clearSettle();
        endPan(false);
        root.removeEventListener('wheel', onWheel, { passive: false, capture: true });
        root.removeEventListener('mousedown', onMouseDown, { passive: false, capture: true });
        root.removeEventListener('pointerdown', onPointerDown, true);
        root.removeEventListener('auxclick', onAuxClick, true);
        root.removeEventListener('keydown', onKeyDown, true);
        root.removeEventListener('keyup', onKeyUp, true);
        root.removeEventListener('resize', onResize);
        root.removeEventListener('blur', onBlur);
        if (doc) doc.removeEventListener('visibilitychange', onVisibilityChange);
        if (resetBtn) resetBtn.removeEventListener('click', onResetClick);
        st = math.initial();
        applyTransform(false);
      },
    };
  }

  root.LyraViewportZoom = {
    version: '1.0.0',
    math: math,
    create: create,
  };
})(typeof window !== 'undefined' ? window : globalThis);
