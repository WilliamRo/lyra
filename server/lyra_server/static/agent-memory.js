// Lyra agent-memory.js: Owner-only "Memory & diary..." slide-over drawer (Task #184).
// Pure DOM API (zero HTML sinks, zero inline style attributes, ASCII/Unicode escapes only).
(function (root) {
  'use strict';

  var SEARCH_DEBOUNCE_MS = 180;
  var SSE_DEBOUNCE_MS = 150;
  var INLINE_TAG_MAX = 3;
  var DIARY_PAGE_SIZE = (root.LyraBoard && root.LyraBoard.LIST_PAGE_SIZE) || 10;
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December'];
  var MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var WEEKDAYS = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'];

  var dateMath = {
    pad2: function (n) {
      return n < 10 ? '0' + n : String(n);
    },
    isoDate: function (y, m, d) {
      return String(y).padStart(4, '0') + '-' + dateMath.pad2(m) + '-' + dateMath.pad2(d);
    },
    parseIsoDate: function (str) {
      if (typeof str !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(str)) return null;
      var y = Number(str.slice(0, 4));
      var m = Number(str.slice(5, 7));
      var d = Number(str.slice(8, 10));
      var dt = new Date(Date.UTC(y, m - 1, d));
      if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return null;
      return { y: y, m: m, d: d };
    },
    todayIso: function (nowMs) {
      var dt = (typeof nowMs === 'number' && isFinite(nowMs)) ? new Date(nowMs) : new Date();
      return dateMath.isoDate(dt.getUTCFullYear(), dt.getUTCMonth() + 1, dt.getUTCDate());
    },
    addDays: function (iso, delta) {
      var p = dateMath.parseIsoDate(iso);
      if (!p) return '';
      var dt = new Date(Date.UTC(p.y, p.m - 1, p.d + (Number(delta) || 0)));
      return dateMath.isoDate(dt.getUTCFullYear(), dt.getUTCMonth() + 1, dt.getUTCDate());
    },
    shiftMonth: function (y, m, delta) {
      var dt = new Date(Date.UTC(y, (m - 1) + (Number(delta) || 0), 1));
      return { y: dt.getUTCFullYear(), m: dt.getUTCMonth() + 1 };
    },
    normalizeRange: function (a, b) {
      var pa = dateMath.parseIsoDate(a);
      var pb = dateMath.parseIsoDate(b);
      var sa = pa ? dateMath.isoDate(pa.y, pa.m, pa.d) : '';
      var sb = pb ? dateMath.isoDate(pb.y, pb.m, pb.d) : '';
      if (sa && sb && sa > sb) return { from: sb, to: sa };
      return { from: sa, to: sb };
    },
    presetRange: function (kind, refIso) {
      if (kind === 'clear') return { from: '', to: '' };
      var ref = dateMath.parseIsoDate(refIso) ? refIso : dateMath.todayIso();
      if (kind === 'today') return { from: ref, to: ref };
      if (kind === '7d') return { from: dateMath.addDays(ref, -6), to: ref };
      if (kind === '30d') return { from: dateMath.addDays(ref, -29), to: ref };
      if (kind === 'month') return { from: ref.slice(0, 8) + '01', to: ref };
      return { from: ref, to: ref };
    },
    monthGrid: function (y, m) {
      var firstDow = new Date(Date.UTC(y, m - 1, 1)).getUTCDay();
      var startMs = Date.UTC(y, m - 1, 1 - firstDow);
      var out = [];
      for (var i = 0; i < 42; i++) {
        var dt = new Date(startMs + i * 86400000);
        var cy = dt.getUTCFullYear();
        var cm = dt.getUTCMonth() + 1;
        var cd = dt.getUTCDate();
        out.push({ iso: dateMath.isoDate(cy, cm, cd), day: cd, inMonth: cy === y && cm === m });
      }
      return out;
    },
    formatShortDate: function (iso, refIso) {
      var p = dateMath.parseIsoDate(iso);
      if (!p) return '';
      var ref = dateMath.parseIsoDate(refIso || dateMath.todayIso());
      var base = MONTH_SHORT[p.m - 1] + ' ' + p.d;
      return (ref && ref.y === p.y) ? base : (base + ', ' + String(p.y).slice(-2));
    },
  };

  function sortTagsByCount(availableTags, tagCounts) {
    var src = Array.isArray(availableTags) ? availableTags : [];
    var counts = (tagCounts && typeof tagCounts === 'object') ? tagCounts : {};
    var seen = Object.create(null);
    var out = [];
    for (var i = 0; i < src.length; i++) {
      var t = src[i];
      if (typeof t !== 'string' || !t || seen[t]) continue;
      seen[t] = true;
      var cnt = Number(counts[t]);
      out.push({ tag: t, count: (isFinite(cnt) && cnt > 0) ? Math.floor(cnt) : 0 });
    }
    out.sort(function (a, b) {
      if (b.count !== a.count) return b.count - a.count;
      return a.tag < b.tag ? -1 : a.tag > b.tag ? 1 : 0;
    });
    return out;
  }

  function svgEl(doc, tag, attrs) {
    var node = doc.createElementNS(SVG_NS, tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        node.setAttribute(keys[i], String(attrs[keys[i]]));
      }
    }
    for (var j = 3; j < arguments.length; j++) {
      if (arguments[j]) node.appendChild(arguments[j]);
    }
    return node;
  }

  function calendarIcon(doc) {
    return svgEl(doc, 'svg', { viewBox: '0 0 16 16', width: '14', height: '14', 'aria-hidden': 'true', focusable: 'false' },
      svgEl(doc, 'rect', { x: '2', y: '3', width: '12', height: '11', rx: '2', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.4' }),
      svgEl(doc, 'path', { d: 'M5 1.75v2.5M11 1.75v2.5M2 6.5h12', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.4', 'stroke-linecap': 'round' })
    );
  }

  function chevronIcon(doc, cls) {
    return svgEl(doc, 'svg', { class: cls || '', viewBox: '0 0 12 12', width: '11', height: '11', 'aria-hidden': 'true', focusable: 'false' },
      svgEl(doc, 'path', { d: 'M2.75 4.5L6 7.75 9.25 4.5', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })
    );
  }

  function el(doc, tag, attrs) {
    var node = doc.createElement(tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = attrs[keys[i]];
        if (v == null) continue;
        if (k === 'text') node.textContent = String(v);
        else if (k === 'class') node.className = String(v);
        else if (k === 'hidden') node.hidden = !!v;
        else if (k === 'disabled') node.disabled = !!v;
        else if (k.indexOf('on') === 0 && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, String(v));
      }
    }
    for (var j = 3; j < arguments.length; j++) {
      var child = arguments[j];
      if (child != null && child !== false) node.appendChild(typeof child === 'string' ? doc.createTextNode(child) : child);
    }
    return node;
  }

  function clear(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  function hasDiaryFilters(filters) {
    if (!filters) return false;
    return !!(
      (filters.q && String(filters.q).trim())
      || (filters.tag && String(filters.tag).trim())
      || filters.taskId != null
      || (filters.from && String(filters.from).trim())
      || (filters.to && String(filters.to).trim())
    );
  }

  function buildDiaryQuery(filters) {
    var f = filters || {};
    var parts = [];
    function push(k, v) {
      if (v == null || v === '') return;
      parts.push(encodeURIComponent(k) + '=' + encodeURIComponent(String(v)));
    }
    push('agent_id', f.agentId);
    push('q', f.q && String(f.q).trim());
    push('tag', f.tag && String(f.tag).trim());
    push('task_id', f.taskId);
    push('from', f.from && String(f.from).trim());
    push('to', f.to && String(f.to).trim());
    push('page', f.page || 1);
    push('limit', f.limit || DIARY_PAGE_SIZE);
    return '/api/v1/diary?' + parts.join('&');
  }

  function formatDiaryDate(ts) {
    if (typeof ts !== 'number' || !isFinite(ts)) return '';
    var d = new Date(ts * 1000);
    if (isNaN(d.getTime())) return '';
    return d.getUTCFullYear()
      + '-' + String(d.getUTCMonth() + 1).padStart(2, '0')
      + '-' + String(d.getUTCDate()).padStart(2, '0')
      + ' ' + String(d.getUTCHours()).padStart(2, '0')
      + ':' + String(d.getUTCMinutes()).padStart(2, '0')
      + ' UTC';
  }

  function create(deps) {
    var dialog = deps && deps.dialog;
    if (!dialog) return null;
    var doc = dialog.ownerDocument || (typeof document !== 'undefined' ? document : null);
    if (!doc) return null;
    var win = doc.defaultView || root;

    var headAvatar = dialog.querySelector('#agent-memory-avatar');
    var headTitle = dialog.querySelector('#agent-memory-heading');
    var headRole = dialog.querySelector('#agent-memory-role');
    var headHandle = dialog.querySelector('#agent-memory-handle');
    var closeBtn = dialog.querySelector('#agent-memory-close');
    var tablist = dialog.querySelector('[role="tablist"]');
    var tabMemory = dialog.querySelector('#am-tab-memory');
    var tabSkills = dialog.querySelector('#am-tab-skills');
    var skillsBadge = dialog.querySelector('#am-skills-badge');
    var tabDiary = dialog.querySelector('#am-tab-diary');
    var bodyEl = dialog.querySelector('#agent-memory-body');
    var panelMemory = dialog.querySelector('#am-panel-memory');
    var panelSkills = dialog.querySelector('#am-panel-skills');
    var panelDiary = dialog.querySelector('#am-panel-diary');
    var liveSr = dialog.querySelector('#agent-memory-live');
    var toastsEl = dialog.querySelector('.toasts');

    if (tabMemory) tabMemory.textContent = 'Memory';
    if (tabDiary) tabDiary.textContent = 'Diary';
    if (tablist && tabMemory && tabDiary && !tabSkills && root.LyraSkills) {
      skillsBadge = el(doc, 'span', { id: 'am-skills-badge', class: 'am-tab-badge tnum', hidden: true });
      tabSkills = el(doc, 'button', {
        type: 'button', role: 'tab', id: 'am-tab-skills', class: 'am-tab',
        'aria-controls': 'am-panel-skills', 'aria-selected': 'false', tabindex: '-1',
      }, 'Skills', skillsBadge);
      tablist.insertBefore(tabSkills, tabDiary);
    }
    if (!panelSkills && tabSkills && panelDiary && panelDiary.parentNode) {
      panelSkills = el(doc, 'div', {
        id: 'am-panel-skills', class: 'am-panel am-skills', role: 'tabpanel',
        'aria-labelledby': 'am-tab-skills', hidden: true,
      });
      panelDiary.parentNode.insertBefore(panelSkills, panelDiary);
    }

    var reducedMotion = win.matchMedia ? win.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
    var state = null;
    var diaryUi = null;

    function announce(msg) {
      if (liveSr && msg != null) liveSr.textContent = String(msg);
    }

    function showToast(text, tone) {
      if (deps.toast) deps.toast(text, tone || 'ok', null, toastsEl || null);
    }

    function updateSkillsBadge(count) {
      if (!skillsBadge) return;
      var n = Number(count) || 0;
      if (n > 0) {
        skillsBadge.textContent = String(n);
        skillsBadge.hidden = false;
      } else {
        skillsBadge.hidden = true;
        skillsBadge.textContent = '';
      }
    }

    function destroyNotebook(s) {
      if (s && s.nb) {
        try { s.nb.destroy(); } catch (_e) { /* ignore */ }
        s.nb = null;
      }
      clear(panelMemory);
    }

    function destroySkills(s) {
      if (s && s.skills) {
        try { s.skills.destroy(); } catch (_e) { /* ignore */ }
        s.skills = null;
      }
      if (panelSkills) clear(panelSkills);
      updateSkillsBadge(0);
    }

    function restoreTriggerFocus(btn) {
      if (!btn || !btn.isConnected || btn.hidden) return;
      if (typeof btn.scrollIntoView === 'function') {
        btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
      btn.focus({ preventScroll: true });
    }

    function clearPopoverPosition(popover) {
      if (!popover) return;
      popover.style.left = '';
      popover.style.top = '';
      popover.style.width = '';
      popover.style.maxHeight = '';
    }

    function positionPopover(popover, anchorEl, alignRight) {
      if (!popover || popover.hidden || !anchorEl || !dialog.open) return;
      var dRect = dialog.getBoundingClientRect();
      var aRect = anchorEl.getBoundingClientRect();
      if (!dRect.width || !dRect.height || (!aRect.width && !aRect.height)) return;

      var vw = win.innerWidth || doc.documentElement.clientWidth || dRect.right;
      var vh = win.innerHeight || doc.documentElement.clientHeight || dRect.bottom;
      var padX = 12;
      var padY = 8;
      var gap = 6;
      var boxLeft = Math.max(padX, dRect.left + padX);
      var boxRight = Math.min(vw - padX, dRect.right - padX);
      var boxTop = Math.max(padY, dRect.top + padY);
      var boxBottom = Math.min(vh - padY, dRect.bottom - padY);
      var bRect = bodyEl && bodyEl.getBoundingClientRect();
      var bodyTop = (bRect && bRect.height > 0) ? Math.max(boxTop, bRect.top + 4) : boxTop;

      var availW = Math.max(180, Math.floor(boxRight - boxLeft));
      var availH = Math.max(160, Math.floor(boxBottom - boxTop));
      var targetW = Math.min(alignRight ? 290 : 340, availW);

      popover.style.width = targetW + 'px';
      popover.style.maxHeight = availH + 'px';
      popover.style.left = '0px';
      popover.style.top = '0px';

      var origin = popover.getBoundingClientRect();
      var popW = Math.min(origin.width || targetW, availW);
      var popH = Math.min(origin.height || 0, availH);

      var desiredLeft = alignRight ? (aRect.right - popW) : aRect.left;
      if (desiredLeft + popW > boxRight) desiredLeft = boxRight - popW;
      if (desiredLeft < boxLeft) desiredLeft = boxLeft;

      var desiredTop;
      if (aRect.bottom + gap + popH <= boxBottom) {
        desiredTop = Math.max(boxTop, aRect.bottom + gap);
      } else if (aRect.top - gap - popH >= bodyTop) {
        desiredTop = aRect.top - gap - popH;
      } else if (popH <= boxBottom - bodyTop) {
        desiredTop = Math.max(bodyTop, Math.min(aRect.bottom + gap, boxBottom - popH));
      } else {
        desiredTop = Math.max(boxTop, boxBottom - popH);
      }

      popover.style.left = Math.round(desiredLeft - origin.left) + 'px';
      popover.style.top = Math.round(desiredTop - origin.top) + 'px';
    }

    function repositionOpenPopover() {
      if (!dialog.isConnected) {
        win.removeEventListener('resize', repositionOpenPopover);
        return;
      }
      if (!state || !dialog.open || !diaryUi) return;
      if (!diaryUi.datePopover.hidden) {
        var anchorBtn = (state.dateDraft && state.dateDraft.anchor === 'to') ? diaryUi.toBtn : diaryUi.fromBtn;
        positionPopover(diaryUi.datePopover, anchorBtn, false);
      }
      if (!diaryUi.tagPopover.hidden && diaryUi.tagsMoreBtn) {
        positionPopover(diaryUi.tagPopover, diaryUi.tagsMoreBtn, true);
      }
    }

    function closeDatePopover(restoreFocus) {
      if (!diaryUi || diaryUi.datePopover.hidden) return;
      diaryUi.datePopover.hidden = true;
      clearPopoverPosition(diaryUi.datePopover);
      diaryUi.fromBtn.setAttribute('aria-expanded', 'false');
      diaryUi.toBtn.setAttribute('aria-expanded', 'false');
      if (state) state.dateDraft = null;
      if (restoreFocus) {
        restoreTriggerFocus(restoreFocus === 'to' ? diaryUi.toBtn : diaryUi.fromBtn);
      }
    }

    function closeTagPopover(restoreFocus) {
      if (!diaryUi || diaryUi.tagPopover.hidden) return;
      diaryUi.tagPopover.hidden = true;
      clearPopoverPosition(diaryUi.tagPopover);
      if (diaryUi.tagsMoreBtn) diaryUi.tagsMoreBtn.setAttribute('aria-expanded', 'false');
      if (state) state.tagSearch = '';
      diaryUi.tagSearchInput.value = '';
      if (restoreFocus && diaryUi.tagsMoreBtn) {
        restoreTriggerFocus(diaryUi.tagsMoreBtn);
      }
    }

    function closeDiaryPopovers() {
      closeDatePopover(false);
      closeTagPopover(false);
    }

    function clearDiaryDom() {
      if (!diaryUi) return;
      closeDiaryPopovers();
      clear(diaryUi.listEl);
      clear(diaryUi.tagBar);
      diaryUi.tagsMoreBtn = null;
      diaryUi.tagBar.hidden = true;
      diaryUi.summaryRow.textContent = '';
      diaryUi.statusRow.textContent = '';
      diaryUi.statusRow.hidden = true;
      clear(diaryUi.pagerEl);
      diaryUi.pagerEl.hidden = true;
      diaryUi.searchInput.value = '';
      diaryUi.fromBtn.textContent = 'From';
      diaryUi.fromBtn.classList.add('is-placeholder');
      diaryUi.toBtn.textContent = 'To';
      diaryUi.toBtn.classList.add('is-placeholder');
      diaryUi.dateRange.classList.remove('is-active');
      diaryUi.dateClearBtn.hidden = true;
      diaryUi.clearBtn.hidden = true;
    }

    function stopTimers(s) {
      if (!s) return;
      if (s.searchTimer != null) { win.clearTimeout(s.searchTimer); s.searchTimer = null; }
      if (s.sseTimer != null) { win.clearTimeout(s.sseTimer); s.sseTimer = null; }
      if (s.closeTimer != null) { win.clearTimeout(s.closeTimer); s.closeTimer = null; }
      if (s.closeFinish) { dialog.removeEventListener('animationend', s.closeFinish); s.closeFinish = null; }
      if (s.diaryAbort) { try { s.diaryAbort.abort(); } catch (_e) { /* ignore */ } s.diaryAbort = null; }
    }

    function finalizeClose() {
      if (dialog.open) return;
      dialog.classList.remove('closing');
      var s = state;
      if (!s) {
        clearDiaryDom();
        return;
      }
      state = null;
      stopTimers(s);
      destroyNotebook(s);
      destroySkills(s);
      clearDiaryDom();
      if (deps.onStateChange) deps.onStateChange(s.agentId, false);
      if (s.navigating) return;
      if (deps.isHidden && deps.isHidden()) return;
      if (deps.anyDialogOpen && deps.anyDialogOpen()) return;
      var back = s.trigger && s.trigger.isConnected && s.trigger.getClientRects().length ? s.trigger : null;
      if (back) back.focus({ preventScroll: true });
      else if (deps.onCloseFocusFallback) deps.onCloseFocusFallback(s.agentId, s.trigger);
    }

    function reset() {
      var s = state;
      state = null;
      if (s) stopTimers(s);
      dialog.classList.remove('closing');
      if (dialog.open) dialog.close();
      destroyNotebook(s);
      destroySkills(s);
      clearDiaryDom();
      if (headAvatar) clear(headAvatar);
      if (headRole) { clear(headRole); headRole.hidden = true; }
      if (headTitle) headTitle.textContent = '';
      if (headHandle) { headHandle.textContent = ''; headHandle.hidden = true; }
      if (liveSr) liveSr.textContent = '';
      if (toastsEl) clear(toastsEl);
      if (s && deps.onStateChange) deps.onStateChange(s.agentId, false);
    }

    function dismiss(opts) {
      var s = state;
      if (!s || !dialog.open) return;
      if (opts && opts.navigating) s.navigating = true;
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

    function renderHeader(agent, agentId) {
      if (headAvatar) {
        clear(headAvatar);
        if (agent && deps.renderAvatar) headAvatar.appendChild(deps.renderAvatar(agent));
      }
      if (headTitle) {
        headTitle.textContent = (agent && (agent.display_name || agent.handle)) || ('Agent #' + agentId);
      }
      if (headRole) {
        clear(headRole);
        var rolePill = agent && deps.renderRoleTag ? deps.renderRoleTag(agent.role) : null;
        if (rolePill) {
          headRole.hidden = false;
          headRole.appendChild(rolePill);
        } else {
          headRole.hidden = true;
        }
      }
      if (headHandle) {
        headHandle.textContent = agent && agent.handle ? '@' + agent.handle : '';
        headHandle.hidden = !(agent && agent.handle);
      }
    }

    function ensureMemoryNotebook(s) {
      if (!panelMemory || !root.LyraMemoryNotebook) return null;
      if (s.nb && panelMemory.firstElementChild === s.nb.el) return s.nb;
      destroyNotebook(s);
      var adapters = deps.nbAdapters ? deps.nbAdapters() : { api: deps.api };
      s.nb = root.LyraMemoryNotebook.mountNotebook(panelMemory, Object.assign({}, adapters, {
        scope: 'agent',
        scopeId: s.agentId,
        title: 'Agent memory',
        mode: 'curate',
        skills: false,
        listId: 'am-memory-list',
        statusId: 'am-memory-status',
        emptyText: 'No personal working notes yet.',
        loadingText: 'Loading agent memory\u2026',
        onMutate: function () {
          if (deps.onMemoryMutate) deps.onMemoryMutate(s.agentId);
        },
      }));
      return s.nb;
    }

    function ensureAgentSkills(s) {
      if (!panelSkills || !root.LyraSkills) return null;
      if (s.skills && panelSkills.firstElementChild === s.skills.el) return s.skills;
      destroySkills(s);
      var adapters = deps.nbAdapters ? deps.nbAdapters() : { api: deps.api };
      s.skills = root.LyraSkills.mountSkills(panelSkills, Object.assign({}, adapters, {
        scope: 'agent',
        scopeId: s.agentId,
        onData: function (info) {
          if (!state || state !== s || !info || !info.data) return;
          updateSkillsBadge(info.data.used);
        },
        onMutate: function () {
          if (deps.onMemoryMutate) deps.onMemoryMutate(s.agentId);
        },
      }));
      return s.skills;
    }

    function applyDateRange(s, fromVal, toVal, restoreTarget) {
      var norm = dateMath.normalizeRange(fromVal, toVal);
      s.filters.from = norm.from;
      s.filters.to = norm.to;
      s.filters.page = 1;
      syncFilterInputs(s);
      closeDatePopover(restoreTarget || false);
      fetchDiary(s);
    }

    function renderDatePopover(s) {
      if (!diaryUi || !s || !s.dateDraft) return;
      var draft = s.dateDraft;
      var today = dateMath.todayIso();
      var activePreset = '';
      if (!s.filters.from && !s.filters.to) activePreset = 'clear';
      else {
        ['today', '7d', '30d', 'month'].forEach(function (k) {
          var pr = dateMath.presetRange(k, today);
          if (pr.from === s.filters.from && pr.to === s.filters.to) activePreset = k;
        });
      }
      var presetBtns = diaryUi.datePopover.querySelectorAll('[data-preset]');
      for (var pIdx = 0; pIdx < presetBtns.length; pIdx++) {
        var pk = presetBtns[pIdx].getAttribute('data-preset');
        presetBtns[pIdx].setAttribute('aria-pressed', String(pk !== 'clear' && pk === activePreset));
      }

      diaryUi.calTitle.textContent = MONTH_NAMES[draft.viewMonth - 1] + ' ' + draft.viewYear;
      var eff = dateMath.normalizeRange(draft.from, draft.to);
      var rangeStart = eff.from;
      var rangeEnd = eff.to;

      clear(diaryUi.calGrid);
      var cells = dateMath.monthGrid(draft.viewYear, draft.viewMonth);
      cells.forEach(function (cell) {
        var cls = 'am-cal-day';
        if (!cell.inMonth) cls += ' is-outside';
        if (cell.iso === today) cls += ' is-today';
        var isStart = rangeStart && cell.iso === rangeStart;
        var isEnd = rangeEnd && cell.iso === rangeEnd;
        var inRange = rangeStart && rangeEnd && cell.iso > rangeStart && cell.iso < rangeEnd;
        if (isStart) cls += ' is-start';
        if (isEnd) cls += ' is-end';
        if (inRange) cls += ' is-in-range';
        var dayBtn = el(doc, 'button', {
          type: 'button',
          class: cls,
          'data-date': cell.iso,
          'aria-label': cell.iso,
          'aria-pressed': String(!!(isStart || isEnd)),
          text: String(cell.day),
          onclick: function () {
            if (!state || !state.dateDraft) return;
            var d = state.dateDraft;
            if (d.stage === 'start') {
              if (d.to && (d.picked || !d.from)) {
                var pickedRange = dateMath.normalizeRange(cell.iso, d.to);
                applyDateRange(state, pickedRange.from, pickedRange.to, d.anchor || 'from');
              } else {
                d.from = cell.iso;
                d.to = '';
                d.stage = 'end';
                d.picked = true;
                var parsedStart = dateMath.parseIsoDate(cell.iso);
                if (parsedStart) { d.viewYear = parsedStart.y; d.viewMonth = parsedStart.m; }
                renderDatePopover(state);
              }
            } else if (d.from) {
              var pickedEnd = dateMath.normalizeRange(d.from, cell.iso);
              applyDateRange(state, pickedEnd.from, pickedEnd.to, d.anchor || 'to');
            } else {
              d.to = cell.iso;
              d.from = '';
              d.stage = 'start';
              d.picked = true;
              var parsedEnd = dateMath.parseIsoDate(cell.iso);
              if (parsedEnd) { d.viewYear = parsedEnd.y; d.viewMonth = parsedEnd.m; }
              renderDatePopover(state);
            }
          },
        });
        diaryUi.calGrid.appendChild(dayBtn);
      });

      if (rangeStart && !rangeEnd) {
        diaryUi.calHint.textContent = 'From ' + dateMath.formatShortDate(rangeStart, today) + ' \u2014 pick end date';
        diaryUi.calApplyBtn.disabled = false;
      } else if (!rangeStart && rangeEnd) {
        diaryUi.calHint.textContent = 'Through ' + dateMath.formatShortDate(rangeEnd, today) + ' \u2014 pick start date';
        diaryUi.calApplyBtn.disabled = false;
      } else if (rangeStart && rangeEnd) {
        diaryUi.calHint.textContent = rangeStart === rangeEnd
          ? dateMath.formatShortDate(rangeStart, today)
          : (dateMath.formatShortDate(rangeStart, today) + ' \u2192 ' + dateMath.formatShortDate(rangeEnd, today));
        diaryUi.calApplyBtn.disabled = false;
      } else {
        diaryUi.calHint.textContent = draft.stage === 'end' ? 'Pick end date' : 'Pick start and end date';
        diaryUi.calApplyBtn.disabled = true;
      }
    }

    function openDatePopover(anchor) {
      if (!diaryUi || !state) return;
      var alreadyOpen = !diaryUi.datePopover.hidden;
      var sameAnchor = alreadyOpen && state.dateDraft && state.dateDraft.anchor === anchor;
      closeTagPopover(false);
      if (sameAnchor) {
        closeDatePopover(anchor);
        return;
      }
      var today = dateMath.todayIso();
      var focusIso = (anchor === 'to' ? (state.filters.to || state.filters.from) : (state.filters.from || state.filters.to)) || today;
      var parsed = dateMath.parseIsoDate(focusIso) || dateMath.parseIsoDate(today);
      var stage = anchor === 'to' ? 'end' : 'start';
      state.dateDraft = {
        anchor: anchor,
        from: state.filters.from || '',
        to: state.filters.to || '',
        stage: stage,
        picked: false,
        viewYear: parsed.y,
        viewMonth: parsed.m,
      };
      diaryUi.datePopover.hidden = false;
      diaryUi.fromBtn.setAttribute('aria-expanded', String(anchor === 'from'));
      diaryUi.toBtn.setAttribute('aria-expanded', String(anchor === 'to'));
      renderDatePopover(state);
      positionPopover(diaryUi.datePopover, anchor === 'to' ? diaryUi.toBtn : diaryUi.fromBtn, false);
      var focusEl = diaryUi.datePopover.querySelector('[data-preset="7d"]');
      if (focusEl) focusEl.focus({ preventScroll: true });
    }

    function renderTagPopover(s) {
      if (!diaryUi || !s) return;
      var data = s.diaryData || {};
      var tags = Array.isArray(data.available_tags) ? data.available_tags.slice() : [];
      if (s.filters.tag && tags.indexOf(s.filters.tag) === -1) tags.unshift(s.filters.tag);
      var sorted = sortTagsByCount(tags, data.tag_counts);
      var q = String(s.tagSearch || '').trim().toLowerCase();
      var matches = q ? sorted.filter(function (item) { return item.tag.toLowerCase().indexOf(q) !== -1; }) : sorted;

      diaryUi.tagPopClear.hidden = !s.filters.tag;
      clear(diaryUi.tagPopList);
      if (!matches.length) {
        diaryUi.tagPopList.appendChild(el(doc, 'p', { class: 'am-tag-pop-empty muted', text: 'No matching tags' }));
      } else {
        matches.forEach(function (item) {
          var on = s.filters.tag === item.tag;
          var rowBtn = el(doc, 'button', {
            type: 'button',
            class: 'am-tag-pop-item',
            'data-tag': item.tag,
            'aria-pressed': String(on),
            onclick: function () {
              s.filters.tag = on ? null : item.tag;
              s.filters.page = 1;
              closeTagPopover(false);
              fetchDiary(s);
            },
          },
            el(doc, 'span', { class: 'am-tag-pop-name', text: '#' + item.tag }),
            item.count > 0 ? el(doc, 'span', { class: 'am-tag-pop-count tnum', text: String(item.count) }) : null
          );
          diaryUi.tagPopList.appendChild(rowBtn);
        });
      }
      if (!diaryUi.tagPopover.hidden && diaryUi.tagsMoreBtn) {
        positionPopover(diaryUi.tagPopover, diaryUi.tagsMoreBtn, true);
      }
    }

    function openTagPopover() {
      if (!diaryUi || !state) return;
      if (!diaryUi.tagPopover.hidden) {
        closeTagPopover(true);
        return;
      }
      closeDatePopover(false);
      state.tagSearch = '';
      diaryUi.tagSearchInput.value = '';
      diaryUi.tagPopover.hidden = false;
      if (diaryUi.tagsMoreBtn) diaryUi.tagsMoreBtn.setAttribute('aria-expanded', 'true');
      renderTagPopover(state);
      if (diaryUi.tagsMoreBtn) positionPopover(diaryUi.tagPopover, diaryUi.tagsMoreBtn, true);
      diaryUi.tagSearchInput.focus({ preventScroll: true });
    }

    function ensureDiaryStructure() {
      if (diaryUi || !panelDiary) return diaryUi;
      clear(panelDiary);

      var note = el(doc, 'p', {
        class: 'am-diary-readonly muted',
        text: 'Owner view: read-only (+ delete). Agents record their own diary reflections.',
      });

      var searchInput = el(doc, 'input', {
        id: 'am-diary-search',
        type: 'search',
        placeholder: 'Search diary or D-ref\u2026',
        autocomplete: 'off',
        'aria-label': 'Search agent diary',
      });
      var fromBtn = el(doc, 'button', {
        type: 'button',
        id: 'am-diary-from',
        class: 'am-date-btn is-placeholder ctl-face is-compact',
        'aria-haspopup': 'dialog',
        'aria-expanded': 'false',
        'aria-label': 'Start date',
        text: 'From',
      });
      var toBtn = el(doc, 'button', {
        type: 'button',
        id: 'am-diary-to',
        class: 'am-date-btn is-placeholder ctl-face is-compact',
        'aria-haspopup': 'dialog',
        'aria-expanded': 'false',
        'aria-label': 'End date',
        text: 'To',
      });
      var dateClearBtn = el(doc, 'button', {
        type: 'button',
        id: 'am-diary-date-clear',
        class: 'am-date-clear-btn ctl-face is-icon',
        'aria-label': 'Clear date range',
        hidden: true,
        text: '\u00D7',
      });
      var dateRange = el(doc, 'div', { class: 'am-date-range', role: 'group', 'aria-label': 'Date range' },
        calendarIcon(doc),
        fromBtn,
        el(doc, 'span', { class: 'am-date-sep', 'aria-hidden': 'true', text: '\u2192' }),
        toBtn,
        dateClearBtn
      );
      var clearBtn = el(doc, 'button', {
        type: 'button',
        id: 'am-diary-clear',
        class: 'ghost am-diary-clear ctl-face',
        hidden: true,
        text: 'Clear',
      });

      var datesRow = el(doc, 'div', { class: 'am-diary-dates' }, dateRange, clearBtn);

      var tagBar = el(doc, 'div', {
        id: 'am-diary-tags',
        class: 'am-diary-tags',
        role: 'group',
        'aria-label': 'Filter by tag',
        hidden: true,
      });

      // Date range calendar popover
      var presetDefs = [
        { k: 'today', label: 'Today' },
        { k: '7d', label: '7d' },
        { k: '30d', label: '30d' },
        { k: 'month', label: 'This month' },
        { k: 'clear', label: 'Clear' },
      ];
      var presetsRow = el(doc, 'div', { class: 'am-date-presets', role: 'group', 'aria-label': 'Date presets' });
      presetDefs.forEach(function (def) {
        presetsRow.appendChild(el(doc, 'button', {
          type: 'button',
          class: 'am-preset-btn ctl-face is-compact',
          'data-preset': def.k,
          onclick: function () {
            if (!state) return;
            var r = dateMath.presetRange(def.k);
            applyDateRange(state, r.from, r.to, (state.dateDraft && state.dateDraft.anchor) || 'from');
          },
          text: def.label,
        }));
      });

      var calTitle = el(doc, 'span', { class: 'am-cal-title tnum' });
      var calHead = el(doc, 'div', { class: 'am-cal-head' },
        el(doc, 'button', {
          type: 'button',
          class: 'ghost am-cal-nav ctl-face is-icon',
          'data-cal-nav': '-1',
          'aria-label': 'Previous month',
          onclick: function () {
            if (!state || !state.dateDraft) return;
            var nx = dateMath.shiftMonth(state.dateDraft.viewYear, state.dateDraft.viewMonth, -1);
            state.dateDraft.viewYear = nx.y;
            state.dateDraft.viewMonth = nx.m;
            renderDatePopover(state);
          },
          text: '\u2039',
        }),
        calTitle,
        el(doc, 'button', {
          type: 'button',
          class: 'ghost am-cal-nav ctl-face is-icon',
          'data-cal-nav': '1',
          'aria-label': 'Next month',
          onclick: function () {
            if (!state || !state.dateDraft) return;
            var nx = dateMath.shiftMonth(state.dateDraft.viewYear, state.dateDraft.viewMonth, 1);
            state.dateDraft.viewYear = nx.y;
            state.dateDraft.viewMonth = nx.m;
            renderDatePopover(state);
          },
          text: '\u203A',
        })
      );
      var calWeekdays = el(doc, 'div', { class: 'am-cal-weekdays', 'aria-hidden': 'true' });
      WEEKDAYS.forEach(function (w) { calWeekdays.appendChild(el(doc, 'span', { text: w })); });
      var calGrid = el(doc, 'div', { class: 'am-cal-grid', role: 'grid', 'aria-label': 'Calendar days' });
      var calHint = el(doc, 'span', { class: 'am-cal-hint muted tnum' });
      var calApplyBtn = el(doc, 'button', {
        type: 'button',
        id: 'am-cal-apply',
        class: 'primary am-cal-apply ctl-face',
        onclick: function () {
          if (!state || !state.dateDraft) return;
          var d = state.dateDraft;
          if (!d.from && !d.to) { closeDatePopover(d.anchor || 'from'); return; }
          applyDateRange(state, d.from, d.to, d.anchor || (d.to ? 'to' : 'from'));
        },
        text: 'Apply',
      });
      var calCloseBtn = el(doc, 'button', {
        type: 'button',
        class: 'ghost am-cal-close ctl-face',
        onclick: function () { closeDatePopover((state && state.dateDraft && state.dateDraft.anchor) || 'from'); },
        text: 'Close',
      });
      var calFoot = el(doc, 'div', { class: 'am-cal-foot' }, calHint, el(doc, 'div', { class: 'am-cal-foot-actions' }, calCloseBtn, calApplyBtn));
      var datePopover = el(doc, 'div', {
        id: 'am-date-popover',
        class: 'am-popover am-date-popover',
        role: 'dialog',
        'aria-label': 'Select date range',
        hidden: true,
      }, presetsRow, calHead, calWeekdays, calGrid, calFoot);

      // Searchable frequency-sorted tag selector popover
      var tagSearchInput = el(doc, 'input', {
        id: 'am-tag-search',
        type: 'search',
        placeholder: 'Filter tags\u2026',
        autocomplete: 'off',
        'aria-label': 'Filter diary tags',
      });
      var tagPopClear = el(doc, 'button', {
        type: 'button',
        id: 'am-tag-pop-clear',
        class: 'ghost am-tag-pop-clear ctl-face',
        hidden: true,
        onclick: function () {
          if (!state) return;
          state.filters.tag = null;
          state.filters.page = 1;
          closeTagPopover(false);
          fetchDiary(state);
        },
        text: 'All',
      });
      var tagPopList = el(doc, 'div', { id: 'am-tag-pop-list', class: 'am-tag-pop-list' });
      var tagPopover = el(doc, 'div', {
        id: 'am-tag-popover',
        class: 'am-popover am-tag-popover',
        role: 'dialog',
        'aria-label': 'Filter diary tags',
        hidden: true,
      }, el(doc, 'div', { class: 'am-tag-pop-head' }, tagSearchInput, tagPopClear), tagPopList);

      var toolbar = el(doc, 'div', { class: 'am-diary-toolbar' },
        el(doc, 'div', { class: 'am-diary-search-row' }, searchInput),
        datesRow,
        tagBar,
        datePopover,
        tagPopover
      );

      var summaryRow = el(doc, 'div', { id: 'am-diary-summary', class: 'am-diary-summary muted' });
      var statusRow = el(doc, 'div', { id: 'am-diary-status', class: 'am-diary-status', role: 'status', hidden: true });
      var listEl = el(doc, 'div', { id: 'am-diary-list', class: 'am-diary-list' });
      var pagerEl = el(doc, 'div', { id: 'am-diary-pager', class: 'am-diary-pager', hidden: true });

      searchInput.addEventListener('input', function () {
        if (!state) return;
        state.filters.q = searchInput.value;
        state.filters.page = 1;
        syncFilterChrome(state);
        if (state.searchTimer != null) win.clearTimeout(state.searchTimer);
        state.searchTimer = win.setTimeout(function () {
          if (state) fetchDiary(state);
        }, SEARCH_DEBOUNCE_MS);
      });
      searchInput.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && state) {
          ev.preventDefault();
          if (state.searchTimer != null) { win.clearTimeout(state.searchTimer); state.searchTimer = null; }
          state.filters.q = searchInput.value;
          state.filters.page = 1;
          fetchDiary(state);
        }
      });
      fromBtn.addEventListener('click', function () { openDatePopover('from'); });
      toBtn.addEventListener('click', function () { openDatePopover('to'); });
      dateClearBtn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (!state) return;
        applyDateRange(state, '', '', 'from');
      });
      tagSearchInput.addEventListener('input', function () {
        if (!state) return;
        state.tagSearch = tagSearchInput.value;
        renderTagPopover(state);
      });
      clearBtn.addEventListener('click', function () {
        if (!state) return;
        closeDiaryPopovers();
        state.filters.q = '';
        state.filters.tag = null;
        state.filters.taskId = null;
        state.filters.from = '';
        state.filters.to = '';
        state.filters.page = 1;
        syncFilterInputs(state);
        fetchDiary(state);
      });

      panelDiary.append(note, toolbar, summaryRow, statusRow, listEl, pagerEl);
      diaryUi = {
        toolbar: toolbar,
        searchInput: searchInput,
        dateRange: dateRange,
        fromBtn: fromBtn,
        toBtn: toBtn,
        dateClearBtn: dateClearBtn,
        clearBtn: clearBtn,
        tagBar: tagBar,
        tagsMoreBtn: null,
        datePopover: datePopover,
        calTitle: calTitle,
        calGrid: calGrid,
        calHint: calHint,
        calApplyBtn: calApplyBtn,
        tagPopover: tagPopover,
        tagSearchInput: tagSearchInput,
        tagPopClear: tagPopClear,
        tagPopList: tagPopList,
        summaryRow: summaryRow,
        statusRow: statusRow,
        listEl: listEl,
        pagerEl: pagerEl,
      };
      return diaryUi;
    }

    function syncFilterInputs(s) {
      if (!diaryUi || !s) return;
      var ref = dateMath.todayIso();
      diaryUi.searchInput.value = s.filters.q || '';
      if (s.filters.from) {
        diaryUi.fromBtn.textContent = dateMath.formatShortDate(s.filters.from, ref);
        diaryUi.fromBtn.classList.remove('is-placeholder');
      } else {
        diaryUi.fromBtn.textContent = 'From';
        diaryUi.fromBtn.classList.add('is-placeholder');
      }
      if (s.filters.to) {
        diaryUi.toBtn.textContent = dateMath.formatShortDate(s.filters.to, ref);
        diaryUi.toBtn.classList.remove('is-placeholder');
      } else {
        diaryUi.toBtn.textContent = 'To';
        diaryUi.toBtn.classList.add('is-placeholder');
      }
      var hasDates = !!(s.filters.from || s.filters.to);
      diaryUi.dateRange.classList.toggle('is-active', hasDates);
      diaryUi.dateClearBtn.hidden = !hasDates;
      syncFilterChrome(s);
    }

    function syncFilterChrome(s) {
      if (!diaryUi || !s) return;
      diaryUi.clearBtn.hidden = !hasDiaryFilters(s.filters);
    }

    function formatTimeNode(entry) {
      var ts = entry.created_at;
      var full = deps.fullTime ? deps.fullTime(ts) : formatDiaryDate(ts);
      var timeEl = el(doc, 'span', {
        class: 'am-diary-time',
        'data-tip': full || formatDiaryDate(ts),
      });
      if (deps.agoNode) timeEl.appendChild(deps.agoNode(ts));
      else timeEl.textContent = formatDiaryDate(ts);
      return timeEl;
    }

    function renderDiarySummary(s) {
      if (!diaryUi) return;
      clear(diaryUi.summaryRow);
      var data = s.diaryData;
      if (!data) {
        diaryUi.summaryRow.hidden = true;
        return;
      }
      diaryUi.summaryRow.hidden = false;
      var filtered = hasDiaryFilters(s.filters);
      var countText = filtered
        ? (data.total + ' matching of ' + data.total_all + ' entr' + (data.total_all === 1 ? 'y' : 'ies'))
        : (data.total + ' entr' + (data.total === 1 ? 'y' : 'ies'));
      diaryUi.summaryRow.appendChild(el(doc, 'span', { class: 'tnum', text: countText }));
      if (s.filters.taskId != null) {
        diaryUi.summaryRow.appendChild(el(doc, 'button', {
          type: 'button',
          class: 'am-task-filter ctl-face is-compact',
          'aria-label': 'Clear Task #' + s.filters.taskId + ' filter',
          onclick: function () {
            s.filters.taskId = null;
            s.filters.page = 1;
            fetchDiary(s);
          },
          text: 'Task #' + s.filters.taskId + ' \u00D7',
        }));
      }
    }

    function renderDiaryTags(s) {
      if (!diaryUi) return;
      var tags = (s.diaryData && Array.isArray(s.diaryData.available_tags)) ? s.diaryData.available_tags.slice() : [];
      if (s.filters.tag && tags.indexOf(s.filters.tag) === -1) tags.unshift(s.filters.tag);
      clear(diaryUi.tagBar);
      diaryUi.tagsMoreBtn = null;
      if (!tags.length) {
        diaryUi.tagBar.hidden = true;
        closeTagPopover(false);
        return;
      }
      var counts = (s.diaryData && s.diaryData.tag_counts) || {};
      var sorted = sortTagsByCount(tags, counts);
      var inline = [];
      if (s.filters.tag) {
        var activeObj = sorted.find(function (x) { return x.tag === s.filters.tag; });
        if (activeObj) inline.push(activeObj);
      }
      for (var i = 0; i < sorted.length && inline.length < INLINE_TAG_MAX; i++) {
        if (sorted[i].tag !== s.filters.tag) inline.push(sorted[i]);
      }

      diaryUi.tagBar.hidden = false;
      var rail = el(doc, 'div', { class: 'am-tag-rail' });
      inline.forEach(function (item) {
        var on = s.filters.tag === item.tag;
        rail.appendChild(el(doc, 'button', {
          type: 'button',
          class: 'am-tag-chip ctl-face is-compact',
          'data-tag': item.tag,
          'aria-pressed': String(on),
          onclick: function () {
            s.filters.tag = on ? null : item.tag;
            s.filters.page = 1;
            fetchDiary(s);
          },
        },
          el(doc, 'span', { text: '#' + item.tag }),
          item.count > 0 ? el(doc, 'span', { class: 'am-tag-count tnum', text: String(item.count) }) : null
        ));
      });
      var moreBtn = el(doc, 'button', {
        type: 'button',
        id: 'am-tags-more',
        class: 'am-tags-trigger ctl-face is-compact',
        'aria-haspopup': 'dialog',
        'aria-expanded': String(!diaryUi.tagPopover.hidden),
        onclick: openTagPopover,
      },
        el(doc, 'span', { class: 'tnum', text: 'Tags (' + sorted.length + ')' }),
        chevronIcon(doc, 'am-tags-chev')
      );
      diaryUi.tagsMoreBtn = moreBtn;
      diaryUi.tagBar.append(rail, moreBtn);
      if (!diaryUi.tagPopover.hidden) renderTagPopover(s);
    }

    function renderDiaryStatus(s) {
      if (!diaryUi) return;
      clear(diaryUi.statusRow);
      diaryUi.statusRow.classList.remove('is-error');
      if (s.diaryError) {
        diaryUi.statusRow.hidden = false;
        diaryUi.statusRow.classList.add('is-error');
        diaryUi.statusRow.append(
          el(doc, 'span', { text: s.diaryError }),
          el(doc, 'button', {
            type: 'button',
            class: 'ghost ctl-face',
            onclick: function () { fetchDiary(s); },
            text: 'Retry',
          })
        );
        return;
      }
      if (s.diaryLoading && !s.diaryData) {
        diaryUi.statusRow.hidden = false;
        diaryUi.statusRow.appendChild(el(doc, 'span', { class: 'muted', text: 'Loading agent diary\u2026' }));
        return;
      }
      diaryUi.statusRow.hidden = true;
    }

    function renderDiaryList(s) {
      if (!diaryUi) return;
      renderDiarySummary(s);
      renderDiaryTags(s);
      renderDiaryStatus(s);
      syncFilterChrome(s);

      clear(diaryUi.listEl);
      var data = s.diaryData;
      var entries = (data && Array.isArray(data.entries)) ? data.entries : [];
      var B = root.LyraBoard;

      if (!entries.length) {
        if (!s.diaryLoading && !s.diaryError) {
          var emptyMsg = hasDiaryFilters(s.filters)
            ? 'No diary entries match the current filters.'
            : 'No diary entries recorded yet.';
          diaryUi.listEl.appendChild(el(doc, 'p', { class: 'am-diary-empty muted', text: emptyMsg }));
        }
        if (B && B.syncListPager) B.syncListPager(diaryUi.pagerEl, doc, { pages: 1 });
        else { diaryUi.pagerEl.hidden = true; clear(diaryUi.pagerEl); }
        return;
      }

      entries.forEach(function (entry) {
        var confirming = s.confirmDeleteId === entry.id;
        var busy = s.deletingIds.has(entry.id);
        var refText = entry.ref || ('D' + entry.id);

        var actionsEl = el(doc, 'div', { class: 'am-diary-actions' });
        if (confirming) {
          actionsEl.appendChild(el(doc, 'span', { class: 'am-diary-confirm' },
            el(doc, 'span', { text: 'Delete ' + refText + '?' }),
            el(doc, 'button', {
              type: 'button',
              class: 'danger ctl-face',
              'data-act': 'confirm-delete',
              disabled: busy,
              onclick: function () { deleteDiaryEntry(s, entry); },
              text: busy ? 'Deleting\u2026' : 'Confirm delete',
            }),
            el(doc, 'button', {
              type: 'button',
              class: 'ghost ctl-face',
              'data-act': 'cancel-delete',
              disabled: busy,
              onclick: function () {
                s.confirmDeleteId = null;
                renderDiaryList(s);
              },
              text: 'Cancel',
            })
          ));
        } else {
          actionsEl.appendChild(el(doc, 'button', {
            type: 'button',
            class: 'quiet danger am-diary-del-btn ctl-face',
            'data-act': 'delete-diary',
            'aria-label': 'Delete ' + refText,
            disabled: busy,
            onclick: function () {
              s.confirmDeleteId = entry.id;
              renderDiaryList(s);
              var confirmBtn = diaryUi.listEl.querySelector('[data-diary-id="' + entry.id + '"] [data-act="confirm-delete"]');
              if (confirmBtn) confirmBtn.focus({ preventScroll: true });
            },
            text: 'Delete',
          }));
        }

        var head = el(doc, 'div', { class: 'am-diary-card-head' },
          el(doc, 'span', { class: 'am-diary-ref tnum', text: refText }),
          formatTimeNode(entry),
          actionsEl
        );

        // Task #258 R5: message, task, project and conv refs are chat's chips; a click closes the drawer first.
        var refs = deps.renderRefs ? deps.renderRefs(entry.body || '', function () {
          dismiss({ navigating: true, immediate: true });
        }) : null;
        var bodyNode = refs ? el(doc, 'div', { class: 'am-diary-body' }, refs)
          : el(doc, 'div', { class: 'am-diary-body', text: entry.body || '' });

        var card = el(doc, 'article', {
          class: 'am-diary-card',
          'data-diary-id': String(entry.id),
        }, head, bodyNode);

        var tags = Array.isArray(entry.tags) ? entry.tags : [];
        if (tags.length || entry.task_id != null || entry.message_id != null) {
          var metaEl = el(doc, 'div', { class: 'am-diary-meta' });
          tags.forEach(function (t) {
            var active = s.filters.tag === t;
            metaEl.appendChild(el(doc, 'button', {
              type: 'button',
              class: 'am-tag-chip ctl-face is-compact',
              'data-tag': t,
              'aria-pressed': String(active),
              onclick: function () {
                s.filters.tag = active ? null : t;
                s.filters.page = 1;
                fetchDiary(s);
              },
              text: '#' + t,
            }));
          });
          if (entry.task_id != null) {
            metaEl.appendChild(el(doc, 'button', {
              type: 'button',
              class: 'am-diary-link is-task ctl-face is-compact',
              'data-task-id': String(entry.task_id),
              'data-tip': entry.task_title ? ('Task #' + entry.task_id + ': ' + entry.task_title) : ('Open Task #' + entry.task_id),
              onclick: function () {
                if (deps.jumpToTask) {
                  dismiss({ navigating: true, immediate: true });
                  deps.jumpToTask(entry.task_id, entry.task_conversation_id);
                }
              },
              text: 'Task #' + entry.task_id,
            }));
          }
          if (entry.message_id != null) {
            metaEl.appendChild(el(doc, 'button', {
              type: 'button',
              class: 'am-diary-link is-msg ctl-face is-compact',
              'data-msg-id': String(entry.message_id),
              'data-tip': 'Jump to message #' + entry.message_id,
              onclick: function () {
                if (deps.jumpToMessage) {
                  dismiss({ navigating: true, immediate: true });
                  deps.jumpToMessage(entry.message_id,
                    entry.message_conversation_id != null ? { convId: entry.message_conversation_id } : {});
                }
              },
              text: '#' + entry.message_id,
            }));
          }
          card.appendChild(metaEl);
        }

        diaryUi.listEl.appendChild(card);
      });

      if (B && B.syncListPager) {
        var fallbackEl = diaryUi.listEl.querySelector('button') || diaryUi.searchInput || closeBtn;
        B.syncListPager(diaryUi.pagerEl, doc, {
          page: data.page || 1,
          pages: data.pages || 1,
          total: data.total || entries.length,
          pageSize: data.limit || DIARY_PAGE_SIZE,
          label: 'Agent diary pages',
          fallback: fallbackEl,
          onPage: function (nextPage) {
            s.filters.page = nextPage;
            fetchDiary(s);
          },
        });
      }
    }

    async function fetchDiary(s) {
      if (!deps.api || !s) return;
      ensureDiaryStructure();
      if (s.diaryAbort) { try { s.diaryAbort.abort(); } catch (_e) { /* ignore */ } }
      var controller = typeof AbortController === 'function' ? new AbortController() : null;
      s.diaryAbort = controller;
      var seq = ++s.diarySeq;
      s.diaryLoading = true;
      s.diaryError = '';
      if (!s.diaryData && diaryUi) {
        clear(diaryUi.listEl);
        clear(diaryUi.tagBar);
        diaryUi.tagBar.hidden = true;
        diaryUi.summaryRow.textContent = '';
        clear(diaryUi.pagerEl);
        diaryUi.pagerEl.hidden = true;
      }
      renderDiaryStatus(s);
      try {
        var url = buildDiaryQuery({
          agentId: s.agentId,
          q: s.filters.q,
          tag: s.filters.tag,
          taskId: s.filters.taskId,
          from: s.filters.from,
          to: s.filters.to,
          page: s.filters.page,
          limit: DIARY_PAGE_SIZE,
        });
        var opts = controller ? { signal: controller.signal } : {};
        var res = await deps.api('GET', url, undefined, opts);
        if (state !== s || s.diarySeq !== seq) return;
        s.diaryData = res;
        s.filters.page = res.page || 1;
        s.diaryLoading = false;
        s.diaryError = '';
        renderDiaryList(s);
      } catch (err) {
        if (err && err.name === 'AbortError') return;
        if (state !== s || s.diarySeq !== seq) return;
        s.diaryLoading = false;
        s.diaryError = (err && err.message) || 'Could not load diary entries.';
        renderDiaryList(s);
      } finally {
        if (s.diaryAbort === controller) s.diaryAbort = null;
      }
    }

    async function deleteDiaryEntry(s, entry) {
      if (!deps.api || !s || !entry || s.deletingIds.has(entry.id)) return;
      s.deletingIds.add(entry.id);
      renderDiaryList(s);
      try {
        await deps.api('DELETE', '/api/v1/diary/' + encodeURIComponent(entry.id)
          + '?expected_version=' + encodeURIComponent(entry.version));
        if (state !== s) return;
        s.deletingIds.delete(entry.id);
        s.confirmDeleteId = null;
        showToast('Deleted ' + (entry.ref || ('D' + entry.id)), 'ok');
        announce('Deleted ' + (entry.ref || ('D' + entry.id)));
        await fetchDiary(s);
      } catch (err) {
        if (state !== s) return;
        s.deletingIds.delete(entry.id);
        s.confirmDeleteId = null;
        var msg = (err && err.message) || 'Could not delete diary entry.';
        showToast(msg, 'bad');
        if (err && (err.status === 409 || err.code === 'version_conflict' || err.status === 404)) {
          await fetchDiary(s);
        } else {
          renderDiaryList(s);
        }
      }
    }

    function setTab(tab, opts) {
      if (!state) return;
      var target = tab === 'diary' ? 'diary' : (tab === 'skills' && tabSkills ? 'skills' : 'memory');
      state.activeTab = target;
      var memOn = target === 'memory';
      var skillsOn = target === 'skills';
      var diaryOn = target === 'diary';
      if (tabMemory) {
        tabMemory.setAttribute('aria-selected', String(memOn));
        tabMemory.tabIndex = memOn ? 0 : -1;
      }
      if (tabSkills) {
        tabSkills.setAttribute('aria-selected', String(skillsOn));
        tabSkills.tabIndex = skillsOn ? 0 : -1;
      }
      if (tabDiary) {
        tabDiary.setAttribute('aria-selected', String(diaryOn));
        tabDiary.tabIndex = diaryOn ? 0 : -1;
      }
      if (panelMemory) panelMemory.hidden = !memOn;
      if (panelSkills) panelSkills.hidden = !skillsOn;
      if (panelDiary) panelDiary.hidden = !diaryOn;
      if (!skillsOn && state.skills) state.skills.deactivate();
      if (opts && opts.focus) {
        var btn = memOn ? tabMemory : (skillsOn ? tabSkills : tabDiary);
        if (btn) btn.focus({ preventScroll: true });
      }
      if (memOn) {
        closeDiaryPopovers();
        var nb = ensureMemoryNotebook(state);
        if (nb) nb.refresh();
      } else if (skillsOn) {
        closeDiaryPopovers();
        var sk = ensureAgentSkills(state);
        if (sk) sk.activate();
      } else {
        ensureDiaryStructure();
        syncFilterInputs(state);
        if (!state.diaryData || state.diaryDirty) {
          state.diaryDirty = false;
          fetchDiary(state);
        } else {
          renderDiaryList(state);
        }
      }
    }

    function open(agentId, optsOrTrigger) {
      if (deps.isGuest && deps.isGuest()) return;
      if (agentId == null) return;
      var opts = (optsOrTrigger && typeof optsOrTrigger === 'object' && !('nodeType' in optsOrTrigger))
        ? optsOrTrigger
        : { trigger: optsOrTrigger || null };
      var trigger = opts.trigger || null;
      var initialTab = opts.tab === 'diary' ? 'diary' : (opts.tab === 'skills' && tabSkills ? 'skills' : 'memory');

      var sameAgent = !!(state && state.agentId === agentId);
      if (state) {
        stopTimers(state);
        if (!sameAgent) {
          destroyNotebook(state);
          destroySkills(state);
          clearDiaryDom();
        }
      }

      var agent = deps.getAgent ? deps.getAgent(agentId) : null;
      var nextState = sameAgent ? state : {
        agentId: agentId,
        activeTab: initialTab,
        trigger: trigger,
        navigating: false,
        nb: null,
        skills: null,
        filters: { q: '', tag: null, taskId: null, from: '', to: '', page: 1 },
        diaryData: null,
        diaryLoading: false,
        diaryError: '',
        diaryDirty: true,
        diarySeq: 0,
        diaryAbort: null,
        confirmDeleteId: null,
        deletingIds: new Set(),
        searchTimer: null,
        sseTimer: null,
        closeTimer: null,
        closeFinish: null,
      };
      if (trigger) nextState.trigger = trigger;
      nextState.navigating = false;
      nextState.suppressBackdropClick = false;
      state = nextState;

      dialog.classList.remove('closing');
      renderHeader(agent, agentId);
      if (!dialog.open) dialog.showModal();
      setTab(initialTab);
      if (deps.onStateChange) deps.onStateChange(agentId, true);
    }

    function onMemoryEvent(d) {
      if (!state || !dialog.open || !d || d.scope !== 'agent') return;
      if (Number(d.scope_id) !== Number(state.agentId)) return;
      if (state.nb) state.nb.refresh();
    }

    function onDiaryEvent(d) {
      if (!state || !dialog.open || !d) return;
      if (Number(d.principal_id) !== Number(state.agentId)) return;
      state.diaryDirty = true;
      if (state.activeTab === 'diary') {
        if (state.sseTimer != null) win.clearTimeout(state.sseTimer);
        var s = state;
        state.sseTimer = win.setTimeout(function () {
          if (state === s && dialog.open && s.activeTab === 'diary') {
            s.diaryDirty = false;
            fetchDiary(s);
          }
        }, SSE_DEBOUNCE_MS);
      }
    }

    if (closeBtn) closeBtn.addEventListener('click', function () { dismiss(); });
    if (tabMemory) tabMemory.addEventListener('click', function () { setTab('memory'); });
    if (tabSkills) tabSkills.addEventListener('click', function () { setTab('skills'); });
    if (tabDiary) tabDiary.addEventListener('click', function () { setTab('diary'); });
    if (tablist) {
      tablist.addEventListener('keydown', function (ev) {
        if (!state) return;
        if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight' || ev.key === 'Home' || ev.key === 'End') {
          var order = tabSkills ? ['memory', 'skills', 'diary'] : ['memory', 'diary'];
          var idx = order.indexOf(state.activeTab);
          if (idx < 0) idx = 0;
          var next = ev.key === 'Home' ? order[0]
            : ev.key === 'End' ? order[order.length - 1]
              : ev.key === 'ArrowRight' ? order[(idx + 1) % order.length]
                : order[(idx - 1 + order.length) % order.length];
          ev.preventDefault();
          ev.stopPropagation();
          setTab(next, { focus: true });
        }
      });
    }
    dialog.addEventListener('pointerdown', function (ev) {
      if (!diaryUi || !state) return;
      state.suppressBackdropClick = false;
      var closedPopover = false;
      if (!diaryUi.datePopover.hidden) {
        if (!diaryUi.datePopover.contains(ev.target) && !diaryUi.dateRange.contains(ev.target)) {
          closeDatePopover(false);
          closedPopover = true;
        }
      }
      if (!diaryUi.tagPopover.hidden) {
        if (!diaryUi.tagPopover.contains(ev.target) && (!diaryUi.tagsMoreBtn || !diaryUi.tagsMoreBtn.contains(ev.target))) {
          closeTagPopover(false);
          closedPopover = true;
        }
      }
      if (closedPopover) state.suppressBackdropClick = true;
    });
    dialog.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Escape' || !diaryUi || !state) return;
      if (!diaryUi.datePopover.hidden) {
        ev.preventDefault();
        ev.stopPropagation();
        closeDatePopover((state.dateDraft && state.dateDraft.anchor) || 'from');
      } else if (!diaryUi.tagPopover.hidden) {
        ev.preventDefault();
        ev.stopPropagation();
        closeTagPopover(true);
      }
    }, true);
    dialog.addEventListener('click', function (ev) {
      if (state && state.suppressBackdropClick) {
        state.suppressBackdropClick = false;
        if (ev.target === dialog) return;
      }
      if (ev.target !== dialog) return;
      var r = dialog.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) {
        if (diaryUi && state && (!diaryUi.datePopover.hidden || !diaryUi.tagPopover.hidden)) {
          closeDiaryPopovers();
          return;
        }
        dismiss();
      }
    });
    dialog.addEventListener('cancel', function (ev) {
      ev.preventDefault();
      if (diaryUi && state && (!diaryUi.datePopover.hidden || !diaryUi.tagPopover.hidden)) {
        if (!diaryUi.datePopover.hidden) closeDatePopover((state.dateDraft && state.dateDraft.anchor) || 'from');
        if (!diaryUi.tagPopover.hidden) closeTagPopover(true);
        return;
      }
      dismiss();
    });
    dialog.addEventListener('close', finalizeClose);
    if (bodyEl) bodyEl.addEventListener('scroll', repositionOpenPopover, { passive: true });
    win.addEventListener('resize', repositionOpenPopover, { passive: true });
    dialog.addEventListener('animationend', repositionOpenPopover);

    return {
      open: open,
      close: dismiss,
      reset: reset,
      setTab: setTab,
      onMemoryEvent: onMemoryEvent,
      onDiaryEvent: onDiaryEvent,
      isOpen: function () { return !!(state && dialog.open); },
      currentAgentId: function () { return state && dialog.open ? state.agentId : null; },
    };
  }

  root.LyraAgentMemory = {
    version: '1.1.0',
    dateMath: dateMath,
    sortTagsByCount: sortTagsByCount,
    buildDiaryQuery: buildDiaryQuery,
    formatDiaryDate: formatDiaryDate,
    hasDiaryFilters: hasDiaryFilters,
    create: create,
  };
})(typeof window !== 'undefined' ? window : globalThis);
