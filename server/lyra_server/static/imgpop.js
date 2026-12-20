// Lyra imgpop.js: zoom-and-pan image viewer in a native <dialog> (zero dependencies).
//
//   LyraImgPop.bind(root)            delegate clicks / Enter / Space on thumbnails
//   LyraImgPop.enhance(img)          mark one thumbnail as an accessible zoom trigger
//   LyraImgPop.collectGallery(img)   collect ordered sibling strip images around thumb
//   LyraImgPop.openThumb(img)        open viewer with collected gallery from thumb
//   LyraImgPop.open(src, options)    { alt, href, trigger, items, index, thumbSrc, thumbEl }
//   LyraImgPop.close()
//
// Zoom runs from 100% (image fitted to the frame) to 800%. Wheel zoom is anchored at the
// cursor, drag pans when zoomed, double-click or double-tap toggles 100% / 250% at the
// pointer, two-finger pinch zooms around the midpoint, and "1:1" resets to the fit.
// Geometry lives in pure functions (LyraImgPop.math) so it can be tested without a DOM.
(function (root) {
  'use strict';

  var MIN = 1;
  var MAX = 8;
  var DOUBLE_ZOOM = 2.5;
  var WHEEL_K = 0.0018;
  var KEY_STEP = 1.25;
  var PAN_STEP = 48;
  var TAP_MS = 300;
  var TAP_SLOP = 24;
  var DRAG_SLOP = 4;
  var THUMBS = '.image-strip img, .staged-image img, img[data-imgpop]';
  var SVG_NS = 'http://www.w3.org/2000/svg';

  // ===========================================================================
  // Pure geometry
  // ===========================================================================

  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

  // Fit so the image fills the frame on one axis (the 100% state).
  function fit(natW, natH, vpW, vpH) {
    if (!(natW > 0 && natH > 0 && vpW > 0 && vpH > 0)) return { w: 0, h: 0, factor: 1 };
    var f = Math.min(vpW / natW, vpH / natH);
    return { w: natW * f, h: natH * f, factor: f };
  }

  function clampPan(pan, base, vp, zoom) {
    var m = Math.max(0, (base * zoom - vp) / 2);
    return clamp(pan, -m, m);
  }

  // Zoom to `next`, keeping the image point under (px, py) fixed. Points are relative to
  // the viewport centre, which is also the image centre at pan (0, 0).
  function zoomAt(st, next, px, py) {
    var z = clamp(next, MIN, MAX);
    var r = z / st.zoom;
    var out = copy(st);
    out.zoom = z;
    out.panX = clampPan(px - (px - st.panX) * r, st.baseW, st.vpW, z);
    out.panY = clampPan(py - (py - st.panY) * r, st.baseH, st.vpH, z);
    return out;
  }

  function panBy(st, dx, dy) {
    var out = copy(st);
    out.panX = clampPan(st.panX + dx, st.baseW, st.vpW, st.zoom);
    out.panY = clampPan(st.panY + dy, st.baseH, st.vpH, st.zoom);
    return out;
  }

  function wheelDelta(ev) {
    var d = ev.deltaY || 0;
    if (ev.deltaMode === 1) d *= 16;
    else if (ev.deltaMode === 2) d *= 240;
    return d;
  }

  function wheelZoom(zoom, delta) { return clamp(zoom * Math.exp(-delta * WHEEL_K), MIN, MAX); }

  function toggleTarget(zoom) { return zoom > 1.001 ? MIN : DOUBLE_ZOOM; }

  function copy(st) {
    return { zoom: st.zoom, panX: st.panX, panY: st.panY, baseW: st.baseW, baseH: st.baseH,
             vpW: st.vpW, vpH: st.vpH };
  }

  function initial() { return { zoom: 1, panX: 0, panY: 0, baseW: 0, baseH: 0, vpW: 0, vpH: 0 }; }

  function viewerSrc(src) {
    var s = String(src || '');
    var m = /^((?:https?:\/\/[^/?#]+)?\/api\/v1\/attachments\/\d+)(\?[^#]*)?(#.*)?$/i.exec(s);
    if (!m) return s;
    var base = m[1];
    var q = m[2] || '';
    var hash = m[3] || '';
    if (/[?&](?:thumb|view|metadata)=/i.test(q)) return s;
    if (!q || q === '?') return base + '?view=1' + hash;
    return base + '?view=1&' + q.slice(1) + hash;
  }

  var math = { MIN: MIN, MAX: MAX, DOUBLE_ZOOM: DOUBLE_ZOOM, clamp: clamp, fit: fit,
               clampPan: clampPan, zoomAt: zoomAt, panBy: panBy, wheelDelta: wheelDelta,
               wheelZoom: wheelZoom, toggleTarget: toggleTarget, initial: initial,
               viewerSrc: viewerSrc };

  // ===========================================================================
  // DOM viewer (singleton dialog, built on first use)
  // ===========================================================================

  var ui = null;
  var st = initial();
  var pointers = new Map();
  var gesture = null;
  var lastTap = null;
  var justDragged = false;
  var trigger = null;
  var initialTrigger = null;
  var gallery = [];
  var galleryIndex = 0;
  var loadSeq = 0;
  var loadedSeq = 0;
  var preloaded = new Set();
  var natural = { w: 0, h: 0 };
  var touchToggleAt = 0;          // browsers may also fire dblclick after a double-tap
  var SWIPE_MIN = 56;
  var THUMB_W = 240;
  var THUMB_H = 144;

  function icon(doc, d) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '18');
    svg.setAttribute('height', '18');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var path = doc.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', d);
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '2');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(path);
    return svg;
  }

  function build(doc) {
    var dialog = doc.createElement('dialog');
    dialog.id = 'imgpop-dialog';
    dialog.className = 'lyra-imgpop-dialog';
    dialog.setAttribute('aria-label', 'Image viewer');

    var frame = doc.createElement('div');
    frame.className = 'lyra-imgpop-frame';
    var viewport = doc.createElement('div');
    viewport.className = 'lyra-imgpop-viewport';
    var img = doc.createElement('img');
    img.className = 'lyra-imgpop-img';
    img.setAttribute('alt', '');
    img.setAttribute('draggable', 'false');
    img.setAttribute('decoding', 'async');
    var preview = doc.createElement('img');
    preview.className = 'lyra-imgpop-preview';
    preview.setAttribute('alt', '');
    preview.setAttribute('aria-hidden', 'true');
    preview.setAttribute('draggable', 'false');
    preview.hidden = true;
    var spin = doc.createElement('span');
    spin.className = 'lyra-imgpop-spin';
    spin.setAttribute('aria-hidden', 'true');
    spin.hidden = true;
    var error = doc.createElement('p');
    error.className = 'lyra-imgpop-error';
    error.hidden = true;
    error.textContent = 'This image could not be loaded.';
    viewport.appendChild(img);
    viewport.appendChild(preview);
    viewport.appendChild(spin);
    viewport.appendChild(error);

    var prevBtn = doc.createElement('button');
    prevBtn.type = 'button';
    prevBtn.className = 'lyra-imgpop-nav is-prev ctl-face is-icon';
    prevBtn.setAttribute('aria-label', 'Previous image');
    prevBtn.dataset.tip = 'Previous image (A)';
    prevBtn.hidden = true;
    prevBtn.appendChild(icon(doc, 'M15 18l-6-6 6-6'));
    var nextBtn = doc.createElement('button');
    nextBtn.type = 'button';
    nextBtn.className = 'lyra-imgpop-nav is-next ctl-face is-icon';
    nextBtn.setAttribute('aria-label', 'Next image');
    nextBtn.dataset.tip = 'Next image (D)';
    nextBtn.hidden = true;
    nextBtn.appendChild(icon(doc, 'M9 18l6-6-6-6'));

    var bar = doc.createElement('div');
    bar.className = 'lyra-imgpop-bar';
    bar.setAttribute('role', 'toolbar');
    bar.setAttribute('aria-label', 'Image controls');
    var pos = doc.createElement('span');
    pos.className = 'lyra-imgpop-pos tnum';
    pos.setAttribute('aria-live', 'polite');
    pos.hidden = true;
    var readout = doc.createElement('output');
    readout.className = 'lyra-imgpop-zoom';
    readout.textContent = '100%';
    var reset = doc.createElement('button');
    reset.type = 'button';
    reset.className = 'lyra-imgpop-btn lyra-imgpop-reset ctl-face';
    reset.textContent = '1:1';
    reset.setAttribute('aria-label', 'Reset zoom to fit');
    reset.dataset.tip = 'Reset zoom (0)';
    var open = doc.createElement('a');
    open.className = 'lyra-imgpop-btn ctl-face is-icon';
    open.setAttribute('target', '_blank');
    open.setAttribute('rel', 'noopener noreferrer');
    open.setAttribute('aria-label', 'Open original image');
    open.dataset.tip = 'Open original image';
    open.appendChild(icon(doc, 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5'));
    var close = doc.createElement('button');
    close.type = 'button';
    close.className = 'lyra-imgpop-btn lyra-imgpop-close ctl-face is-icon';
    close.setAttribute('aria-label', 'Close image viewer');
    close.dataset.tip = 'Close (Esc)';
    close.appendChild(icon(doc, 'M6 6l12 12M18 6L6 18'));
    bar.appendChild(pos);
    bar.appendChild(readout);
    bar.appendChild(reset);
    bar.appendChild(open);
    bar.appendChild(close);

    frame.appendChild(viewport);
    frame.appendChild(prevBtn);
    frame.appendChild(nextBtn);
    frame.appendChild(bar);
    dialog.appendChild(frame);
    doc.body.appendChild(dialog);

    ui = { doc: doc, dialog: dialog, viewport: viewport, img: img, preview: preview, spin: spin,
           error: error, prev: prevBtn, next: nextBtn, pos: pos, readout: readout,
           reset: reset, open: open, close: close };

    prevBtn.addEventListener('click', function () { step(-1); });
    nextBtn.addEventListener('click', function () { step(1); });
    reset.addEventListener('click', function () { setState(zoomAt(st, MIN, 0, 0)); });
    close.addEventListener('click', function () { closeViewer(); });
    dialog.addEventListener('click', function (ev) {
      if (ev.target === dialog && !justDragged) closeViewer();
    });
    dialog.addEventListener('cancel', function (ev) {
      // Restore focus now so the queued close event preserves the user's next focus.
      ev.preventDefault();
      closeViewer();
    });
    dialog.addEventListener('close', onClosed);
    dialog.addEventListener('keydown', onKey);
    viewport.addEventListener('wheel', onWheel, { passive: false });
    viewport.addEventListener('pointerdown', onPointerDown);
    viewport.addEventListener('pointermove', onPointerMove);
    viewport.addEventListener('pointerup', onPointerUp);
    viewport.addEventListener('pointercancel', onPointerUp);
    viewport.addEventListener('dblclick', onDblClick);
    img.addEventListener('load', function () {
      var seq = Number(img.dataset.loadSeq || 0);
      if (seq !== loadSeq) return;
      finishLoad(seq);
    });
    img.addEventListener('error', function () {
      var seq = Number(img.dataset.loadSeq || 0);
      if (seq !== loadSeq) return;
      if (ui) {
        ui.viewport.classList.remove('is-loading');
        ui.spin.hidden = true;
        ui.preview.hidden = true;
        ui.error.hidden = false;
      }
    });
    var win = doc.defaultView || root;
    if (typeof win.ResizeObserver === 'function') {
      new win.ResizeObserver(function () { if (dialog.open) relayout(false); }).observe(viewport);
    } else {
      win.addEventListener('resize', function () { if (dialog.open) relayout(false); });
    }
    return ui;
  }

  function ensure(doc) { return ui && ui.doc === doc && ui.dialog.isConnected ? ui : build(doc); }

  function relayout(resetZoom) {
    var vw = ui.viewport.clientWidth;
    var vh = ui.viewport.clientHeight;
    var f = fit(natural.w, natural.h, vw, vh);
    var next = resetZoom ? initial() : copy(st);
    next.baseW = f.w; next.baseH = f.h; next.vpW = vw; next.vpH = vh;
    next.panX = clampPan(next.panX, next.baseW, vw, next.zoom);
    next.panY = clampPan(next.panY, next.baseH, vh, next.zoom);
    setState(next);
  }

  function setState(next) {
    st = next;
    if (!ui) return;
    var img = ui.img;
    if (st.baseW > 0) {
      img.style.width = st.baseW + 'px';
      img.style.height = st.baseH + 'px';
    }
    img.style.transform = 'translate3d(' + st.panX.toFixed(2) + 'px, ' + st.panY.toFixed(2) + 'px, 0) scale(' +
      st.zoom.toFixed(4) + ')';
    var pct = Math.round(st.zoom * 100) + '%';
    ui.readout.textContent = pct;
    ui.readout.setAttribute('aria-label', 'Zoom ' + pct);
    ui.reset.disabled = st.zoom <= 1.001;
    ui.viewport.classList.toggle('is-zoomed', st.zoom > 1.001);
  }

  function centrePoint(ev) {
    var r = ui.viewport.getBoundingClientRect();
    return { x: ev.clientX - (r.left + r.width / 2), y: ev.clientY - (r.top + r.height / 2) };
  }

  function onWheel(ev) {
    ev.preventDefault();
    var p = centrePoint(ev);
    setState(zoomAt(st, wheelZoom(st.zoom, wheelDelta(ev)), p.x, p.y));
  }

  function onDblClick(ev) {
    if (ev.pointerType === 'touch' || Date.now() - touchToggleAt < 600) return;
    var p = centrePoint(ev);
    setState(zoomAt(st, toggleTarget(st.zoom), p.x, p.y));
  }

  function pinchInfo() {
    var pts = Array.from(pointers.values());
    var dx = pts[1].x - pts[0].x;
    var dy = pts[1].y - pts[0].y;
    return { dist: Math.hypot(dx, dy) || 1, mid: { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 } };
  }

  function onPointerDown(ev) {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    try { ui.viewport.setPointerCapture(ev.pointerId); } catch (_e) { /* synthetic or lost pointer */ }
    justDragged = false;
    if (pointers.size === 1) {
      gesture = { kind: 'drag', x: ev.clientX, y: ev.clientY, panX: st.panX, panY: st.panY, moved: 0,
                  t: Date.now(), touch: ev.pointerType !== 'mouse', fromPinch: false };
      ui.viewport.classList.toggle('is-dragging', st.zoom > 1.001);
    } else if (pointers.size === 2) {
      var info = pinchInfo();
      gesture = { kind: 'pinch', dist: info.dist, mid: info.mid, moved: 99, fromPinch: true };
    }
  }

  function onPointerMove(ev) {
    if (!pointers.has(ev.pointerId) || !gesture) return;
    pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (gesture.kind === 'pinch' && pointers.size >= 2) {
      var info = pinchInfo();
      var r = ui.viewport.getBoundingClientRect();
      var cx = r.left + r.width / 2;
      var cy = r.top + r.height / 2;
      var next = zoomAt(st, st.zoom * (info.dist / gesture.dist), info.mid.x - cx, info.mid.y - cy);
      next = panBy(next, info.mid.x - gesture.mid.x, info.mid.y - gesture.mid.y);
      gesture.dist = info.dist;
      gesture.mid = info.mid;
      justDragged = true;
      setState(next);
      return;
    }
    if (gesture.kind === 'drag') {
      var dx = ev.clientX - gesture.x;
      var dy = ev.clientY - gesture.y;
      gesture.moved = Math.max(gesture.moved, Math.hypot(dx, dy));
      if (gesture.moved > DRAG_SLOP) justDragged = true;
      if (st.zoom > 1.001) {
        var out = copy(st);
        out.panX = clampPan(gesture.panX + dx, st.baseW, st.vpW, st.zoom);
        out.panY = clampPan(gesture.panY + dy, st.baseH, st.vpH, st.zoom);
        setState(out);
      }
    }
  }

  function onPointerUp(ev) {
    if (!pointers.has(ev.pointerId)) return;
    var isSwipe = ev.type === 'pointerup' && gesture && gesture.kind === 'drag' && gesture.touch &&
      !gesture.fromPinch && pointers.size === 1 && st.zoom <= 1.001 && gallery.length > 1;
    var sdx = isSwipe ? (ev.clientX - gesture.x) : 0;
    var sdy = isSwipe ? (ev.clientY - gesture.y) : 0;
    var swiped = isSwipe && Math.abs(sdx) >= SWIPE_MIN && Math.abs(sdx) > Math.abs(sdy) * 1.5;
    var wasTap = !swiped && gesture && gesture.kind === 'drag' && gesture.touch && gesture.moved <= DRAG_SLOP &&
      Date.now() - gesture.t < TAP_MS;
    pointers.delete(ev.pointerId);
    try { ui.viewport.releasePointerCapture(ev.pointerId); } catch (_e) { /* already released */ }
    ui.viewport.classList.remove('is-dragging');
    if (swiped) {
      justDragged = true;
      lastTap = null;
      step(sdx < 0 ? 1 : -1);
    } else if (wasTap) {
      var now = Date.now();
      if (lastTap && now - lastTap.t <= TAP_MS &&
          Math.hypot(ev.clientX - lastTap.x, ev.clientY - lastTap.y) <= TAP_SLOP) {
        var p = centrePoint(ev);
        setState(zoomAt(st, toggleTarget(st.zoom), p.x, p.y));
        lastTap = null;
        touchToggleAt = now;
      } else {
        lastTap = { t: now, x: ev.clientX, y: ev.clientY };
      }
    }
    if (pointers.size === 1) {
      // Pinch ended with one finger still down: continue as a drag from here.
      var rest = Array.from(pointers.values())[0];
      gesture = { kind: 'drag', x: rest.x, y: rest.y, panX: st.panX, panY: st.panY, moved: 99, t: 0, touch: true, fromPinch: true };
    } else if (pointers.size === 0) {
      gesture = null;
      // Let the click that follows a drag pass without closing the dialog.
      (ui.doc.defaultView || root).setTimeout(function () { justDragged = false; }, 0);
    }
  }

  function onKey(ev) {
    var handled = true;
    var bare = !ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.shiftKey && !ev.repeat && !ev.isComposing && ev.keyCode !== 229;
    switch (ev.key) {
      case '+': case '=': setState(zoomAt(st, st.zoom * KEY_STEP, 0, 0)); break;
      case '-': case '_': setState(zoomAt(st, st.zoom / KEY_STEP, 0, 0)); break;
      case '0': setState(zoomAt(st, MIN, 0, 0)); break;
      case 'a': case 'd':
        if (bare && gallery.length > 1) {
          ev.stopPropagation();
          step(ev.key === 'a' ? -1 : 1);
        } else handled = false;
        break;
      case 'ArrowLeft':
        if (st.zoom <= 1.001 && gallery.length > 1) step(-1);
        else setState(panBy(st, PAN_STEP, 0));
        break;
      case 'ArrowRight':
        if (st.zoom <= 1.001 && gallery.length > 1) step(1);
        else setState(panBy(st, -PAN_STEP, 0));
        break;
      case 'ArrowUp': setState(panBy(st, 0, PAN_STEP)); break;
      case 'ArrowDown': setState(panBy(st, 0, -PAN_STEP)); break;
      case 'Escape': ev.stopPropagation(); closeViewer(); break;
      default: handled = false;
    }
    if (handled) ev.preventDefault();
  }

  function onClosed() {
    if (ui && ui.dialog.open) return;
    loadSeq++;
    loadedSeq = 0;
    pointers.clear();
    gesture = null;
    lastTap = null;
    justDragged = false;
    gallery = [];
    galleryIndex = 0;
    initialTrigger = null;
    st = initial();
    if (ui) {
      ui.img.removeAttribute('src');
      ui.img.style.transform = '';
      ui.preview.hidden = true;
      ui.preview.removeAttribute('src');
      ui.spin.hidden = true;
      ui.prev.hidden = true;
      ui.next.hidden = true;
      ui.pos.hidden = true;
      ui.viewport.classList.remove('is-zoomed', 'is-dragging', 'is-loading');
    }
    var t = trigger;
    trigger = null;
    if (t && t.isConnected && typeof t.focus === 'function') t.focus();
  }

  function safeHref(href) {
    var s = String(href || '');
    return /^(https?:\/\/|\/(?!\/))/i.test(s) ? s : null;
  }

  function isThumbFullRes(item) {
    var el = item && item.thumbEl;
    return !!(el && el.complete && (el.naturalWidth > THUMB_W || el.naturalHeight > THUMB_H) && item.thumbSrc);
  }

  function preloadAdjacent(idx) {
    if (gallery.length < 2 || !ui) return;
    var win = (ui.doc && ui.doc.defaultView) || root;
    var ImgCtor = win.Image || root.Image;
    if (typeof ImgCtor !== 'function') return;
    [1, -1].forEach(function (d) {
      var it = gallery[idx + d];
      var target = it && it.src ? viewerSrc(it.src) : '';
      if (!target || isThumbFullRes(it) || preloaded.has(target)) return;
      preloaded.add(target);
      var pre = new ImgCtor();
      pre.src = target;
    });
  }

  function finishLoad(seq) {
    if (seq !== loadSeq || seq === loadedSeq || !ui || !ui.dialog.open) return;
    loadedSeq = seq;
    natural = { w: ui.img.naturalWidth, h: ui.img.naturalHeight };
    ui.error.hidden = true;
    ui.viewport.classList.remove('is-loading');
    ui.spin.hidden = true;
    ui.preview.hidden = true;
    ui.preview.removeAttribute('src');
    relayout(true);
    preloadAdjacent(galleryIndex);
  }

  function showItem(idx, isInitial) {
    if (!ui || idx < 0 || idx >= gallery.length) return false;
    galleryIndex = idx;
    var item = gallery[idx];
    var seq = ++loadSeq;
    loadedSeq = 0;
    if (isInitial && initialTrigger) trigger = initialTrigger;
    else if (item.trigger) trigger = item.trigger;
    natural = { w: 0, h: 0 };
    st = initial();
    setState(st);
    ui.error.hidden = true;
    ui.img.setAttribute('alt', item.alt || '');
    var href = item.href === false ? null : safeHref(item.href || item.src);
    if (href) { ui.open.setAttribute('href', href); ui.open.hidden = false; }
    else { ui.open.removeAttribute('href'); ui.open.hidden = true; }
    var multi = gallery.length > 1;
    ui.prev.hidden = !multi;
    ui.next.hidden = !multi;
    ui.pos.hidden = !multi;
    if (multi) {
      var activeEl = ui.doc.activeElement;
      ui.pos.textContent = (idx + 1) + ' / ' + gallery.length;
      ui.prev.disabled = idx <= 0;
      ui.next.disabled = idx >= gallery.length - 1;
      if (!isInitial) {
        if (activeEl === ui.prev && ui.prev.disabled) (!ui.next.disabled ? ui.next : ui.close).focus({ preventScroll: true });
        else if (activeEl === ui.next && ui.next.disabled) (!ui.prev.disabled ? ui.prev : ui.close).focus({ preventScroll: true });
      }
    }
    var dedup = isThumbFullRes(item);
    var displaySrc = dedup ? item.thumbSrc : viewerSrc(item.src);
    if (!dedup && item.thumbSrc && item.thumbSrc !== displaySrc) {
      ui.preview.setAttribute('src', item.thumbSrc);
      ui.preview.hidden = false;
    } else {
      ui.preview.hidden = true;
      ui.preview.removeAttribute('src');
    }
    ui.viewport.classList.add('is-loading');
    ui.spin.hidden = false;
    ui.img.dataset.loadSeq = String(seq);
    ui.img.setAttribute('src', displaySrc);
    if (ui.img.complete && ui.img.naturalWidth > 0) finishLoad(seq);
    return true;
  }

  function step(delta) {
    if (gallery.length <= 1) return false;
    return showItem(galleryIndex + delta, false);
  }

  function itemFromThumb(el) {
    var link = el.closest ? el.closest('a') : null;
    var full = (el.dataset && el.dataset.fullSrc) || el.currentSrc || el.getAttribute('src') || el.src || '';
    var tSrc = el.currentSrc || el.getAttribute('src') || el.src || '';
    return { src: full, thumbSrc: tSrc, thumbEl: el, alt: el.alt || '', href: link ? link.href : full, trigger: el };
  }

  function collectGallery(img) {
    if (!img) return { items: [], index: 0 };
    var strip = (img.closest && img.closest('.image-strip')) ||
      (img.closest && img.closest('.staged-image') && img.closest('.staged-image').parentElement);
    if (!strip) return { items: [itemFromThumb(img)], index: 0 };
    var raw = strip.matches && strip.matches('.image-strip')
      ? strip.querySelectorAll('img')
      : strip.querySelectorAll('.staged-image img, .image-strip img');
    var els = Array.prototype.filter.call(raw, function (el) {
      return el === img || (el.matches && el.matches(THUMBS));
    });
    if (!els.length) els = [img];
    var idx = Math.max(0, els.indexOf(img));
    return { items: els.map(itemFromThumb), index: idx };
  }

  function openCitation(id, url, alt, triggerEl) {
    var doc = (triggerEl && triggerEl.ownerDocument) || root.document;
    var numId = Number(id);
    var sel = '.image-strip img[data-attachment-id="' + numId + '"], .staged-image img[data-attachment-id="' + numId + '"]';
    var scoped = triggerEl && triggerEl.closest ? triggerEl.closest('.msg') : null;
    var thumbEl = (scoped && scoped.querySelector(sel)) || (doc && doc.querySelector(sel)) || null;
    if (thumbEl) {
      var gal = collectGallery(thumbEl);
      if (gal.items.length > 1) {
        return open(gal.items[gal.index].src, { items: gal.items, index: gal.index, trigger: triggerEl || thumbEl });
      }
    }
    return open(url, {
      alt: alt, href: url, trigger: triggerEl || null,
      thumbEl: thumbEl, thumbSrc: thumbEl ? (thumbEl.currentSrc || thumbEl.getAttribute('src') || '') : '',
    });
  }

  function openThumb(img) {
    if (!img) return false;
    var gal = collectGallery(img);
    var cur = gal.items[gal.index] || itemFromThumb(img);
    return open(cur.src, {
      alt: cur.alt, href: cur.href, thumbSrc: cur.thumbSrc, thumbEl: cur.thumbEl,
      trigger: img, items: gal.items, index: gal.index,
    });
  }

  function open(src, options) {
    var o = options || {};
    var doc = o.document || (o.trigger && o.trigger.ownerDocument) || root.document;
    var u = ensure(doc);
    initialTrigger = o.trigger || null;
    if (Array.isArray(o.items) && o.items.length) {
      gallery = o.items.map(function (it) {
        return {
          src: it.src, thumbSrc: it.thumbSrc || '', thumbEl: it.thumbEl || null,
          alt: it.alt || '', href: it.href === false ? false : (it.href || it.src), trigger: it.trigger || null,
        };
      });
      galleryIndex = Math.max(0, Math.min(gallery.length - 1, Number(o.index) || 0));
    } else {
      gallery = [{
        src: src, thumbSrc: o.thumbSrc || '', thumbEl: o.thumbEl || null,
        alt: o.alt || '', href: o.href === false ? false : (o.href || src), trigger: o.trigger || null,
      }];
      galleryIndex = 0;
    }
    var cur = gallery[galleryIndex];
    var href = cur.href === false ? null : safeHref(cur.href || cur.src);
    if (typeof u.dialog.showModal !== 'function') {
      if (href) (doc.defaultView || root).open(href, '_blank', 'noopener');
      return false;
    }
    if (!u.dialog.open) u.dialog.showModal();
    showItem(galleryIndex, true);
    u.close.focus();
    return true;
  }

  function closeViewer() {
    if (!ui || !ui.dialog.open) return;
    ui.dialog.close();
    onClosed();        // reset now; the async 'close' event repeats it harmlessly
  }

  function enhance(img) {
    if (!img || img.dataset.imgpopReady) return img;
    img.dataset.imgpopReady = '1';
    img.classList.add('lyra-imgpop-thumb');
    img.setAttribute('tabindex', '0');
    img.setAttribute('role', 'button');
    img.setAttribute('aria-haspopup', 'dialog');
    if (!img.getAttribute('aria-label')) {
      img.setAttribute('aria-label', 'Open image' + (img.alt ? ': ' + img.alt : ''));
    }
    return img;
  }

  function openFromThumb(img, ev) {
    if (ev) ev.preventDefault();
    openThumb(img);
  }

  function bind(container, selector) {
    var rootEl = container || root.document;
    var sel = selector || THUMBS;
    Array.prototype.forEach.call(rootEl.querySelectorAll(sel), enhance);
    var key = 'imgpopBound' + (selector ? '_' + selector : '');
    if (rootEl.dataset && rootEl.dataset[key]) return rootEl;
    if (rootEl.dataset) rootEl.dataset[key] = '1';
    rootEl.addEventListener('click', function (ev) {
      var img = ev.target && ev.target.closest ? ev.target.closest(sel) : null;
      if (!img || !rootEl.contains(img)) return;
      if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey) return;  // keep open-in-new-tab
      enhance(img);
      openFromThumb(img, ev);
    });
    rootEl.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      var img = ev.target && ev.target.matches && ev.target.matches(sel) ? ev.target : null;
      if (!img) return;
      openFromThumb(img, ev);
    });
    return rootEl;
  }

  function resetViewer() {
    loadSeq++;
    loadedSeq = 0;
    preloaded.clear();
    trigger = null;
    initialTrigger = null;
    natural = { w: 0, h: 0 };
    if (ui) {
      ui.img.setAttribute('alt', '');
      ui.open.removeAttribute('href');
      ui.open.hidden = true;
      ui.error.hidden = true;
      if (ui.dialog.open) ui.dialog.close();
    }
    onClosed();
  }

  root.LyraImgPop = {
    version: '2.1.0',
    math: math,
    open: open,
    openThumb: openThumb,
    openCitation: openCitation,
    collectGallery: collectGallery,
    close: closeViewer,
    reset: resetViewer,
    bind: bind,
    enhance: enhance,
    isOpen: function () { return !!(ui && ui.dialog.open); },
    state: function () { return copy(st); },
    galleryState: function () { return { index: galleryIndex, length: gallery.length }; },
  };
})(typeof window !== 'undefined' ? window : globalThis);
