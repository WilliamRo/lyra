/* Shared per-conversation pinned bar & popover (desktop) / bottom sheet (phone). */
(function (root, factory) {
  var api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.LyraPins = api;
}(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var CAP_LIMIT = 20;
  var CAP_TOOLTIP = '20 messages are pinned here. Unpin one first.';
  var PAGE_SIZE = 10;

  function sortPins(list) {
    return (Array.isArray(list) ? list : []).slice().sort(function (a, b) {
      var ta = Number(a && a.pinned_at) || 0;
      var tb = Number(b && b.pinned_at) || 0;
      if (tb !== ta) return tb - ta;
      var ma = Number(a && a.message_id) || 0;
      var mb = Number(b && b.message_id) || 0;
      return mb - ma;
    });
  }

  function defaultPlainExcerpt(text) {
    return String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
  }

  function defaultPaginate(list, page, size) {
    var items = Array.isArray(list) ? list : [];
    var per = Math.max(1, Number(size) || PAGE_SIZE);
    var pages = Math.max(1, Math.ceil(items.length / per));
    var p = Math.min(Math.max(1, Number(page) || 1), pages);
    var start = (p - 1) * per;
    return { items: items.slice(start, start + per), page: p, pages: pages, total: items.length };
  }

  function defaultPinSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size || 14));
    svg.setAttribute('height', String(size || 14));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M9 4h6l-1 5 3 3H7l3-3-1-5zM12 15v5');
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '2');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    return svg;
  }

  function defaultChevronSvg(doc, cls) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '14');
    svg.setAttribute('height', '14');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    if (cls) svg.setAttribute('class', cls);
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M6 9l6 6 6-6');
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '2');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    return svg;
  }

  function defaultCloseSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size || 15));
    svg.setAttribute('height', String(size || 15));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M5 5l14 14M19 5L5 19');
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '2');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    return svg;
  }

  function defaultFloatSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('width', String(size || 13));
    svg.setAttribute('height', String(size || 13));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    ['M9.5 2.5h4v4M13.25 2.75 7.5 8.5', 'M7.25 2.75H4a1.5 1.5 0 0 0-1.5 1.5v7.5A1.5 1.5 0 0 0 4 13.25h7.5a1.5 1.5 0 0 0 1.5-1.5V8.75'].forEach(function (d) {
      var p = doc.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', d);
      p.setAttribute('fill', 'none');
      p.setAttribute('stroke', 'currentColor');
      p.setAttribute('stroke-width', '1.5');
      p.setAttribute('stroke-linecap', 'round');
      p.setAttribute('stroke-linejoin', 'round');
      svg.appendChild(p);
    });
    return svg;
  }

  function pinWidget(pin) {
    var msg = pin && pin.message;
    if (!msg || !msg.widget || typeof msg.widget !== 'object') return null;
    if (msg.message_kind && msg.message_kind !== 'widget') return null;
    return msg.widget;
  }

  function pinWidgetLabel(w) {
    if (!w) return '';
    return String(w.display_name || w.custom_name || w.title || '').replace(/\s+/g, ' ').trim();
  }

  function pinWidgetEnded(w) {
    return !!(w && w.mode === 'live' && w.ended);
  }

  function pinWidgetFloatable(w) {
    if (!w) return false;
    if (typeof w.floatable === 'boolean') return w.floatable;
    return !pinWidgetEnded(w);
  }

  function el(doc, tag, cls, text) {
    var node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function create(opts) {
    var o = opts || {};
    var doc = o.document || (typeof document !== 'undefined' ? document : null);
    var bar = o.bar || (doc && doc.getElementById('pinned-bar'));
    var popover = o.popover || (doc && doc.getElementById('pinned-popover'));
    var backdrop = o.backdrop || (doc && doc.getElementById('pinned-backdrop'));
    var B = o.board || root.LyraBoard || null;
    var pins = [];
    var byId = new Map();
    var limit = CAP_LIMIT;
    var canPin = false;
    var open = false;
    var page = 1;
    var destroyed = false;
    // Every listener this bar adds (some on shared nodes: the popover, the backdrop, document, window) is undone by
    // destroy(), so a bar that goes away (a joined org's chat closing) leaves nothing behind (Task #352).
    var undo = [];
    function on(target, type, fn) {
      target.addEventListener(type, fn);
      undo.push(function () { target.removeEventListener(type, fn); });
    }

    function getPlainExcerpt(pin) {
      var w = pinWidget(pin);
      var wLabel = pinWidgetLabel(w);
      if (wLabel) return wLabel;
      var raw = pin && pin.message ? pin.message.excerpt : '';
      var fn = o.plainExcerpt || (B && B.plainExcerpt) || defaultPlainExcerpt;
      return fn(raw) || (pin ? ('Message #' + pin.message_id) : '');
    }

    function getIcon(name, size) {
      if (typeof o.icon === 'function') return o.icon(name, size);
      if (name === 'pin') return defaultPinSvg(doc, size);
      if (name === 'close') return defaultCloseSvg(doc, size);
      return defaultChevronSvg(doc);
    }

    function getShortTime(ts) {
      if (!ts) return '';
      if (typeof o.shortTime === 'function') return o.shortTime(ts);
      if (B && typeof B.shortTime === 'function') return B.shortTime(ts);
      return '';
    }

    function getFullTime(ts) {
      if (!ts) return '';
      if (typeof o.fullTime === 'function') return o.fullTime(ts);
      return '';
    }

    function isPhoneViewport() {
      if (typeof o.isPhone === 'function') return !!o.isPhone();
      if (root && typeof root.matchMedia === 'function') {
        return root.matchMedia('(max-width: 640px)').matches;
      }
      return false;
    }

    function pageSize() {
      return Number(o.pageSize) || (B && B.LIST_PAGE_SIZE) || PAGE_SIZE;
    }

    function paginate(list, p) {
      var per = pageSize();
      if (typeof o.paginate === 'function') return o.paginate(list, p, per);
      if (B && typeof B.paginate === 'function') return B.paginate(list, p, per);
      return defaultPaginate(list, p, per);
    }

    function updateExpanded() {
      if (!bar) return;
      var btn = bar.querySelector('.pinned-bar-count');
      if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    }

    function positionPopover() {
      if (!open || !popover) return;
      var phone = isPhoneViewport();
      if (backdrop) backdrop.hidden = !phone;
      if (phone) {
        popover.classList.add('is-sheet');
        popover.style.removeProperty('left');
        popover.style.removeProperty('top');
        return;
      }
      popover.classList.remove('is-sheet');
      var anchor = (bar && (bar.querySelector('.pinned-bar-count') || bar)) || null;
      var w = popover.offsetWidth || 360;
      var h = popover.offsetHeight || 240;
      var vv = root.visualViewport;
      var okVv = vv && Math.abs((vv.scale || 1) - 1) < 0.01;
      var vTop = okVv ? Math.max(0, Math.round(vv.offsetTop || 0)) : 0;
      var vLeft = okVv ? Math.max(0, Math.round(vv.offsetLeft || 0)) : 0;
      var vw = okVv ? Math.round(vv.width || root.innerWidth || 1024) : (root.innerWidth || 1024);
      var vh = okVv ? Math.round(vv.height || root.innerHeight || 768) : (root.innerHeight || 768);
      if (anchor && anchor.getBoundingClientRect) {
        var r = anchor.getBoundingClientRect();
        var left = Math.max(vLeft + 8, Math.min(r.right - w, vLeft + vw - w - 8));
        var top = Math.max(vTop + 8, Math.min(r.bottom + 6, Math.max(vTop + 8, vTop + vh - h - 8)));
        popover.style.left = Math.round(left) + 'px';
        popover.style.top = Math.round(top) + 'px';
      }
    }

    function buildAvatar(person) {
      if (typeof o.avatar === 'function') return o.avatar(person, 'sm');
      var name = (person && (person.display_name || person.handle)) || '?';
      return el(doc, 'span', 'avatar avatar-sm', String(name).slice(0, 1).toUpperCase());
    }

    function rowMainButtons() {
      return popover ? Array.prototype.slice.call(popover.querySelectorAll('.pinned-row-main')) : [];
    }

    function closePopover(restoreFocus) {
      var wasOpen = open;
      var hadFocusInside = !!(popover && doc && popover.contains(doc.activeElement));
      open = false;
      if (popover) {
        popover.hidden = true;
        popover.classList.remove('is-sheet');
        popover.style.removeProperty('left');
        popover.style.removeProperty('top');
        popover.replaceChildren();
      }
      if (backdrop) backdrop.hidden = true;
      updateExpanded();
      if (wasOpen && (restoreFocus || hadFocusInside)) {
        var back = bar && (bar.querySelector('.pinned-bar-count') || bar.querySelector('.pinned-bar-jump'));
        if (back && back.isConnected && !bar.hidden) {
          back.focus({ preventScroll: true });
        } else if (restoreFocus && typeof o.onEmptyFocus === 'function') {
          o.onEmptyFocus();
        }
      }
    }

    function renderPager(paged) {
      var per = pageSize();
      var onPage = function (nextPage, dir) {
        page = nextPage;
        renderPopover({ focusFirst: false, pagerDir: dir });
      };
      var builder = o.buildListPager || (B && B.buildListPager);
      if (typeof builder === 'function') {
        return builder(doc, {
          compact: true,
          page: paged.page,
          pages: paged.pages,
          total: pins.length,
          pageSize: per,
          label: 'Pinned messages pages',
          icon: o.icon,
          keepFocus: true,
          onPage: onPage,
        });
      }
      if (typeof o.pager === 'function') {
        return o.pager(paged.page, paged.pages, 'Pinned messages pages', function (nextPage) {
          onPage(nextPage, nextPage > paged.page ? 'next' : 'prev');
        });
      }
      return null;
    }

    function renderPopover(renderOpts) {
      var ro = renderOpts || {};
      if (!open || !popover) return;
      if (pins.length < 2) {
        var wasFocused = !!(doc && popover.contains(doc.activeElement));
        closePopover(wasFocused);
        return;
      }
      var paged = paginate(pins, page);
      page = paged.page;

      var head = el(doc, 'div', 'pinned-pop-head');
      var title = el(doc, 'h3', 'pinned-pop-title', 'Pinned messages');
      title.id = o.titleId || 'pinned-popover-title';   // a second bar (a joined org's chat) names its own
      var countMeta = el(doc, 'span', 'pinned-pop-meta tnum muted', pins.length + '/' + limit);
      var closeBtn = el(doc, 'button', 'icon-btn pinned-pop-close ctl-face is-icon');
      closeBtn.type = 'button';
      closeBtn.setAttribute('aria-label', 'Close pinned messages');
      closeBtn.appendChild(getIcon('close', 15));
      closeBtn.addEventListener('click', function () { closePopover(true); });
      head.appendChild(title);
      head.appendChild(countMeta);
      head.appendChild(closeBtn);

      var ae = doc && doc.activeElement;
      var prevList = popover.querySelector('.pinned-pop-list');
      var prevScrollTop = prevList ? prevList.scrollTop : 0;
      var prevRows = prevList ? Array.prototype.slice.call(prevList.querySelectorAll('.pinned-row')) : [];
      var prevRowEl = (ro.preserveUnpin && ae && popover.contains(ae) && ae.closest) ? ae.closest('.pinned-row') : null;
      var prevMid = prevRowEl ? prevRowEl.dataset.pinMsgId : null;
      var prevRowIdx = prevRowEl ? prevRows.indexOf(prevRowEl) : -1;
      var prevRole = prevRowEl ? (ae.classList.contains('pinned-row-float') ? 'float'
        : ae.classList.contains('pinned-row-unpin') ? 'unpin' : 'main') : null;

      var list = el(doc, 'ul', 'pinned-pop-list');
      list.setAttribute('aria-label', 'Pinned messages list');
      paged.items.forEach(function (pin) {
        var li = el(doc, 'li', 'pinned-row' + (canPin ? ' has-unpin' : ''));
        li.dataset.pinMsgId = String(pin.message_id);
        var sender = (pin.message && pin.message.sender) || {};
        var senderName = sender.display_name || sender.handle || 'Unknown';
        var w = pinWidget(pin);
        var wLabel = pinWidgetLabel(w);
        var excerpt = getPlainExcerpt(pin);

        var main = el(doc, 'button', 'pinned-row-main');
        main.type = 'button';
        main.dataset.pinJump = String(pin.message_id);
        main.appendChild(buildAvatar(sender));

        var body = el(doc, 'div', 'pinned-row-body');
        var meta = el(doc, 'div', 'pinned-row-meta');
        meta.appendChild(el(doc, 'strong', 'pinned-row-sender', senderName));
        var ts = pin.message && pin.message.created_at;
        if (typeof ts === 'number' && isFinite(ts) && ts > 0) {
          var tm = el(doc, 'time', 'pinned-row-time', getShortTime(ts));
          tm.setAttribute('datetime', new Date(ts * 1000).toISOString());
          var ft = getFullTime(ts);
          if (ft) tm.dataset.tip = ft;
          meta.appendChild(tm);
        }
        var pby = pin.pinned_by && (pin.pinned_by.display_name || pin.pinned_by.handle);
        if (pby) {
          meta.appendChild(el(doc, 'span', 'pinned-row-by muted', '\u00b7 pinned by ' + pby));
        }
        if (pinWidgetEnded(w)) {
          meta.appendChild(el(doc, 'span', 'pinned-row-ended muted', '\u00b7 Ended'));
        }
        body.appendChild(meta);
        body.appendChild(el(doc, 'p', 'pinned-row-excerpt', excerpt));
        main.appendChild(body);
        main.addEventListener('click', function () {
          closePopover(false);
          if (typeof o.onJump === 'function') o.onJump(pin.message_id);
        });
        li.appendChild(main);

        if (w && pinWidgetFloatable(w) && typeof o.onFloat === 'function') {
          var floatLabel = wLabel || excerpt || ('widget #' + pin.message_id);
          var flt = el(doc, 'button', 'quiet pinned-row-float ctl-face is-compact');
          flt.type = 'button';
          flt.dataset.pinFloat = String(pin.message_id);
          flt.setAttribute('aria-label', 'Float ' + floatLabel);
          flt.setAttribute('title', 'Float');
          flt.appendChild(defaultFloatSvg(doc, 13));
          flt.appendChild(el(doc, 'span', 'pinned-float-lbl', 'Float'));
          flt.addEventListener('click', function (ev) {
            ev.stopPropagation();
            var backEl = (bar && (bar.querySelector('.pinned-bar-count') || bar.querySelector('.pinned-bar-jump'))) || null;
            closePopover(false);
            o.onFloat(pin.message_id, { title: floatLabel, triggerEl: backEl });
          });
          li.appendChild(flt);
        }

        if (canPin) {
          var unpin = el(doc, 'button', 'quiet pinned-row-unpin ctl-face is-compact', 'Unpin');
          unpin.type = 'button';
          unpin.dataset.pinUnpin = String(pin.message_id);
          unpin.setAttribute('aria-label', 'Unpin message from ' + senderName);
          unpin.addEventListener('click', function (ev) {
            ev.stopPropagation();
            if (typeof o.onUnpin === 'function') o.onUnpin(pin.message_id);
          });
          li.appendChild(unpin);
        }
        list.appendChild(li);
      });

      var children = [head, list];
      var foot = null;
      if (paged.pages > 1) {
        var pagerNode = renderPager(paged);
        if (pagerNode) {
          foot = el(doc, 'div', 'pinned-pop-foot');
          foot.appendChild(pagerNode);
          children.push(foot);
        }
      }

      popover.replaceChildren.apply(popover, children);
      popover.hidden = false;
      updateExpanded();
      positionPopover();
      if (prevScrollTop > 0) list.scrollTop = prevScrollTop;

      function focusVisible(target) {
        if (!target || typeof target.focus !== 'function') return;
        target.focus({ preventScroll: true });
        if (typeof target.scrollIntoView === 'function') {
          try { target.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch (_e) {}
        }
      }

      if (ro.focusFirst) {
        var firstMain = popover.querySelector('.pinned-row-main');
        if (firstMain) focusVisible(firstMain);
      } else if (ro.pagerDir && foot) {
        var restorer = B && B.restoreListPagerFocus;
        var fallback = popover.querySelector('.pinned-row-main') || closeBtn;
        if (typeof restorer === 'function') {
          restorer(foot, ro.pagerDir, fallback);
        } else {
          var dirSel = '.pager-btn[data-pager-dir="' + ro.pagerDir + '"]:not(:disabled)';
          var targetBtn = foot.querySelector(dirSel) || foot.querySelector('.pager-btn:not(:disabled)') || fallback;
          if (targetBtn) focusVisible(targetBtn);
        }
      } else if (ro.preserveUnpin && !popover.contains(doc.activeElement)) {
        var restored = null;
        var wantSel = prevRole === 'float' ? '.pinned-row-float' : prevRole === 'unpin' ? '.pinned-row-unpin' : '.pinned-row-main';
        if (prevMid) {
          var sameRow = popover.querySelector('.pinned-row[data-pin-msg-id="' + prevMid + '"]');
          if (sameRow) restored = sameRow.querySelector(wantSel) || sameRow.querySelector('.pinned-row-main');
        }
        if (!restored && prevRowIdx >= 0) {
          var nextRows = popover.querySelectorAll('.pinned-row');
          var nearRow = nextRows.length ? nextRows[Math.min(prevRowIdx, nextRows.length - 1)] : null;
          if (nearRow) restored = nearRow.querySelector(wantSel) || nearRow.querySelector('.pinned-row-main');
        }
        var fallbackMain = restored || popover.querySelector('.pinned-row-main') || closeBtn;
        if (fallbackMain) focusVisible(fallbackMain);
      }
    }

    function openPopover() {
      if (destroyed || !popover || pins.length < 2) return;
      if (typeof o.onBeforeOpen === 'function') o.onBeforeOpen();
      page = 1;
      open = true;
      renderPopover({ focusFirst: true });
    }

    function renderBar() {
      if (!bar) return;
      var ae = doc && doc.activeElement;
      var hadBarFocus = !!(ae && bar.contains(ae));
      var focusFloat = !!(hadBarFocus && ae.closest && ae.closest('.pinned-bar-float'));
      var focusCount = !!(hadBarFocus && ae.closest && ae.closest('.pinned-bar-count'));
      if (!pins.length) {
        bar.hidden = true;
        bar.classList.remove('has-multi');
        bar.replaceChildren();
        if (open) closePopover(false);
        return;
      }
      var latest = pins[0];
      var sender = (latest.message && latest.message.sender) || {};
      var senderName = sender.display_name || sender.handle || 'Unknown';
      var w = pinWidget(latest);
      var wLabel = pinWidgetLabel(w);
      var excerpt = getPlainExcerpt(latest);

      var jumpBtn = el(doc, 'button', 'pinned-bar-jump');
      jumpBtn.type = 'button';
      jumpBtn.dataset.pinJump = String(latest.message_id);
      jumpBtn.setAttribute('aria-label', 'Pinned message from ' + senderName + ': ' + excerpt);
      jumpBtn.appendChild(getIcon('pin', 14));

      var textWrap = el(doc, 'span', 'pinned-bar-text');
      textWrap.appendChild(el(doc, 'strong', 'pinned-bar-name', senderName + ': '));
      textWrap.appendChild(el(doc, 'span', 'pinned-bar-excerpt', excerpt));
      jumpBtn.appendChild(textWrap);
      jumpBtn.addEventListener('click', function () {
        if (typeof o.onJump === 'function') o.onJump(latest.message_id);
      });

      var kids = [jumpBtn];
      var floatBtn = null;
      if (w && pinWidgetFloatable(w) && typeof o.onFloat === 'function') {
        var floatLabel = wLabel || excerpt || ('widget #' + latest.message_id);
        floatBtn = el(doc, 'button', 'pinned-bar-float');
        floatBtn.type = 'button';
        floatBtn.dataset.pinFloat = String(latest.message_id);
        floatBtn.setAttribute('aria-label', 'Float ' + floatLabel);
        floatBtn.setAttribute('title', 'Float');
        floatBtn.appendChild(defaultFloatSvg(doc, 13));
        floatBtn.appendChild(el(doc, 'span', 'pinned-float-lbl', 'Float'));
        floatBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          o.onFloat(latest.message_id, { title: floatLabel, triggerEl: floatBtn });
        });
        kids.push(floatBtn);
      }

      var countBtn = null;
      if (pins.length >= 2) {
        countBtn = el(doc, 'button', 'pinned-bar-count');
        countBtn.type = 'button';
        countBtn.setAttribute('aria-haspopup', 'dialog');
        if (popover && popover.id) countBtn.setAttribute('aria-controls', popover.id);
        countBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
        countBtn.setAttribute('aria-label', pins.length + ' pinned messages');
        countBtn.appendChild(el(doc, 'span', 'tnum', pins.length + ' pinned'));
        countBtn.appendChild(defaultChevronSvg(doc, 'pinned-chevron'));
        countBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          if (open) closePopover(true);
          else openPopover();
        });
        kids.push(countBtn);
      }

      bar.classList.toggle('has-multi', pins.length >= 2);
      bar.replaceChildren.apply(bar, kids);
      bar.hidden = false;
      if (hadBarFocus) {
        var restoreBtn = (focusFloat && floatBtn) ? floatBtn : (focusCount && countBtn) ? countBtn : jumpBtn;
        restoreBtn.focus({ preventScroll: true });
      }
    }

    function setPins(list, meta) {
      if (destroyed) return;
      var m = meta || {};
      pins = sortPins(list);
      byId = new Map();
      pins.forEach(function (pin) { byId.set(pin.message_id, pin); });
      if (typeof m.limit === 'number' && m.limit > 0) limit = m.limit;
      if (typeof m.canPin === 'boolean') canPin = m.canPin;
      if (!open) page = 1;
      var hadFocusInside = !!(popover && open && doc && popover.contains(doc.activeElement));
      renderBar();
      if (open) {
        renderPopover({ focusFirst: false, preserveUnpin: hadFocusInside });
      }
    }

    if (bar) {
      on(bar, 'keydown', function (ev) {
        if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
        var btns = Array.prototype.slice.call(bar.querySelectorAll('button'));
        if (!btns.length) return;
        var idx = btns.indexOf(doc.activeElement);
        if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
          if (btns.length < 2 || idx === -1) return;
          ev.preventDefault();
          var step = ev.key === 'ArrowRight' ? 1 : -1;
          btns[(idx + step + btns.length) % btns.length].focus();
        } else if ((ev.key === 'ArrowUp' || ev.key === 'ArrowDown') && typeof o.onBarArrow === 'function') {
          if (o.onBarArrow(ev.key === 'ArrowUp' ? -1 : 1) === true) ev.preventDefault();
        }
      });
    }

    if (popover) {
      on(popover, 'keydown', function (ev) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          closePopover(true);
          return;
        }
        if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
        var rows = rowMainButtons();
        if (!rows.length) return;
        var ae = doc.activeElement;
        var rowEl = ae && ae.closest ? ae.closest('.pinned-row') : null;
        var rowMain = rowEl ? rowEl.querySelector('.pinned-row-main') : null;
        var rowFloat = rowEl ? rowEl.querySelector('.pinned-row-float') : null;
        var rowUnpin = rowEl ? rowEl.querySelector('.pinned-row-unpin') : null;
        var rowBtns = [rowMain, rowFloat, rowUnpin].filter(Boolean);
        var rowPos = rowBtns.indexOf(ae);
        var idx = rowMain ? rows.indexOf(rowMain) : -1;
        if (ev.key === 'ArrowDown') {
          ev.preventDefault();
          if (idx === -1) rows[0].focus();
          else rows[(idx + 1) % rows.length].focus();
        } else if (ev.key === 'ArrowUp') {
          ev.preventDefault();
          if (idx === -1) rows[rows.length - 1].focus();
          else rows[(idx - 1 + rows.length) % rows.length].focus();
        } else if (ev.key === 'Home') {
          ev.preventDefault();
          rows[0].focus();
        } else if (ev.key === 'End') {
          ev.preventDefault();
          rows[rows.length - 1].focus();
        } else if (ev.key === 'ArrowRight' && rowPos >= 0 && rowPos < rowBtns.length - 1) {
          ev.preventDefault();
          rowBtns[rowPos + 1].focus();
        } else if (ev.key === 'ArrowLeft' && rowPos > 0) {
          ev.preventDefault();
          rowBtns[rowPos - 1].focus();
        }
      });
    }

    if (backdrop) {
      on(backdrop, 'click', function () { closePopover(false); });
    }

    if (doc) {
      on(doc, 'pointerdown', function (ev) {
        if (!open) return;
        if (popover && popover.contains(ev.target)) return;
        if (ev.target && ev.target.closest && ev.target.closest('.pinned-bar-count')) return;
        closePopover(false);
      });
      on(doc, 'keydown', function (ev) {
        if (!open || ev.key !== 'Escape' || ev.defaultPrevented) return;
        if (doc.querySelector && doc.querySelector('dialog[open], #msg-menu:not([hidden])')) return;
        ev.preventDefault();
        ev.stopPropagation();
        closePopover(true);
      });
    }

    if (root && root.addEventListener) {
      on(root, 'resize', function () {
        if (open) positionPopover();
      });
      on(root, 'lyra:kb', function () {
        if (open) positionPopover();
      });
    }

    // Idempotent: closes and empties the popover and backdrop, removes every listener above, forgets the pins.
    function destroy() {
      if (destroyed) return;
      closePopover(false);
      destroyed = true;
      undo.splice(0).forEach(function (fn) { fn(); });
      pins = [];
      byId = new Map();
      canPin = false;
      page = 1;
    }

    return {
      setPins: setPins,
      getPins: function () { return pins.slice(); },
      byMessageId: function (mid) { return byId.get(Number(mid)) || null; },
      isPinned: function (mid) { return byId.has(Number(mid)); },
      count: function () { return pins.length; },
      limit: function () { return limit; },
      canPin: function () { return canPin; },
      page: function () { return page; },
      renderBar: renderBar,
      openPopover: openPopover,
      closePopover: closePopover,
      isOpen: function () { return open; },
      renderPopover: renderPopover,
      destroy: destroy,
      isDestroyed: function () { return destroyed; },
      reset: function () {
        pins = [];
        byId = new Map();
        canPin = false;
        page = 1;
        closePopover(false);
        renderBar();
      },
    };
  }

  return {
    CAP_LIMIT: CAP_LIMIT,
    CAP_TOOLTIP: CAP_TOOLTIP,
    PAGE_SIZE: PAGE_SIZE,
    sortPins: sortPins,
    create: create,
  };
}));
