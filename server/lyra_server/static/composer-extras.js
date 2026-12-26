// Task #509: lazy Unread quick list, @mention autocomplete and attachment citation/insert helpers.
(function (root) {
  'use strict';

  function openUnreadMenu(opts) {
    closeNotifyMenu(false);
    closeTaskPriorityMenu(false);
    var o = opts || {};
    cancelOutsideRefocus();
    closeConvMenu(false);
    closeMsgMenu(false);
    if (!B.unreadQuickList(S.convs, S.view).length) { closeUnreadMenu(false); showUnreadNote(); return; }
    var back = o.back && o.back !== document.body && !o.back.closest('#unread-menu') ? o.back : null;
    withMenus(null, function (M) {
      S.unreadMenu = { back: back, page: 1 };
      M.renderUnreadMenu({ focusFirst: true });
    });
  }

  function closeUnreadMenu(restoreFocus) {
    var menu = $('unread-menu');
    var m = S.unreadMenu;
    S.unreadMenu = null;
    var tab = chatsTab();
    syncChatsTabPopup();
    if (!menu || menu.hidden) return;
    var hadFocus = menu.contains(document.activeElement);
    menu.hidden = true;
    if (!restoreFocus) return;
    var back = m && m.back && m.back.isConnected && m.back.getClientRects().length ? m.back : tab;
    if (hadFocus || document.activeElement === document.body) back.focus({ preventScroll: true });
  }

  function showUnreadNote() {
    var note = $('unread-note');
    if (!note) return;
    clearTimeout(S.unreadNoteTimer);
    note.classList.remove('is-shown');
    note.textContent = '';
    var r = chatsTab().getBoundingClientRect();
    note.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 200)) + 'px';
    note.style.top = (r.bottom + 6) + 'px';
    requestAnimationFrame(function () {
      note.textContent = 'No unread chats';
      note.classList.add('is-shown');
      S.unreadNoteTimer = setTimeout(function () {
        note.classList.remove('is-shown');
        S.unreadNoteTimer = setTimeout(function () { note.textContent = ''; }, 400);
      }, 1800);
    });
  }

  document.addEventListener('pointerdown', function (ev) {
    if (!S.unreadMenu || ev.target.closest('#unread-menu') || ev.target.closest('.tab[data-tab="chats"]')) return;
    var m = S.unreadMenu;
    var hadFocus = $('unread-menu').contains(document.activeElement);
    closeUnreadMenu(false);
    if (hadFocus) refocusAfterOutsideClick(m.back || chatsTab(), ev.pointerId);
  });
  document.addEventListener('click', function (ev) {
    if (S.unreadMenu && !ev.target.closest('#unread-menu') && !ev.target.closest('.tab[data-tab="chats"]')) closeUnreadMenu(false);
  }, true);

  function updateMention() {
    if (TY.ime) return;
    var ta = $('compose-body');
    if (!inGroup() || ta.selectionStart !== ta.selectionEnd) { closeMention(); return; }
    var q = B.mentionQuery(ta.value, ta.selectionStart);
    var items = q ? groupMentions(q.query) : [];
    if (!q || !items.length) { closeMention(); return; }
    var prev = S.mention.open && S.mention.items[S.mention.sel] ? S.mention.items[S.mention.sel].handle : null;
    S.mention = { open: true, items: items, q: q, sel: Math.max(0, items.findIndex(function (p) { return p.handle === prev; })) };
    renderMention();
  }

  function renderMention() {
    var listEl = $('mention-list');
    var top = listEl.scrollTop;
    var list = clear(listEl);
    var ta = $('compose-body');
    var m = S.mention;
    list.hidden = !m.open;
    if (!m.open) {
      ta.removeAttribute('aria-activedescendant');
      ta.removeAttribute('aria-controls');
      $('mention-status').textContent = '';
      return;
    }
    var g = groupInfo();
    m.items.forEach(function (p, i) {
      var isHuman = p.kind === 'owner' || p.kind === 'guest';
      var live = isHuman ? p : (agentById(p.id) || p);
      list.append(h('li', {
        id: 'mention-opt-' + i, role: 'option', class: 'mention-item', 'aria-selected': String(i === m.sel),
        'data-handle': p.handle,
        onpointerdown: function (ev) { ev.preventDefault(); pickMention(i); },
        onmousemove: function () { if (m.sel !== i) { m.sel = i; renderMention(); } },
      },
      avatar(p, 'xs', { status: isHuman ? null : presenceDot(live) }),
      h('span', { class: 'mention-name', text: p.display_name }),
      h('span', { class: 'mention-handle', text: '@' + p.handle }),
      isHuman ? h('span', { class: 'pill mention-role-pill', text: p.kind === 'owner' ? 'Owner' : 'Guest' }) : loadBadges(live),
      !isHuman && p.id === g.leaderId ? h('span', { class: 'mention-tag', text: S.conv.kind === 'task' ? 'leader' : 'manager' }) : null));
    });
    ta.setAttribute('aria-controls', 'mention-list');
    ta.setAttribute('aria-activedescendant', 'mention-opt-' + m.sel);
    list.scrollTop = top;
    var opt = list.children[m.sel];
    if (opt && opt.offsetTop < list.scrollTop) list.scrollTop = opt.offsetTop - 4;
    else if (opt && opt.offsetTop + opt.offsetHeight > list.scrollTop + list.clientHeight) {
      list.scrollTop = opt.offsetTop + opt.offsetHeight - list.clientHeight + 4;
    }
    var n = m.items.length;
    var hasHumans = m.items.some(function (p) { return p.kind === 'owner' || p.kind === 'guest'; });
    var noun = hasHumans ? (n === 1 ? 'member' : 'members') : (n === 1 ? 'agent' : 'agents');
    var text = n + ' ' + noun + ' to mention, ' + m.items[m.sel].display_name + ' selected';
    if ($('mention-status').textContent !== text) $('mention-status').textContent = text;
  }

  function pickMention(i) {
    var p = S.mention.items[i];
    var ta = $('compose-body');
    var q = B.mentionQuery(ta.value, ta.selectionStart);
    if (TY.ime || !p || !q || !groupMentions(q.query).some(function (x) { return x.handle === p.handle; })) { closeMention(); return; }
    var r = B.applyMention(ta.value, q, p.handle);
    ta.value = r.text;
    ta.focus();
    ta.setSelectionRange(r.caret, r.caret);
    closeMention();
    saveDraft();
    autoGrow();
    renderImages();
    renderRoute();
  }

  function closeMention() {
    if (!S.mention.open && $('mention-list').hidden) return;
    S.mention = { open: false, items: [], sel: 0, q: null };
    renderMention();
  }

  function openAttachmentCitation(id, name, triggerEl) {
    var info = resolveAttachmentMeta(id, name);
    if (!info.available) {
      toast('Attachment is no longer available', 'bad');
      return;
    }
    if (info.isFile) {
      var chip = document.querySelector('.file-chip[data-attachment-id="' + Number(id) + '"]');
      if (chip) {
        chip.scrollIntoView({ block: 'center' });
        chip.classList.remove('is-jump-target');
        void chip.offsetWidth;
        chip.classList.add('is-jump-target');
        return;
      }
      var a = h('a', { href: passiveRead('/api/v1/attachments/' + Number(id)), download: info.filename || '' });
      a.click();
      return;
    }
    ensureImgPop().then(function (pop) {
      if (pop && pop.openCitation) pop.openCitation(id, attachmentUrl(id), info.filename || ('Attachment #' + id), triggerEl || null);
    }).catch(function () {});
  }

  function openAttachMenuFromChip(ev, chip) {
    var id = Number(chip.dataset.attId);
    if (!Number.isFinite(id) || id <= 0) return;
    var name = chip.dataset.attName || ('Attachment #' + id);
    var raw = chip.dataset.attRaw || '';
    var loaded = findLoadedAttachment(id);
    var image = loaded || { id: id, filename: name, kind: chip.dataset.attKind === 'file' ? 'file' : 'image' };
    openAttachMenu(ev, { image: image, name: name, raw: raw, anchorEl: chip });
  }

  function insertAttachmentRefIntoEditor(refText) {
    var compose = $('compose-body');
    var le = S.lastEditable;
    var useComment = !!(le && le !== compose && le.isConnected && le.offsetParent !== null && !le.disabled && !le.readOnly);
    var target = useComment ? le : compose;
    if (!target || target.disabled || target.readOnly) return;
    B.insertAtSelection(target, refText);
    if (target === compose) {
      autoGrow();
      saveDraft();
      renderImages();
    } else {
      target.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }

  function insertAttachmentRef(item) {
    if (!item || !item.image) return;
    insertAttachmentRefIntoEditor(item.raw || B.attachmentRef(item.image, item.name));
  }

  async function missingAttachment(id) {
    try { await api('GET', passiveRead('/api/v1/attachments/' + id + '?metadata=1'), undefined, {}, { timeoutMs: 10000 }); }
    catch (e) { return expiredAttachment(e); }
    return false;
  }

  root.LyraComposerExtras = {
    openUnreadMenu: openUnreadMenu,
    closeUnreadMenu: closeUnreadMenu,
    showUnreadNote: showUnreadNote,
    updateMention: updateMention,
    renderMention: renderMention,
    pickMention: pickMention,
    closeMention: closeMention,
    openAttachmentCitation: openAttachmentCitation,
    openAttachMenuFromChip: openAttachMenuFromChip,
    insertAttachmentRefIntoEditor: insertAttachmentRefIntoEditor,
    insertAttachmentRef: insertAttachmentRef,
    missingAttachment: missingAttachment,
  };
})(window);
