// Load the picker and its dropdown helper only for a manual request.
(function () {
  'use strict';
  const agentName = a => a.display_name || 'Agent';
  window.LyraScreenStart = function (options, preferred, start, setup) {
    if (!options.length) return toast('No Senator or Consul is available.');
    const select = h('select', { 'aria-label': 'Guide' },
      options.map(a => h('option', { value: a.id, selected: a.id === preferred?.id, text: agentName(a) })));
    const dialog = h('dialog', { class: 'sheet screen-start', 'aria-label': 'Share this tab' },
      h('h2', { text: 'Share this tab' }), select,
      h('p', { text: 'Your guide can open pages, see page IDs and suggest drafts in this tab. Your typing stays private. Only you can send.' }),
      h('button', { type: 'button', class: 'access-link quiet', text: 'Full access settings', onclick() {
        dialog.close();
        setup(Number(select.value));
      } }, icon('chevron')),
      h('div', {}, h('button', { type: 'button', class: 'ctl-face', text: 'Cancel', onclick: () => dialog.close() }),
        h('button', { type: 'button', class: 'primary solid ctl-face', text: 'Start for 30 min', onclick() {
          dialog.close();
          start(Number(select.value));
        } })));
    document.body.append(dialog);
    dialog.addEventListener('close', () => dialog.remove(), { once: true });
    dialog.showModal();
  };
})();

// The Owner can manage eligibility and stop a different tab without ever
// receiving its writer capability. Display only the server's metadata.
window.LyraScreenStart.access = async function (view, preferred, current, start, check, settled) {
  if (S.role !== 'owner' || $('access-drawer')) return;
  const path = '/api/v1/screen/';
  const unified = !!S.board.settings?.screen_live;  // Task #561: one grant for a tab, so only the history is left here.
  const dialog = h('dialog', { id: 'access-drawer', class: 'drawer-sheet', 'aria-labelledby': 'access-title' });
  const title = h('h2', { id: 'access-title' }), sub = h('small');
  const privacy = h('div', { class: 'fa-privacy' }, icon('info', 16),
    'Activity only. Unsent draft text is never saved in this history.');
  const body = h('div', { class: 'fa-scroll scroll' });
  const foot = h('footer');
  const button = (cls, label, run, ...kids) => h('button', {
    class: cls, type: 'button', 'aria-label': label, onclick: run,
  }, kids.length ? kids : label);
  dialog.append(h('header', {}, h('div', {}, title, sub),
    button('quiet ctl-face is-icon', 'Close', () => dialog.close(), icon('close', 19))), privacy, body, foot);
  document.body.append(dialog);
  const session = S.session;
  const valid = () => dialog.isConnected && session === S.session && S.role === 'owner';
  dialog.addEventListener('close', () => dialog.remove(), { once: true });
  dialog.addEventListener('click', e => {
    if (e.target === dialog && e.clientX < dialog.getBoundingClientRect().left) dialog.close();
  });
  let senators, active, events = [], next, busy = false, refresh;
  dialog.addEventListener('accesschange', () => {
    if (!dialog.open) return;
    if (busy) refresh = true;
    else load();
  });
  function person(id, access = senators.find(a => a.id === id)) {
    // The roster supplies the portrait, role and retirement status. Access owns identity and permissions.
    const profile = agentById(id);
    return access ? { ...profile, ...access } : profile || { id, display_name: 'Former senator' };
  }
  const face = a => avatar({ ...a, kind: 'agent' }, 'sm', { status: null });
  const who = (a, detail) => h('div', { class: 'fa-person' },
    h('b', { text: a.display_name }), h('small', { text: detail }));
  const time = stamp => new Date(1000 * stamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  const day = stamp => new Date(1000 * stamp).toLocaleDateString(undefined, { dateStyle: 'medium' });
  const count = (n, item) => n + ' ' + item + (n === 1 ? '' : 's');
  function chatName(id) {
    const chat = S.convs.find(c => c.id === id);
    return chat ? convTitle(chat) : 'Chat #' + id;
  }
  function render() {
    const history = view === 'history';
    title.textContent = history ? unified ? 'Control history' : 'Access history' : 'Full access';
    sub.textContent = history ? 'Last 30 days · Owner only' : 'Owner only · This tab';
    privacy.hidden = !history;
    body.replaceChildren();
    foot.replaceChildren();
    if (history) timeline();
    else settings();
    foot.hidden = !foot.childElementCount;
  }
  async function load(op, fields, more = false) {
    if (busy || !valid()) return;
    busy = true;
    dialog.setAttribute('aria-busy', 'true');
    try {
      const data = op ? await api('POST', path + op, fields, {}, { timeoutMs: 5000 }) : await api('GET', path + 'access');
      if (!valid()) return;
      ({ senators, active } = data);
      if (op) check();
      if (view === 'history') {
        const result = await api('GET', path + 'history?limit=100' + (more ? '&before=' + next : ''));
        if (!valid()) return;
        events = more ? events.concat(result.events) : result.events;
        next = result.next_before;
      }
      render();
    } catch (e) {
      if (valid()) {
        body.replaceChildren(h('p', { role: 'alert', text: e.message }), button('ctl-face', 'Refresh', () => load()));
        foot.replaceChildren();
      }
    } finally {
      busy = false;
      dialog.removeAttribute('aria-busy');
      if (refresh && valid()) { refresh = false; load(); }
    }
  }
  function changeView(target) {
    if (busy) return;
    view = target;
    body.scrollTop = 0;
    load();
  }
  function permit(agent, allow) {
    if (busy) return;
    if (allow) preferred = agent.id;
    load('eligibility', { agent_id: agent.id, full_access_allowed: allow });
  }
  function settings() {
    const allowed = senators.filter(a => a.full_access_allowed);
    const chosen = allowed.find(a => a.id === preferred) || allowed[0];
    const list = h('div', { class: 'fa-senators' });
    for (const entry of senators) {
      const a = person(entry.id, entry);
      const enabled = !!a.full_access_allowed;
      const toggle = button('fa-switch', 'Allow ' + a.display_name, () => permit(a, !enabled),
        enabled ? 'Allowed' : 'Off', h('span', { class: 'fa-track' }, h('i')));
      toggle.setAttribute('role', 'switch');
      toggle.dataset.id = a.id;
      toggle.setAttribute('aria-checked', String(enabled));
      list.append(h('div', { class: 'fa-person-row' }, face(a), who(a, '@' + a.handle), toggle));
    }
    const rule = (glyph, ...kids) => h('div', { class: 'fa-rule' }, icon(glyph, 16), h('div', {}, kids));
    body.append(h('h3', { text: 'Allowed senators' }),
      h('p', { text: 'Access is off by default. Allowing a senator lets you start a session with them.' }),
      senators.length ? list : h('p', { text: 'No senators available.' }),
      h('h3', { text: 'Session limits' }),
      rule('clock', 'This tab only, for up to ', h('b', { text: '2 hours' }), '. The session ends after ',
        h('b', { text: '5 minutes' }), ' of inactivity.'),
      rule('info', 'Access pauses when you leave this tab or open a private view.'),
      h('h3', { text: 'Sharing a draft' }),
      rule('edit', h('b', { text: 'Share draft' }), ' starts off. Turn it on for one chat, including a guest chat. Switching chats turns it off.'),
      rule('eye', 'After you stop typing for ', h('b', { text: '2.5 seconds' }), ', the senator can read and edit your draft live.'),
      rule('rotateCcw', 'Only you can send. Undo reverses just the senator’s edit. Shared changes stay in this tab.'),
      button('quiet access-link', 'Access history', () => changeView('history'),
        icon('rotateCcw'), 'Access history', h('small', { text: '30 days' }), icon('chevron')));
    if (active) {
      foot.append(button('ctl-face', 'Manage session with ' + person(active.agent_id).display_name, () => changeView('history')));
      return;
    }
    if (allowed.length > 1) {
      const select = h('select', { 'aria-label': 'Session senator', onchange(e) {
        preferred = Number(e.target.value);
        render();
      } }, allowed.map(a => h('option', { text: a.display_name, selected: chosen === a, value: a.id })));
      body.prepend(h('div', { class: 'fa-choose' }, 'Start with', select));
    }
    const launch = button('primary ctl-face', chosen ? 'Start session with ' + chosen.display_name : 'Start session', () => {
      if (busy || !chosen || document.hidden || !valid()) return;
      dialog.close();
      start(chosen.id);
    });
    launch.disabled = !chosen || !start;
    foot.append(launch);
  }

  const actions = { start: 'Session started', stop: 'Session ended', allow: 'Access allowed', revoke: 'Access revoked',
    share: 'Shared draft', unshare: 'Sharing off', composer_read: 'Read draft', composer_edit: 'Edited draft',
    resume: 'Resumed', pause: 'Paused', send: 'Message sent', undo: 'Edit undone', look: 'Viewed page', show: 'Opened page',
    go: 'Opened page', point: 'Pointed at something', arrange: 'Moved a panel', find: 'Filled in a search', run: 'Took several steps',
    discover: 'Checked what is possible', ask: 'Asked for control', decline: 'Declined', handover: 'Took over', attach: 'Tab loaded again',
    detach: 'Tab left', interrupt: 'Interrupted by you', draw: 'Drew on the page', clear_mark: 'Removed a mark',
    clear_all: 'Removed all marks', capture: 'You drew for the agent' };
  const reasons = { owner: 'Stopped by you', revoked: 'Access stopped', idle: '5 min idle', expired: '2 h limit',
    hidden: 'Tab hidden', private: 'Private view', replaced: 'Replaced', reload: 'Reloaded', closed: 'Tab closed',
    ownership_lost: 'Tab lost', restart: 'Server restarted', logout: 'Signed out',
    ...(unified && { idle: 'You were away', expired: 'Time was up', agent: 'Ended by the agent' }) };
  const refused = { owner_active: 'You were active', owner_writing: 'You were writing', owner_dialog: 'A dialog was open',
    protected: 'Private view', hidden: 'Tab in the background', chat_not_open: 'Chat not open', view_not_found: 'Not found',
    target_changed: 'Draft had changed', unknown: 'No answer', unavailable: 'Not available' };
  function timeline() {
    const groups = new Map();
    for (const e of events) {
      const key = e.session_ref || e.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(e);
    }
    let previous;
    for (const [ref, items] of groups) {
      const latest = items[0], a = person(latest.principal_id);
      const date = day(latest.created_at);
      if (date !== previous) body.append(h('h3', { class: 'fa-day', text: date === day(Date.now() / 1000) ? 'Today' : date }));
      previous = date;
      if (!latest.session_ref) {
        body.append(h('div', { class: 'fa-person-row' }, face(a), who(a, actions[latest.event_kind]), time(latest.created_at)));
        continue;
      }
      const isActive = ref === active?.session_ref;
      const first = items.at(-1), ended = items.find(e => e.event_kind === 'stop');
      const chats = new Set(items.map(e => e.conversation_id).filter(Boolean));
      const n = kind => items.filter(e => e.outcome === 'ok' && e.event_kind === kind).length;
      const clipped = first.event_kind !== 'start';
      const range = (clipped ? '…' : time(first.created_at)) + (ended ? '–' + time(ended.created_at) : '');
      const state = isActive ? active.paused ? 'Paused' : 'Active' : reasons[ended?.reason] || ended?.reason || 'Ended';
      const list = h('details', { class: 'fa-session', open: isActive },
        h('summary', {}, h('div', { class: 'fa-person-row' }, face(a), who(a, range), h('b', { text: state })),
          h('div', { class: 'fa-counts' }, icon('eye', 15), unified
          ? count(['look', 'show', 'go', 'point', 'arrange', 'find', 'run', 'composer_read'].reduce((sum, kind) => sum + n(kind), 0), 'step')
          : count(n('composer_read'), 'read'),
            icon('edit', 15), count(n('composer_edit'), 'edit'), !unified && h('span', { text: count(chats.size, 'chat') })),
          clipped && h('small', { text: 'Counts cover loaded events only.' })));
      for (const e of items) {
        const event = e.event_kind, picture = e.reason === 'picture' && (event === 'look' ? 'Took a picture' : 'Took several steps and a picture');
        const extra = e.outcome !== 'ok' ? unified && refused[e.outcome] || e.outcome : e.conversation_id ? chatName(e.conversation_id) : picture ? '' : reasons[e.reason] || e.reason;
        list.append(h('div', { class: 'fa-event' }, h('time', { text: time(e.created_at), title: day(e.created_at) }),
          icon(event === 'composer_edit' ? 'edit' : event === 'composer_read' ? 'eye' : 'clock', 15),
          e.outcome === 'ok' ? picture || actions[event] || event : event === 'composer_edit' ? 'Edit blocked' : 'Request blocked',
          h('small', { text: extra })));
      }
      body.append(list);
    }
    if (!events.length) body.append(h('p', { text: 'No activity in the last 30 days.' }));
    if (next) body.append(button('ctl-face', 'Load older activity', () => load(null, null, true)));
    if (!unified) body.append(button('quiet access-link', 'Full access settings', () => changeView('access')));
    if (active) foot.append(
      button('ctl-face fa-stop-session', 'Stop session', () => load('revoke', { session_ref: active.session_ref })),
      ...(unified ? [] : [button('ctl-face', 'Revoke access', () => permit(person(active.agent_id), false))]));
  }
  try {
    await ensureDrawerResize(dialog);
    if (!valid() || !current()) { dialog.remove(); return; }
    title.textContent = view === 'history' ? unified ? 'Control history' : 'Access history' : 'Full access';
    privacy.hidden = view !== 'history';
    dialog.showModal();
    // Opening a private drawer pauses this tab. Show confirmed state in the timeline.
    await settled();
    await load();
  } catch (e) {
    dialog.remove();
    if (session === S.session) toast(e.message, 'bad');
  }
};
