// Lyra agent-details.js: the open part of an agent's row in the sidebar: facts, connection details, model and effort, context
// and compaction, delivery controls. Lazy since Task #478: app.js asks for it while the board loads when a row was left
// open, and at idle otherwise.
(function (root) {
  'use strict';

  function workLink(a) {
    const w = a.current_work;
    if (!w) return null;
    if (w.kind === 'task' && w.task) {
      return h('button', { type: 'button', class: 'work-link', 'data-tip': workHint(w), onclick: () => goToWork(a.current_work) },
      w.project ? h('span', { class: 'muted', text: w.project.name + ' › ' }) : null,
      h('span', { text: `#${w.task.id} ${w.task.title}` }));
    }
    if (w.kind === 'project') {
      return h('button', { type: 'button', class: 'work-link', 'data-tip': workHint(w), onclick: () => goToWork(a.current_work) },
        `${w.project ? w.project.name : 'Project'} chat`);
    }
    return h('button', { type: 'button', class: 'work-link', 'data-tip': workHint(w), onclick: () => goToWork(a.current_work) },
    `Replying to ${w.from ? w.from.display_name : 'a message'}`, h('span', { class: 'muted tnum', text: ` #${w.message_id}` }));
  }

  function supportsImages(agent) { return !!(agent && agent.presence && agent.presence.capabilities &&
    agent.presence.capabilities.images === true); }

  function rowAdder(dl) {
    return (k, v, cls) => dl.append(h('dt', { class: cls || null, text: k }), h('dd', { class: cls || null }, v));
  }

  function agentDetails(a, id) {
    const p = a.presence || {};
    const mcp = onDemand(p);
    const st = p.status || {};
    const kv = h('dl', { class: 'kv' });
    const add = rowAdder(kv);
    const role = roleName(a);
    if (role) add('Role', role);
    const away = !p.online || p.effective_status === 'offline' || p.effective_status === 'stale';
    if (mcp) add('Status', [statusPill(a), h('span', { class: 'muted' }, p.last_activity_at
      ? [' · Last MCP call ', agoNode(p.last_activity_at)] : ' · No MCP calls yet')]);
    else add('Status', [statusPill(a), p.effective_since ? h('span', { class: 'muted' }, ' since ', agoNode(p.effective_since)) : null,
      away && p.last_checkin_at ? h('span', { class: 'muted' }, ' · last check-in ', agoNode(p.last_checkin_at)) : null]);
    const link = workLink(a);
    if (link) add(a.current_work.kind === 'reply' ? 'Replying' : 'Working on', link);
    if (p.effective_status === 'stale') {
      const quiet = p.effective_since && S.board && S.board.settings ? p.effective_since - S.board.settings.progress_stale_sec : null;
      add('Progress', h('span', { class: 'muted' }, quiet ? ['no progress update since ', agoNode(quiet)] : 'no recent progress update'));
    }
    // Problems only: a detached stream promotes its plumbing rows, in the warning tone.
    const detached = p.effective_status === 'detached' || st.attached === false;
    if (!mcp && detached) {
      add('Stream', 'not attached', 'is-warn');
      add('Consumer', consumerNode(a), 'is-warn');
      add('Wake', wakeNode(a.control), 'is-warn');
    }
    add(mcp ? 'Client' : 'Host', [mcp ? mcpLabel(p) : p.host ? hostName(p.host) : 'unknown',
      h('span', { class: 'muted', text: ' · @' + a.handle })]);
    const pl = a.pool ? (S.board.pools || []).find((x) => x.id === a.pool.id) : null;
    if (!mcp && pl && isLocalPool(pl)) {
      const li = pl.local_info || {};
      const lm = [localModelText(li), [li.engine, formatContextTokens(li.context_tokens)].filter(Boolean).join(' · ')].filter(Boolean).join(' · ');
      if (lm) add('Local model', lm);
      const spd = localSpeedNode(li);
      const hw = localHardwareText(li);
      if (spd || hw) {
        add('Speed', [
          ...(Array.isArray(spd) ? spd : spd ? [spd] : []),
          spd && hw ? ' · ' : null,
          hw ? h('span', { class: 'tnum', text: hw }) : null,
        ]);
      }
    }
    if (a.spend) add('Billing', h('button', { type: 'button', class: 'work-link', 'data-act': 'spend', 'data-focus': 'spend-' + a.id, text: a.spend.text,
      onclick: (ev) => openSpend({ pool: pl?.id, agent: a.id }, ev.currentTarget) }));
    else if (!mcp) add('Pool', a.pool
      ? (pl && isLocalPool(pl) ? `${poolDisplayName(pl)} (Local · Unlimited)`
        : `${pl ? poolDisplayName(pl) : a.pool.label}${a.pool.is_reporter ? ' (usage reporter)' : ''}`)
      : 'Not in a pool');
    const lg = a.legatus;
    if (lg) add('Legatus', [lg.text, lg.pill && ' ', lg.pill && h('span', { class: 'pill ' + lg.tone, 'data-tip': lg.tip, text: lg.pill })]);

    const queueTip = mcp ? 'Inspect or clear pending messages' : 'Inspect live work and waiting queue';
    const queueSub = mcp
      ? ` · ${a.waiting || 0} pending`
      : ` · ${a.waiting || 0} waiting${a.unconfirmed ? `, ${a.unconfirmed} unconfirmed` : ''}`;
    const links = h('div', { class: 'agent-links' },
      h('button', { type: 'button', class: 'work-link', 'data-act': 'work-inspector', 'data-tip': queueTip,
        onclick: (ev) => openWorkInspector(a.id, ev.currentTarget) },
      mcp ? 'Pending' : 'Queue', h('span', { class: 'muted', text: queueSub })),
      h('button', { type: 'button', class: 'work-link', 'data-act': 'agent-memory', 'data-tip': 'Inspect agent knowledge and private diary',
        onclick: (ev) => openAgentMemoryDrawer(a.id, ev.currentTarget) }, 'Memory & diary'));

    const supportsCompact = a.status === 'admitted' && p.capabilities?.compact === true;
    const showContext = supportsCompact || typeof st.context_pct === 'number';
    const dk = h('dl', { class: 'kv' });
    const addD = rowAdder(dk);
    if (mcp) {
      addD('Protocol', 'Remote MCP');
      addD('Provider', providerName(p.provider));
      addD('Client', mcpLabel(p));
    } else {
      if (!showContext) addD('Context', 'unknown');
      addD('Runtime', [p.provider ? prov(p.provider, 14) : null, ' ',
        [providerName(p.provider), p.runtime, p.connector].filter(Boolean).join(' · ') || 'unknown']);
    }
    addD('Delivery', (p.modes || ['queue']).map(modeLabel).join(', '));
    addD('Images', supportsImages(a) ? 'accepted' : 'text only');
    if (!mcp && !detached) {
      addD('Stream', st.attached === false ? 'not attached' : st.attached ? 'attached' : 'unknown');
      addD('Consumer', consumerNode(a));
      addD('Wake', wakeNode(a.control));
    }
    addD('Address', a.address || 'unknown');
    const diag = h('details', { class: 'agent-diag' },
      h('summary', { 'data-focus': 'diag-' + a.id }, h('span', { text: 'Connection details' }),
        h('span', { class: 'muted agent-diag-sub', text: [p.runtime, p.connector].filter(Boolean).join(' · ') })), dk);
    if (S.agentDiagOpen.has(a.id)) diag.open = true;
    diag.addEventListener('toggle', () => { if (diag.open) S.agentDiagOpen.add(a.id); else S.agentDiagOpen.delete(a.id); });

    return h('div', { class: 'agent-details', id }, kv, links, diag, mcp ? null : modelSection(a),
      !mcp && showContext ? compactSection(a, { supportsCompact }) : null, controlSection(a));
  }

  function controlSection(a) {
    const muted = isMuted(a.id);
    const box = h('section', { class: 'model-ctl control-ctl', 'aria-label': `Control for ${a.display_name}` });
    const badge = a.status !== 'admitted' ? h('span', { class: 'pill bad model-state', role: 'status', text: 'Revoked' })
      : a.hold ? h('span', { class: 'pill hold model-state', role: 'status', text: 'Held' }) : null;
    if (badge) box.append(h('div', { class: 'model-ctl-head' }, h('span', { class: 'model-ctl-title', text: 'Control' }), badge));
    if (a.status !== 'admitted') {
      box.append(h('div', { class: 'model-ctl-actions control-actions' },
        h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => readmit(a) }, 'Re-admit')));
      return box;
    }
    const holdNote = a.hold ? ['Held ', agoNode(a.hold.since), a.hold.reason ? ` · ${a.hold.reason}` : '', '. Messages wait on the server.'] : null;
    box.append(
      h('div', { class: 'model-ctl-actions control-actions' },
        h('button', { type: 'button', class: 'primary ctl-face', onclick: () => openWith(a) }, 'Message'),
        h('button', { type: 'button', class: 'ghost ctl-face', 'data-act': 'edit-avatar', 'aria-label': 'Edit name & avatar',
          'data-tip': 'Edit name & avatar', onclick: () => openAvatarDialog(a) }, 'Edit profile'),
        wakeButton(a)),
      h('div', { class: 'control-switches', role: 'group', 'aria-label': `Delivery and alert controls for ${a.display_name}` },
        h('button', { type: 'button', role: 'switch', class: 'control-switch-row is-hold', 'aria-checked': String(!!a.hold),
          'data-focus': 'hold-' + a.id, 'data-act': 'hold', 'data-tip': 'Stop handing it new messages without revoking access',
          onclick: () => setHold(a, !a.hold) },
        h('span', { class: 'control-switch-text' }, h('span', { text: 'Hold delivery' }),
          holdNote ? h('small', { class: 'hold-inline-note' }, holdNote) : null),
        h('span', { class: 'notify-switch', 'aria-hidden': 'true' })),
        h('button', { type: 'button', role: 'switch', class: 'control-switch-row', 'aria-checked': String(muted),
          'data-focus': 'mute-' + a.id, 'data-act': 'mute', onclick: () => { toggleIn(S.view.mutedAgentIds, a.id); renderAgents(); } },
        h('span', { class: 'control-switch-text' }, h('span', { text: 'Mute notifications' })),
        h('span', { class: 'notify-switch', 'aria-hidden': 'true' }))),
      h('div', { class: 'control-danger' }, h('button', { type: 'button', class: 'danger ctl-face', onclick: () => revoke(a) }, 'Revoke')));
    return box;
  }

  function compactSection(a, opts) {
    const supportsCompact = opts ? opts.supportsCompact !== false : (a.status === 'admitted' && a.presence?.capabilities?.compact === true);
    const st = (a.presence && a.presence.status) || {};
    const row = a.compact;
    const state = row?.status;
    const pending = state === 'queued' || state === 'pending_turn_end';
    const busy = !!S.compactBusy[a.id];
    const at = row ? (row.acked_at || row.updated_at) : 0;
    const fresh = state === 'applied' && at && Date.now() / 1000 - at < 600;
    const labels = { queued: 'Queued', pending_turn_end: 'After this turn', applying: 'Compacting…', applied: 'Compacted', failed: 'Failed' };
    const showPill = supportsCompact && labels[state] && (state !== 'applied' || fresh);
    const tone = state === 'failed' ? 'bad' : state === 'applied' ? 'ok' : 'info';
    const box = h('section', { class: 'model-ctl context-ctl', 'aria-label': 'Context for ' + a.display_name });
    const head = h('div', { class: 'model-ctl-head' }, h('span', { class: 'model-ctl-title', text: 'Context' }),
      showPill ? h('span', { class: 'pill model-state ' + tone, role: 'status', text: labels[state] }) : null);
    if (supportsCompact) {
      const acts = h('div', { class: 'model-ctl-actions' },
        h('button', { type: 'button', class: 'ghost ctl-face', 'data-focus': 'compact-' + a.id, 'data-act': 'compact',
          disabled: busy || pending || state === 'applying', onclick: () => changeCompact(a) }, 'Compact now'));
      if (pending) acts.append(h('button', { type: 'button', class: 'ghost ctl-face', 'data-focus': 'compact-cancel-' + a.id,
        'data-act': 'compact-cancel', disabled: busy, onclick: () => {
          const cur = a.compact;                      // live: a repaint can lag (a drag); cancel only a request still pending
          if (cur && (cur.status === 'queued' || cur.status === 'pending_turn_end') && cur.request_id) changeCompact(a, cur.request_id);
        } }, 'Cancel'));
      head.append(acts);
    }
    box.append(head);
    if (typeof st.context_pct === 'number') {
      box.append(meter('', st.context_pct, Math.round(st.context_pct) + '%', { name: 'Context used', cls: ctxBand(st.context_pct) }));
    }
    if (!supportsCompact) {
      box.append(h('p', { class: 'model-ctl-desc muted', text: (typeof st.context_pct === 'number' ? '' : 'Usage unknown. ') + 'Compaction unavailable on this runtime.' }));
      return box;
    }
    const auto = st.auto_compact_paused ? 'Auto paused: the last one freed too little'
      : Number.isInteger(st.auto_compact_pct) ? `Auto at ${st.auto_compact_pct}%` : 'Auto off';
    const parts = [typeof st.context_pct === 'number' ? null : 'Usage unknown', auto];
    let last = null;
    if (state === 'applied') {
      const b = row.before_pct == null ? null : Math.round(row.before_pct) + '%';
      const f = row.after_pct == null ? null : Math.round(row.after_pct) + '%';
      const figs = b && f ? `${b} → ${f}, ` : b ? `from ${b}, ` : f ? `to ${f}, ` : '';
      const prefix = row.origin === 'auto' ? 'last auto ' : 'last ';
      last = h('span', {}, prefix, figs, agoNode(at));
    }
    box.append(h('p', { class: 'model-ctl-foot' }, parts.filter(Boolean).join(' · '), last ? ' · ' : null, last));
    if (state === 'failed' || S.compactError[a.id]) {
      box.append(h('p', { class: 'error model-ctl-error', role: 'alert', text: S.compactError[a.id] || row.error || 'Compaction failed.' }));
    }
    return box;
  }

  // --- Stage 5D: model and effort, strictly from the agent's reported model_catalog -------------------
  // S.modelDraft keeps the owner's unsaved choice per agent across re-renders (board refreshes, events);
  // S.modelNote holds a short per-agent message (an error, "Refresh requested").

  function modelSection(a) {
    const ctl = B.modelControl(a);
    const cat = ctl.catalog;
    const sel = B.modelSelection(a, S.modelDraft[a.id]);
    const status = B.modelStatus(a.model_config, cat, a.presence?.status);
    const note = S.modelNote[a.id];
    const busy = S.modelBusy[a.id];
    const locked = !ctl.ready || !!busy;
    const model = cat ? cat.models.find((m) => m.id === sel.model) : null;
    const changed = B.modelChanged(a, S.modelDraft[a.id]);
    const box = h('section', { class: 'model-ctl', 'aria-label': `Model and effort for ${a.display_name}`, 'data-agent-id': a.id });
    box.append(h('div', { class: 'model-ctl-head' },
      h('span', { class: 'model-ctl-title', text: 'Model' }),
      status ? h('span', { class: `pill model-state ${status.tone}`.trim(), 'data-status': status.status, role: 'status',
        'data-tip': status.detail || null, text: status.status === 'failed' || !status.pending ? status.label : `${status.label}: ${status.detail}` }) : null,
      h('button', { type: 'button', class: 'quiet model-refresh ctl-face is-icon', 'data-act': 'model-refresh', 'data-focus': `model-refresh-${a.id}`,
        'aria-label': 'Refresh model list', disabled: !ctl.canRefresh || !!busy,
        'data-tip': ctl.canRefresh ? 'Refresh model list' : 'The agent must be online', onclick: () => refreshCatalog(a) }, icon('rotateCcw', 15))));
    if (cat && cat.models.length) {
      const modelSel = h('select', { 'data-focus': `model-${a.id}`, 'aria-label': `Model for ${a.display_name}`, disabled: locked,
        onchange: (ev) => {
          const m = cat.models.find((x) => x.id === ev.target.value);
          const prev = S.modelDraft[a.id] || sel;
          const nextEffort = B.pickEffort(m, prev.effort);
          const keptExplicit = !!(S.modelDraft[a.id] && S.modelDraft[a.id].effortExplicit
            && nextEffort && prev.effort && nextEffort.toLowerCase() === prev.effort.toLowerCase());
          S.modelDraft[a.id] = { model: m.id, effort: nextEffort, effortExplicit: keptExplicit };
          renderAgents();
        } },
      ...cat.models.map((m) => h('option', { value: m.id, selected: m.id === sel.model, text: m.label })));
      const row = h('div', { class: 'model-ctl-row' }, h('label', {}, 'Model', modelSel));
      if (model && model.efforts.length) {
        row.append(h('label', {}, 'Effort', h('select', { 'data-focus': `effort-${a.id}`, 'aria-label': `Effort for ${a.display_name}`,
          disabled: locked, onchange: (ev) => { S.modelDraft[a.id] = { model: sel.model, effort: ev.target.value, effortExplicit: true }; renderAgents(); } },
        ...model.efforts.map((e) => h('option', { value: e, selected: e === sel.effort, text: e })))));
      } else {
        row.append(h('p', { class: 'model-ctl-noeffort muted', text: 'No effort options for this model' }));
      }
      box.append(row);
      if (model && model.description) box.append(h('p', { class: 'model-ctl-desc muted is-clamped', 'data-tip': model.description, text: model.description }));
    }
    if (!ctl.ready) box.append(h('p', { class: 'model-ctl-note', 'data-reason': ctl.reason, text: ctl.note }));
    if (status && status.status === 'failed') box.append(h('p', { class: 'error model-ctl-error', role: 'alert', text: status.detail }));
    if (note) box.append(h('p', { class: (note.bad ? 'error ' : 'muted ') + 'model-ctl-msg', role: note.bad ? 'alert' : 'status', text: note.text }));
    if ((changed && !locked) || busy === 'apply' || (status && status.cancellable)) {
      const actions = h('div', { class: 'model-ctl-actions' });
      if ((changed && !locked) || busy === 'apply') {
        actions.append(h('button', { type: 'button', class: 'primary ctl-face', 'data-act': 'model-apply',
          'data-focus': `model-apply-${a.id}`, disabled: locked, onclick: () => applyModel(a, sel) },
        busy === 'apply' ? 'Applying…' : 'Apply'));
      }
      if (status && status.cancellable) {
        actions.append(h('button', { type: 'button', class: 'ghost ctl-face', 'data-act': 'model-cancel', 'data-focus': `model-cancel-${a.id}`,
          disabled: !!busy, onclick: () => cancelModel(a) }, 'Cancel'));
      }
      box.append(actions);
    }
    return box;
  }

  async function modelCall(a, kind, run) {
    S.modelBusy[a.id] = kind;
    delete S.modelNote[a.id];
    renderAgents();
    try { await run(); }
    catch (e) { S.modelNote[a.id] = { bad: true, text: `Could not ${kind === 'apply' ? 'apply' : kind === 'cancel' ? 'cancel' : 'refresh'}: ${e.message}` }; }
    finally { delete S.modelBusy[a.id]; renderAgents(); }
  }

  function applyModel(a, sel) {
    return modelCall(a, 'apply', async () => {
      const base = B.modelSelection(a, null);
      const draft = S.modelDraft[a.id];
      const modelOnly = !!(draft && !draft.effortExplicit && sel.model && sel.model !== base.model);
      const r = await api('PUT', `/api/v1/admin/principals/${a.id}/model-config`, B.modelRequest(sel, { modelOnly }));
      const live = agentById(a.id);
      if (live && r && r.model_config) live.model_config = r.model_config;   // the principal event confirms it
      delete S.modelDraft[a.id];
    });
  }

  function cancelModel(a) {
    return modelCall(a, 'cancel', async () => {
      const r = await api('DELETE', `/api/v1/admin/principals/${a.id}/model-config`);
      const live = agentById(a.id);
      if (live && live.model_config) live.model_config = (r && r.model_config) || Object.assign({}, live.model_config, { status: 'cancelled' });
    });
  }

  function refreshCatalog(a) {
    return modelCall(a, 'refresh', async () => {
      await api('POST', `/api/v1/admin/principals/${a.id}/model-catalog/refresh`, {});
      S.modelNote[a.id] = { bad: false, text: 'Refresh requested. The list updates when the connector answers.' };
    });
  }

  function renderMachineDetails(host, mem, disk, gpu, aliased, detailsId) {
    const m = host.metrics || {};
    const details = h('div', { class: 'rail-details', id: detailsId });
    if (mem.p != null) details.append(meter('RAM', mem.p, mem.gb || `${Math.round(mem.p)}%`));
    if (disk.p != null) details.append(meter(disk.label, disk.p, disk.gb || `${Math.round(disk.p)}% used`));
    if (disk.vols.length > 1) {
      const volList = h('div', { class: 'rail-submeters', 'aria-label': 'Disk volumes' });
      for (const v of disk.vols) {
        if (v.p != null) volList.append(meter(v.label, v.p, v.gb, { sub: true }));
      }
      if (volList.childElementCount) details.append(volList);
    }
    if (gpu) {
      const gpuList = h('div', { class: 'rail-gpu-list', 'aria-label': 'GPUs' });
      gpu.gpus.forEach((g, idx) => {
        const title = gpu.gpus.length > 1 ? `GPU ${idx + 1} · ${g.name}` : g.name;
        const item = h('div', { class: 'rail-gpu-item' },
          h('div', { class: 'rail-gpu-head' },
            h('span', { class: 'rail-gpu-name', text: title }),
            g.util != null ? h('span', { class: 'rail-gpu-util', text: `Util ${Math.round(pct(g.util))}%` }) : null));
        if (g.vPct != null) {
          item.append(meter('VRAM', g.vPct, g.vText, { sub: true, ariaLabel: `${title} VRAM ${Math.round(pct(g.vPct))}% used` }));
        } else if (g.util != null) {
          item.append(meter('Compute', g.util, `${Math.round(pct(g.util))}%`, { sub: true, ariaLabel: `${title} compute ${Math.round(pct(g.util))}%` }));
        } else {
          item.append(h('span', { class: 'rail-sub', text: 'GPU telemetry unavailable' }));
        }
        gpuList.append(item);
      });
      details.append(gpuList);
    }
    const kv = h('dl', { class: 'kv' });
    const add = (k, v) => { if (v != null && v !== '') kv.append(h('dt', { text: k }), h('dd', {}, v)); };
    add('Host name', host.host);
    add('System', [m.os, m.arch].filter(Boolean).join(', '));
    add('CPU cores', m.cpu_count != null ? String(m.cpu_count) : null);
    add('Address', m.ip);
    add('Uptime', m.uptime_sec != null ? uptime(m.uptime_sec) : null);
    add('Reported', agoNode(host.last_seen_at));
    details.append(kv);
    if (host.last_seen_at && now() - host.last_seen_at > 600) {
      details.append(h('span', { class: 'stale-note', text: 'Telemetry is stale (no check-in for over 10 minutes).' }));
    }
    if (!Object.keys(m).length) details.append(h('p', { class: 'muted', text: 'No telemetry reported for this host yet.' }));
    details.append(h('div', { class: 'rail-actions' },
      h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => openHostDialog(host), _d: host }, 'Rename machine'),
      aliased ? h('button', { type: 'button', class: 'quiet ctl-face', onclick: () => saveHostAlias(host.host, null), _d: host }, 'Use the host name') : null));
    return details;
  }

  function renderPoolDetails(pool, li, local, runtimeSummary, detailsId) {
    const details = h('div', { class: 'rail-details', id: detailsId });
    const kv = h('dl', { class: 'kv' });
    const add = (k, v) => { if (v) kv.append(h('dt', { text: k }), h('dd', {}, v)); };
    add('Provider', [prov(pool.provider, 14), ' ', providerName(pool.provider)]);
    if (local) {
      const vramBar = localVramBar(li);
      if (vramBar) details.append(vramBar);
      add('Model', localModelText(li));
      add('Engine', li.engine);
      add('Speed', localSpeedNode(li));
      add('Context', formatContextTokens(li.context_tokens));
      add('Slots', localSlotsText(li));
      add('Updated', pool.reported_at ? agoNode(pool.reported_at) : 'waiting');
      details.append(kv);
    } else {
      const rows = poolMeterRows(pool);
      details.append(...(rows.length ? rows : [h('p', { class: 'muted', text: 'No usage reported yet.' })]));
      add('Runtime', runtimeSummary);
      add('Subscription', pool.subscription);
      add('Reporter', pool.reporter ? pool.reporter.display_name : 'none assigned');
      add('Reported', pool.reported_at ? agoNode(pool.reported_at) : 'never');
      add('Notes', pool.notes);
      details.append(kv);
      if (pool.reporter && pool.stale) details.append(h('span', { class: 'stale-note', text: pool.reporter.online
        ? 'Waiting for a fresh report (reporter online).' : 'Stale: reporter offline or no recent report.' }));
    }
    return details;
  }

  root.LyraAgentDetails = { render: agentDetails, renderMachineDetails, renderPoolDetails };
})(window);
