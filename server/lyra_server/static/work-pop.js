// Full-command popover: click to open, copy, step through grouped commands.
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
    var button = node(doc, 'button', 'work-pop-btn work-pop-' + name, null, { type: 'button' });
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

  function renderBar(s) {
    var steps = s.steps;
    s.bar.hidden = !steps;
    if (!steps) return;
    var e = steps[s.k], runs = 0;
    steps.forEach(function (x) { runs += x.n || 1; });
    s.count.textContent = (s.k + 1) + ' / ' + steps.length + (runs !== steps.length ? ' \u00b7 ' + runs + ' runs' : '');
    s.stag.textContent = (e.tag || '') + (e.n > 1 ? ' \u00d7' + e.n : '');
    s.sst.textContent = e.failed ? 'failed' : e.st === 'active' ? 'running' : e.st === 'pending' ? 'pending' : 'done';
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

  function refOf(s, scopeEl, row, m) {
    var r = snapOf(scopeEl, row, m);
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
    s.ref = refOf(s, s.scope, s.a, s.m);
    placePop(s);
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
    var z = zoomState();
    var sc = z && z.scale > 1 ? z.scale : 1;
    var tx = sc > 1 ? z.tx : 0;
    var ty = sc > 1 ? z.ty : 0;
    var rawR = a.getBoundingClientRect();
    var r = sc > 1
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
    var top = (maxY - r.bottom - 6 >= ph || maxY - r.bottom >= r.top - minY) ? r.bottom + 6 : r.top - ph - 6;
    var rawLeft = Math.max(minX, Math.min(r.left, Math.max(minX, maxX - pw)));
    var rawTop = Math.max(minY, Math.min(top, Math.max(minY, maxY - ph)));
    if (sc > 1) {
      var hud = d.getElementById && d.getElementById('zoom-hud');
      if (hud && !hud.hidden && typeof hud.getBoundingClientRect === 'function') {
        var hudR = hud.getBoundingClientRect();
        if (hudR.width > 0 && hudR.height > 0) {
          var hudLeft = (hudR.left - tx) / sc;
          var hudTop = (hudR.top - 8 - ty) / sc;
          var hudBottom = Math.ceil((hudR.bottom + 8 - ty) / sc);
          if (rawLeft + pw > hudLeft && rawTop < hudBottom && rawTop + ph > hudTop && maxY - hudBottom >= 100) {
            minY = Math.max(minY, hudBottom);
            var hudAvailH = Math.max(80, Math.floor(maxY - minY));
            p.style.maxHeight = hudAvailH + 'px';
            fitTight(hudAvailH);
            pw = p.offsetWidth || pw;
            ph = p.offsetHeight || ph;
            top = (maxY - r.bottom - 6 >= ph || maxY - r.bottom >= r.top - minY) ? r.bottom + 6 : r.top - ph - 6;
            rawLeft = Math.max(minX, Math.min(r.left, Math.max(minX, maxX - pw)));
            rawTop = Math.max(minY, Math.min(top, Math.max(minY, maxY - ph)));
          }
        }
      }
    }
    p.style.left = (sc > 1 ? Math.max(minX, Math.floor(rawLeft)) : Math.round(rawLeft)) + 'px';
    p.style.top = (sc > 1 ? Math.max(minY, Math.floor(rawTop)) : Math.round(rawTop)) + 'px';
    if (sc > 1) notifyTopLayer(d);
  }

  function closePop(s, refocus) {
    if (!s) return;
    clearTimeout(s.ct);
    s.ct = null;
    var prev = s.a;
    var foc = !!(refocus && prev && prev.isConnected && typeof prev.focus === 'function');
    setExp(prev, false);
    natPop(s.p, false);
    s.p.hidden = true;
    s.p.classList.remove('is-tight');
    s.p.style.removeProperty('max-width');
    s.p.style.removeProperty('min-width');
    s.p.style.removeProperty('max-height');
    if (s.doc && s.doc.body && s.p.parentNode !== s.doc.body) {
      s.doc.body.appendChild(s.p);
      s.host = s.doc.body;
    }
    s.open = false;
    s.gen += 1;
    s.a = s.scope = s.ref = s.m = s.steps = null;
    s.k = -1;
    s.plain = false;
    s.ft = s.tag = s.pre.textContent = '';
    s.bar.hidden = true;
    s.title.textContent = 'Full command';
    s.title.classList.remove('is-intent');
    setCopied(s, false);
    notifyTopLayer(s.doc);
    if (foc) prev.focus({ preventScroll: true });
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
    // A grouped Summary row keeps its popover while steps join it, finish or fail (Task #257).
    if (target.sm && target.mode === 's') {
      var grp = null;
      for (var g = 0; g < rows.length; g++) {
        var gm = metaOf(rows[g]);
        if (!gm || gm.mode !== 's' || gm.sm !== target.sm || !(target.grp || gm.steps)) continue;
        if (gm.idx === target.idx) return rows[g];
        grp = grp || rows[g];
      }
      if (grp) return grp;
    }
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
    var hit = exact || shifted || inPlace || modeToggle;
    if (hit || !target.ft || target.mode !== 'd') return hit;
    // From Detail into Summary: the grouped row of the same intent that now holds the same command.
    var want = String(target.sm || '').replace(/\s+/g, ' ').trim();
    for (var h = 0; h < rows.length; h++) {
      var hm = metaOf(rows[h]);
      if (hm && hm.steps && (!want || want === hm.sm) && hm.steps.some(function (st) { return st.ft === target.ft; })) return rows[h];
    }
    return null;
  }

  function snapOf(scopeEl, row, m) {
    var cap = captureTarget(scopeEl, row);
    if (cap) return cap;
    return {
      ft: m.ft, idx: typeof m.idx === 'number' ? m.idx : null, tag: m.tag || '',
      txt: m.txt || '', sm: m.sm || '', mode: m.mode || '', key: m.key || m.ft, otherFts: [],
    };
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
    var m = metaOf(row);
    var d = s && s.doc;
    if (!m || !d || !d.body) return;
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
    var steps = m.steps && m.steps.length > 1 ? m.steps : null;
    var k = !steps ? -1 : s.open && s.a === row && s.steps ? Math.min(s.k, steps.length - 1) :
      (typeof m.sel === 'number' ? m.sel : steps.length - 1);
    if (show(s, m, steps, k, !s.open)) s.pre.scrollTop = 0;
    s.a = row;
    s.scope = m.scope;
    s.ref = refOf(s, m.scope, row, m);
    s.open = true;
    setExp(row, true);
    s.p.hidden = false;
    natPop(s.p, true);
    placePop(s);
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
    head.appendChild(title);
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
    p.appendChild(head);
    p.appendChild(bar);
    p.appendChild(pre);
    var s = {
      doc: d, p: p, host: null, pre: pre, copy: copy, copyPath: copy.querySelector('path'),
      title: title, bar: bar, prev: prev, next: next, count: count, stag: stag, sst: sst,
      open: false, a: null, scope: null, ref: null, m: null, steps: null, k: -1,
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
          (d.body.classList.contains('is-viewport-pan-ready') || d.body.classList.contains('is-viewport-panning'))) return;
      if (s.open && !p.contains(ev.target) && !fullHit(d, ev.target)) closePop(s, false);
    }, true);
    on(d, 'scroll', function (ev) {
      if (s.open && ev.target !== pre && !p.contains(ev.target)) placePop(s);
    }, true);
    if (d.defaultView && typeof d.defaultView.addEventListener === 'function') {
      on(d.defaultView, 'resize', function () { if (s.open) placePop(s); });
      on(d.defaultView, 'lyra:zoom-change', function () { if (s.open) placePop(s); });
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

  function sync(scopeEl, opts) {
    var s = scopeEl && scopeEl.ownerDocument && DOC_POPS ? DOC_POPS.get(scopeEl.ownerDocument) : null;
    if (!s || !s.open || s.scope !== scopeEl) return;
    var o = opts || {};
    if (o.forceClose || o.hidden) return closePop(s, false);
    var target = matchRow(scopeEl, s.ref);
    if (target) {
      var tm = metaOf(target);
      if (s.a && s.a !== target) setExp(s.a, false);
      s.a = target;
      show(s, tm, tm.steps && tm.steps.length > 1 ? tm.steps : null, pickStep(tm, s.ref), false);
      s.ref = refOf(s, scopeEl, target, tm);
      setExp(target, true);
      placePop(s);
    } else {
      closePop(s, false);
    }
  }

  function focusAnchor(row) {
    if (!row || !row.isConnected || typeof row.focus !== 'function') return;
    row.focus({ preventScroll: true });
  }

  function isOpen(doc) {
    var s = doc && DOC_POPS ? DOC_POPS.get(doc) : null;
    return !!(s && s.open);
  }

  root.LyraWorkPop = {
    ensure: ensure,
    paint: paint,
    open: open,
    close: close,
    sync: sync,
    captureTarget: captureTarget,
    matchRow: matchRow,
    focusAnchor: focusAnchor,
    isOpen: isOpen,
  };
})(typeof window !== 'undefined' ? window : globalThis);
