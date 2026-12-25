// Lyra chat-menus.js: the menus of the chat list and the open chat. Lazy since Task #478: it loads at idle after the first
// paint, or on the first click that needs it. app.js keeps a short opener for each menu (withMenus), which stops the
// browser's own menu and keeps the event's point and target. Closing, the keyboard and outside clicks also stay in app.js,
// because they must work on every menu at any time.
(function (root) {
  'use strict';

  // === Messages: the menu of a message, of selected text and of an attachment ===

  function openMsgSelectionMenu(ev, m, selCtx) {
    closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
    commentsUI?.hidePill?.();
    const menu = clear($('msg-menu'));
    const cur = currentMsg(m.id) || m;
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'copy-selection',
      onclick: () => { closeMsgMenu(false); copyText(selCtx.quoteText); } },
      ctxIcon('copy'), h('span', { class: 'ctx-label', text: 'Copy' })));
    if (S.conv && !S.conv.read_only && S.conv.kind !== 'agent_agent' && commentsUI) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'comment-selection',
        onclick: () => { closeMsgMenu(false); commentsUI.openCreate(selCtx); } },
        ctxIcon('comment'), h('span', { class: 'ctx-label', text: 'Comment\u2026' })));
    }
    const fromKeys = ev.type === 'keydown' || !ev.clientX;
    const r = (selCtx.range && typeof selCtx.range.getBoundingClientRect === 'function'
      ? selCtx.range.getBoundingClientRect() : null);
    const rowRect = (ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : selCtx.msgEl).getBoundingClientRect();
    menu.hidden = false;
    let x, y;
    if (ev.type === 'touch-selection') {
      const cx = ev.clientX || (r && r.width ? r.left + r.width / 2 : rowRect.left + 24);
      x = cx - menu.offsetWidth / 2;
      const below = r && r.height ? r.bottom + 8 : ev.clientY + 8;
      const above = r && r.height ? r.top - menu.offsetHeight - 8 : ev.clientY - menu.offsetHeight - 8;
      y = (below + menu.offsetHeight <= window.innerHeight - 8 || above < 8) ? below : above;
    } else {
      x = fromKeys ? (r && r.width ? r.left : rowRect.left + 24) : ev.clientX;
      y = fromKeys ? (r && r.height ? r.bottom + 4 : rowRect.top + 24) : ev.clientY;
    }
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
    menu.querySelector('[role="menuitem"]').focus({ preventScroll: true });
    const box = $('messages');
    S.msgMenu = { id: cur.id, scrollTop: box.scrollTop, scrollLeft: box.scrollLeft };
  }

  function openMsgMenu(ev, m) {
    closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
    if (pinsUI) pinsUI.closePopover(false);
    const anchor = ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : ev.target;
    const r = anchor.getBoundingClientRect();
    const fromKeys = ev.type === 'keydown' || ev.type === 'click' || !ev.clientX;
    const menu = clear($('msg-menu'));
    const cur = currentMsg(m.id) || m;
    if (B.canReact(S.conv, cur)) {
      menu.append(MOD.rx.strip({ reactions: shownReactions(cur), viewerId: viewer().id, icon: icon('react', 17),
        onPick: (e) => { closeMsgMenu(true); toggleReaction(cur, e); },
        onMore: () => { const at = menu.getBoundingClientRect(); closeMsgMenu(false); openPicker(cur, null, at); } }));
    }
    if (canReply(cur)) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'reply',
        onclick: () => { closeMsgMenu(false); startReply(cur); } },
      ctxIcon('reply'), h('span', { class: 'ctx-label', text: 'Reply' })));
    }
    if (mqNoHover.matches && cur.body) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'copy-text',
        onclick: () => { closeMsgMenu(true); copyText(cur.body); } },
      ctxIcon('copy'), h('span', { class: 'ctx-label', text: 'Copy text' })));
    }
    if (cur.id && !cur.local) {
      const starred = favorites.has('message', cur.id);
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'favorite',
        onclick: () => { closeMsgMenu(true); favorites.toggle('message', cur.id); } },
      ctxIcon('star', { filled: starred, active: starred }),
      h('span', { class: 'ctx-label', text: starred ? 'Unstar message' : 'Star message' })));
      if (canPinInConv() && cur.state !== 'cancelled') {
        const cached = S.pinsCache.get(S.conv.id);
        const pinned = pinsUI ? pinsUI.isPinned(cur.id) : !!pinnedInfoFor(cur.id);
        const pinCount = pinsUI ? pinsUI.count() : ((cached && Array.isArray(cached.pins)) ? cached.pins.length : 0);
        const pinLimit = pinsUI ? pinsUI.limit() : ((cached && cached.limit > 0) ? cached.limit : (MOD.pins ? MOD.pins.CAP_LIMIT : 20));
        const atCap = !pinned && pinCount >= pinLimit;
        if (atCap) {
          const tip = (MOD.pins && MOD.pins.CAP_TOOLTIP) || '20 messages are pinned here. Unpin one first.';
          menu.append(h('span', { class: 'ctx-disabled-tip', 'data-tip': tip },
            h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'pin',
              disabled: true, 'aria-disabled': 'true', 'aria-label': `Pin message. ${tip}` },
              ctxIcon('pin'), h('span', { class: 'ctx-label', text: 'Pin message' }))));
        } else {
          menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'pin',
            onclick: () => { closeMsgMenu(true); setMessagePinned(S.conv.id, cur.id, !pinned); } },
            ctxIcon('pin', { filled: pinned, active: pinned }),
            h('span', { class: 'ctx-label', text: pinned ? 'Unpin message' : 'Pin message' })));
        }
      }
    }
    if (!isGuest() && cur.id && !cur.local && (cur.sender?.kind === 'agent' || cur.recipient?.kind === 'agent' || cur.deliveries?.length)) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'details',
        onclick: () => { closeMsgMenu(false); showDetails(cur); } },
        ctxIcon('info'), h('span', { class: 'ctx-label', text: 'Details' })));
    }
    const humanSender = !isMine(cur) && !cur.local && cur.sender && (cur.sender.kind === 'owner' || cur.sender.kind === 'guest');
    if (humanSender && canMessagePerson(cur.sender)) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'message-person',
        onclick: () => { closeMsgMenu(false); openWithHuman(cur.sender); } },
        ctxIcon('chat'), h('span', { class: 'ctx-label', text: `Message ${cur.sender.display_name}` })));
    }
    if (humanSender && inGroup() && !S.conv.read_only && cur.sender.handle
        && groupHumans(S.conv).some((p) => p.id === cur.sender.id)) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'mention-person',
        onclick: () => { closeMsgMenu(false); insertComposerMention(cur.sender.handle); } },
        ctxIcon('at'), h('span', { class: 'ctx-label', text: `@mention ${cur.sender.display_name}` })));
    }
    FILES?.menu(menu, cur, ev.target);
    // Task #17: every stored message shows its ID ("#1033", tabular) as the last item; activating it copies
    // the ID and the item says "Copied" for a moment (the menu stays open; Escape or a click outside closes it).
    const ref = B.messageRef(cur);
    if (ref) {
      if (menu.firstChild) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
      const label = h('span', { class: 'ctx-label', text: 'Copy ID' });
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'copy-id',
        'data-tip': `Copy ${ref}`, onclick: () => copyMessageRef(ref, label) },
      ctxIcon('hash'), label, h('span', { class: 'ctx-id tnum', text: ref })));
    }
    if (!menu.firstChild) return;
    const ae = document.activeElement, returnFocusEl = ae?.closest('.msg')?.dataset.msgId === String(m.id) ? ae : null;
    const fromSenderBtn = anchor.classList && (anchor.classList.contains('msg-sender-btn') || anchor.classList.contains('msg-avatar-btn'));
    menu.hidden = false;
    const x = fromKeys ? (ev.type === 'click' ? (fromSenderBtn ? r.left : r.right - menu.offsetWidth) : r.left + 24) : ev.clientX;
    const y = fromKeys ? (ev.type === 'click' ? r.bottom + 4 : r.top + 24) : ev.clientY;
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
    menu.querySelector('[role^="menuitem"]').focus();
    const box = $('messages');
    S.msgMenu = { id: m.id, returnFocusEl, scrollTop: box.scrollTop, scrollLeft: box.scrollLeft };
  }

  async function copyMessageRef(ref, label) {
    clearTimeout(S.copyIdTimer);
    const ok = await copyText(ref);
    // Keyboard users stay in the menu: arrows and Escape keep working after the copy (Task #17 QA).
    const item = label.closest('[role="menuitem"]');
    if (item && item.isConnected && !$('msg-menu').hidden && document.activeElement !== item) item.focus({ preventScroll: true });
    label.textContent = ok ? 'Copied' : 'Copy failed';
    $('msg-menu-status').textContent = ok ? `Copied ${ref}` : `Could not copy ${ref}`;
    S.copyIdTimer = setTimeout(() => { label.textContent = 'Copy ID'; $('msg-menu-status').textContent = ''; }, 1600);
  }

  function openAttachMenu(ev, opts) {
    closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
    if (pinsUI) pinsUI.closePopover(false);
    if (typeof hashChips !== 'undefined' && hashChips.close) hashChips.close(false);
    const menu = clear($('msg-menu'));
    menu.classList.add('is-attach-menu');
    menu.setAttribute('aria-label', 'Image actions');
    const o = opts || {};
    const stagedItem = o.stagedItem || null;
    const image = o.image || (stagedItem && stagedItem.image) || null;
    const uploading = !image || image.id == null;
    const id = uploading ? null : Number(image.id);
    const fallbackName = o.name || (stagedItem && stagedItem.name) || 'Image';
    const info = id != null ? resolveAttachmentMeta(id, (image && image.filename) || fallbackName)
      : { id: null, attachment: null, filename: fallbackName, isFile: false, available: false, meta: '' };
    const fname = info.filename;
    const rawRef = uploading ? '' : (o.raw || B.attachmentRef(image, fname));

    const preview = (!uploading && !info.isFile && info.available)
      ? h('img', { class: 'attach-menu-thumb', src: attachmentThumbUrl(id), alt: '' })
      : h('span', { class: 'attach-menu-thumb', 'aria-hidden': 'true' }, icon(info.isFile ? 'txt' : 'image', 16));
    let subText = 'Uploading\u2026';
    if (!uploading) {
      if (stagedItem) subText = `Attachment #${id} \u00b7 ${info.meta || 'ready'}`;
      else subText = `Attachment #${id}` + (info.meta ? ` \u00b7 ${info.meta}` : '');
    }
    menu.append(h('div', { class: 'attach-menu-header' },
      preview,
      h('div', { class: 'attach-menu-meta' },
        h('span', { class: 'attach-menu-name', text: fname }),
        h('span', { class: 'attach-menu-sub', text: subText }))));

    const disTip = uploading ? 'Uploading\u2026' : (!info.available ? 'No longer available' : null);
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-open',
      disabled: !!(uploading || !info.available),
      'aria-disabled': (uploading || !info.available) ? 'true' : null,
      'data-tip': disTip,
      onclick: () => {
        if (uploading || !info.available) return;
        closeMsgMenu(false);
        openAttachmentCitation(id, fname, o.anchorEl);
      } },
    h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('expand', 15)),
    h('span', { class: 'ctx-label', text: info.isFile ? 'Open file' : 'Open image' })));

    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-copy',
      disabled: uploading,
      'aria-disabled': uploading ? 'true' : null,
      'data-tip': uploading ? 'Uploading\u2026' : null,
      onclick: async () => {
        if (uploading) return;
        closeMsgMenu(true);
        const ok = await copyText(rawRef);
        $('msg-menu-status').textContent = ok ? `Copied Attachment #${id}` : 'Copy failed';
        toast(ok ? `Copied Attachment #${id}` : 'Could not copy reference', ok ? 'ok' : 'bad');
      } },
    h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('copy', 15)),
    h('span', { class: 'ctx-label', text: 'Copy reference' })));

    if (canInsertAttachmentRef()) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-insert',
        disabled: uploading,
        'aria-disabled': uploading ? 'true' : null,
        'data-tip': uploading ? 'Uploading\u2026' : null,
        onclick: () => {
          if (uploading) return;
          closeMsgMenu(false);
          insertAttachmentRefIntoEditor(rawRef);
        } },
      h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('insert', 15)),
      h('span', { class: 'ctx-label', text: 'Insert reference' }),
      h('span', { class: 'ctx-note', text: 'Middle-click' })));
    }

    if (stagedItem) {
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-remove',
        onclick: () => { closeMsgMenu(false); FILES.remove(stagedItem); } },
      h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('close', 15)),
      h('span', { class: 'ctx-label', text: 'Remove from message' })));
    } else if (!uploading && info.available) {
      menu.append(h('a', { class: 'ctx-item', role: 'menuitem', 'data-act': 'attach-download',
        href: attachmentUrl(id), download: fname,
        onclick: () => closeMsgMenu(false) },
      h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('download', 15)),
      h('span', { class: 'ctx-label', text: info.isFile ? 'Download file' : 'Download image' })));
    }

    const anchor = o.anchorEl || (ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : ev.target);
    const r = anchor && anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : { left: 16, bottom: 16 };
    const fromKeys = ev.type === 'keydown' || !ev.clientX;
    menu.hidden = false;
    const x = fromKeys ? r.left : ev.clientX;
    const y = fromKeys ? (r.bottom + 4) : ev.clientY;
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
    const firstEnabled = menu.querySelector('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])');
    if (firstEnabled) firstEnabled.focus({ preventScroll: true });
    const box = $('messages');
    S.msgMenu = { id: null, kind: 'attach', returnFocusEl: anchor, scrollTop: box.scrollTop, scrollLeft: box.scrollLeft };
  }

  function insertComposerMention(handle) {
    if (!handle) return;
    const ta = $('compose-body');
    if ($('composer').hidden) return;
    const before = ta.value.slice(0, ta.selectionStart ?? ta.value.length);
    const prefix = before && !/\s$/.test(before) ? ' ' : '';
    B.insertAtSelection(ta, `${prefix}@${handle} `);
    closeMention();
    saveDraft();
    autoGrow();
    renderImages();
    renderRoute();
    ta.focus();
  }

  // === Chat list: the menu of a row and the Unread list ===

  function renderConvMenu(focusSel) {
    const m = S.convMenu;
    if (!m) return;
    const c = S.convs.find((x) => x.id === m.conv.id) || m.conv;
    m.conv = c;
    const menu = clear($('conv-menu'));
    if (isGuest() && B.isGroup(c)) appendChatNotificationItem(menu, c);
    if (!isGuest() && canUseChatTabs()) {
      menu.append(h('button', {
        type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'open-new-tab',
        onclick: () => { closeConvMenu(false); openConvInNewTab(c.id, { background: false }); },
      }, ctxIcon('newTab'), h('span', { class: 'ctx-label', text: 'Open in new tab' })));
    }
    menu.append(h('button', {
      type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'live-widgets',
      onclick: () => { const a = m.trigger?.isConnected ? m.trigger : m; closeConvMenu(false); openLiveWidgets(a, c.id, { triggerEl: m.trigger, anyConv: true }); },
    }, ctxIcon('widget'), h('span', { class: 'ctx-label', text: 'Widgets' })));
    if (!isGuest() && !B.isTeam(c)) {
      if (menu.firstChild) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
      if (c.kind === 'owner_agent') renderAgentDmSection(menu, m, c);
      else if (B.isGroup(c)) renderGroupSection(menu, c);
      const pinned = !!c.pinned;
      if (menu.lastChild && !menu.lastChild.classList.contains('ctx-sep')) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'hide', 'aria-disabled': String(pinned),
          'data-tip': pinned ? 'Pinned cannot be hidden' : null, onclick: () => hideConv(c) },
          ctxIcon('eyeOff'),
          h('span', { class: 'ctx-label', text: 'Hide conversation' }),
          pinned ? h('span', { class: 'ctx-note', text: 'Pinned cannot be hidden' }) : null));
    }
    menu.hidden = false;
    const w = menu.offsetWidth; const hgt = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(m.x, window.innerWidth - w - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(m.y, window.innerHeight - hgt - 8)) + 'px';
    if (focusSel) {
      const f = menu.querySelector(focusSel + ':not([disabled])') || menu.querySelector('[role="menuitem"]');
      if (f) f.focus();
    }
  }

  // Project and task rows: what the chat belongs to, and a way to the project (expand for projects).
  function renderGroupSection(menu, c) {
    const projects = (S.board && S.board.projects) || [];
    const ctx = B.groupContext(c, projects);
    const p = ctx.project;
    const g = c.kind === 'project' ? convGroupsNow() : null;
    const node = g ? g.groupTree.concat(Object.values(g.pinnedTasks)).find((n) => n.conv.id === c.id && n.project && n.total) : null;
    const items = [];
    if (p && B.isGroup(c)) items.push(h('button', { type:'button', role:'menuitem', class:'ctx-item', 'data-act':'members',
      onclick:() => { closeConvMenu(false); lazyOpenMembers(c.id, document.querySelector('.conv-row[data-conv-id="' + c.id + '"] .conv-main')); } },
      ctxIcon('people'), h('span', {class:'ctx-label', text:'Members and roles…'})));
    if (node) {
      const open = projectExpanded(node);
      items.push(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'expand',
        onclick: () => { closeConvMenu(false); toggleProject(node.project.id); focusExpand(c.id); } },
        ctxIcon('list'), h('span', { class: 'ctx-label', text: open ? 'Hide task chats' : `Show task chats (${node.total})` })));
    }
    if (p) {
      items.push(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'project',
        onclick: () => { closeConvMenu(false); openProjectTab(p); } },
        ctxIcon('project'), h('span', { class: 'ctx-label', text: 'Open in Projects' })));
    }
    if (items.length) menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': convTitle(c) }, items));
    appendChatNotificationItem(menu, c);
  }

  function appendChatNotificationItem(menu, c) {
    const allMsgs = !B.groupMentionsOnly(c, S.view);
    menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': 'Notifications' },
      h('div', { class: 'ctx-head', text: 'Notifications' }),
      h('button', { type: 'button', role: 'menuitemcheckbox', class: 'ctx-item ctx-toggle',
        'aria-checked': String(allMsgs), onclick: () => updateGroupSetting(c) },
        ctxIcon('bell', { active: allMsgs }), h('span', { class: 'ctx-label', text: 'All messages' }),
        h('span', { class: 'mode-toggle is-sm', 'aria-hidden': 'true' }, notificationTrack()))));
  }

  function renderAgentDmSection(menu, m, c) {
    const agent = convAgents(c)[0] || {};
    const all = B.teamDmsWith(S.convs, agent.id);
    const paged = B.paginate(all, m.page, B.TEAM_PAGE_SIZE);
    m.page = paged.page;
    const other = (x) => convAgents(x).find((a) => a.id !== agent.id) || convAgents(x)[0] || {};
    menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': `Agent DMs with ${agent.display_name || 'this agent'}` },
      h('div', { class: 'ctx-head' }, h('span', { text: 'Agent DMs' }),
        paged.pages > 1 ? pager(paged.page, paged.pages, 'Agent DM pages', (p) => {
          m.page = p; renderConvMenu(p > paged.page ? '.pager-btn:last-of-type' : '.pager-btn:first-of-type'); }) : null),
      paged.items.length ? paged.items.map((x) => h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-conv-id': x.id,
        'data-tip': x.last ? B.plainExcerpt(x.last.excerpt) : '', onclick: () => { closeConvMenu(false); openConv(x.id, { user: true }); } },
        avatar(other(x), 'xs'), h('span', { class: 'clip ctx-label', text: other(x).display_name || convTitle(x) }),
        h('span', { class: 'ctx-time tnum', text: x.last ? shortTime(x.last.created_at) : '' })))
        : h('p', { class: 'ctx-empty', text: `${agent.display_name || 'This agent'} has no DMs with other agents yet.` })));
  }

  function hideConv(c) {
    if (c.pinned) return;                             // pinned conversations stay visible
    if (!S.view.hiddenConvIds.includes(c.id)) S.view.hiddenConvIds.push(c.id);
    saveView();
    closeConvMenu(false);
    renderConvList();
  }

  function unreadLead(c) {
    if (c.kind === 'project') return projectAvatar(convProject(c), 'sm');     // Task #24: a rounded square, like its row
    if (B.isGroup(c)) return groupTile(c.kind, null);
    const agents = convAgents(c);
    return avatar(agents[0] || {}, 'sm', { status: null, consul: agents.some((m) => m.role === 'consul') });
  }

  function renderUnreadMenu(opts) {
    const o = opts || {};
    const m = S.unreadMenu;
    if (!m) return;
    const menu = $('unread-menu');
    const list = B.unreadQuickList(S.convs, S.view);
    if (!list.length) { closeUnreadMenu(true); showUnreadNote(); return; }   // everything was read meanwhile
    const ae = document.activeElement;
    const keep = !o.focusFirst && !o.focusLast && ae && menu.contains(ae) ? ae.dataset.convId : null;
    if (keep) {
      const at = list.findIndex((c) => String(c.id) === String(keep));
      if (at >= 0) m.page = B.pageForIndex(at, B.LIST_PAGE_SIZE);
    }
    const paged = B.paginate(list, m.page || 1, B.LIST_PAGE_SIZE);
    m.page = paged.page;
    clear(menu);
    menu.append(h('div', { class: 'um-head' },
      h('span', { 'aria-hidden': 'true', text: 'Unread' }),
      paged.pages > 1
        ? listPagerFor(paged.page, paged.pages, list.length, B.LIST_PAGE_SIZE, 'Unread menu pages',
            (p) => { m.page = p; renderUnreadMenu({ focusFirst: !B._hoverPaging }); }, { compact: true, keepFocus: true })
        : h('span', { class: 'um-hint kbd-hint', 'aria-hidden': 'true', text: 'Enter to open, Esc to close' })));
    for (const c of paged.items) {
      const unread = B.ownerUnread(c, S.view);
      const mentions = c.unread_mention_count || 0;
      const questions = B.ownerOpenQuestions(c);
      const title = convTitle(c);
      const excerpt = convExcerpt(c);
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item um-row' + (mentions ? ' has-mention' : ''),
        'data-conv-id': c.id, 'aria-label': B.unreadRowLabel(title, unread, mentions, questions), 'data-tip': excerpt,
        onclick: () => openFromUnreadMenu(c.id) },
      h('span', { class: 'um-lead' }, unreadLead(c)),
      h('span', { class: 'um-text' }, h('span', { class: 'um-title clip', text: title }), h('span', { class: 'um-excerpt clip', text: excerpt })),
      h('span', { class: 'um-counts', 'aria-hidden': 'true' },                // the list's order: ?, unread, then "@"
        questions ? h('span', { class: 'count-badge is-needs question-badge', text: B.questionBadgeText(questions) }) : null,
        h('span', { class: 'count-badge tnum', text: unread > 99 ? '99+' : String(unread) }),
        mentions ? setMentionBadge(h('span', { class: 'count-badge mention-badge' }), mentions) : null)));
    }
    menu.hidden = false;
    syncChatsTabPopup();
    const tab = chatsTab();
    const r = tab.getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(r.bottom + 6, window.innerHeight - menu.offsetHeight - 8)) + 'px';
    const rows = Array.from(menu.querySelectorAll('[role="menuitem"]'));
    // Opening focuses the first row; a live re-render keeps keyboard focus on the same chat (or the first row
    // when that one was read), and never takes focus from elsewhere.
    const target = o.focusFirst ? rows[0] : o.focusLast ? rows[rows.length - 1]
      : keep ? rows.find((b) => b.dataset.convId === keep) || rows[0] : null;
    if (target) target.focus({ preventScroll: true });
  }

  function openFromUnreadMenu(id) {
    const menu = $('unread-menu');
    const inMenu = menu.contains(document.activeElement);
    closeUnreadMenu(false);
    // Focus must not stay on a hidden row: from the body, the chat's jump (#20) focuses the first unread mention.
    if (inMenu && document.activeElement && document.activeElement.blur) document.activeElement.blur();
    openConv(id, { user: true });
  }

  $('unread-menu').addEventListener('keydown', (ev) => {
    const items = Array.from($('unread-menu').querySelectorAll('[role="menuitem"]'));
    if (!items.length) return;
    const i = items.indexOf(document.activeElement);
    const m = S.unreadMenu;
    const list = B.unreadQuickList(S.convs, S.view);
    const pages = Math.max(1, Math.ceil(list.length / B.LIST_PAGE_SIZE));
    if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeUnreadMenu(true); }
    else if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      if (i < items.length - 1 || pages <= 1 || !m) items[(i + 1) % items.length].focus();
      else { m.page = m.page >= pages ? 1 : m.page + 1; renderUnreadMenu({ focusFirst: true }); }
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      if (i > 0 || pages <= 1 || !m) items[(i - 1 + items.length) % items.length].focus();
      else { m.page = m.page <= 1 ? pages : m.page - 1; renderUnreadMenu({ focusLast: true }); }
    } else if (ev.key === 'PageDown' && pages > 1 && m) {
      ev.preventDefault();
      m.page = m.page >= pages ? 1 : m.page + 1;
      renderUnreadMenu({ focusFirst: true });
    } else if (ev.key === 'PageUp' && pages > 1 && m) {
      ev.preventDefault();
      m.page = m.page <= 1 ? pages : m.page - 1;
      renderUnreadMenu({ focusFirst: true });
    } else if (ev.key === 'Home') { ev.preventDefault(); items[0].focus(); }
    else if (ev.key === 'End') { ev.preventDefault(); items[items.length - 1].focus(); }
    // Enter and Space activate the row (a button); Tab is inert here, like in the other menus.
  });

  // === "#ID": the choice between a task and a message ===

  function positionRefChoiceMenu(anchor) {
    const menu = $('ref-choice-menu');
    if (!menu || menu.hidden || !anchor || !anchor.isConnected) return;
    const r = anchor.getBoundingClientRect();
    const w = menu.offsetWidth;
    const h = menu.offsetHeight;
    const left = Math.max(8, Math.min(r.left, innerWidth - w - 8));
    let top = r.bottom + 6;
    if (top + h > innerHeight - 8 && r.top - h - 6 >= 8) top = r.top - h - 6;
    top = Math.max(8, Math.min(top, innerHeight - h - 8));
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

  // === Chat header: more actions of a DM, and the task and thread controls ===

  function openDmOverflowMenu(anchor) {
    const btns = [...$('conv-header').querySelectorAll('.is-hdr-overflow button, button.is-hdr-overflow')];
    const menu = $('conv-overflow-menu');
    if (!btns.length || !menu || !anchor?.getBoundingClientRect) return;
    closeTransientMenusForZoom();
    clear(menu);
    S.convOverflowMenu = { convId: S.conv?.id ?? null, anchor };
    anchor.setAttribute('aria-expanded', 'true');
    for (const b of btns) {
      const act = b.dataset.act || 'widgets';
      const ico = b.querySelector('svg')?.cloneNode(true);
      menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': act, disabled: b.disabled,
        onclick: () => {
          const a = S.convOverflowMenu?.anchor || anchor;
          closeConvOverflowMenu(false);
          if (act === 'widgets') openLiveWidgets(a, S.conv.id, { triggerEl: a });
          else if (act === 'agent-memory') openAgentMemoryDrawer(Number(b.dataset.agentId), a);
          else { if (a?.isConnected && a.getClientRects().length) a.focus({ preventScroll: true }); b.click(); }
        } }, h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, ico),
        h('span', { class: 'ctx-label', text: b.getAttribute('aria-label') || '' })));
    }
    placeAnchoredMenu(menu, anchor, true, 4);
    menu.querySelector('button:not([disabled])')?.focus({ preventScroll: true });
  }

  let taskPrioMenuSeq = 0;

  function isTaskMenuStale(taskId, opts) {
    if (opts?.seq != null && S.taskPrioMenu && S.taskPrioMenu.seq !== opts.seq) return true;
    const live = findTaskWithProject(taskId)?.task;
    if (!live) return true;
    const liveKind = isThread(live) ? 'thread' : 'task';
    if (opts?.expectedKind && liveKind !== opts.expectedKind) return true;
    if (opts?.expectedVersion != null && live.version != null && live.version !== opts.expectedVersion) return true;
    return false;
  }

  function openTaskPriorityMenu(task, anchor) {
    if (isGuest() || !task || !anchor || !anchor.getBoundingClientRect) return;
    closeTransientMenusForZoom();
    const menu = $('task-prio-menu');
    if (!menu) return;
    clear(menu);
    const sourceKind = isThread(task) ? 'thread' : 'task';
    const thread = sourceKind === 'thread';
    const openingVersion = task.version ?? null;
    const seq = ++taskPrioMenuSeq;
    const intent = { id: task.id, project_id: task.project_id ?? null, sourceKind, openingVersion };
    menu.setAttribute('aria-label', thread ? 'Thread controls' : 'Task controls');
    S.taskPrioMenu = { seq, taskId: task.id, kind: sourceKind, version: openingVersion, anchor };
    anchor.setAttribute('aria-controls', 'task-prio-menu');
    anchor.setAttribute('aria-expanded', 'true');
    if (thread) {
      const current = task.status === 'closed' ? 'closed' : 'open';
      for (const [val, label] of THREAD_STATES) {
        const selected = current === val;
        menu.append(h('button', { type: 'button', role: 'menuitemradio', class: `ctx-item thread-state-item st-${val}`,
          'data-thread-status': val, 'aria-checked': String(selected),
          onclick: () => setThreadStatus(task.id, val, { seq, expectedKind: 'thread', expectedVersion: openingVersion }) },
          h('span', { class: 'ctx-label', text: label }),
          h('span', { class: 'prio-check', 'aria-hidden': 'true', text: selected ? '✓' : '' })));
      }
      menu.append(h('div', { class: 'ctx-sep', role: 'separator' }),
        h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'convert-task',
          onclick: () => openConvertTaskFlow({ ...intent, targetKind: 'task' }, anchor, seq) },
          h('span', { class: 'ctx-label', text: 'Convert to Task' })));
    } else {
      const current = task.priority ?? 1;
      for (const [val, label] of PRIORITIES.slice().reverse()) {
        const selected = current === val;
        menu.append(h('button', { type: 'button', role: 'menuitemradio', class: `ctx-item prio-item p${val}`,
          'data-priority': String(val), 'aria-checked': String(selected),
          onclick: () => setTaskPriority(task.id, val, { seq, expectedKind: 'task', expectedVersion: openingVersion }) },
          h('span', { class: `prio-swatch p${val}`, 'aria-hidden': 'true' }),
          h('span', { class: 'ctx-label', text: label }),
          h('span', { class: 'prio-check', 'aria-hidden': 'true', text: selected ? '✓' : '' })));
      }
      menu.append(h('div', { class: 'ctx-sep', role: 'separator' }),
        h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'convert-thread',
          onclick: () => openConvertTaskFlow({ ...intent, targetKind: 'thread' }, anchor, seq) },
          h('span', { class: 'ctx-label', text: 'Convert to Thread ∞' })));
    }
    placeAnchoredMenu(menu, anchor, false, 6);
    const focusTarget = menu.querySelector('[aria-checked="true"]') || menu.querySelector('[role="menuitemradio"], [role="menuitem"]');
    if (focusTarget) focusTarget.focus({ preventScroll: true });
  }

  function refreshTaskViews() {
    renderThreadHeader();
    renderConvList();
    if (currentTab() === 'projects') renderProjects(true);
    schedule({ board: true });
  }

  async function patchTaskMenuItem(taskId, field, val, opts, kindWord) {
    const stale = isTaskMenuStale(taskId, opts);
    closeTaskPriorityMenu(true);
    if (stale) {
      refreshTaskViews();
      toast('This item changed elsewhere. Loaded the latest controls.', 'bad');
      return;
    }
    const t = findTaskWithProject(taskId)?.task;
    const thread = field === 'status';
    if (!t || (thread ? !isThread(t) || (t.status || 'open') === val : isThread(t) || (t.priority ?? 1) === val)) return;
    const ev = opts?.expectedVersion ?? t.version;
    const payload = { [field]: val, ...(ev != null ? { expected_version: ev } : {}) };
    try {
      const res = await api('PATCH', '/api/v1/tasks/' + taskId, payload);
      const live = findTaskWithProject(taskId)?.task;
      if (live) { if (res?.task) Object.assign(live, res.task); else live[field] = val; }
      refreshTaskViews();
      if (thread && val === 'closed') toast(`Thread #${taskId} closed. Still available in Projects under All.`);
    } catch (e) {
      if (e.data?.error === 'version_conflict') schedule({ board: true });
      toast(e.data?.error === 'version_conflict' ? `Someone updated this ${kindWord} first. Loaded the latest version.` : e.message, 'bad');
    }
  }

  const setThreadStatus = (taskId, status, opts) => patchTaskMenuItem(taskId, 'status', status, opts, 'item');

  const setTaskPriority = (taskId, priority, opts) => patchTaskMenuItem(taskId, 'priority', priority, opts, 'task');

  function openConvertTaskFlow(taskOrIntent, anchor, menuSeq) {
    const sourceKind = taskOrIntent.sourceKind || (isThread(taskOrIntent) ? 'thread' : 'task');
    const openingVersion = taskOrIntent.openingVersion ?? taskOrIntent.version ?? null;
    const targetKind = taskOrIntent.targetKind || (sourceKind === 'thread' ? 'task' : 'thread');
    const intent = { id: taskOrIntent.id, project_id: taskOrIntent.project_id ?? null, sourceKind, openingVersion, targetKind };
    const stale = menuSeq != null
      ? isTaskMenuStale(intent.id, { seq: menuSeq, expectedKind: sourceKind, expectedVersion: openingVersion })
      : false;
    closeTaskPriorityMenu(stale);
    if (stale) {
      refreshTaskViews();
      toast('This item changed elsewhere. Open controls again to review the latest state.', 'bad');
      return;
    }
    return openPanel('projects-ui', current => runConvertTaskFlow(current, intent, anchor));
  }

  root.LyraChatMenus = { openMsgSelectionMenu, openMsgMenu, openAttachMenu, renderConvMenu, renderUnreadMenu,
    openRefChoiceMenu, openDmOverflowMenu, openTaskPriorityMenu, openConvertTaskFlow };
})(window);
