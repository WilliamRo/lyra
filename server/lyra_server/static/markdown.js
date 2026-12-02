// Lyra markdown.js: DOM-safe Markdown subset for chat bubbles (zero dependencies).
//
// Two stages, as in UI_SPEC_AND_QA section 4.7:
//   parse(text)  -> block AST (pure data, no DOM; testable in any JS engine)
//   render(text) -> DocumentFragment built only with createElement / createTextNode /
//                   setAttribute / classList. No HTML string is ever parsed.
// Math goes through the vendored KaTeX (window.katex) when it is loaded; otherwise the
// TeX source is shown as text. Semantic colour tokens (==red:text==) map to fixed CSS
// classes from an allow-list, never to user-supplied styles.
//
// Wave 2 additions:
//   - GitHub-style callouts: "> [!NOTE]" ... "> [!CAUTION]" become a "callout" block.
//   - Question cards: a ```lyra-questions fence with valid JSON becomes a "questions" block
//     (malformed JSON stays a literal code block). parseQuestions, initialAnswers,
//     answerText, validateAnswers, formatAnswers and readAnswers are pure; the card itself
//     is DOM-built and reports through render(text, { questions: fn(spec, index) }).
//   - render(text, { mentions: ['dario', ...] }) highlights those @handles in text runs.
//
// Stage 4F:
//   - "#123" message references (1 to 6 digits) parse into { t: 'ref', id } tokens. With
//     render(text, { onJumpMessage: fn(id, event) }) they become quiet jump chips
//     (<button class="md-msg-ref" data-msg-id>); without it they stay plain text. Code, links,
//     headings and question-card labels never carry chips. messageRefs(text) lists the ids.
//
// Task #28:
//   - "Task #15" (any case, a whole word) is a task reference, never a message one: with
//     render(text, { onJumpTask: fn(id, event) }) it becomes a chip that opens the task
//     (<button class="md-msg-ref md-task-ref" data-task-id>); without it, plain text.
(function (root) {
  'use strict';

  var COLORS = ['red', 'orange', 'amber', 'green', 'blue', 'purple', 'gray'];
  var MAX_INPUT = 64000;      // characters; the server caps messages well below this
  var MAX_NEST = 2;           // quotes, nested lists and colour spans
  var MAX_INLINE_DEPTH = 4;   // emphasis inside emphasis
  var MAX_TEX = 4000;         // longer formulas are shown as source, not rendered
  var ESCAPABLE = '\\`*_~$=|[]()#>-+.!{}';
  var CALLOUTS = ['note', 'tip', 'important', 'warning', 'caution'];
  var CALLOUT_LABEL = { note: 'Note', tip: 'Tip', important: 'Important', warning: 'Warning', caution: 'Caution' };
  var CALLOUT_RE = /^\s*\[!(note|tip|important|warning|caution)\]\s*(.*)$/i;
  var QUESTIONS_LANG = 'lyra-questions';
  var Q_TYPES = ['choice', 'multi', 'text'];
  var Q_MAX = 12;             // questions per card
  var OPT_MAX = 12;           // options per question
  // Same rule as the server (messaging.MENTION_RE): not preceded by a word, dot or dash character.
  var MENTION_RE = /(^|[^A-Za-z0-9_.-])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})/g;
  // Message references: "#" plus a positive id of 1 to 6 digits, not followed by a word character
  // (so "#2563eb" and "#1st" stay text), and not preceded by a word character, "/", "&" or "#"
  // (URL fragments, HTML entities, "##"). Checked by hand, so no regex lookbehind is needed.
  var MSG_REF_RE = /^#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/;
  var MSG_REF_BEFORE = /[A-Za-z0-9_\/&#]/;
  // Task references: the word "task" (any case) and a "#" id, so "#15" alone stays a message reference.
  // Never inside an @handle or a dotted or hyphenated word: "@task #3" and "@qa-task #3" keep the whole
  // mention, and their "#3" stays a message reference (the same boundary as MENTION_RE, plus "@").
  var TASK_REF_RE = /^task #([1-9][0-9]{0,5})(?![0-9A-Za-z_])/i;
  var TASK_REF_BEFORE = /[A-Za-z0-9_.@-]/;

  // ===========================================================================
  // Stage 1: blocks
  // ===========================================================================

  var FENCE_RE = /^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)[^`]*$/;
  var HEADING_RE = /^ {0,3}(#{1,4})\s+(.*?)\s*#*\s*$/;
  var HR_RE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
  var QUOTE_RE = /^ {0,3}>\s?(.*)$/;
  var ITEM_RE = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
  var TASK_RE = /^\[( |x|X)\]\s+(.*)$/;
  var DELIM_RE = /^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$/;
  var DELIM_ONE_RE = /^\|\s*:?-{3,}:?\s*\|$/;

  function parse(text) {
    var src = String(text == null ? '' : text).replace(/\r\n?/g, '\n');
    if (src.length > MAX_INPUT) src = src.slice(0, MAX_INPUT);
    return parseBlocks(src.split('\n'), 0);
  }

  function indentOf(line) {
    var n = 0;
    for (var i = 0; i < line.length; i++) {
      if (line[i] === ' ') n += 1;
      else if (line[i] === '\t') n += 2;
      else break;
    }
    return n;
  }

  function isDelimRow(line) {
    var t = line.trim();
    return DELIM_RE.test(t) || DELIM_ONE_RE.test(t);
  }

  function startsTable(lines, i) {
    return lines[i].indexOf('|') !== -1 && i + 1 < lines.length && isDelimRow(lines[i + 1]);
  }

  // Display math: "$$ x $$" on one line, or "$$" ... "$$" across lines.
  function matchDisplayMath(lines, i) {
    var t = lines[i].trim();
    if (t.slice(0, 2) !== '$$') return null;
    if (t.length > 4 && t.slice(-2) === '$$') {
      var one = t.slice(2, -2).trim();
      return one ? { tex: one, next: i + 1 } : null;
    }
    var parts = [t.slice(2)];
    for (var j = i + 1; j < lines.length; j++) {
      var tj = lines[j].trim();
      if (tj.slice(-2) === '$$') {
        parts.push(tj.slice(0, -2));
        var tex = parts.join('\n').trim();
        return tex ? { tex: tex, next: j + 1 } : null;
      }
      parts.push(lines[j]);
    }
    return null;
  }

  function startsBlock(lines, i) {
    var line = lines[i];
    return FENCE_RE.test(line) || HEADING_RE.test(line) || HR_RE.test(line) ||
      QUOTE_RE.test(line) || ITEM_RE.test(line) || startsTable(lines, i) ||
      matchDisplayMath(lines, i) !== null;
  }

  function parseBlocks(lines, depth) {
    var out = [];
    var i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) { i += 1; continue; }
      var m;

      // i. Fenced code: highest precedence, contents are literal.
      if ((m = FENCE_RE.exec(line))) {
        var fence = m[1];
        var closeRe = new RegExp('^ {0,3}' + (fence[0] === '`' ? '`' : '~') + '{' + fence.length + ',}\\s*$');
        var body = [];
        i += 1;
        while (i < lines.length && !closeRe.test(lines[i])) { body.push(lines[i]); i += 1; }
        i += 1;
        var lang = (m[2] || '').slice(0, 32);
        var code = body.join('\n');
        if (lang.toLowerCase() === QUESTIONS_LANG) {
          var spec = parseQuestions(code);          // malformed JSON stays a literal code block
          if (spec) { out.push({ type: 'questions', spec: spec }); continue; }
        }
        out.push({ type: 'code', lang: lang, text: code });
        continue;
      }

      // ii. Display math.
      var dm = matchDisplayMath(lines, i);
      if (dm) {
        out.push({ type: 'math', display: true, tex: dm.tex });
        i = dm.next;
        continue;
      }

      // iii. GFM table: header row, delimiter row, body rows.
      if (startsTable(lines, i)) {
        var head = splitRow(line);
        var align = splitRow(lines[i + 1]).map(alignOf);
        if (head.length === align.length) {
          i += 2;
          var rows = [];
          while (i < lines.length && lines[i].trim() && lines[i].indexOf('|') !== -1) {
            rows.push(padRow(splitRow(lines[i]), head.length));
            i += 1;
          }
          out.push({
            type: 'table', align: align,
            head: head.map(function (c) { return parseInline(c); }),
            rows: rows.map(function (r) { return r.map(function (c) { return parseInline(c); }); }),
          });
          continue;
        }
      }

      // iv. Headings (# to ####), rendered one level down inside bubbles.
      if ((m = HEADING_RE.exec(line)) && m[2]) {
        out.push({ type: 'heading', level: m[1].length, children: parseInline(m[2]) });
        i += 1;
        continue;
      }

      // v. Horizontal rule (checked before lists so "- - -" and "***" are rules).
      if (HR_RE.test(line)) {
        out.push({ type: 'hr' });
        i += 1;
        continue;
      }

      // vi. Blockquote: consecutive "> " lines, parsed recursively up to MAX_NEST.
      if (QUOTE_RE.test(line)) {
        var inner = [];
        while (i < lines.length && (m = QUOTE_RE.exec(lines[i]))) { inner.push(m[1]); i += 1; }
        // GitHub callout: the first quoted line is "[!NOTE]" (text after the marker starts the body).
        var cm = CALLOUT_RE.exec(inner[0] || '');
        if (cm) {
          var rest = inner.slice(1);
          if (cm[2].trim()) rest.unshift(cm[2].trim());
          out.push({
            type: 'callout', kind: cm[1].toLowerCase(),
            children: depth < MAX_NEST ? parseBlocks(rest, depth + 1)
              : [{ type: 'paragraph', children: parseInline(rest.join('\n')) }],
          });
          continue;
        }
        out.push({
          type: 'quote',
          children: depth < MAX_NEST ? parseBlocks(inner, depth + 1)
            : [{ type: 'paragraph', children: parseInline(inner.join('\n')) }],
        });
        continue;
      }

      // vii. Lists.
      if (ITEM_RE.test(line)) {
        var res = parseList(lines, i, indentOf(line), 0);
        out.push(res.list);
        i = res.next;
        continue;
      }

      // viii. Paragraph: lines joined with line breaks until a blank line or a new block.
      var para = [line];
      i += 1;
      while (i < lines.length && lines[i].trim() && !startsBlock(lines, i)) { para.push(lines[i]); i += 1; }
      out.push({ type: 'paragraph', children: parseInline(para.join('\n')) });
    }
    return out;
  }

  function markerKind(marker) {
    return /\d/.test(marker) ? 'ol' : 'ul';
  }

  function makeItem(text) {
    var task = TASK_RE.exec(text);
    if (task) return { task: true, checked: task[1] !== ' ', text: task[2], sub: null };
    return { task: false, checked: false, text: text, sub: null };
  }

  // Items at `base` indent; deeper items (2+ spaces) nest up to two levels.
  function parseList(lines, start, base, level) {
    var first = ITEM_RE.exec(lines[start]);
    var kind = markerKind(first[2]);
    var list = { type: 'list', ordered: kind === 'ol', start: kind === 'ol' ? parseInt(first[2], 10) : 1,
                 items: [] };
    var i = start;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) break;
      var m = ITEM_RE.exec(line);
      var ind = indentOf(line);
      if (m && ind < base + 2) {
        if (ind < base || markerKind(m[2]) !== kind) break;
        list.items.push(makeItem(m[3]));
        i += 1;
        continue;
      }
      var last = list.items[list.items.length - 1];
      if (m && ind >= base + 2 && last) {
        // Nested list under the previous item (top level plus up to MAX_NEST levels).
        if (!last.sub && level < MAX_NEST) {
          var res = parseList(lines, i, ind, level + 1);
          last.sub = res.list;
          i = res.next;
          continue;
        }
        last.text += '\n' + m[2] + ' ' + m[3];
        i += 1;
        continue;
      }
      // Continuation line: indented text belongs to the previous item.
      if (last && ind >= base + 1 && !startsBlock(lines, i)) {
        last.text += '\n' + line.trim();
        i += 1;
        continue;
      }
      break;
    }
    list.items.forEach(function (it) { it.children = parseInline(it.text); delete it.text; });
    return { list: list, next: i };
  }

  // Split a table row on unescaped pipes, keeping pipes inside `code` and $math$.
  function splitRow(line) {
    var s = line.trim();
    if (s[0] === '|') s = s.slice(1);
    if (s.length && s[s.length - 1] === '|' && s[s.length - 2] !== '\\') s = s.slice(0, -1);
    var cells = [];
    var cur = '';
    var i = 0;
    while (i < s.length) {
      var ch = s[i];
      if (ch === '\\' && s[i + 1] === '|') { cur += '|'; i += 2; continue; }
      if (ch === '\\' && i + 1 < s.length) { cur += ch + s[i + 1]; i += 2; continue; }
      if (ch === '`') {
        var run = countRun(s, i, '`');
        var close = findBacktickClose(s, i + run, run);
        if (close !== -1) { cur += s.slice(i, close + run); i = close + run; continue; }
        cur += s.slice(i, i + run);
        i += run;
        continue;
      }
      if (ch === '$' && s[i + 1] !== '$') {
        var end = findMathClose(s, i);
        if (end !== -1) { cur += s.slice(i, end + 1); i = end + 1; continue; }
      }
      if (ch === '|') { cells.push(cur.trim()); cur = ''; i += 1; continue; }
      cur += ch;
      i += 1;
    }
    cells.push(cur.trim());
    return cells;
  }

  function padRow(row, n) {
    var out = row.slice(0, n);
    while (out.length < n) out.push('');
    return out;
  }

  function alignOf(cell) {
    var c = cell.trim();
    var left = c[0] === ':';
    var right = c[c.length - 1] === ':';
    if (left && right) return 'center';
    if (right) return 'right';
    if (left) return 'left';
    return '';
  }

  // ===========================================================================
  // Stage 2: inline tokens (single line per token; "\n" becomes a line break)
  // ===========================================================================

  function countRun(s, i, ch) {
    var n = 0;
    while (s[i + n] === ch) n += 1;
    return n;
  }

  function lineEnd(s, i) {
    var e = s.indexOf('\n', i);
    return e === -1 ? s.length : e;
  }

  function findBacktickClose(s, from, run) {
    var end = lineEnd(s, from);
    var j = from;
    while (j < end) {
      var k = s.indexOf('`', j);
      if (k === -1 || k >= end) return -1;
      var n = countRun(s, k, '`');
      if (n === run) return k;
      j = k + n;
    }
    return -1;
  }

  // Inline math guard (currency-safe): opener not followed by whitespace; the first
  // later "$" on the line must not follow whitespace or a backslash and must not be
  // followed by a digit. "$5 to $10" therefore stays text.
  function findMathClose(s, i) {
    var next = s[i + 1];
    if (next === undefined || /\s/.test(next) || next === '$') return -1;
    var end = lineEnd(s, i + 1);
    var j = s.indexOf('$', i + 1);
    while (j !== -1 && j < end && s[j - 1] === '\\') j = s.indexOf('$', j + 1);
    if (j === -1 || j >= end) return -1;
    if (/\s/.test(s[j - 1]) || /[0-9]/.test(s[j + 1] || '')) return -1;
    if (j === i + 1) return -1;
    return j;
  }

  var COLOR_RE = /^==([a-z]+):((?:[^=\n]|=(?!=))+)==/;
  var LINK_RE = /^\[([^\]\n]{1,500})\]\((https?:\/\/[^\s()<>"'`]+(?:\([^\s()<>"'`]*\)[^\s()<>"'`]*)*)\)/;
  var URL_RE = /^https?:\/\/[^\s<>"'`]+/;

  function isAlnum(ch) {
    return !!ch && /[A-Za-z0-9]/.test(ch);
  }

  function trimUrl(url) {
    var u = url;
    while (/[.,;:!?'"*_~]$/.test(u)) u = u.slice(0, -1);
    // Drop an unbalanced trailing ")" (common when a URL sits inside parentheses).
    while (u[u.length - 1] === ')' && (u.split('(').length - 1) < (u.split(')').length - 1)) u = u.slice(0, -1);
    return u;
  }

  function parseInline(text, depth) {
    return inline(String(text == null ? '' : text), depth || 0, 0);
  }

  // colorDepth counts nested colour spans; depth counts emphasis nesting.
  function inline(s, colorDepth, depth) {
    var out = [];
    var buf = '';
    var noClose = {};           // delimiter -> true once no closer exists later on this line
    var lineStart = 0;
    function flush() { if (buf) { out.push({ t: 'text', v: buf }); buf = ''; } }
    function push(tok) { flush(); out.push(tok); }

    var i = 0;
    while (i < s.length) {
      var ch = s[i];

      if (ch === '\n') { push({ t: 'br' }); i += 1; noClose = {}; lineStart = i; continue; }

      if (ch === '\\' && i + 1 < s.length && ESCAPABLE.indexOf(s[i + 1]) !== -1) {
        buf += s[i + 1];
        i += 2;
        continue;
      }

      // i. Inline code: literal, so math and colour tokens inside it are not evaluated.
      if (ch === '`') {
        var run = countRun(s, i, '`');
        var close = noClose['`' + run] ? -1 : findBacktickClose(s, i + run, run);
        if (close === -1) { noClose['`' + run] = true; buf += s.slice(i, i + run); i += run; continue; }
        var code = s.slice(i + run, close);
        if (code.length > 2 && code[0] === ' ' && code[code.length - 1] === ' ' && code.trim()) {
          code = code.slice(1, -1);
        }
        push({ t: 'code', v: code });
        i = close + run;
        continue;
      }

      // ii. Inline math.
      if (ch === '$') {
        if (s[i + 1] === '$') { buf += '$$'; i += 2; continue; }
        var mEnd = findMathClose(s, i);
        if (mEnd !== -1) { push({ t: 'math', v: s.slice(i + 1, mEnd) }); i = mEnd + 1; continue; }
        buf += '$';
        i += 1;
        continue;
      }

      // iii. Semantic colour token from the allow-list; anything else stays literal.
      if (ch === '=' && s[i + 1] === '=') {
        var cm = COLOR_RE.exec(s.slice(i, lineEnd(s, i)));
        if (cm) {
          if (COLORS.indexOf(cm[1]) !== -1) {
            push({
              t: 'color', c: cm[1],
              children: colorDepth < MAX_NEST ? inline(cm[2], colorDepth + 1, depth) : [{ t: 'text', v: cm[2] }],
            });
          } else {
            buf += cm[0];
          }
          i += cm[0].length;
          continue;
        }
      }

      // iv. Bold, strikethrough, italic.
      if ((ch === '*' || ch === '_' || ch === '~') && depth < MAX_INLINE_DEPTH) {
        var em = matchEmphasis(s, i, noClose);
        if (em) {
          push({ t: em.tag, children: inline(s.slice(i + em.len, em.close), colorDepth, depth + 1) });
          i = em.close + em.len;
          continue;
        }
      }

      // v. Links: [label](https://...) and bare http(s) URLs only.
      if (ch === '[') {
        var lm = LINK_RE.exec(s.slice(i, lineEnd(s, i)));
        if (lm) { push({ t: 'link', href: lm[2], v: lm[1] }); i += lm[0].length; continue; }
      }
      if ((ch === 'h' || ch === 'H') && !isAlnum(s[i - 1]) && i >= lineStart) {
        var um = URL_RE.exec(s.slice(i, lineEnd(s, i)));
        if (um && /^https?:\/\//i.test(um[0])) {
          var url = trimUrl(um[0]);
          if (url.length > 'https://'.length - 1) {
            push({ t: 'link', href: url, v: url });
            i += url.length;
            continue;
          }
        }
      }

      // vi. Task references "Task #12" (see TASK_REF_RE): taken whole, so their "#12" never reads as a message.
      if ((ch === 'T' || ch === 't') && !(i > 0 && TASK_REF_BEFORE.test(s[i - 1]))) {
        var rt = TASK_REF_RE.exec(s.slice(i, i + 13));
        if (rt) { push({ t: 'taskref', id: Number(rt[1]), v: rt[0] }); i += rt[0].length; continue; }
      }

      // vii. Message references "#123" (see MSG_REF_RE). An escaped "\#" never gets here.
      if (ch === '#' && !(i > 0 && MSG_REF_BEFORE.test(s[i - 1]))) {
        var rm = MSG_REF_RE.exec(s.slice(i, i + 8));
        if (rm) { push({ t: 'ref', id: Number(rm[1]), v: rm[0] }); i += rm[0].length; continue; }
      }

      buf += ch;
      i += 1;
    }
    flush();
    return out;
  }

  // Message ids referenced as "#123" in the rendered places of a text (not in code, links,
  // headings or question cards), unique and in order of appearance.
  function messageRefs(text) {
    var ids = [];
    function walkInline(tokens) {
      (tokens || []).forEach(function (t) {
        if (t.t === 'ref' && ids.indexOf(t.id) === -1) ids.push(t.id);
        else if (t.children) walkInline(t.children);
      });
    }
    function walkList(list) {
      list.items.forEach(function (it) { walkInline(it.children); if (it.sub) walkList(it.sub); });
    }
    function walk(blocks) {
      blocks.forEach(function (b) {
        if (b.type === 'paragraph') walkInline(b.children);
        else if (b.type === 'quote' || b.type === 'callout') walk(b.children);
        else if (b.type === 'list') walkList(b);
        else if (b.type === 'table') {
          b.head.forEach(walkInline);
          b.rows.forEach(function (r) { r.forEach(walkInline); });
        }
      });
    }
    walk(parse(text));
    return ids;
  }

  function matchEmphasis(s, i, noClose) {
    var ch = s[i];
    var dbl = s[i + 1] === ch;
    var delim = dbl ? ch + ch : ch;
    if (ch === '~' && !dbl) return null;
    var len = delim.length;
    var after = s[i + len];
    if (after === undefined || /\s/.test(after)) return null;
    if (ch === '_' && isAlnum(s[i - 1])) return null;     // snake_case stays text
    if (noClose[delim]) return null;
    var end = lineEnd(s, i);
    var j = i + len;
    while (j < end) {
      var k = s.indexOf(delim, j + (j === i + len ? 1 : 0));
      if (k === -1 || k >= end) break;
      var before = s[k - 1];
      var tail = s[k + len];
      var valid = !/\s/.test(before) && before !== '\\';
      if (valid && !dbl && tail === ch) { j = k + 2; continue; }     // part of ** or __
      if (valid && ch === '_' && isAlnum(tail)) { j = k + 1; continue; }
      if (valid) return { tag: ch === '~' ? 'del' : dbl ? 'strong' : 'em', len: len, close: k };
      j = k + 1;
    }
    noClose[delim] = true;
    return null;
  }

  // ===========================================================================
  // Question cards: pure spec and answer rules (no DOM)
  // ===========================================================================
  //
  // ```lyra-questions
  // {"title": "Ablation setup", "questions": [
  //   {"id": "split", "label": "Which split?", "type": "choice", "options": ["Validation", "Test"],
  //    "allow_other": true, "required": true},
  //   {"id": "metrics", "label": "Metrics", "type": "multi", "options": ["Accuracy", "F1"]},
  //   {"id": "notes", "label": "Anything else?", "placeholder": "Optional"}]}
  // ```
  // An answer is { picks: [option...], other: '', otherOn: false, text: '' } for every type.

  function clipText(v, n) {
    if (typeof v !== 'string') return '';
    return v.replace(/\s+/g, ' ').trim().slice(0, n);
  }

  function optionText(v) {
    if (typeof v === 'number' && isFinite(v)) return String(v);
    return typeof v === 'string' ? clipText(v, 120) : null;
  }

  // Returns a normalized spec, or null when the JSON is malformed (the fence then stays code).
  function parseQuestions(text) {
    var data;
    try { data = JSON.parse(String(text == null ? '' : text)); } catch (_e) { return null; }
    if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
    var list = data.questions;
    if (!Array.isArray(list) || !list.length || list.length > Q_MAX) return null;
    if (data.title != null && typeof data.title !== 'string') return null;
    var seen = Object.create(null);
    var questions = [];
    for (var i = 0; i < list.length; i++) {
      var q = list[i];
      if (!q || typeof q !== 'object' || Array.isArray(q)) return null;
      var label = clipText(q.label, 300);
      if (!label) return null;
      var type = q.type == null ? 'text' : q.type;
      if (Q_TYPES.indexOf(type) === -1) return null;
      var id = typeof q.id === 'string' && /^[A-Za-z0-9_.-]{1,40}$/.test(q.id) ? q.id : 'q' + (i + 1);
      while (seen[id]) id = id + '-' + (i + 1);
      seen[id] = true;
      var options = [];
      if (q.options != null) {
        if (!Array.isArray(q.options) || q.options.length > OPT_MAX) return null;
        for (var j = 0; j < q.options.length; j++) {
          var o = optionText(q.options[j]);
          if (o === null) return null;
          if (o && options.indexOf(o) === -1) options.push(o);
        }
      }
      var allowOther = type !== 'text' && q.allow_other === true;
      if (type !== 'text' && !options.length && !allowOther) return null;
      var dflt = q['default'];
      if (dflt != null && typeof dflt !== 'string' && typeof dflt !== 'number' && !Array.isArray(dflt)) return null;
      questions.push({
        id: id, label: label, type: type, options: type === 'text' ? [] : options, allowOther: allowOther,
        placeholder: clipText(q.placeholder, 120), required: q.required === true,
        'default': Array.isArray(dflt) ? dflt.map(optionText).filter(Boolean) : (dflt == null ? '' : String(dflt)),
      });
    }
    var permitted = data.can_answer;
    if (Array.isArray(permitted) && permitted.length && permitted.every(function (v) {
      return typeof v === 'string' && /^@?[a-z0-9][a-z0-9_-]{0,31}$/i.test(v);
    })) {
      permitted = Array.from(new Set(permitted.map(function (v) { return v.replace(/^@/, '').toLowerCase(); })));
    } else {
      permitted = permitted === 'all' || permitted === 'guests' ? 'guests' : 'owner';
    }
    return { title: clipText(data.title || '', 160), questions: questions, can_answer: permitted };
  }

  function emptyAnswer() { return { picks: [], other: '', otherOn: false, text: '' }; }

  // Defaults: a matching option is picked; anything else goes to "Other" when allowed.
  function initialAnswers(spec) {
    var out = Object.create(null);
    ((spec && spec.questions) || []).forEach(function (q) {
      var a = emptyAnswer();
      var d = q['default'];
      if (q.type === 'text') {
        a.text = typeof d === 'string' ? d.slice(0, 500) : '';
      } else {
        var vals = Array.isArray(d) ? d : (d ? [d] : []);
        vals.forEach(function (raw) {
          var v = clipText(String(raw), 120);
          if (!v) return;
          if (q.options.indexOf(v) !== -1) {
            if ((q.type === 'multi' || (!a.picks.length && !a.otherOn)) && a.picks.indexOf(v) === -1) a.picks.push(v);
          } else if (q.allowOther && !a.otherOn && (q.type === 'multi' || !a.picks.length)) {
            a.otherOn = true;
            a.other = v;
          }
        });
      }
      out[q.id] = a;
    });
    return out;
  }

  // The answer as one line of text ('' when unanswered).
  function answerText(q, ans) {
    var a = ans || emptyAnswer();
    if (q.type === 'text') return clipText(a.text, 500);
    var other = a.otherOn ? clipText(a.other, 200) : '';
    var picks = (a.picks || []).filter(function (p) { return q.options.indexOf(p) !== -1; });
    if (q.type === 'choice') return other || picks[0] || '';
    return q.options.filter(function (o) { return picks.indexOf(o) !== -1; }).concat(other ? [other] : []).join(', ');
  }

  // [{ id, index, message }] for required questions without an answer.
  function validateAnswers(spec, answers) {
    var errors = [];
    ((spec && spec.questions) || []).forEach(function (q, i) {
      if (!q.required || answerText(q, answers && answers[q.id])) return;
      var a = (answers && answers[q.id]) || emptyAnswer();
      var msg = a.otherOn && !clipText(a.other, 200) ? 'Type your answer for "Other" in question ' + (i + 1) + '.'
        : 'Answer question ' + (i + 1) + '.';
      errors.push({ id: q.id, index: i, message: msg });
    });
    return errors;
  }

  function mdLabel(label) { return String(label).replace(/([\\*_`])/g, '\\$1'); }

  // "**Which split?** Test" or "**Metrics:** Accuracy, F1": the label carries its own colon
  // unless it already ends in punctuation.
  function answerLine(q, text) {
    var lab = mdLabel(q.label);
    var head = /[?:.!]$/.test(q.label) ? '**' + lab + '**' : '**' + lab + ':**';
    return '- ' + head + ' ' + (text || '_No answer_');
  }

  function formatAnswers(spec, answers) {
    var title = spec && spec.title ? 'Answers: ' + mdLabel(spec.title) : 'Answers';
    var lines = ['**' + title + '**'];
    ((spec && spec.questions) || []).forEach(function (q) { lines.push(answerLine(q, answerText(q, answers && answers[q.id]))); });
    return lines.join('\n');
  }

  function labelKey(s) {
    return String(s || '').replace(/\\(.)/g, '$1').replace(/:$/, '').replace(/\s+/g, ' ').trim().toLowerCase();
  }

  function replyLines(body) {
    return body.trim().replace(/^@[a-z0-9][a-z0-9_-]{0,31}\s+/i, '').split(/\r?\n/);
  }

  function deferTitleKey(text) {
    return Array.from(text.replace(/\\(.)/gu, '$1').trim().replace(/:+$/, ''), function (letter) {
      return letter === '\u0131' ? letter : letter.toLowerCase().toUpperCase();
    }).join('');
  }

  function deferTitle(spec) {
    return mdLabel(spec.title || Array.from(spec.questions[0].label).slice(0, 160).join(''));
  }

  function readQuestionReply(spec, body) {
    if (!spec || typeof body !== 'string') return null;
    var answers = readAnswers(spec, body);
    if (answers) return { state: 'answered', shown: answers };
    var lines = replyLines(body);
    var heading = /^\*\*Deferred: (.+)\*\*$/.exec(lines.shift());
    var note = lines.join('\n').trim();
    if (!heading || !note) return null;
    var key = deferTitleKey(heading[1]);
    return key && key === deferTitleKey(deferTitle(spec)) ? { state: 'deferred', note: note } : null;
  }

  // Inverse of formatAnswers for a reply already sent: { id: text } or null when nothing matches.
  function readAnswers(spec, body) {
    if (!spec || typeof body !== 'string') return null;
    var lines = replyLines(body);
    var heading = '**' + (spec.title ? 'Answers: ' + mdLabel(spec.title) : 'Answers') + '**';
    if (lines.shift() !== heading) return null;
    if (lines.length !== spec.questions.length) return null;
    var out = Object.create(null);
    for (var i = 0; i < lines.length; i++) {
      var q = spec.questions[i];
      var match = /^\s*-\s+\*\*(.+?)\*\*\s?(.*)$/.exec(lines[i]);
      if (!match || labelKey(match[1]) !== labelKey(q.label)) return null;
      var value = match[2].trim();
      out[q.id] = value === '_No answer_' ? '' : value;
    }
    return out;
  }

  // ===========================================================================
  // Stage 3: DOM construction (no HTML parsing anywhere)
  // ===========================================================================

  function el(doc, tag, cls) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    return n;
  }

  function safeLang(lang) {
    return String(lang || '').toLowerCase().replace(/[^a-z0-9+#.-]/g, '').slice(0, 24);
  }

  function renderKatex(tex, target, displayMode, katex) {
    var k = katex || (typeof root.katex !== 'undefined' ? root.katex : null);
    if (k && typeof k.render === 'function' && tex.length <= MAX_TEX) {
      try {
        k.render(tex, target, {
          displayMode: !!displayMode, throwOnError: false, strict: false, trust: false,
          maxSize: 40, maxExpand: 500,
        });
        return true;
      } catch (_e) {
        while (target.firstChild) target.removeChild(target.firstChild);
      }
    }
    target.textContent = displayMode ? '$$' + tex + '$$' : '$' + tex + '$';
    target.classList.add('md-math-fallback');
    return false;
  }

  function copyText(btn, status, text, doc) {
    var win = doc.defaultView || root;
    var done = function (label) {
      btn.textContent = label;
      status.textContent = label === 'Copied' ? 'Code copied to clipboard' : 'Copy failed';
      win.setTimeout(function () { btn.textContent = 'Copy'; status.textContent = ''; }, 1600);
    };
    try {
      if (win.navigator && win.navigator.clipboard && win.navigator.clipboard.writeText) {
        win.navigator.clipboard.writeText(text).then(function () { done('Copied'); },
          function () { done('Copy failed'); });
        return;
      }
    } catch (_e) { /* fall through */ }
    done('Copy failed');
  }

  // Text runs, with known @handles wrapped in a quiet highlight (only when ctx.mentions is given).
  function appendText(parent, text, ctx) {
    var doc = ctx.doc;
    if (!ctx.mentions || text.indexOf('@') === -1) { parent.appendChild(doc.createTextNode(text)); return; }
    var last = 0;
    var m;
    MENTION_RE.lastIndex = 0;
    while ((m = MENTION_RE.exec(text)) !== null) {
      var handle = m[2].toLowerCase();
      var at = m.index + m[1].length;
      if (ctx.mentions.indexOf(handle) === -1) continue;
      if (at > last) parent.appendChild(doc.createTextNode(text.slice(last, at)));
      var span = el(doc, 'span', 'md-mention');
      span.setAttribute('data-handle', handle);
      span.textContent = '@' + m[2];
      parent.appendChild(span);
      last = at + 1 + m[2].length;
    }
    if (last < text.length) parent.appendChild(doc.createTextNode(text.slice(last)));
  }

  var REF_ARROW = 'M7 17L17 7M9 7h8v8';

  // An understated inline chip: "#123" plus a tiny arrow. The click goes to ctx.onJumpMessage.
  function refChip(tok, ctx) {
    var doc = ctx.doc;
    var btn = el(doc, 'button', 'md-msg-ref');
    btn.setAttribute('type', 'button');
    btn.setAttribute('data-msg-id', String(tok.id));
    btn.setAttribute('aria-label', 'Jump to message ' + tok.v);
    btn.setAttribute('data-tip', 'Jump to message ' + tok.v);
    var id = el(doc, 'span', 'md-msg-ref-id');
    id.textContent = tok.v;
    btn.appendChild(id);
    if (doc.createElementNS) {
      var arrow = svgIcon(doc, REF_ARROW, 10);
      arrow.setAttribute('class', 'md-msg-ref-arrow');
      btn.appendChild(arrow);
    }
    var jump = ctx.onJumpMessage;
    btn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      jump(tok.id, ev);
    });
    return btn;
  }

  // A task reference: the same quiet chip, "Task #12" plus the arrow. The click goes to ctx.onJumpTask.
  function taskChip(tok, ctx) {
    var doc = ctx.doc;
    var btn = el(doc, 'button', 'md-msg-ref md-task-ref');
    btn.setAttribute('type', 'button');
    btn.setAttribute('data-task-id', String(tok.id));
    btn.setAttribute('aria-label', 'Open task #' + tok.id);
    btn.setAttribute('data-tip', 'Open task #' + tok.id);
    var id = el(doc, 'span', 'md-msg-ref-id');
    id.textContent = tok.v;
    btn.appendChild(id);
    if (doc.createElementNS) {
      var arrow = svgIcon(doc, REF_ARROW, 10);
      arrow.setAttribute('class', 'md-msg-ref-arrow');
      btn.appendChild(arrow);
    }
    var open = ctx.onJumpTask;
    btn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      open(tok.id, ev);
    });
    return btn;
  }

  // Headings and question-card labels show references as plain text.
  function withoutRefs(ctx, fn) {
    var was = ctx.noRefs;
    ctx.noRefs = true;
    try { fn(); } finally { ctx.noRefs = was; }
  }

  function renderInlineInto(tokens, parent, ctx) {
    var doc = ctx.doc;
    for (var i = 0; i < tokens.length; i++) {
      var tok = tokens[i];
      var n;
      switch (tok.t) {
        case 'text': appendText(parent, tok.v, ctx); break;
        case 'br': parent.appendChild(doc.createElement('br')); break;
        case 'code':
          n = el(doc, 'code', 'md-code');
          n.textContent = tok.v;
          parent.appendChild(n);
          break;
        case 'math':
          n = el(doc, 'span', 'md-math-inline');
          renderKatex(tok.v, n, false, ctx.katex);
          parent.appendChild(n);
          break;
        case 'color':
          n = el(doc, 'span', 'md-color md-color-' + tok.c);
          renderInlineInto(tok.children, n, ctx);
          parent.appendChild(n);
          break;
        case 'strong': case 'em': case 'del':
          n = doc.createElement(tok.t);
          renderInlineInto(tok.children, n, ctx);
          parent.appendChild(n);
          break;
        case 'ref':
          if (ctx.onJumpMessage && !ctx.noRefs) parent.appendChild(refChip(tok, ctx));
          else appendText(parent, tok.v, ctx);
          break;
        case 'taskref':
          if (ctx.onJumpTask && !ctx.noRefs) parent.appendChild(taskChip(tok, ctx));
          else appendText(parent, tok.v, ctx);
          break;
        case 'link':
          n = el(doc, 'a', 'md-link');
          n.setAttribute('href', tok.href);
          n.setAttribute('target', '_blank');
          n.setAttribute('rel', 'noopener noreferrer');
          n.textContent = tok.v;
          parent.appendChild(n);
          break;
        default: break;
      }
    }
  }

  function renderList(block, ctx) {
    var doc = ctx.doc;
    var list = el(doc, block.ordered ? 'ol' : 'ul', 'md-list');
    if (block.ordered && block.start !== 1) list.setAttribute('start', String(block.start));
    block.items.forEach(function (it) {
      var li = doc.createElement('li');
      if (it.task) {
        li.className = 'md-task' + (it.checked ? ' is-done' : '');
        var box = el(doc, 'span', 'md-task-box');
        box.setAttribute('role', 'img');
        box.setAttribute('aria-label', it.checked ? 'Done' : 'Not done');
        li.appendChild(box);
      }
      var body = el(doc, 'span', 'md-li-body');
      renderInlineInto(it.children, body, ctx);
      li.appendChild(body);
      if (it.sub) li.appendChild(renderList(it.sub, ctx));
      list.appendChild(li);
    });
    return list;
  }

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var CALLOUT_ICON = {
    note: 'M12 21a9 9 0 100-18 9 9 0 000 18zM12 11v5M12 7.6v.4',
    tip: 'M9.5 18h5M10.5 21h3M12 3a6 6 0 00-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0012 3z',
    important: 'M4 4.5h16v11.5H9.5L4 20.5zM12 7.5v4.5M12 14.2v.3',
    warning: 'M12 3.6L2.6 20h18.8zM12 9.6v4.6M12 16.8v.3',
    caution: 'M8.3 3h7.4L21 8.3v7.4L15.7 21H8.3L3 15.7V8.3zM12 7.8v5M12 15.9v.3',
  };

  function svgIcon(doc, d, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', d);
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '2');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    return svg;
  }

  function renderCallout(b, ctx) {
    var doc = ctx.doc;
    var n = el(doc, 'div', 'md-callout md-callout-' + b.kind);
    n.setAttribute('role', 'note');
    var t = el(doc, 'p', 'md-callout-title');
    if (doc.createElementNS) t.appendChild(svgIcon(doc, CALLOUT_ICON[b.kind], 15));
    t.appendChild(doc.createTextNode(CALLOUT_LABEL[b.kind]));
    n.appendChild(t);
    renderBlocksInto(b.children, n, ctx);
    return n;
  }

  // --- question card -----------------------------------------------------------
  //
  // ctx.questions(spec, index) returns the card's configuration, or null for a static preview:
  //   { state: 'active' | 'submitted' | 'answered' | 'readonly',
  //     answers,            // mutable answer state kept by the caller across re-renders
  //     shown,              // { id: text } shown in the read-only states
  //     busy, error,        // a submission in flight, or the last one's error
  //     onChange(answers), onSubmit(answers, markdownSummary) -> Promise }
  // Focusable parts carry data-focus keys so a caller can restore focus after a re-render.

  var qSeq = 0;

  function renderQuestions(b, ctx) {
    var doc = ctx.doc;
    var spec = b.spec;
    var index = ctx.qIndex++;
    var cfg = (ctx.questions && ctx.questions(spec, index)) || null;
    var state = cfg && cfg.state ? cfg.state : 'readonly';
    var active = state === 'active';
    var answers = (cfg && cfg.answers) || initialAnswers(spec);
    var shown = cfg && cfg.shown ? cfg.shown : null;
    var seq = ++qSeq;
    var card = el(doc, 'section', 'md-q is-' + state);
    card.setAttribute('data-q-index', String(index));
    card.setAttribute('tabindex', '-1');
    card.setAttribute('aria-labelledby', 'mdq-' + seq + '-title');
    var head = el(doc, 'div', 'md-q-head');
    var title = el(doc, 'span', 'md-q-title');
    title.id = 'mdq-' + seq + '-title';
    title.textContent = spec.title || 'Questions';
    var count = spec.questions.length;
    var meta = el(doc, 'span', state === 'deferred' ? 'md-q-state is-deferred'
      : state === 'submitted' || state === 'answered' ? 'md-q-state' : 'md-q-meta');
    meta.textContent = state === 'submitted' ? 'Submitted' : state === 'answered' ? (cfg.stateLabel || 'Answered')
      : state === 'deferred' ? 'Deferred' : count + (count === 1 ? ' question' : ' questions');
    head.appendChild(title);
    head.appendChild(meta);
    card.appendChild(head);
    if (state === 'deferred') {
      var banner = el(doc, 'div', 'md-q-defer-note');
      var prefix = el(doc, 'strong');
      prefix.textContent = 'Note:';
      banner.appendChild(prefix);
      banner.appendChild(doc.createTextNode(' ' + cfg.deferNote));
      card.appendChild(banner);
    }

    var list = el(doc, 'ol', 'md-q-list');
    var rows = [];
    var err = el(doc, 'p', 'md-q-error');
    var submit = null;

    function changed(row) {
      if (row && row.classList.contains('is-invalid')) {
        row.classList.remove('is-invalid');
        if (!list.querySelector('.is-invalid')) err.textContent = '';
      }
      if (cfg && cfg.onChange) cfg.onChange(answers);
    }

    function firstControl(row) {
      return row.querySelector('.md-q-opt[tabindex="0"], .md-q-opt, .md-q-input');
    }

    function focusNext(qi) {
      var next = rows[qi + 1];
      var target = next ? firstControl(next.row) : submit;
      if (target) target.focus();
    }

    spec.questions.forEach(function (q, qi) {
      var row = el(doc, 'li', 'md-q-row');
      row.setAttribute('data-qid', q.id);
      var num = el(doc, 'span', 'md-q-num');
      num.setAttribute('aria-hidden', 'true');
      num.textContent = String(qi + 1);
      var main = el(doc, 'div', 'md-q-main');
      var labelId = 'mdq-' + seq + '-' + qi;
      var lab = el(doc, 'div', 'md-q-label');
      lab.id = labelId;
      withoutRefs(ctx, function () { renderInlineInto(parseInline(q.label), lab, ctx); });
      if (q.required) {
        var req = el(doc, 'span', 'md-q-req');
        req.textContent = 'Required';
        lab.appendChild(doc.createTextNode(' '));
        lab.appendChild(req);
      }
      main.appendChild(lab);
      row.appendChild(num);
      row.appendChild(main);
      list.appendChild(row);
      rows.push({ q: q, row: row });

      if (!active) {
        var text = shown && Object.prototype.hasOwnProperty.call(shown, q.id) ? shown[q.id]
          : state === 'submitted' ? answerText(q, answers[q.id]) : null;
        if (text != null) {
          var ans = el(doc, 'div', 'md-q-answer' + (text ? '' : ' is-empty'));
          ans.textContent = text || 'No answer';
          main.appendChild(ans);
        } else if (q.type !== 'text') {
          var chips = el(doc, 'div', 'md-q-opts is-static');
          q.options.concat(q.allowOther ? ['Other'] : []).forEach(function (o) {
            var c = el(doc, 'span', 'md-q-chip');
            if (cfg && cfg.inert) c.setAttribute('aria-disabled', 'true');
            c.textContent = o;
            chips.appendChild(c);
          });
          main.appendChild(chips);
        } else if (!(cfg && cfg.inert)) {
          var hint = el(doc, 'div', 'md-q-answer is-empty');
          hint.textContent = 'Free text';
          main.appendChild(hint);
        }
        return;
      }

      var a = answers[q.id] || (answers[q.id] = emptyAnswer());
      if (q.type === 'text') {
        var input = el(doc, 'input', 'md-q-input');
        input.setAttribute('type', 'text');
        input.setAttribute('aria-labelledby', labelId);
        input.setAttribute('maxlength', '500');
        input.setAttribute('autocomplete', 'off');
        input.setAttribute('data-focus', q.id + ':text');
        if (q.placeholder) input.setAttribute('placeholder', q.placeholder);
        if (q.required) input.setAttribute('aria-required', 'true');
        input.value = a.text;
        input.addEventListener('input', function () { a.text = input.value; changed(row); });
        input.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); focusNext(qi); }
        });
        main.appendChild(input);
        return;
      }

      var single = q.type === 'choice';
      var group = el(doc, 'div', 'md-q-opts');
      group.setAttribute('role', single ? 'radiogroup' : 'group');
      group.setAttribute('aria-labelledby', labelId);
      if (q.required && single) group.setAttribute('aria-required', 'true');
      var buttons = [];
      var makeOpt = function (label, key) {
        var btn = el(doc, 'button', 'md-q-opt');
        btn.setAttribute('type', 'button');
        btn.setAttribute('role', single ? 'radio' : 'checkbox');
        btn.setAttribute('data-focus', q.id + ':' + key);
        btn.textContent = label;
        group.appendChild(btn);
        buttons.push(btn);
        return btn;
      };
      var otherBtn = null;
      var otherInput = null;
      q.options.forEach(function (opt, oi) {
        var btn = makeOpt(opt, 'o' + oi);
        btn.setAttribute('data-value', opt);
        btn.addEventListener('click', function () {
          if (single) { a.picks = [opt]; a.otherOn = false; }
          else if (a.picks.indexOf(opt) === -1) a.picks.push(opt);
          else a.picks.splice(a.picks.indexOf(opt), 1);
          paint();
          changed(row);
        });
      });
      if (q.allowOther) {
        otherBtn = makeOpt('Other', 'other');
        otherBtn.classList.add('is-other');
        otherInput = el(doc, 'input', 'md-q-input md-q-other');
        otherInput.setAttribute('type', 'text');
        otherInput.setAttribute('maxlength', '200');
        otherInput.setAttribute('autocomplete', 'off');
        otherInput.setAttribute('aria-label', 'Other answer for question ' + (qi + 1));
        otherInput.setAttribute('placeholder', q.placeholder || 'Type your answer');
        otherInput.setAttribute('data-focus', q.id + ':other-text');
        otherInput.value = a.other;
        otherBtn.addEventListener('click', function () {
          if (single) { a.otherOn = true; a.picks = []; } else a.otherOn = !a.otherOn;
          paint();
          changed(row);
          if (a.otherOn) otherInput.focus();
        });
        otherInput.addEventListener('input', function () { a.other = otherInput.value; changed(row); });
        otherInput.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); focusNext(qi); }
        });
      }
      // Radio groups: arrows move and select (one tab stop); checkbox groups: arrows only move.
      group.addEventListener('keydown', function (ev) {
        var keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
        if (!keys[ev.key]) return;
        var at = buttons.indexOf(doc.activeElement);
        if (at === -1) return;
        ev.preventDefault();
        var next = buttons[(at + keys[ev.key] + buttons.length) % buttons.length];
        next.focus();
        if (single) next.click();
      });
      function paint() {
        buttons.forEach(function (btn) {
          var on = btn === otherBtn ? a.otherOn : a.picks.indexOf(btn.getAttribute('data-value')) !== -1;
          btn.setAttribute('aria-checked', String(on));
        });
        if (single) {
          var current = buttons.filter(function (btn) { return btn.getAttribute('aria-checked') === 'true'; })[0] || buttons[0];
          buttons.forEach(function (btn) { btn.tabIndex = btn === current ? 0 : -1; });
        }
        if (otherInput) otherInput.hidden = !a.otherOn;
      }
      paint();
      main.appendChild(group);
      if (otherInput) main.appendChild(otherInput);
    });
    card.appendChild(list);

    var foot = el(doc, 'div', 'md-q-foot');
    if (cfg && cfg.note) {
      var note = el(doc, 'span', 'md-q-permission');
      note.textContent = cfg.note;
      foot.appendChild(note);
    }
    if (active) {
      err.setAttribute('role', 'alert');
      submit = el(doc, 'button', 'md-q-submit');
      submit.setAttribute('type', 'button');
      submit.setAttribute('data-focus', 'submit');
      var busy = cfg.busy;
      var deferRow = el(doc, 'div', 'md-q-defer');
      var deferInput = el(doc, 'input', 'md-q-input md-q-defer-input');
      deferInput.type = 'text';
      deferInput.placeholder = "What's missing or wrong?";
      deferInput.setAttribute('aria-label', 'Reason to defer');
      deferInput.setAttribute('maxlength', '500');
      deferInput.setAttribute('data-focus', 'defer:text');
      deferInput.value = cfg.draft || '';
      var deferButton = el(doc, 'button', 'md-q-defer-btn');
      deferButton.type = 'button';
      deferButton.setAttribute('data-focus', 'defer:submit');
      function syncActions() {
        submit.textContent = busy && busy !== 'defer' ? 'Submitting…' : 'Submit answers';
        submit.disabled = !!busy || !cfg.onSubmit;
        deferButton.textContent = busy === 'defer' ? 'Deferring...' : 'Defer';
        deferButton.disabled = !!busy || !cfg.onDefer || !deferInput.value.trim();
        deferInput.readOnly = !!busy;
        if (busy) card.setAttribute('aria-busy', 'true');
        else card.removeAttribute('aria-busy');
      }
      function send(action, callback) {
        if (busy) return;
        busy = action;
        err.textContent = '';
        syncActions();
        Promise.resolve().then(callback).catch(function (e) {
          busy = false;
          syncActions();
          err.textContent = 'Not sent: ' + ((e && e.message) || 'network error')
            + (action === 'defer' ? '. Your note is kept.' : '. Your answers are kept.');
        });
      }
      function defer() {
        if (deferButton.disabled) return;
        var summary = '**Deferred: ' + deferTitle(spec) + '**\n' + deferInput.value.trim();
        send('defer', function () { return cfg.onDefer(summary); });
      }
      deferInput.addEventListener('input', function () {
        if (cfg.onDraft) cfg.onDraft(deferInput.value);
        syncActions();
      });
      deferInput.addEventListener('keydown', function (event) {
        if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        event.stopPropagation();
        defer();
      });
      deferButton.addEventListener('click', defer);
      deferRow.appendChild(deferInput);
      deferRow.appendChild(deferButton);
      syncActions();
      if (cfg && cfg.error) err.textContent = cfg.error;
      submit.addEventListener('click', function () {
        var errors = validateAnswers(spec, answers);
        rows.forEach(function (r) {
          r.row.classList.toggle('is-invalid', errors.some(function (e) { return e.id === r.q.id; }));
        });
        if (errors.length) {
          err.textContent = errors.map(function (e) { return e.message; }).join(' ');
          var bad = rows[errors[0].index];
          var target = bad && firstControl(bad.row);
          if (target) target.focus();
          return;
        }
        send('answer', function () { return cfg.onSubmit(answers, formatAnswers(spec, answers)); });
      });
      foot.appendChild(err);
      foot.appendChild(submit);
    }
    if (active || (cfg && cfg.note)) card.appendChild(foot);
    if (active) card.appendChild(deferRow);
    return card;
  }

  function renderBlocksInto(blocks, parent, ctx) {
    var doc = ctx.doc;
    blocks.forEach(function (b) {
      var n;
      switch (b.type) {
        case 'callout':
          n = renderCallout(b, ctx);
          break;
        case 'questions':
          n = renderQuestions(b, ctx);
          break;
        case 'paragraph':
          n = el(doc, 'p', 'md-p');
          renderInlineInto(b.children, n, ctx);
          break;
        case 'heading':
          n = el(doc, 'h' + (b.level + 2), 'md-h md-h' + b.level);
          withoutRefs(ctx, function () { renderInlineInto(b.children, n, ctx); });
          break;
        case 'hr':
          n = el(doc, 'hr', 'md-hr');
          break;
        case 'quote':
          n = el(doc, 'blockquote', 'md-quote');
          renderBlocksInto(b.children, n, ctx);
          break;
        case 'list':
          n = renderList(b, ctx);
          break;
        case 'math':
          n = el(doc, 'div', 'md-math-block');
          renderKatex(b.tex, n, true, ctx.katex);
          break;
        case 'code': {
          n = el(doc, 'div', 'md-code-wrap');
          var head = el(doc, 'div', 'md-code-head');
          var lang = safeLang(b.lang);
          var tag = el(doc, 'span', 'md-code-lang');
          tag.textContent = lang || 'text';
          var btn = el(doc, 'button', 'md-code-copy');
          btn.setAttribute('type', 'button');
          btn.setAttribute('aria-label', 'Copy code' + (lang ? ' (' + lang + ')' : ''));
          btn.textContent = 'Copy';
          var text = b.text;
          var status = el(doc, 'span', 'md-sr');
          status.setAttribute('aria-live', 'polite');
          btn.addEventListener('click', function () { copyText(btn, status, text, doc); });
          head.appendChild(tag);
          head.appendChild(btn);
          head.appendChild(status);
          var pre = el(doc, 'pre', 'md-pre');
          var code = doc.createElement('code');
          if (lang) code.className = 'language-' + lang;
          code.textContent = text;
          pre.appendChild(code);
          n.appendChild(head);
          n.appendChild(pre);
          break;
        }
        case 'table': {
          n = el(doc, 'div', 'md-table-wrap');
          n.setAttribute('role', 'region');
          n.setAttribute('aria-label', 'Table');
          n.setAttribute('tabindex', '0');
          var table = el(doc, 'table', 'md-table');
          var thead = doc.createElement('thead');
          var hr = doc.createElement('tr');
          b.head.forEach(function (cell, ci) {
            var th = doc.createElement('th');
            th.setAttribute('scope', 'col');
            if (b.align[ci]) th.className = 'ta-' + b.align[ci][0];
            renderInlineInto(cell, th, ctx);
            hr.appendChild(th);
          });
          thead.appendChild(hr);
          table.appendChild(thead);
          var tbody = doc.createElement('tbody');
          b.rows.forEach(function (row) {
            var tr = doc.createElement('tr');
            row.forEach(function (cell, ci) {
              var td = doc.createElement('td');
              if (b.align[ci]) td.className = 'ta-' + b.align[ci][0];
              renderInlineInto(cell, td, ctx);
              tr.appendChild(td);
            });
            tbody.appendChild(tr);
          });
          table.appendChild(tbody);
          n.appendChild(table);
          break;
        }
        default: return;
      }
      parent.appendChild(n);
    });
  }

  function context(opts) {
    var o = opts || {};
    var doc = o.document || root.document;
    if (!doc) throw new Error('LyraMarkdown.render needs a document');
    return {
      doc: doc, katex: o.katex || null, qIndex: 0,
      questions: typeof o.questions === 'function' ? o.questions : null,
      mentions: Array.isArray(o.mentions) ? o.mentions.map(function (x) { return String(x).toLowerCase(); }) : null,
      onJumpMessage: typeof o.onJumpMessage === 'function' ? o.onJumpMessage : null,
      onJumpTask: typeof o.onJumpTask === 'function' ? o.onJumpTask : null, noRefs: false,
    };
  }

  function render(text, opts) {
    var ctx = context(opts);
    var frag = ctx.doc.createDocumentFragment();
    renderBlocksInto(parse(text), frag, ctx);
    return frag;
  }

  function renderInline(text, opts) {
    var ctx = context(opts);
    var frag = ctx.doc.createDocumentFragment();
    renderInlineInto(parseInline(text), frag, ctx);
    return frag;
  }

  function renderInto(target, text, opts) {
    while (target.firstChild) target.removeChild(target.firstChild);
    target.appendChild(render(text, Object.assign({ document: target.ownerDocument }, opts || {})));
    return target;
  }

  root.LyraMarkdown = {
    version: '2.2.0',
    COLORS: COLORS.slice(),
    CALLOUTS: CALLOUTS.slice(),
    QUESTIONS_LANG: QUESTIONS_LANG,
    parse: parse,
    parseInline: parseInline,
    messageRefs: messageRefs,
    render: render,
    renderInline: renderInline,
    renderInto: renderInto,
    renderKatex: renderKatex,
    parseQuestions: parseQuestions,
    initialAnswers: initialAnswers,
    answerText: answerText,
    validateAnswers: validateAnswers,
    formatAnswers: formatAnswers,
    readAnswers: readAnswers,
    readQuestionReply: readQuestionReply,
  };
})(typeof window !== 'undefined' ? window : globalThis);
