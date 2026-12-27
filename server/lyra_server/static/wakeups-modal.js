// Lyra wakeups-modal.js: Owner-only lazy native <dialog> for Durable Wakeups (Task #480).
// Loaded on demand from Ctrl+K -> /wakeups (quick-refs.js). Subscribes to Owner-only 'wakeup' SSE
// and reconnect events while open, and tears down completely on close or sign-out (onAuthPurge).
(function (root) {
  'use strict';

  const FILTERS = [
    { key: 'all', label: 'All' },
    { key: 'recurring', label: 'Recurring' },
    { key: 'time', label: 'Timer' },
    { key: 'task', label: 'Task' },
    { key: 'release', label: 'Release' },
    { key: 'ci', label: 'CI' },
  ];

  const KIND_LABELS = {
    time: 'Timer',
    task: 'Task',
    release: 'Release',
    ci: 'CI',
  };

  const WHEN_VERB = {
    closed: 'closes',
    shipped: 'ships',
    review: 'enters review',
    unblocked: 'is unblocked',
  };

  const isOwner = () => !isGuest() && S.role === 'owner' && S.me?.role !== 'guest' && viewer()?.kind === 'owner';

  let dialog = null;
  let cancelDialog = null;
  let triggerEl = null;
  let skipFocusRestore = false;
  let sessionRef = null;
  let abortListener = null;

  let rows = [];
  let schedules = [];
  const histories = new Map();
  const livePlans = () => schedules.filter((s) => s.status !== 'cancelled');
  let truncated = false;
  let serverSkew = 0;
  let loaded = false;
  let loadErr = null;
  let filter = 'all';

  let fetchAbort = null;
  let fetchSeq = 0;
  let inflight = false;
  let dirty = false;
  let eventTimer = null;
  let tickTimer = null;

  let cancelAbort = null;
  let cancelReturnEl = null;
  let cancelReturnWakeupId = null;
  let connDown = false;

  // DOM slots for the open modal
  let summaryEl = null;
  let connEl = null;
  let refreshBtn = null;
  let filterBar = null;
  let bannerEl = null;
  let listHost = null;

  function nowSec() {
    return Date.now() / 1000 + serverSkew;
  }

  function triggerBucket(w) {
    if (w.kind === 'time') return 'time';
    if (w.kind === 'task') return w.target_when === 'shipped' ? 'release' : 'task';
    if (w.kind === 'ci') return 'ci';
    return 'other';
  }

  function fmtDur(seconds) {
    const secs = Math.max(0, Math.round(seconds));
    if (secs < 60) return `${Math.max(1, secs)} s`;
    const mins = Math.floor(secs / 60);
    if (mins < 60) return `${mins} min`;
    const hrs = Math.floor(mins / 60);
    const remMins = mins % 60;
    if (hrs < 48) return remMins ? `${hrs} h ${remMins} min` : `${hrs} h`;
    return `${Math.max(1, Math.round(secs / 86400))} d`;
  }

  function fmtClock(ts) {
    if (!ts) return '';
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const sameDay = d.getFullYear() === now.getFullYear()
      && d.getMonth() === now.getMonth()
      && d.getDate() === now.getDate();
    const hm = new Intl.DateTimeFormat([], { hour: '2-digit', minute: '2-digit', hour12: false }).format(d);
    if (sameDay) return hm;
    const day = new Intl.DateTimeFormat([], { month: 'short', day: 'numeric' }).format(d);
    return `${day}, ${hm}`;
  }

  function fmtFullTs(ts) {
    if (!ts) return '';
    if (typeof fullTime === 'function') return fullTime(ts);
    const d = new Date(Number(ts) * 1000);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleString();
  }

  function countdownText(mode, ts) {
    const diff = Number(ts) - nowSec();
    if (mode === 'retry') {
      if (diff <= 1) return 'trying again soon';
      return `tries again in ${fmtDur(diff)}`;
    }
    if (mode === 'deadline') {
      if (diff <= 0) {
        return Math.abs(diff) < 45 ? 'deadline due' : `deadline ${fmtDur(Math.abs(diff))} ago`;
      }
      return `deadline in ${fmtDur(diff)}`;
    }
    if (diff <= 0) {
      return Math.abs(diff) < 45 ? 'due now' : `overdue ${fmtDur(Math.abs(diff))}`;
    }
    return `in ${fmtDur(diff)}`;
  }

  function tickCountdowns() {
    if (!dialog || !dialog.open) return;
    const nodes = dialog.querySelectorAll('[data-wk-ts]');
    for (let i = 0; i < nodes.length; i += 1) {
      const n = nodes[i];
      n.textContent = countdownText(n.dataset.wkMode || 'due', Number(n.dataset.wkTs));
    }
  }

  function agentLabel(w) {
    const p = w.principal;
    if (p) return p.display_name || (p.handle ? '@' + p.handle : `Agent #${w.principal_id}`);
    const known = typeof agentById === 'function' ? agentById(w.principal_id) : null;
    if (known) return known.display_name || (known.handle ? '@' + known.handle : `Agent #${w.principal_id}`);
    return `Agent #${w.principal_id}`;
  }

  function chatLabel(w) {
    const cid = w.conversation_id;
    const known = Array.isArray(S.convs) ? S.convs.find((c) => c.id === cid) : null;
    if (known && typeof convTitle === 'function') return convTitle(known);
    if (w.task_id != null && w.task_title) return `Task #${w.task_id}: ${w.task_title}`;
    if (w.conversation_title) return w.conversation_title;
    if (w.conversation_kind === 'owner_agent') return `Direct chat · ${agentLabel(w)}`;
    if (w.conversation_kind === 'agent_agent') return `Agent DM · Conv #${cid}`;
    if (w.task_id != null) return `Task #${w.task_id}`;
    return `Conv #${cid}`;
  }

  function triggerSummary(w) {
    if (w.kind === 'time') {
      return `Timer · due ${fmtClock(w.due_at)}`;
    }
    if (w.kind === 'task') {
      const verb = WHEN_VERB[w.target_when] || (w.target_when || 'changes');
      const ft = typeof findTaskWithProject === 'function' ? findTaskWithProject(w.target_task_id) : null;
      const title = w.target_task_title || ft?.task?.title || '';
      const base = `When Task #${w.target_task_id} ${verb}`;
      return title ? `${base} (${title})` : base;
    }
    if (w.kind === 'ci') {
      const sha = w.ci_commit ? ` @ ${String(w.ci_commit).slice(0, 7)}` : '';
      const after = Number(w.ci_after_run_id) > 0 ? ` (after run #${w.ci_after_run_id})` : '';
      return `When CI finishes on ${w.ci_branch || 'branch'}${sha}${after}`;
    }
    return String(w.kind || 'Wakeup');
  }

  function cancelledByText(w) {
    const cbp = w.cancelled_by_principal;
    if (cbp) {
      if (cbp.kind === 'owner') return 'cancelled by you';
      const name = cbp.display_name || (cbp.handle ? '@' + cbp.handle : `Principal #${cbp.id}`);
      return `cancelled by ${name}`;
    }
    if (w.cancelled_by != null) {
      const me = viewer();
      if (me && Number(w.cancelled_by) === Number(me.id)) return 'cancelled by you';
      const a = typeof agentById === 'function' ? agentById(w.cancelled_by) : null;
      if (a) return `cancelled by ${a.display_name || '@' + a.handle}`;
      return `cancelled by #${w.cancelled_by}`;
    }
    return 'cancelled';
  }

  function targetTaskProjectId(w) {
    if (w.target_task_id == null) return null;
    const ft = typeof findTaskWithProject === 'function' ? findTaskWithProject(w.target_task_id) : null;
    if (ft?.project?.id != null) return ft.project.id;
    return w.target_task_project_id != null ? w.target_task_project_id : null;
  }

  function navigateAndClose(fn) {
    skipFocusRestore = true;
    close();
    fn();
  }

  function openRowChat(w) {
    navigateAndClose(() => {
      if (typeof currentTab === 'function' && currentTab() !== 'chats' && typeof setTab === 'function') {
        setTab('chats');
      }
      if (typeof openConvRef === 'function') {
        openConvRef(w.conversation_id);
      } else if (typeof openConv === 'function') {
        openConv(w.conversation_id, { user: true });
      }
    });
  }

  function openRowMessage(w) {
    navigateAndClose(() => {
      if (typeof jumpToMessage === 'function') {
        jumpToMessage(w.message_id, { convId: w.conversation_id });
      }
    });
  }

  function openRowTask(w) {
    const pid = targetTaskProjectId(w);
    if (pid == null) return;
    navigateAndClose(() => {
      if (typeof openRecentTask === 'function') {
        openRecentTask(pid, w.target_task_id);
      }
    });
  }

  function syncConnIndicator(overrideUp) {
    if (!connEl) return;
    const up = typeof overrideUp === 'boolean' ? overrideUp : S.conn?.up !== false;
    connEl.className = 'wk-conn ' + (up ? 'is-live' : 'is-off');
    connEl.textContent = up ? 'Live' : 'Offline';
  }

  function syncSummary() {
    if (!summaryEl) return;
    if (!loaded) {
      summaryEl.textContent = 'Loading…';
      return;
    }
    const singles = rows.filter((w) => !w.schedule_id);
    const armed = singles.filter((w) => w.state === 'armed').length;
    const queued = singles.filter((w) => w.state === 'fired' && w.can_cancel === true).length;
    const recent = singles.length - armed;
    const recurring = livePlans().length;
    if (!singles.length && !recurring) {
      summaryEl.textContent = schedules.length ? 'No active schedules or recent one-time wakeups' : 'No wakeups in the last 30 days';
      return;
    }
    const parts = singles.length ? [`${armed} armed`] : [];
    if (recurring) parts.unshift(`${recurring} recurring`);
    if (queued > 0) parts.push(`${queued} queued`);
    if (recent > 0) parts.push(`${recent} recent`);
    summaryEl.textContent = parts.join(' · ');
  }

  function renderFilters() {
    if (!filterBar) return;
    const recurring = livePlans().length;
    const counts = { all: rows.filter((w) => !w.schedule_id).length + recurring, recurring, time: 0, task: 0, release: 0, ci: 0 };
    for (let i = 0; i < rows.length; i += 1) {
      if (rows[i].schedule_id != null) continue;
      const b = triggerBucket(rows[i]);
      if (Object.prototype.hasOwnProperty.call(counts, b)) counts[b] += 1;
    }
    filterBar.replaceChildren(...FILTERS.map((f) => {
      const active = filter === f.key;
      const n = counts[f.key] || 0;
      return h('button', {
        type: 'button',
        class: 'wk-filter ctl-face' + (active ? ' is-active' : ''),
        'aria-pressed': String(active),
        'data-wk-filter': f.key,
        onclick: () => {
          if (filter === f.key) return;
          filter = f.key;
          render();
        },
      }, h('span', { text: f.label }), n > 0 ? h('span', { class: 'wk-filter-count tnum', text: String(n) }) : null);
    }));
  }

  function renderStatusBadge(w) {
    if (w.state === 'armed') {
      if (w.next_try_at != null) {
        const mode = 'retry';
        return h('span', {
          class: 'pill warn tnum wk-status',
          'data-wk-ts': String(w.next_try_at),
          'data-wk-mode': mode,
          'data-tip': `Next attempt ${fmtFullTs(w.next_try_at)}`,
          text: countdownText(mode, w.next_try_at),
        });
      }
      const mode = w.kind === 'time' ? 'due' : 'deadline';
      const duePast = Number(w.due_at) <= nowSec();
      return h('span', {
        class: 'pill ' + (duePast ? 'warn' : 'info') + ' tnum wk-status',
        'data-wk-ts': String(w.due_at),
        'data-wk-mode': mode,
        'data-tip': `${w.kind === 'time' ? 'Due' : 'Deadline'} ${fmtFullTs(w.due_at)}`,
        text: countdownText(mode, w.due_at),
      });
    }
    if (w.state === 'fired') {
      const ts = w.fired_at || w.finished_at || w.created_at;
      if (w.can_cancel === true) {
        return h('span', {
          class: 'pill warn tnum wk-status',
          'data-tip': `Fired ${fmtFullTs(ts)} — queued and unclaimed`,
          text: `queued ${fmtClock(ts)}`,
        });
      }
      return h('span', {
        class: 'pill ok tnum wk-status',
        'data-tip': `Woke ${fmtFullTs(ts)}`,
        text: `woke ${fmtClock(ts)}`,
      });
    }
    if (w.state === 'cancelled') {
      const ts = w.finished_at || w.created_at;
      return h('span', {
        class: 'pill tnum wk-status',
        'data-tip': `Cancelled ${fmtFullTs(ts)}`,
        text: `cancelled ${fmtClock(ts)}`,
      });
    }
    if (w.state === 'obsolete') {
      const ts = w.finished_at || w.created_at;
      return h('span', {
        class: 'pill tnum wk-status',
        'data-tip': `Obsolete ${fmtFullTs(ts)}`,
        text: `obsolete ${fmtClock(ts)}`,
      });
    }
    const ts = w.finished_at || w.created_at;
    return h('span', {
      class: 'pill bad tnum wk-status',
      'data-tip': `Failed ${fmtFullTs(ts)}`,
      text: `failed ${fmtClock(ts)}`,
    });
  }

  const days = ['', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

  function scheduleLabel(s) {
    return s.kind === 'weekly'
      ? 'Weekly · ' + s.weekdays.map((d) => days[d]).join(', ') + ' ' + s.time_hhmm
      : 'Daily · ' + s.time_hhmm;
  }

  function scheduleTime(s, ts, short = false) {
    if (ts == null) return '—';
    try {
      return new Intl.DateTimeFormat('en-GB', {
        timeZone: s.timezone, ...(!short && { day: 'numeric', month: 'short' }),
        hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
      }).format(ts * 1000);
    } catch (_) {
      return new Date(ts * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
    }
  }

  function runLabel(s, outcome, at) {
    if (outcome === 'fired') return 'Woke ' + scheduleTime(s, at, true);
    return ({ armed: 'Armed', queued: 'Queued', skipped_misfire: 'Skipped (misfire)',
      cancelled: 'Cancelled (single run)', failed: 'Failed' })[outcome] || '—';
  }

  async function changeSchedule(s, action, btn) {
    if (!dialog?.open || !isOwner() || btn.disabled) return;
    const session = S.session;
    const current = dialog;
    btn.disabled = true;
    try {
      await api('POST', '/api/v1/wakeup-schedules/' + s.id + '/' + action, {}, {}, { signal: session.signal });
    } catch (err) {
      if (session === S.session && current.open && err?.name !== 'AbortError') {
        toast(err?.message || 'Could not update the schedule.', 'bad');
      }
    } finally {
      btn.disabled = false;
      if (session === S.session && current.open) load({ silent: true });
    }
  }

  async function refreshHistory(sid) {
    const session = S.session;
    const entry = histories.get(sid);
    if (!entry) return;
    const request = ++entry.seq;
    const valid = () => histories.get(sid) === entry && entry.seq === request &&
      session === S.session && dialog?.open && isOwner();
    try {
      const data = await api('GET', '/api/v1/wakeup-schedules/' + sid + '/runs', undefined, {}, { signal: session.signal });
      if (!valid()) return;
      entry.runs = data.runs;
      entry.error = false;
    } catch (err) {
      if (!valid() || err?.name === 'AbortError') return;
      entry.error = true;
    }
    render();
  }

  function renderHistory(s, entry) {
    const panel = h('div', { class: 'wk-history', id: 'wk-history-' + s.id },
      h('div', { class: 'muted', text: 'Recent runs (private notes omitted) · Single-run cancel keeps schedule active' }));
    if (entry.error || !entry.runs?.length) {
      panel.append(h('div', { class: 'muted', text: entry.error ? 'Could not load history.' :
        (entry.runs ? 'No runs yet.' : 'Loading…') }));
    } else {
      for (const run of entry.runs) {
        const single = { ...s, id: run.wakeup_id, schedule_id: s.id,
          state: run.outcome === 'queued' ? 'fired' : run.outcome,
          kind: 'time', due_at: run.scheduled_for, can_cancel: true };
        panel.append(h('div', { class: 'wk-run' },
          h('span', { class: 'tnum', text: scheduleTime(s, run.scheduled_for) }),
          h('span', { class: 'pill' + (run.outcome === 'failed' ? ' bad' : ''),
            text: runLabel(s, run.outcome, run.fired_at) }),
          (run.outcome === 'armed' || run.outcome === 'queued') ? h('button', {
            type: 'button', class: 'danger ctl-face wk-act-btn', 'data-wk-act': 'cancel-' + run.wakeup_id,
            onclick: (ev) => openCancelDialog(single, ev.currentTarget),
          }, 'Cancel run') : null));
      }
    }
    return panel;
  }

  function renderSchedule(s) {
    const active = s.status === 'active';
    const cancelled = s.status === 'cancelled';
    const entry = histories.get(s.id);
    const action = active ? 'pause' : 'resume';
    const status = active ? h('span', { class: 'pill info wk-status tnum' }, 'Active · ',
      h('span', { 'data-wk-ts': String(s.next_due_at), text: countdownText('due', s.next_due_at) }))
      : h('span', { class: 'pill wk-status', text: cancelled ? 'Cancelled' : 'Paused' });
    const last = s.last_scheduled_for == null ? '—' : scheduleTime(s, s.last_scheduled_for)
      + ' · ' + runLabel(s, s.last_outcome, s.last_fired_at);
    return h('article', { class: 'wk-row wk-plan' + (active ? ' is-armed' : ''),
      'data-schedule-id': String(s.id), 'data-schedule-status': s.status },
    h('div', { class: 'wk-row-head' },
      h('div', { class: 'wk-row-who' },
        h('strong', { class: 'wk-agent', text: agentLabel(s) }),
        h('span', { class: 'wk-kind-tag', text: scheduleLabel(s) }),
        h('span', { class: 'wk-id muted', text: s.timezone + ' · #S-' + s.id })),
      status),
    h('div', { class: 'wk-row-main' },
      h('div', { class: 'wk-trigger', text: s.conversation_kind === 'owner_agent' ? 'Direct chat · ' + agentLabel(s) : chatLabel(s) }),
      h('div', { class: 'wk-where wk-dates tnum muted' },
        h('span', { text: 'Next  ' + scheduleTime(s, s.next_due_at) }),
        h('span', { text: 'Last  ' + last }))),
    h('div', { class: 'wk-row-actions' },
      h('button', { type: 'button', class: 'ghost ctl-face wk-act-btn', 'data-wk-act': 'open-chat',
        onclick: () => openRowChat(s) }, 'Open chat'),
      cancelled ? null : h('button', { type: 'button', class: (active ? 'ghost' : 'primary') + ' ctl-face wk-act-btn',
        'data-wk-act': action, onclick: (ev) => changeSchedule(s, action, ev.currentTarget) }, active ? 'Pause' : 'Resume'),
      h('button', { type: 'button', class: 'ghost ctl-face wk-act-btn', 'data-wk-act': 'history',
        'aria-expanded': String(!!entry), onclick: () => {
          if (entry) histories.delete(s.id);
          else {
            histories.set(s.id, { seq: 0 });
            refreshHistory(s.id);
          }
          render();
        } }, 'History (' + s.run_count + ') ' + (entry ? '▴' : '▾')),
      cancelled ? null : h('button', { type: 'button', class: 'danger ctl-face wk-act-btn', 'data-wk-act': 'cancel',
        onclick: (ev) => openCancelDialog(s, ev.currentTarget, true) }, 'Cancel schedule')),
    entry ? renderHistory(s, entry) : null);
  }

  function renderRow(w) {
    const bucket = triggerBucket(w);
    const kindText = KIND_LABELS[bucket] || w.kind || 'Wakeup';
    const isQueued = w.state === 'fired' && w.can_cancel === true;
    const isRetry = w.state === 'armed' && w.next_try_at != null;

    let subDetail = '';
    if (isRetry) {
      const why = w.attempts > 0
        ? `Send retry #${w.attempts}`
        : (w.trigger_detail ? `Postponed (${w.trigger_detail})` : 'Postponed by rate limit');
      subDetail = why;
    } else if (w.state === 'cancelled') {
      const who = cancelledByText(w);
      subDetail = w.reason ? `${who} · ${w.reason}` : who;
    } else if (w.state === 'obsolete' || w.state === 'failed') {
      subDetail = w.reason || w.state;
    } else if (w.state === 'fired' && w.trigger_detail) {
      subDetail = isQueued ? `Queued for ${agentLabel(w)} · ${w.trigger_detail}` : w.trigger_detail;
    }

    const actions = [];
    if (w.message_id != null) {
      actions.push(h('button', {
        type: 'button',
        class: 'ghost ctl-face wk-act-btn',
        'data-wk-act': 'open-message',
        onclick: () => openRowMessage(w),
      }, 'Open message'));
    } else {
      actions.push(h('button', {
        type: 'button',
        class: 'ghost ctl-face wk-act-btn',
        'data-wk-act': 'open-chat',
        onclick: () => openRowChat(w),
      }, 'Open chat'));
    }
    if (w.target_task_id != null && targetTaskProjectId(w) != null) {
      actions.push(h('button', {
        type: 'button',
        class: 'ghost ctl-face wk-act-btn',
        'data-wk-act': 'open-task',
        onclick: () => openRowTask(w),
      }, `Open task #${w.target_task_id}`));
    }
    if (w.can_cancel === true) {
      actions.push(h('button', {
        type: 'button',
        class: 'danger ctl-face wk-act-btn',
        'data-wk-act': 'cancel',
        onclick: (ev) => openCancelDialog(w, ev.currentTarget),
      }, 'Cancel'));
    }

    const rowCls = 'wk-row'
      + (w.state === 'armed' ? ' is-armed' : ' is-finished')
      + (isQueued ? ' is-queued' : '')
      + (isRetry ? ' is-retry' : '');

    return h('article', {
      class: rowCls,
      'data-wakeup-id': String(w.id),
      'data-wakeup-state': w.state,
      'data-wakeup-kind': bucket,
    },
    h('div', { class: 'wk-row-head' },
      h('div', { class: 'wk-row-who' },
        h('strong', { class: 'wk-agent', text: agentLabel(w) }),
        h('span', { class: 'wk-kind-tag', text: w.schedule_id ? `Timer · #S-${w.schedule_id}` : kindText }),
        h('span', { class: 'wk-id tnum muted', text: `#${w.id}` }),
      ),
      renderStatusBadge(w),
    ),
    h('div', { class: 'wk-row-main' },
      h('div', { class: 'wk-trigger', text: triggerSummary(w) }),
      h('div', { class: 'wk-where muted', text: chatLabel(w) }),
    ),
    w.note ? h('p', { class: 'wk-note', text: w.note }) : null,
    subDetail ? h('p', { class: 'wk-detail' + (w.state === 'failed' ? ' is-bad' : ''), text: subDetail }) : null,
    h('div', { class: 'wk-row-actions' }, ...actions),
    );
  }

  function renderSection(title, count, items, secKey) {
    return h('section', { class: 'wk-section', 'data-wk-section': secKey },
      h('header', { class: 'wk-section-head' },
        h('h3', { text: title }),
        h('span', { class: 'wk-section-count tnum', text: String(count) }),
      ),
      h('div', { class: 'wk-list' }, ...items.map(secKey === 'recurring' ? renderSchedule : renderRow)),
    );
  }

  function renderSkeleton() {
    if (!listHost) return;
    const skels = [];
    for (let i = 0; i < 3; i += 1) {
      skels.push(h('div', { class: 'wk-skel-card' },
        h('span', { class: 'skel-bar wk-skel-top' }),
        h('span', { class: 'skel-bar wk-skel-mid' }),
        h('span', { class: 'skel-bar wk-skel-bot' }),
      ));
    }
    listHost.replaceChildren(
      h('div', { class: 'wk-skel-wrap', role: 'status', 'aria-live': 'polite' },
        h('span', { class: 'sr-only', text: 'Loading wakeups' }),
        ...skels,
      ),
    );
  }

  function focusFallback() {
    if (!dialog || !dialog.open || cancelDialog?.open) return;
    (dialog.querySelector('.wk-close') || dialog).focus({ preventScroll: true });
  }

  function snapshotFocus() {
    if (cancelDialog?.open || !dialog || !dialog.open) return null;
    const active = document.activeElement;
    if (!active || !dialog.contains(active)) return null;
    if (filterBar && filterBar.contains(active)) {
      const btn = active.closest('[data-wk-filter]');
      return btn ? { type: 'filter', key: btn.dataset.wkFilter } : { type: 'fallback' };
    }
    if (listHost && listHost.contains(active)) {
      const row = active.closest('[data-wakeup-id], [data-schedule-id]');
      const actBtn = active.closest('[data-wk-act]');
      if (row && actBtn) {
        return { type: 'row-act', id: row.dataset.wakeupId || row.dataset.scheduleId, schedule: !!row.dataset.scheduleId, act: actBtn.dataset.wkAct };
      }
      return { type: 'fallback' };
    }
    return null;
  }

  function restoreFocus(snap) {
    if (!snap || !dialog || !dialog.open || cancelDialog?.open) return;
    let next = null;
    if (snap.type === 'filter' && filterBar && snap.key) {
      const btns = filterBar.querySelectorAll('[data-wk-filter]');
      for (let i = 0; i < btns.length; i += 1) {
        if (btns[i].dataset.wkFilter === snap.key) { next = btns[i]; break; }
      }
    } else if (snap.type === 'row-act' && listHost && snap.id) {
      const safeId = String(snap.id).replace(/[^0-9-]/g, '');
      const row = listHost.querySelector(snap.schedule ? `[data-schedule-id="${safeId}"]` : `[data-wakeup-id="${safeId}"]`);
      if (row) {
        const acts = row.querySelectorAll('[data-wk-act]');
        for (let i = 0; i < acts.length; i += 1) {
          if (acts[i].dataset.wkAct === snap.act && !acts[i].disabled) { next = acts[i]; break; }
        }
        if (!next) next = row.querySelector('button:not(:disabled)');
      }
    }
    if (next && next.isConnected) next.focus({ preventScroll: true });
    else focusFallback();
  }

  function render() {
    if (!dialog || !dialog.open) return;
    const focusSnap = snapshotFocus();
    try {
      syncSummary();
      syncConnIndicator();
      renderFilters();

      if (bannerEl) {
        if (truncated) {
          bannerEl.hidden = false;
          bannerEl.textContent = 'Showing the latest 250 wakeups. All armed wakeups are included; older finished rows are omitted.';
        } else {
          bannerEl.hidden = true;
          bannerEl.textContent = '';
        }
      }

      if (!loaded) {
        if (loadErr) {
          listHost.replaceChildren(
            h('div', { class: 'wk-empty', role: 'alert' },
              h('p', { class: 'error', text: loadErr }),
              h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => load({ silent: false }) }, 'Retry'),
            ),
          );
        } else {
          renderSkeleton();
        }
        return;
      }

      const plans = filter === 'all' ? livePlans() : (filter === 'recurring' ? schedules : []);
      const visible = rows.filter((w) => !w.schedule_id && (filter === 'all' || triggerBucket(w) === filter));
      const armed = visible.filter((w) => w.state === 'armed');
      const recent = visible.filter((w) => w.state !== 'armed');

      if (!visible.length && !plans.length) {
        const historyOnly = schedules.length > 0 && !livePlans().length && !rows.some((w) => !w.schedule_id);
        const hasOther = filter !== 'all' && (rows.length || schedules.length);
        let msg = 'No scheduled or recent wakeups.';
        let sub = 'Agents can schedule timers or wait on tasks, releases, and Fast CI runs.';
        if (historyOnly) {
          msg = 'No active schedules or recent one-time wakeups.';
          sub = 'Cancelled schedules are available under Recurring.';
        } else if (hasOther) {
          msg = `No ${FILTERS.find((f) => f.key === filter)?.label.toLowerCase() || ''} wakeups found.`;
          sub = 'Try switching to All to see other wakeup triggers.';
        }
        listHost.replaceChildren(
          h('div', { class: 'wk-empty' },
            h('p', { class: 'wk-empty-title', text: msg }),
            h('p', { class: 'muted wk-empty-sub', text: sub }),
            historyOnly || hasOther ? h('button', {
              type: 'button', class: 'ghost ctl-face',
              onclick: () => { filter = historyOnly ? 'recurring' : 'all'; render(); },
            }, historyOnly ? 'Show recurring history' : 'Show all wakeups') : null,
          ),
        );
        return;
      }

      const nodes = [];
      if (plans.length) nodes.push(renderSection('Recurring schedules', plans.length, plans, 'recurring'));
      if (armed.length) nodes.push(renderSection('Armed', armed.length, armed, 'armed'));
      if (recent.length) nodes.push(renderSection('Recent (30 days)', recent.length, recent, 'recent'));
      listHost.replaceChildren(...nodes);
    } finally {
      restoreFocus(focusSnap);
    }
  }

  async function load(opts) {
    const silent = !!(opts && opts.silent);
    if (!dialog || !dialog.open || !isOwner()) return;
    if (inflight) {
      dirty = true;
      return;
    }
    inflight = true;
    dirty = false;
    if (refreshBtn) refreshBtn.disabled = true;
    const seq = ++fetchSeq;
    const session = S.session;
    if (fetchAbort) {
      try { fetchAbort.abort(); } catch (_e) {}
    }
    const ac = new AbortController();
    fetchAbort = ac;
    if (!loaded && !silent) {
      loadErr = null;
      render();
    }
    try {
      const [data, plans] = await Promise.all([
        api('GET', '/api/v1/wakeups', undefined, {}, { signal: ac.signal }),
        api('GET', '/api/v1/wakeup-schedules?status=all', undefined, {}, { signal: ac.signal }),
      ]);
      if (seq !== fetchSeq || session !== S.session || !dialog || !dialog.open || !isOwner()) return;
      rows = Array.isArray(data?.wakeups) ? data.wakeups : [];
      schedules = plans.schedules;
      for (const sid of histories.keys()) {
        if (schedules.some((s) => s.id === sid)) refreshHistory(sid);
        else histories.delete(sid);
      }
      truncated = !!data?.truncated;
      serverSkew = typeof data?.now === 'number' ? data.now - Date.now() / 1000 : 0;
      loaded = true;
      loadErr = null;
      render();
    } catch (err) {
      if (seq !== fetchSeq || session !== S.session || !dialog || !dialog.open || err?.name === 'AbortError') return;
      const msg = err?.message || 'Could not load wakeups.';
      if (!loaded) {
        loadErr = msg;
        render();
      } else if (!silent) {
        toast(msg, 'bad');
      }
    } finally {
      if (fetchAbort === ac) fetchAbort = null;
      inflight = false;
      if (refreshBtn) refreshBtn.disabled = false;
      if (dirty && dialog && dialog.open && isOwner()) {
        dirty = false;
        load({ silent: true });
      }
    }
  }

  function scheduleRefresh() {
    if (!dialog || !dialog.open || !isOwner()) return;
    clearTimeout(eventTimer);
    eventTimer = setTimeout(() => {
      eventTimer = null;
      load({ silent: true });
    }, 120);
  }

  // --- Safe nested cancel confirmation dialog -------------------------------------------------

  function closeCancelDialog(restoreFocusFlag) {
    if (cancelAbort) {
      try { cancelAbort.abort(); } catch (_e) {}
      cancelAbort = null;
    }
    const ret = cancelReturnEl;
    const retId = cancelReturnWakeupId;
    cancelReturnEl = null;
    cancelReturnWakeupId = null;
    if (cancelDialog) {
      if (cancelDialog.open) cancelDialog.close();
      cancelDialog.remove();
      cancelDialog = null;
    }
    if (restoreFocusFlag && dialog && dialog.open) {
      if (ret && ret.isConnected) {
        ret.focus({ preventScroll: true });
      } else if (retId != null) {
        const safeId = String(retId).replace(/[^0-9-]/g, '');
        const row = dialog.querySelector(`[data-wakeup-id="${safeId}"]`);
        const next = row?.querySelector('[data-wk-act="cancel"]:not(:disabled)')
          || row?.querySelector('button:not(:disabled)')
          || dialog.querySelector('.wk-close')
          || dialog;
        next.focus({ preventScroll: true });
      } else {
        focusFallback();
      }
    }
  }

  function openCancelDialog(w, openerEl, schedule = false) {
    if (!dialog || !dialog.open || !isOwner() || (!schedule && w.can_cancel !== true)) return;
    const noun = schedule ? 'schedule' : (w.schedule_id ? 'run' : 'wakeup');
    closeCancelDialog(false);
    cancelReturnEl = openerEl || null;
    cancelReturnWakeupId = schedule ? null : w.id;

    const isQueued = w.state === 'fired';
    const reasonInput = h('input', {
      type: 'text',
      id: 'wk-cancel-reason',
      name: 'reason',
      maxlength: '200',
      autocomplete: 'off',
      placeholder: 'Optional reason (e.g. superseded)',
    });
    const errEl = h('p', { class: 'wk-cancel-err error', role: 'alert', hidden: true });
    const keepBtn = h('button', {
      type: 'button',
      class: 'ghost ctl-face',
      onclick: () => closeCancelDialog(true),
    }, 'Keep ' + noun);
    const confirmBtn = h('button', {
      type: 'submit',
      class: 'danger ctl-face wk-cancel-submit',
    }, 'Cancel ' + noun);

    const summaryRows = [
      h('div', { class: 'wk-confirm-meta' },
        h('strong', { text: agentLabel(w) }),
        h('span', { class: 'muted', text: ` · #${schedule ? "S-" : ""}${w.id} · ${chatLabel(w)}` }),
      ),
      h('div', { class: 'wk-confirm-trigger', text: schedule ? scheduleLabel(w) + ' · ' + w.timezone : triggerSummary(w) }),
    ];
    if (isQueued) {
      summaryRows.push(h('div', { class: 'wk-confirm-queued', text: 'Already fired and waiting in queue (not yet claimed by the agent).' }));
    }
    if (w.note) {
      summaryRows.push(h('p', { class: 'wk-confirm-note', text: w.note }));
    }

    let submitting = false;
    let settled = false;
    const form = h('form', { class: 'sheet-form wk-cancel-form' },
      h('div', { class: 'wk-cancel-head' },
        h('h3', { id: 'wk-cancel-title', text: 'Cancel ' + noun + '?' }),
        h('button', {
          type: 'button',
          class: 'icon-btn qs-close ctl-face is-icon',
          'aria-label': 'Close cancel dialog',
          onclick: () => closeCancelDialog(true),
        }, '×'),
      ),
      h('div', { class: 'wk-confirm-box' }, ...summaryRows),
      h('p', { class: 'wk-confirm-warn' },
        schedule ? 'This stops all future runs and cancels any armed runs. Already queued messages stay in the queue.'
          : w.schedule_id ? 'Only this run will be cancelled. The schedule stays unchanged.'
          : 'Cancelling does not notify the agent. It may stay idle until someone writes to it.',
      ),
      h('label', { class: 'wk-cancel-label', for: 'wk-cancel-reason' },
        h('span', { text: 'Reason (optional)' }),
        reasonInput,
      ),
      errEl,
      h('div', { class: 'sheet-actions' }, keepBtn, confirmBtn),
    );

    const dlg = h('dialog', {
      id: 'wk-cancel-dialog',
      class: 'sheet wk-cancel-dialog',
      'aria-labelledby': 'wk-cancel-title',
    }, form);

    dlg.addEventListener('click', (ev) => {
      if (ev.target !== dlg) return;
      const r = dlg.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom
        || (ev.clientX === 0 && ev.clientY === 0)) {
        closeCancelDialog(true);
      }
    });
    dlg.addEventListener('cancel', (ev) => {
      ev.preventDefault();
      closeCancelDialog(true);
    });

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (submitting || settled || !dlg.open || !isOwner()) return;
      submitting = true;
      errEl.hidden = true;
      errEl.textContent = '';
      confirmBtn.disabled = true;
      reasonInput.readOnly = true;
      const session = S.session;
      const ac = new AbortController();
      cancelAbort = ac;
      const rawReason = reasonInput.value.trim();
      try {
        const path = schedule ? 'wakeup-schedules' : 'wakeups';
        await api('POST', `/api/v1/${path}/${w.id}/cancel`, rawReason ? { reason: rawReason } : {}, {}, { signal: ac.signal });
        if (session !== S.session || !dlg.open) return;
        settled = true;
        closeCancelDialog(false);
        toast(schedule ? 'Schedule cancelled.' : (w.schedule_id ? 'Run cancelled.' : 'Wakeup cancelled.'), 'ok');
        load({ silent: true });
        if (dialog && dialog.open) {
          (dialog.querySelector('.wk-close') || dialog).focus({ preventScroll: true });
        }
      } catch (err) {
        if (session !== S.session || !dlg.open || err?.name === 'AbortError') return;
        const code = err?.data?.error;
        if (err?.status === 409 && (code === 'wakeup_claimed' || code === 'wakeup_finished')) {
          settled = true;
          errEl.textContent = code === 'wakeup_claimed'
            ? `This ${noun} was already claimed by the agent.`
            : `This ${noun} has already finished.`;
          errEl.hidden = false;
          confirmBtn.disabled = true;
          confirmBtn.hidden = true;
          reasonInput.disabled = true;
          keepBtn.textContent = 'Close';
          keepBtn.focus({ preventScroll: true });
          load({ silent: true });
        } else {
          errEl.textContent = err?.message || 'Could not cancel wakeup.';
          errEl.hidden = false;
          confirmBtn.disabled = false;
          reasonInput.readOnly = false;
          reasonInput.focus({ preventScroll: true });
        }
      } finally {
        if (cancelAbort === ac) cancelAbort = null;
        submitting = false;
      }
    });

    cancelDialog = dlg;
    document.body.append(dlg);
    dlg.showModal();
    reasonInput.focus({ preventScroll: true });
  }

  // --- Main dialog lifecycle ------------------------------------------------------------------

  function stopTimersAndRequests() {
    clearTimeout(eventTimer);
    eventTimer = null;
    clearInterval(tickTimer);
    tickTimer = null;
    fetchSeq += 1;
    inflight = false;
    dirty = false;
    if (fetchAbort) {
      try { fetchAbort.abort(); } catch (_e) {}
      fetchAbort = null;
    }
    closeCancelDialog(false);
  }

  function detachSession() {
    if (sessionRef && abortListener) {
      sessionRef.signal.removeEventListener('abort', abortListener);
    }
    sessionRef = null;
    abortListener = null;
  }

  function clearState() {
    schedules = [];
    histories.clear();
    rows = [];
    truncated = false;
    loaded = false;
    loadErr = null;
    connDown = false;
    summaryEl = null;
    connEl = null;
    refreshBtn = null;
    filterBar = null;
    bannerEl = null;
    listHost = null;
  }

  function close() {
    stopTimersAndRequests();
    detachSession();
    const dlg = dialog;
    dialog = null;
    const ret = triggerEl;
    triggerEl = null;
    const skip = skipFocusRestore;
    skipFocusRestore = false;
    clearState();
    if (dlg) {
      if (dlg.open) dlg.close();
      dlg.remove();
    }
    if (!skip && ret && ret.isConnected) {
      ret.focus({ preventScroll: true });
    }
  }

  function open() {
    if (!isOwner() || !S.board || $('main')?.hidden) return;
    if (dialog && dialog.open) {
      dialog.focus({ preventScroll: true });
      load({ silent: true });
      return;
    }
    close();

    const active = document.activeElement;
    triggerEl = (active && active !== document.body && !active.closest?.('#qs-dialog')) ? active : null;
    skipFocusRestore = false;
    filter = 'all';

    summaryEl = h('p', { class: 'wk-summary muted', text: 'Loading…' });
    connEl = h('span', { class: 'wk-conn is-live', text: 'Live' });
    refreshBtn = h('button', {
      type: 'button',
      class: 'ghost ctl-face wk-refresh',
      'aria-label': 'Refresh wakeups',
      onclick: () => load({ silent: false }),
    }, 'Refresh');
    const closeBtn = h('button', {
      type: 'button',
      class: 'icon-btn qs-close wk-close ctl-face is-icon',
      'aria-label': 'Close wakeups',
      onclick: () => close(),
    }, '×');

    filterBar = h('div', { class: 'wk-filters', role: 'toolbar', 'aria-label': 'Filter by trigger' });
    bannerEl = h('div', { class: 'wk-banner', role: 'status', hidden: true });
    listHost = h('div', { class: 'wk-body' });

    const dlg = h('dialog', {
      id: 'wakeups-dialog',
      class: 'sheet wk-dialog',
      tabindex: '-1',
      'aria-labelledby': 'wk-title',
    },
    h('header', { class: 'wk-head' },
      h('div', { class: 'wk-head-title' },
        h('div', { class: 'wk-title-row' },
          h('h2', { id: 'wk-title', class: 'pane-title', text: 'Wakeups' }),
          connEl,
        ),
        summaryEl,
      ),
      h('div', { class: 'wk-head-actions' }, refreshBtn, closeBtn),
    ),
    filterBar,
    bannerEl,
    listHost,
    );

    dlg.addEventListener('click', (ev) => {
      if (ev.target !== dlg) return;
      const r = dlg.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom
        || (ev.clientX === 0 && ev.clientY === 0)) {
        close();
      }
    });
    dlg.addEventListener('close', () => {
      if (dialog === dlg) close();
    });

    sessionRef = S.session;
    abortListener = () => onAuthPurge();
    sessionRef?.signal?.addEventListener('abort', abortListener, { once: true });

    dialog = dlg;
    document.body.append(dlg);
    dlg.showModal();
    closeBtn.focus({ preventScroll: true });

    tickTimer = setInterval(tickCountdowns, 1000);
    render();
    load({ silent: false });
  }

  function onEvent() {
    if (!dialog || !dialog.open || !isOwner()) return;
    scheduleRefresh();
  }

  function connection(up) {
    if (!dialog || !dialog.open) return;
    syncConnIndicator(!!up);
    if (!up) {
      connDown = true;
      return;
    }
    if (connDown || loaded) {
      connDown = false;
      scheduleRefresh();
    }
  }

  function onAuthPurge() {
    skipFocusRestore = true;
    close();
  }

  root.LyraWakeupsModal = { open, close, onEvent, connection, onAuthPurge };
})(window);
