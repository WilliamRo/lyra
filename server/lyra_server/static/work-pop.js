// Full-command preview, pin and copy.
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

  var icons = {
    pin: 'M9 4h6l-1 5 3 3H7l3-3-1-5zM12 15v5',
    copy: 'M9 9h10.5v10.5H9zM5 15V4.5h10.5',
    check: 'M5 12.5l4.5 4.5L19 7.5',
    close: 'M5 5l14 14M19 5L5 19',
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

  function setPin(s, v) {
    s.pinOn = !!v;
    s.p.setAttribute('data-pinned', s.pinOn ? 'true' : 'false');
    s.pin.setAttribute('aria-pressed', s.pinOn ? 'true' : 'false');
    s.pin.title = s.pinOn ? 'Unpin' : 'Pin';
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
    clearTimeout(s.peekTimer);
    clearTimeout(s.ht);
    clearTimeout(s.ct);
    s.ht = s.ct = null;
    var prev = s.a;
    var foc = !!(refocus && prev && prev.isConnected && typeof prev.focus === 'function');
    setExp(prev, false);
    natPop(s.p, false);
    s.p.hidden = true;
    if (s.doc && s.doc.body && s.p.parentNode !== s.doc.body) {
      s.doc.body.appendChild(s.p);
      s.host = s.doc.body;
    }
    s.inside = false;
    s.open = false;
    setPin(s, false);
    s.gen += 1;
    s.a = s.scope = s.ref = null;
    s.ft = s.pre.textContent = '';
    setCopied(s, false);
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

  function language(text, tag) {
    var head = text.trimStart();
    if (/^(?:diff --git |--- |\+\+\+ |@@|\*\*\* Begin Patch)/.test(head)) return 'diff';
    if (/^(?:\{\s*(?:"|\}|$)|\[\s*(?:["\[\]{}0-9-]|true|false|null|$))/.test(head)) return 'json';
    if (/^(?:SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|EXPLAIN|BEGIN|PRAGMA)\b/i.test(head)) return 'sql';
    if (/^(?:(?:const|let|var|function|interface|type|async function)\b|export (?:default|const|function)\b|import\s*(?:[{*]|\w+\s+from\s+)|console\.)/.test(head)) return 'js';
    if (/^(?:(?:from|def|async def|import)\s+|class\s+\w+\s*[:(]|print\s*\(|#![^\n]*python)/.test(head)) return 'python';
    if (/^(?:(?:pwsh|powershell)(?:\.exe)?\b|\$env:|[A-Za-z]+-[A-Za-z]+\b)/i.test(head) ||
        /^(?:pwsh|powershell)(?:\.exe)?$/i.test(tag)) return 'ps';
    if (/^(?:execute|bash|sh|zsh|shell|terminal|cmd|run_command|command)$/i.test(tag) ||
        /^(?:git|rg|grep|sed|cat|echo|export|curl|python[0-9.]*|node|bash|sh|zsh|psql|npm|npx|pytest|go|cargo|make|docker|ls)\b/.test(head) ||
        (/^[\w.-]+$/.test(tag) && head.split(/[\s;]/, 1)[0] === tag)) return 'shell';
    return 'plain';
  }

  var keywords = {
    shell: /^(?:if|then|else|elif|fi|do|done|for|in|while|case|esac|export|local|function|return)$/,
    ps: /^(?:if|else|elseif|foreach|in|while|function|param|return|try|catch|throw|true|false|null)$/i,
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
    var program = '', atCommand = true, embedded = '', heredoc = null;
    for (var i = 0; i < src.length;) {
      var start = i, c = src[i], kind = '', end, token;
      here.lastIndex = variable.lastIndex = flag.lastIndex = number.lastIndex = word.lastIndex = i;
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
        atCommand = true; program = embedded = '';
        continue;
      } else if (/\s/.test(c)) {
        while (++i < src.length && src[i] !== '\n' && /\s/.test(src[i])) {}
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
        i = flag.lastIndex; kind = 'flag';
        embedded = inlineLanguage(program, src.slice(start, i));
      } else if (/\d/.test(c) && number.test(src)) {
        i = number.lastIndex; kind = 'flag'; embedded = '';
      } else if ((token = word.exec(src))) {
        i = word.lastIndex; token = token[0];
        if (keywords[lang].test(token)) kind = 'kw';
        else if (shell && atCommand) {
          program = token.toLowerCase().split('/').pop().replace(/\.exe$/, '');
          kind = 'name';
        } else if (src[i] === '(') kind = 'name';
        atCommand = false; embedded = '';
      } else {
        i++;
        if (shell && /[|;&]/.test(c)) { atCommand = true; program = ''; }
        if (c !== '=') embedded = '';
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
    if (!s.open || s.ft !== m.ft || s.ref.tag !== m.tag) {
      s.gen += 1;
      paint(s.pre, m.ft, m.tag);
      s.pre.scrollTop = 0;
      clearTimeout(s.ct);
      setCopied(s, false);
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
    var p = node(d, 'div', 'work-pop', null, { role: 'dialog', 'aria-label': 'Full command', 'data-pinned': 'false' });
    if (typeof p.showPopover === 'function') p.setAttribute('popover', 'manual');
    p.hidden = true;
    var pin = iconButton(d, 'pin', 'Pin');
    pin.setAttribute('aria-pressed', 'false');
    var copy = iconButton(d, 'copy', 'Copy');
    var cls = iconButton(d, 'close', 'Close');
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
      doc: d, p: p, host: null, pre: pre, pin: pin, copy: copy, copyPath: copy.querySelector('path'),
      open: false, pinOn: false, a: null, scope: null, ref: null, ft: '', gen: 0,
      ht: null, ct: null, esc: 0, peekTimer: null, inside: false,
    };
    DOC_POPS.set(d, s);
    var tog = function (row) {
      if (s.open && s.pinOn && s.a === row) closePop(s, false);
      else openPop(s, row, true);
    };
    var win = d.defaultView || root;
    var nav = win.navigator;
    var mac = /Mac|iP(hone|ad|od)/i.test((nav.userAgentData && nav.userAgentData.platform) || nav.platform);
    var modifier = mac ? 'Meta' : 'Alt';
    var hovered = null, used = false, chord = false, released = false;
    function modified(ev) {
      return !ev.ctrlKey && !ev.shiftKey && (mac ? ev.metaKey && !ev.altKey : ev.altKey && !ev.metaKey) &&
        !(ev.getModifierState && ev.getModifierState('AltGraph'));
    }
    function interacting() {
      var sel = win.getSelection();
      return s.inside || p.contains(d.activeElement) ||
        (sel && !sel.isCollapsed && (p.contains(sel.anchorNode) || p.contains(sel.focusNode)));
    }
    function dismissPeek(force) {
      clearTimeout(s.peekTimer);
      if (s.open && !s.pinOn && (force || !interacting())) closePop(s, false);
    }
    function resetInput() {
      hovered = null;
      used = chord = false;
      dismissPeek(true);
    }
    function preview() {
      if (!hovered || !hovered.isConnected || !hovered.getClientRects().length || chord || s.pinOn) return;
      released = false;
      openPop(s, hovered, false);
      used = true;
    }
    on(d, 'pointerover', function (ev) {
      if (ev.pointerType !== 'mouse' && ev.pointerType !== 'pen') return;
      s.inside = p.contains(ev.target);
      if (s.inside) { clearTimeout(s.ht); return; }
      hovered = fullHit(d, ev.target);
      if (hovered && modified(ev) && !chord) preview();
    });
    on(d, 'pointerout focusout', function (ev) {
      var to = ev.relatedTarget;
      if (ev.type === 'pointerout') {
        if (ev.pointerType !== 'mouse' && ev.pointerType !== 'pen') return;
        hovered = fullHit(d, to);
        s.inside = p.contains(to);
        clearTimeout(s.peekTimer);
      }
      if (s.open && !s.pinOn && !s.inside && (released || !(s.a && s.a.contains(to)))) {
        clearTimeout(s.ht);
        s.ht = setTimeout(function () { dismissPeek(false); }, 180);
      }
    });
    on(d, 'selectionchange', function () {
      if ((released || !hovered) && !s.inside && !s.pinOn && s.open && !interacting()) dismissPeek(false);
    });
    on(d, 'wheel', function (ev) { if (modified(ev)) chord = true; dismissPeek(false); }, true);
    on(pin, 'click', function (ev) { ev.stopPropagation(); if (s.open) setPin(s, !s.pinOn); });
    on(copy, 'click', function (ev) { ev.stopPropagation(); copyPop(s); });
    on(cls, 'click', function (ev) { ev.stopPropagation(); closePop(s, true); });
    on(d, 'click', function (ev) {
      var row = fullHit(d, ev.target);
      if (!row || ((ev.metaKey || ev.ctrlKey || ev.shiftKey) && ev.target.closest('a'))) return;
      var win = d.defaultView || root;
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
      if (ev.key === modifier) {
        if (!ev.repeat) {
          chord = !modified(ev);
          if (!chord && hovered && !s.pinOn) {
            clearTimeout(s.peekTimer);
            s.peekTimer = setTimeout(preview, 120);
          }
        }
        return;
      }
      if (ev.key !== 'Escape' && (ev.altKey || ev.metaKey || ev.ctrlKey)) {
        chord = true;
        used = false;
        dismissPeek(false);
        return;
      }
      clearTimeout(s.peekTimer);
      var row = fullHit(d, ev.target);
      if (row && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();
        ev.stopPropagation();
        tog(row);
      }
    }, true);
    on(d, 'keyup', function (ev) {
      if (ev.key !== modifier) return;
      if (!mac && used && !chord && !ev.ctrlKey) ev.preventDefault();
      chord = used = false;
      released = true;
      dismissPeek(false);
    }, true);
    on(win, 'blur', resetInput);
    on(d, 'visibilitychange', function () { if (d.hidden) resetInput(); });
    on(d, 'pointerdown', function (ev) {
      clearTimeout(s.peekTimer);
      if (ev.pointerType === 'touch') hovered = null;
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
    if (!s) return;
    clearTimeout(s.peekTimer);
    if (s.open || s.ft || s.pre.textContent) closePop(s, !!refocus);
  }

  function sync(scopeEl, opts) {
    var s = scopeEl && scopeEl.ownerDocument && DOC_POPS ? DOC_POPS.get(scopeEl.ownerDocument) : null;
    if (!s) return;
    if (opts && (opts.hidden || opts.forceClose)) clearTimeout(s.peekTimer);
    if (!s.open || s.scope !== scopeEl) return;
    var o = opts || {};
    if (o.forceClose || o.hidden) return closePop(s, false);
    var target = matchRow(scopeEl, s.ref);
    if (target) {
      clearTimeout(s.ht);
      s.ht = null;
      var tm = metaOf(target);
      if (s.a && s.a !== target) setExp(s.a, false);
      s.a = target;
      if (tm.ft !== s.ft || tm.tag !== s.ref.tag) {
        s.gen += 1;
        s.ft = tm.ft;
        paint(s.pre, tm.ft, tm.tag);
        clearTimeout(s.ct);
        setCopied(s, false);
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
