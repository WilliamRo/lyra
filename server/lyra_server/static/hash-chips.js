// Task #509: lazy context menu & touch long-press controller for hash/file chips.
// Cold app.js owns the tiny chip/fileChip/toggle facade; this bundle loads on first menu gesture or idle.
(function (root) {
  'use strict';

  var inited = false;
  var shared = null;
  var menu = null;
  var thread = null;
  var copyItem = null;
  var revealItem = null;
  var anchor = null;
  var suppressClick = false;
  var scrollAtOpen = 0;

  function close(restoreFocus) {
    var prior = anchor;
    anchor = null;
    if (menu) {
      menu.hidden = true;
      var codeEl = menu.querySelector('code');
      if (codeEl) codeEl.textContent = '';
    }
    if (restoreFocus && prior && prior.isConnected) prior.focus({ preventScroll: true });
  }

  function syncMenu() {
    if (!anchor || anchor.isConnected || !thread) return;
    var key = anchor.dataset.hashKey;
    anchor = key ? thread.querySelector('.md-hash[data-hash-key="' + CSS.escape(key) + '"]') : null;
    if (!anchor) close(false);
  }

  function open(button, x, y, fromTouch) {
    if (!shared || !menu || !thread || !button || !button.isConnected) return;
    if (fromTouch) suppressClick = true;
    closeMsgMenu(false);
    anchor = button;
    var f = shared.files.get(button);
    var value = f ? f.path : button.textContent;
    menu.setAttribute('aria-label', f ? 'File path actions' : 'Hash actions');
    menu.querySelector('.hash-menu-header span').textContent = f ? 'File path' : 'Hash (' + value.length + ' characters)';
    menu.querySelector('code').textContent = value;
    var expanded = button.getAttribute('aria-expanded') === 'true';
    var copyLabel = copyItem.querySelector('.ctx-label') || copyItem;
    copyLabel.textContent = f ? 'Copy path' : 'Copy full hash';
    var revealLabel = revealItem.querySelector('.ctx-label') || revealItem;
    revealLabel.textContent = (expanded ? 'Hide' : 'Show') + ' full ' + (f ? 'path' : 'hash');
    var revealPath = revealItem.querySelector('.ctx-ico svg path');
    if (revealPath && typeof ICONS !== 'undefined') revealPath.setAttribute('d', expanded ? ICONS.eyeOff : ICONS.eye);
    menu.hidden = false;
    menu.style.left = Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8)) + 'px';
    scrollAtOpen = thread.scrollTop;
    copyItem.focus({ preventScroll: true });
  }

  function init(ctx) {
    shared = ctx;
    if (inited) return root.LyraHashChips;
    inited = true;
    menu = document.getElementById('hash-menu');
    thread = document.getElementById('messages');
    copyItem = menu.querySelector('[data-act="copy"]');
    revealItem = menu.querySelector('[data-act="reveal"]');

    copyItem.addEventListener('click', async function () {
      if (!anchor) return;
      var f = shared.files.get(anchor);
      var value = f ? f.path : anchor.textContent;
      close(true);
      var ok = await copyText(value);
      toast(ok ? 'Copied ' + (f ? 'path' : 'full hash') : 'Could not copy ' + (f ? 'path' : 'hash'), ok ? 'ok' : 'bad');
    });
    revealItem.addEventListener('click', function () {
      if (anchor) shared.toggle(anchor);
      close(true);
    });
    menu.addEventListener('focusout', function (ev) {
      if (anchor && !menu.contains(ev.relatedTarget)) close(false);
    });
    menu.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') close(true);
      else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        (document.activeElement === copyItem ? revealItem : copyItem).focus();
      } else return;
      ev.preventDefault();
      ev.stopPropagation();
    });
    document.addEventListener('pointerdown', function (ev) {
      suppressClick = false;
      if (menu.contains(ev.target)) return;
      if (anchor) close(false);
    });
    // Releasing a held touch can synthesize a mousedown under the finger and blur the open menu.
    document.addEventListener('mousedown', function (ev) {
      if (suppressClick && anchor) ev.preventDefault();
    }, true);
    document.addEventListener('click', function (ev) {
      if (!suppressClick || ev.detail === 0) return;
      suppressClick = false;
      ev.preventDefault();
      ev.stopImmediatePropagation();
    }, true);
    thread.addEventListener('scroll', function () {
      if (anchor && scrollAtOpen !== thread.scrollTop) close(false);
    }, { passive: true });
    window.addEventListener('resize', function () { if (anchor) close(false); });
    return root.LyraHashChips;
  }

  root.LyraHashChips = {
    init: init,
    open: open,
    close: close,
    syncMenu: syncMenu,
    reset: function () { suppressClick = false; close(false); },
  };
})(window);
