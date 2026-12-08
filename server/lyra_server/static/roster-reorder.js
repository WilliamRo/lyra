// Lyra roster-reorder.js: lazy vertical drag-to-reorder & Alt+Shift+Arrow engine for #roster.
// Supports variable-height panels across agents, machines, providers and sub-pools, plus
// Mobile Reorder/Done mode, cross-page keyboard moves, edge auto-scroll and optimistic sync.
(function (root) {
  'use strict';

  var DRAG_THRESHOLD_PX = 6;
  var AUTO_SCROLL_EDGE = 48;
  var AUTO_SCROLL_MAX_PX = 14;
  var CLICK_SUPPRESS_MS = 250;

  function create(opts) {
    var B = opts.board;
    var rosterGroups = opts.rosterGroups;
    var getRoster = opts.getRoster;
    var getStore = opts.getStore;
    var suppressClickUntil = 0;
    var drag = null;

    function containerAgentKeys(pagerScope) {
      var admitted = (S.board && S.board.agents ? S.board.agents : []).filter(function (a) { return a.status === 'admitted'; });
      if (!pagerScope) return [];
      if (pagerScope === 'host:__unknown__') {
        var placed = new Set();
        (S.board && S.board.hosts ? S.board.hosts : []).forEach(function (host) {
          (host.agent_ids || []).forEach(function (id) {
            var a = agentById(id);
            if (a && a.status === 'admitted') placed.add(a.id);
          });
        });
        return stableAgents(admitted.filter(function (a) { return !placed.has(a.id); })).map(function (a) { return a.id; });
      }
      if (pagerScope.indexOf('host:') === 0) {
        var host = (S.board && S.board.hosts ? S.board.hosts : []).find(function (h) { return h.host === pagerScope.slice(5); });
        return host ? stableAgents(host.agent_ids.map(agentById).filter(function (a) { return a && a.status === 'admitted'; })).map(function (a) { return a.id; }) : [];
      }
      if (pagerScope.indexOf('pool:') === 0) {
        var poolId = Number(pagerScope.slice(5));
        return stableAgents(admitted.filter(function (a) { return a.pool && a.pool.id === poolId; })).map(function (a) { return a.id; });
      }
      if (pagerScope.indexOf('unpooled:') === 0) {
        var pk = pagerScope.slice(9);
        return stableAgents(admitted.filter(function (a) { return !a.pool && agentProviderKey(a) === pk; })).map(function (a) { return a.id; });
      }
      return [];
    }

    function presentRosterKeys(scope, provKey) {
      var b = S.board || {};
      var admitted = (b.agents || []).filter(function (a) { return a.status === 'admitted'; });
      if (scope === 'agent') return stableAgents(admitted).map(function (a) { return a.id; });
      if (scope === 'host') return stableHosts(b.hosts || []).map(function (h) { return h.host; });
      if (scope === 'provider') {
        var keys = new Set();
        (b.pools || []).forEach(function (p) { keys.add(providerKey(p.provider)); });
        admitted.filter(function (a) { return !a.pool; }).forEach(function (a) { keys.add(providerKey(a.presence && a.presence.provider)); });
        return B.sortWithOrder(Array.from(keys), currentRosterOrder().providers, function (k) { return k; },
          function (x, y) { return String(x).localeCompare(String(y)); });
      }
      if (scope === 'pool' && provKey) {
        return stablePools(provKey, (b.pools || []).filter(function (p) { return providerKey(p.provider) === provKey; })).map(function (p) { return p.id; });
      }
      return [];
    }

    function rosterItemLabel(scope, key) {
      if (scope === 'agent') {
        var a = agentById(Number(key));
        return (a && a.display_name) || String(key);
      }
      if (scope === 'host') {
        var hr = hostRow(String(key));
        return (hr && (hr.display_name || hr.host)) || String(key);
      }
      if (scope === 'provider') return providerName(String(key));
      if (scope === 'pool') {
        var pl = (S.board && S.board.pools ? S.board.pools : []).find(function (p) { return p.id === Number(key); });
        return pl ? poolDisplayName(pl) : String(key);
      }
      return String(key);
    }

    function announceRosterOrder(msg) {
      var el = $('roster-order-status');
      if (!el) return;
      el.textContent = '';
      requestAnimationFrame(function () { el.textContent = msg; });
    }

    async function drainRosterOrderSaves(gen) {
      while (S.rosterOrderPending && !isGuest() && gen === S.rosterOrderGen) {
        var toSave = S.rosterOrderPending;
        S.rosterOrderPending = null;
        var st = getStore ? getStore() : null;
        try {
          var res = await api('PUT', '/api/v1/admin/roster-order', toSave);
          if (isGuest() || gen !== S.rosterOrderGen) return;
          var confirmed = B.sanitizeRosterOrder(res && res.roster_order ? res.roster_order : toSave);
          S.rosterOrderConfirmed = confirmed;
          if (!S.rosterOrderPending) {
            if (S.view) S.view.rosterOrder = confirmed;
            if (S.board) S.board.roster_order = confirmed;
            if (st) st.view.patch({ rosterOrder: confirmed });
          }
        } catch (e) {
          if (isGuest() || gen !== S.rosterOrderGen) return;
          if (!S.rosterOrderPending) {
            var baseline = B.sanitizeRosterOrder(S.rosterOrderConfirmed);
            if (S.view) S.view.rosterOrder = baseline;
            if (S.board) S.board.roster_order = baseline;
            if (st) st.view.patch({ rosterOrder: baseline });
            renderAgents();
            if (MOD.senate && MOD.senate.renderControl && S.board && currentTab() === 'senate') MOD.senate.renderControl();
            toast((e && e.message) || 'Could not save roster order.', 'bad');
          }
        }
      }
      if (gen === S.rosterOrderGen) S.rosterOrderSaving = 0;
    }

    function saveRosterOrder(nextOrder, restoreFocusKey) {
      if (isGuest()) return;
      var st = getStore ? getStore() : null;
      var clean = B.sanitizeRosterOrder(nextOrder);
      if (!S.rosterOrderConfirmed) {
        S.rosterOrderConfirmed = B.sanitizeRosterOrder((S.board && S.board.roster_order) || (S.view && S.view.rosterOrder));
      }
      S.pendingRosterFocusKey = restoreFocusKey || null;
      if (S.view) S.view.rosterOrder = clean;
      if (S.board) S.board.roster_order = clean;
      if (st) st.view.patch({ rosterOrder: clean });
      renderAgents();
      if (MOD.senate && MOD.senate.renderControl && S.board && currentTab() === 'senate') MOD.senate.renderControl();
      S.rosterOrderPending = clean;
      if (!S.rosterOrderSaving) {
        S.rosterOrderSaving = 1;
        drainRosterOrderSaves(S.rosterOrderGen);
      }
    }

    function resetOrder() {
      if (isGuest()) return;
      saveRosterOrder(B.sanitizeRosterOrder(null), null);
      announceRosterOrder('Roster order reset to default');
    }

    function cancelTouchBridge() {
      try { root.LyraLongPress && root.LyraLongPress.instance && root.LyraLongPress.instance.cancel && root.LyraLongPress.instance.cancel(); } catch (_e) {}
    }

    function hideTips() {
      var t = document.getElementById('lyra-tip');
      if (t) t.hidden = true;
    }

    function typedKey(scope, rawKey) {
      return scope === 'agent' || scope === 'pool' ? Number(rawKey) : String(rawKey);
    }

    function findTarget(ev, cfg) {
      var allowButtonClick = cfg && cfg.allowButtonClick;
      if (!rosterGroups || isGuest()) return null;
      var t = ev.target;
      if (!t || !t.closest) return null;
      if (t.closest('.list-pager, .agent-details, .rail-details, .agent-work, input, textarea, select, a')) return null;
      var grip = t.closest('.roster-grip');
      var touchLike = ev.pointerType && ev.pointerType !== 'mouse';
      if (touchLike && !grip) return null;
      if (!grip && !allowButtonClick) {
        var btn = t.closest('button');
        if (btn && !btn.matches('.agent-main, .rail-card[data-host], .rail-card.pool-card, .provider-head')) return null;
      }
      var handle = t.closest('.agent-row, .rail-card[data-host], .rail-card.pool-card, .provider-head');
      if (!handle) return null;
      var item = handle.closest('[data-reorder-scope]');
      if (!item || !rosterGroups.contains(item)) return null;
      var scope = item.getAttribute('data-reorder-scope');
      var rawKey = item.getAttribute('data-reorder-key');
      if (!scope || !rawKey) return null;
      var prov = item.getAttribute('data-reorder-provider') || null;
      var container = scope === 'agent' ? item.closest('.rail-agents') : item.parentElement;
      if (!container) return null;
      return {
        item: item,
        handle: handle,
        grip: grip,
        captureEl: grip || handle,
        scope: scope,
        providerKey: prov,
        rawKey: rawKey,
        key: typedKey(scope, rawKey),
        container: container,
        railGroup: scope === 'agent' ? container.closest('.rail-group') : null,
      };
    }

    function siblingsFor(scope, providerKey, container) {
      if (!container) return [];
      return Array.from(container.children).filter(function (el) {
        if (!el.getAttribute || el.getAttribute('data-reorder-scope') !== scope) return false;
        if (scope === 'pool' && el.getAttribute('data-reorder-provider') !== providerKey) return false;
        return true;
      });
    }

    function setDragClasses(on) {
      if (!drag) return;
      drag.container.classList.toggle('is-reordering', on);
      drag.item.classList.toggle('is-dragging', on);
      if (drag.railGroup) drag.railGroup.classList.toggle('is-reordering-agents', on);
      document.body.classList.toggle('is-roster-dragging', on);
    }

    function clearTransforms() {
      if (!drag || !drag.items) return;
      for (var i = 0; i < drag.items.length; i++) {
        drag.items[i].el.style.transform = '';
      }
    }

    function stopAutoScroll() {
      if (drag && drag.rafId) {
        cancelAnimationFrame(drag.rafId);
        drag.rafId = 0;
      }
      if (drag) drag.autoScrollDir = 0;
    }

    function updateLayout(curY) {
      if (!drag || !drag.active) return;
      drag.lastY = curY;
      var roster = getRoster();
      var scrollDelta = roster ? (roster.scrollTop - drag.startScrollTop) : 0;
      var rawDelta = (curY - drag.startY) / (drag.scale || 1) + scrollDelta;
      var clamped = Math.max(drag.minDelta, Math.min(drag.maxDelta, rawDelta));
      drag.item.style.transform = 'translate3d(0, ' + clamped + 'px, 0)';
      var dragTop = drag.origTop + clamped;
      var dragBottom = dragTop + drag.origHeight;
      var target = drag.origIdx;
      if (clamped > 0) {
        for (var i = drag.origIdx + 1; i < drag.items.length; i++) {
          if (dragBottom > drag.items[i].top + drag.items[i].height / 2) target = i;
          else break;
        }
      } else if (clamped < 0) {
        for (var j = drag.origIdx - 1; j >= 0; j--) {
          if (dragTop < drag.items[j].top + drag.items[j].height / 2) target = j;
          else break;
        }
      }
      if (target !== drag.curIdx) {
        drag.curIdx = target;
        for (var k = 0; k < drag.items.length; k++) {
          if (k === drag.origIdx) continue;
          var shift = 0;
          if (target > drag.origIdx && k > drag.origIdx && k <= target) shift = -drag.dragSpan;
          else if (target < drag.origIdx && k >= target && k < drag.origIdx) shift = drag.dragSpan;
          drag.items[k].el.style.transform = shift ? ('translate3d(0, ' + shift + 'px, 0)') : '';
        }
      }
    }

    function stepAutoScroll() {
      if (!drag || !drag.active || !drag.autoScrollDir) {
        if (drag) drag.rafId = 0;
        return;
      }
      var roster = getRoster();
      if (!roster) { drag.rafId = 0; return; }
      var before = roster.scrollTop;
      roster.scrollTop = Math.max(0, Math.min(roster.scrollHeight - roster.clientHeight, before + drag.autoScrollDir));
      if (roster.scrollTop !== before) updateLayout(drag.lastY);
      drag.rafId = requestAnimationFrame(stepAutoScroll);
    }

    function updateAutoScroll(curY) {
      if (!drag || !drag.active) return;
      var roster = getRoster();
      if (!roster || roster.scrollHeight <= roster.clientHeight) { stopAutoScroll(); return; }
      var rr = roster.getBoundingClientRect();
      var speed = 0;
      if (curY < rr.top + AUTO_SCROLL_EDGE && roster.scrollTop > 0) {
        speed = -Math.max(4, Math.min(AUTO_SCROLL_MAX_PX, (rr.top + AUTO_SCROLL_EDGE - curY) / 3));
      } else if (curY > rr.bottom - AUTO_SCROLL_EDGE && roster.scrollTop < roster.scrollHeight - roster.clientHeight) {
        speed = Math.max(4, Math.min(AUTO_SCROLL_MAX_PX, (curY - (rr.bottom - AUTO_SCROLL_EDGE)) / 3));
      }
      drag.autoScrollDir = speed;
      if (speed && !drag.rafId) drag.rafId = requestAnimationFrame(stepAutoScroll);
      else if (!speed && drag.rafId) stopAutoScroll();
    }

    function activateDrag() {
      if (!drag || drag.active) return false;
      var sibs = siblingsFor(drag.scope, drag.providerKey, drag.container);
      if (sibs.length < 2) return false;
      var origIdx = sibs.indexOf(drag.item);
      if (origIdx === -1) return false;

      cancelTouchBridge();
      hideTips();
      if (drag.captureEl && drag.captureEl.setPointerCapture) {
        try { drag.captureEl.setPointerCapture(drag.pointerId); } catch (_e) {}
      }
      var roster = getRoster();
      var scrollTop = roster ? roster.scrollTop : 0;
      var sc = (typeof opts.getScale === 'function' ? opts.getScale() : 1) || 1;
      drag.scale = sc;
      var items = sibs.map(function (el) {
        var r = el.getBoundingClientRect();
        return {
          el: el,
          rawKey: el.getAttribute('data-reorder-key'),
          top: r.top / sc + scrollTop,
          height: r.height / sc,
        };
      });
      var gap = items.length > 1
        ? Math.max(0, items[1].top - (items[0].top + items[0].height))
        : (parseFloat(getComputedStyle(drag.container).rowGap) || 0);
      var orig = items[origIdx];
      drag.active = true;
      drag.startScrollTop = scrollTop;
      drag.items = items;
      drag.origIdx = origIdx;
      drag.curIdx = origIdx;
      drag.origTop = orig.top;
      drag.origHeight = orig.height;
      drag.gap = gap;
      drag.dragSpan = orig.height + gap;
      drag.minDelta = items[0].top - orig.top;
      var last = items[items.length - 1];
      drag.maxDelta = (last.top + last.height) - (orig.top + orig.height);

      S.rosterDrag = { active: true };
      setDragClasses(true);
      updateLayout(drag.lastY);
      return true;
    }

    function unbindWindowListeners() {
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerEnd);
      window.removeEventListener('pointercancel', onPointerCancel);
      window.removeEventListener('keydown', onDragKeyDown, true);
      window.removeEventListener('blur', onWindowCancel);
      document.removeEventListener('visibilitychange', onVisibilityCancel);
      document.removeEventListener('touchstart', onMultiTouchCancel, true);
    }

    function teardownDrag(commit) {
      if (!drag) return;
      unbindWindowListeners();
      stopAutoScroll();
      var cur = drag;
      if (cur.captureEl && cur.captureEl.hasPointerCapture && cur.captureEl.hasPointerCapture(cur.pointerId)) {
        try { cur.captureEl.releasePointerCapture(cur.pointerId); } catch (_e) {}
      }
      var wasActive = cur.active;
      clearTransforms();
      setDragClasses(false);
      drag = null;
      opts.setDragActive ? opts.setDragActive(false) : (S.rosterDrag = { active: false });

      var flushPending = wasActive && S.rosterRenderPending;
      if (wasActive) suppressClickUntil = Date.now() + CLICK_SUPPRESS_MS;
      if (commit && wasActive && cur.curIdx !== cur.origIdx) {
        var targetItem = cur.items[cur.curIdx];
        var place = cur.curIdx > cur.origIdx ? 'after' : 'before';
        applyMove(cur.scope, cur.providerKey, cur.key, typedKey(cur.scope, targetItem.rawKey), place, null, cur.pagerScope);
        if (flushPending && typeof renderNeeds === 'function') renderNeeds();
        return;
      }
      if (flushPending) {
        renderAgents();
        if (typeof renderNeeds === 'function') renderNeeds();
      }
    }

    function applyMove(scope, providerKey, movedKey, targetKey, place, restoreFocusKey, pagerScope) {
      var order = currentRosterOrder();
      var presentAll = presentRosterKeys(scope, providerKey);
      var customList = scope === 'agent' ? order.agents
        : scope === 'host' ? order.hosts
          : scope === 'provider' ? order.providers
            : ((order.pools && order.pools[providerKey]) || []);
      var nextList = B.commitRosterMove(customList, presentAll, movedKey, targetKey, place, B.ROSTER_ORDER_MAX);
      var nextOrder = B.sanitizeRosterOrder(order);
      if (scope === 'agent') nextOrder.agents = nextList;
      else if (scope === 'host') nextOrder.hosts = nextList;
      else if (scope === 'provider') nextOrder.providers = nextList;
      else if (scope === 'pool' && providerKey) {
        nextOrder.pools = Object.assign({}, nextOrder.pools);
        if (nextList.length) nextOrder.pools[providerKey] = nextList;
        else delete nextOrder.pools[providerKey];
      }
      if (B.isSameRosterOrder(order, nextOrder)) {
        if (S.rosterRenderPending) renderAgents();
        return false;
      }
      saveRosterOrder(nextOrder, restoreFocusKey);
      var updatedScope = scope === 'agent' && pagerScope ? containerAgentKeys(pagerScope)
        : presentRosterKeys(scope, providerKey);
      var idx = updatedScope.findIndex(function (k) { return String(k) === String(movedKey); });
      var label = rosterItemLabel(scope, movedKey) || String(movedKey);
      if (idx >= 0) {
        announceRosterOrder(label + ' moved to position ' + (idx + 1) + ' of ' + updatedScope.length);
      }
      return true;
    }

    function beginTracking(info, meta) {
      teardownDrag(false);
      var pt = meta.pointerType || 'mouse';
      if (pt !== 'mouse' && info.grip && info.grip.setPointerCapture) {
        try { info.grip.setPointerCapture(meta.pointerId); } catch (_e) {}
      }
      drag = {
        pointerId: meta.pointerId,
        pointerType: pt,
        scope: info.scope,
        providerKey: info.providerKey,
        key: info.key,
        rawKey: info.rawKey,
        item: info.item,
        handle: info.handle,
        captureEl: info.captureEl,
        container: info.container,
        railGroup: info.railGroup,
        pagerScope: info.container && info.container.dataset ? info.container.dataset.pagerScope : null,
        startX: meta.startX,
        startY: meta.startY,
        lastY: meta.lastY != null ? meta.lastY : meta.startY,
        active: false,
        startScrollTop: 0,
        items: null,
        origIdx: -1,
        curIdx: -1,
        origTop: 0,
        origHeight: 0,
        gap: 0,
        dragSpan: 0,
        minDelta: 0,
        maxDelta: 0,
        rafId: 0,
        autoScrollDir: 0,
      };
      window.addEventListener('pointermove', onPointerMove);
      window.addEventListener('pointerup', onPointerEnd);
      window.addEventListener('pointercancel', onPointerCancel);
      window.addEventListener('keydown', onDragKeyDown, true);
      window.addEventListener('blur', onWindowCancel);
      document.addEventListener('visibilitychange', onVisibilityCancel);
      document.addEventListener('touchstart', onMultiTouchCancel, { capture: true, passive: true });
    }

    function onPointerDown(ev) {
      if (isGuest()) return;
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      if (ev.isPrimary === false) return;
      var info = findTarget(ev);
      if (!info) return;
      if (info.grip && ev.pointerType !== 'mouse') cancelTouchBridge();
      beginTracking(info, {
        pointerId: ev.pointerId,
        pointerType: ev.pointerType || 'mouse',
        startX: ev.clientX,
        startY: ev.clientY,
        lastY: ev.clientY,
      });
    }

    function onPointerMove(ev) {
      if (!drag || ev.pointerId !== drag.pointerId) return;
      drag.lastY = ev.clientY;
      if (!drag.active) {
        if (Math.abs(ev.clientY - drag.startY) < DRAG_THRESHOLD_PX) return;
        if (!activateDrag()) { teardownDrag(false); return; }
      }
      if (ev.cancelable) ev.preventDefault();
      updateLayout(ev.clientY);
      updateAutoScroll(ev.clientY);
    }

    function onPointerEnd(ev) {
      if (!drag || ev.pointerId !== drag.pointerId) return;
      teardownDrag(true);
    }

    function onPointerCancel(ev) {
      if (drag && ev.pointerId !== drag.pointerId) return;
      teardownDrag(false);
    }

    function onDragKeyDown(ev) {
      if (ev.key === 'Escape' && drag && drag.active) {
        ev.preventDefault();
        ev.stopPropagation();
        teardownDrag(false);
      }
    }

    function onWindowCancel() { teardownDrag(false); }
    function onVisibilityCancel() { if (document.hidden) teardownDrag(false); }
    function onMultiTouchCancel(ev) {
      if (ev.touches && ev.touches.length > 1) teardownDrag(false);
    }

    function onCaptureClick(ev) {
      if (Date.now() < suppressClickUntil) {
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      if (ev.target && ev.target.closest && ev.target.closest('.roster-grip')) {
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      if (S.rosterReorderMode && ev.target && ev.target.closest) {
        if (ev.target.closest('.list-pager, .quiet-disclosure')) return;
        if (ev.target.closest('.agent-main, .agent-work, .rail-card[data-host], .rail-card.pool-card, .provider-head')) {
          ev.preventDefault();
          ev.stopPropagation();
        }
      }
    }

    function onCaptureContextMenu(ev) {
      if ((drag && drag.active) || Date.now() < suppressClickUntil || S.rosterReorderMode) {
        ev.preventDefault();
        ev.stopPropagation();
      }
    }

    function keyboardReorder(keyName, explicitFocusKey, targetEl) {
      if (isGuest()) return false;
      var roster = getRoster();
      if (!roster) return false;
      var activeEl = targetEl || (explicitFocusKey ? roster.querySelector('[data-focus="' + CSS.escape(explicitFocusKey) + '"]') : document.activeElement);
      if (!activeEl || !roster.contains(activeEl)) return false;
      var item = activeEl.closest('[data-reorder-scope]');
      if (!item || !rosterGroups || !rosterGroups.contains(item)) return false;
      var scope = item.getAttribute('data-reorder-scope');
      var rawKey = item.getAttribute('data-reorder-key');
      var prov = item.getAttribute('data-reorder-provider') || null;
      var container = scope === 'agent' ? item.closest('.rail-agents') : item.parentElement;
      if (!scope || !rawKey || !container) return false;
      var focusKey = explicitFocusKey || activeEl.getAttribute('data-focus') || null;
      var movedKey = typedKey(scope, rawKey);
      var dir = keyName === 'ArrowDown' ? 1 : -1;
      var pagerScope = container.dataset ? container.dataset.pagerScope : null;
      var scopeKeys = scope === 'agent' && pagerScope ? containerAgentKeys(pagerScope) : presentRosterKeys(scope, prov);
      var curIdx = scopeKeys.findIndex(function (k) { return String(k) === String(movedKey); });
      var nextIdx = curIdx + dir;
      if (curIdx === -1 || nextIdx < 0 || nextIdx >= scopeKeys.length) return true;
      var targetKey = scopeKeys[nextIdx];
      var nextPage = B.pageForIndex(nextIdx, B.LIST_PAGE_SIZE);
      if (scope === 'agent' && pagerScope) {
        S.agentPages.groups[pagerScope] = nextPage;
      } else if (scope === 'host') {
        S.agentPages.hosts = nextPage;
      } else if (scope === 'pool' && prov) {
        S.agentPages.pools[prov] = nextPage;
      }
      applyMove(scope, prov, movedKey, targetKey, dir > 0 ? 'after' : 'before', focusKey, pagerScope);
      return true;
    }

    function onRosterKeyDown(ev) {
      if (isGuest()) return;
      if (!(ev.altKey && ev.shiftKey && !ev.ctrlKey && !ev.metaKey)) return;
      if (ev.key !== 'ArrowUp' && ev.key !== 'ArrowDown') return;
      if (!ev.target || !ev.target.closest || !ev.target.closest('[data-reorder-scope]')) return;
      ev.preventDefault();
      ev.stopPropagation();
      keyboardReorder(ev.key, null, ev.target);
    }

    function adoptPointer(buf) {
      if (!buf || buf.cancelled) return;
      var info = findTarget({ target: buf.target, pointerType: buf.pointerType, button: 0 });
      if (!info) return;
      beginTracking(info, buf);
      if (Math.abs(buf.lastY - buf.startY) >= DRAG_THRESHOLD_PX) {
        if (!activateDrag()) { teardownDrag(false); return; }
        updateLayout(buf.lastY);
        if (buf.released) teardownDrag(true);
      } else if (buf.released) {
        teardownDrag(false);
      }
    }

    function cancelDrag() { teardownDrag(false); }
    function isActive() { return !!(drag && drag.active); }

    if (rosterGroups) {
      rosterGroups.addEventListener('pointerdown', onPointerDown, true);
      rosterGroups.addEventListener('click', onCaptureClick, true);
      rosterGroups.addEventListener('contextmenu', onCaptureContextMenu, true);
    }
    var roster = getRoster();
    if (roster) roster.addEventListener('keydown', onRosterKeyDown, true);

    return {
      adoptPointer: adoptPointer,
      cancelDrag: cancelDrag,
      isActive: isActive,
      keyboardReorder: keyboardReorder,
      resetOrder: resetOrder,
    };
  }

  root.LyraRosterReorder = {
    version: '1.0.0',
    create: create,
  };
})(typeof window !== 'undefined' ? window : globalThis);
