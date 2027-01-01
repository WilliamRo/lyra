// Lyra agent-menu.js: the agent context menu (Memory & diary, Edit name & avatar, Work and queue, Message, Message in
// new tab). Lazy since Task #264 Batch 0: app.js keeps openAgentMenu() as a stub that suppresses the browser's menu,
// captures the opening event's point and target, and calls open() once this file has loaded, unless a newer open or
// any close happened meanwhile. closeAgentMenu(), the menu's keyboard handling and its dismissal stay in app.js.
(function (root) {
  'use strict';

  // at: { type, clientX, clientY, rect } from the opening event; anchor: the element the menu belongs to, if any.
  function open(at, a, anchor) {
    const fromKeys = at.type === 'keydown' || !at.clientX;
    const menu = clear($('agent-menu'));
    // From inside a read-only dialog (Task history, the quick switcher) the menu joins that dialog's top layer, and
    // either action closes the dialog first. Form dialogs never get here (see the contextmenu handler in app.js).
    const host = anchor && anchor.closest('dialog[open]');
    if (host) { host.append(menu); host.addEventListener('close', () => closeAgentMenu(false), { once: true }); }
    const leave = () => { closeAgentMenu(false); if (host && host.open) host.close(); };
    const inSameDm = !host && currentTab() === 'chats' && (mqWide.matches || S.view.mobileChatView === 'thread') &&
      S.conv?.kind === 'owner_agent' && (
        S.conv.pendingTo?.id === a.id || (S.conv.members || []).some((m) => m.id === a.id)
      );
    const items = [
      h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'agent-memory',
        onclick: () => { const trigger = S.agentMenu?.back; leave(); openAgentMemoryDrawer(a.id, { trigger }); } },
      ctxIcon('txt'), h('span', { class: 'ctx-label', text: 'Memory & diary…' })),
      h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'edit-avatar',
        onclick: () => { leave(); openAvatarDialog(a); } },
      ctxIcon('edit'), h('span', { class: 'ctx-label', text: 'Edit name & avatar…' })),
    ];
    const mcp = onDemand(agentById(a.id)?.presence || a.presence);
    items.unshift(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'work-inspector',
      onclick: () => { const trigger = S.agentMenu?.back; leave(); openWorkInspector(a.id, trigger); } },
    ctxIcon('activity'), h('span', { class: 'ctx-label', text: mcp ? 'Pending queue…' : 'Work and queue…' })));
    if (!inSameDm) {
      items.push(
        h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'message',
          onclick: () => { leave(); openWith(a); } },
        ctxIcon('chat'), h('span', { class: 'ctx-label', text: `Message ${a.display_name}` })));
      if (canUseChatTabs()) {
        items.push(
          h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'message-new-tab',
            onclick: () => { leave(); openAgentInNewTab(a); } },
          ctxIcon('newTab'), h('span', { class: 'ctx-label', text: `Message ${a.display_name} in new tab` })));
      }
    }
    menu.append(...items);
    // Escape returns focus to what opened the menu: its nearest focusable (a message row, a project card), else its
    // header region (a chat or project header, focusable by script only). The agent's card is the last fallback.
    let back = anchor?.closest('.drawer-row')?.querySelector('.lead-radio') ||
      anchor?.closest('button, a[href], input, select, textarea, [tabindex]');
    // The group pill now wraps the avatars. Escape from an avatar's menu still returns to the
    // stable chat header when a live update has already rebuilt its children.
    if (back?.matches('#conv-header [aria-controls="members-drawer"]')) back = null;
    if (anchor && !back) {
      back = anchor.closest('#conv-header, .proj-head, dialog');
      if (back && !back.hasAttribute('tabindex')) back.setAttribute('tabindex', '-1');
    }
    S.agentMenu = { agent: a, back: back || null };
    menu.hidden = false;
    const x = fromKeys ? at.rect.left + 24 : at.clientX;
    const y = fromKeys ? at.rect.top + 24 : at.clientY;
    const left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8));
    const top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8));
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
    // Inside a dialog, position: fixed may resolve against the dialog box: correct by what actually landed.
    const got = menu.getBoundingClientRect();
    if (Math.abs(got.left - left) > 0.5 || Math.abs(got.top - top) > 0.5) {
      menu.style.left = (2 * left - got.left) + 'px';
      menu.style.top = (2 * top - got.top) + 'px';
    }
    menu.querySelector('[role="menuitem"]').focus();
  }

  root.LyraAgentMenu = { open: open };
})(typeof window !== 'undefined' ? window : globalThis);
