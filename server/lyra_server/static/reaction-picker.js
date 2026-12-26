// Lyra reaction-picker.js: the full emoji picker for message reactions (Task #451), loaded on first use.
// It knows nothing about chats: the caller says which emoji the viewer already gave and what a pick does.
//
//   LyraReactionPicker.open({ anchor, at, user, composer, live(), mine(emoji), onPick(emoji), back() })
//       anchor: the footer's React button; at: a DOMRect to open beside instead (from the message menu)
//       user: whose recent emoji to show; composer: the picker never reaches past its bottom edge
//       live(): is this still the chat on screen; back(): the control that takes the focus afterwards
//   LyraReactionPicker.close(focusBack)     the caller closes it when its chat leaves the screen
//
// While this file loads, reactions.js counts a mouse press at once and a finger's when it ends: scrolling sends neither event.
(function (root) {
  'use strict';

  var doc = root.document;
  var KEY = 'lyra.rx.recent.';              // + the account, so each one keeps its own (also after signing out)
  var RECENT_MAX = 16;
  var QUICK = ['👍', '❤️', '😂', '🎉', '✅', '👀', '🙏', '🔥'];
  // Emoji 12 and older only, so nothing shows as an empty box on an older system. Keywords in English and Chinese.
  var DATA = [
    ['Smileys', '😀 grin happy 开心|😄 smile happy 笑|😁 beam grin 嘻嘻|😅 sweat phew 汗|🤣 rofl laugh 笑翻|😂 joy laugh tears 笑哭|🙂 slight smile 微笑|😉 wink 眨眼|😊 blush smile 害羞|😇 angel innocent 天使|🥰 love hearts 喜欢|😍 heart eyes love 爱|🤩 star struck wow 哇|😘 kiss 亲|😋 yum tasty 好吃|😜 tongue joke 调皮|🤪 zany silly 疯|🤗 hug 抱抱|🤭 giggle oops 偷笑|🤫 quiet shh 嘘|🤔 think hmm 思考|🤐 zip secret 闭嘴|🤨 eyebrow doubt 怀疑|😐 neutral meh 无语|😶 speechless 沉默|😏 smirk 坏笑|😒 unamused 不爽|🙄 eye roll 白眼|😬 grimace awkward 尴尬|😌 relieved calm 放松|😔 sad pensive 失落|😴 sleep tired 睡|😷 mask sick 口罩|🤯 mind blown 震惊|🥳 party celebrate 庆祝|😎 cool sunglasses 酷|🤓 nerd study 学霸|🧐 inspect monocle 审视|😕 confused 困惑|😮 wow open mouth 惊讶|😳 flushed 脸红|🥺 please puppy 求|😢 cry sad 哭|😭 sob cry 大哭|😱 scream shock 吓|😤 huff proud 哼|😡 angry mad 生气|🤬 swear angry 骂|🤡 clown 小丑|👻 ghost 鬼|🤖 robot bot agent 机器人|🥱 yawn bored 困|🤦 facepalm 捂脸|🤷 shrug dunno 不知道|🙃 upside down 倒|😞 disappointed 失望'],
    ['Gestures', '👍 thumbs up yes like 赞 好|👎 thumbs down no 踩 不好|👌 ok perfect 可以|✌️ victory peace 耶|🤞 fingers crossed luck 好运|🤟 love you 爱你|🤙 call me 打电话|👈 left point 左|👉 right point 右|👆 up point 上|👇 down point 下|☝️ one point 一|✋ stop hand high five 停|👋 wave hello bye 你好 再见|🤚 raised hand 举手|🖖 vulcan 瓦肯|👏 clap bravo 鼓掌|🙌 raise hooray 万岁|👐 open hands 张手|🤲 palms 捧|🤝 handshake deal 合作|🙏 thanks please pray 谢 感谢|✍️ write 写|💪 strong muscle 加油|👊 fist bump 拳|✊ fist 坚持|🤛 left fist 碰拳|🤜 right fist 碰拳|🤏 pinch tiny 一点点|🙋 hand me 我|🙇 bow sorry 抱歉|🙅 no way 不行'],
    ['Work', '🎉 party tada celebrate 庆祝|🎊 confetti celebrate 庆祝|🎈 balloon 气球|🎁 gift 礼物|🎂 cake birthday 生日|🏆 trophy win 冠军|🥇 gold first 第一|🏅 medal 奖牌|🚀 rocket ship launch 上线 发布|🔥 fire hot 火|✨ sparkles new 闪亮|⭐ star 星|🌟 glowing star 星|💫 dizzy 晕|💯 hundred perfect 满分|🎯 target goal 目标|💡 idea bulb 想法|🧠 brain smart 脑|🔍 search look 搜索|📌 pin 图钉|📎 paperclip attach 附件|📝 memo note 笔记|📚 books read 书|📊 chart data 图表|📈 up growth 上涨|📉 down drop 下跌|📅 calendar date 日历|⏰ alarm time 闹钟|⏳ waiting hourglass 等待|💻 laptop code 电脑 代码|🐛 bug 虫|🔧 wrench fix 修|🛠️ tools build 工具|🧪 test tube experiment 实验 测试|🔬 microscope research 研究|🚢 ship 发布 船|🔒 lock secure 锁|🔑 key 钥匙|🔔 bell notify 通知|📣 announce megaphone 公告|☕ coffee break 咖啡|🍻 beers cheers 干杯|🍕 pizza 披萨|🍰 cake 蛋糕|🌱 seedling grow 成长|🌈 rainbow 彩虹|☀️ sun morning 早|🌙 moon night 晚安'],
    ['Symbols', '❤️ heart love 心 爱|🧡 orange heart 心|💛 yellow heart 心|💚 green heart 心|💙 blue heart 心|💜 purple heart 心|🖤 black heart 心|🤍 white heart 心|💖 sparkling heart 心|💔 broken heart 心碎|💕 two hearts 心|❣️ heart exclamation 心|✅ check done yes agree 同意 完成|☑️ checkbox tick 勾|✔️ tick check 对|❌ cross no wrong 错 不|⛔ no entry stop 禁止|🚫 prohibited 禁止|⚠️ warning careful 警告 注意|❓ question 问|❗ exclamation important 重要|⁉️ what 什么|➕ plus add 加|➖ minus 减|♻️ recycle reuse 回收|🔄 refresh sync retry 重试|🟢 green go 绿|🟡 yellow wait 黄|🔴 red stop 红|🔵 blue 蓝|⬆️ up 上|⬇️ down 下|➡️ right next 下一步|👀 eyes look watching 看|💬 comment talk 讨论|💤 sleep zzz 睡|💥 boom crash 爆炸|🆗 ok 好|🆕 new 新|⏸️ pause hold 暂停']
  ].map(function (c) {
    return { name: c[0], items: c[1].split('|').map(function (s) {
      var i = s.indexOf(' ');
      return { e: s.slice(0, i), k: s.slice(i + 1) };
    }) };
  });
  var BY = {};
  DATA.forEach(function (c) { c.items.forEach(function (x) { BY[x.e] = x; }); });
  var W = 336, H = 404, TOUCH_W = 392, TOUCH_H = 460, GAP = 6, EDGE = 8;
  var state = null;

  function el(tag, attrs, kids) {
    var n = doc.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (attrs[k] == null) return;
      if (k === 'text') n.textContent = attrs[k]; else if (k === 'class') n.className = attrs[k]; else n.setAttribute(k, attrs[k]);
    });
    (kids || []).forEach(function (x) { if (x) n.appendChild(x); });
    return n;
  }

  function recent() {
    try { return JSON.parse(root.localStorage.getItem(KEY + state.o.user) || '[]').filter(function (e) { return BY[e]; }).slice(0, RECENT_MAX); }
    catch (_e) { return []; }
  }
  function remember(e) {
    var list = [e].concat(recent().filter(function (x) { return x !== e; })).slice(0, RECENT_MAX);
    try { root.localStorage.setItem(KEY + state.o.user, JSON.stringify(list)); } catch (_e) { /* private mode */ }
  }

  // Whole words first, then the start of a word, then anywhere (Chinese keywords have no spaces to rely on).
  function find(q) {
    q = q.trim().toLowerCase();
    var out = [];
    Object.keys(BY).forEach(function (e) {
      var words = BY[e].k.split(' '), best = 9;
      if (e === q) best = 0;
      words.forEach(function (w) { best = Math.min(best, w === q ? 0 : w.indexOf(q) === 0 ? 1 : w.indexOf(q) > 0 && q.length > 1 ? 2 : 9); });
      if (best < 9) out.push([best, out.length, e]);
    });
    return out.sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; }).map(function (x) { return x[2]; });
  }

  function cell(e) {
    var on = !!state.o.mine(e), name = BY[e].k.split(' ').slice(0, 2).join(' ').replace(/[^\x20-\x7e]/g, '').trim() || BY[e].k;
    var b = el('button', { type: 'button', class: 'rp-cell', tabindex: '-1', 'data-emoji': e, 'aria-pressed': String(on),
      'aria-label': name, 'data-tip': on ? 'Remove your ' + e : name, text: e });
    b.addEventListener('click', function () { pick(e); });
    return b;
  }
  function section(name, list) {
    return el('section', { class: 'rp-sec', 'data-sec': name, 'aria-label': name },
      [el('h4', { text: name }), el('div', { class: 'rp-grid' }, list.map(cell))]);
  }

  function pick(e) {
    var o = state.o, on = o.live();
    if (on) remember(e);
    close(on);
    if (on) o.onPick(e);                                 // never a reaction in a chat that is no longer on screen
  }

  function draw(q) {
    var s = state, r = recent();
    s.box.classList.toggle('is-search', !!q);
    if (q) {
      var hits = find(q);
      s.body.replaceChildren(hits.length ? el('div', { class: 'rp-grid' }, hits.map(cell))
        : el('p', { class: 'rp-none', text: 'No emoji for \u201c' + q + '\u201d' }));
    } else {
      s.body.replaceChildren.apply(s.body, (r.length ? [section('Recent', r)] : []).concat(DATA.map(function (c) {
        return section(c.name, c.items.map(function (x) { return x.e; }));
      })));
    }
    s.body.scrollTop = 0;
    spy();
  }

  // The tabs follow the scroll, and a tab scrolls to its section.
  function spy() {
    if (!state) return;                                  // the last scroll of a picker that has just closed
    var top = state.body.getBoundingClientRect().top + 24, cur = null;
    state.body.querySelectorAll('.rp-sec').forEach(function (x) { if (!cur || x.getBoundingClientRect().top <= top) cur = x; });
    state.top = cur && cur.querySelector('.rp-cell');
    state.tabs.querySelectorAll('button').forEach(function (b) {
      b.setAttribute('aria-current', String(!!cur && b.textContent === cur.dataset.sec));
    });
  }

  function cells() { return Array.from(state.box.querySelectorAll('.rp-cell')).filter(function (x) { return x.getClientRects().length; }); }

  // Arrow keys follow what is on screen, so the quick row, sections and short last rows all line up.
  function step(from, key) {
    var all = cells(), a = from.getBoundingClientRect(), ax = a.left + a.width / 2;
    if (key === 'ArrowRight' || key === 'ArrowLeft') return all[all.indexOf(from) + (key === 'ArrowRight' ? 1 : -1)] || null;
    var best = null, score = 1e9, down = key === 'ArrowDown';
    all.forEach(function (x) {
      var r = x.getBoundingClientRect(), dy = down ? r.top - a.top : a.top - r.top;
      if (dy < 4) return;
      var v = dy * 100 + Math.abs(r.left + r.width / 2 - ax);
      if (v < score) { score = v; best = x; }
    });
    return best;
  }

  // While the picker is open the keyboard is its own: this runs before every board shortcut and lets none of them
  // see a key. Ctrl and Cmd combinations still reach the board and the browser.
  function onKey(ev) {
    var s = state, t = ev.target, ime = ev.isComposing || ev.keyCode === 229;     // 229: the key that ends one in Safari
    if (ev.key === 'Escape' && !ime) { ev.preventDefault(); ev.stopPropagation(); close(true); return; }
    // Pressed and let go of elsewhere, the React button keeps the focus (in Safari its message does): still the picker's keys.
    if (ev.ctrlKey || ev.metaKey || !s.box.contains(t) && t !== doc.body && !t.contains(button(s.o))) return;
    ev.stopPropagation();
    if (ev.key === 'Tab') { ev.preventDefault(); return; }
    if (ime || ev.altKey) return;
    if (t === s.input) {
      if (ev.key !== 'ArrowDown' && ev.key !== 'Enter') return;
      var first = cells()[0];
      ev.preventDefault();
      if (first && ev.key === 'ArrowDown') first.focus({ preventScroll: true });
      else if (first && s.input.value.trim()) pick(first.dataset.emoji);
    } else if (/^Arrow/.test(ev.key)) {
      ev.preventDefault();
      // From a tab or the picker itself, the arrows enter the emoji at the section on screen.
      var to = t.classList.contains('rp-cell') ? step(t, ev.key) : s.top || cells()[0];
      if (to) { to.focus({ preventScroll: true }); to.scrollIntoView({ block: 'nearest' }); }
      else if (ev.key === 'ArrowUp') s.input.focus({ preventScroll: true });
    } else if (ev.key.length === 1 && ev.key !== ' ') s.input.focus({ preventScroll: true });   // typing searches
  }

  // What the person can see: on a phone the keyboard covers the bottom of the page.
  function view() {
    var v = root.visualViewport;
    return v && Math.abs(v.scale - 1) < .01 ? { top: v.offsetTop, bottom: v.offsetTop + v.height } : { top: 0, bottom: root.innerHeight };
  }

  // A bottom sheet on phones, upright or on their side; beside the message anywhere else.
  function place(ev) {
    var s = state, b = s.box, v = view(), room = v.bottom - v.top;
    // Opened, turned, or more room than before (the message box's keyboard went away). This picker's own keyboard
    // only takes room away for a while, so it changes neither the look nor the side.
    if (s.width !== root.innerWidth || room > s.room + 1 || ev && ev.type === 'lyra:kb' && doc.activeElement !== s.input) {
      s.width = root.innerWidth; s.room = Math.max(room, s.room || 0);
      s.touch = root.matchMedia('(hover: none), (pointer: coarse)').matches;
      s.sheet = root.matchMedia('(width < 640px), (pointer: coarse) and (height < 500px)').matches;
      b.classList.toggle('is-sheet', s.sheet);
      b.classList.toggle('is-touch', s.sheet || s.touch);
      s.scrim.classList.toggle('is-dim', s.sheet);
      s.tall = root.innerHeight < 500 ? root.innerHeight - EDGE : Math.round(root.innerHeight * .62);
      b.style.cssText = '';
      if (!s.sheet) beside(v);
    }
    if (s.sheet) {
      var baseH = Math.max(root.innerHeight || 0, doc.documentElement ? doc.documentElement.clientHeight : 0);
      b.style.bottom = Math.max(0, baseH - v.bottom) + 'px';
      b.style.height = Math.max(96, Math.min(s.tall, room - (room < 500 ? EDGE : 48))) + 'px';
    } else {
      var h = Math.min(s.high, room - 2 * EDGE);
      b.style.height = h + 'px';
      b.style.top = Math.max(v.top + EDGE, Math.min(s.y, v.bottom - EDGE - h)) + 'px';
    }
    b.classList.toggle('is-short', b.offsetHeight < 300);
  }

  // The React button as it is now: a redrawn thread has a new one.
  function button(o) {
    var b = o.anchor && !o.anchor.isConnected && o.back();
    return b && b.classList.contains('rx-add') ? b : o.anchor;
  }

  // Below the button when the whole picker fits there, else above it; never past the composer.
  function beside(v) {
    var s = state, o = s.o, comp = o.composer && o.composer.getClientRects().length ? o.composer.getBoundingClientRect().bottom : v.bottom;
    var full = s.touch ? TOUCH_H : H, w = s.touch ? TOUCH_W : W, edge = Math.min(comp, v.bottom) - EDGE;
    var r = o.at || button(o).getBoundingClientRect();
    var below = edge - r.bottom - GAP, above = r.top - GAP - EDGE - v.top, up = !o.at && below < full && above > below;
    s.high = Math.min(full, Math.max(160, o.at ? edge - EDGE - v.top : up ? above : below));
    s.y = Math.round(o.at ? Math.min(r.top, edge - s.high) : up ? r.top - GAP - s.high : r.bottom + GAP);
    s.box.style.left = Math.round(Math.max(EDGE, Math.min(r.left, root.innerWidth - w - EDGE))) + 'px';
  }

  function outside(ev) {
    var s = state, t = ev.target, b = button(s.o);
    // Safari gives the focus of a clicked button to its message: that is this button being pressed, not a step outside.
    if (!s.box.contains(t) && !s.scrim.contains(t) && !(b && (b.contains(t) || ev.type === 'focusin' && t.contains(b)))) close(false);
  }
  function left() {                                      // a click inside a widget's frame tells this page nothing else
    root.setTimeout(function () { if (state && doc.activeElement && doc.activeElement.tagName === 'IFRAME') close(false); }, 0);
  }
  function gone() { close(false); }

  // Every listener of an open picker, in one place so closing drops them all.
  function listen(on) {
    var f = on ? 'addEventListener' : 'removeEventListener';
    root[f]('keydown', onKey, true);
    doc[f]('pointerdown', outside, true);
    doc[f]('focusin', outside);
    root[f]('blur', left);
    root[f]('resize', place);
    root[f]('lyra:kb', place);                           // app.js: iOS's keyboard, which leaves the page's size alone
    root[f]('lyra:zoom-change', gone);
  }

  function open(o) {
    var again = state && o.anchor && button(state.o) === o.anchor;
    close(false);
    if (again) return;                                   // the same button closes what it opened
    var input = el('input', { type: 'search', class: 'rp-search', placeholder: 'Search emoji', 'aria-label': 'Search emoji',
      autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', enterkeyhint: 'done' });
    var quick = el('div', { class: 'rp-quick', role: 'group', 'aria-label': 'Quick reactions' });
    var tabs = el('nav', { class: 'rp-tabs', 'aria-label': 'Emoji categories' });
    var body = el('div', { class: 'rp-body' });
    // Focusable, so a click on a heading or a tap on any part keeps the keyboard in here.
    var box = el('div', { class: 'rx-picker', role: 'dialog', 'aria-label': 'Add a reaction', popover: 'manual', tabindex: '-1' },
      [el('div', { class: 'rp-handle', 'aria-hidden': 'true' }), input, quick, tabs, body]);
    var scrim = el('div', { class: 'rp-scrim', popover: 'manual' });
    state = { o: o, box: box, input: input, tabs: tabs, body: body, scrim: scrim };
    QUICK.forEach(function (e) { quick.appendChild(cell(e)); });
    (recent().length ? ['Recent'] : []).concat(DATA.map(function (c) { return c.name; })).forEach(function (n) {
      var b = el('button', { type: 'button', tabindex: '-1', text: n });
      b.addEventListener('click', function () {
        var x = body.querySelector('[data-sec="' + n + '"]');
        body.scrollTop += x.getBoundingClientRect().top - body.getBoundingClientRect().top;
        spy();
      });
      tabs.appendChild(b);
    });
    doc.body.append(scrim, box);
    // Where a finger can be used, the scrim takes the whole tap outside, so it never reaches what is under it.
    if (root.matchMedia('(any-pointer: coarse), (width < 640px)').matches) scrim.showPopover();
    scrim.addEventListener('click', gone);
    box.showPopover();
    draw('');
    place();
    input.addEventListener('input', function () { draw(input.value.trim()); });
    body.addEventListener('scroll', spy, { passive: true });
    if (o.anchor) o.anchor.setAttribute('aria-expanded', 'true');
    // Touch: the keyboard stays down until the person taps the search box.
    (state.touch ? box : input).focus({ preventScroll: true });
    listen(true);
  }

  function close(focus) {
    if (!state) return;
    var s = state;
    state = null;
    listen(false);
    s.box.remove(); s.scrim.remove();
    var b = button(s.o);
    if (b) b.setAttribute('aria-expanded', 'false');
    var to = focus === true && s.o.back();
    if (!to) return;
    to.focus({ preventScroll: true });
    root.addEventListener('keydown', rest, true);
    root.addEventListener('keyup', rest, true);
  }

  // The rest of a held key (the Enter that picked, the Escape that closed) is not for what has the focus now:
  // it would open the picker again, or react from the message's menu.
  function rest(ev) {
    if (ev.type === 'keydown' && ev.repeat) { ev.preventDefault(); ev.stopPropagation(); return; }
    root.removeEventListener('keydown', rest, true);
    root.removeEventListener('keyup', rest, true);
  }

  root.LyraReactionPicker = { open: open, close: close, find: find, data: DATA };
})(window);
