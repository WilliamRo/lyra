'use strict';

const hashChips = (() => {
  const revealed = new Set();
  const files = new WeakMap();
  const menu = document.getElementById('hash-menu');
  const thread = document.getElementById('messages');
  const copyItem = menu.querySelector('[data-act="copy"]');
  const revealItem = menu.querySelector('[data-act="reveal"]');
  let anchor = null, press = null, suppressClick = false;
  let scrollAtOpen = 0;

  function chip(mid, index, value) {
    const key = mid == null ? '' : [mid, index, value].join(':');
    return h('button', { type: 'button', class: 'md-hash', 'data-hash-key': key,
      'aria-label': 'Hash ' + value.slice(0, 8) + ', ' + value.length + ' characters',
      'aria-expanded': String(revealed.has(key)),
      'data-tip': 'Hash (' + value.length + ' characters)\n' + value, 'data-tip-full': true
    }, h('span', { text: value }));
  }

  function fileChip(mid, index, info) {
    if (typeof isGuest === 'function' && isGuest()) return null;
    const key = mid == null ? '' : ['f', mid, index, info.full].join(':');
    const expanded = revealed.has(key);
    const btn = h('button', { type: 'button', class: 'md-hash md-file', 'data-hash-key': key,
      'aria-label': 'File ' + info.short, 'aria-expanded': String(expanded),
      'data-tip': 'File path\n' + info.full, 'data-tip-full': true
    }, h('span', { text: expanded ? info.full : info.short }));
    files.set(btn, info);
    return btn;
  }

  function toggle(button) {
    const show = button.getAttribute('aria-expanded') !== 'true';
    button.setAttribute('aria-expanded', String(show));
    const f = files.get(button);
    if (f && button.firstChild) button.firstChild.textContent = show ? f.full : f.short;
    const key = button.dataset.hashKey;
    if (key) {
      if (show) revealed.add(key); else revealed.delete(key);
    }
  }

  function close(restoreFocus = false) {
    const prior = anchor;
    anchor = null;
    menu.hidden = true;
    menu.querySelector('code').textContent = '';
    if (restoreFocus && prior?.isConnected) prior.focus({ preventScroll: true });
  }

  function syncMenu() {
    if (!anchor || anchor.isConnected) return;
    const key = anchor.dataset.hashKey;
    anchor = key ? thread.querySelector('.md-hash[data-hash-key="' + CSS.escape(key) + '"]') : null;
    if (!anchor) close();
  }

  function open(button, x, y) {
    if (!button.isConnected) return;
    closeMsgMenu(false);
    anchor = button;
    const f = files.get(button);
    const value = f ? f.path : button.textContent;
    menu.setAttribute('aria-label', f ? 'File path actions' : 'Hash actions');
    menu.querySelector('.hash-menu-header span').textContent = f ? 'File path' : 'Hash (' + value.length + ' characters)';
    menu.querySelector('code').textContent = value;
    const expanded = button.getAttribute('aria-expanded') === 'true';
    const copyLabel = copyItem.querySelector('.ctx-label') || copyItem;
    copyLabel.textContent = f ? 'Copy path' : 'Copy full hash';
    const revealLabel = revealItem.querySelector('.ctx-label') || revealItem;
    revealLabel.textContent = (expanded ? 'Hide' : 'Show') + ' full ' + (f ? 'path' : 'hash');
    const revealPath = revealItem.querySelector('.ctx-ico svg path');
    if (revealPath && typeof ICONS !== 'undefined') revealPath.setAttribute('d', expanded ? ICONS.eyeOff : ICONS.eye);
    menu.hidden = false;
    menu.style.left = Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8)) + 'px';
    scrollAtOpen = thread.scrollTop;
    copyItem.focus({ preventScroll: true });
  }

  copyItem.addEventListener('click', async () => {
    if (!anchor) return;
    const f = files.get(anchor);
    const value = f ? f.path : anchor.textContent;
    close(true);
    const ok = await copyText(value);
    toast(ok ? 'Copied ' + (f ? 'path' : 'full hash') : 'Could not copy ' + (f ? 'path' : 'hash'), ok ? 'ok' : 'bad');
  });
  revealItem.addEventListener('click', () => {
    if (anchor) toggle(anchor);
    close(true);
  });
  menu.addEventListener('focusout', ev => {
    if (anchor && !menu.contains(ev.relatedTarget)) close();
  });
  menu.addEventListener('keydown', ev => {
    if (ev.key === 'Escape') close(true);
    else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      (document.activeElement === copyItem ? revealItem : copyItem).focus();
    } else return;
    ev.preventDefault();
    ev.stopPropagation();
  });
  // Capture before the message row handles its own keyboard and pointer menus.
  thread.addEventListener('contextmenu', ev => {
    const button = ev.target.closest('.md-hash');
    if (!button || !window.getSelection().isCollapsed) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (press) { cancelPress(); suppressClick = true; }
    open(button, ev.clientX, ev.clientY);
  }, true);
  thread.addEventListener('keydown', ev => {
    const button = ev.target.closest('.md-hash');
    if (!button || !(ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10'))) return;
    ev.preventDefault();
    ev.stopPropagation();
    const r = button.getBoundingClientRect();
    open(button, r.left, r.bottom);
  }, true);
  thread.addEventListener('click', ev => {
    const button = ev.target.closest('.md-hash');
    if (!button || !window.getSelection().isCollapsed) return;
    ev.stopPropagation();
    toggle(button);
  });

  function cancelPress() {
    if (press) clearTimeout(press.timer);
    press = null;
  }
  document.addEventListener('pointerdown', ev => {
    cancelPress();
    suppressClick = false;
    if (menu.contains(ev.target)) return;
    if (anchor) close();
    const button = ev.target.closest('.md-hash');
    if (!button || ev.pointerType !== 'touch' || !ev.isPrimary || !window.getSelection().isCollapsed) return;
    const x = ev.clientX, y = ev.clientY;
    press = { x, y, timer: setTimeout(() => {
      press = null;
      if (!window.getSelection().isCollapsed) return;
      suppressClick = true;
      open(button, x, y);
    }, 550) };
  });
  document.addEventListener('pointermove', ev => {
    if (press && Math.hypot(ev.clientX - press.x, ev.clientY - press.y) > 8) cancelPress();
  });
  for (const type of ['pointerup', 'pointercancel', 'scroll']) document.addEventListener(type, cancelPress, true);
  // Releasing a held touch can synthesize a mousedown under the finger and blur the open menu.
  document.addEventListener('mousedown', ev => {
    if (suppressClick && anchor) ev.preventDefault();
  }, true);
  document.addEventListener('click', ev => {
    if (!suppressClick || ev.detail === 0) return;
    suppressClick = false;
    ev.preventDefault();
    ev.stopImmediatePropagation();
  }, true);
  thread.addEventListener('scroll', () => { if (anchor && scrollAtOpen !== thread.scrollTop) close(); }, { passive: true });
  window.addEventListener('resize', () => { if (anchor) close(); });
  return { chip, fileChip, syncMenu, reset() { revealed.clear(); cancelPress(); close(); } };
})();
