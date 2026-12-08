// Lyra work-pop.js: lazy hover/focus popover with pin, newline preservation, and copy.
(function (root) {
  'use strict';

  var DOC_POPS = typeof WeakMap === 'function' ? new WeakMap() : null;
  var POP_DIALOGS = typeof WeakMap === 'function' ? new WeakMap() : null;

  function node(doc, tag, cls, text, attrs) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    if (attrs) {
      for (var k in attrs) n.setAttribute(k, attrs[k]);
    }
    return n;
  }

  function on(el, evs, fn, cap) {
    evs.split(' ').forEach(function (ev) { el.addEventListener(ev, fn, !!cap); });
  }

  function metaOf(el) {
    var lc = root.LyraLifecycle;
    return lc && typeof lc.getFullMeta === 'function' ? lc.getFullMeta(el) : null;
  }

  function fullHit(doc, target) {
    var row = target && target.closest ? target.closest('.has-full') : null;
    if (!row || (doc && row.ownerDocument !== doc)) return null;
    return metaOf(row) ? row : null;
  }

  function natPop(p, show) {
    if (typeof p.showPopover !== 'function') return;
    try {
      var up = p.matches && p.matches(':popover-open');
      if (show && !up) p.showPopover();
      else if (!show && up) p.hidePopover();
    } catch (_) {}
  }

  function setPin(s, v) {
    s.pinOn = !!v;
    s.p.setAttribute('data-pinned', s.pinOn ? 'true' : 'false');
    s.pin.setAttribute('aria-pressed', s.pinOn ? 'true' : 'false');
    s.pin.textContent = s.pinOn ? 'Pinned' : 'Pin';
  }

  function setExp(el, v) {
    if (!el) return;
    el.setAttribute('aria-expanded', v ? 'true' : 'false');
    if (el.classList) el.classList.toggle('is-pop-open', !!v);
  }

  function placePop(s) {
    var a = s.a;
    var p = s.p;
    var d = s.doc;
    if (!a || !a.isConnected || !p || p.hidden) return;
    var w = d.defaultView || root;
    var de = d.documentElement;
    var vw = w.innerWidth || (de && de.clientWidth) || 800;
    var vh = w.innerHeight || (de && de.clientHeight) || 600;
    var r = a.getBoundingClientRect();
    var minX = 8;
    var maxX = vw - 8;
    if (s.host && s.host !== d.body && typeof p.showPopover !== 'function' && typeof s.host.getBoundingClientRect === 'function') {
      var hr = s.host.getBoundingClientRect();
      minX = Math.max(8, hr.left + 8);
      maxX = Math.min(vw - 8, hr.right - 8);
      p.style.maxWidth = Math.max(180, Math.floor(maxX - minX)) + 'px';
    } else {
      p.style.removeProperty('max-width');
    }
    var pw = p.offsetWidth || 320;
    var ph = p.offsetHeight || 160;
    var top = (vh - r.bottom - 14 >= ph || vh - r.bottom >= r.top) ? r.bottom + 6 : r.top - ph - 6;
    p.style.left = Math.round(Math.max(minX, Math.min(r.left, Math.max(minX, maxX - pw)))) + 'px';
    p.style.top = Math.round(Math.max(8, Math.min(top, Math.max(8, vh - ph - 8)))) + 'px';
  }

  function closePop(s, refocus) {
    if (!s) return;
    clearTimeout(s.ht);
    clearTimeout(s.ct);
    s.ht = s.ct = null;
    var prev = s.a;
    var foc = !!(refocus && s.p.contains(s.doc.activeElement) && prev && prev.isConnected && typeof prev.focus === 'function');
    setExp(prev, false);
    natPop(s.p, false);
    s.p.hidden = true;
    if (s.doc && s.doc.body && s.p.parentNode !== s.doc.body) {
      s.doc.body.appendChild(s.p);
      s.host = s.doc.body;
    }
    s.open = false;
    setPin(s, false);
    s.gen += 1;
    s.a = s.scope = s.ref = null;
    s.ft = s.pre.textContent = '';
    s.copy.textContent = 'Copy';
    s.copy.classList.remove('is-copied');
    if (foc) {
      s.skip = prev;
      try { prev.focus({ preventScroll: true }); } finally { s.skip = null; }
    }
  }

  function captureTarget(scopeEl, row) {
    var m = metaOf(row);
    if (!m) return null;
    var other = [];
    if (scopeEl && typeof scopeEl.querySelectorAll === 'function') {
      var rows = scopeEl.querySelectorAll('.has-full');
      for (var i = 0; i < rows.length; i++) {
        if (rows[i] === row) continue;
        var om = metaOf(rows[i]);
        if (om && om.ft && om.ft !== m.ft && other.indexOf(om.ft) === -1) other.push(om.ft);
      }
    }
    return {
      ft: m.ft, idx: m.idx, tag: m.tag, txt: m.txt,
      sm: m.sm || '', mode: m.mode || '', key: m.key, otherFts: other,
    };
  }

  var REDACT_RE = /\[redacted\]|<redacted>/i;
  var REDACT_ALL_RE = /\[redacted\]|<redacted>/gi;

  function countRedactions(s) {
    var m = s ? s.match(REDACT_ALL_RE) : null;
    return m ? m.length : 0;
  }

  function matchRedactedLine(oldLine, newLine, allowPrefix) {
    if (newLine === oldLine) return newLine.trim().length;
    if (!REDACT_RE.test(newLine)) {
      return allowPrefix && oldLine.indexOf(newLine) === 0 ? newLine.trim().length : -1;
    }
    if (!allowPrefix && countRedactions(newLine) <= countRedactions(oldLine)) return -1;
    var parts = newLine.split(REDACT_ALL_RE);
    var pos = 0, matched = 0;
    for (var i = 0; i < parts.length; i++) {
      var seg = parts[i];
      var last = i === parts.length - 1;
      if (i === 0) {
        if (seg) {
          if (oldLine.indexOf(seg) !== 0) return -1;
          pos = seg.length;
          matched += seg.trim().length;
        }
        continue;
      }
      pos += 1;
      if (pos > oldLine.length) return -1;
      if (!seg) continue;
      if (last && !allowPrefix) {
        var endAt = oldLine.length - seg.length;
        if (endAt < pos || oldLine.slice(endAt) !== seg) return -1;
        pos = oldLine.length;
      } else {
        var at = oldLine.indexOf(seg, pos);
        if (at === -1) return -1;
        pos = at + seg.length;
      }
      matched += seg.trim().length;
    }
    return matched;
  }

  function isRedactedUpdate(oldFt, newFt) {
    if (!oldFt || !newFt || oldFt === newFt || !REDACT_RE.test(newFt)) return false;
    var oldNorm = oldFt.replace(/\r\n?/g, '\n');
    var newNorm = newFt.replace(/\r\n?/g, '\n');
    var markers = countRedactions(newNorm);
    var trunc = /\u2026+$/.test(newNorm) && newNorm.length >= 1500 &&
      (oldNorm.length + markers * 9 > 2000 || /\u2026+$/.test(oldNorm));
    var newBody = trunc ? newNorm.replace(/\u2026+$/, '') : newNorm;
    var oldLines = oldNorm.split('\n');
    var newLines = newBody.split('\n');
    if (trunc ? (newLines.length < 1 || newLines.length > oldLines.length) : newLines.length !== oldLines.length) {
      return false;
    }
    var matched = 0, changed = false;
    for (var i = 0; i < newLines.length; i++) {
      var allowPrefix = trunc && i === newLines.length - 1;
      if (newLines[i] !== oldLines[i]) changed = true;
      var m = matchRedactedLine(oldLines[i], newLines[i], allowPrefix);
      if (m < 0) return false;
      matched += m;
    }
    return changed && matched >= 6;
  }

  function basePreview(t) {
    return String(t || '').replace(/(?:\s+\u00d7\d+|\s+\(failed\))+$/g, '').replace(/\u2026+$/, '').trim();
  }

  function samePreview(a, b) {
    if (!a || a === b) return true;
    var ba = basePreview(a), bb = basePreview(b);
    if (!ba || !bb) return false;
    if (ba === bb) return true;
    var ta = /\u2026(?:\s+\u00d7\d+|\s+\(failed\))*$/.test(a);
    var tb = /\u2026(?:\s+\u00d7\d+|\s+\(failed\))*$/.test(b);
    return (ta || tb) && ba.length >= 16 && bb.length >= 16 && (ba.indexOf(bb) === 0 || bb.indexOf(ba) === 0);
  }

  function matchRow(scopeEl, target) {
    if (!scopeEl || !target || typeof scopeEl.querySelectorAll !== 'function') return null;
    var rows = scopeEl.querySelectorAll('.has-full');
    var exact = null, shifted = null, inPlace = null, modeToggle = null;
    var other = Array.isArray(target.otherFts) ? target.otherFts : [];
    for (var i = 0; i < rows.length; i++) {
      var m = metaOf(rows[i]);
      if (!m) continue;
      if (target.sm && m.sm && target.sm !== m.sm) continue;
      if (m.ft === target.ft) {
        var okPreview = samePreview(target.txt, m.txt) ||
          (target.mode === 's' && m.mode === 's' && target.sm && m.sm === target.sm);
        if ((target.idx == null || m.idx === target.idx) && okPreview) { exact = rows[i]; break; }
        if (!shifted && okPreview) shifted = rows[i];
        if (!modeToggle && target.mode && m.mode && target.mode !== m.mode) modeToggle = rows[i];
      } else if (!inPlace && target.idx != null && m.idx === target.idx && (m.tag || '') === (target.tag || '') &&
          other.indexOf(m.ft) === -1 && isRedactedUpdate(target.ft, m.ft)) {
        var ambig = false;
        for (var j = 0; j < other.length; j++) {
          if (isRedactedUpdate(other[j], m.ft)) { ambig = true; break; }
        }
        if (!ambig) inPlace = rows[i];
      }
    }
    return exact || shifted || inPlace || modeToggle;
  }

  function snapOf(scopeEl, row, m) {
    var cap = captureTarget(scopeEl, row);
    if (cap) return cap;
    return {
      ft: m.ft, idx: typeof m.idx === 'number' ? m.idx : null, tag: m.tag || '',
      txt: m.txt || '', sm: m.sm || '', mode: m.mode || '', key: m.key || m.ft, otherFts: [],
    };
  }

  function openPop(s, row, pin) {
    var m = metaOf(row);
    var d = s && s.doc;
    if (!m || !d || !d.body) return;
    clearTimeout(s.ht);
    s.ht = null;
    if (s.a && s.a !== row) setExp(s.a, false);
    var dlg = row.closest ? row.closest('dialog[open]') : null;
    var host = dlg || d.body;
    if (dlg && POP_DIALOGS && !POP_DIALOGS.has(dlg)) {
      POP_DIALOGS.set(dlg, true);
      on(dlg, 'close', function () { if (s.open && s.host === dlg) closePop(s, false); });
      on(dlg, 'cancel', function (ev) {
        if (s.open || Date.now() - s.esc < 120) {
          ev.preventDefault();
          ev.stopPropagation();
        }
      }, true);
    }
    if (s.p.parentNode !== host) {
      natPop(s.p, false);
      host.appendChild(s.p);
    }
    s.host = host;
    if (!s.open || s.ft !== m.ft) {
      s.gen += 1;
      s.pre.textContent = m.ft;
      s.pre.scrollTop = 0;
      clearTimeout(s.ct);
      s.copy.textContent = 'Copy';
      s.copy.classList.remove('is-copied');
    }
    s.a = row;
    s.scope = m.scope;
    s.ft = m.ft;
    s.ref = snapOf(m.scope, row, m);
    s.open = true;
    setExp(row, true);
    setPin(s, pin);
    s.p.hidden = false;
    natPop(s.p, true);
    placePop(s);
  }

  function leavePop(s, row, to) {
    if (!s.open || s.pinOn || (row && row !== s.a)) return;
    if (to && (s.p.contains(to) || (s.a && s.a.contains(to)))) return;
    clearTimeout(s.ht);
    s.ht = setTimeout(function () { if (s.open && !s.pinOn) closePop(s, false); }, 180);
  }

  function copyPop(s) {
    if (!s.open || !s.ft) return;
    var d = s.doc;
    var w = d.defaultView || root;
    var txt = s.ft;
    var gen = ++s.gen;
    var b = s.copy;
    var alive = function () { return s.open && s.gen === gen && s.ft === txt; };
    var done = function (ok) {
      if (!ok || !alive()) return;
      clearTimeout(s.ct);
      b.textContent = 'Copied';
      b.classList.add('is-copied');
      s.ct = setTimeout(function () {
        b.textContent = 'Copy';
        b.classList.remove('is-copied');
      }, 1500);
    };
    var fb = function () {
      if (!alive()) return false;
      var ta = node(d, 'textarea', 'copy-buffer', null, { 'aria-hidden': 'true' });
      ta.readOnly = true;
      ta.value = txt;
      s.p.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = !!(d.execCommand && d.execCommand('copy')); } catch (_) {}
      ta.remove();
      if (b.isConnected && typeof b.focus === 'function') b.focus({ preventScroll: true });
      return ok;
    };
    try {
      var cl = w.navigator && w.navigator.clipboard;
      if (cl && typeof cl.writeText === 'function' && w.isSecureContext) {
        cl.writeText(txt).then(function () { if (alive()) done(true); }, function () { if (alive()) done(fb()); });
        return;
      }
    } catch (_) {}
    done(fb());
  }

  function ensure(d) {
    if (!d || !DOC_POPS || typeof d.createElement !== 'function' || typeof d.addEventListener !== 'function') return null;
    var old = DOC_POPS.get(d);
    if (old) {
      if (!old.p.isConnected && d.body) {
        d.body.appendChild(old.p);
        old.host = d.body;
      }
      return old;
    }
    var p = node(d, 'div', 'work-pop', null, { role: 'dialog', 'aria-label': 'Full command', 'data-pinned': 'false' });
    if (typeof p.showPopover === 'function') p.setAttribute('popover', 'manual');
    p.hidden = true;
    var pin = node(d, 'button', 'work-pop-btn work-pop-pin', 'Pin', { type: 'button', 'aria-pressed': 'false' });
    var copy = node(d, 'button', 'work-pop-btn work-pop-copy', 'Copy', { type: 'button' });
    var cls = node(d, 'button', 'work-pop-btn work-pop-close', '\u00d7', { type: 'button', 'aria-label': 'Close' });
    var act = node(d, 'div', 'work-pop-actions');
    act.appendChild(pin);
    act.appendChild(copy);
    act.appendChild(cls);
    var head = node(d, 'div', 'work-pop-head');
    head.appendChild(node(d, 'span', 'work-pop-title', 'Full command'));
    head.appendChild(act);
    var pre = node(d, 'pre', 'work-pop-body');
    p.appendChild(head);
    p.appendChild(pre);
    var s = {
      doc: d, p: p, host: null, pre: pre, pin: pin, copy: copy,
      open: false, pinOn: false, a: null, scope: null, ref: null, ft: '', gen: 0,
      ht: null, ct: null, skip: null, esc: 0,
    };
    DOC_POPS.set(d, s);
    var tog = function (row) {
      if (s.open && s.pinOn && s.a === row) closePop(s, false);
      else openPop(s, row, true);
    };
    var ent = function (ev) {
      var row = fullHit(d, ev.target);
      if (!row || (ev.type === 'mouseover' ? (ev.relatedTarget && row.contains(ev.relatedTarget)) : s.skip === row)) return;
      clearTimeout(s.ht);
      if (!s.open || !s.pinOn || s.a === row) openPop(s, row, s.pinOn && s.a === row);
    };
    on(p, 'mouseenter mouseover focusin', function () { clearTimeout(s.ht); });
    on(p, 'mouseout focusout', function (ev) { leavePop(s, null, ev.relatedTarget); });
    on(pin, 'click', function (ev) { ev.stopPropagation(); if (s.open) setPin(s, !s.pinOn); });
    on(copy, 'click', function (ev) { ev.stopPropagation(); copyPop(s); });
    on(cls, 'click', function (ev) { ev.stopPropagation(); closePop(s, true); });
    on(d, 'mouseover focusin', ent);
    on(d, 'mouseout focusout', function (ev) {
      var row = fullHit(d, ev.target);
      if (row) leavePop(s, row, ev.relatedTarget);
    });
    on(d, 'click', function (ev) {
      var row = fullHit(d, ev.target);
      if (!row) return;
      var win = d.defaultView || root;
      var sel = win.getSelection ? win.getSelection() : null;
      if (sel && String(sel) && row.contains(sel.anchorNode)) return;
      ev.stopPropagation();
      tog(row);
    });
    on(d, 'keydown', function (ev) {
      if (ev.key === 'Escape') {
        if (s.open) {
          ev.preventDefault();
          ev.stopPropagation();
          s.esc = Date.now();
          closePop(s, true);
          return;
        }
        s.esc = 0;
      }
      var row = fullHit(d, ev.target);
      if (row && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();
        ev.stopPropagation();
        tog(row);
      }
    }, true);
    on(d, 'pointerdown', function (ev) {
      if (s.open && !p.contains(ev.target) && !fullHit(d, ev.target)) closePop(s, false);
    }, true);
    on(d, 'scroll', function (ev) {
      if (s.open && ev.target !== pre && !p.contains(ev.target)) placePop(s);
    }, true);
    if (d.defaultView && typeof d.defaultView.addEventListener === 'function') {
      on(d.defaultView, 'resize', function () { if (s.open) placePop(s); });
    }
    return s;
  }

  function open(row, pinned) {
    var doc = row && row.ownerDocument;
    var s = doc ? ensure(doc) : null;
    if (s) openPop(s, row, pinned);
  }

  function close(doc, refocus) {
    var s = doc && DOC_POPS ? DOC_POPS.get(doc) : null;
    if (s && (s.open || s.ft || s.pre.textContent)) closePop(s, !!refocus);
  }

  function sync(scopeEl, opts) {
    var s = scopeEl && scopeEl.ownerDocument && DOC_POPS ? DOC_POPS.get(scopeEl.ownerDocument) : null;
    if (!s || !s.open || s.scope !== scopeEl) return;
    var o = opts || {};
    if (o.forceClose || o.hidden) return closePop(s, false);
    var target = matchRow(scopeEl, s.ref);
    if (target) {
      clearTimeout(s.ht);
      s.ht = null;
      var tm = metaOf(target);
      if (s.a && s.a !== target) setExp(s.a, false);
      s.a = target;
      if (tm.ft !== s.ft) {
        s.gen += 1;
        s.ft = tm.ft;
        s.pre.textContent = tm.ft;
        clearTimeout(s.ct);
        s.copy.textContent = 'Copy';
        s.copy.classList.remove('is-copied');
      }
      s.ref = snapOf(scopeEl, target, tm);
      setExp(target, true);
      placePop(s);
    } else {
      closePop(s, false);
    }
  }

  function focusAnchor(row) {
    if (!row || !row.isConnected || typeof row.focus !== 'function') return;
    var doc = row.ownerDocument;
    var s = doc && DOC_POPS ? DOC_POPS.get(doc) : null;
    if (s) s.skip = row;
    try { row.focus({ preventScroll: true }); } finally { if (s) s.skip = null; }
  }

  function isOpen(doc) {
    var s = doc && DOC_POPS ? DOC_POPS.get(doc) : null;
    return !!(s && s.open);
  }

  root.LyraWorkPop = {
    ensure: ensure,
    open: open,
    close: close,
    sync: sync,
    captureTarget: captureTarget,
    matchRow: matchRow,
    focusAnchor: focusAnchor,
    isOpen: isOpen,
  };
})(typeof window !== 'undefined' ? window : globalThis);
