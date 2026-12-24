// Task #466: when the newest message in an Owner DM lists options as plain text, offer them as pills above the
// message box. A pick only fills the box and focuses it. Nothing is ever sent, and the agent's message is not changed.
// renderMessages() in app.js loads this file and calls sync() after every repaint.
(function (root) {
  'use strict';

  // --- 1. Which options does a message offer? No DOM: see test_engine.js ------------------------------------------

  const MIN = 2, MAX = 6, LONGEST = 80, LINES = 160, LINE = 600;
  const NO_CHOICE = /\bno (?:decision|choice|answer|reply) (?:is )?(?:needed|required|necessary)\b|\bnothing to (?:decide|choose)\b|\b(?:don['’]t|do not) (?:have|need) to (?:answer|choose|decide|reply|pick)\b|(?:[无無][需须須]|不用|不需要|不必)(?:你|您)?来?(?:[选選]|决定|決定|拍板|回复|回覆)/i;
  const FENCE = /^ {0,3}(`{3,}|~{3,})/;
  const LEAD = '^[ \\t]*(?:[-*+•·][ \\t]+|#{1,6}[ \\t]+|\\|[ \\t]*)?(?:\\*\\*|__)?';
  const END = '(?:\\*\\*|__)?';
  const ORDER = {};
  ['abcdefgh', 'xyz', '12345678', '①②③④⑤⑥⑦⑧', ['i', 'ii', 'iii', 'iv', 'v'], '一二三四五六七八', '甲乙丙丁'].forEach(set => [...set].forEach((c, i) => { ORDER[c] = i + 1; }));
  const SIGN = '([a-hx-z]|[1-8]|[一二三四五六七八甲乙丙丁])(?![a-z0-9.])';
  // "Option A", "方案一". Another word needs a separator, "Layout X: ...", and must not count steps or time.
  const NAMED = new RegExp(LEAD + '((?:option|choice|plan|approach|方案|选项)[ \\t]*' + SIGN + ')' + END +
    '[ \\t]*(?:[:：.、—–=|-]+' + END + ')?[ \\t|]*', 'i');
  const WORDED = new RegExp(LEAD + '((?!(?:step|phase|stage|day|week|month|task|part|round|chapter|item|question|note|table|figure|issue|bug)s?\\b|第|步骤|阶段|任务|问题|周|星期)' +
    '(?:[a-z]{3,12}[ \\t]+|[\\u4e00-\\u9fff]{2,3}[ \\t]*)' + SIGN + ')' + END + '[ \\t]*(?:[:：—–=(（,，]' + END + '|$)[ \\t]*', 'i');
  const LETTER = new RegExp(LEAD + '[(（\\[]?([A-Ha-h]|i{1,3}|iv|v|[甲乙丙丁]|[一二三四五](?=、))(?:[ \\t]*[版款])?' + END +
    '(?:[.):、：）\\]]+|[ \\t]*[—–=|]+|[ \\t]+-(?=[ \\t])|[ \\t]+(?=[\\u4e00-\\u9fff]))' + END + '[ \\t|]*');
  const NUMBER = new RegExp(LEAD + '[(（\\[]?([1-8](?:(?=\\ufe0f?\\u20e3|[ \\t]*\\|)|(?=[*_]*[.):、：）\\]]+(?!\\d)))|[①②③④⑤⑥⑦⑧])' + END +
    '[.):、：）\\]\\ufe0f\\u20e3]*' + END + '[ \\t|]*');
  const BULLET = /^[ \t]*[-*+•·][ \t]+(?=\S)/;
  const ROW = /^[ \t]*\|(?![ \t:|-]+$).+\|/;
  const RULE = /^[ \t]*\|[ \t:|-]+$/;
  const RANK = { named: 0, letter: 1, number: 2, table: 3, bullet: 4 };
  const OWN = 72;                     // a longer line after some bullets has a subject of its own
  const NEAR = { named: 4, letter: 4, number: 4, table: 3, bullet: 2 };

  const PAST = /\b(?:no need|nothing|not need|n['’]t need|already|yesterday|earlier|waiting for|you (?:picked|chose|selected|decided)|(?:I|we)(?:['’]ve| have)? (?:picked|chose|selected|went with))\b|^\W*(?:if|when|once) you\b|无需|不用|不需要|不必|已经?选|以后|之后再|如果你|用户/i;
  const ASK = [
    /\bwhich\b[^.!\n]{0,80}\b(?:you|(?:should|shall|do) (?:I|we))\b[^.!\n]{0,60}\?/i,
    /^\W*(?:so |and |ok(?:ay)?,? )?which(?: (?:one|option|way|of (?:these|those|the two|the three)))?[^.!\n]{0,40}\?/i,
    /\b(?:shall|should) (?:I|we)\b[^.!\n]{0,30}\bwhich\b/i,
    /\b(?:let me know|tell me|say|(?:^|please )confirm)\b[^.!?\n]{0,20}\b(?:which|whether you want|your (?:pick|choice|preference)|what you(?:['’]d| would) rather)\b/i,
    /\b(?:reply|answer|respond)\b[^.!?\n]{0,10}\b(?:with|by|in)\b[^.!?\n]{0,16}\b(?:number|letter|one (?:word|letter|of))\b/i,
    /\b(?:reply|answer|say|type|pick|choose)[ \t]+(?:with[ \t]+)?["“(]?a[")”]?(?:[ \t]*[,/]|[ \t]+or\b)[ \t]*(?:or[ \t]+)?["“(]?b\b/i,
    /^\W*(?:just )?tell me one\b/i, /^\W*what (?:do you want|would you like|(?:would|do) you prefer)[^.!\n]{0,12}\?/i,
    /(?:^\W*|\b(?:please|just|can you|could you|you can|need you to|you to)[ \t]+)(?:pick|choose|select)\b[^.!?\n]{0,12}\b(?:one|between|either|from|for each)\b/i,
    /^\W*(?:please )?(?:pick|choose) (?:a|an|the|your)\b/i, /\b(?:like|want|need) you to (?:pick|choose|select|decide)\b/i,
    /\b(?:can|could|would) you (?:please )?(?:pick|choose|select)\b[^.!\n]{0,80}\?/i,
    /\b(?:pick|choose|select)[ \t]+[(]?[a-h1-8][)]?[ \t]*(?:,|\/|or\b)/i,
    /\b(?:needs?|want|awaiting) (?:your|a) (?:decision|choice|call|pick|vote)\b/i,
    /\b(?:your )?go-ahead on (?:one|either)\b/i,
    /^\W*(?:it(?:['’]s| is) |so )?(?:your (?:call|pick|choice)|you decide|up to you)\b/i,
    /\b(?:is|it['’]s) (?:your (?:call|pick|choice)|up to you)\b/i,
    /\b(?:do|would) you (?:prefer|rather)\b/i,
    /\b(?:any|your|a) preference\b[^.!\n]{0,20}\?/i,
    /请(?:你|您)?(?:先|帮忙|从中|从下面|从以下)?[^。！？\n]{0,6}(?:选|挑|定一|决定|拍板)/, /麻烦(?:你|您)?(?:选|挑|定)/, /选好[^。\n]{0,6}(?:告诉|回复)/,
    /(?:你|您)(?:来|们)?(?:选|挑|定|决定|拍板)(?![的了过好项])/, /[选挑]哪/, /[二三四]选一/,
    /(?:你|您)(?:更|比较|会|觉得|认为|看)*(?:倾向|喜欢|偏好|想|希望|要|哪)[^。！\n]{0,16}(?:哪|合适|方便|更?好)/,
    /(?:想|要|该)?先做哪/, /[走用要定]哪(?:个|一个|种|条|套|版|一版)[^。！\n]{0,8}[？?]/,
    /哪(?:个|一个|种|一种|条|套|版|一版)[^。！\n]{0,10}(?:好|合适|优先)[^。！\n]{0,4}[？?]/,
    /回复[^。\n]{0,8}(?:那一?[项个条种]|想要的)|选个(?:字母|数字|编号)|回我哪|(?:你|您)方便哪|回我一个(?:字母|数字)|选一个我就|告诉我你的(?:选择|偏好)|告诉我[^。！\n]{0,4}(?:哪|选.{1,3}还是)/,
    /回复?[ \t]*[「“"]?(?:一个)?(?:字母|数字|编号|序号)/, /(?:要|需要|等)(?:你|您)(?:来)?(?:决定|拍板|定|选)/,
  ];
  // "Reply with A": the letter must be a capital, or "reply a.m." would count.
  const ASK_CASED = [
    /\b(?:[Rr]eply|[Aa]nswer|[Rr]espond|[Ss]ay|[Tt]ype)\b(?: me| back| just| with| either)*[ \t]*["“'`]?(?:[Oo]ption )?[(]?[AX1](?![A-Za-z0-9])/,
    /\b(?:[Pp]ick|[Cc]hoose|[Ss]elect)\b[^.!?\n]{0,12}\b[A1](?![A-Za-z0-9])/,
    /(?:回复?|回答)[ \t]*[「“"]?(?:方案|选项)?[ \t]*(?:[A1](?![A-Za-z0-9])|一)/,
  ];
  const SOFT = /\bwhat do you think\b|^\W*thoughts\?|\bopinions?\?|你觉得呢|你怎么看/i;
  // Not a request for a choice by itself, only right before or after a lettered or numbered list.
  const OPEN = /\b(?:should|shall) (?:I|we|it|they|the|this|that|guests?|users?)\b[^.!\n]*\?|\b(?:do|would) you (?:want|like)\b[^.!\n]*\?|\bhow (?:do|should|shall|would) (?:you|we|I)\b[^.!\n]*\?|\bwhat should\b[^.!\n]*\?|(?:哪|谁|怎么(?:处理|办|定|弄|做|改|写)|如何(?:处理|安排)|要不要|什么时候)[^。！\n]{0,12}[？?]/i;
  // Below a list, "Shall I go ahead?" is about all of it: the entries are steps or findings, not options.
  const YES_NO = /(?:^|[,，:：;；—–])\W*(?:so |and |then |ok(?:ay)?,? )?(?:(?:should|shall|can|may) \w|(?:do|would) you (?:want|like)\b)(?![^?\n]*\bor\b)[^?\n]*\?|(?:要不要|需不需要|需要我)(?![^？?\n]*(?:还是|或))[^？?\n]*[？?]/i;
  const NAMES_ONE = /\b(?:ones?|where)\b|哪|[1-8]\W*(?:or\b|还是|或)/i;
  const OPEN_BULLET = /(?:^|[.!。！])[^.!。！\n]*(?:\bwhich\b|\b(?:where|what|how|when|who) (?:should|can)\b|怎么处理|哪(?:个|一个|种|一种|条|套|版|一版|天))[^.!。！\n]*[?？]\W*$/i;

  const sentences = line => (line.match(/[^.?!。？！]*(?:\.(?=\S)[^.?!。？！]*)*[.?!。？！]*/g) || []).filter(s => s.trim());
  const asks = (text, soft) => sentences(text).some(s => !PAST.test(s) &&
    (ASK.some(rx => rx.test(s)) || ASK_CASED.some(rx => rx.test(s)) || (soft && (SOFT.test(s) || OPEN.test(s)))));

  /** The lines a reader sees as prose: no code blocks, no quotes, no blank lines. */
  function proseLines(body) {
    const out = [];
    let mark = '';
    for (const line of body.split(/\r?\n/)) {
      const fence = FENCE.exec(line);
      if (mark) {
        if (fence && fence[1][0] === mark[0] && fence[1].length >= mark.length && !line.trim().slice(fence[1].length)) mark = '';
      } else if (fence) mark = fence[1];
      else if (line.trim() && !/^[ \t]{0,3}>/.test(line)) out.push(line.slice(0, LINE).replace(/^(\s*)🅰\ufe0f?/, '$1A.').replace(/^(\s*)🅱\ufe0f?/, '$1B.'));
    }
    return out.slice(-LINES);
  }

  function labelOf(line) {
    for (const [style, rx] of [['named', NAMED], ['named', WORDED], ['letter', LETTER], ['number', NUMBER]]) {
      const hit = rx.exec(line);
      if (hit) return { style, n: ORDER[(hit[2] || hit[1]).toLowerCase()], name: hit[1], rest: line.slice(hit[0].length) };
    }
    if (ROW.test(line)) return { style: 'table', n: 0, rest: line.replace(/^[ \t]*\|[ \t]*/, '') };
    const bullet = BULLET.exec(line);
    return bullet && { style: 'bullet', n: 0, rest: line.slice(bullet[0].length) };
  }

  /** Lists and tables with at least two entries. A lettered or numbered list has to count up from the first one. */
  function findRuns(lines) {
    const runs = [], open = {};
    lines.forEach((line, i) => {
      const at = RULE.test(line) ? null : labelOf(line);
      if (!at) return;
      const run = open[at.style];
      const indent = /^[ \t]*/.exec(line)[0].length;
      if (run && (at.n ? at.n === run.n + 1 : i - run.last <= 2 && indent === run.indent) && i - run.last <= 9) {
        run.last = i; run.n = at.n; run.items.push({ ...at, line: i });
      } else if (at.n <= 1) {
        runs.push(open[at.style] = { style: at.style, first: i, last: i, n: at.n, indent, items: [{ ...at, line: i }] });
      }
    });
    for (const run of runs) {
      if (run.style === 'table' && RULE.test(lines[run.first + 1] || '')) { run.items.shift(); run.first++; }
      // Bullets below the last lettered option still belong to it.
      const labelled = run.n && lines[run.last];
      while (labelled && run.last + 1 < lines.length && labelOf(lines[run.last + 1])?.style === 'bullet') run.last++;
    }
    return runs.filter(run => run.items.length >= MIN);
  }

  const width = s => s.replace(/[\u2e80-\uffff]/g, '  ').length;       // a Chinese character takes two columns

  const plain = s => s.replace(/!?\[([^\]\n]*)\]\([^)\n]*\)/g, '$1').replace(/\*\*|__|~~|`/g, '')
    .replace(/(^|\s)[*_](\S[^*_]*)[*_](?=\W|$)/g, '$1$2').replace(/\s+/g, ' ').trim();
  const TAG = /[ \t]*[(（[【][ \t]*(?:recommended|my (?:pick|recommendation)|default|推荐|建议|首选|默认)[^)）\]】]{0,24}[)）\]】]/ig;

  /** The part of an option worth a pill: its bold title, or its first sentence, cut at a clause if that is long. */
  function brief(raw) {
    let s = raw.split(/[ \t]*\|/)[0].trim();
    const marks = s.match(/\*\*/g)?.length || 0;
    const bold = /^\*\*(.+?)\*\*/.exec(s);
    if (bold) s = bold[1];
    else if (marks % 2) s = s.slice(0, s.indexOf('**'));    // the bold began before the label: "**A. Title** details"
    s = plain(s).replace(TAG, '').trim();
    const stop = /^.{6,}?(?:[.!?;](?=\s)|[。！？；](?![”」』"]))/.exec(s);
    if (stop) s = stop[0];
    if (width(s) > 48) {
      const clause = /^.{6,60}?(?=\s[—–-]\s|——|[:：，,(（])/.exec(s);
      if (clause) s = clause[0];
    }
    s = s.replace(/[\s.。:：;；,，、—–=-]+$/, '');
    if (s.length <= LONGEST) return s;
    return s.slice(0, LONGEST - 1).replace(/\s+\S{0,14}$/, '') + '…';
  }

  function textOf(item, lines, taken) {
    let text = brief(item.rest);
    // "### Option A" with the description on the next line.
    const next = item.line + 1;
    if (!text && item.n && next < lines.length && !taken.has(next) && !labelOf(lines[next])) text = brief(lines[next]);
    if (item.style === 'named') return plain(item.name) + (text ? ': ' + text : '');
    return item.n ? item.name + (text ? '. ' + text : '') : text;
  }

  /** "A or B", "option A, B or C": the bare names. */
  function bareNames(s) {
    const hit = /(?:^|[^A-Za-z0-9])(?:[Oo]ptions?[ \t]+|[Pp]lan[ \t]+|方案[ \t]*|选项[ \t]*)?A((?:[ \t]*[,/、][ \t]*[B-E])*)[ \t]*(?:,?[ \t]*or[ \t]+|\/|还是|或者?)[ \t]*(?:[Oo]ption[ \t]+|[Pp]lan[ \t]+|方案[ \t]*|选项[ \t]*)?([B-F])(?![A-Za-z0-9])/.exec(s);
    const names = hit ? ['A', ...(hit[1].match(/[B-E]/g) || []), hit[2]] : [];
    return names.every((name, i) => ORDER[name.toLowerCase()] === i + 1) ? names : [];
  }

  /** "A) one file or B) one zip", "A (paper) and B (dark)", "A or B", or: reply "yes" or "wait". */
  function inline(line) {
    const s = plain(line).replace(TAG, '');
    const grow = (rx, pick) => {
      const found = [];
      for (const hit of s.matchAll(rx)) {
        if (ORDER[hit[2].toLowerCase()] !== found.length + 1) continue;
        found.push(pick(hit));
      }
      return found;
    };
    const wrapped = grow(/(^|[^A-Za-z0-9])([A-F])[ \t]*[(（]([^()（）\n]{2,80})[)）]/g, hit => hit[2] + '. ' + hit[3].trim());
    if (wrapped.length >= MIN) return wrapped;
    const marks = grow(/(^|[\s,，;；:：。？?(（])((?:[A-Fa-f]|[1-6])(?=[)）.:：、](?!\d)|[ \t]*=))[ \t]*[)）.:：、=]/g,
      hit => ({ name: hit[2], from: hit.index, to: hit.index + hit[0].length }));
    if (marks.length >= MIN) {
      const parts = marks.map((mark, i) => {
        let text = s.slice(mark.to, marks[i + 1]?.from ?? s.length);
        if (i === marks.length - 1) {
          text = text.split(/[?？。!！]|\.(?=\s|$)/)[0];
          const comma = /[,，](?=[^,，]*$)/.exec(text);          // "B) wait for Monday, A or B?"
          if (comma && (asks(text.slice(comma.index + 1)) || bareNames(text.slice(comma.index + 1)).length)) text = text.slice(0, comma.index);
        }
        return text.replace(/[\s,，;；。.(（]*(?:\b(?:or|and)|或者|还是|或|和)?[\s(（]*(?:\b(?:option|plan)|方案|选项)?[\s(（]*$/i, '').trim();
      });
      if (parts.every(text => text && text.length <= LONGEST)) return parts.map((text, i) => marks[i].name + '. ' + text);
      return [];
    }
    const quoted = /(?:reply|answer|say|type|respond|回复?|回答)[^.。\n"“「]{0,24}((?:["“「][^"“”「」\n]{1,40}["”」][^.。\n"“「]{0,12}){2,6})/i.exec(s);
    if (quoted) return [...quoted[1].matchAll(/["“「]([^"“”「」\n]+)["”」]/g)].map(hit => hit[1].trim());
    const zh = /一是([^，。；;]{2,60}).*?二是([^，。；;]{2,60})(?:.*?三是([^，。；;]{2,60}))?/.exec(s);
    return zh ? zh.slice(1).filter(Boolean) : bareNames(s);
  }

  // The last entry itself ends in the question mark: "A) one file or B) one zip?". Not "1. Done 2. Tested. Does this look right?"
  const OFFER = /(?:^|[\s,，;；:：(（])(?:[A-Fa-f]|[1-6])[ \t]*[)）.:：、=(（](?:[^.?!。？！]|\.(?=\S))*[?？]|[?？].*\b[A-F]\b/;

  const usable = options => (options.length >= MIN && options.length <= MAX && options.every(Boolean) &&
    new Set(options).size === options.length ? options : []);

  /** Can an open question below a list be about picking an entry? A numbered list is mostly a plan, so it has to say "one" or "where". */
  const picks = (run, words) => sentences(words).some(s => asks(s, true) && !YES_NO.test(s) && (run.style !== 'number' || NAMES_ONE.test(s)));

  /** The options of the one question a message asks, or [] when it asks nothing, or more than one thing. */
  function find(body) {
    const text = String(body || '');
    if (/lyra-question/i.test(text)) return [];
    const lines = proseLines(text);
    if (lines.length === 0 || NO_CHOICE.test(lines.join('\n'))) return [];
    const runs = findRuns(lines);
    const chosen = new Set();
    const loose = [];                // lines outside every list that ask, or that offer "A or B?"
    lines.forEach((line, i) => {
      // Inside a list only a sentence after the last entry can ask: "B. Wait. Which one?"
      const inside = runs.filter(run => i >= run.first && i <= run.last);
      const words = inside.length ? sentences(labelOf(line)?.rest ?? line).slice(1).join(' ') : line;
      if (ROW.test(line)) return;
      const firm = asks(words) || (/[?？]/.test(words) && bareNames(plain(words)).length > 0);
      if (!firm && !asks(words, true)) return;
      const last = asks(sentences(words).at(-1), true);                          // not "Shall I start? Here is what it does:"
      const ahead = !inside.length && /^[ \t]*#|[:：][*_ \t]*$/.test(line);       // a heading or "Pick one:" is about what follows
      const near = runs.map(run => ({ run, gap: Math.max(0, run.first - i, i - run.last) }))
        .filter(({ run, gap }) => gap <= NEAR[run.style] && (!inside.length || i === run.last) && (firm || (gap < 3 && run.n > 0 && (i < run.first ? last : picks(run, words))) || (gap < 2 && i < run.first && OPEN_BULLET.test(line))) &&
          !(run.last < i && (ahead || (!run.n && width(line) > OWN))))
        .sort((a, b) => a.gap - b.gap || RANK[a.run.style] - RANK[b.run.style])[0];
      if (near) chosen.add(near.run); else if (!inside.length && firm) loose.push(i);
    });
    if (chosen.size > 1) return [];
    if (chosen.size) {
      const [run] = chosen;
      const taken = new Set(run.items.map(item => item.line));
      // Two lettered lists are two questions, even when only one of them is worded like one.
      if (run.n && RANK[run.style] < 2 && runs.some(other => other !== run && other.style === run.style)) return [];
      if (run.items.filter(item => /[?？][*_)）\s]*$/.test(lines[item.line])).length * 2 >= run.items.length) return [];
      return usable(run.items.map(item => textOf(item, lines, taken)));
    }
    // No list: the options may stand in the text, in the asking line or next to it.
    lines.forEach((line, i) => { if (/[?？]/.test(line) && OFFER.test(line) && !loose.includes(i) && inline(line).length >= MIN) loose.push(i); });
    if (runs.length || !loose.length) return runs.length && loose.length ? usable(inline(lines[loose[0]])) : [];
    for (const i of loose.flatMap(at => [at, at - 1, at + 1])) {
      const options = lines[i] ? usable(inline(lines[i])) : [];
      if (options.length) return options;
    }
    return [];
  }

  // --- 2. The pills. Uses the board's own globals: S, $, h, FILES, nearBottom, focusComposer, enterThread. ----------

  let row = null;                    // the pills, first in the composer
  let options = [];
  let seen = { id: null, body: null, options: [] };
  let session = null;                // the sign-in the pills belong to
  let held = false;                  // Enter still down after a pick: its repeats must not type, or send with Ctrl

  /** The options of the newest message, if it is an agent's, unanswered, and has nothing to click of its own. */
  function current() {
    const c = S.conv, m = S.msgs.at(-1);
    if (!c || c.kind !== 'owner_agent' || c.read_only || c.id == null || S.msgsConvId !== c.id || S.win.hasAfter || !m) return [];
    if (m.sender?.kind !== 'agent' || m.state === 'cancelled' || m.widget || m.message_kind === 'compact_run' ||
        m.message_kind === 'widget_action' || m.comment_threads?.length) return [];
    if (S.optimistic.some(x => (x.conversation_id === c.id))) return [];
    if (seen.id !== m.id || seen.body !== m.body) seen = { id: m.id, body: m.body, options: find(m.body) };
    return seen.options;
  }

  /** Where an option already stands in the text, at the start of a line. The longest one wins. */
  function picked(text) {
    let best = null;
    options.forEach((option, i) => {
      for (let at = text.indexOf(option); at >= 0; at = text.indexOf(option, at + 1)) {
        const end = at + option.length;
        if ((at && text[at - 1] !== '\n') || /^\w\w/.test(text.slice(end - 1, end + 1))) continue;
        if (!best || option.length > options[best.i].length) best = { i, start: at, end };
        break;
      }
    });
    return best;
  }

  function mark() {
    const at = picked($('compose-body').value)?.i;
    pills().forEach((pill, i) => pill.setAttribute('aria-pressed', String(i === at)));
  }

  const pills = () => (row ? [...row.children] : []);

  /** Puts the option in the box, in place of an earlier pick; other text stays. As typing, so undo and the draft work. */
  function pick(option) {
    const box = $('compose-body');
    const text = box.value;
    const at = picked(text) || { start: text.length, end: text.length };
    const words = (at.i == null && text && !text.endsWith('\n') ? '\n' : '') + option;
    box.focus();
    if (text.slice(at.start, at.end) === words) { box.setSelectionRange(at.end, at.end); return; }
    box.setSelectionRange(at.start, at.end);
    if (!document.execCommand('insertText', false, words)) {
      box.setRangeText(words, at.start, at.end, 'end');
      box.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }

  function build() {
    const composer = $('composer');
    row = h('div', { id: 'quick-choices', class: 'quick-choices', role: 'group', 'aria-label': 'Quick choices, fill the message box' });
    composer.prepend(row);
    composer.addEventListener('input', () => { if (options.length) mark(); });
    composer.addEventListener('keydown', onKey, true);
    // A tap must not take the focus from the text first: on a phone the keyboard would close and open again.
    row.addEventListener('pointerdown', ev => { if (document.activeElement === $('compose-body')) ev.preventDefault(); });
  }

  // Up from the start of the text (or from the staged files) reaches the pills, Left and Right move, Down or Esc returns.
  function onKey(ev) {
    if (held && ev.repeat) { ev.preventDefault(); ev.stopPropagation(); return; }
    const all = pills(), i = all.indexOf(ev.target);
    held = i >= 0 && ev.key === 'Enter';
    if (!options.length || ev.isComposing || ev.keyCode === 229 || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    const box = $('compose-body');
    if (i < 0) {
      if (ev.key !== 'ArrowUp' || !row.getClientRects().length) return;
      const staged = $('compose-attachments');
      if (ev.target === box ? box.selectionEnd || S.mention.open || FILES?.controls(staged).length : !staged.contains(ev.target)) return;
      ev.preventDefault(); ev.stopPropagation();
      all[Math.max(0, all.findIndex(pill => pill.getAttribute('aria-pressed') === 'true'))].focus();
      return;
    }
    if (ev.key === 'ArrowUp') enterThread(ev);
    else if (ev.key === 'ArrowDown' || ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); focusComposer(); }
    else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
      ev.preventDefault();
      all[i + (ev.key === 'ArrowLeft' ? -1 : 1)]?.focus();
    }
  }

  /** The session ended: the page keeps nothing the agent wrote. */
  function wipe() {
    options = [];
    seen = { id: null, body: null, options: [] };
    row.replaceChildren();
    row.hidden = true;
  }

  /** After every repaint of the thread: show, change or remove the pills. */
  function sync() {
    const next = current();
    if (!row && !next.length) return;
    if (!row) build();
    if (session !== S.session) {
      session = S.session;
      session.signal.addEventListener('abort', wipe, { once: true });
    }
    if (next.length !== options.length || next.some((option, i) => option !== options[i])) {
      const box = $('messages');
      const stick = nearBottom(box) && S.conv?.mentionReadLimit == null;
      const focused = row.contains(document.activeElement);
      options = next;
      row.replaceChildren(...options.map(option => h('button', { type: 'button', class: 'qc-pill ctl-face', text: option,
        'data-tip': option, 'data-tip-clip': '', onclick: () => pick(option) })));
      row.scrollLeft = 0;
      row.hidden = !options.length;                                   // before anything below measures the composer
      if (focused) focusComposer();
      autoGrow();                                                     // the "new messages" pills stand on the composer
      if (stick) box.scrollTop = box.scrollHeight;
    }
    mark();
  }

  root.LyraQuickChoices = { find, sync };
})(typeof window !== 'undefined' ? window : globalThis);
