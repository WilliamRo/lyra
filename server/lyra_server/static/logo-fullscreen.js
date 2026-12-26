// Task #509: lazy brand double-click fullscreen controller (Escape double-tap keyboard lock & hints).
(function (root) {
  'use strict';

  var bound = false;
  var brandEl = null;
  var mouse = null;
  var standard = false;
  var lockAttempt = null;
  var locked = false;
  var deadline = 0;
  var hint = null;
  var timer = 0;
  var layerEscapes = new WeakSet();

  function available() {
    return !!(mouse && mouse.matches &&
      (standard ? document.fullscreenEnabled : document.webkitFullscreenEnabled) !== false);
  }

  function active() {
    return standard ? document.fullscreenElement : document.webkitFullscreenElement;
  }

  function clearExitHint() {
    clearTimeout(timer);
    if (hint) hint.remove();
    hint = null;
    deadline = 0;
  }

  function updateHint() {
    if (!brandEl) return;
    if (available()) {
      brandEl.dataset.tip = !active() ? 'Double-click for full screen'
        : locked ? 'Exit full screen (or press Esc twice)' : 'Exit full screen';
    } else {
      delete brandEl.dataset.tip;
    }
  }

  function fullscreenChanged() {
    if (active() !== document.documentElement) {
      if (lockAttempt && lockAttempt.keyboard && lockAttempt.keyboard.unlock) lockAttempt.keyboard.unlock();
      lockAttempt = null;
      locked = false;
      clearExitHint();
    }
    updateHint();
  }

  function ensureBound(brand) {
    if (bound) return;
    bound = true;
    brandEl = brand;
    var docEl = document.documentElement;
    mouse = matchMedia('(hover: hover) and (pointer: fine)');
    standard = typeof docEl.requestFullscreen === 'function' && typeof document.exitFullscreen === 'function';

    // Native dialogs close after keydown. Menus and tooltips can close during dispatch.
    // Remember which press belonged to a layer before its own Escape handler runs.
    window.addEventListener('keydown', function (event) {
      if (!locked || event.key !== 'Escape') return;
      var layers = '[role="menu"], [role="listbox"], [role="tooltip"], [role="dialog"], [popover]';
      if (anyDialogOpen() || Array.prototype.some.call(document.querySelectorAll(layers), function (el) { return el.getClientRects().length; })) {
        layerEscapes.add(event);
        clearExitHint();
      }
    }, true);

    window.addEventListener('keydown', function (event) {
      if (!locked || active() !== docEl || event.key !== 'Escape' || layerEscapes.has(event) ||
          event.defaultPrevented || event.repeat || event.isComposing ||
          event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return;
      event.preventDefault();
      var time = performance.now();
      if (hint && time < deadline) {
        clearExitHint();
        document.exitFullscreen().catch(updateHint);
      } else {
        clearExitHint();
        deadline = time + 600;
        hint = toast('Press Esc again to exit full screen');
        timer = setTimeout(clearExitHint, 600);
      }
    });

    mouse.addEventListener('change', updateHint);
    document.addEventListener(standard ? 'fullscreenchange' : 'webkitfullscreenchange', fullscreenChanged);
  }

  async function afterToggle(brand, pendingPromise) {
    ensureBound(brand);
    try {
      if (pendingPromise && typeof pendingPromise.then === 'function') await pendingPromise;
      var docEl = document.documentElement;
      if (standard && active() === docEl && navigator.keyboard && typeof navigator.keyboard.lock === 'function') {
        var attempt = { keyboard: navigator.keyboard };
        lockAttempt = attempt;
        await attempt.keyboard.lock(['Escape']);
        if (lockAttempt === attempt && active() === docEl) locked = true;
        else if (!lockAttempt && attempt.keyboard.unlock) attempt.keyboard.unlock();
      }
    } catch (_e) {
      // A browser can grant full screen but decline the optional keyboard lock.
    }
    updateHint();
  }

  root.LyraLogoFullscreen = { afterToggle: afterToggle, updateHint: updateHint };
})(window);
