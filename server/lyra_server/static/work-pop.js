// Full-command popover: click to open, copy, step through grouped commands.
(function (root) {
  'use strict';

  var DOC_POPS = typeof WeakMap === 'function' ? new WeakMap() : null;
  var POP_DIALOGS = typeof WeakMap === 'function' ? new WeakMap() : null;
  var PLACEHOLDER_RE = /^(?:file|read|image|view|edit|write|tool)(?:\s*(?:\.{3}|\u2026|<outside workspace>))?$/i;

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

  function zoomState() {
    var vz = root.LyraViewportZoom;
    return vz && typeof vz.getActiveState === 'function' ? vz.getActiveState() : { scale: 1, tx: 0, ty: 0 };
  }

  function notifyTopLayer(d) {
    var w = d && d.defaultView ? d.defaultView : root;
    try { if (w && typeof w.dispatchEvent === 'function') w.dispatchEvent(new Event('lyra:top-layer-sync')); } catch (_) {}
  }

  var icons = {
    copy: 'M9 9h10.5v10.5H9zM5 15V4.5h10.5',
    check: 'M5 12.5l4.5 4.5L19 7.5',
    close: 'M5 5l14 14M19 5L5 19',
    prev: 'M15 5l-7 7 7 7',
    next: 'M9 5l7 7-7 7',
  };

  function labelButton(button, label) {
    button.title = label;
    button.setAttribute('aria-label', label);
  }

  function iconButton(doc, name, label) {
    var button = node(doc, 'button', 'work-pop-btn work-pop-' + name + ' ctl-face is-icon', null, { type: 'button' });
    var ns = 'http://www.w3.org/2000/svg';
    var svg = doc.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '15');
    svg.setAttribute('height', '15');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.8');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var path = doc.createElementNS(ns, 'path');
    path.setAttribute('d', icons[name]);
    svg.appendChild(path);
    button.appendChild(svg);
    labelButton(button, label);
    return button;
  }

  function setCopied(s, copied) {
    s.copy.classList.toggle('is-copied', copied);
    labelButton(s.copy, copied ? 'Copied' : 'Copy');
    s.copyPath.setAttribute('d', copied ? icons.check : icons.copy);
  }

  // A grouped Summary row pages through its steps (Task #257). A step without a command shows its row text.
  function stepView(m, steps, k) {
    var e = steps ? steps[k] : null;
    return e ? { ft: e.ft || e.txt || '', tag: e.tag || '', plain: !e.ft } : { ft: m.ft, tag: m.tag, plain: false };
  }

  function hhmm() {
    var dt = new Date();
    var h = dt.getHours(), m = dt.getMinutes();
    return (h < 10 ? '0' : '') + h + ':' + (m < 10 ? '0' : '') + m;
  }

  function renderBar(s) {
    var steps = s.steps;
    s.bar.hidden = !steps;
    if (!steps) return;
    var e = steps[s.k], runs = 0;
    steps.forEach(function (x) { runs += x.n || 1; });
    s.count.textContent = (s.k + 1) + ' / ' + steps.length + (runs !== steps.length ? ' \u00b7 ' + runs + ' runs' : '');
    s.stag.textContent = (e.tag || '') + (e.n > 1 ? ' \u00d7' + e.n : '');
    s.sst.textContent = e.failed ? 'failed'
      : e.st === 'active' ? (s.frozen ? 'ended' : 'running')
      : e.st === 'pending' ? 'pending'
      : 'done';
    s.sst.classList.toggle('is-bad', !!e.failed);
    s.prev.setAttribute('aria-disabled', s.k <= 0 ? 'true' : 'false');
    s.next.setAttribute('aria-disabled', s.k >= steps.length - 1 ? 'true' : 'false');
  }

  function show(s, m, steps, k, force) {
    var v = stepView(m, steps, k);
    s.steps = steps;
    s.k = steps ? k : -1;
    s.m = m;
    s.title.textContent = m.title || 'Full command';
    s.title.classList.toggle('is-intent', !!m.title);
    renderBar(s);
    var changed = !!force || v.ft !== s.ft || v.tag !== s.tag || v.plain !== s.plain;
    if (changed) {
      s.gen += 1;
      if (v.plain) s.pre.textContent = v.ft;
      else paint(s.pre, v.ft, v.tag);
      clearTimeout(s.ct);
      setCopied(s, false);
    }
    s.ft = v.ft;
    s.tag = v.tag;
    s.plain = v.plain;
    return changed;
  }

  // Keep the step the reader is on while a live update adds, finishes or redacts steps.
  function pickStep(m, ref) {
    var steps = m.steps && m.steps.length > 1 ? m.steps : null;
    if (!steps) return -1;
    var want = ref.kft || ref.ft, k = typeof ref.k === 'number' ? ref.k : -1;
    var at = function (j) { return steps[j] ? steps[j].ft || steps[j].txt : null; };
    if (k >= 0 && at(k) === want) return k;
    for (var j = 0; j < steps.length; j++) if (at(j) === want) return j;
    if (k >= 0 && steps[k] && steps[k].ft && isRedactedUpdate(want, steps[k].ft)) return k;
    if (k >= 0) return Math.min(k, steps.length - 1);
    return typeof m.sel === 'number' ? m.sel : steps.length - 1;
  }

  function refOf(s, scopeEl, row, m, rowsData) {
    var r = snapOf(scopeEl, row, m, rowsData, s.steps && !s.plain ? s.ft : '');
    r.grp = !!s.steps;
    r.k = s.k;
    r.kft = s.steps ? s.ft : '';
    // Across a Summary/Detail switch the popover follows the command on screen, not the group's default.
    if (s.steps && !s.plain) { r.ft = s.ft; r.tag = s.tag; }
    return r;
  }

  function step(s, dir) {
    if (!s.open || !s.steps) return;
    var k = Math.max(0, Math.min(s.steps.length - 1, s.k + dir));
    if (k === s.k) return;
    if (show(s, s.m, s.steps, k, false)) s.pre.scrollTop = 0;
    if (!s.frozen) s.ref = refOf(s, s.scope, s.a, s.m);
    placePop(s, false);
  }

  function setExp(el, v) {
    if (!el) return;
    el.setAttribute('aria-expanded', v ? 'true' : 'false');
    if (el.classList) el.classList.toggle('is-pop-open', !!v);
  }

  function placePop(s, reanchor) {
    var a = s.a;
    var p = s.p;
    var d = s.doc;
    if (!p || p.hidden || (reanchor ? (!a || !a.isConnected) : !s.lock)) return;
    if (!reanchor && d.body && d.body.classList &&
        (d.body.classList.contains('is-viewport-panning') || d.body.classList.contains('is-viewport-wheel-panning'))) return;
    var w = d.defaultView || root;
    var de = d.documentElement;
    var vw = w.innerWidth || (de && de.clientWidth) || 800;
    var vh = w.innerHeight || (de && de.clientHeight) || 600;
    var z = zoomState();
    var sc = z && z.scale > 1 ? z.scale : 1;
    var tx = sc > 1 ? z.tx : 0;
    var ty = sc > 1 ? z.ty : 0;
    var rawR = reanchor ? a.getBoundingClientRect() : null;
    var r = !rawR ? null : sc > 1
      ? { left: (rawR.left - tx) / sc, top: (rawR.top - ty) / sc, right: (rawR.right - tx) / sc, bottom: (rawR.bottom - ty) / sc }
      : rawR;
    var minX = sc > 1 ? Math.max(0, Math.ceil((-tx + 8) / sc)) : 8;
    var maxX = sc > 1 ? Math.min(vw, Math.floor((vw - tx - 8) / sc)) : (vw - 8);
    var minY = sc > 1 ? Math.max(0, Math.ceil((-ty + 8) / sc)) : 8;
    var maxY = sc > 1 ? Math.min(vh, Math.floor((vh - ty - 8) / sc)) : (vh - 8);
    var fallbackHost = !!(s.host && s.host !== d.body && typeof p.showPopover !== 'function' && typeof s.host.getBoundingClientRect === 'function');
    if (fallbackHost) {
      var rawHr = s.host.getBoundingClientRect();
      var hrLeft = sc > 1 ? (rawHr.left - tx) / sc : rawHr.left;
      var hrRight = sc > 1 ? (rawHr.right - tx) / sc : rawHr.right;
      minX = Math.max(minX, hrLeft + 8);
      maxX = Math.min(maxX, hrRight - 8);
    }
    var availW = Math.max(120, Math.floor(maxX - minX));
    var availH = Math.max(80, Math.floor(maxY - minY));
    function fitTight(hLimit) {
      if (!(sc > 1)) { p.classList.remove('is-tight'); return; }
      p.classList.remove('is-tight');
      var headH = s.title && s.title.parentNode ? (s.title.parentNode.offsetHeight || 0) : 0;
      var barH = s.bar && !s.bar.hidden ? (s.bar.offsetHeight || 0) : 0;
      if (hLimit < 170 || (hLimit - headH - barH) < 72) p.classList.add('is-tight');
    }
    if (sc > 1) {
      p.style.maxWidth = Math.min(620, availW) + 'px';
      p.style.minWidth = Math.min(260, availW) + 'px';
      p.style.maxHeight = availH + 'px';
      fitTight(availH);
    } else if (fallbackHost) {
      p.classList.remove('is-tight');
      p.style.maxWidth = Math.max(180, availW) + 'px';
      p.style.removeProperty('min-width');
      p.style.removeProperty('max-height');
    } else {
      p.classList.remove('is-tight');
      p.style.removeProperty('max-width');
      p.style.removeProperty('min-width');
      p.style.removeProperty('max-height');
    }
    p.style.left = Math.round(minX) + 'px';
    p.style.top = Math.round(minY) + 'px';
    var pw = p.offsetWidth || 320;
    var ph = p.offsetHeight || 160;
    function computePos() {
      var below = reanchor ? (maxY - r.bottom - 6 >= ph || maxY - r.bottom >= r.top - minY) : (s.lock.placement !== 'above');
      var t = reanchor ? (below ? r.bottom + 6 : r.top - ph - 6) : (below ? s.lock.edge : (s.lock.edge - ph));
      return { below: below, left: Math.max(minX, Math.min(reanchor ? r.left : s.lock.left, Math.max(minX, maxX - pw))),
               top: Math.max(minY, Math.min(t, Math.max(minY, maxY - ph))) };
    }
    var pos = computePos();
    if (sc > 1) {
      var hud = d.getElementById && d.getElementById('zoom-hud');
      if (hud && !hud.hidden && typeof hud.getBoundingClientRect === 'function') {
        var hudR = hud.getBoundingClientRect();
        if (hudR.width > 0 && hudR.height > 0) {
          var hudLeft = (hudR.left - tx) / sc;
          var hudTop = (hudR.top - 8 - ty) / sc;
          var hudBottom = Math.ceil((hudR.bottom + 8 - ty) / sc);
          if (pos.left + pw > hudLeft && pos.top < hudBottom && pos.top + ph > hudTop && maxY - hudBottom >= 100) {
            minY = Math.max(minY, hudBottom);
            var hudAvailH = Math.max(80, Math.floor(maxY - minY));
            p.style.maxHeight = hudAvailH + 'px';
            fitTight(hudAvailH);
            pw = p.offsetWidth || pw;
            ph = p.offsetHeight || ph;
            pos = computePos();
          }
        }
      }
    }
    var finalLeft = sc > 1 ? Math.max(minX, Math.floor(pos.left)) : Math.round(pos.left);
    var finalTop = sc > 1 ? Math.max(minY, Math.floor(pos.top)) : Math.round(pos.top);
    p.style.left = finalLeft + 'px';
    p.style.top = finalTop + 'px';
    if (reanchor) s.lock = { left: finalLeft, edge: pos.below ? finalTop : (finalTop + ph), placement: pos.below ? 'below' : 'above' };
    if (sc > 1) notifyTopLayer(d);
  }

  function resetFrozen(s) {
    s.frozen = false;
    s.p.classList.remove('is-finished');
    s.fin.hidden = true;
    s.fin.removeAttribute('title');
    s.fin.removeAttribute('data-tip');
    s.p.setAttribute('aria-label', 'Full command');
    if (s.live) s.live.textContent = '';
  }

  function freezePop(s) {
    if (!s || !s.open || s.frozen) return;
    var hadFocus = !!(s.doc && s.doc.activeElement && s.p.contains(s.doc.activeElement));
    setExp(s.a, false);
    s.a = null;
    s.frozen = true;
    s.p.classList.add('is-finished');
    var tip = 'Turn ended at ' + hhmm();
    s.fin.textContent = 'Turn ended';
    s.fin.title = tip;
    s.fin.setAttribute('data-tip', tip);
    s.fin.hidden = false;
    s.p.setAttribute('aria-label', ((s.m && s.m.title) || 'Full command') + ', turn ended');
    renderBar(s);
    if (s.live) {
      s.live.textContent = '';
      if (hadFocus) s.live.textContent = 'Turn ended. Details kept open.';
    }
    placePop(s, false);
  }

  function closePop(s, refocus) {
    if (!s) return;
    clearTimeout(s.ct);
    s.ct = null;
    var prev = s.a;
    var wasFrozen = !!s.frozen;
    var prevHost = s.host;
    if (s.hmo) { s.hmo.disconnect(); s.hmo = null; }
    var hadFocus = !!(s.doc && s.doc.activeElement && s.p.contains(s.doc.activeElement));
    var foc = !!(refocus && prev && prev.isConnected && typeof prev.focus === 'function');
    setExp(prev, false);
    natPop(s.p, false);
    s.p.hidden = true;
    s.p.classList.remove('is-tight');
    resetFrozen(s);
    s.p.style.removeProperty('max-width');
    s.p.style.removeProperty('min-width');
    s.p.style.removeProperty('max-height');
    if (s.doc && s.doc.body && s.p.parentNode !== s.doc.body) {
      s.doc.body.appendChild(s.p);
      s.host = s.doc.body;
    }
    s.open = false;
    s.gen += 1;
    s.a = s.scope = s.ref = s.m = s.steps = s.lock = null;
    s.k = -1;
    s.plain = false;
    s.ft = s.tag = s.pre.textContent = '';
    s.bar.hidden = true;
    s.title.textContent = 'Full command';
    s.title.classList.remove('is-intent');
    setCopied(s, false);
    notifyTopLayer(s.doc);
    if (foc) {
      prev.focus({ preventScroll: true });
    } else if (refocus && wasFrozen && hadFocus) {
      var fb = null;
      if (prevHost && prevHost.tagName === 'DIALOG' && prevHost.open) {
        fb = prevHost.querySelector('.sheet-close, button[data-close], button:not([hidden]):not([disabled])') || prevHost;
      } else if (s.doc && s.doc.getElementById) {
        var msgs = s.doc.getElementById('messages');
        if (msgs) {
          if (!msgs.hasAttribute('tabindex') && msgs.tabIndex < 0) msgs.setAttribute('tabindex', '-1');
          fb = msgs;
        }
      }
      if (fb && typeof fb.focus === 'function') fb.focus({ preventScroll: true });
    }
  }

  function scopeRows(scopeEl, opts) {
    if (opts && Array.isArray(opts.shown)) return opts;
    var lc = root.LyraLifecycle;
    return lc?.getLive?.(scopeEl)?.rows || null;
  }

  function virtualMeta(scopeEl, item, idx, summary) {
    if (!item) return null;
    if (!summary) {
      if (!item.full_text) return null;
      var sm = item.summary || '';
      return { ft: item.full_text, scope: scopeEl, key: item.full_text, idx: idx, tag: item.tag || '',
               txt: item.text || '', sm: sm, mode: 'd', title: sm && !PLACEHOLDER_RE.test(sm) ? sm : '', steps: null, sel: null };
    }
    var steps = Array.isArray(item.steps) ? item.steps : null;
    var sel = steps && typeof item.sel === 'number' ? item.sel : (steps ? steps.length - 1 : -1);
    var pick = steps && steps[sel] && steps[sel].ft ? sel : -1;
    if (steps) for (var k = steps.length - 1; pick < 0 && k >= 0; k--) if (steps[k].ft) pick = k;
    if (pick < 0) return null;
    return { ft: steps[pick].ft, scope: scopeEl, key: steps[pick].ft, idx: idx, tag: steps[pick].tag || '',
             txt: item.text || '', sm: item.key || '', mode: 's', title: item.text || '',
             steps: steps.length > 1 ? steps : null, sel: steps.length > 1 ? item.sel : null };
  }

  function siblingInfo(scopeEl, row, m, rowsData, selfFt) {
    var other = [], ownFt = selfFt || m.ft, dup = false;
    var check = function (ft, txt, sm, mode) {
      if (!ft) return;
      if (ft === ownFt || ft === m.ft) {
        if ((!m.mode || !mode || m.mode === mode) && (!m.sm || !sm || m.sm === sm) && samePreview(m.txt, txt)) dup = true;
      } else if (other.indexOf(ft) === -1) other.push(ft);
    };
    if (rowsData && Array.isArray(rowsData.shown)) {
      rowsData.shown.forEach(function (it, i) {
        if (!it || i === m.idx) return;
        if (rowsData.summary && Array.isArray(it.steps)) {
          if (it.key && m.sm && it.key === m.sm) dup = true;
          it.steps.forEach(function (st) { if (st) check(st.ft, it.text, it.key, 's'); });
        } else check(it.full_text, it.text, it.summary, 'd');
      });
    } else {
      var rows = scopeEl && scopeEl.querySelectorAll ? scopeEl.querySelectorAll('.has-full') : [];
      for (var j = 0; j < rows.length; j++) if (rows[j] !== row) {
        var om = metaOf(rows[j]);
        if (om) { if (om.mode === 's' && om.sm && m.sm && om.sm === m.sm) dup = true; check(om.ft, om.txt, om.sm, om.mode); }
      }
    }
    return { other: other, dup: dup };
  }

  function captureTarget(scopeEl, row, rowsData) { return snapOf(scopeEl, row, metaOf(row), rowsData); }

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

  function domEntries(scopeEl) {
    var out = [], rows = scopeEl && scopeEl.querySelectorAll ? scopeEl.querySelectorAll('.has-full') : [];
    for (var i = 0; i < rows.length; i++) { var m = metaOf(rows[i]); if (m) out.push({ el: rows[i], m: m }); }
    return out;
  }

  function matchCandidate(entries, target) {
    if (!target || !entries || !entries.length) return null;
    var record = function (slot, e) { if (!slot.hit || (e.el && !slot.hit.el)) slot.hit = e; slot.n += 1; };
    // A grouped Summary row keeps its popover while steps join it, finish or fail (Task #257).
    if (target.sm && target.mode === 's') {
      var grp = { hit: null, n: 0 };
      for (var g = 0; g < entries.length; g++) {
        var gm = entries[g].m;
        if (gm.mode !== 's' || gm.sm !== target.sm || !(target.grp || gm.steps)) continue;
        if (gm.idx === target.idx) return entries[g];
        record(grp, entries[g]);
      }
      if (grp.n) return !target.dup && grp.n === 1 ? grp.hit : null;
    }
    var exact = null, shifted = { hit: null, n: 0 }, inPlace = { hit: null, n: 0 }, modeToggle = null;
    var other = Array.isArray(target.otherFts) ? target.otherFts : [];
    for (var i = 0; i < entries.length; i++) {
      var e = entries[i], m = e.m;
      if (target.sm && m.sm && target.sm !== m.sm) continue;
      if (m.ft === target.ft) {
        var okPreview = samePreview(target.txt, m.txt) || (target.mode === 's' && m.mode === 's' && target.sm && m.sm === target.sm);
        var sameMode = !target.mode || !m.mode || target.mode === m.mode;
        if ((target.idx == null || m.idx === target.idx) && okPreview && sameMode) { exact = e; break; }
        if (sameMode && okPreview) record(shifted, e);
        if (target.mode && m.mode && target.mode !== m.mode && (!modeToggle || (e.el && !modeToggle.el))) modeToggle = e;
      } else if (target.idx != null && m.idx === target.idx && (m.tag || '') === (target.tag || '') &&
          other.indexOf(m.ft) === -1 && isRedactedUpdate(target.ft, m.ft)) {
        if (!other.some(function (oFt) { return isRedactedUpdate(oFt, m.ft); })) record(inPlace, e);
      }
    }
    var hit = exact || (inPlace.n === 1 ? inPlace.hit : null) || (!target.dup && shifted.n === 1 ? shifted.hit : null) || modeToggle;
    if (hit || !target.ft || target.mode !== 'd') return hit;
    // From Detail into Summary: the grouped row of the same intent that now holds the same command.
    var want = String(target.sm || '').replace(/\s+/g, ' ').trim(), ds = { hit: null, n: 0 };
    for (var h = 0; h < entries.length; h++) {
      var hm = entries[h].m;
      if (hm.steps && (!want || want === hm.sm) && hm.steps.some(function (st) { return st.ft === target.ft; })) record(ds, entries[h]);
    }
    return ds.n === 1 ? ds.hit : null;
  }

  function matchRow(scopeEl, target) { var hit = matchCandidate(domEntries(scopeEl), target); return hit ? hit.el : null; }

  function snapOf(scopeEl, row, m, rowsData, selfFt) {
    var mm = m || (row ? metaOf(row) : null);
    if (!mm) return null;
    var sib = siblingInfo(scopeEl, row, mm, rowsData || scopeRows(scopeEl), selfFt);
    return { ft: mm.ft, idx: typeof mm.idx === 'number' ? mm.idx : null, tag: mm.tag || '',
             txt: mm.txt || '', sm: mm.sm || '', mode: mm.mode || '', key: mm.key || mm.ft,
             otherFts: sib.other, dup: sib.dup };
  }

  // PowerShell approved verbs, so a hyphenated word such as git-lfs stays out of PowerShell.
  var PS_VERBS = '(?:Add|Clear|Compare|ConvertFrom|ConvertTo|Copy|Disable|Enable|Expand|Export|Find|Format|Get|Import|' +
    'Invoke|Join|Measure|Move|New|Out|Read|Register|Remove|Rename|Resolve|Restart|Select|Set|Sort|Split|Start|Stop|' +
    'Test|Update|Wait|Where|ForEach|Write)-[A-Za-z][A-Za-z0-9]*';
  var PS_CMDLET = new RegExp('^' + PS_VERBS + '$', 'i');
  var PS_HEAD = new RegExp('^(?:(?:pwsh|powershell)(?:\\.exe)?\\b|\\$env:|' + PS_VERBS + '\\b)', 'i');
  var PS_LINE = new RegExp('^\\s*(?:\\$[A-Za-z_][\\w:]*\\s*[+-]?=|' + PS_VERBS + '\\b|(?:try|finally)\\s*\\{|\\}?\\s*catch\\b|' +
    'param\\s*\\()|\\$(?:env:|LASTEXITCODE\\b|PSScriptRoot\\b|_[.\\s)}])|\\|\\s*(?:Where|ForEach|Select)-Object\\b|' +
    '\\s-ErrorAction\\s', 'i');
  var PS_OP = /^-[ic]?(?:eq|ne|gt|ge|lt|le|like|notlike|match|notmatch|contains|notcontains|in|notin|replace|split|join|and|or|not|xor|is|isnot|as|f)$/i;
  var PY_LINE = /^\s*(?:import \w|from [\w.]+ import\b|def \w+\(|class \w+[:(]|if __name__ ==|[a-z_]\w* = [^=])/;
  var SHELL_LINE = /^\s*(?:[A-Za-z_]\w*=\S|set -[euxo]|(?:cd|source|\.|export) \S|if \[|for \w+ in\b)|\$\(|&&/;

  function language(text, tag) {
    // Leading blank and comment lines carry no signal. A first-line #! still names the interpreter.
    var lines = text.split('\n', 48), at = 0, bang = '';
    for (; at < lines.length; at++) {
      var ln = lines[at].trim();
      if (!at && ln.indexOf('#!') === 0) { bang = ln; continue; }
      if (ln.indexOf('<#') === 0) {
        while (at < lines.length && lines[at].indexOf('#>') < 0) at++;
        continue;
      }
      if (ln && ln.charAt(0) !== '#') break;
    }
    if (bang) {
      var by = /python/.test(bang) ? 'python' : /\b(?:node|deno|bun)\b/.test(bang) ? 'js' :
        /\b(?:pwsh|powershell)\b/.test(bang) ? 'ps' : /\b(?:ba|z|da)?sh\b/.test(bang) ? 'shell' : '';
      if (by) return by;
    }
    var rest = lines.slice(at), head = rest.join('\n').trimStart();
    if (/^(?:diff --git |--- |\+\+\+ |@@|\*\*\* Begin Patch)/.test(head)) return 'diff';
    if (/^(?:\{\s*(?:"|\}|$)|\[\s*(?:["\[\]{}0-9-]|true|false|null|$))/.test(head)) return 'json';
    if (/^(?:SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|EXPLAIN|BEGIN|PRAGMA)\b/i.test(head)) return 'sql';
    if (/^(?:(?:const|let|var|function|interface|type|async function)\b|export (?:default|const|function)\b|import\s*(?:[{*]|\w+\s+from\s+)|console\.)/.test(head)) return 'js';
    if (/^(?:(?:from|def|async def|import)\s+|class\s+\w+\s*[:(]|print\s*\(|#![^\n]*python)/.test(head)) return 'python';
    // Scripts often open with an assignment such as $cli = Join-Path …, so look past the first token.
    var probe = rest.slice(0, 8);
    var any = function (re) { return probe.some(function (l) { return re.test(l); }); };
    if (PS_HEAD.test(head) || /^(?:pwsh|powershell)(?:\.exe)?$/i.test(tag) || any(PS_LINE)) return 'ps';
    if (/^(?:execute|bash|sh|zsh|shell|terminal|cmd|run_command|command)$/i.test(tag) ||
        /^(?:git|rg|grep|sed|cat|echo|export|curl|python[0-9.]*|node|bash|sh|zsh|psql|npm|npx|pytest|go|cargo|make|docker|ls)\b/.test(head) ||
        (/^[\w.-]+$/.test(tag) && head.split(/[\s;]/, 1)[0] === tag)) return 'shell';
    if (any(PY_LINE)) return 'python';
    if (any(SHELL_LINE)) return 'shell';
    return 'plain';
  }

  var keywords = {
    shell: /^(?:if|then|else|elif|fi|do|done|for|in|while|case|esac|export|local|function|return)$/,
    ps: /^(?:if|else|elseif|foreach|in|while|for|do|until|switch|break|continue|function|filter|param|begin|process|end|return|exit|try|catch|finally|throw|trap|true|false|null)$/i,
    python: /^(?:import|from|as|def|class|async|await|return|yield|for|in|if|elif|else|while|with|try|except|finally|raise|lambda|pass|and|or|not|None|True|False)$/,
    js: /^(?:import|export|from|default|const|let|var|function|class|interface|type|new|return|if|else|for|of|while|async|await|try|catch|throw|true|false|null|undefined)$/,
    sql: /^(?:SELECT|FROM|WHERE|WITH|AS|JOIN|ON|IN|INSERT|INTO|VALUES|UPDATE|SET|DELETE|CREATE|TABLE|ALTER|DROP|ORDER|BY|GROUP|LIMIT|AND|OR|IS|NOT|NULL|TRUE|FALSE|BEGIN|END|EXPLAIN|PRAGMA)$/i,
    json: /^(?:true|false|null)$/,
  };

  function interpreter(program) {
    if (/^python(?:[23](?:\.\d+)?)?$/.test(program)) return 'python';
    if (/^(?:node|nodejs|deno|bun)$/.test(program)) return 'js';
    if (/^(?:sh|zsh|bash)$/.test(program)) return 'shell';
    if (/^(?:pwsh|powershell)$/.test(program)) return 'ps';
    if (/^(?:psql|sqlite3|mysql)$/.test(program)) return 'sql';
    return '';
  }

  function inlineLanguage(program, flag) {
    if (program === 'curl' && /^(?:-d|--data[\w-]*|--json)$/.test(flag)) return 'json';
    var lang = interpreter(program);
    if ((flag === '-c' && /^(?:python|sql|shell)$/.test(lang)) ||
        (flag === '-lc' && lang === 'shell') || (flag === '-e' && lang === 'js') ||
        (/^-command$/i.test(flag) && lang === 'ps')) return lang;
    return '';
  }

  // Bound the outer quote first. Only this quoted operand is passed to the inner lexer.
  function quoteEnd(src, start, quote, lang) {
    for (var i = start + 1; i < src.length; i++) {
      var c = src[i];
      if (c === quote) {
        if ((lang === 'sql' || lang === 'ps') && src[i + 1] === quote) { i++; continue; }
        return i;
      }
      if ((c === '\\' && lang !== 'ps' && !(lang === 'shell' && quote === "'")) ||
          (c === '\x60' && lang === 'ps' && quote === '"')) i++;
    }
    return src.length;
  }

  function quotedCode(body, quote, language, depth, emit) {
    if (quote !== '"' || body.indexOf('\\') < 0) { lex(body, language, depth, emit); return; }
    // Lex the inner quotes while mapping each token back to the original escaped spelling.
    var decoded = '', ends = [0], at = 0;
    for (var i = 0; i < body.length; i++) {
      if (body[i] === '\\' && (body[i + 1] === '"' || body[i + 1] === '\\')) i++;
      decoded += body[i];
      ends.push(i + 1);
    }
    lex(decoded, language, depth, function (kind, token) {
      emit(kind, body.slice(ends[at], ends[at + token.length]));
      at += token.length;
    });
  }

  function lineEnd(src, start) {
    var end = src.indexOf('\n', start);
    return end < 0 ? src.length : end;
  }

  function lex(src, lang, depth, emit) {
    if (lang === 'plain') { emit('', src); return; }
    var shell = lang === 'shell' || lang === 'ps';
    var word = shell ? /[\w./:-]+/y : /[a-zA-Z_]\w*/y;
    var number = /(?:0x[\da-f]+|\d+(?:\.\d+)?(?:e[+-]?\d+)?)/iy;
    var variable = /\$(?:\{[\w:.-]+\}|[\w:]+|[?#@!])/y;
    var flag = /--?[a-zA-Z][\w-]*/y;
    var here = /<<(-?)[ \t]*(?:(['"])([\w]+)\2|([\w]+))/y;
    var psType = /\[[A-Za-z][\w.]*(?:\[\])?\]/y;
    var program = '', atCommand = true, embedded = '', heredoc = null, assign = false;
    for (var i = 0; i < src.length;) {
      var start = i, c = src[i], kind = '', end, token;
      here.lastIndex = variable.lastIndex = flag.lastIndex = number.lastIndex = word.lastIndex = psType.lastIndex = i;
      if (lang === 'diff') {
        end = lineEnd(src, i);
        token = src.slice(i, end);
        kind = /^[+]/.test(token) ? 'add' : /^-/.test(token) ? 'del' :
          /^(?:@@|diff |\*\*\*)/.test(token) ? 'hunk' : '';
        i = end < src.length ? end + 1 : end;
      } else if (c === '\n') {
        emit('', c); i++;
        if (heredoc) {
          var body = i;
          while (i < src.length) {
            end = lineEnd(src, i);
            var line = src.slice(i, end).replace(/\r$/, '');
            if (heredoc.tabs) line = line.replace(/^\t+/, '');
            if (line === heredoc.stop) break;
            i = Math.min(end + 1, src.length);
          }
          lex(src.slice(body, i), heredoc.lang, depth + 1, emit);
          if (i < src.length) { emit('str', src.slice(i, end)); i = end; }
          heredoc = null;
        }
        atCommand = true; program = embedded = ''; assign = false;
        continue;
      } else if (/\s/.test(c)) {
        while (++i < src.length && src[i] !== '\n' && /\s/.test(src[i])) {}
        assign = false;
      } else if (lang === 'ps' && src.startsWith('<#', i)) {
        end = src.indexOf('#>', i + 2);
        i = end < 0 ? src.length : end + 2; kind = 'comment';
      } else if (lang === 'ps' && c === '@' && (src[i + 1] === "'" || src[i + 1] === '"') && /^[ \t]*\r?\n/.test(src.slice(i + 2, i + 5))) {
        end = src.indexOf('\n' + src[i + 1] + '@', i + 2);
        i = end < 0 ? src.length : end + 3; kind = 'str';
      } else if ((c === '#' && (shell || lang === 'python')) ||
          (src.startsWith('//', i) && lang === 'js') || (src.startsWith('--', i) && lang === 'sql')) {
        i = lineEnd(src, i); kind = 'comment';
      } else if (c === "'" || c === '"' || (c === '\x60' && lang === 'js')) {
        end = quoteEnd(src, i, c, lang);
        i = Math.min(end + 1, src.length);
        if (embedded && depth < 2) {
          var source = src.slice(start + 1, end);
          if (embedded !== 'json' || /^\s*[\[{]/.test(source)) {
            emit('str', c);
            quotedCode(source, c, embedded, depth + 1, emit);
            if (end < i) emit('str', c);
            embedded = ''; continue;
          }
        }
        var after = i;
        if (lang === 'json') while (after < src.length && /\s/.test(src[after])) after++;
        kind = lang === 'json' && src[after] === ':' ? 'name' : 'str';
        embedded = '';
      } else if (shell && depth < 2 && src.startsWith('<<', i) &&
          (token = here.exec(src))) {
        heredoc = { stop: token[3] || token[4], tabs: !!token[1], lang: interpreter(program) || 'plain' };
        i = here.lastIndex; kind = 'flag';
      } else if (shell && c === '$' && variable.test(src)) {
        i = variable.lastIndex; kind = 'var'; embedded = '';
      } else if (shell && c === '-' && flag.test(src)) {
        i = flag.lastIndex; kind = lang === 'ps' && PS_OP.test(src.slice(start, i)) ? 'kw' : 'flag';
        embedded = inlineLanguage(program, src.slice(start, i));
      } else if (lang === 'ps' && c === '[' && psType.test(src)) {
        i = psType.lastIndex; kind = 'name'; embedded = '';
      } else if (/\d/.test(c) && number.test(src)) {
        i = number.lastIndex; kind = 'flag'; embedded = '';
      } else if ((token = word.exec(src))) {
        i = word.lastIndex; token = token[0];
        var keep = assign;
        if (assign) assign = false;                  // the value of a VAR=value prefix
        else if (keywords[lang].test(token)) kind = 'kw';
        else if (lang === 'shell' && atCommand && src[i] === '=' && /^[A-Za-z_]\w*$/.test(token)) {
          kind = 'var'; keep = assign = true;
        } else if (lang === 'ps' && PS_CMDLET.test(token)) kind = 'name';
        else if (shell && atCommand) {
          program = token.toLowerCase().split('/').pop().replace(/\.exe$/, '');
          kind = 'name';
        } else if (src[i] === '(') kind = 'name';
        if (!keep) atCommand = false;
        embedded = '';
      } else {
        i++;
        if ((shell && /[|;&]/.test(c)) || (lang === 'ps' && /[=({]/.test(c))) { atCommand = true; program = ''; }
        if (c !== '=') { embedded = ''; assign = false; }
      }
      emit(kind, src.slice(start, i));
    }
  }

  function paint(pre, ft, tag) {
    if (ft.length > 2000) { pre.textContent = ft; return; }
    try {
      var doc = pre.ownerDocument, fragment = doc.createDocumentFragment();
      var markers = [], offset = 0, nextMarker = 0, spans = 0;
      // Mask markers before lexing. Their offsets take precedence even inside a string or diff line.
      var masked = ft.replace(/\[redacted\]|<redacted>|<outside workspace>|\u2026/gi, function (value, at) {
        markers.push([at, at + value.length]);
        return ' '.repeat(value.length);
      });
      function append(kind, value) {
        if (!value) return;
        if (!kind) { fragment.appendChild(doc.createTextNode(value)); return; }
        if (++spans > 1200) throw new RangeError('Token limit');
        fragment.appendChild(node(doc, 'span', 'wh-' + kind, value));
      }
      lex(masked, language(masked, tag), 0, function (kind, token) {
        var end = offset + token.length;
        while (offset < end) {
          var mark = markers[nextMarker];
          if (!mark || end <= mark[0]) { append(kind, ft.slice(offset, end)); break; }
          if (offset < mark[0]) append(kind, ft.slice(offset, mark[0]));
          if (offset <= mark[0]) append('redacted', ft.slice(mark[0], mark[1]));
          offset = Math.min(end, mark[1]);
          if (offset === mark[1]) nextMarker++;
        }
        offset = end;
      });
      if (fragment.textContent === ft) { pre.replaceChildren(fragment); return; }
    } catch (_) { /* Clipped or overly complex input can always be shown verbatim. */ }
    pre.textContent = ft;
  }

  function openPop(s, row) {
    if (!row || !row.isConnected) return;
    var m = metaOf(row);
    var d = s && s.doc;
    if (!m || !m.ft || !d || !d.body) return;
    if (s.a && s.a !== row) setExp(s.a, false);
    var wasFrozen = !!s.frozen;
    resetFrozen(s);
    var dlg = row.closest ? row.closest('dialog[open]') : null;
    var host = dlg || d.body;
    if (dlg && POP_DIALOGS && !POP_DIALOGS.has(dlg)) {
      POP_DIALOGS.set(dlg, true);
      on(dlg, 'close', function () { if (s.open && s.host === dlg && !dlg.open) closePop(s, false); });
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
    if (s.hmo) { s.hmo.disconnect(); s.hmo = null; }
    var MO = (d.defaultView && d.defaultView.MutationObserver) || root.MutationObserver;
    if (dlg && typeof MO === 'function') {
      s.hmo = new MO(function () {
        if (s.open && s.host === dlg && !dlg.open) closePop(s, false);
      });
      s.hmo.observe(dlg, { attributes: true, attributeFilter: ['open'] });
    }
    var steps = m.steps && m.steps.length > 1 ? m.steps : null;
    var k = !steps ? -1 : s.open && s.a === row && s.steps ? Math.min(s.k, steps.length - 1) :
      (typeof m.sel === 'number' ? m.sel : steps.length - 1);
    if (show(s, m, steps, k, !s.open || wasFrozen)) s.pre.scrollTop = 0;
    s.a = row;
    s.scope = m.scope;
    s.ref = refOf(s, m.scope, row, m);
    s.open = true;
    setExp(row, true);
    s.p.hidden = false;
    natPop(s.p, true);
    placePop(s, true);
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
      setCopied(s, true);
      s.ct = setTimeout(function () { setCopied(s, false); }, 1500);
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
    var p = node(d, 'div', 'work-pop', null, { role: 'dialog', 'aria-label': 'Full command' });
    if (typeof p.showPopover === 'function') p.setAttribute('popover', 'manual');
    p.hidden = true;
    var copy = iconButton(d, 'copy', 'Copy');
    var cls = iconButton(d, 'close', 'Close');
    var act = node(d, 'div', 'work-pop-actions');
    act.appendChild(copy);
    act.appendChild(cls);
    var head = node(d, 'div', 'work-pop-head');
    var title = node(d, 'span', 'work-pop-title', 'Full command');
    var fin = node(d, 'span', 'work-pop-finished', 'Turn ended');
    fin.hidden = true;
    head.appendChild(title);
    head.appendChild(fin);
    head.appendChild(act);
    var bar = node(d, 'div', 'work-pop-steps');
    bar.hidden = true;
    var prev = iconButton(d, 'prev', 'Previous step');
    var next = iconButton(d, 'next', 'Next step');
    var count = node(d, 'span', 'work-pop-count');
    var stag = node(d, 'span', 'work-pop-tag');
    var sst = node(d, 'span', 'work-pop-state');
    [prev, count, next, stag, sst].forEach(function (n) { bar.appendChild(n); });
    var pre = node(d, 'pre', 'work-pop-body');
    var live = node(d, 'span', 'sr-only', '', { role: 'status', 'aria-live': 'polite' });
    p.appendChild(head);
    p.appendChild(bar);
    p.appendChild(pre);
    p.appendChild(live);
    var s = {
      doc: d, p: p, host: null, hmo: null, pre: pre, copy: copy, copyPath: copy.querySelector('path'),
      title: title, fin: fin, live: live, bar: bar, prev: prev, next: next, count: count, stag: stag, sst: sst,
      open: false, frozen: false, a: null, scope: null, ref: null, m: null, steps: null, lock: null, k: -1,
      ft: '', tag: '', plain: false, gen: 0, ct: null, esc: 0,
    };
    DOC_POPS.set(d, s);
    // Click-only (Task #257): an open popover stays until Esc, Close, an outside press or its row again.
    var tog = function (row) {
      if (s.open && s.a === row) closePop(s, false);
      else openPop(s, row);
    };
    var win = d.defaultView || root;
    on(copy, 'click', function (ev) { ev.stopPropagation(); copyPop(s); });
    on(cls, 'click', function (ev) { ev.stopPropagation(); closePop(s, true); });
    on(prev, 'click', function (ev) { ev.stopPropagation(); step(s, -1); });
    on(next, 'click', function (ev) { ev.stopPropagation(); step(s, 1); });
    on(d, 'click', function (ev) {
      var row = fullHit(d, ev.target);
      if (!row || ((ev.metaKey || ev.ctrlKey || ev.shiftKey) && ev.target.closest('a'))) return;
      var sel = win.getSelection ? win.getSelection() : null;
      if (sel && String(sel) && row.contains(sel.anchorNode)) return;
      ev.stopPropagation();
      tog(row);
    });
    // A toolbar tooltip also handles Escape at document capture. Close its popover first.
    on(win, 'keydown', function (ev) {
      if (ev.key !== 'Escape') return;
      if (!s.open) { s.esc = 0; return; }
      ev.preventDefault();
      ev.stopPropagation();
      s.esc = Date.now();
      closePop(s, true);
    }, true);
    on(d, 'keydown', function (ev) {
      if (ev.altKey || ev.metaKey || ev.ctrlKey) return;
      if (s.open && s.steps && !ev.shiftKey && (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') &&
          (p.contains(ev.target) || ev.target === s.a)) {
        ev.preventDefault();
        ev.stopPropagation();
        step(s, ev.key === 'ArrowLeft' ? -1 : 1);
        return;
      }
      var row = fullHit(d, ev.target);
      if (row && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();
        ev.stopPropagation();
        tog(row);
      }
    }, true);
    on(d, 'pointerdown', function (ev) {
      if (ev.button === 1) return;
      if (ev.target && ev.target.closest && ev.target.closest('#zoom-hud')) return;
      if (d.body && d.body.classList &&
          (d.body.classList.contains('is-viewport-pan-ready') ||
           d.body.classList.contains('is-viewport-panning') ||
           d.body.classList.contains('is-viewport-wheel-panning'))) return;
      if (s.open && !p.contains(ev.target) && !fullHit(d, ev.target)) closePop(s, false);
    }, true);
    on(d, 'close', function (ev) {
      if (s.open && s.host && ev.target === s.host && !s.host.open) closePop(s, false);
    }, true);
    if (d.defaultView && typeof d.defaultView.addEventListener === 'function') {
      on(d.defaultView, 'resize', function () { if (s.open) placePop(s, false); });
      on(d.defaultView, 'lyra:zoom-change', function () { if (s.open) placePop(s, false); });
    }
    return s;
  }

  function open(row) {
    var doc = row && row.ownerDocument;
    var s = doc ? ensure(doc) : null;
    if (s) openPop(s, row);
  }

  function close(doc, refocus) {
    var s = doc && DOC_POPS ? DOC_POPS.get(doc) : null;
    if (!s) return;
    if (s.open || s.ft || s.pre.textContent) closePop(s, !!refocus);
  }

  function matchesForceScope(s, scopeEl) {
    if (!scopeEl) return false;
    if (s.scope === scopeEl || s.host === scopeEl) return true;
    if (typeof scopeEl.contains === 'function') {
      if (s.host && scopeEl.contains(s.host)) return true;
      if (s.scope && scopeEl.contains(s.scope)) return true;
    }
    return false;
  }

  function sync(scopeEl, opts) {
    var s = scopeEl && scopeEl.ownerDocument && DOC_POPS ? DOC_POPS.get(scopeEl.ownerDocument) : null;
    if (!s || !s.open) return;
    var o = opts || {};
    if (o.forceClose) {
      if (matchesForceScope(s, scopeEl)) closePop(s, false);
      return;
    }
    if (s.frozen || s.scope !== scopeEl) return;
    if (o.hidden) return freezePop(s);
    var entries = domEntries(scopeEl), rowsData = scopeRows(scopeEl, o), shown = rowsData && rowsData.shown;
    if (Array.isArray(shown)) {
      var start = rowsData.win ? rowsData.win.start : 0, end = rowsData.win ? rowsData.win.end : shown.length;
      for (var i = 0; i < shown.length; i++) if (i < start || i >= end) {
        var fm = virtualMeta(scopeEl, shown[i], i, !!rowsData.summary);
        if (fm) entries.push({ el: null, m: fm });
      }
    }
    var hit = matchCandidate(entries, s.ref);
    if (!hit) return closePop(s, false);
    if (s.a && s.a !== hit.el) setExp(s.a, false);
    s.a = hit.el || null;
    var tm = hit.m;
    show(s, tm, tm.steps && tm.steps.length > 1 ? tm.steps : null, pickStep(tm, s.ref), false);
    s.ref = refOf(s, scopeEl, s.a, tm, rowsData);
    if (s.a) setExp(s.a, true);
    placePop(s, false);
  }

  function focusAnchor(row) {
    if (!row || !row.isConnected || typeof row.focus !== 'function') return;
    row.focus({ preventScroll: true });
  }

  function isOpen(doc) {
    var s = doc && DOC_POPS ? DOC_POPS.get(doc) : null;
    return !!(s && s.open);
  }

  function isFrozen(doc) {
    var s = doc && DOC_POPS ? DOC_POPS.get(doc) : null;
    return !!(s && s.open && s.frozen);
  }

  // --- Working Details across a break-in (Task #463) -------------------------
  // The server puts the stopped turn's steps and one break_in row per message in front of the new turn's steps.
  // Until this file has loaded, lifecycle.js shows them all as plain finished steps.

  var STEPS_SHOWN = 6;
  var showEarlier = {};      // chat and agent -> the reader opened the earlier steps

  function isBreak(row) { return !!row.x && row.x.kind === 'break_in'; }

  // Called for every live card. Returns the label and start time, and how to choose and draw the rows.
  function breakIn(prog, m) {
    var rows = prog.bullets, last = rows[rows.length - 1], breaks = rows.filter(isBreak);
    var mine = m.conversation_kind === 'owner_agent' ? 'your break-in' : 'a break-in';
    var out = {};
    if (last && isBreak(last)) out.label = 'Reading ' + (m.sender && m.sender.kind === 'owner' ? 'your break-in' : mine);
    else if (last && last.x) out.label = 'Stopping for ' + mine;
    else if (prog.summary === 'Break in') {      // the connector's title while it stops, and for a turn without a better one
      if (m.mode !== 'steer') out.label = 'Stopping for ' + mine;
      else if (breaks.length) out.label = 'Working';
    }
    if (!rows.some(function (r) { return r.x; })) return out;
    var key = m.conversation_id + ':' + (m.recipient && m.recipient.id);
    var focused = root.document && root.document.activeElement;
    var hadFocus = !!focused && focused.classList.contains('work-earlier') && focused.dataset.key === key;
    if (breaks.length) {
      out.since = breaks[0].x.since;             // one card, one clock
      if (prog.phase === 'thinking') prog.phase = 'working';
    }
    out.win = function (shown, cap) {
      if (cap || showEarlier[key]) return { start: 0, end: shown.length };
      return stepWindow(shown);
    };
    out.draw = function (card, shown, win) {
      Array.prototype.forEach.call(card.querySelectorAll('.work-bullet'), function (li, i) {
        var row = shown[win.start + i];
        if (isBreak(row)) li.replaceWith(breakRow(li.ownerDocument, row.x));
        else if (row.x) markStopped(li);
      });
      if (win.start || (showEarlier[key] && stepWindow(shown).start)) drawEarlier(card, shown, win, key, hadFocus);
    };
    return out;
  }

  // The newest turn first, then as many earlier steps as fit. Break-in rows do not count.
  function stepWindow(shown) {
    var from = shown.reduce(function (at, row, i) { return isBreak(row) ? i + 1 : at; }, 0);
    var turn = shown.slice(from), open = turn.findIndex(function (r) { return r.status !== 'done'; });
    var left = STEPS_SHOWN - turn.length;
    if (left < 0) {
      var start = Math.max(0, Math.min((open < 0 ? turn.length - 1 : open) - 2, -left));
      var end = from + start + STEPS_SHOWN;
      while (!start && from > 0 && isBreak(shown[from - 1])) from--;      // its break-in rows sit right above
      return { start: from + start, end: end };
    }
    while (from > 0 && (isBreak(shown[from - 1]) || left-- > 0)) from--;
    return { start: from, end: shown.length };
  }

  function breakRow(doc, x) {
    var li = node(doc, 'li', 'work-break');
    var text = String(x.text || '');
    li.appendChild(node(doc, 'span', 'pill warn', 'Break in'));
    li.appendChild(node(doc, 'span', 'work-break-text', text, { 'data-tip': text, 'data-tip-clip': '', 'data-tip-full': '' }));
    if (typeof x.at === 'number') {
      li.appendChild(node(doc, 'span', 'work-break-at', new Date(x.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })));
    }
    if (typeof x.from === 'string') li.appendChild(node(doc, 'span', 'work-break-from', 'Stopped work in ' + x.from));
    return li;
  }

  function markStopped(li) {
    li.classList.add('is-stopped');
    li.querySelector('.work-text').after(node(li.ownerDocument, 'span', 'work-stopped', 'Stopped'));
    li.querySelector('.lc-sr:last-child').remove();        // it says "(done)"
  }

  function drawEarlier(card, shown, win, key, hadFocus) {
    var n = shown.slice(0, win.start).reduce(function (sum, row) { return sum + (isBreak(row) ? 0 : row.runs || 1); }, 0);
    var b = node(card.ownerDocument, 'button', 'work-earlier', n ? 'Show ' + n + ' earlier step' + (n === 1 ? '' : 's') : 'Hide earlier steps',
      { type: 'button', 'aria-expanded': String(!n), 'data-key': key });
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      showEarlier[key] = !showEarlier[key];
      redraw(b.closest('.live-status'));
    });
    if (win.start) card.firstChild.remove();               // the plain "N earlier steps done"
    card.prepend(b);
    if (hadFocus) b.focus({ preventScroll: true });
  }

  function redraw(el) {
    var lc = root.LyraLifecycle, st = lc && lc.getLive && lc.getLive(el);
    if (st) lc.updateLive(el, st.msg, st.ctx);
  }

  root.LyraWorkPop = {
    breakIn: breakIn,
    ensure: ensure,
    paint: paint,
    open: open,
    close: close,
    sync: sync,
    captureTarget: captureTarget,
    matchRow: matchRow,
    focusAnchor: focusAnchor,
    isOpen: isOpen,
    isFrozen: isFrozen,
  };
  if (root.document) Array.prototype.forEach.call(root.document.querySelectorAll('.live-status'), redraw);
})(typeof window !== 'undefined' ? window : globalThis);
