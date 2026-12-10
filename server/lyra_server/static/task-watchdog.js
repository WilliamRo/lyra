// Lyra task-watchdog.js: the stall watchdog controls in the task and project forms (Task #260).
// Lazy: loads only when one of those forms opens for someone the server lets change the watchdog
// (the Owner, a Consul or the project PM). A form only sends the fields its viewer changed.
(function (root) {
  'use strict';

  var CHOICES = [[600, '10 min'], [900, '15 min'], [1800, '30 min'], [3600, '1 hour'], [7200, '2 hours']];
  var MAX_NUDGES = 2;

  function el(tag, cls, text, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    for (var k in (attrs || {})) n.setAttribute(k, attrs[k]);
    return n;
  }

  // The board's switch: a button with role="switch" (Space and Enter toggle it, like every button).
  function switchRow(label, hint, on, onChange) {
    var b = el('button', 'control-switch-row wd-switch', null, { type: 'button', role: 'switch', 'aria-checked': String(on) });
    var text = el('span', 'wd-switch-text');
    text.append(el('span', null, label), el('small', null, hint));
    b.append(text, el('span', 'notify-switch', null, { 'aria-hidden': 'true' }));
    b.addEventListener('click', function () {
      var next = b.getAttribute('aria-checked') !== 'true';
      b.setAttribute('aria-checked', String(next));
      onChange(next);
    });
    return b;
  }

  function chip(state, enabled) {
    var s = !enabled ? 'off' : state === 'tripped' ? 'tripped' : state === 'nudged' ? 'nudged' : 'on';
    var label = { off: 'Off', on: 'On', nudged: 'Nudged', tripped: 'Stalled' }[s];
    return { cls: 'wd-chip is-' + s, text: label };
  }

  function note(st, enabled) {
    if (!enabled) return 'Off. Lyra never nudges this task.';
    if (st && st.enabled && st.state === 'tripped') {
      var n = st.nudges || 0;
      return 'Stopped after ' + n + (n === 1 ? ' nudge' : ' nudges') + '. ' +
        (st.needs_you ? 'The task is in your Needs you until someone acts.' : 'Dismissed from Needs you; any activity resets it.');
    }
    if (st && st.enabled && st.state === 'nudged') {
      return 'Nudge ' + st.nudges + ' of ' + MAX_NUDGES + ' sent. Any message, progress or task edit resets it.';
    }
    return 'First it mentions the active worker, then a Consul. After two nudges it stops and puts the task in your Needs you.';
  }

  // st: the task's `watchdog` view, or for a new task { enabled: <project default>, idle_sec: 900 }.
  function mountTask(slot, st) {
    var orig = { enabled: !!(st && st.enabled), idle: (st && st.idle_sec) || 900 };
    var cur = { enabled: orig.enabled, idle: orig.idle };
    slot.replaceChildren();
    slot.setAttribute('aria-labelledby', 'tf-wd-title');
    var head = el('div', 'wd-head');
    var badge = el('span');
    head.append(el('h3', null, 'Stall watchdog', { id: 'tf-wd-title' }), badge);
    var select = el('select', null, null, { id: 'tf-wd-idle' });
    CHOICES.forEach(function (c) {
      var o = el('option', null, c[1], { value: String(c[0]) });
      if (c[0] === cur.idle) o.selected = true;
      select.append(o);
    });
    var after = el('label', 'wd-after');
    after.append(document.createTextNode('Quiet for'), select, document.createTextNode('with no messages or progress'));
    var text = el('p', 'wd-note');
    function sync() {
      var c = chip(st && st.state, cur.enabled);
      badge.className = c.cls;
      badge.textContent = c.text;
      select.disabled = !cur.enabled;
      after.classList.toggle('is-off', !cur.enabled);
      // A local change previews the plain on/off wording; the saved state wording returns with the saved value.
      text.textContent = cur.enabled === orig.enabled ? note(st, cur.enabled) : note(null, cur.enabled);
    }
    select.addEventListener('change', function () { cur.idle = Number(select.value); });
    slot.append(head,
      switchRow('Nudge the team when this task goes quiet', 'Owner, Consuls and the project PM can change this.', cur.enabled,
        function (on) { cur.enabled = on; sync(); }),
      after, text);
    sync();
    return {
      fields: function () {
        var out = {};
        if (cur.enabled !== orig.enabled) out.watchdog_enabled = cur.enabled;
        if (cur.idle !== orig.idle) out.watchdog_idle_sec = cur.idle;
        return out;
      },
    };
  }

  function mountProject(slot, st) {
    var orig = !!(st && st.enabled);
    var cur = orig;
    slot.replaceChildren();
    slot.setAttribute('aria-label', 'Stall watchdog default');
    slot.append(switchRow('New tasks start with the stall watchdog on', 'Each task can still be switched in its own form.', cur,
      function (on) { cur = on; }));
    return {
      fields: function () { return cur !== orig ? { watchdog_default: cur } : {}; },
    };
  }

  // Needs you: hide a stalled task's card. The fuse stays tripped until real activity resets it (server side).
  function dismiss(task) {
    return root.api('POST', '/api/v1/tasks/' + task.id + '/watchdog/dismiss', {}).then(function () {
      task.watchdog.needs_you = false;
    }, function (e) {
      if (e.status === 409) task.watchdog.needs_you = false;
      else if (e.name !== 'AbortError') root.toast(e.message, 'bad');
    }).then(function () {
      root.renderNeeds();
      root.schedule({ board: true });
    });
  }

  root.LyraTaskWatchdog = { mountTask: mountTask, mountProject: mountProject, dismiss: dismiss, CHOICES: CHOICES };
})(window);
