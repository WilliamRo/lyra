// Lyra reactions.js: message reaction pills, the footer's React button and the menu's quick row (Task #451).
// Rendering only: the rules (grouping, the viewer's own reaction, optimistic toggles) live in board.js.
//
//   row(reactions, { viewerId, canReact, onToggle(emoji) }) -> <div.rx-row>, a toggle button per emoji (disabled when
//       the thread is read-only), or null when there are none
//   foot({ icon, onOpen(button) }) -> the footer's React button
//   strip({ reactions, viewerId, icon, onPick(emoji), onMore() }) -> the message menu's first row
//   paint(bubble, row) -> swaps the row in place (before .msg-foot); focus stays on the same pill
//   openPicker(opts), closePicker() -> the full picker, reaction-picker.js, loaded on first use. opts: what its open()
//       takes, plus row(): the message's element now, for a failed load's note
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
        'aria-label': can ? p.label : p.emoji + ' ' + p.count + ', from ' + p.who,
      }, [el('span', { class: 'rx-emoji', 'aria-hidden': 'true', text: p.emoji }),
        el('span', { class: 'rx-count tnum', 'aria-hidden': 'true', text: String(p.count) })]);
      // A <button> turns Enter and Space into a click, so one handler covers mouse, touch and keys.
      if (can && o.onToggle) b.addEventListener('click', function () { o.onToggle(p.emoji); });
      box.appendChild(b);
    });
    return box;
  }

  // The footer's React button, beside Reply. Pointing at it or touching it fetches the picker ahead of the click.
  function foot(opts) {
    var b = el('button', { type: 'button', class: 'quiet rx-add ctl-face is-compact', 'data-act': 'react',
      'aria-label': 'Add a reaction', 'data-tip': 'Add a reaction', 'aria-haspopup': 'dialog', 'aria-expanded': 'false' }, [opts.icon]);
    ['pointerenter', 'pointerdown', 'focus'].forEach(function (type) { b.addEventListener(type, prefetch); });
    b.addEventListener('click', function () { opts.onOpen(b); });
    return b;
  }

  // The message menu's first row: six quick emoji and "More reactions". Left and Right move inside it.
  function strip(opts) {
    var box = el('div', { class: 'rx-strip', role: 'group', 'aria-label': 'React' });
    LB.QUICK_EMOJIS.forEach(function (e, i) {
      var on = LB.hasReacted(opts.reactions, opts.viewerId, e);
      var b = el('button', { type: 'button', role: 'menuitemcheckbox', 'aria-checked': String(on), tabindex: i ? '-1' : '0',
        'data-emoji': e, 'aria-label': (on ? 'Remove your ' : 'React with ') + e, text: e });
      b.addEventListener('click', function () { opts.onPick(e); });
      box.appendChild(b);
    });
    var more = el('button', { type: 'button', role: 'menuitem', class: 'rx-more', tabindex: '-1', 'data-act': 'more-reactions',
      'aria-label': 'More reactions', 'data-tip': 'More reactions' }, [opts.icon]);
    more.addEventListener('pointerenter', prefetch);
    more.addEventListener('click', opts.onMore);
    box.appendChild(more);
    box.addEventListener('keydown', function (ev) {
      var step = ev.key === 'ArrowRight' ? 1 : ev.key === 'ArrowLeft' ? -1 : 0;
      if (!step) return;
      ev.preventDefault(); ev.stopPropagation();
      var all = Array.from(box.children).filter(function (x) { return x.getClientRects().length; });
      var i = all.indexOf(document.activeElement), to = all[(i + step + all.length) % all.length];
      all.forEach(function (x) { x.tabIndex = x === to ? 0 : -1; });
      to.focus({ preventScroll: true });
    });
    return box;
  }

  function direct(parent, cls) {
    for (var c = parent.firstElementChild; c; c = c.nextElementSibling) if (c.classList.contains(cls)) return c;
    return null;
  }

  function paint(bubble, nextRow) {
    var active = document.activeElement;
    var oldRow = direct(bubble, 'rx-row'), foot = direct(bubble, 'msg-foot');
    var had = oldRow && oldRow.contains(active) ? active.getAttribute('data-emoji') : null;
    if (oldRow) oldRow.remove();
    if (nextRow) bubble.insertBefore(nextRow, foot);
    if (!had) return;
    var back = nextRow && Array.from(nextRow.children).find(function (x) { return x.getAttribute('data-emoji') === had; });
    // The pill went away with its last reaction: the footer's React button takes the focus.
    back = back || foot.querySelector('.rx-add');
    (back || bubble.parentNode).focus({ preventScroll: true });
  }

  // --- the full picker -------------------------------------------------------------------------
  var wanted = 0, tried = false;

  // A key (not its repeats), press or typed text (blur: into a widget) counts too, so a slow load opens nothing stale.
  function next(ev) { return wanted += ev && ev.repeat ? 0 : 1; }

  function prefetch() {
    if (tried || !root.LyraLazy || root.LyraLazy.isSaveData()) return;
    tried = true;                           // once: a click tries again and says so when it fails
    root.LyraLazy.load('reaction-picker').catch(function () {});
  }

  function openPicker(o) {
    var mine = next(), b = o.anchor;
    ['keydown', 'pointerdown', 'input', 'blur'].forEach(function (type) { root.addEventListener(type, next, type !== 'blur'); });
    if (b) b.setAttribute('aria-busy', 'true');
    root.LyraLazy.load('reaction-picker').then(function () {
      if (b) b.removeAttribute('aria-busy');
      if (mine === wanted && o.live()) root.LyraReactionPicker.open(o);
    }, function (err) {
      if (b) b.removeAttribute('aria-busy');
      if (o.live()) failed(o, err, mine === wanted);
    });
  }

  function closePicker() {
    next();
    if (root.LyraReactionPicker) root.LyraReactionPicker.close(false);
  }

  // The picker did not load: say so in that message's footer, with the way on.
  function failed(o, err, waited) {
    var row = o.row(), box = row && row.querySelector(':scope > .bubble > .msg-foot');
    if (!box) return;
    var old = box.querySelector('.rx-fail'), skew = err && err.code === 'version_skew';
    if (old) old.remove();
    var retry = el('button', { type: 'button', class: 'quiet ctl-face is-compact', text: skew ? 'Reload' : 'Retry' });
    var note = el('span', { class: 'rx-fail', role: 'alert' },
      [el('span', { text: skew ? 'Lyra was updated.' : 'Emoji didn\u2019t load.' }), retry]);
    retry.addEventListener('click', function () {
      if (skew) { root.location.reload(); return; }
      var held = note.contains(document.activeElement);
      note.remove();
      if (held && o.back()) o.back().focus({ preventScroll: true });
      openPicker(o);
    });
    box.appendChild(note);
    if (waited && (!o.anchor || document.activeElement === document.body)) retry.focus({ preventScroll: true });
    note.scrollIntoView({ block: 'nearest' });
  }

  root.LyraReactions = { version: '2.0.0', row: row, foot: foot, strip: strip, paint: paint,
    openPicker: openPicker, closePicker: closePicker };
})(typeof window !== 'undefined' ? window : globalThis);
