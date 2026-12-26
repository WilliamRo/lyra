// Lyra ref-tips.js: hover/focus tooltip fetching for Task #N, Project #N, Conv #N, M#N memory and #N message chips,
// plus cross-conversation #N disambiguation against matching Task #N (Task #141 / #142). Lazy since Task #500.
(function (root) {
  'use strict';

  function abortRefTipFetch(prefix) {
    if (!prefix || (refTip.chip && (
      (prefix === 'mem:' && refTip.chip.matches('.md-memory-ref')) ||
      (prefix === 'msg:' && refTip.chip.matches('.md-msg-ref[data-msg-id]'))
    ))) {
      clearTimeout(refTip.timer);
      refTip.timer = null;
      refTip.chip = null;
    }
    if (refTip.inFlight && (!prefix || refTip.inFlight.key.startsWith(prefix))) {
      refTip.inFlight.abort.abort();
      refTip.inFlight = null;
    }
  }

  function clearRefTipMemoryCache(scopeId) {
    refTip.memVersion += 1;
    if (scopeId == null) refTip.memCache.clear();
    else refTip.memCache.delete(scopeId);
    abortRefTipFetch('mem:');
  }

  function refreshMountedMessageChips() {
    for (const chip of document.querySelectorAll('.md-msg-ref[data-msg-id]')) {
      syncMessageChipTip(chip, false);
    }
  }

  function pruneRefTipMsgConv(convId) {
    refTip.msgVersion += 1;
    let removed = false;
    for (const [mid, entry] of refTip.msgCache.entries()) {
      if (entry && entry.convId === convId) {
        refTip.msgCache.delete(mid);
        removed = true;
      }
    }
    abortRefTipFetch('msg:');
    if (removed) refreshMountedMessageChips();
  }

  function syncRefTipMsgVisibility(prevIds, allowedIds) {
    let removed = false;
    let added = false;
    for (const id of prevIds) { if (!allowedIds.has(id)) { removed = true; break; } }
    for (const id of allowedIds) { if (!prevIds.has(id)) { added = true; break; } }
    for (const [mid, entry] of refTip.msgCache.entries()) {
      if (!entry) { refTip.msgCache.delete(mid); continue; }
      if (entry.convId != null && !allowedIds.has(entry.convId)) {
        refTip.msgCache.delete(mid);
        removed = true;
      } else if (added && entry.denied) {
        refTip.msgCache.delete(mid);
      }
    }
    if (removed || added) {
      refTip.msgVersion += 1;
      abortRefTipFetch('msg:');
      refreshMountedMessageChips();
    }
  }

  function resetRefTipCaches() {
    refTip.msgVersion += 1;
    refTip.memVersion += 1;
    refTip.convVersion += 1;
    abortRefTipFetch();
    refTip.msgCache.clear();
    refTip.memCache.clear();
    refTip.convCache.clear();
  }

  function trimTipText(raw, maxLen) {
    const clean = String(raw || '').replace(/\s+/g, ' ').trim();
    if (!clean) return '';
    const chars = Array.from(clean);
    return chars.length > maxLen ? chars.slice(0, maxLen).join('').trimEnd() + '…' : clean;
  }

  function setMsgTipCache(id, info) {
    if (refTip.msgCache.has(id)) refTip.msgCache.delete(id);
    refTip.msgCache.set(id, info);
    while (refTip.msgCache.size > REF_TIP_CACHE_MAX) {
      const oldest = refTip.msgCache.keys().next().value;
      refTip.msgCache.delete(oldest);
    }
  }

  function applyChipTip(chip, info) {
    if (!chip || !chip.isConnected || !info) return;
    if (info.fullTip) chip.setAttribute('data-tip-full', '');
    else chip.removeAttribute('data-tip-full');
    chip.dataset.tip = info.tip;
  }

  function syncTaskChipTip(chip) {
    if (!chip || !chip.dataset) return;
    const id = Number(chip.dataset.taskId);
    if (!Number.isSafeInteger(id) || id <= 0) return;
    const info = taskChipInfo(id);
    chip.dataset.tip = info.tip;
    chip.setAttribute('aria-label', info.ariaLabel);
    if (info.fullTip) chip.setAttribute('data-tip-full', '');
    else chip.removeAttribute('data-tip-full');
  }

  function syncProjectChipTip(chip) {
    if (!chip || !chip.dataset) return;
    const id = Number(chip.dataset.projectId);
    if (!Number.isSafeInteger(id) || id <= 0) return;
    const info = projectChipInfo(id);
    chip.dataset.tip = info.tip;
    chip.setAttribute('aria-label', info.ariaLabel);
    if (info.fullTip) chip.setAttribute('data-tip-full', '');
    else chip.removeAttribute('data-tip-full');
  }

  function syncConvChipTip(chip, allowFetch) {
    const id = Number(chip.dataset.convId);
    if (!Number.isSafeInteger(id) || id <= 0) return;
    const apply = () => {
      const info = convChipInfo(id);
      applyChipTip(chip, info);
      chip.setAttribute('aria-label', info.ariaLabel);
    };
    apply();
    if (allowFetch && !knownConv(id)) resolveConv(id).then(() => { if (chip.isConnected) apply(); });
  }

  function formatMemoryTip(entry, scopeId) {
    if (!entry) return null;
    const scope = scopeId === 'org'
      ? 'SPQR memory'
      : String(scopeId).startsWith('charter:')
        ? 'Senator memory'
        : (projectById(scopeId)?.name || `Project #${scopeId}`);
    const status = entry.status === 'proposed' ? ' (proposed)' : '';
    const body = trimTipText(B.plainExcerpt ? B.plainExcerpt(entry.body || '') : entry.body, 200);
    const head = `M${entry.id} · ${scope}${status}`;
    return { tip: body ? `${head}\n${body}` : head, fullTip: true };
  }

  function findMemoryEntryNow(id, scopeId) {
    const mc = getMemoryCitationsState();
    if (scopeId === 'org') return (mc?.org || []).find((e) => e.id === id) || null;
    if (String(scopeId).startsWith('charter:')) return (mc?.charter || []).find((e) => e.id === id) || null;
    const cached = typeof projectMemory !== 'undefined' ? projectMemory.cache.get(scopeId) : null;
    if (cached && !cached.dirty && cached.data && Array.isArray(cached.data.entries)) {
      const hit = cached.data.entries.find((e) => e.id === id);
      if (hit) return hit;
    }
    const lazy = refTip.memCache.get(scopeId);
    return Array.isArray(lazy) ? (lazy.find((e) => e.id === id) || null) : null;
  }

  function syncMemoryChipTip(chip, allowFetch) {
    if (!chip || !chip.dataset) return;
    const id = Number(chip.dataset.memoryId);
    if (!Number.isSafeInteger(id) || id <= 0) return;
    const fallback = { tip: `Memory M${id}`, fullTip: false };
    const mc = getMemoryCitationsState();
    if (S.role !== 'owner' || !mc || !mc.index || !mc.index.has(id)) {
      applyChipTip(chip, fallback);
      return;
    }
    const scopeId = mc.index.get(id);
    const hit = findMemoryEntryNow(id, scopeId);
    if (hit) {
      applyChipTip(chip, formatMemoryTip(hit, scopeId));
      return;
    }
    applyChipTip(chip, fallback);
    if (!allowFetch || scopeId === 'org' || !Number.isSafeInteger(Number(scopeId))) return;
    const key = `mem:${scopeId}:${id}`;
    if (refTip.inFlight && refTip.inFlight.key === key) return;
    abortRefTipFetch();
    const ver = refTip.memVersion;
    refTip.chip = chip;
    refTip.timer = setTimeout(async () => {
      refTip.timer = null;
      if (ver !== refTip.memVersion || !chip.isConnected || S.role !== 'owner') return;
      const abort = new AbortController();
      refTip.inFlight = { key, abort };
      try {
        const data = await api('GET', '/api/v1/memory?scope=project&id=' + encodeURIComponent(scopeId),
          undefined, {}, { signal: abort.signal });
        if (ver !== refTip.memVersion || abort.signal.aborted || S.role !== 'owner') return;
        const entries = Array.isArray(data?.entries) ? data.entries : [];
        refTip.memCache.set(scopeId, entries);
        const entry = entries.find((e) => e.id === id && (e.status === 'active' || e.status === 'proposed'));
        if (entry && chip.isConnected) applyChipTip(chip, formatMemoryTip(entry, scopeId));
      } catch (_e) {
        // Keep clean fallback on abort/error.
      } finally {
        if (refTip.inFlight && refTip.inFlight.abort === abort) refTip.inFlight = null;
      }
    }, 80);
  }

  function tipSenderLabel(sender) {
    if (!sender) return '';
    const myId = viewer().id;
    if (myId != null && sender.id === myId) return 'You';
    if (!isGuest() && (sender.kind === 'owner' || (ownerId() != null && sender.id === ownerId()))) return 'You';
    return sender.display_name || sender.handle || (sender.kind === 'owner' ? 'Owner' : 'Unknown');
  }

  function convLastSenderLabel(c) {
    const sid = c?.last?.sender_id;
    if (sid == null) return c?.last?.sender_name || '';
    const myId = viewer().id;
    if (myId != null && sid === myId) return 'You';
    const member = (c.members || []).find((m) => m.id === sid);
    if (member) return tipSenderLabel(member);
    const agent = agentById(sid);
    if (agent) return agent.display_name || agent.handle || '';
    if (S.board?.owner && S.board.owner.id === sid) return tipSenderLabel(S.board.owner);
    return c.last.sender_name || '';
  }

  function formatMessageTip(m, convId) {
    if (!m) return null;
    const who = tipSenderLabel(m.sender) || 'Unknown';
    const conv = convId != null ? S.convs.find((c) => c.id === convId) : null;
    const where = conv ? convTitle(conv) : '';
    const loc = where && where !== who ? `${who} in ${where}` : who;
    let body = trimTipText(B.plainExcerpt ? B.plainExcerpt(m.body || '') : m.body, 180);
    if (!body && Array.isArray(m.attachments) && m.attachments.length) {
      body = m.attachments.length === 1
        ? `[Attachment: ${m.attachments[0].filename || 'file'}]`
        : `[${m.attachments.length} attachments]`;
    }
    const head = `#${m.id} · ${loc}`;
    return { tip: body ? `${head}\n${body}` : head, fullTip: true, convId: convId != null ? Number(convId) : null, denied: false };
  }

  function findMessageTipNow(id) {
    if (S.conv && S.msgsConvId === S.conv.id) {
      const cur = S.msgs.find((m) => m.id === id);
      if (cur) return formatMessageTip(cur, S.conv.id);
    }
    for (const [cid, entry] of S.cache.entries()) {
      if (!S.convs.some((c) => c.id === cid)) continue;
      const hit = (entry?.msgs || []).find((m) => m.id === id);
      if (hit) return formatMessageTip(hit, cid);
    }
    for (const c of S.convs) {
      if (c.last && c.last.id === id) {
        const who = convLastSenderLabel(c);
        if (!who && B.isGroup(c)) break;
        const where = convTitle(c);
        const loc = who && where && where !== who ? `${who} in ${where}` : (who || where);
        const body = trimTipText(B.plainExcerpt ? B.plainExcerpt(c.last.excerpt || '') : c.last.excerpt, 180);
        const head = loc ? `#${id} · ${loc}` : `#${id}`;
        return { tip: body ? `${head}\n${body}` : head, fullTip: true, convId: c.id, denied: false };
      }
    }
    const cached = refTip.msgCache.get(id) || null;
    if (cached && cached.convId != null && !S.convs.some((c) => c.id === cached.convId)) {
      refTip.msgCache.delete(id);
      return null;
    }
    return cached;
  }

  function syncMessageChipTip(chip, allowFetch) {
    if (!chip || !chip.dataset) return;
    const id = Number(chip.dataset.msgId);
    if (!Number.isSafeInteger(id) || id <= 0) return;
    const cached = findMessageTipNow(id);
    if (cached) {
      applyChipTip(chip, cached);
      return;
    }
    const fallback = { tip: `Message #${id}`, fullTip: false, convId: null, denied: false };
    applyChipTip(chip, fallback);
    if (!allowFetch || !S.board) return;
    const key = `msg:${id}`;
    if (refTip.inFlight && refTip.inFlight.key === key) return;
    abortRefTipFetch();
    const ver = refTip.msgVersion;
    refTip.chip = chip;
    refTip.timer = setTimeout(async () => {
      refTip.timer = null;
      if (ver !== refTip.msgVersion || !chip.isConnected || !S.board) return;
      const abort = new AbortController();
      refTip.inFlight = { key, abort };
      try {
        const loc = await api('GET', `/api/v1/messages/${id}/location`, undefined, {}, { signal: abort.signal });
        if (ver !== refTip.msgVersion || abort.signal.aborted) return;
        const cid = loc && loc.conversation_id != null ? Number(loc.conversation_id) : null;
        if (cid == null || !S.convs.some((c) => c.id === cid)) {
          setMsgTipCache(id, { tip: `Message #${id}`, fullTip: false, convId: null, denied: true });
          return;
        }
        const win = await api('GET', `/api/v1/conversations/${cid}/messages?around=${id}&limit=1`,
          undefined, {}, { signal: abort.signal });
        if (ver !== refTip.msgVersion || abort.signal.aborted || !S.convs.some((c) => c.id === cid)) return;
        const msg = (win?.messages || []).find((m) => m.id === id);
        const info = msg
          ? formatMessageTip(msg, cid)
          : { tip: `Message #${id}`, fullTip: false, convId: cid, denied: true };
        setMsgTipCache(id, info);
        if (chip.isConnected) applyChipTip(chip, info);
      } catch (e) {
        if (ver !== refTip.msgVersion || abort.signal.aborted) return;
        if (e && (e.status === 403 || e.status === 404)) {
          setMsgTipCache(id, { tip: `Message #${id}`, fullTip: false, convId: null, denied: true });
        }
      } finally {
        if (refTip.inFlight && refTip.inFlight.abort === abort) refTip.inFlight = null;
      }
    }, 80);
  }

  function syncChip(chip, allowFetch) {
    if (!chip || !chip.isConnected || chip.closest('#ext-thread-view')) return;
    if (chip.matches('.md-task-ref[data-task-id]')) { syncTaskChipTip(chip); return; }
    if (chip.matches('.md-project-ref[data-project-id]')) { syncProjectChipTip(chip); return; }
    if (chip.matches('.md-conv-ref[data-conv-id]')) { syncConvChipTip(chip, allowFetch); return; }
    if (chip.matches('.md-memory-ref[data-memory-id]')) { syncMemoryChipTip(chip, allowFetch); return; }
    if (chip.matches('.md-msg-ref[data-msg-id]')) { syncMessageChipTip(chip, allowFetch); }
  }

  function isAnchorVisibleInThread(anchor) {
    if (!anchor || !anchor.isConnected) return false;
    const r = anchor.getBoundingClientRect();
    if (!r.width && !r.height) return false;
    const box = $('messages');
    if (box && box.contains(anchor)) {
      const br = box.getBoundingClientRect();
      if (r.bottom <= br.top || r.top >= br.bottom || r.right <= br.left || r.left >= br.right) return false;
    }
    return r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
  }

  function positionRefChoiceMenu(anchor) {
    const menu = $('ref-choice-menu');
    if (!menu || menu.hidden || !anchor || !anchor.isConnected) return;
    const r = anchor.getBoundingClientRect();
    const w = menu.offsetWidth;
    const hgt = menu.offsetHeight;
    const left = Math.max(8, Math.min(r.left, innerWidth - w - 8));
    let top = r.bottom + 6;
    if (top + hgt > innerHeight - 8 && r.top - hgt - 6 >= 8) top = r.top - hgt - 6;
    top = Math.max(8, Math.min(top, innerHeight - hgt - 8));
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
  }

  function messageChoiceSubtitle(id) {
    const cached = findMessageTipNow(id);
    if (!cached || !cached.fullTip || !cached.tip) return '';
    const parts = String(cached.tip).split('\n');
    const head = (parts[0] || '').replace(/^#\d+\s*·\s*/, '').trim();
    const body = (parts.slice(1).join(' ') || '').trim();
    if (head && body) return `${head}: ${body}`;
    return body || head;
  }

  function openRefChoiceMenu(id, foundTask, anchor, knownConvId) {
    const menu = $('ref-choice-menu');
    if (!menu || !anchor || !anchor.isConnected) return;
    closeMsgMenu(false);
    const openSeq = ++S.jump.seq;
    clear(menu);
    refChoice.anchor = anchor;
    const taskTitle = String(foundTask.task.title || '').replace(/\s+/g, ' ').trim() || `Task #${id}`;
    const projectName = trimTipText(foundTask.project?.name, 80);
    const taskBtn = h('button', {
      type: 'button', role: 'menuitem', class: 'ref-choice-item', 'data-act': 'task',
      'data-task-id': String(id),
      onclick: () => { closeRefChoiceMenu(false); openTaskChatById(id); },
    },
      ctxIcon('task'),
      h('span', { class: 'ref-choice-body' },
        h('span', { class: 'ref-choice-title', text: `Open Task #${id}: ${taskTitle}` }),
        projectName ? h('span', { class: 'ref-choice-sub', text: `${projectName} · Left-click: chat · Middle-click: Projects` }) : null));
    taskBtn.addEventListener('mousedown', (ev) => {
      if (ev.button === 1) { ev.preventDefault(); ev.stopPropagation(); }
    });
    taskBtn.addEventListener('auxclick', (ev) => {
      if (ev.button !== 1) return;
      ev.preventDefault();
      ev.stopPropagation();
      closeRefChoiceMenu(false);
      jumpToTaskId(id);
    });

    const subText = messageChoiceSubtitle(id);
    const msgSub = h('span', { class: 'ref-choice-sub', text: subText });
    if (!subText) msgSub.hidden = true;
    const msgBtn = h('button', {
      type: 'button', role: 'menuitem', class: 'ref-choice-item', 'data-act': 'message',
      'data-msg-id': String(id),
      onclick: () => {
        closeRefChoiceMenu(false);
        jumpToMessage(id, knownConvId != null ? { convId: knownConvId } : undefined);
      },
    },
      ctxIcon('chat'),
      h('span', { class: 'ref-choice-body' },
        h('span', { class: 'ref-choice-title', text: `Jump to Message #${id}` }),
        msgSub));

    menu.append(taskBtn, msgBtn);
    menu.hidden = false;
    positionRefChoiceMenu(anchor);
    const box = $('messages');
    refChoice.scrollTop = box ? box.scrollTop : 0;
    refChoice.scrollLeft = box ? box.scrollLeft : 0;
    taskBtn.focus({ preventScroll: true });

    if (!subText && knownConvId != null && S.board && S.convs.some((c) => c.id === knownConvId)) {
      const subAbort = new AbortController();
      refChoice.abort = subAbort;
      api('GET', `/api/v1/conversations/${knownConvId}/messages?around=${id}&limit=1`, undefined, {}, { signal: subAbort.signal }).then((win) => {
        if (S.jump.seq !== openSeq || subAbort.signal.aborted || menu.hidden || !msgSub.isConnected) return;
        if (!S.convs.some((c) => c.id === knownConvId)) return;
        const msg = (win?.messages || []).find((m) => m.id === id);
        if (!msg) return;
        setMsgTipCache(id, formatMessageTip(msg, knownConvId));
        const updated = messageChoiceSubtitle(id);
        if (!updated) return;
        msgSub.textContent = updated;
        msgSub.hidden = false;
        positionRefChoiceMenu(anchor);
      }).catch(() => {}).finally(() => {
        if (refChoice.abort === subAbort) refChoice.abort = null;
      });
    }
  }

  async function disambiguateMessageRef(id, anchor, seq, navigation, currentConvId, meta) {
    if (seq !== S.jump.seq || navigation !== S.navigation) return;
    const hostMsgId = meta.hostMsgId;
    const chipIdx = meta.chipIdx;
    const wasVisibleAtClick = meta.wasVisibleAtClick;
    refChoice.scrollTop = meta.scrollTop;
    refChoice.scrollLeft = meta.scrollLeft;
    const abort = new AbortController();
    refChoice.pending = true;
    refChoice.anchor = anchor;
    refChoice.wasVisibleAtClick = wasVisibleAtClick;
    refChoice.abort = abort;
    let locatedConvId = null;
    try {
      const loc = await api('GET', `/api/v1/messages/${id}/location`, undefined, {}, { signal: abort.signal });
      if (seq !== S.jump.seq || navigation !== S.navigation || abort.signal.aborted) return;
      locatedConvId = loc && loc.conversation_id != null ? Number(loc.conversation_id) : null;
    } catch (e) {
      if (seq !== S.jump.seq || navigation !== S.navigation || abort.signal.aborted || (e && e.name === 'AbortError')) return;
      toast(e.status === 403 ? `Message #${id} is in a conversation you are not part of.`
        : e.status === 404 ? `Message #${id} does not exist.` : `Could not find message #${id}.`, 'bad');
      return;
    } finally {
      if (refChoice.abort === abort) {
        refChoice.pending = false;
        refChoice.abort = null;
      }
    }
    if (locatedConvId == null) {
      toast(`Could not find message #${id}.`, 'bad');
      return;
    }
    if (locatedConvId === currentConvId) {
      jumpToMessage(id, { convId: locatedConvId });
      return;
    }
    const freshTask = findTaskWithProject(id);
    if (!freshTask) {
      jumpToMessage(id, { convId: locatedConvId });
      return;
    }
    let targetAnchor = anchor;
    if (!targetAnchor || !targetAnchor.isConnected) {
      targetAnchor = null;
      if (hostMsgId != null) {
        const row = document.querySelector(`#messages .msg[data-msg-id="${CSS.escape(hostMsgId)}"]`);
        const chips = row ? Array.from(row.querySelectorAll(`.md-msg-ref[data-msg-id="${id}"]`)) : [];
        targetAnchor = (chipIdx >= 0 && chips[chipIdx]) || chips[0] || null;
      }
    }
    if (!targetAnchor || !targetAnchor.isConnected) return;
    if (wasVisibleAtClick && !isAnchorVisibleInThread(targetAnchor)) return;
    if (seq !== S.jump.seq || navigation !== S.navigation) return;
    openRefChoiceMenu(id, freshTask, targetAnchor, locatedConvId);
  }

  $('messages').addEventListener('scroll', () => {
    const menu = $('ref-choice-menu');
    const box = $('messages');
    if (!box) return;
    if (menu && !menu.hidden && (box.scrollTop !== refChoice.scrollTop || box.scrollLeft !== refChoice.scrollLeft)) {
      closeRefChoiceMenu(false);
      return;
    }
    if (refChoice.pending && refChoice.wasVisibleAtClick && refChoice.anchor && refChoice.anchor.isConnected && !isAnchorVisibleInThread(refChoice.anchor)) {
      closeRefChoiceMenu(false);
    }
  });

  root.LyraRefTips = {
    abortFetch: abortRefTipFetch,
    clearMemoryCache: clearRefTipMemoryCache,
    pruneMsgConv: pruneRefTipMsgConv,
    syncMsgVisibility: syncRefTipMsgVisibility,
    resetCaches: resetRefTipCaches,
    syncChip,
    disambiguateMessageRef,
    isAnchorVisible: isAnchorVisibleInThread,
  };
})(window);
