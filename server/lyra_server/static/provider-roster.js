// Task #509: Provider-grouped agent roster, pool quota/spend bars, and quota pool jump (lazy bundle).
(function (root) {
  'use strict';

  var RUNTIME_LABELS = {
    antigravity: 'Antigravity CLI',
    codex: 'Codex CLI',
    'claude-code': 'Claude Code',
    claude: 'Claude Code',
    grok: 'Grok CLI',
    kimi: 'Kimi CLI',
  };

  // Legatus names every ACP client "acp".
  function runtimeLabel(rt, provider) {
    var k = String(rt || '').trim().toLowerCase();
    if (k === 'acp') k = { google: 'antigravity', moonshot: 'kimi', xai: 'grok' }[provider] || k;
    return k ? RUNTIME_LABELS[k] || String(rt).trim() : null;
  }

  function poolRuntimeSummary(agents) {
    var out = [];
    var list = agents || [];
    for (var i = 0; i < list.length; i++) {
      var a = list[i];
      var label = runtimeLabel(a && a.presence && a.presence.runtime, a && a.presence && a.presence.provider);
      if (label && !out.includes(label)) out.push(label);
    }
    return out.join(', ');
  }

  // Remaining quota at a glance: the primary (weekly) window and, when reported, the 5 h or session window,
  // grouped when a pool reports multiple named model groups.
  function quotaBars(pool) {
    var bars = B.quotaBars(pool);
    if (!bars.length) return h('span', { class: 'rail-sub', text: 'quota unknown' });
    var grouped = bars.some(function (b) { return b.group; });
    var children = [];
    var lastGroup = null, section = null;
    for (var i = 0; i < bars.length; i++) {
      var b = bars[i];
      if (grouped && b.group && b.group !== lastGroup) {
        lastGroup = b.group;
        // Task #362: each model group is one section; a low one carries the red accent, its header stays calm.
        var low = B.quotaLevels(pool).some(function (level) { return level.group === b.group && level.remaining < 10; });
        section = h('span', { class: 'qbar-section' + (low ? ' is-low' : '') },
          h('span', { class: 'qbar-group' + (low ? ' is-low' : ''), text: b.group }));
        section._k = 'qsec:' + b.group;
        children.push(section);
      }
      var zero = Math.round(b.remaining) === 0;
      var fill = h('span', { class: 'fill ' + b.cls });
      fill.style.width = (zero ? 0 : pct(b.remaining)) + '%';
      var prefix = b.name + ': ' + Math.round(b.remaining) + '% left';
      var text = quotaText(prefix, b.resets_at) + paceText(b.pace);
      var attrs = Object.assign(
        { class: 'qbar' + (b.short ? ' is-short' : '') + (b.cls === 'bad' ? ' is-low' : '') + (zero ? ' is-zero' : ''),
          'data-tip': text, 'data-window': b.label },
        resetAttrs(prefix, b.resets_at));
      if (b.group) attrs['data-group'] = b.group;
      var ts = resetAt(b.resets_at), sec = ts == null ? 0 : Math.floor(ts - now());
      var bar = h('span', attrs,
        h('span', { class: 'qbar-label', text: b.label }),
        h('span', { class: 'track', role: 'img', 'aria-label': text + (b.cls === 'bad' ? ', low' : '') }, fill),
        h('span', { class: 'qbar-val tnum', text: Math.round(b.remaining) + '%' }),
        zero && sec > 0 ? h('span', { class: 'qbar-reset tnum', text: 'resets ' + uptime(sec) }) : null);
      paceTick(bar, b.pace, b.remaining, b.win);
      bar._k = 'qbar:' + (b.group || '') + ':' + b.label;
      if (grouped && section && b.group) section.append(bar); else children.push(bar);
    }
    return h('span', { class: 'quota-bars' + (grouped ? ' is-grouped' : '') }, children);
  }

  function spendNode(pool) {
    var s = pool.spend || {}, m = pool.month;
    var cap = null;
    if (m && m.cap_nanos) {
      var cls = m.over_cap ? 'bad' : m.warning ? 'warn' : 'ok';
      var text = quotaText('Month ' + m.amount_text + ' of ' + m.cap_text + ' cap', m.resets_at) + ' · a soft cap, nothing is held';
      var fill = h('span', { class: 'fill ' + cls });
      fill.style.width = pct(m.used_pct) + '%';
      cap = h('span', { class: 'qbar cap-bar' + (cls === 'bad' ? ' is-low' : ''), 'data-tip': text },
        h('span', { class: 'qbar-label', text: 'Cap' }), h('span', { class: 'track', role: 'img', 'aria-label': text }, fill),
        h('span', { class: 'qbar-val tnum', text: Math.round(m.used_pct) + '%' }));
      cap._k = 'cap';
    }
    return h('span', { class: 'spend tnum' }, s.text, s.chip ? h('span', { class: 'rail-sub', text: s.chip }) : null,
      s.warning ? h('span', { class: 'spend-warn', text: s.warning }) : null, cap);
  }

  function poolGroup(pool, agents, opts) {
    var expanded = S.view.expandedPoolIds.includes(pool.id);
    var detailsId = 'pool-details-' + pool.id;
    var displayName = poolDisplayName(pool);
    var local = isLocalPool(pool);
    var li = local ? (pool.local_info || {}) : null;
    // Show CLI/runtime instead of raw account_label (which may hold email addresses) in the sidebar.
    var seen = [norm(pool.label), norm(displayName)];
    var phrase = function (hay, needle) { return (' ' + hay + ' ').includes(' ' + needle + ' '); };
    var distinct = function (v) {
      var k = norm(v);
      if (!k || seen.some(function (x) { return x === k || phrase(x, k) || (k.length >= 3 && x.includes(k)); })) return null;
      seen.push(k);
      return v;
    };
    var runtimeSummary = poolRuntimeSummary(agents);
    var isApi = pool.pool_kind === 'api';
    var runtimeSub = local ? distinct(localModelText(li) || runtimeSummary) : null;
    var plan = local ? null : distinct(pool.subscription);
    var lowInfo = !local ? B.quotaLowInfo(pool) : null;
    var low = !!(lowInfo && lowInfo.remaining < 10);
    var localSummary = local ? localRailSummary(li) : null;
    var tipParts = local
      ? [displayName, 'Local · Unlimited', localModelText(li), li.engine, localHardwareText(li), localSpeedText(li)]
      : [displayName, runtimeSummary, pool.subscription, isApi && pool.spend && pool.spend.text, isApi && pool.spend && pool.spend.warning].concat(low ? ['Quota low'] : []);
    var cardData = { id: pool.id, isApi: isApi };
    var card = h('button', { type: 'button', class: 'rail-card pool-card' + (low ? ' is-low' : '') + (local ? ' is-local' : ''),
      'aria-expanded': !isApi && String(expanded), 'aria-controls': !isApi && detailsId, 'aria-haspopup': isApi && 'dialog',
      'data-pool-id': pool.id, 'data-focus': 'pool-' + pool.id, 'data-tip': tipParts.filter(Boolean)
        .filter(function (v, i, arr) { return arr.findIndex(function (x) { return norm(x) === norm(v); }) === i; }).join(', '),
      _d: cardData,
      onclick: function (ev) { return cardData.isApi ? openSpend({ pool: cardData.id }, ev.currentTarget) : (toggleIn(S.view.expandedPoolIds, cardData.id), renderAgents()); } },
      h('span', { class: 'rail-title' }, rosterGrip(),
        opts && opts.singlePool ? h('span', { class: 'pool-prov-ico', 'aria-hidden': 'true' }, prov(pool.provider, 16)) : null,
        h('span', { class: 'rail-name', text: displayName }),
        railChev(expanded && !isApi)),
      runtimeSub ? h('span', { class: 'rail-sub', text: runtimeSub }) : null,
      local ? h('span', { class: 'pill ok local-badge', text: 'Local · Unlimited' })
        : (plan ? h('span', { class: 'pill info', text: plan }) : null),
      local ? (localSummary ? h('span', { class: 'rail-sub local-summary tnum', text: localSummary }) : null)
        : isApi ? spendNode(pool) : quotaBars(pool));
    card._patch = true;
    var details = expanded && !isApi ? lazySidebarDetails(function (M) { return M.renderPoolDetails(pool, li, local, runtimeSummary, detailsId); }, detailsId) : null;
    var pScope = 'pool:' + pool.id;
    var rail = railGroup(card, agents, details, !agents.some(function (a) { return a.presence.online; }), {
      page: S.agentPages.groups[pScope] || 1,
      scope: pScope,
      label: displayName + ' agent pages',
      sync: function (p) { S.agentPages.groups[pScope] = p; },
      onPage: function (p, dir) {
        S.agentPages.groups[pScope] = p;
        renderAgents();
        var rg = $('roster-groups');
        focusListPager(rg && rg.querySelector('[data-pager-scope="' + CSS.escape(pScope) + '"]'), dir, liveControl(rg));
      },
    });
    rail.setAttribute('data-reorder-scope', 'pool');
    rail.setAttribute('data-reorder-provider', providerKey(pool.provider));
    rail.setAttribute('data-reorder-key', String(pool.id));
    rail._k = pScope;
    if (S.poolJump && S.poolJump.id === pool.id && Date.now() < S.poolJump.started + JUMP_MS) {
      rail.classList.add('is-jump-target');
      rail.style.animationDelay = (S.poolJump.started - Date.now()) + 'ms';
    }
    return rail;
  }

  function renderByProvider(rootEl, admitted) {
    var pools = S.board.pools || [];
    var byProvider = new Map();
    var ensure = function (key) {
      var k = providerKey(key);
      if (!byProvider.has(k)) byProvider.set(k, { pools: [], unpooled: [] });
      return byProvider.get(k);
    };
    pools.forEach(function (p) { ensure(p.provider).pools.push(p); });
    admitted.filter(function (a) { return !a.pool; }).forEach(function (a) { ensure(a.presence && a.presence.provider).unpooled.push(a); });
    var collapsed = S.view.expandedProviderIds;
    var ordered = B.sortWithOrder(Array.from(byProvider.entries()), currentRosterOrder().providers,
      function (e) { return e[0]; }, function (x, y) { return x[0].localeCompare(y[0]); });
    for (var i = 0; i < ordered.length; i++) {
      (function (entry) {
        var key = entry[0], group = entry[1];
        var isCollapsed = collapsed.includes(key);
        var singlePool = group.pools.length === 1 && group.unpooled.length === 0 && !isCollapsed;
        var mcpCount = group.unpooled.filter(function (a) { return onDemand(a.presence); }).length;
        var activeCount = admitted.filter(function (a) {
          return (a.pool ? group.pools.some(function (p) { return p.id === a.pool.id; }) : group.unpooled.includes(a))
            && a.presence.online && !onDemand(a.presence);
        }).length;
        var headData = { key: key };
        var head = h('button', { type: 'button', class: 'provider-head quiet', 'data-focus': 'provider:' + key, 'aria-expanded': String(!isCollapsed),
          _d: headData,
          onclick: function () { toggleIn(S.view.expandedProviderIds, headData.key); renderAgents(); } },
          h('span', { class: 'ph-name' }, rosterGrip(), prov(key, 18), providerName(key)),
          isCollapsed && group.pools.some(function (p) { var info = B.quotaLowInfo(p); return info && info.remaining < 10; })
            ? h('span', { class: 'pill bad', text: 'Quota low' }) : null,
          h('span', { class: 'muted tnum', text: B.providerPoolCountText(group.pools, activeCount, mcpCount) }));
        head._patch = true;
        var section = h('section', { class: 'provider-section' + (singlePool ? ' is-single-pool' : ''), 'data-provider': key,
          'data-reorder-scope': 'provider', 'data-reorder-key': key }, head);
        if (!isCollapsed) {
          var poolItems = providerRosterItems(key, group.pools, group.unpooled, admitted);
          var pagedPools = B.paginate(poolItems, S.agentPages.pools[key] || 1, B.LIST_PAGE_SIZE);
          S.agentPages.pools[key] = pagedPools.page;
          for (var j = 0; j < pagedPools.items.length; j++) {
            var item = pagedPools.items[j];
            section.append(item.pool ? poolGroup(item.pool, item.agents, { singlePool: singlePool }) : unpooledRail(item));
          }
          if (pagedPools.pages > 1) {
            var pScope = 'pools:' + key;
            section.append(h('div', { 'data-pager-scope': pScope },
              listPagerFor(pagedPools.page, pagedPools.pages, poolItems.length, B.LIST_PAGE_SIZE, providerName(key) + ' pool pages',
                function (p, dir) {
                  S.agentPages.pools[key] = p;
                  renderAgents();
                  var rg = $('roster-groups');
                  focusListPager(rg && rg.querySelector('[data-pager-scope="' + CSS.escape(pScope) + '"]'), dir, liveControl(rg));
                }, { compact: true })));
          }
        }
        section._k = 'prov:' + key;
        rootEl.append(section);
      })(ordered[i]);
    }
    if (!byProvider.size) rootEl.append(h('p', { class: 'list-empty', text: 'No account pools yet.' }));
  }

  function showQuotaPool(pool) {
    var jump = { id: pool.id, started: Date.now() };
    S.poolJump = jump;
    S.view.agentGroupMode = 'provider';
    if (!S.view.expandedPoolIds.includes(pool.id)) S.view.expandedPoolIds.push(pool.id);
    var key = providerKey(pool.provider);
    S.view.expandedProviderIds = S.view.expandedProviderIds.filter(function (k) { return k !== key; });
    var provPools = stablePools(key, ((S.board && S.board.pools) || []).filter(function (p) { return providerKey(p.provider) === key; }));
    var poolIdx = provPools.findIndex(function (p) { return p.id === pool.id; });
    if (poolIdx >= 0) S.agentPages.pools[key] = B.pageForIndex(poolIdx, B.LIST_PAGE_SIZE);
    saveView(); renderAgents();
    if (!mqDesktop.matches) setTab('agents');
    var card = document.querySelector('.pool-card[data-pool-id="' + pool.id + '"]');
    if (!card) return;
    var group = card.closest('.rail-group');
    group.scrollIntoView({ block: 'nearest' });
    setTimeout(function () {
      if (S.poolJump !== jump) return;
      S.poolJump = null;
      var current = document.querySelector('.pool-card[data-pool-id="' + pool.id + '"]');
      if (current) current.closest('.rail-group').classList.remove('is-jump-target');
    }, JUMP_MS);
    card.focus({ preventScroll: true });
  }

  root.LyraProviderRoster = {
    runtimeLabel: runtimeLabel,
    poolRuntimeSummary: poolRuntimeSummary,
    quotaBars: quotaBars,
    spendNode: spendNode,
    poolGroup: poolGroup,
    renderByProvider: renderByProvider,
    showQuotaPool: showQuotaPool,
  };
})(window);
