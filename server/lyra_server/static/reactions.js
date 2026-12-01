// Lyra reactions.js: message reaction pills and the quick actions on a bubble (Stage 5E).
// Rendering only: the rules (grouping, the viewer's own reaction, optimistic toggles) live in board.js.
//
//   LyraReactions.row(reactions, opts)   -> <div.rx-row> with one pill per emoji, or null when there are none
//       opts: { viewerId, canReact, onToggle(emoji) }; a pill is a toggle button (aria-pressed for the
//       viewer's own reaction, title listing who reacted); read-only threads get aria-disabled pills
//   LyraReactions.tools(opts)            -> <div.msg-tools> (quick emoji and "Message actions"), or null
//       opts: { canReact, menu, mine, emoji, onQuick(), onMore(event), moreIcon: Node }; where reacting is
//       refused but the message has a menu (menu: true, e.g. its ID in a read-only thread), only
//       "Message actions" is drawn
//   LyraReactions.paint(bubble, row, tools) -> swaps the row and tools in place (row before .msg-foot) and
//       keeps keyboard focus on the same pill or action
(function (root) {
  'use strict';

  var LB = root.LyraBoard;

  function el(tag, attrs, kids) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === 'class') e.className = v;
      else if (k === 'text') e.textContent = v;
      else e.setAttribute(k, v === true ? '' : String(v));
    });
    (kids || []).forEach(function (kid) { if (kid) e.appendChild(kid); });
    return e;
  }

  function row(reactions, opts) {
    var o = opts || {};
    var pills = LB.reactionPills(reactions, o.viewerId);
    if (!pills.length) return null;
    var can = !!o.canReact;
    var box = el('div', { class: 'rx-row', role: 'group', 'aria-label': 'Reactions' });
    pills.forEach(function (p) {
      var b = el('button', {
        type: 'button', class: 'rx-pill' + (p.mine ? ' is-mine' : ''), 'data-emoji': p.emoji,
        'aria-pressed': String(p.mine), 'aria-disabled': can ? null : 'true', 'data-tip': p.title,
        'aria-label': can ? p.label : p.emoji + ' ' + p.count + ', from ' + p.names.join(', '),
      }, [el('span', { class: 'rx-emoji', 'aria-hidden': 'true', text: p.emoji }),
        el('span', { class: 'rx-count tnum', 'aria-hidden': 'true', text: String(p.count) })]);
      // A <button> turns Enter and Space into a click, so one handler covers mouse, touch and keys.
      if (can && o.onToggle) b.addEventListener('click', function () { o.onToggle(p.emoji); });
      box.appendChild(b);
    });
    return box;
  }

  function tools(opts) {
    var o = opts || {};
    if (!o.canReact && !o.menu) return null;
    var quick = null;
    if (o.canReact) {
      var emoji = o.emoji || LB.QUICK_EMOJI;
      var say = o.mine ? 'Remove your ' + emoji : 'React with ' + emoji;
      quick = el('button', { type: 'button', class: 'msg-tool rx-quick', 'data-act': 'react',
        'aria-pressed': String(!!o.mine), 'aria-label': say, 'data-tip': say },
      [el('span', { 'aria-hidden': 'true', text: emoji })]);
      if (o.onQuick) quick.addEventListener('click', function () { o.onQuick(); });
    }
    var more = el('button', { type: 'button', class: 'msg-tool msg-more', 'data-act': 'more', 'aria-label': 'Message actions',
      'data-tip': 'Message actions', 'aria-haspopup': 'menu', 'aria-expanded': 'false' },
    [o.moreIcon || el('span', { 'aria-hidden': 'true', text: '…' })]);
    if (o.onMore) more.addEventListener('click', function (ev) { o.onMore(ev); });
    return el('div', { class: 'msg-tools' }, quick ? [quick, more] : [more]);
  }

  function direct(parent, cls) {
    for (var c = parent.firstElementChild; c; c = c.nextElementSibling) if (c.classList.contains(cls)) return c;
    return null;
  }

  function paint(bubble, nextRow, nextTools) {
    var active = document.activeElement;
    var oldRow = direct(bubble, 'rx-row');
    var oldTools = direct(bubble, 'msg-tools');
    var pillFocus = oldRow && oldRow.contains(active) ? active.getAttribute('data-emoji') : null;
    var toolFocus = oldTools && oldTools.contains(active) ? active.getAttribute('data-act') : null;
    if (oldRow && nextRow) bubble.replaceChild(nextRow, oldRow);
    else if (oldRow) bubble.removeChild(oldRow);
    else if (nextRow) bubble.insertBefore(nextRow, direct(bubble, 'msg-foot'));
    if (oldTools && nextTools) bubble.replaceChild(nextTools, oldTools);
    else if (oldTools) bubble.removeChild(oldTools);
    else if (nextTools) bubble.appendChild(nextTools);
    var target = null;
    if (pillFocus) {
      var pills = nextRow ? nextRow.querySelectorAll('.rx-pill') : [];
      for (var i = 0; i < pills.length; i++) if (pills[i].getAttribute('data-emoji') === pillFocus) target = pills[i];
      // The pill went away with the last reaction: the quick action takes the focus.
      if (!target && nextTools) target = nextTools.querySelector('.rx-quick');
    } else if (toolFocus && nextTools) {
      target = nextTools.querySelector('[data-act="' + toolFocus + '"]');
    }
    if (target) target.focus({ preventScroll: true });
    return target;
  }

  root.LyraReactions = { version: '1.0.0', row: row, tools: tools, paint: paint };
})(typeof window !== 'undefined' ? window : globalThis);
