// Lyra message-details.js: the Delivery details dialog of a message (#lifecycle-dialog): its timestamps, the time each
// stage took, tokens and cost (Task #474) and the delivery attempts. Lazy since Task #478. The live status and the
// receipts under a message are lifecycle.js, which the first paint needs.
(function (root) {
  'use strict';

  function preciseTime(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const t = new Intl.DateTimeFormat([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(d);
    return `${t}.${String(d.getMilliseconds()).padStart(3, '0')}`;
  }

  function fmtMs(ms) {
    if (ms == null) return 'n/a';
    if (ms < 1000) return `${Math.round(ms)} ms`;
    const s = ms / 1000;
    if (s < 60) return `${fmtNum(s, 1)} s`;
    return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  }

  const DURATIONS = [['client_to_server', 'Browser to server'], ['server_to_claim', 'Server to claim'],
    ['claim_to_agent_read', 'Claim to agent read'], ['agent_think_to_reply', 'Agent think to reply'],
    ['total_round_trip', 'Total round trip']];

  // Only the newest request may render: closing the dialog or opening another message cancels the rest.
  let detailsSeq = 0;

  let detailsAbort = null;

  function cancel() {
    detailsSeq += 1;
    if (detailsAbort) { detailsAbort.abort(); detailsAbort = null; }
  }
  // The close event is queued: if another message reopened the dialog meanwhile, keep that request.
  $('lifecycle-dialog').addEventListener('close', () => { if (!$('lifecycle-dialog').open) cancel(); });

  async function open(m) {
    cancel();
    const seq = detailsSeq;
    const ac = new AbortController();
    detailsAbort = ac;
    const body = clear($('lifecycle-body'));
    body.dataset.messageId = String(m.id);
    body.append(h('p', { class: 'muted', text: 'Loading…' }));
    $('lifecycle-title').textContent = 'Delivery details';
    if (!$('lifecycle-dialog').open) $('lifecycle-dialog').showModal();
    let r;
    try { r = await api('GET', `/api/v1/messages/${m.id}/lifecycle`, undefined, {}, { signal: ac.signal }); }
    catch (e) {
      if (seq !== detailsSeq || e.name === 'AbortError') return;
      clear(body).append(h('p', { class: 'error', text: e.message }));
      return;
    }
    if (seq !== detailsSeq || !$('lifecycle-dialog').open) return;
    detailsAbort = null;
    clear(body);
    const stateCls = { delivered: 'ok', failed: 'bad', cancelled: '', unconfirmed: 'warn', waiting: 'info' }[r.state] || '';
    body.append(h('div', { class: 'storage-head' },
      h('span', { class: 'muted', text: `Message #${r.message_id}${m.body ? ': ' + m.body.slice(0, 60) : ''}` }),
      h('span', { class: 'pill ' + stateCls, text: r.state })));
    const steps = [['Sent from this browser', r.client_sent_at], ['Received by the server', r.server_received_at],
      ['Claimed by the agent connector', r.first_claimed_at], ['Read by the agent', r.agent_read_at],
      [r.progress_phase ? `Progress: ${r.progress_phase.replace('_', ' ')}` : 'Progress', r.progress_updated_at]];
    if (r.replied_at || !r.reacted_at) steps.push(['Reply received', r.replied_at]);
    if (r.reacted_at) steps.push([r.reaction_emoji ? `Reacted ${r.reaction_emoji}` : 'Reacted', r.reacted_at]);
    if (r.cancelled_at) steps.push(['Cancelled', r.cancelled_at]);
    if (r.failed_at) steps.push(['Failed', r.failed_at]);
    body.append(h('ol', { class: 'lc-steps' }, steps.map(([label, ts]) => h('li', { class: ts ? '' : 'is-missing' },
      h('span', { text: label }),
      ts ? h('time', { datetime: new Date(ts * 1000).toISOString(), 'data-tip': fullTime(ts), text: preciseTime(ts) })
        : h('span', { class: 'muted', text: 'not yet' })))));
    const d = r.durations_ms || {};
    const max = Math.max(1, ...DURATIONS.map(([k]) => d[k] || 0));
    body.append(h('div', { class: 'dur', role: 'list', 'aria-label': 'Stage latency' },
      DURATIONS.map(([k, label]) => {
        const fill = h('span', { class: 'fill' + (k === 'total_round_trip' ? ' ok' : '') });
        fill.style.width = (d[k] != null ? Math.max(1.5, 100 * d[k] / max) : 0) + '%';
        return h('div', { class: 'dur-row' + (k === 'total_round_trip' ? ' is-total' : ''), role: 'listitem' },
          h('span', { text: label }), h('span', { class: 'track' }, fill), h('span', { class: 'val', text: fmtMs(d[k]) }));
      })));
    if (Array.isArray(r.usage) && r.usage.length) {
      body.append(h('h3', { text: 'Token & cost' }), h('div', { class: 'lc-usage', role: 'list', 'aria-label': 'Token and cost' }, r.usage.map((u) => {
        const meta = [u.cost_text ? (u.cost_source === 'partial' ? `${u.cost_text} (partial)` : u.cost_text) : 'unpriced'];
        if (u.pool_share_est != null) meta.push(`~${u.pool_share_est}% of 5h pool (est.)`);
        if (u.outcome && u.outcome !== 'ok') meta.push(u.outcome);
        return h('div', { class: 'lc-u-row', role: 'listitem' },
          h('div', { class: 'lc-u-top' },
            h('span', { class: 'lc-u-who' }, h('strong', { text: u.display_name || '' }), u.model ? h('span', { class: 'muted', text: ` · ${u.model}` }) : null),
            h('span', { class: 'lc-u-tot tnum', text: `${u.tokens_text || '—'} tok · ${meta.join(' · ')}` })),
          u.breakdown_text ? h('div', { class: 'lc-u-brk muted tnum', text: u.breakdown_text }) : null);
      })));
    }
    const attempts = r.attempts || [];
    body.append(h('h3', { text: `Delivery attempts (${attempts.length})` }));
    if (attempts.length) {
      body.append(h('table', { class: 'attempts' },
        h('thead', {}, h('tr', {}, ['#', 'Claimed', 'Lease until', 'Outcome'].map((t) => h('th', { scope: 'col', text: t })))),
        h('tbody', {}, attempts.map((a, i) => h('tr', {},
          h('td', { text: String(i + 1) }), h('td', { text: preciseTime(a.claimed_at) }),
          h('td', { text: preciseTime(a.lease_until) }),
          h('td', { text: a.outcome ? `${a.outcome}${a.outcome_at ? ' at ' + preciseTime(a.outcome_at) : ''}` : 'open' }))))));
    } else {
      body.append(h('p', { class: 'muted', text: 'Not claimed by the agent yet.' }));
    }
  }

  root.LyraMessageDetails = { open, cancel };
})(window);
