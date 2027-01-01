// DOM-safe Markdown subset (zero deps). parse(text) -> AST; render(text) -> DocumentFragment.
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
  var MENTION_RE = /(^|[^A-Za-z0-9_.-])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})/g;
  // Message references: "#<id>" (1-6 digits).
  var MSG_REF_RE = /^#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/;
  var MSG_REF_BEFORE = /[A-Za-z0-9_\/&#]/;
  // Task references: "Task #12" / CJK head plus contiguous runs.
  var TASK_REF_RE = /^tasks?[^\S\r\n\v\f\u2028\u2029]+#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/i;
  var TASK_REF_ZH_RE = /^\u4efb\u52a1[^\S\r\n\v\f\u2028\u2029]*#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/;
  var PROJECT_REF_RE = /^projects?[^\S\r\n\v\f\u2028\u2029]+#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/i;
  var PROJECT_REF_ZH_RE = /^\u9879\u76ee[^\S\r\n\v\f\u2028\u2029]*#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/;
  var CONV_GUARD_RE = /^(?:conv(?:ersation)?s?|chats?)[^\S\r\n\v\f\u2028\u2029]+#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/i;
  var CONV_GUARD_ZH_RE = /^\u4f1a\u8bdd[^\S\r\n\v\f\u2028\u2029]*#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/;
  var ATT_REF_RE = /^\[Attachment #([1-9][0-9]{0,8})(?:: ([^\]\r\n]+))?\]/;
  var TASK_REF_BEFORE = /[A-Za-z0-9_.@-]/;
  var TASK_RUN_CONT_RE = /^([^\S\r\n\v\f\u2028\u2029]*(?:[,\u3001][^\S\r\n\v\f\u2028\u2029]*(?:(?:and|or)[^\S\r\n\v\f\u2028\u2029]+|[\u548c\u4e0e\u6216\u53ca][^\S\r\n\v\f\u2028\u2029]*)|[/,\u3001&+\u2013\-~][^\S\r\n\v\f\u2028\u2029]*)|[^\S\r\n\v\f\u2028\u2029]+(?:and|or)[^\S\r\n\v\f\u2028\u2029]+|[^\S\r\n\v\f\u2028\u2029]*[\u548c\u4e0e\u6216\u53ca][^\S\r\n\v\f\u2028\u2029]*)(#([1-9][0-9]{0,5})(?![0-9A-Za-z_]))/i;

  // ===========================================================================
  // Stage 1: blocks
  // ===========================================================================

  var FENCE_RE = /^ {0,3}(`{3,}(?!`)|~{3,}(?!~))(?=[^`]*$)\s*([^\s`]*)/;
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

  function closingFence(mark) {
    return new RegExp('^ {0,3}' + mark[0] + '{' + mark.length + ',}\\s*$');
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
        var closeRe = closingFence(fence);
        var body = [];
        i += 1;
        while (i < lines.length && !closeRe.test(lines[i])) { body.push(lines[i]); i += 1; }
        i += 1;
        var lang = (m[2] || '').slice(0, 32);
        var code = body.join('\n');
        if (/^lyra-questions?$/i.test(lang)) {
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
          while (i < lines.length && lines[i].trim() && lines[i].indexOf('|') !== -1 &&
                 !QUOTE_RE.test(lines[i]) && !FENCE_RE.test(lines[i])) {
            rows.push(padRow(splitRow(lines[i]), head.length));
            i += 1;
          }
          out.push({
            type: 'table', align: align,
            head: head.map(parseTableCell),
            rows: rows.map(function (r) { return r.map(parseTableCell); }),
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
  // Stage 2: inline tokens (soft breaks may occur inside code spans).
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
    var j = from;
    while (j < s.length) {
      var k = s.indexOf('`', j);
      if (k === -1) return -1;
      var n = countRun(s, k, '`');
      if (n === run) return k;
      j = k + n;
    }
    return -1;
  }

  function maskInlineCode(s) {
    if (s.indexOf('`') === -1) return s;
    var tokens = /\\[\\`\[]|`+|\[/g, parts = [], from = 0, missing = new Set(), m;
    while ((m = tokens.exec(s)) !== null) {
      if (m[0] === '[') {
        var link = LINK_RE.exec(s.slice(m.index));
        if (link) tokens.lastIndex = m.index + link[0].length;
        continue;
      }
      if (m[0][0] !== '`' || missing.has(m[0].length)) continue;
      var end = findBacktickClose(s, tokens.lastIndex, m[0].length);
      if (end === -1) { missing.add(m[0].length); continue; }
      parts.push(s.slice(from, m.index));
      from = tokens.lastIndex = end + m[0].length;
      parts.push(s.slice(m.index, from).replace(/[^\n]/g, ':'));
    }
    return parts.length ? parts.join('') + s.slice(from) : s;
  }

  // Matches messaging._extract_mentions boundaries for composer routing preview.
  function mentionProse(text) {
    var parts = [], paragraph = [], close = null, itemIndent = null, table = false;
    function flush() {
      if (!paragraph.length) return;
      parts.push(maskInlineCode(paragraph.join('\n')));
      paragraph = [];
    }
    var lines = String(text || '').split(/\r\n?|\n/), mathEnd = -1;
    var lastMathClose = lines.length - 1;
    while (lastMathClose >= 0 && !lines[lastMathClose].trimEnd().endsWith('$$')) lastMathClose--;
    lines.forEach(function (line, index) {
      var afterMath = index === mathEnd;
      if (afterMath) { close = null; itemIndent = null; table = false; }
      if (close) { if (close.test(line)) close = null; return; }
      var fence = FENCE_RE.exec(line), quote = QUOTE_RE.test(line);
      var heading = HEADING_RE.test(line), item = ITEM_RE.exec(line);
      var endsItem = itemIndent !== null && line.length - line.trimStart().length <= itemIndent;
      var separator = !line.trim() || HR_RE.test(line);
      var math = index >= mathEnd && index <= lastMathClose && matchDisplayMath(lines, index);
      if (math) mathEnd = math.next;
      table = line.includes('|') && !fence && !quote && (table || startsTable(lines, index));
      if (afterMath || math || separator || fence || quote || heading || item || endsItem || table) {
        flush();
        itemIndent = item ? item[1].length : null;
      }
      if (fence) close = closingFence(fence[1]);
      else if (!quote && !separator) {
        paragraph.push(line);
        if (heading || table) flush();
      }
    });
    flush();
    return parts.join('\n');
  }

  // Currency-safe inline math close lookup.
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
  var FILE_HEAD_RE = /^\[[^\]\n]{1,500}\]\(file:\/\//i;
  var URL_RE = /^https?:\/\/[^\s<>"'`]+/;

  function decodeFilePart(s) {
    try { return decodeURIComponent(s); } catch (_e) {
      return s.replace(/(?:%[0-9a-f]{2})+/gi, function (m) {
        try { return decodeURIComponent(m); } catch (_x) { return m; }
      });
    }
  }

  function matchFileLink(src) {
    var head = FILE_HEAD_RE.exec(src);
    if (!head) return null;
    var start = head[0].length, j = start, end = Math.min(src.length, start + 2048), depth = 1;
    while (j < end && depth > 0) {
      var c = src.charCodeAt(j);
      if (c === 40) depth++;
      else if (c === 41) depth--;
      else if (c < 32 || c === 34 || c === 96 || c === 127) return null;
      j++;
    }
    if (depth !== 0) return null;
    var rest = src.slice(start, j - 1);
    var hash = rest.indexOf('#');
    var frag = hash < 0 ? '' : rest.slice(hash + 1);
    if (hash >= 0) rest = rest.slice(0, hash);
    var query = rest.indexOf('?');
    if (query >= 0) rest = rest.slice(0, query);
    var hasLocalhost = /^localhost\//i.test(rest);
    var local = rest[0] === '/' || hasLocalhost;
    if (hasLocalhost) rest = rest.slice(9);
    if (!local && !/[\\/]/.test(rest)) return null;
    var path = decodeFilePart(rest).replace(/[\x00-\x1f\x7f]/g, '');
    if (local) path = path.replace(/^\/(?=[A-Za-z]:[\\/])/, '');
    else if (!/^[A-Za-z]:[\\/]/.test(path)) path = '//' + path;
    var base = path.replace(/[\\/]+$/, '').split(/[\\/]/).pop();
    if (!base || /^[A-Za-z]:$/.test(base)) return null;
    var line = /^L\d+(?:C\d+)?(?:-L?\d+(?:C\d+)?)?$/i.test(frag) ? frag.toUpperCase() : '';
    return {
      len: j,
      tok: { t: 'file', path: path, short: line ? base + ':' + line : base, full: line ? path + ':' + line : path },
    };
  }

  function isAlnum(ch) {
    return !!ch && /[A-Za-z0-9]/.test(ch);
  }

  function trimUrl(url) {
    var u = url;
    while (/[.,;:!?'"*_~]$/.test(u)) u = u.slice(0, -1);
    while (u[u.length - 1] === ')' && (u.split('(').length - 1) < (u.split(')').length - 1)) u = u.slice(0, -1);
    return u;
  }

  // Find scheme:// runs; only HTTP(S) becomes a link.
  function nextSchemeUrl(text, from) {
    var colon = text.indexOf('://', from);
    while (colon !== -1) {
      var start = colon;
      while (start > from && /[a-z0-9+.-]/i.test(text[start - 1])) start--;
      while (start < colon && !/[a-z]/i.test(text[start])) start++;
      if (start < colon) {
        var end = colon + 3;
        while (end < text.length && !/[\s<>"'`]/.test(text[end])) end++;
        return { start: start, end: end };
      }
      colon = text.indexOf('://', colon + 3);
    }
    return null;
  }

  function parseInline(text, depth) {
    return inline(String(text == null ? '' : text), depth || 0, 0);
  }

  var CELL_TAG_RE = /<\/?[A-Za-z][A-Za-z0-9-]*(?=[\t />])(?:[^<>"']|"[^"]*"|'[^']*')*>/y;
  var CELL_BREAK_RE = /^<br(?: ?\/)?>$/i;

  function parseTableCell(text) {
    return inline(text, 0, 0, true);
  }

  // colorDepth counts nested colour spans; depth counts emphasis nesting.
  function inline(s, colorDepth, depth, tableCell) {
    var out = [];
    var buf = '';
    var noClose = {};           // delimiter -> true once no closer exists later on this line
    var lineStart = 0;
    function flush() { if (buf) { out.push({ t: 'text', v: buf }); buf = ''; } }
    function push(tok) { flush(); out.push(tok); }

    var literalUrl = nextSchemeUrl(s, 0);
    var prose = maskInlineCode(s);
    var i = 0;
    while (i < s.length) {
      var ch = s[i];

      if (ch === '\n') { push({ t: 'br' }); i += 1; noClose = {}; lineStart = i; continue; }

      if (ch === '\\' && i + 1 < s.length &&
          (ESCAPABLE.indexOf(s[i + 1]) !== -1 || (tableCell && s[i + 1] === '<'))) {
        buf += s[i + 1];
        i += 2;
        continue;
      }

      // i. Inline code: literal, so math and colour tokens inside it are not evaluated.
      if (ch === '`') {
        var run = countRun(s, i, '`');
        var close = noClose['`' + run] ? -1 : findBacktickClose(s, i + run, run);
        if (close === -1) { noClose['`' + run] = true; buf += s.slice(i, i + run); i += run; continue; }
        var code = s.slice(i + run, close).replace(/\n/g, ' ');
        if (code.length > 2 && code[0] === ' ' && code[code.length - 1] === ' ' && code.trim()) {
          code = code.slice(1, -1);
        }
        push({ t: 'code', v: code });
        i = close + run;
        continue;
      }

      if (tableCell && ch === '<') {
        CELL_TAG_RE.lastIndex = i;
        var cellTag = CELL_TAG_RE.exec(s);
        if (cellTag) {
          if (CELL_BREAK_RE.test(cellTag[0])) push({ t: 'br' });
          else buf += cellTag[0]; // Keep a tag and its quoted attributes literal.
          i += cellTag[0].length;
          continue;
        }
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
        var cm = COLOR_RE.exec(prose.slice(i, lineEnd(s, i)));
        if (cm) {
          var original = s.slice(i, i + cm[0].length);
          var colored = original.slice(cm[1].length + 3, -2);
          if (COLORS.indexOf(cm[1]) !== -1) {
            push({
              t: 'color', c: cm[1],
              children: colorDepth < MAX_NEST ? inline(colored, colorDepth + 1, depth, tableCell) : [{ t: 'text', v: colored }],
            });
          } else {
            buf += original;
          }
          i += cm[0].length;
          continue;
        }
      }

      // iv. Bold, strikethrough, italic.
      if ((ch === '*' || ch === '_' || ch === '~') && depth < MAX_INLINE_DEPTH) {
        var em = matchEmphasis(prose, i, noClose);
        if (em) {
          push({ t: em.tag, children: inline(s.slice(i + em.len, em.close), colorDepth, depth + 1, tableCell) });
          i = em.close + em.len;
          continue;
        }
      }

      if (ch === '[') {
        var line = s.slice(i, lineEnd(s, i));
        var lm = LINK_RE.exec(line);
        if (lm) { push({ t: 'link', href: lm[2], v: lm[1] }); i += lm[0].length; continue; }
        var fm = matchFileLink(line);
        if (fm) { push(fm.tok); i += fm.len; continue; }
        var am = ATT_REF_RE.exec(line);
        if (am) {
          push({ t: 'attref', id: Number(am[1]), name: (am[2] || '').trim(), v: am[0] });
          i += am[0].length;
          continue;
        }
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

      if (literalUrl && i > literalUrl.start) literalUrl = nextSchemeUrl(s, i);
      if (literalUrl && i === literalUrl.start) {
        buf += s.slice(i, literalUrl.end);
        i = literalUrl.end;
        continue;
      }

      // vi. Task references: "Task #12", "Tasks #12", CJK task head, plus contiguous list/range runs.
      var rt = null;
      var runEnd = 0;
      if ((ch === 'T' || ch === 't') && !(i > 0 && TASK_REF_BEFORE.test(s[i - 1]))) {
        runEnd = lineEnd(s, i);
        rt = TASK_REF_RE.exec(s.slice(i, runEnd));
      } else if (ch === '\u4efb' && s[i + 1] === '\u52a1') {
        runEnd = lineEnd(s, i);
        rt = TASK_REF_ZH_RE.exec(s.slice(i, runEnd));
      }
      if (rt) {
        push({ t: 'taskref', id: Number(rt[1]), v: rt[0] });
        i += rt[0].length;
        while (i < runEnd) {
          var rc = TASK_RUN_CONT_RE.exec(s.slice(i, runEnd));
          if (!rc) break;
          buf += rc[1];
          push({ t: 'taskref', id: Number(rc[3]), v: rc[2] });
          i += rc[0].length;
        }
        continue;
      }

      // vi-b. Project references: "Project #1", "Projects #1, #2", CJK project head, plus contiguous runs.
      var rp = null;
      if ((ch === 'P' || ch === 'p') && !(i > 0 && TASK_REF_BEFORE.test(s[i - 1]))) {
        runEnd = lineEnd(s, i);
        rp = PROJECT_REF_RE.exec(s.slice(i, runEnd));
      } else if (ch === '\u9879' && s[i + 1] === '\u76ee') {
        runEnd = lineEnd(s, i);
        rp = PROJECT_REF_ZH_RE.exec(s.slice(i, runEnd));
      }
      if (rp) {
        push({ t: 'projectref', id: Number(rp[1]), v: rp[0] });
        i += rp[0].length;
        while (i < runEnd) {
          var rpc = TASK_RUN_CONT_RE.exec(s.slice(i, runEnd));
          if (!rpc) break;
          buf += rpc[1];
          push({ t: 'projectref', id: Number(rpc[3]), v: rpc[2] });
          i += rpc[0].length;
        }
        continue;
      }

      var rcg = null;
      if ((ch === 'C' || ch === 'c') && !(i > 0 && TASK_REF_BEFORE.test(s[i - 1]))) {
        runEnd = lineEnd(s, i);
        rcg = CONV_GUARD_RE.exec(s.slice(i, runEnd));
      } else if (ch === '\u4f1a' && s[i + 1] === '\u8bdd') {
        runEnd = lineEnd(s, i);
        rcg = CONV_GUARD_ZH_RE.exec(s.slice(i, runEnd));
      }
      if (rcg) {
        push({ t: 'convref', id: Number(rcg[1]), v: rcg[0] });
        i += rcg[0].length;
        while (i < runEnd) {
          var rcgc = TASK_RUN_CONT_RE.exec(s.slice(i, runEnd));
          if (!rcgc) break;
          buf += rcgc[1];
          push({ t: 'convref', id: Number(rcgc[3]), v: rcgc[2] });
          i += rcgc[0].length;
        }
        continue;
      }

      if (ch === 'M' && !(i > 0 && TASK_REF_BEFORE.test(s[i - 1]))) {
        var mem = /^M([1-9][0-9]{0,15})(?![A-Za-z0-9_])/.exec(s.slice(i, i + 18));
        if (mem && Number.isSafeInteger(Number(mem[1]))) {
          push({ t: 'memoryref', id: Number(mem[1]), v: mem[0] }); i += mem[0].length; continue;
        }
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

  // Question cards: pure spec and answer rules.

  function normalizedText(v) {
    return typeof v === 'string' ? v.replace(/\s+/g, ' ').trim() : '';
  }

  function clipText(v, n) {
    return normalizedText(v).slice(0, n);
  }

  function optionText(v) {
    if (typeof v === 'number' && isFinite(v)) return String(v);
    return typeof v === 'string' ? Array.from(normalizedText(v)).slice(0, 300).join('') : null;
  }

  function limitOtherAnswer(text) {
    return text.length <= 200 ? text : Array.from(text).slice(0, 200).join('');
  }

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

  var NOTE_KEY = '$note';
  var NOTE_LABEL = 'Additional notes';
  var NOTE_LABELS = Object.create(null);
  ['note', 'notes', 'remark', 'remarks', 'additional note', 'additional notes',
   'additional remark', 'additional remarks', 'additional notes or preferences',
   'any notes', 'anything else', 'anything to add', 'other comments',
   '\u5907\u6ce8', '\u8865\u5145', '\u8865\u5145\u8bf4\u660e', '\u5176\u4ed6\u8865\u5145',
   '\u8865\u5145\u610f\u89c1', '\u5176\u4ed6\u610f\u89c1', '\u9644\u6ce8'
  ].forEach(function (k) { NOTE_LABELS[k] = true; });

  function hasNotesQuestion(spec) {
    var qs = spec && spec.questions;
    if (!qs || !qs.length) return false;
    var q = qs[qs.length - 1];
    if (q.type !== 'text' || q.required) return false;
    var s = String(q.label || '').normalize('NFKC')
      .replace(/^\s*\d+[.)\u3001]\s*/, '')
      .toLowerCase().replace(/\s+/g, ' ').trim()
      .replace(/[?:.!\u3002\uff1f\uff01\uff1a\u2026]+$/g, '').trim()
      .replace(/\s*\(\s*(?:optional|\u53ef\u9009|\u9009\u586b)\s*\)\s*$/, '').trim()
      .replace(/[?:.!\u3002\uff1f\uff01\uff1a\u2026]+$/g, '').trim();
    return !!NOTE_LABELS[s];
  }

  function noteText(answers) {
    return clipText(answers && answers[NOTE_KEY], 500);
  }

  function emptyAnswer() { return { picks: [], other: '', otherOn: false, text: '' }; }

  function initialAnswers(spec) {
    var out = Object.create(null);
    ((spec && spec.questions) || []).forEach(function (q) {
      var a = emptyAnswer();
      var d = q['default'];
      if (q.type === 'text') {
        a.text = typeof d === 'string' ? d.slice(0, 500) : '';
      } else {
        // Array entries are already normalized by parseQuestions.
        var vals = Array.isArray(d) ? d : [optionText(d)];
        vals.forEach(function (v) {
          if (!v) return;
          if (q.options.indexOf(v) !== -1) {
            if ((q.type === 'multi' || (!a.picks.length && !a.otherOn)) && a.picks.indexOf(v) === -1) a.picks.push(v);
          } else if (q.allowOther && !a.otherOn && (q.type === 'multi' || !a.picks.length)) {
            a.otherOn = true;
            a.other = limitOtherAnswer(v);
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
    var other = a.otherOn ? limitOtherAnswer(normalizedText(a.other)) : '';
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
      var msg = a.otherOn && !normalizedText(a.other) ? 'Type your answer for "Other" in question ' + (i + 1) + '.'
        : 'Answer question ' + (i + 1) + '.';
      errors.push({ id: q.id, index: i, message: msg });
    });
    return errors;
  }

  function mdLabel(label) { return String(label).replace(/([\\*_`])/g, '\\$1'); }

  function answerLine(q, text) {
    var lab = mdLabel(q.label);
    var head = /[?:.!]$/.test(q.label) ? '**' + lab + '**' : '**' + lab + ':**';
    return '- ' + head + ' ' + (text || '_No answer_');
  }

  function formatAnswers(spec, answers) {
    var title = spec && spec.title ? 'Answers: ' + mdLabel(spec.title) : 'Answers';
    var lines = ['**' + title + '**'];
    ((spec && spec.questions) || []).forEach(function (q) { lines.push(answerLine(q, answerText(q, answers && answers[q.id]))); });
    var note = hasNotesQuestion(spec) ? '' : noteText(answers);
    if (note) lines.push(answerLine({ label: NOTE_LABEL }, note));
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

  function readQuestionReply(spec, body, replyId, legacyCutoff) {
    if (!spec || typeof body !== 'string') return null;
    var answers = readAnswers(spec, body);
    if (answers) return { state: 'answered', shown: answers };
    if (Number.isSafeInteger(legacyCutoff) && Number.isSafeInteger(replyId) && replyId > 0 && replyId <= legacyCutoff) {
      return { state: 'replied' };
    }
    var lines = replyLines(body);
    var heading = /^\*\*Deferred: (.+)\*\*$/.exec(lines.shift());
    var note = lines.join('\n').trim();
    if (!heading || !note) return null;
    var key = deferTitleKey(heading[1]);
    return key && key === deferTitleKey(deferTitle(spec)) ? { state: 'deferred', note: note } : null;
  }

  function readAnswers(spec, body) {
    if (!spec || typeof body !== 'string') return null;
    var lines = replyLines(body);
    var heading = '**' + (spec.title ? 'Answers: ' + mdLabel(spec.title) : 'Answers') + '**';
    if (lines.shift() !== heading) return null;
    var n = spec.questions.length;
    if (lines.length !== n && lines.length !== n + 1) return null;
    var out = Object.create(null);
    for (var i = 0; i < n; i++) {
      var q = spec.questions[i];
      var match = /^\s*-\s+\*\*(.+?)\*\*\s?(.*)$/.exec(lines[i]);
      if (!match || labelKey(match[1]) !== labelKey(q.label)) return null;
      var value = match[2].trim();
      out[q.id] = value === '_No answer_' ? '' : value;
    }
    if (lines.length === n + 1) {
      var nm = /^\s*-\s+\*\*(.+?)\*\*\s?(.*)$/.exec(lines[n]);
      if (!nm || labelKey(nm[1]) !== 'additional notes') return null;
      var nv = nm[2].trim();
      if (nv) out[NOTE_KEY] = nv;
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
        target.classList.remove('md-math-fallback');
        return true;
      } catch (_e) {
        while (target.firstChild) target.removeChild(target.firstChild);
      }
    }
    target.dataset.tex = tex;
    target.dataset.display = displayMode ? '1' : '0';
    target.textContent = displayMode ? '$$' + tex + '$$' : '$' + tex + '$';
    target.classList.add('md-math-fallback');
    return false;
  }

  function upgradeMath(container, katex) {
    var k = katex || (typeof root.katex !== 'undefined' ? root.katex : null);
    if (!container || !k || typeof k.render !== 'function') return 0;
    var nodes = container.querySelectorAll('.md-math-fallback[data-tex]');
    var upgraded = 0;
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      var tex = n.dataset.tex;
      var display = n.dataset.display === '1';
      while (n.firstChild) n.removeChild(n.firstChild);
      if (renderKatex(tex, n, display, k)) {
        delete n.dataset.tex;
        delete n.dataset.display;
        upgraded++;
      }
    }
    return upgraded;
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

  function appendText(parent, text, ctx) {
    var doc = ctx.doc;
    if (!ctx.mentions || text.indexOf('@') === -1) { parent.appendChild(doc.createTextNode(text)); return; }
    var last = 0;
    var m;
    MENTION_RE.lastIndex = 0;
    while ((m = MENTION_RE.exec(ctx.prose || text)) !== null) {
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
  var REF_MSG_ICON = 'M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9l-5 3V6z';
  var REF_TASK_ICON = 'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM9 12l2 2 4-4';
  var REF_PROJECT_ICON = 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z';
  var REF_MEMORY_ICON = 'M6 4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v18l-6-4-6 4V4z';
  var REF_CONV_ICON = 'M3 5h12v8H8l-5 4zM18 9h3v8l-3-2.5h-6V13';
  var REF_IMAGE_ICON = 'M4 5.5h16a1.5 1.5 0 011.5 1.5v10a1.5 1.5 0 01-1.5 1.5H4A1.5 1.5 0 012.5 17V7A1.5 1.5 0 014 5.5zM8.5 10a1.25 1.25 0 100-2.5 1.25 1.25 0 000 2.5zM3 16l4.8-4.5 3.6 3.3 3-2.6L21 17';
  var REF_FILE_ICON = 'M6.5 3.5h7.5l4 4v13h-11.5zM14 3.5v4h4';

  // Display hash chips; consume full hex runs so prefixes never fold.
  function appendHashRuns(parent, text, ctx, code) {
    var dest = code ? el(ctx.doc, 'code', 'md-code') : parent;
    function literal(s) {
      if (code) dest.appendChild(ctx.doc.createTextNode(s));
      else appendText(dest, s, ctx);
    }
    var last = 0;
    if (ctx.renderHash && !ctx.noRefs && text.length >= 40) {
      var runs = /[a-f0-9]{40,}/gi;
      var url = nextSchemeUrl(text, 0);
      var edge = /[0-9a-z_\/\\-]/i;
      var m;
      while ((m = runs.exec(text)) !== null) {
        while (url && m.index >= url.end) url = nextSchemeUrl(text, url.end);
        if (url && runs.lastIndex > url.start) { runs.lastIndex = url.end; continue; }
        var value = m[0];
        if ((value.length !== 40 && value.length !== 64) ||
            !/[a-f]/i.test(value) || edge.test(text.charAt(m.index - 1)) || edge.test(text.charAt(runs.lastIndex))) continue;
        if (m.index > last) literal(text.slice(last, m.index));
        var chip = ctx.renderHash(value, ctx.hashIndex++);
        if (code && value === text) { parent.appendChild(chip); return; }
        dest.appendChild(chip);
        last = runs.lastIndex;
      }
    }
    if (last < text.length) literal(text.slice(last));
    if (code) parent.appendChild(dest);
  }

  function refChip(tok, ctx) {
    var doc = ctx.doc;
    var btn = el(doc, 'button', 'md-msg-ref');
    btn.setAttribute('type', 'button');
    btn.setAttribute('data-msg-id', String(tok.id));
    btn.setAttribute('aria-label', 'Jump to message ' + tok.v);
    btn.setAttribute('data-tip', 'Jump to message ' + tok.v);
    if (doc.createElementNS) {
      var icon = svgIcon(doc, REF_MSG_ICON, 11);
      icon.setAttribute('class', 'md-ref-icon md-msg-ref-icon');
      btn.appendChild(icon);
    }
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

  function chipOpts(info, onMiddle, defaultFull) {
    var o = { onMiddle: onMiddle || null };
    if (defaultFull && typeof info === 'string') { o.tip = o.ariaLabel = info; o.fullTip = true; }
    else if (info && typeof info === 'object') {
      if (info.tip) o.tip = info.tip;
      if (info.ariaLabel) o.ariaLabel = info.ariaLabel;
      if (defaultFull ? info.fullTip !== false : info.fullTip) o.fullTip = true;
    }
    return o;
  }

  function entityChip(tok, ctx, kind, label, open, opts) {
    var o = opts || {};
    var doc = ctx.doc;
    var btn = el(doc, 'button', 'md-msg-ref md-' + kind + '-ref');
    btn.setAttribute('type', 'button');
    btn.setAttribute('data-' + kind + '-id', String(tok.id));
    var aria = o.ariaLabel || label;
    var tip = o.tip || label;
    btn.setAttribute('aria-label', aria);
    btn.setAttribute('data-tip', tip);
    if (o.fullTip) btn.setAttribute('data-tip-full', '');
    if (doc.createElementNS) {
      var iconPath = o.iconPath || (kind === 'task' ? REF_TASK_ICON : kind === 'project' ? REF_PROJECT_ICON
        : kind === 'conv' ? REF_CONV_ICON : REF_MEMORY_ICON);
      var icon = svgIcon(doc, iconPath, 11);
      icon.setAttribute('class', 'md-ref-icon md-' + kind + '-ref-icon');
      btn.appendChild(icon);
    }
    var id = el(doc, 'span', 'md-msg-ref-id');
    id.textContent = o.text || tok.v;
    btn.appendChild(id);
    if (!o.noArrow && doc.createElementNS) {
      var arrow = svgIcon(doc, REF_ARROW, 10);
      arrow.setAttribute('class', 'md-msg-ref-arrow');
      btn.appendChild(arrow);
    }
    if (o.attrs) {
      Object.keys(o.attrs).forEach(function (k) {
        if (o.attrs[k] != null) btn.setAttribute(k, String(o.attrs[k]));
      });
    }
    btn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      open(tok.id, ev);
    });
    if (o.onMiddle) {
      btn.addEventListener('mousedown', function (ev) {
        if (ev.button === 1) {
          ev.preventDefault();
          ev.stopPropagation();
        }
      });
      btn.addEventListener('auxclick', function (ev) {
        if (ev.button !== 1) return;
        ev.preventDefault();
        ev.stopPropagation();
        o.onMiddle(tok.id, ev);
      });
    }
    return btn;
  }

  function attChip(tok, ctx) {
    var aInfo = ctx.attachmentInfo ? ctx.attachmentInfo(tok.id, tok.name) : null;
    var isFile = !!(aInfo && aInfo.isFile);
    var fname = (aInfo && aInfo.filename) || tok.name || ('Attachment #' + tok.id);
    var meta = aInfo && aInfo.meta ? (' \u00b7 ' + aInfo.meta) : '';
    var chipText = (isFile ? 'File #' : 'Img #') + tok.id;
    var aTip = fname + '\nAttachment #' + tok.id + meta;
    var aAria = (isFile ? 'Open file ' : 'Open image ') + fname;
    return entityChip(tok, ctx, 'att', aAria, function (id, ev) {
      ctx.onOpenAttachment(id, fname, ev.currentTarget, ev);
    }, {
      iconPath: isFile ? REF_FILE_ICON : REF_IMAGE_ICON,
      text: chipText,
      noArrow: true,
      tip: aTip,
      ariaLabel: aAria,
      fullTip: true,
      attrs: {
        'data-att-name': fname,
        'data-att-raw': tok.v,
        'data-att-kind': isFile ? 'file' : 'image',
      },
    });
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
        case 'text': appendHashRuns(parent, tok.v, ctx, false); break;
        case 'br': parent.appendChild(doc.createElement('br')); break;
        case 'code': appendHashRuns(parent, tok.v, ctx, true); break;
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
        case 'memoryref':
          if (!ctx.noRefs && ctx.canJumpMemory && ctx.onJumpMemory && ctx.canJumpMemory(tok.id)) {
            parent.appendChild(entityChip(tok, ctx, 'memory', 'Open memory ' + tok.v, ctx.onJumpMemory));
          } else appendText(parent, tok.v, ctx);
          break;
        case 'projectref':
          if (!ctx.noRefs && ctx.canJumpProject && ctx.onJumpProject && ctx.canJumpProject(tok.id)) {
            parent.appendChild(entityChip(tok, ctx, 'project', 'Open project #' + tok.id, ctx.onJumpProject,
              chipOpts(ctx.projectTip && ctx.projectTip(tok.id), ctx.onMiddleJumpProject, true)));
          } else appendText(parent, tok.v, ctx);
          break;
        case 'convref':
          if (!ctx.noRefs && ctx.canJumpConv && ctx.onJumpConv && ctx.canJumpConv(tok.id)) {
            parent.appendChild(entityChip(tok, ctx, 'conv', 'Open conversation #' + tok.id, ctx.onJumpConv,
              chipOpts(ctx.convTip && ctx.convTip(tok.id), ctx.onMiddleJumpConv, false)));
          } else appendText(parent, tok.v, ctx);
          break;
        case 'taskref':
          if (ctx.onJumpTask && !ctx.noRefs) {
            parent.appendChild(entityChip(tok, ctx, 'task', 'Open task #' + tok.id, ctx.onJumpTask,
              chipOpts(ctx.taskTip && ctx.taskTip(tok.id), ctx.onMiddleJumpTask, true)));
          } else appendText(parent, tok.v, ctx);
          break;
        case 'attref':
          if (ctx.onOpenAttachment && !ctx.noRefs) parent.appendChild(attChip(tok, ctx));
          else appendText(parent, tok.v, ctx);
          break;
        case 'file':
          n = ctx.renderFile && !ctx.noRefs ? ctx.renderFile(tok, ctx.fileIndex++) : null;
          if (!n) {
            n = el(doc, 'span', 'md-code md-file');
            n.textContent = tok.short;
          }
          parent.appendChild(n);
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

  // Question card DOM renderer.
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
    var terminalLabel = { withdrawn: 'Withdrawn', replied: 'Replied', superseded: 'Superseded' }[state];
    var meta = el(doc, 'span', state === 'deferred' || terminalLabel ? 'md-q-state is-deferred'
      : state === 'submitted' || state === 'answered' ? 'md-q-state' : 'md-q-meta');
    meta.textContent = state === 'submitted' ? 'Submitted' : state === 'answered' ? (cfg.stateLabel || 'Answered')
      : state === 'deferred' ? 'Deferred' : terminalLabel || count + (count === 1 ? ' question' : ' questions');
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
    var syncs = [];
    var err = el(doc, 'p', 'md-q-error');
    var submit = null;
    var notesInput = null;
    var holdEnterOnSubmit = false;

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

    function focusSubmitFromEnter() {
      if (!submit) return;
      holdEnterOnSubmit = true;
      submit.focus();
    }

    function focusNext(qi) {
      var next = rows[qi + 1];
      var target = next ? firstControl(next.row) : (notesInput || submit);
      if (target === submit) focusSubmitFromEnter();
      else if (target) target.focus();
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
        syncs.push(function () { input.value = a.text; });
        input.addEventListener('input', function () { a.text = input.value; changed(row); });
        input.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); if (!ev.repeat) focusNext(qi); }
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
        var btn = el(doc, 'button', 'md-q-opt ctl-face');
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
        var updateOther = function (ev) {
          if (ev.isComposing) return;
          var value = limitOtherAnswer(otherInput.value);
          if (otherInput.value !== value) otherInput.value = value;
          if (a.other !== value) { a.other = value; changed(row); }
        };
        otherInput.addEventListener('input', updateOther);
        otherInput.addEventListener('compositionend', updateOther);
        otherInput.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); if (!ev.repeat) focusNext(qi); }
        });
      }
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
        if (otherInput) { otherInput.hidden = !a.otherOn; if (otherInput.value !== a.other) otherInput.value = a.other; }
      }
      paint();
      syncs.push(paint);
      main.appendChild(group);
      if (otherInput) main.appendChild(otherInput);
    });
    card.appendChild(list);

    if (active && !hasNotesQuestion(spec)) {
      var nBox = el(doc, 'div', 'md-q-notes');
      var nLab = el(doc, 'label', 'md-q-notes-label');
      nLab.setAttribute('for', 'mdq-' + seq + '-note');
      nLab.textContent = NOTE_LABEL + ' ';
      var nOpt = el(doc, 'span', 'md-q-notes-opt');
      nOpt.textContent = '(optional)';
      nLab.appendChild(nOpt);
      notesInput = el(doc, 'input', 'md-q-input md-q-notes-input');
      notesInput.id = 'mdq-' + seq + '-note';
      notesInput.type = 'text';
      notesInput.setAttribute('maxlength', '500');
      notesInput.setAttribute('autocomplete', 'off');
      notesInput.setAttribute('placeholder', 'Anything else?');
      notesInput.setAttribute('data-focus', '$note:text');
      notesInput.value = typeof answers[NOTE_KEY] === 'string' ? answers[NOTE_KEY] : '';
      syncs.push(function () { notesInput.value = typeof answers[NOTE_KEY] === 'string' ? answers[NOTE_KEY] : ''; });
      notesInput.addEventListener('input', function () { answers[NOTE_KEY] = notesInput.value; changed(null); });
      notesInput.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); if (!ev.repeat) focusSubmitFromEnter(); }
      });
      nBox.appendChild(nLab);
      nBox.appendChild(notesInput);
      card.appendChild(nBox);
    } else if (!active) {
      var shownNote = state === 'answered' ? (shown && Object.prototype.hasOwnProperty.call(shown, NOTE_KEY) ? shown[NOTE_KEY] : '')
        : state === 'submitted' ? (shown && Object.prototype.hasOwnProperty.call(shown, NOTE_KEY) ? shown[NOTE_KEY] : (hasNotesQuestion(spec) ? '' : noteText(answers))) : '';
      if (shownNote) {
        var nView = el(doc, 'div', 'md-q-notes');
        var nTitle = el(doc, 'div', 'md-q-label');
        nTitle.textContent = NOTE_LABEL;
        var nAns = el(doc, 'div', 'md-q-answer');
        nAns.textContent = shownNote;
        nView.appendChild(nTitle);
        nView.appendChild(nAns);
        card.appendChild(nView);
      }
    }

    var foot = el(doc, 'div', 'md-q-foot');
    if (cfg && cfg.note) {
      var note = el(doc, 'span', 'md-q-permission');
      note.textContent = cfg.note;
      foot.appendChild(note);
    }
    var withdrawButton = null;
    if (cfg && cfg.onWithdraw) {
      withdrawButton = el(doc, 'button', 'md-q-withdraw ctl-face');
      withdrawButton.type = 'button';
      withdrawButton.textContent = 'Withdraw';
      withdrawButton.setAttribute('data-focus', 'withdraw');
    }
    if (active) {
      err.setAttribute('role', 'alert');
      submit = el(doc, 'button', 'md-q-submit ctl-face');
      submit.setAttribute('type', 'button');
      submit.setAttribute('data-focus', 'submit');
      submit.addEventListener('keydown', function (ev) {
        if ((ev.key === 'Enter' && (ev.repeat || holdEnterOnSubmit)) || (ev.key === ' ' && ev.repeat)) {
          ev.preventDefault();
        }
      });
      submit.addEventListener('keyup', function (ev) { if (ev.key === 'Enter') holdEnterOnSubmit = false; });
      submit.addEventListener('blur', function () { holdEnterOnSubmit = false; });
      submit.addEventListener('pointerdown', function () { holdEnterOnSubmit = false; });
      var busy = cfg.busy;
      var deferRow = el(doc, 'div', 'md-q-defer');
      var deferInput = el(doc, 'input', 'md-q-input md-q-defer-input');
      deferInput.type = 'text';
      deferInput.placeholder = "What's missing or wrong?";
      deferInput.setAttribute('aria-label', 'Reason to defer');
      deferInput.setAttribute('maxlength', '500');
      deferInput.setAttribute('data-focus', 'defer:text');
      deferInput.value = cfg.draft || '';
      var deferButton = el(doc, 'button', 'md-q-defer-btn ctl-face');
      deferButton.type = 'button';
      deferButton.setAttribute('data-focus', 'defer:submit');
      function syncActions() {
        submit.textContent = busy === 'answer' ? 'Submitting…' : 'Submit answers';
        submit.disabled = !!busy || !cfg.onSubmit;
        deferButton.textContent = busy === 'defer' ? 'Deferring...' : 'Defer';
        deferButton.disabled = !!busy || !cfg.onDefer || !deferInput.value.trim();
        deferInput.readOnly = !!busy;
        if (notesInput) notesInput.readOnly = !!busy;
        if (withdrawButton) withdrawButton.disabled = !!busy;
        var undoBtn = card.querySelector('.md-q-staged-undo');
        if (undoBtn) undoBtn.disabled = !!busy;
        if (busy) card.setAttribute('aria-busy', 'true');
        else card.removeAttribute('aria-busy');
      }
      function send(action, callback) {
        if (busy) return;
        var hadFocus = !!doc.activeElement && card.contains(doc.activeElement);
        busy = action;
        err.textContent = '';
        syncActions();
        Promise.resolve().then(function () { return callback(hadFocus); }).catch(function (e) {
          busy = false;
          syncActions();
          var reason = (e && e.message) || 'network error';
          err.textContent = action === 'withdraw' ? 'Could not withdraw: ' + reason
            : 'Not sent: ' + reason + (action === 'defer' ? '. Your note is kept.' : '. Your answers are kept.');
          if (hadFocus && card.isConnected && (!doc.activeElement || doc.activeElement === doc.body)) {
            var btn = action === 'defer' ? deferButton : action === 'answer' ? submit : withdrawButton;
            if (btn && !btn.disabled) btn.focus({ preventScroll: true });
          }
        });
      }
      function defer() {
        if (deferButton.disabled) return;
        var summary = '**Deferred: ' + deferTitle(spec) + '**\n' + deferInput.value.trim();
        send('defer', function (hadFocus) { return cfg.onDefer(summary, hadFocus); });
      }
      deferInput.addEventListener('input', function () {
        if (cfg.onDraft) cfg.onDraft(deferInput.value);
        syncActions();
      });
      deferInput.addEventListener('keydown', function (event) {
        if (!event.isTrusted) return;
        if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229 || event.repeat) return;
        event.preventDefault();
        event.stopPropagation();
        defer();
      });
      deferButton.addEventListener('click', function (ev) { if (ev.isTrusted) defer(); });
      if (withdrawButton) withdrawButton.addEventListener('click', function (ev) { if (ev.isTrusted) send('withdraw', function () { return cfg.onWithdraw(); }); });
      deferRow.appendChild(deferInput);
      deferRow.appendChild(deferButton);
      syncActions();
      if (cfg && cfg.error) err.textContent = cfg.error;
      submit.addEventListener('click', function (ev) {
        if (!ev.isTrusted) return;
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
        send('answer', function (hadFocus) { return cfg.onSubmit(answers, formatAnswers(spec, answers), hadFocus); });
      });
      foot.appendChild(err);
      foot.appendChild(submit);
    }
    if (withdrawButton && !active) {
      err.setAttribute('role', 'alert');
      foot.appendChild(err);
      withdrawButton.addEventListener('click', function (ev) {
        if (!ev.isTrusted) return;
        withdrawButton.disabled = true;
        Promise.resolve().then(cfg.onWithdraw).catch(function (error) {
          withdrawButton.disabled = false;
          err.textContent = 'Could not withdraw: ' + (error.message || 'network error');
        });
      });
    }
    if (withdrawButton) foot.appendChild(withdrawButton);
    if (foot.childNodes.length) card.appendChild(foot);
    if (active) {
      card.appendChild(deferRow);
      card._mdqSync = function () { syncs.forEach(function (f) { f(); }); };
      if (cfg && cfg.onRender) cfg.onRender(card);
    }
    return card;
  }

  var NUM_CELL_RE = /^(?:n\/a|[+\-\u2212\u2013\u2014\u00b1~\u2248<>≤≥$€¥£0-9.,/:%()\s×x]+)$/i;

  function cellVisualWidth(s) {
    var w = 0;
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      w += (c >= 0x1100 && (c <= 0x11ff || c >= 0x2e80)) ? 2 : 1;
    }
    return w;
  }

  function tableCellMetrics(td) {
    var hasBr = false;
    var parts = [''];
    function walk(node) {
      if (!node) return;
      if (node.nodeType === 3) {
        parts[parts.length - 1] += node.nodeValue || '';
        return;
      }
      if (node.tagName === 'BR') {
        hasBr = true;
        parts.push('');
        return;
      }
      var kids = node.childNodes || [];
      for (var i = 0; i < kids.length; i++) walk(kids[i]);
    }
    walk(td);
    var maxW = 0, full = '';
    for (var i = 0; i < parts.length; i++) {
      var line = parts[i].replace(/\s+/g, ' ').trim();
      if (!line) continue;
      if (full) full += ' ';
      full += line;
      var lw = cellVisualWidth(line);
      if (lw > maxW) maxW = lw;
    }
    return {
      maxW: maxW,
      nonEmpty: !!full,
      isNum: !!full && !hasBr && full.length <= 24 && NUM_CELL_RE.test(full),
    };
  }

  function renderBlocksInto(blocks, parent, ctx) {
    var doc = ctx.doc;
    blocks.forEach(function (b) {
      var n;
      var mentions = ctx.mentions;
      if (b.type === 'quote' || b.type === 'callout' || b.type === 'questions') ctx.mentions = null;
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
          var btn = el(doc, 'button', 'md-code-copy ctl-face is-compact');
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
          var multi = b.head.length >= 3;
          var cols = multi ? b.head.map(function () { return { maxW: 0, any: false, allNum: true, cells: [] }; }) : null;
          b.rows.forEach(function (row) {
            var tr = doc.createElement('tr');
            row.forEach(function (cell, ci) {
              var td = doc.createElement('td');
              if (b.align[ci]) td.className = 'ta-' + b.align[ci][0];
              renderInlineInto(cell, td, ctx);
              if (td.querySelectorAll) {
                var codes = td.querySelectorAll('code');
                for (var k = 0; k < codes.length; k++) {
                  var ct = (codes[k].textContent || '').trim();
                  if (ct && ct.length <= 24 && !/\s/.test(ct)) {
                    codes[k].className = codes[k].className ? codes[k].className + ' md-code-tok' : 'md-code-tok';
                  }
                }
              }
              if (cols && cols[ci]) {
                var cm = tableCellMetrics(td);
                var col = cols[ci];
                col.cells.push(td);
                if (cm.nonEmpty) {
                  col.any = true;
                  if (cm.maxW > col.maxW) col.maxW = cm.maxW;
                  if (!cm.isNum) col.allNum = false;
                }
              }
              tr.appendChild(td);
            });
            tbody.appendChild(tr);
          });
          if (cols) {
            cols.forEach(function (col) {
              if (!col.any) return;
              var cls = (col.allNum || col.maxW <= 10) ? 'md-col-nowrap'
                : (col.maxW >= 20 ? 'md-col-wide' : 'md-col-med');
              col.cells.forEach(function (td) {
                td.className = td.className ? td.className + ' ' + cls : cls;
              });
            });
          }
          table.appendChild(tbody);
          n.appendChild(table);
          break;
        }
        default: return;
      }
      ctx.mentions = mentions;
      parent.appendChild(n);
    });
  }

  function context(opts) {
    var o = opts || {};
    var doc = o.document || root.document;
    if (!doc) throw new Error('LyraMarkdown.render needs a document');
    return {
      doc: doc, katex: o.katex || null, qIndex: 0, hashIndex: 0, fileIndex: 0,
      renderHash: o.renderHash, renderFile: typeof o.renderFile === 'function' ? o.renderFile : null,
      questions: typeof o.questions === 'function' ? o.questions : null,
      mentions: Array.isArray(o.mentions) ? o.mentions.map(function (x) { return String(x).toLowerCase(); }) : null,
      onJumpMessage: typeof o.onJumpMessage === 'function' ? o.onJumpMessage : null,
      canJumpMemory: o.canJumpMemory, onJumpMemory: o.onJumpMemory,
      canJumpProject: typeof o.canJumpProject === 'function' ? o.canJumpProject : null,
      onJumpProject: typeof o.onJumpProject === 'function' ? o.onJumpProject : null,
      onMiddleJumpProject: typeof o.onMiddleJumpProject === 'function' ? o.onMiddleJumpProject : null,
      projectTip: typeof o.projectTip === 'function' ? o.projectTip : null,
      canJumpConv: typeof o.canJumpConv === 'function' ? o.canJumpConv : null,
      onJumpConv: typeof o.onJumpConv === 'function' ? o.onJumpConv : null,
      onMiddleJumpConv: typeof o.onMiddleJumpConv === 'function' ? o.onMiddleJumpConv : null,
      convTip: typeof o.convTip === 'function' ? o.convTip : null,
      onJumpTask: typeof o.onJumpTask === 'function' ? o.onJumpTask : null,
      onMiddleJumpTask: typeof o.onMiddleJumpTask === 'function' ? o.onMiddleJumpTask : null,
      taskTip: typeof o.taskTip === 'function' ? o.taskTip : null,
      onOpenAttachment: typeof o.onOpenAttachment === 'function' ? o.onOpenAttachment : null,
      attachmentInfo: typeof o.attachmentInfo === 'function' ? o.attachmentInfo : null,
      noRefs: false,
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
    mentionProse: mentionProse,
    appendMentionText: function (parent, text, mentions) {
      appendText(parent, text, { doc: parent.ownerDocument, mentions: mentions, prose: maskInlineCode(text) });
    },
    messageRefs: messageRefs,
    render: render,
    renderInline: renderInline,
    renderInto: renderInto,
    renderKatex: renderKatex,
    upgradeMath: upgradeMath,
    parseQuestions: parseQuestions,
    hasNotesQuestion: hasNotesQuestion,
    initialAnswers: initialAnswers,
    limitOtherAnswer: limitOtherAnswer,
    answerText: answerText,
    validateAnswers: validateAnswers,
    formatAnswers: formatAnswers,
    readAnswers: readAnswers,
    readQuestionReply: readQuestionReply,
  };
})(typeof window !== 'undefined' ? window : globalThis);
