// Lyra work-inspector.js: Owner-only "Work and queue" slide-over drawer.
// Modular, zero HTML sinks (DOM API only). Reuses .drawer-sheet and LyraLifecycle.
(function (root) {
  'use strict';

  var DEBOUNCE_MS = 150;
  var WORKING_STATUSES = { working: true, stale: true, stalled: true, needs_input: true };

  function el(doc, tag, cls, text) {
    var node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  function shortAge(createdAt, nowSec) {
    if (typeof createdAt !== 'number' || !isFinite(createdAt)) return '';
    var diff = Math.max(0, Math.floor(nowSec - createdAt));
    if (diff < 60) return 'now';
    var mins = Math.floor(diff / 60);
    if (mins < 60) return mins + 'm';
    var hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + 'h';
    return Math.floor(hrs / 24) + 'd';
  }

  function longAge(ts, nowSec) {
    if (typeof ts !== 'number' || !isFinite(ts)) return '';
    var diff = Math.max(0, Math.floor(nowSec - ts));
    if (diff < 60) return 'just now';
    var mins = Math.floor(diff / 60);
    if (mins < 60) return mins + ' min ago';
    var hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + ' h ago';
    return Math.floor(hrs / 24) + ' d ago';
  }

  function targetLabel(conv) {
    if (!conv) return 'Chat';
    if (conv.kind === 'task' && conv.task_id != null) return 'Task #' + conv.task_id;
    if (conv.kind === 'project' && conv.project_id != null) return 'Project #' + conv.project_id;
    if (conv.kind === 'project' && conv.project_name) return conv.project_name;
    if (conv.kind === 'agent_agent') return 'Agent DM';
    return 'DM';
  }

  function targetChip(doc, conv) {
    var kind = conv && conv.kind ? conv.kind : 'dm';
    var cls = 'wi-chip' + (kind === 'task' ? ' is-task' : kind === 'project' ? ' is-project' : ' is-dm');
    var chip = el(doc, 'span', cls, targetLabel(conv));
    if (conv && conv.title) chip.setAttribute('data-tip', conv.title);
    return chip;
  }

  function senderName(sender) {
    if (!sender) return '';
    if (sender.kind === 'owner') return 'Owner';
    return sender.display_name || (sender.handle ? '@' + sender.handle : 'Agent');
  }

  function isMcpAgent(agent) {
    return !!(agent && (agent.is_mcp === true || agent.connector === 'mcp' || agent.effective_status === 'on-demand'));
  }

  function eventInvolvesAgent(type, d, agentId) {
    if (!d || typeof d !== 'object') return false;
    var aid = Number(agentId);
    if (type === 'presence' || type === 'principal' || type === 'agent') {
      return Number(d.id != null ? d.id : d.principal_id) === aid;
    }
    if (type === 'queue_reordered') {
      return Number(d.principal_id) === aid || Number(d.recipient_id) === aid || Number(d.id) === aid;
    }
    if (type === 'message') {
      if (Number(d.sender_id) === aid || Number(d.recipient_id) === aid) return true;
      return Array.isArray(d.recipient_ids) && d.recipient_ids.some(function (x) { return Number(x) === aid; });
    }
    if (type === 'message_state') {
      if (Number(d.recipient_id) === aid) return true;
      return Array.isArray(d.recipient_ids) && d.recipient_ids.some(function (x) { return Number(x) === aid; });
    }
    return false;
  }

  function create(deps) {
    var dialog = deps.dialog;
    if (!dialog) return null;
    var doc = dialog.ownerDocument || document;
    var win = doc.defaultView || root;
    var headAvatar = dialog.querySelector('#work-avatar');
    var headTitle = dialog.querySelector('#work-heading');
    var headStatus = dialog.querySelector('#work-status');
    var closeBtn = dialog.querySelector('#work-close');
    var bodyEl = dialog.querySelector('#work-body');
    var liveSr = dialog.querySelector('#work-live');

    var state = null;
    var reducedMotion = win.matchMedia ? win.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };

    function serverNow() {
      var offset = state ? state.clockOffset : 0;
      return Date.now() / 1000 - offset;
    }

    function stopTimers(s) {
      if (!s) return;
      if (s.debounceTimer != null) { win.clearTimeout(s.debounceTimer); s.debounceTimer = null; }
      if (s.tickTimer != null) { win.clearInterval(s.tickTimer); s.tickTimer = null; }
      if (s.closeTimer != null) { win.clearTimeout(s.closeTimer); s.closeTimer = null; }
      if (s.closeFinish) { dialog.removeEventListener('animationend', s.closeFinish); s.closeFinish = null; }
      if (s.abort) { try { s.abort.abort(); } catch (_e) { /* ignore */ } s.abort = null; }
    }

    function freezeNowPopovers(s) {
      var lc = root.LyraLifecycle;
      if (!s || !lc || typeof lc.syncPopovers !== 'function') return;
      if (s.liveEl) lc.syncPopovers(s.liveEl, { hidden: true });
      if (s.extCardEl) lc.syncPopovers(s.extCardEl, { hidden: true });
    }

    function closeDrawerPopovers(scopeEl) {
      var lc = root.LyraLifecycle;
      if (!lc || typeof lc.syncPopovers !== 'function') return;
      lc.syncPopovers(scopeEl || dialog, { forceClose: true });
    }

    function finalizeClose() {
      if (dialog.open) return;
      dialog.classList.remove('closing');
      var s = state;
      if (!s) return;
      state = null;
      closeDrawerPopovers(dialog);
      stopTimers(s);
      if (deps.onStateChange) deps.onStateChange(s.agentId, false);
      if (s.navigating) return;
      if (deps.isHidden && deps.isHidden()) return;
      if (deps.anyDialogOpen && deps.anyDialogOpen()) return;
      var back = s.trigger && s.trigger.isConnected && s.trigger.getClientRects().length ? s.trigger : null;
      if (back) {
        back.focus({ preventScroll: true });
      } else if (deps.onCloseFocusFallback) {
        deps.onCloseFocusFallback(s.agentId, s.trigger);
      }
    }

    function dismiss(opts) {
      var s = state;
      if (!s || !dialog.open) return;
      if (opts && opts.navigating) s.navigating = true;
      closeDrawerPopovers(dialog);
      stopTimers(s);
      if (reducedMotion.matches || (opts && opts.immediate)) {
        dialog.classList.remove('closing');
        dialog.close();
        finalizeClose();
        return;
      }
      if (dialog.classList.contains('closing')) return;
      dialog.classList.add('closing');
      var done = false;
      var finish = function () {
        if (done) return;
        done = true;
        if (s.closeTimer != null) { win.clearTimeout(s.closeTimer); s.closeTimer = null; }
        s.closeFinish = null;
        dialog.removeEventListener('animationend', finish);
        if (state !== s) return;
        dialog.classList.remove('closing');
        if (dialog.open) dialog.close();
        finalizeClose();
      };
      s.closeFinish = finish;
      dialog.addEventListener('animationend', finish, { once: true });
      s.closeTimer = win.setTimeout(finish, 180);
    }

    function navigateToMessage(messageId, convId) {
      if (messageId == null) return;
      dismiss({ navigating: true, immediate: true });
      if (deps.jumpToMessage) deps.jumpToMessage(messageId, convId != null ? { convId: convId } : {});
    }

    function liveMsgAndCtx(data) {
      var nowWork = data && data.now;
      if (!nowWork) return null;
      var baseProg = nowWork.progress;
      var ownerProg = nowWork.owner_progress;
      var hasOwnerBullets = !!(ownerProg && Array.isArray(ownerProg.bullets) && ownerProg.bullets.length);
      var hasOwnerSummary = !!(ownerProg && typeof ownerProg.summary === 'string' && ownerProg.summary.trim());
      var prog;
      if (hasOwnerBullets || hasOwnerSummary) {
        var phase = (ownerProg.phase && ownerProg.phase !== 'thinking')
          ? ownerProg.phase
          : ((baseProg && baseProg.phase && baseProg.phase !== 'thinking')
            ? baseProg.phase
            : (hasOwnerBullets ? 'working' : ((baseProg && baseProg.phase) || 'working')));
        prog = {
          phase: phase,
          summary: hasOwnerSummary ? ownerProg.summary : ((baseProg && baseProg.summary) || null),
          bullets: hasOwnerBullets ? ownerProg.bullets : ((baseProg && Array.isArray(baseProg.bullets)) ? baseProg.bullets : null),
          updated_at: (typeof ownerProg.updated_at === 'number' ? ownerProg.updated_at : null) ||
            (baseProg && baseProg.updated_at) || nowWork.started_at || serverNow(),
          stale: ownerProg.stale === true || (!!baseProg && baseProg.stale === true && typeof ownerProg.updated_at !== 'number'),
        };
      } else {
        prog = baseProg || {
          phase: 'thinking',
          summary: null,
          bullets: null,
          updated_at: nowWork.started_at || serverNow(),
          stale: false,
        };
      }
      var msg = {
        id: nowWork.message_id,
        conversation_id: nowWork.conversation && nowWork.conversation.id,
        conversation_kind: nowWork.conversation && nowWork.conversation.kind,
        sender: nowWork.sender,
        mode: nowWork.mode,
        state: 'delivered',
        delivered_at: nowWork.started_at,
        progress: prog,
      };
      var ctx = {
        now: serverNow(),
        replied: false,
        agentStatus: data.agent ? data.agent.effective_status : 'working',
        staleSec: deps.staleSec ? deps.staleSec() : 120,
        maxBullets: 50,
        document: doc,
      };
      return { msg: msg, ctx: ctx };
    }

    function tickClocks() {
      if (!state || !dialog.open) return;
      var nowSec = serverNow();
      var lc = root.LyraLifecycle;
      if (lc) {
        var timers = bodyEl.querySelectorAll('.live-timer[data-since]');
        for (var i = 0; i < timers.length; i++) {
          var since = Number(timers[i].getAttribute('data-since'));
          if (isFinite(since)) timers[i].textContent = lc.clock(nowSec - since);
        }
        var notes = bodyEl.querySelectorAll('.live-note[data-updated]');
        for (var j = 0; j < notes.length; j++) {
          var upd = Number(notes[j].getAttribute('data-updated'));
          var staleSec = Number(notes[j].getAttribute('data-stale-sec')) || (deps.staleSec ? deps.staleSec() : 120);
          var text = lc.quietNote(upd, nowSec, staleSec);
          notes[j].textContent = text;
          notes[j].hidden = !text;
        }
      }
      state.tickCount = (state.tickCount || 0) + 1;
      if (state.tickCount % 30 === 0) {
        var ages = bodyEl.querySelectorAll('.wi-age[data-created-at]');
        for (var k = 0; k < ages.length; k++) {
          var ts = Number(ages[k].getAttribute('data-created-at'));
          if (isFinite(ts)) ages[k].textContent = shortAge(ts, nowSec);
        }
        var idleAges = bodyEl.querySelectorAll('.wi-last-age[data-at]');
        for (var m = 0; m < idleAges.length; m++) {
          var at = Number(idleAges[m].getAttribute('data-at'));
          if (isFinite(at)) idleAges[m].textContent = longAge(at, nowSec);
        }
      }
    }

    function renderHeader(agent) {
      if (!agent) return;
      clear(headAvatar);
      if (deps.renderAvatar) headAvatar.appendChild(deps.renderAvatar(agent));
      headTitle.textContent = agent.display_name || agent.handle || 'Agent';
      clear(headStatus);
      if (deps.renderStatusPill) headStatus.appendChild(deps.renderStatusPill(agent));
      if (closeBtn) {
        closeBtn.setAttribute('aria-label', isMcpAgent(agent) ? 'Close pending queue' : 'Close work and queue');
      }
    }

    function renderNowEmpty(data) {
      var agent = data.agent || {};
      var eff = agent.effective_status || 'offline';
      var box = el(doc, 'div', 'wi-empty');
      if (isMcpAgent(agent)) {
        box.appendChild(doc.createTextNode('On-demand · '));
        var lastAt = typeof agent.last_activity_at === 'number' && isFinite(agent.last_activity_at)
          ? agent.last_activity_at : null;
        if (lastAt != null) {
          box.appendChild(doc.createTextNode('last call '));
          var callAge = el(doc, 'span', 'wi-last-age', longAge(lastAt, serverNow()));
          callAge.setAttribute('data-at', String(lastAt));
          box.appendChild(callAge);
        } else {
          box.appendChild(doc.createTextNode('no calls yet'));
        }
        return box;
      }
      if (WORKING_STATUSES[eff]) {
        box.textContent = 'Working outside a board message';
        return box;
      }
      if (eff === 'idle') {
        box.appendChild(doc.createTextNode('Idle'));
        if (data.last_conversation) {
          var lc = data.last_conversation;
          box.appendChild(doc.createTextNode(' · last worked in '));
          var btn = el(doc, 'button', 'wi-inline-link');
          btn.type = 'button';
          btn.appendChild(targetChip(doc, lc));
          btn.addEventListener('click', function () { navigateToMessage(lc.message_id, lc.id); });
          box.appendChild(btn);
          if (typeof lc.at === 'number') {
            box.appendChild(doc.createTextNode(' '));
            var age = el(doc, 'span', 'wi-last-age muted', longAge(lc.at, serverNow()));
            age.setAttribute('data-at', String(lc.at));
            box.appendChild(age);
          }
        }
        return box;
      }
      var prefix = eff === 'detached' ? 'Detached' : 'Offline';
      var n = Number(data.waiting_total || 0);
      box.textContent = n > 0
        ? prefix + ' · ' + n + ' waiting for delivery'
        : prefix + ' · nothing waiting';
      return box;
    }

    function extKindLabel(kind) {
      if (kind === 'compacting') return 'Compacting';
      if (kind === 'switching_model') return 'Model switch';
      if (kind === 'local_session') return 'Local session';
      return 'External';
    }

    function steerReceiptLine(ev) {
      if (!ev) return '';
      var who = ev.sender_tier === 'senator' ? 'Senator' : 'Owner';
      return 'Paused for ' + who + ' break-in (#' + ev.message_id + ').';
    }

    function syncNowActiveExtras(s, data) {
      var nowWork = data && data.now;
      if (!nowWork) return;
      if (s.nowBadgesEl) {
        clear(s.nowBadgesEl);
        var batchLen = Array.isArray(nowWork.batch) ? nowWork.batch.length : 0;
        if (batchLen > 1) {
          s.nowBadgesEl.appendChild(el(doc, 'span', 'wi-prio-pill is-batch', '×' + batchLen + ' coalesced'));
        }
        if (nowWork.steer) {
          var nowQueued = nowWork.steer.did_interrupt === false || nowWork.steer.status === 'fallback_queued';
          if (nowQueued) {
            s.nowBadgesEl.appendChild(el(doc, 'span', 'wi-prio-pill is-jump', 'Queued next'));
          } else {
            var sw = nowWork.steer.sender_tier === 'senator' ? 'Senator' : 'Owner';
            s.nowBadgesEl.appendChild(el(doc, 'span', 'wi-prio-pill is-steer', sw + ' break-in'));
          }
        }
        s.nowBadgesEl.hidden = !s.nowBadgesEl.firstChild;
      }
      if (s.nowReceiptEl) {
        var evs = Array.isArray(data.steer_events) ? data.steer_events : [];
        var receiptEv = (!nowWork.steer && evs.length && evs[0]
          && evs[0].did_interrupt !== false
          && (evs[0].status === 'queued' || evs[0].status === 'interrupting')) ? evs[0] : null;
        if (receiptEv) {
          s.nowReceiptEl.textContent = steerReceiptLine(receiptEv);
          s.nowReceiptEl.hidden = false;
        } else {
          s.nowReceiptEl.textContent = '';
          s.nowReceiptEl.hidden = true;
        }
      }
      if (s.nowBatchEl) {
        clear(s.nowBatchEl);
        if (Array.isArray(nowWork.batch) && nowWork.batch.length > 1) {
          s.nowBatchEl.appendChild(el(doc, 'span', 'wi-batch-label muted', 'Batch:'));
          for (var bi = 0; bi < nowWork.batch.length; bi++) {
            (function (item) {
              var b = el(doc, 'button', 'wi-batch-link tnum ctl-face is-compact', '#' + item.message_id);
              b.type = 'button';
              b.setAttribute('aria-label', 'Open message #' + item.message_id + ' in chat');
              if (item.snippet) b.setAttribute('data-tip', item.snippet);
              b.addEventListener('click', function () {
                navigateToMessage(item.message_id, nowWork.conversation && nowWork.conversation.id);
              });
              s.nowBatchEl.appendChild(b);
            })(nowWork.batch[bi]);
          }
          s.nowBatchEl.hidden = false;
        } else {
          s.nowBatchEl.hidden = true;
        }
      }
    }

    function syncExtCard(card, ext) {
      var lc = root.LyraLifecycle;
      var activeRow = (doc.activeElement && card.contains(doc.activeElement) && doc.activeElement.closest)
        ? doc.activeElement.closest('.has-full') : null;
      var focusedMeta = activeRow && lc
        ? (typeof lc.captureFullTarget === 'function' ? lc.captureFullTarget(card, activeRow)
          : (typeof lc.getFullMeta === 'function' ? lc.getFullMeta(activeRow) : null))
        : null;
      clear(card);
      var head = el(doc, 'div', 'wi-ext-head');
      head.appendChild(el(doc, 'span', 'wi-ext-badge is-' + (ext.kind || 'unknown_external'), extKindLabel(ext.kind)));
      head.appendChild(el(doc, 'span', 'wi-ext-text', ext.summary || 'Working outside a board message'));
      if (typeof ext.started_at === 'number' && isFinite(ext.started_at)) {
        var timer = el(doc, 'span', 'live-timer wi-ext-timer', lc ? lc.clock(serverNow() - ext.started_at) : '');
        timer.setAttribute('data-since', String(ext.started_at));
        head.appendChild(timer);
      }
      card.appendChild(head);
      if (Array.isArray(ext.bullets) && ext.bullets.length) {
        var list = el(doc, 'ul', 'wi-step-list');
        var occMap = {};
        for (var i = 0; i < ext.bullets.length; i++) {
          var b = ext.bullets[i];
          if (!b || !b.text) continue;
          var li = el(doc, 'li', 'wi-step-item is-' + (b.status || b.state || 'pending'));
          li.appendChild(el(doc, 'span', 'wi-step-text', b.text));
          if (typeof b.full_text === 'string' && b.full_text && lc && typeof lc.attachFullText === 'function') {
            var occ = occMap[b.full_text] || 0;
            occMap[b.full_text] = occ + 1;
            lc.attachFullText(li, b.full_text, card, b.full_text + '\0' + occ, { idx: i, tag: b.tag || '', txt: b.text, sm: b.summary || '', mode: 'd' });
          }
          list.appendChild(li);
        }
        if (list.firstChild) card.appendChild(list);
      }
      if (lc && typeof lc.syncPopovers === 'function') lc.syncPopovers(card, { hidden: false });
      if (focusedMeta && lc && typeof lc.restoreFullFocus === 'function') lc.restoreFullFocus(card, focusedMeta);
    }

    function renderNowSection(s, data) {
      var sec = s.nowSection;
      if (!sec) {
        sec = el(doc, 'section', 'wi-section wi-now');
        sec.setAttribute('aria-label', 'Now');
        s.nowTitle = el(doc, 'h3', 'wi-section-title', 'Now');
        sec.appendChild(s.nowTitle);
        s.nowContent = el(doc, 'div', 'wi-now-content');
        sec.appendChild(s.nowContent);
        s.nowSection = sec;
      }
      var eff = data.agent ? data.agent.effective_status : 'offline';
      var mcp = isMcpAgent(data.agent);
      var nowWork = data.now;
      var extWork = !nowWork && (data.external_work || (WORKING_STATUSES[eff] ? {
        kind: 'unknown_external', summary: 'Working outside a board message', bullets: [],
        started_at: null, telemetry_available: false, telemetry: null,
      } : null));
      var headingText = mcp && !nowWork && !extWork ? 'Status' : 'Now';
      sec.setAttribute('aria-label', headingText);
      if (s.nowTitle) s.nowTitle.textContent = headingText;

      if (!nowWork && !extWork) {
        freezeNowPopovers(s);
        s.nowMsgId = null;
        s.nowExtKey = null;
        s.liveEl = null;
        s.nowBadgesEl = null;
        s.nowReceiptEl = null;
        s.nowBatchEl = null;
        s.extCardEl = null;
        clear(s.nowContent);
        s.nowContent.appendChild(renderNowEmpty(data));
        return sec;
      }

      if (!nowWork && extWork) {
        var extKey = 'ext:' + (extWork.kind || 'unknown_external');
        if (s.nowExtKey === extKey && s.extCardEl && s.extCardEl.isConnected) {
          syncExtCard(s.extCardEl, extWork);
          return sec;
        }
        closeDrawerPopovers(dialog);
        s.nowMsgId = null;
        s.nowExtKey = extKey;
        s.liveEl = null;
        s.nowBadgesEl = null;
        s.nowReceiptEl = null;
        s.nowBatchEl = null;
        s.extCardEl = null;
        clear(s.nowContent);
        var card = el(doc, 'div', 'wi-ext-card');
        syncExtCard(card, extWork);
        s.extCardEl = card;
        s.nowContent.appendChild(card);
        return sec;
      }

      var lc = root.LyraLifecycle;
      if (s.extCardEl && lc && typeof lc.syncPopovers === 'function') {
        lc.syncPopovers(s.extCardEl, { forceClose: true });
      }
      s.nowExtKey = null;
      s.extCardEl = null;
      var pair = liveMsgAndCtx(data);
      // Same message still active: patch the single live card & inline status in place without tearing down the DOM.
      if (s.nowMsgId === nowWork.message_id && s.liveEl && s.liveEl.isConnected && lc) {
        lc.updateLive(s.liveEl, pair.msg, pair.ctx);
        s.liveEl.classList.add('wi-live-card');
        syncNowActiveExtras(s, data);
        return sec;
      }
      closeDrawerPopovers(dialog);
      s.nowMsgId = nowWork.message_id;
      clear(s.nowContent);

      var meta = el(doc, 'div', 'wi-now-meta');
      var metaLeft = el(doc, 'div', 'wi-now-context');
      metaLeft.appendChild(targetChip(doc, nowWork.conversation));
      var from = senderName(nowWork.sender);
      if (from) metaLeft.appendChild(el(doc, 'span', 'wi-for muted', 'for ' + from));
      s.nowBadgesEl = el(doc, 'span', 'wi-now-badges');
      s.nowBadgesEl.hidden = true;
      metaLeft.appendChild(s.nowBadgesEl);
      meta.appendChild(metaLeft);

      var openBtn = el(doc, 'button', 'wi-open-btn ctl-face', 'Open ›');
      openBtn.type = 'button';
      openBtn.setAttribute('aria-label', 'Open active message in chat');
      openBtn.addEventListener('click', function () {
        navigateToMessage(nowWork.message_id, nowWork.conversation && nowWork.conversation.id);
      });
      meta.appendChild(openBtn);
      s.nowContent.appendChild(meta);

      if (nowWork.snippet) {
        var snip = el(doc, 'p', 'wi-now-snippet', nowWork.snippet);
        s.nowContent.appendChild(snip);
      }

      if (lc && pair) {
        var liveEl = lc.renderLive(pair.msg, pair.ctx);
        liveEl.classList.add('wi-live-card');
        s.liveEl = liveEl;
        s.nowContent.appendChild(liveEl);
      } else {
        s.liveEl = null;
      }

      s.nowReceiptEl = el(doc, 'div', 'wi-steer-receipt');
      s.nowReceiptEl.setAttribute('aria-live', 'polite');
      s.nowReceiptEl.hidden = true;
      s.nowContent.appendChild(s.nowReceiptEl);

      s.nowBatchEl = el(doc, 'div', 'wi-batch-links');
      s.nowBatchEl.hidden = true;
      s.nowContent.appendChild(s.nowBatchEl);

      syncNowActiveExtras(s, data);
      return sec;
    }

    function renderHoldBanner(s, data) {
      var held = !!(data && data.agent && data.agent.hold);
      if (!held) {
        if (s.holdEl && s.holdEl.parentNode) s.holdEl.parentNode.removeChild(s.holdEl);
        s.holdEl = null;
        return null;
      }
      if (!s.holdEl) {
        s.holdEl = el(doc, 'p', 'wi-hold-note');
        s.holdEl.setAttribute('role', 'status');
      }
      var reason = data.agent.hold_reason;
      s.holdEl.textContent = reason
        ? 'Delivery held, nothing below will be delivered (' + reason + ')'
        : 'Delivery held, nothing below will be delivered';
      return s.holdEl;
    }

    function updateQueueRow(row, item, isDelivering, caps, nowSec) {
      row.className = 'wi-row' + (isDelivering ? ' is-delivering' : '');
      row.setAttribute('data-item-key', item.item_key);
      row.setAttribute('data-message-id', String(item.message_id));

      var main = row._wiMain;
      var slot = row._wiSlot;
      if (!main) {
        main = el(doc, 'button', 'wi-row-main');
        main.type = 'button';
        main.addEventListener('click', function () {
          var cur = row._wiItem;
          if (cur) navigateToMessage(cur.message_id, cur.conversation && cur.conversation.id);
        });
        slot = el(doc, 'div', 'wi-slot');
        slot.setAttribute('aria-hidden', 'true');
        row.appendChild(main);
        row.appendChild(slot);
        row._wiMain = main;
        row._wiSlot = slot;
      }
      row._wiItem = item;
      clear(main);

      var top = el(doc, 'div', 'wi-row-top');
      if (isDelivering) {
        var badge = item.state === 'unconfirmed' ? 'Unconfirmed' : 'Delivering';
        top.appendChild(el(doc, 'span', 'wi-delivering-pill' + (item.state === 'unconfirmed' ? ' is-warn' : ''), badge));
      } else {
        top.appendChild(el(doc, 'span', 'wi-pos tnum', String(item.position)));
      }
      top.appendChild(targetChip(doc, item.conversation));
      var who = senderName(item.sender);
      if (who) top.appendChild(el(doc, 'span', 'wi-sender', who));

      var trail = el(doc, 'span', 'wi-row-trail');
      if (item.mode === 'steer') {
        var stIsFallback = item.steer_interrupted === false || item.steer_status === 'fallback_queued';
        var stJoined = item.steer_status === 'joined';
        var stPill = el(doc, 'span', stIsFallback ? 'wi-prio-pill is-jump' : 'wi-prio-pill is-steer',
          stJoined ? 'Added to break-in' : stIsFallback ? 'Queued next' : 'Break in');
        stPill.setAttribute('data-tip', stJoined ? 'Read together with the break-in before it' : stIsFallback
          ? 'Queued next (did not interrupt active turn)'
          : 'Break in (priority ' + item.priority + ')');
        trail.appendChild(stPill);
      } else if (item.priority > 1) {
        trail.appendChild(el(doc, 'span', 'wi-prio-pill is-high', 'P' + item.priority));
      } else if (item.mode === 'jump' || item.priority === 1) {
        trail.appendChild(el(doc, 'span', 'wi-prio-pill is-jump', 'Jump'));
      }
      var ageText = isDelivering && item.leased ? 'now' : shortAge(item.created_at, nowSec);
      var age = el(doc, 'span', 'wi-age tnum muted', ageText);
      if (!(isDelivering && item.leased) && typeof item.created_at === 'number') {
        age.setAttribute('data-created-at', String(item.created_at));
      }
      trail.appendChild(age);
      top.appendChild(trail);
      main.appendChild(top);

      if (item.snippet) {
        main.appendChild(el(doc, 'div', 'wi-row-snippet', item.snippet));
      }

      // Reserve the fixed 44px Phase 2 slot cleanly on non-delivering rows.
      slot.className = 'wi-slot' + (isDelivering ? ' is-locked' : '');
      clear(slot);
      var anyCap = !isDelivering && caps && (caps.can_front || caps.can_priority || caps.can_cancel);
      if (anyCap) {
        slot.removeAttribute('aria-hidden');
        var more = el(doc, 'button', 'icon-btn wi-more-btn ctl-face is-icon', '⋯');
        more.type = 'button';
        more.setAttribute('aria-label', 'Queue item actions');
        slot.appendChild(more);
      } else {
        slot.setAttribute('aria-hidden', 'true');
      }
    }

    function syncClearBtn(s) {
      if (!s || !s.clearBtn) return;
      var data = s.data || {};
      var caps = data.capabilities || {};
      var total = typeof data.waiting_total === 'number'
        ? data.waiting_total
        : (Array.isArray(data.waiting) ? data.waiting.length : 0);
      var show = !!(caps.can_clear_pending && !(deps.isGuest && deps.isGuest()));
      s.clearBtn.hidden = !show;
      s.clearBtn.disabled = !show || total === 0 || !!s.clearing;
      s.clearBtn.textContent = s.clearing ? 'Clearing…' : 'Clear all';
      if (s.clearing) s.clearBtn.setAttribute('aria-busy', 'true');
      else s.clearBtn.removeAttribute('aria-busy');
    }

    function clearPending(s) {
      if (state !== s || !dialog.open || s.clearing) return;
      var data = s.data || {};
      var caps = data.capabilities || {};
      var total = typeof data.waiting_total === 'number'
        ? data.waiting_total
        : (Array.isArray(data.waiting) ? data.waiting.length : 0);
      if (!caps.can_clear_pending || total <= 0) return;
      s.clearing = true;
      if (s.clearErrorEl) {
        s.clearErrorEl.textContent = '';
        s.clearErrorEl.hidden = true;
      }
      syncClearBtn(s);
      deps.api('POST', '/api/v1/admin/principals/' + s.agentId + '/work/clear-pending', {})
        .then(function (res) {
          var hidden = deps.isHidden && deps.isHidden();
          if (!hidden && deps.onPendingCleared) deps.onPendingCleared(s.agentId, res);
          if (state !== s) return;
          s.clearing = false;
          var cleared = res && typeof res.cleared === 'number' ? res.cleared : 0;
          if (liveSr) {
            liveSr.textContent = cleared > 0
              ? ('Cleared ' + cleared + (cleared === 1 ? ' pending message.' : ' pending messages.'))
              : 'No pending messages to clear.';
          }
          if (dialog.open) fetchSnapshot(s);
          else syncClearBtn(s);
        })
        .catch(function (err) {
          if (state !== s) return;
          s.clearing = false;
          syncClearBtn(s);
          if (s.clearErrorEl) {
            s.clearErrorEl.textContent = (err && err.message) || 'Could not clear pending messages.';
            s.clearErrorEl.hidden = false;
          }
          if (liveSr) liveSr.textContent = 'Could not clear pending messages.';
        });
    }

    function renderQueueSection(s, data) {
      if (!s.queueSection) {
        var sec = el(doc, 'section', 'wi-section wi-queue');
        sec.setAttribute('aria-label', 'Waiting queue');
        var head = el(doc, 'div', 'wi-queue-head');
        s.queueTitle = el(doc, 'h3', 'wi-section-title', 'Waiting (0)');
        s.queueCaption = el(doc, 'span', 'wi-queue-caption muted', 'next first');
        s.clearBtn = el(doc, 'button', 'ghost ctl-face wi-clear-btn', 'Clear all');
        s.clearBtn.type = 'button';
        s.clearBtn.hidden = true;
        s.clearBtn.disabled = true;
        s.clearBtn.setAttribute('data-act', 'clear-pending');
        s.clearBtn.addEventListener('click', function () { clearPending(s); });
        head.appendChild(s.queueTitle);
        head.appendChild(s.queueCaption);
        head.appendChild(s.clearBtn);
        sec.appendChild(head);
        s.clearErrorEl = el(doc, 'p', 'wi-error wi-clear-error');
        s.clearErrorEl.setAttribute('role', 'alert');
        s.clearErrorEl.hidden = true;
        sec.appendChild(s.clearErrorEl);
        s.nextBatchEl = el(doc, 'div', 'wi-next-batch');
        s.nextBatchEl.hidden = true;
        sec.appendChild(s.nextBatchEl);
        s.queueList = el(doc, 'div', 'wi-queue-list');
        sec.appendChild(s.queueList);
        s.queuePager = el(doc, 'div', 'wi-queue-pager');
        s.queuePager.hidden = true;
        sec.appendChild(s.queuePager);
        s.queueMore = el(doc, 'p', 'wi-queue-more muted');
        s.queueMore.hidden = true;
        sec.appendChild(s.queueMore);
        s.queueSection = sec;
        s.rowMap = new Map();
      }
      var mcp = isMcpAgent(data && data.agent);
      var delivering = Array.isArray(data.delivering) ? data.delivering : [];
      var waiting = Array.isArray(data.waiting) ? data.waiting : [];
      var total = typeof data.waiting_total === 'number' ? data.waiting_total : waiting.length;
      var caps = data.capabilities || {};
      var nowSec = serverNow();

      s.queueSection.setAttribute('aria-label', mcp ? 'Pending queue' : 'Waiting queue');
      s.queueTitle.textContent = (mcp ? 'Pending (' : 'Waiting (') + total + ')';
      if (s.queueCaption) s.queueCaption.hidden = mcp;
      if (total === 0 && s.clearErrorEl) {
        s.clearErrorEl.textContent = '';
        s.clearErrorEl.hidden = true;
      }
      syncClearBtn(s);

      if (s.nextBatchEl) {
        clear(s.nextBatchEl);
        var nb = data.next_batch;
        if (nb && nb.count > 1) {
          s.nextBatchEl.hidden = false;
          s.nextBatchEl.appendChild(el(doc, 'span', 'wi-prio-pill is-batch', '×' + nb.count));
          if (nb.conversation) s.nextBatchEl.appendChild(targetChip(doc, nb.conversation));
          s.nextBatchEl.appendChild(el(doc, 'span', 'wi-next-batch-copy',
            'Next turn coalesces ' + nb.count + ' messages'));
          if (nb.anchor_message_id != null) {
            var anchorBtn = el(doc, 'button', 'wi-inline-link wi-next-anchor muted',
              '(#' + nb.anchor_message_id + ')');
            anchorBtn.type = 'button';
            anchorBtn.addEventListener('click', function () {
              navigateToMessage(nb.anchor_message_id, nb.conversation && nb.conversation.id);
            });
            s.nextBatchEl.appendChild(anchorBtn);
          }
        } else {
          s.nextBatchEl.hidden = true;
        }
      }

      var combined = [];
      for (var i = 0; i < delivering.length; i++) combined.push({ item: delivering[i], delivering: true });
      for (var j = 0; j < waiting.length; j++) combined.push({ item: waiting[j], delivering: false });

      var B = win.LyraBoard;
      var per = (B && B.LIST_PAGE_SIZE) || 10;
      var paged = B && B.paginate
        ? B.paginate(combined, s.queuePage || 1, per)
        : (function () {
          var pages = Math.max(1, Math.ceil(combined.length / per));
          var p = Math.max(1, Math.min(pages, Math.floor(Number(s.queuePage || 1))));
          return { items: combined.slice((p - 1) * per, p * per), page: p, pages: pages };
        })();
      s.queuePage = paged.page;
      var pageItems = paged.items;

      if (!pageItems.length) {
        s.rowMap.clear();
        clear(s.queueList);
        s.queueList.appendChild(el(doc, 'div', 'wi-empty', mcp ? 'No pending messages' : 'No messages waiting'));
      } else {
        var keepKeys = new Set();
        var orderedNodes = [];
        for (var k = 0; k < pageItems.length; k++) {
          var entry = pageItems[k];
          var key = entry.item.item_key;
          keepKeys.add(key);
          var row = s.rowMap.get(key);
          if (!row) {
            row = el(doc, 'div', 'wi-row');
            s.rowMap.set(key, row);
          }
          updateQueueRow(row, entry.item, entry.delivering, caps, nowSec);
          orderedNodes.push(row);
        }
        // Remove stale rows or empty placeholder.
        var child = s.queueList.firstChild;
        while (child) {
          var next = child.nextSibling;
          var ck = child.getAttribute && child.getAttribute('data-item-key');
          if (!ck || !keepKeys.has(ck)) s.queueList.removeChild(child);
          child = next;
        }
        s.rowMap.forEach(function (_v, key) { if (!keepKeys.has(key)) s.rowMap.delete(key); });
        // Reconcile order in place without detaching unchanged focused rows.
        for (var idx = 0; idx < orderedNodes.length; idx++) {
          var desired = orderedNodes[idx];
          var current = s.queueList.children[idx];
          if (current !== desired) s.queueList.insertBefore(desired, current || null);
        }
      }

      if (s.queuePager) {
        var fallbackEl = s.queueList.querySelector('button') || closeBtn;
        if (B && B.syncListPager) {
          B.syncListPager(s.queuePager, doc, {
            page: paged.page,
            pages: paged.pages,
            total: combined.length,
            pageSize: per,
            label: mcp ? 'Pending queue pages' : 'Waiting queue pages',
            compact: true,
            fallback: fallbackEl,
            onPage: function (nextPage, dir) {
              s.queuePage = nextPage;
              if (s.data) renderQueueSection(s, s.data);
              B.restoreListPagerFocus(s.queuePager, dir, fallbackEl);
            },
          });
        } else {
          s.queuePager.hidden = true;
          clear(s.queuePager);
        }
      }

      if (total > waiting.length) {
        s.queueMore.textContent = 'Showing first ' + waiting.length + ' of ' + total + (mcp ? ' pending messages' : ' waiting messages');
        s.queueMore.hidden = false;
      } else {
        s.queueMore.textContent = '';
        s.queueMore.hidden = true;
      }
      return s.queueSection;
    }

    function renderSnapshot(s, data) {
      if (state !== s) return;
      s.data = data;
      if (typeof data.server_now === 'number' && isFinite(data.server_now)) {
        s.clockOffset = Date.now() / 1000 - data.server_now;
      }
      if (s.loadingEl && s.loadingEl.parentNode) {
        s.loadingEl.parentNode.removeChild(s.loadingEl);
        s.loadingEl = null;
      }
      if (s.errorEl && s.errorEl.parentNode) {
        s.errorEl.parentNode.removeChild(s.errorEl);
        s.errorEl = null;
      }
      renderHeader(data.agent);
      var nowSec = renderNowSection(s, data);
      var holdEl = renderHoldBanner(s, data);
      var queueSec = renderQueueSection(s, data);

      var wanted = [nowSec];
      if (holdEl) wanted.push(holdEl);
      wanted.push(queueSec);
      for (var i = 0; i < wanted.length; i++) {
        if (bodyEl.children[i] !== wanted[i]) bodyEl.insertBefore(wanted[i], bodyEl.children[i] || null);
      }
      while (bodyEl.children.length > wanted.length) bodyEl.removeChild(bodyEl.lastChild);
    }

    function fetchSnapshot(s) {
      if (state !== s || !dialog.open) return;
      if (s.abort) { try { s.abort.abort(); } catch (_e) { /* ignore */ } }
      var ac = new win.AbortController();
      s.abort = ac;
      var seq = ++s.seq;
      deps.api('GET', '/api/v1/admin/principals/' + s.agentId + '/work?limit=50', undefined, { signal: ac.signal })
        .then(function (data) {
          if (state !== s || seq !== s.seq || !dialog.open) return;
          s.abort = null;
          renderSnapshot(s, data);
        })
        .catch(function (err) {
          if (state !== s || seq !== s.seq || !dialog.open) return;
          if (err && err.name === 'AbortError') return;
          s.abort = null;
          if (s.loadingEl && s.loadingEl.parentNode) {
            s.loadingEl.parentNode.removeChild(s.loadingEl);
            s.loadingEl = null;
          }
          if (!s.data) {
            if (!s.errorEl) {
              s.errorEl = el(doc, 'p', 'wi-error',
                s.initialMcp ? 'Could not load pending queue.' : 'Could not load work and queue.');
              s.errorEl.setAttribute('role', 'alert');
              bodyEl.appendChild(s.errorEl);
            }
          } else if (liveSr) {
            liveSr.textContent = isMcpAgent(s.data.agent)
              ? 'Could not refresh pending queue.'
              : 'Could not refresh work and queue.';
          }
        });
    }

    function scheduleRefetch(s) {
      if (state !== s || !dialog.open) return;
      if (s.debounceTimer != null) win.clearTimeout(s.debounceTimer);
      s.debounceTimer = win.setTimeout(function () {
        if (state !== s) return;
        s.debounceTimer = null;
        fetchSnapshot(s);
      }, DEBOUNCE_MS);
    }

    function open(agentId, trigger) {
      if (deps.isGuest && deps.isGuest()) return;
      var aid = Number(agentId);
      if (!Number.isInteger(aid) || aid <= 0) return;
      closeDrawerPopovers(doc.body);
      if (state) {
        stopTimers(state);
      }
      clear(bodyEl);
      if (liveSr) liveSr.textContent = '';

      var cached = deps.getAgent ? deps.getAgent(aid) : null;
      var cachedPresence = cached && cached.presence ? cached.presence : null;
      var cachedMcp = isMcpAgent(cachedPresence);
      var s = {
        agentId: aid,
        trigger: trigger || null,
        navigating: false,
        initialMcp: cachedMcp,
        clearing: false,
        seq: 0,
        abort: null,
        debounceTimer: null,
        tickTimer: null,
        closeTimer: null,
        closeFinish: null,
        tickCount: 0,
        clockOffset: 0,
        data: null,
        nowMsgId: null,
        nowExtKey: null,
        nowBadgesEl: null,
        nowReceiptEl: null,
        nowBatchEl: null,
        extCardEl: null,
        liveEl: null,
        nowSection: null,
        nowTitle: null,
        nowContent: null,
        holdEl: null,
        queueSection: null,
        queueTitle: null,
        queueCaption: null,
        clearBtn: null,
        clearErrorEl: null,
        nextBatchEl: null,
        queueList: null,
        queueMore: null,
        rowMap: null,
        loadingEl: el(doc, 'p', 'wi-loading muted', cachedMcp ? 'Loading pending queue…' : 'Loading work and queue…'),
        errorEl: null,
      };
      state = s;

      if (cached) {
        renderHeader({
          id: cached.id,
          handle: cached.handle,
          display_name: cached.display_name,
          avatar: cached.avatar,
          effective_status: cachedPresence ? cachedPresence.effective_status : 'offline',
          online: cachedPresence ? !!cachedPresence.online : false,
          connector: cachedPresence ? cachedPresence.connector : null,
          is_mcp: cachedMcp,
          last_activity_at: cachedPresence ? cachedPresence.last_activity_at : null,
        });
      } else {
        clear(headAvatar);
        headTitle.textContent = 'Work and queue';
        clear(headStatus);
        if (closeBtn) closeBtn.setAttribute('aria-label', 'Close work and queue');
      }
      bodyEl.appendChild(s.loadingEl);

      dialog.classList.remove('closing');
      if (!dialog.open) dialog.showModal();
      if (deps.onStateChange) deps.onStateChange(s.agentId, true);
      if (closeBtn) closeBtn.focus({ preventScroll: true });

      s.tickTimer = win.setInterval(tickClocks, 1000);
      fetchSnapshot(s);
    }

    function onEvent(type, d) {
      var s = state;
      if (!s || !dialog.open) return;
      if (deps.isGuest && deps.isGuest()) return;
      if (type === 'message_progress') {
        if (!d || Number(d.recipient_id) !== s.agentId) return;
        var mid = Number(d.message_id != null ? d.message_id : d.id);
        if (d.phase === 'done') {
          scheduleRefetch(s);
          return;
        }
        // Zero-refetch in-place live progress patch when the same active message updates.
        // Not when work in another chat was stopped: that row comes with the snapshot only.
        if (s.data && s.data.now && Number(s.data.now.message_id) === mid && !s.data.now.progress?.bullets?.[0]?.from
            && s.liveEl && s.liveEl.isConnected && root.LyraLifecycle) {
          s.data.now.progress = {
            phase: d.phase,
            summary: typeof d.summary === 'string' ? d.summary : null,
            bullets: Array.isArray(d.bullets) ? d.bullets : null,
            updated_at: typeof d.updated_at === 'number' ? d.updated_at : serverNow(),
            stale: false,
          };
          var pair = liveMsgAndCtx(s.data);
          if (pair) {
            root.LyraLifecycle.updateLive(s.liveEl, pair.msg, pair.ctx);
            s.liveEl.classList.add('wi-live-card');
          }
          if (s.data.now.owner_progress != null) {
            scheduleRefetch(s);
          }
          return;
        }
        // New message_id started working: fetch once to get its conversation/snippet metadata.
        scheduleRefetch(s);
        return;
      }
      if (eventInvolvesAgent(type, d, s.agentId)) {
        scheduleRefetch(s);
      }
    }

    function reset() {
      var s = state;
      closeDrawerPopovers(dialog);
      if (s) {
        s.navigating = true;
        stopTimers(s);
      }
      state = null;
      dialog.classList.remove('closing');
      if (dialog.open) dialog.close();
      clear(headAvatar);
      if (headTitle) headTitle.textContent = 'Work and queue';
      clear(headStatus);
      if (closeBtn) closeBtn.setAttribute('aria-label', 'Close work and queue');
      clear(bodyEl);
      if (liveSr) liveSr.textContent = '';
      if (s && deps.onStateChange) deps.onStateChange(s.agentId, false);
    }

    if (closeBtn) closeBtn.addEventListener('click', function () { dismiss(); });
    dialog.addEventListener('click', function (ev) {
      if (ev.target !== dialog) return;
      var r = dialog.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dismiss();
    });
    dialog.addEventListener('cancel', function (ev) {
      ev.preventDefault();
      dismiss();
    });
    dialog.addEventListener('close', finalizeClose);

    return {
      open: open,
      close: dismiss,
      reset: reset,
      onEvent: onEvent,
      isOpen: function () { return !!(state && dialog.open); },
      currentAgentId: function () { return state && dialog.open ? state.agentId : null; },
    };
  }

  // Reusable desktop right-drawer resize controller for .drawer-sheet dialogs (Task #179).
  var DRAWER_STORAGE_KEY = 'lyra_drawer_width_px';
  var DRAWER_MIN = 320;
  var DRAWER_MAX = 960;
  var DRAWER_RATIO = 0.85;
  var DRAWER_DESKTOP_MIN = 600;

  function drawerMaxWidth(viewportWidth) {
    var vw = Number(viewportWidth);
    if (!Number.isFinite(vw) || vw <= 0) return DRAWER_MAX;
    return Math.max(DRAWER_MIN, Math.min(Math.floor(vw * DRAWER_RATIO), DRAWER_MAX));
  }

  function drawerClampWidth(px, viewportWidth) {
    var n = Math.round(Number(px));
    if (!Number.isFinite(n)) return null;
    return Math.max(DRAWER_MIN, Math.min(drawerMaxWidth(viewportWidth), n));
  }

  function drawerDefaultWidth(viewportWidth) {
    var vw = Number(viewportWidth) || 1024;
    if (vw >= 1280) return Math.round(Math.min(384, vw * 0.36));
    return Math.round(Math.min(360, vw * 0.86));
  }

  function drawerReadWidth(storage) {
    if (!storage) return null;
    try {
      var raw = storage.getItem(DRAWER_STORAGE_KEY);
      if (raw == null || raw === '') return null;
      var n = Math.round(Number(raw));
      return Number.isFinite(n) && n >= DRAWER_MIN ? n : null;
    } catch (_e) {
      return null;
    }
  }

  function drawerSaveWidth(storage, px) {
    if (!storage) return false;
    try {
      storage.setItem(DRAWER_STORAGE_KEY, String(Math.round(px)));
      return true;
    } catch (_e) {
      return false;
    }
  }

  function drawerClearWidth(storage) {
    if (!storage) return false;
    try {
      storage.removeItem(DRAWER_STORAGE_KEY);
      return true;
    } catch (_e) {
      return false;
    }
  }

  function drawerDefaultStorage(win) {
    try {
      var s = win && win.localStorage;
      if (!s) return null;
      var k = '__lyra_drawer_probe__';
      s.setItem(k, '1');
      s.removeItem(k);
      return s;
    } catch (_e) {
      return null;
    }
  }

  function attachDrawerResize(dialogs, opts) {
    var o = opts || {};
    var list = Array.prototype.slice.call(dialogs || []).filter(Boolean);
    var first = list[0];
    var doc = o.doc || (first && first.ownerDocument) || (typeof document !== 'undefined' ? document : null);
    var win = o.win || (doc && doc.defaultView) || root;
    if (!doc || !win) return null;
    var storage = o.storage !== undefined ? o.storage : drawerDefaultStorage(win);
    var getScale = typeof o.getScale === 'function' ? o.getScale : function () { return 1; };
    var rootEl = doc.documentElement;
    var currentWidth = null;
    var dragging = null;
    var suppressClickUntil = 0;
    var handles = [];
    var cleanupFns = [];

    function scaleFactor() {
      var sc = Number(getScale());
      return sc >= 1 ? sc : 1;
    }

    function viewportW() {
      return Number(win.innerWidth) || 1024;
    }

    function measuredWidth(dialog) {
      if (dialog && typeof dialog.offsetWidth === 'number' && dialog.offsetWidth >= DRAWER_MIN) {
        return Math.round(dialog.offsetWidth);
      }
      if (dialog && typeof dialog.getBoundingClientRect === 'function') {
        var r = dialog.getBoundingClientRect();
        var w = r ? Math.round(r.width / scaleFactor()) : 0;
        if (w >= DRAWER_MIN) return w;
      }
      return drawerDefaultWidth(viewportW());
    }

    function syncAria() {
      var vw = viewportW();
      var hi = drawerMaxWidth(vw);
      for (var i = 0; i < handles.length; i++) {
        var hdl = handles[i].handle;
        var dlg = handles[i].dialog;
        var nowW = currentWidth != null ? drawerClampWidth(currentWidth, vw) : measuredWidth(dlg);
        hdl.setAttribute('aria-valuemin', String(DRAWER_MIN));
        hdl.setAttribute('aria-valuemax', String(hi));
        hdl.setAttribute('aria-valuenow', String(nowW));
      }
    }

    function applyWidth(rawPx, persist) {
      var vw = viewportW();
      if (rawPx == null) {
        currentWidth = null;
        if (rootEl && rootEl.style) rootEl.style.removeProperty('--drawer-width');
        if (persist) drawerClearWidth(storage);
      } else {
        var clamped = drawerClampWidth(rawPx, vw);
        if (clamped == null) return;
        currentWidth = clamped;
        if (rootEl && rootEl.style) rootEl.style.setProperty('--drawer-width', clamped + 'px');
        if (persist) drawerSaveWidth(storage, clamped);
      }
      syncAria();
      try { if (typeof win.dispatchEvent === 'function') win.dispatchEvent(new Event('lyra:top-layer-sync')); } catch (_e) { /* ignore */ }
    }

    function onMove(ev) {
      if (!dragging || ev.pointerId !== dragging.pointerId) return;
      dragging.moved = true;
      var vw = viewportW();
      var sc = scaleFactor();
      var raw = sc > 1 ? (dragging.startW + (dragging.startX - ev.clientX) / sc) : (vw - ev.clientX);
      var next = drawerClampWidth(raw, vw);
      if (next != null) applyWidth(next, false);
    }

    function endDrag(ev) {
      if (!dragging || (ev && ev.pointerId != null && ev.pointerId !== dragging.pointerId)) return;
      var d = dragging;
      dragging = null;
      d.dialog.classList.remove('is-resizing');
      if (rootEl) rootEl.classList.remove('is-drawer-resizing');
      try { if (d.handle.releasePointerCapture) d.handle.releasePointerCapture(d.pointerId); } catch (_e) { /* ignore */ }
      win.removeEventListener('pointermove', onMove);
      win.removeEventListener('pointerup', endDrag);
      win.removeEventListener('pointercancel', endDrag);
      win.removeEventListener('blur', onBlur);
      suppressClickUntil = Date.now() + 300;
      if (d.moved && currentWidth != null && ev && ev.type === 'pointerup') {
        drawerSaveWidth(storage, currentWidth);
      }
      syncAria();
    }

    function onBlur() {
      endDrag(null);
    }

    function ensureHandle(dialog) {
      var hdl = dialog.querySelector('.drawer-resize-handle');
      if (!hdl) {
        hdl = doc.createElement('div');
        hdl.className = 'drawer-resize-handle';
        hdl.setAttribute('role', 'separator');
        hdl.setAttribute('aria-orientation', 'vertical');
        hdl.setAttribute('aria-label', 'Resize side drawer');
        hdl.setAttribute('tabindex', '0');
        dialog.appendChild(hdl);
      }
      return hdl;
    }

    function addDialog(dialog) {
      handles = handles.filter(function (h) { return h.dialog && h.dialog.isConnected; });
      if (!dialog || handles.some(function (h) { return h.dialog === dialog; })) return;
      var hdl = ensureHandle(dialog);
      handles.push({ dialog: dialog, handle: hdl });

      var onDialogClickCapture = function (ev) {
        if (ev.target === dialog && (dragging || Date.now() < suppressClickUntil)) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
        }
      };
      var onHandleClick = function (ev) {
        ev.stopPropagation();
      };
      var onPointerDown = function (ev) {
        if (ev.button !== 0 || viewportW() < DRAWER_DESKTOP_MIN) return;
        ev.preventDefault();
        ev.stopPropagation();
        var startW = currentWidth != null ? drawerClampWidth(currentWidth, viewportW()) : measuredWidth(dialog);
        dragging = { dialog: dialog, handle: hdl, pointerId: ev.pointerId, startX: ev.clientX, startW: startW, moved: false };
        dialog.classList.add('is-resizing');
        if (rootEl) rootEl.classList.add('is-drawer-resizing');
        try { if (hdl.setPointerCapture) hdl.setPointerCapture(ev.pointerId); } catch (_e) { /* ignore */ }
        win.addEventListener('pointermove', onMove);
        win.addEventListener('pointerup', endDrag);
        win.addEventListener('pointercancel', endDrag);
        win.addEventListener('blur', onBlur);
      };
      var onDialogClose = function () {
        if (dragging && dragging.dialog === dialog) endDrag(null);
      };
      var onDblClick = function (ev) {
        if (viewportW() < DRAWER_DESKTOP_MIN) return;
        ev.preventDefault();
        ev.stopPropagation();
        suppressClickUntil = Date.now() + 300;
        applyWidth(null, true);
      };
      var onKeyDown = function (ev) {
        if (viewportW() < DRAWER_DESKTOP_MIN) return;
        if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
        if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
          ev.preventDefault();
          ev.stopPropagation();
          var step = ev.shiftKey ? 64 : 24;
          var base = currentWidth != null ? drawerClampWidth(currentWidth, viewportW()) : measuredWidth(dialog);
          applyWidth(base + (ev.key === 'ArrowLeft' ? step : -step), true);
        } else if (ev.key === 'Home' || ev.key === '0') {
          ev.preventDefault();
          ev.stopPropagation();
          applyWidth(null, true);
        }
      };
      var onFocus = function () { syncAria(); };

      dialog.addEventListener('click', onDialogClickCapture, true);
      dialog.addEventListener('close', onDialogClose);
      hdl.addEventListener('click', onHandleClick);
      hdl.addEventListener('pointerdown', onPointerDown);
      hdl.addEventListener('dblclick', onDblClick);
      hdl.addEventListener('keydown', onKeyDown);
      hdl.addEventListener('focus', onFocus);

      cleanupFns.push(function () {
        dialog.removeEventListener('click', onDialogClickCapture, true);
        dialog.removeEventListener('close', onDialogClose);
        hdl.removeEventListener('click', onHandleClick);
        hdl.removeEventListener('pointerdown', onPointerDown);
        hdl.removeEventListener('dblclick', onDblClick);
        hdl.removeEventListener('keydown', onKeyDown);
        hdl.removeEventListener('focus', onFocus);
      });
      syncAria();
    }

    list.forEach(addDialog);

    var onWinResize = function () {
      if (currentWidth != null) {
        var clamped = drawerClampWidth(currentWidth, viewportW());
        if (clamped != null && rootEl && rootEl.style) rootEl.style.setProperty('--drawer-width', clamped + 'px');
      }
      syncAria();
    };
    var onStorage = function (ev) {
      if (!ev || ev.key === DRAWER_STORAGE_KEY || ev.key === null) {
        applyWidth(drawerReadWidth(storage), false);
      }
    };
    win.addEventListener('resize', onWinResize);
    win.addEventListener('storage', onStorage);

    // Apply persisted width on mount.
    var saved = drawerReadWidth(storage);
    if (saved != null) applyWidth(saved, false);
    else syncAria();

    return {
      add: addDialog,
      applyWidth: applyWidth,
      reset: function () { applyWidth(null, true); },
      getWidth: function () { return currentWidth; },
      syncAria: syncAria,
      destroy: function () {
        endDrag(null);
        win.removeEventListener('resize', onWinResize);
        win.removeEventListener('storage', onStorage);
        cleanupFns.forEach(function (fn) { fn(); });
      },
    };
  }

  root.LyraDrawerResize = {
    STORAGE_KEY: DRAWER_STORAGE_KEY,
    MIN_WIDTH: DRAWER_MIN,
    MAX_WIDTH: DRAWER_MAX,
    MAX_VIEWPORT_RATIO: DRAWER_RATIO,
    DESKTOP_MIN_VIEWPORT: DRAWER_DESKTOP_MIN,
    maxWidth: drawerMaxWidth,
    clampWidth: drawerClampWidth,
    defaultWidth: drawerDefaultWidth,
    readWidth: drawerReadWidth,
    saveWidth: drawerSaveWidth,
    clearWidth: drawerClearWidth,
    attach: attachDrawerResize,
  };

  root.LyraWorkInspector = {
    version: '1.0.0',
    create: create,
    shortAge: shortAge,
    longAge: longAge,
    targetLabel: targetLabel,
    isMcpAgent: isMcpAgent,
    eventInvolvesAgent: eventInvolvesAgent,
  };
})(typeof window !== 'undefined' ? window : globalThis);
