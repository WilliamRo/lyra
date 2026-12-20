// The native control owns the value, form submission and change handlers.
(() => {
  'use strict';
  const controls = new WeakMap();
  const coarse = matchMedia('(pointer: coarse)');
  const phone = matchMedia('(width < 640px)');
  let popup = null, focused = null, serial = 0;

  const keyOf = sel => sel.dataset.focus || sel.id || sel.getAttribute('aria-label');
  const enabled = opt => opt && !opt.disabled && !opt.closest('optgroup:disabled');
  const textOf = opt => opt ? opt.label : '';
  const node = (tag, cls) => Object.assign(document.createElement(tag), { className: cls });
  const triggerFor = el => el?.closest?.('.lyra-select')?.querySelector(':scope > select');
  function fieldName(sel) {
    return sel.getAttribute('aria-label') || [...(sel.labels || [])].map(label =>
      [...label.childNodes].filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent.trim()).join(' ')
    ).join(' ').trim() || sel.dataset.tip;
  }

  // Task #77 §4a: the value is a tooltip only while the visible label is truncated, so a fully shown "Crown" gets no
  // "Crown" tooltip. Measured again just before a tooltip could show (pointerover and focusin on the button itself).
  function syncTip(c) {
    const { button, label } = c;
    if (label.clientWidth && label.scrollWidth > label.clientWidth) button.dataset.tip = label.textContent;
    else delete button.dataset.tip;
  }

  function sync(c) {
    const { sel, button, label } = c;
    const text = textOf(sel.selectedOptions[0]);
    if (label.textContent !== text) label.textContent = text;
    syncTip(c);
    button.disabled = sel.matches(':disabled');
    button.setAttribute('aria-label', fieldName(sel) || text);
    for (const attr of ['aria-labelledby', 'aria-describedby', 'aria-invalid']) {
      if (sel.hasAttribute(attr)) button.setAttribute(attr, sel.getAttribute(attr));
      else button.removeAttribute(attr);
    }
  }
  function syncValue(c) {
    sync(c);
    if (popup?.c === c && popup.selected !== c.sel.selectedOptions[0]?.value) {
      popup.selected = c.sel.selectedOptions[0]?.value;
      populate(popup.activeValue);
    }
  }
  function inputMode(c) {
    if (coarse.matches) {
      c.sel.removeAttribute('aria-hidden');
      c.sel.tabIndex = c.tabIndex;
      c.button.tabIndex = -1;
      c.button.setAttribute('aria-hidden', 'true');
    } else {
      c.sel.setAttribute('aria-hidden', 'true');
      c.sel.tabIndex = -1;
      c.button.tabIndex = c.tabIndex;
      c.button.removeAttribute('aria-hidden');
    }
  }
  function enhanceSelect(sel, { size = sel.dataset.size || (sel.closest('.agent-details, .task-side, .pool-edit') ? 'compact' : 'base') } = {}) {
    if (controls.has(sel)) return controls.get(sel);
    if (!sel.parentNode || sel.multiple || sel.size > 1) return;
    const wrap = node('span', 'lyra-select'), button = node('button', 'select-trigger ctl-face');
    const label = node('span', 'select-label'), id = 'lyra-listbox-' + (++serial);
    wrap.dataset.size = size;
    button.type = 'button';
    button.setAttribute('role', 'combobox');
    button.setAttribute('aria-haspopup', 'listbox');
    button.setAttribute('aria-controls', id);
    button.setAttribute('aria-expanded', 'false');
    const c = { sel, button, label, id, tabIndex: sel.tabIndex };
    controls.set(sel, c);
    const hadFocus = document.activeElement === sel;
    sel.before(wrap);
    wrap.append(sel, button);
    button.append(label);
    sel.classList.add('sr-only');
    inputMode(c);
    sync(c);
    // Programmatic value/selectedIndex writes have no native event (e.g. form initialization).
    for (const prop of ['value', 'selectedIndex']) {
      const native = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, prop);
      Object.defineProperty(sel, prop, { configurable: true, get: native.get, set(value) {
        native.set.call(this, value);
        syncValue(c);
      } });
    }
    for (const type of ['change', 'input']) sel.addEventListener(type, () => syncValue(c));
    sel.addEventListener('focus', () => { if (!coarse.matches) button.focus({ preventScroll: true }); });
    sel.addEventListener('click', ev => {
      if (!coarse.matches) { ev.preventDefault(); button.focus(); if (!popup || popup.c !== c) open(c); }
    });
    for (const type of ['pointerover', 'focusin']) button.addEventListener(type, () => syncTip(c));
    button.addEventListener('click', () => {
      if (popup?.c === c) close(true);
      else open(c);
    });
    if (hadFocus) (coarse.matches ? sel : button).focus({ preventScroll: true });
    return c;
  }

  function close(restore) {
    if (!popup) return;
    const { c, menu, usePop } = popup;
    popup = null;
    c.button.setAttribute('aria-expanded', 'false');
    c.button.removeAttribute('aria-activedescendant');
    if (usePop && typeof menu.hidePopover === 'function') try { menu.hidePopover(); } catch (_e) {}
    menu.remove();
    if (restore && c.button.isConnected) c.button.focus({ preventScroll: true });
  }
  function rememberScroll() {
    // A roster refresh replaces the subtree and restores its scrollTop in the same frame.
    // Ignore the resulting scroll notification if the offset is already the one we positioned against.
    popup.scroll = new Map();
    for (let el = popup.c.button.parentElement; el; el = el.parentElement)
      popup.scroll.set(el, [el.scrollLeft, el.scrollTop]);
    popup.scroll.set(document, [window.scrollX, window.scrollY]);
  }
  function position() {
    if (!popup) return;
    const { c, menu } = popup, box = c.button.getBoundingClientRect();
    if (!box.width || !box.height) { close(false); return; }
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    const width = Math.min(Math.max(box.width, 180), 360, vw - 16);
    menu.style.width = width + 'px';
    menu.style.maxHeight = Math.min(320, vh / 2) + 'px';
    const height = menu.getBoundingClientRect().height;
    const below = vh - box.bottom - 12, above = box.top - 12;
    const flip = height > below && above > below;
    menu.style.maxHeight = Math.max(0, Math.min(320, vh / 2, flip ? above : below)) + 'px';
    const top = flip ? box.top - 4 - menu.getBoundingClientRect().height : box.bottom + 4;
    menu.style.left = Math.max(8, Math.min(box.left, vw - width - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(top, vh - menu.offsetHeight - 8)) + 'px';
    rememberScroll();
  }
  function highlight(index) {
    const { menu, c, rows } = popup;
    rows[popup.index]?.classList.remove('active');
    popup.index = index;
    const row = rows[index];
    popup.activeValue = c.sel.options[index]?.value;
    if (!row) {
      menu.removeAttribute('aria-activedescendant');
      c.button.removeAttribute('aria-activedescendant');
      return;
    }
    row.classList.add('active');
    for (const el of [menu, c.button]) el.setAttribute('aria-activedescendant', row.id);
    const r = row.getBoundingClientRect(), m = menu.getBoundingClientRect();
    if (r.top < m.top + 2) menu.scrollTop += r.top - m.top - 2;
    else if (r.bottom > m.bottom - 2) menu.scrollTop += r.bottom - m.bottom + 2;
  }
  function populate(keep) {
    const { menu, c } = popup;
    const opts = [...c.sel.options], rows = [], fragment = document.createDocumentFragment();
    let group = null, container = fragment;
    for (const opt of opts) {
      const parent = opt.closest('optgroup');
      if (parent !== group) {
        group = parent;
        container = fragment;
        if (group) {
          container = node('div', 'select-group');
          container.setAttribute('role', 'group');
          container.setAttribute('aria-label', group.label);
          const header = node('div', 'select-group-label');
          header.textContent = group.label;
          header.setAttribute('aria-hidden', 'true');
          container.append(header);
          fragment.append(container);
        }
      }
      const row = node('div', 'select-option');
      row.id = c.id + '-' + opt.index;
      row.dataset.index = opt.index;
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(opt.selected));
      row.setAttribute('aria-disabled', String(!enabled(opt)));
      row.textContent = textOf(opt);
      container.append(row);
      rows.push(row);
    }
    menu.replaceChildren(fragment);
    menu.id = c.id;
    menu.setAttribute('aria-label', fieldName(c.sel));
    c.button.setAttribute('aria-expanded', 'true');
    popup.rows = rows;
    const kept = opts.findIndex(opt => opt.value === keep && enabled(opt));
    position();
    if (popup) highlight(kept >= 0 ? kept : enabled(opts[c.sel.selectedIndex]) ? c.sel.selectedIndex : opts.findIndex(enabled));
  }
  function commit(index) {
    const { c } = popup;
    if (!enabled(c.sel.options[index])) return;
    const changed = c.sel.selectedIndex !== index;
    close(true);
    if (changed) {
      c.sel.selectedIndex = index;
      c.sel.dispatchEvent(new Event('change', { bubbles: true }));
    }
    // Every commit, the current value too, so a form can move on from its picker without Tab (Task #77 §4a, §5).
    c.sel.dispatchEvent(new CustomEvent('lyra-select-commit', { bubbles: true }));
  }
  function open(c) {
    if (coarse.matches || c.sel.matches(':disabled')) return;
    close(false);
    sync(c);
    const menu = node('div', 'ctx-menu select-menu');
    menu.setAttribute('role', 'listbox');
    menu.tabIndex = -1;
    const dlg = c.sel.closest('dialog');
    const usePop = !!(dlg && typeof menu.showPopover === 'function');
    if (usePop) menu.popover = 'manual';
    (dlg || document.body).append(menu);
    popup = { c, menu, usePop, key: keyOf(c.sel), selected: c.sel.selectedOptions[0]?.value,
      index: -1, rows: [], prefix: '', typed: 0 };
    if (usePop) try { menu.showPopover(); } catch (_e) {}
    menu.addEventListener('mousedown', ev => ev.preventDefault());
    menu.addEventListener('click', ev => {
      const row = ev.target.closest('[role=option]');
      if (row && popup?.menu === menu) commit(Number(row.dataset.index));
    });
    populate();
    if (popup) menu.focus({ preventScroll: true });
  }

  window.addEventListener('keydown', ev => {
    if (coarse.matches || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
    if (!popup) {
      if (ev.altKey) {
        if (ev.key !== 'ArrowDown' || ev.shiftKey || !ev.target.matches?.('.select-trigger')) return;
      } else {
        const sheetNav = ev.target.closest?.('dialog.form-sheet')
          || (phone.matches && ev.target.closest?.('#members-drawer'));
        const keys = sheetNav ? ['Enter', ' '] : ['Enter', ' ', 'ArrowDown', 'ArrowUp'];
        if (ev.shiftKey || !keys.includes(ev.key) || !ev.target.matches?.('.select-trigger')) return;
      }
      ev.preventDefault(); ev.stopPropagation();
      open(controls.get(triggerFor(ev.target)));
      return;
    }
    if (ev.altKey) return;
    const { c, index } = popup;
    const opts = [...c.sel.options], indexes = opts.map((_, i) => i).filter(i => enabled(opts[i]));
    const at = indexes.indexOf(index);
    if (ev.key === 'Escape' || ev.key === 'Tab') close(true);
    else if (ev.key === 'Enter' || ev.key === ' ') commit(index);
    else if (ev.key === 'Home') highlight(indexes[0] ?? -1);
    else if (ev.key === 'End') highlight(indexes.at(-1) ?? -1);
    else if (ev.key === 'ArrowDown') highlight(indexes[Math.min(at + 1, indexes.length - 1)] ?? -1);
    else if (ev.key === 'ArrowUp') highlight(indexes[Math.max(at - 1, 0)] ?? -1);
    else if (ev.key.length === 1) {
      const now = performance.now();
      popup.prefix = (now - popup.typed <= 500 ? popup.prefix : '') + ev.key.toLowerCase();
      popup.typed = now;
      const match = indexes.slice(at + 1).concat(indexes.slice(0, at + 1))
        .find(i => textOf(opts[i]).toLowerCase().startsWith(popup.prefix));
      if (match !== undefined) highlight(match);
    } else return;
    ev.preventDefault(); ev.stopPropagation();
  }, true);
  document.addEventListener('pointerdown', ev => {
    if (popup && !popup.menu.contains(ev.target) && !popup.c.button.contains(ev.target)) close(false);
  }, true);
  document.addEventListener('scroll', ev => {
    if (!popup || popup.menu.contains(ev.target)) return;
    const last = popup.scroll?.get(ev.target);
    const current = ev.target === document ? [window.scrollX, window.scrollY] : [ev.target.scrollLeft, ev.target.scrollTop];
    if (!last || current[0] !== last[0] || current[1] !== last[1]) close(false);
  }, true);
  window.addEventListener('resize', position);
  window.addEventListener('lyra:zoom-change', () => close(false));
  document.addEventListener('lyra-select-dismiss', ev => {
    if (focused?.sel === ev.target) focused = null;
    if (popup?.c.sel === ev.target) close(false);
  });
  document.addEventListener('close', ev => { if (popup && ev.target.contains(popup.menu)) close(false); }, true);
  document.addEventListener('submit', ev => { if (popup && ev.target.contains(popup.c.sel)) close(false); }, true);
  document.addEventListener('focusin', ev => {
    if (popup?.menu.contains(ev.target)) return;
    const sel = triggerFor(ev.target);
    focused = sel ? { sel, key: keyOf(sel) } : null;
  });
  document.addEventListener('reset', ev => queueMicrotask(() => {
    ev.target.querySelectorAll('select').forEach(sel => { if (controls.has(sel)) syncValue(controls.get(sel)); });
  }));
  coarse.addEventListener('change', () => {
    close(false);
    document.querySelectorAll('select').forEach(sel => { if (controls.has(sel)) inputMode(controls.get(sel)); });
  });

  function collect(root, into) {
    if (root.nodeType !== Node.ELEMENT_NODE) return;
    if (root.matches('select')) into.add(root);
    else root.querySelectorAll('select').forEach(s => into.add(s));
  }
  function replacement(key) {
    return key && [...document.querySelectorAll('select')].find(sel => keyOf(sel) === key);
  }
  new MutationObserver(records => {
    const changed = new Set();
    for (const rec of records) {
      const sel = rec.target.parentElement?.closest('select') || rec.target.closest?.('select');
      if (sel) changed.add(sel);
      if (rec.type === 'childList') rec.addedNodes.forEach(el => collect(el, changed));
      else if (rec.target.matches?.('fieldset')) collect(rec.target, changed);
    }
    for (const sel of changed) {
      if (!sel.isConnected) continue;
      if (!controls.has(sel)) enhanceSelect(sel);
      else sync(controls.get(sel));
    }
    if (popup && (!popup.c.sel.isConnected || changed.has(popup.c.sel))) {
      const p = popup, sel = p.c.sel.isConnected ? p.c.sel : replacement(p.key);
      if (!sel || sel.matches(':disabled') || !controls.has(sel)) { close(false); return; }
      const c = controls.get(sel);
      if (c !== p.c) {
        p.c.button.setAttribute('aria-expanded', 'false');
        p.c = c;
        const portal = sel.closest('dialog') || document.body;
        if (p.menu.parentNode !== portal) portal.append(p.menu);
      }
      if (p.selected !== undefined && ![...sel.options].some(o => o.value === p.selected)) {
        close(true);
        document.dispatchEvent(new Event('lyra-select-option-removed'));
      } else {
        p.selected = sel.selectedOptions[0]?.value;
        populate(p.activeValue);
        if (popup) p.menu.focus({ preventScroll: true });
      }
    } else if (!popup && focused && !focused.sel.isConnected && document.activeElement === document.body) {
      const sel = replacement(focused.key);
      focused = null;
      if (sel && controls.has(sel) && !sel.matches(':disabled'))
        (coarse.matches ? sel : controls.get(sel).button).focus({ preventScroll: true });
    }
  }).observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true,
    attributeFilter: ['disabled', 'selected', 'label', 'value', 'aria-label', 'aria-labelledby', 'aria-describedby', 'aria-invalid'] });
  document.querySelectorAll('select').forEach(sel => enhanceSelect(sel));
})();
