// Lyra skills.js: Lazy four-scope managed Skills UI component (Task #219 Batch C).
// Pure DOM API (zero HTML sinks, zero inline style attributes, ASCII/Unicode escapes only).
(function (root) {
  'use strict';

  var CAPS = { org: 30, project: 25, charter: 25, agent: 25 };
  var LIMITS = { slug: 48, title: 80, when_to_use: 140, body: 10000 };
  var SLUG_RE = /^[a-z0-9][a-z0-9-]{1,47}$/;
  var SINGLE_CC_RE = /[\u0000-\u001F\u007F-\u009F\u2028\u2029]/;
  var BODY_CC_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/;
  var SEARCH_DEBOUNCE_MS = 180;
  var SSE_DEBOUNCE_MS = 150;
  var SVG_NS = 'http://www.w3.org/2000/svg';

  var drafts = new Map();
  var draftEpoch = 0;
  var nextDraftToken = 1;
  var activeMounts = new Set();

  function textLength(raw) {
    return Array.from(String(raw == null ? '' : raw)).length;
  }

  function scopeKey(scope, scopeId, tier) {
    if (scope === 'project') return 'project:' + String(scopeId || '');
    if (scope === 'agent') return 'agent:' + String(scopeId || '');
    if (scope === 'charter') return 'charter:' + String(tier || 'senator');
    return 'org';
  }

  function slugifyTitle(raw) {
    var s = String(raw == null ? '' : raw).toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '');
    if (s.length > LIMITS.slug) {
      s = s.slice(0, LIMITS.slug).replace(/-+$/g, '');
    }
    return s;
  }

  function meterTone(used, cap) {
    if (!cap || cap <= 0) return 'accent';
    if (used >= cap) return 'bad';
    var pct = (used * 100) / cap;
    return pct >= 95 ? 'bad' : pct >= 80 ? 'warn' : 'accent';
  }

  function skillsQueryPath(opts) {
    var o = opts || {};
    var parts = ['scope=' + encodeURIComponent(o.scope || 'org')];
    if (o.scope === 'project') parts.push('id=' + encodeURIComponent(o.scopeId));
    else if (o.scope === 'charter') parts.push('tier=' + encodeURIComponent(o.tier || 'senator'));
    else if (o.scope === 'agent') parts.push('agent_id=' + encodeURIComponent(o.scopeId));
    parts.push('status=' + encodeURIComponent(o.status || 'active'));
    var q = String(o.q == null ? '' : o.q).trim();
    if (q) parts.push('q=' + encodeURIComponent(q));
    return '/api/v1/skills?' + parts.join('&');
  }

  function skillScopePayload(scope, scopeId, tier) {
    if (scope === 'project') return { scope: 'project', project_id: Number(scopeId) };
    if (scope === 'charter') return { scope: 'charter', tier: tier || 'senator' };
    if (scope === 'agent') return { scope: 'agent', agent_id: Number(scopeId) };
    return { scope: 'org' };
  }

  function validateSkillFields(fields) {
    var f = fields || {};
    var errors = {};
    var titleRaw = String(f.title == null ? '' : f.title);
    var slugRaw = String(f.slug == null ? '' : f.slug);
    var whenRaw = String(f.when_to_use == null ? '' : f.when_to_use);
    var bodyNorm = String(f.body == null ? '' : f.body).replace(/\r\n/g, '\n').replace(/\r/g, '\n');

    var title = titleRaw.trim();
    var slug = slugRaw.trim();
    var when = whenRaw.trim();

    if (SINGLE_CC_RE.test(titleRaw)) errors.title = 'Remove line breaks or control characters from title.';
    else if (!title) errors.title = 'Title is required.';
    else if (textLength(title) > LIMITS.title) errors.title = 'Keep title to ' + LIMITS.title + ' characters.';

    if (SINGLE_CC_RE.test(slugRaw)) errors.slug = 'Remove line breaks or control characters from slug.';
    else if (!slug) errors.slug = 'Slug is required.';
    else if (!SLUG_RE.test(slug)) errors.slug = 'Use 2 to 48 lowercase letters, digits, or hyphens, starting with a letter or digit.';

    if (SINGLE_CC_RE.test(whenRaw)) errors.when_to_use = 'Remove line breaks or control characters from trigger.';
    else if (!when) errors.when_to_use = 'When to use trigger is required.';
    else if (textLength(when) > LIMITS.when_to_use) errors.when_to_use = 'Keep trigger to ' + LIMITS.when_to_use + ' characters.';

    if (BODY_CC_RE.test(bodyNorm)) errors.body = 'Remove unsupported control characters from body.';
    else if (!bodyNorm.trim()) errors.body = 'Skill body is required.';
    else if (textLength(bodyNorm) > LIMITS.body) errors.body = 'Keep body to ' + LIMITS.body.toLocaleString('en-US') + ' characters.';

    return {
      ok: Object.keys(errors).length === 0,
      errors: errors,
      normalized: { title: title, slug: slug, when_to_use: when, body: bodyNorm },
    };
  }

  function buildEditPatch(base, fields, expectedVersion) {
    var b = base || {};
    var v = validateSkillFields(fields);
    var next = v.normalized;
    var baseBody = String(b.body == null ? '' : b.body).replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    var patch = { expected_version: expectedVersion };
    var changed = false;
    if (next.slug !== String(b.slug || '').trim()) { patch.slug = next.slug; changed = true; }
    if (next.title !== String(b.title || '').trim()) { patch.title = next.title; changed = true; }
    if (next.when_to_use !== String(b.when_to_use || '').trim()) { patch.when_to_use = next.when_to_use; changed = true; }
    if (next.body !== baseBody) { patch.body = next.body; changed = true; }
    return changed ? patch : null;
  }

  function _errInfo(err) {
    var d = (err && err.data && typeof err.data === 'object') ? err.data : null;
    return {
      code: (d && (d.error || d.code)) || (err && (err.error || err.code)) || '',
      currentVersion: d && d.current_version != null ? d.current_version : (err && err.current_version),
      used: d && d.used != null ? d.used : (err && err.used),
      cap: d && d.cap != null ? d.cap : (err && err.cap),
      message: (d && d.message) || (err && err.message) || '',
    };
  }

  function formatApiError(err) {
    if (!err) return 'Could not complete skill action.';
    var info = _errInfo(err);
    var code = info.code;
    if (code === 'version_conflict') {
      return info.currentVersion != null
        ? 'Skill changed on the server (now v' + info.currentVersion + '). Reload latest before saving.'
        : 'Skill changed on the server. Reload latest before saving.';
    }
    if (code === 'skill_limit_reached') {
      return info.cap != null
        ? 'Active skill cap reached (' + (info.used != null ? info.used : info.cap) + ' / ' + info.cap + '). Archive an active skill first.'
        : (info.message || 'Active skill cap reached. Archive a skill first.');
    }
    if (code === 'duplicate_skill') return 'This slug is already in use for this scope.';
    if (code === 'secret_rejected') return 'Remove credential-like tokens or secrets from the skill.';
    if (code === 'skill_status') return 'Skill status changed on the server. List refreshed.';
    if (code === 'bad_slug') return info.message || 'Use 2 to 48 lowercase letters, digits, or hyphens, starting with a letter or digit.';
    if (code === 'skill_forbidden') return 'You do not have permission for this skill operation.';
    return info.message || 'Could not complete skill action.';
  }

  function hasUnsavedDrafts() {
    return drafts.size > 0;
  }

  function clearAllDrafts() {
    draftEpoch++;
    drafts.clear();
  }

  function getDraft(key) {
    return drafts.get(key) || null;
  }

  function setDraft(key, value) {
    if (!value) drafts.delete(key);
    else drafts.set(key, value);
  }

  function clearDraft(key) {
    drafts.delete(key);
  }

  function h(doc, tag, attrs) {
    var el = doc.createElement(tag);
    var list = Array.prototype.slice.call(arguments, 3);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v === null || v === undefined || v === false) return;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k.slice(0, 2) === 'on' && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? '' : String(v));
      });
    }
    function appendItem(item) {
      if (item === null || item === undefined || item === false) return;
      if (Array.isArray(item)) { item.forEach(appendItem); return; }
      el.append(item && item.nodeType ? item : doc.createTextNode(String(item)));
    }
    appendItem(list);
    return el;
  }

  function svgChevron(doc) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '14');
    svg.setAttribute('height', '14');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('class', 'skill-chev');
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M9 6l6 6-6 6');
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '2');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.append(p);
    return svg;
  }

  function fallbackAvatar(doc, person, size) {
    var label = String((person && (person.display_name || person.handle)) || '?').slice(0, 1).toUpperCase();
    return h(doc, 'span', { class: 'avatar ' + (size || 'xs'), 'aria-hidden': 'true', text: label });
  }

  function fallbackMeter(doc, pctVal, amount, cls) {
    var pct = Math.max(0, Math.min(100, Number(pctVal) || 0));
    var fill = h(doc, 'span', { class: 'fill ' + (cls || 'accent') });
    fill.style.width = pct + '%';
    return h(doc, 'span', { class: 'meter no-label' },
      h(doc, 'span', { class: 'track', role: 'img', 'aria-label': amount }, fill),
      h(doc, 'span', { class: 'val', text: amount }));
  }

  function renderMarkdownDom(doc, text, customRenderer) {
    if (typeof customRenderer === 'function') return customRenderer(String(text || ''));
    if (root.LyraMarkdown && typeof root.LyraMarkdown.render === 'function') {
      return root.LyraMarkdown.render(String(text || ''), { document: doc });
    }
    var frag = doc.createDocumentFragment();
    String(text || '').split(/\n{2,}/).forEach(function (para) {
      if (para.trim()) frag.append(h(doc, 'p', { text: para }));
    });
    return frag;
  }

  function mountSkills(host, opts) {
    var doc = host.ownerDocument || document;
    var win = doc.defaultView || root;
    var o = Object.assign({
      scope: 'org', scopeId: null, tier: null,
      viewerId: null, viewerIsOwner: null, lookupPerson: null,
      api: null, avatar: null, meter: null, agoNode: null, fullTime: null,
      toast: null, renderMarkdown: null, onData: null, onMutate: null,
    }, opts || {});

    var state = {
      scope: o.scope || 'org',
      scopeId: o.scopeId != null ? o.scopeId : null,
      tier: o.tier || (o.scope === 'charter' ? 'senator' : null),
      dKey: scopeKey(o.scope || 'org', o.scopeId, o.tier),
      active: false,
      dirty: true,
      dirtyGen: 0,
      statusTab: 'active',
      q: '',
      loadedStatus: null,
      loadedQ: '',
      inflightKey: '',
      data: null,
      proposedCount: null,
      loading: false,
      error: '',
      expandedId: null,
      detailCache: new Map(),
      detailLoadingId: null,
      form: null,
      confirmAction: null,
      cardErrors: new Map(),
      busyIds: new Set(),
      sessionGen: 0,
      listSeq: 0,
      listAbort: null,
      propSeq: 0,
      propAbort: null,
      detailSeq: 0,
      detailAbort: null,
      mutating: 0,
      pendingRefresh: false,
      destroyed: false,
      searchTimer: null,
      sseTimer: null,
    };

    var mkAvatar = o.avatar || function (p, sz) { return fallbackAvatar(doc, p, sz); };
    var mkMeter = o.meter || function (_lbl, pct, amt, mOpts) { return fallbackMeter(doc, pct, amt, mOpts && mOpts.cls); };
    var mkFullTime = o.fullTime || function (ts) { return ts ? new Date(ts * 1000).toLocaleString() : ''; };
    var mkAgo = o.agoNode || function (ts) { return h(doc, 'span', { class: 'ago', text: ts ? 'recently' : 'never' }); };

    var section = h(doc, 'section', { class: 'skill-root', 'aria-label': 'Managed skills' });
    var usageEl = h(doc, 'span', { class: 'skill-usage' });
    var newBtn = h(doc, 'button', {
      type: 'button', class: 'primary skill-new-btn ctl-face', hidden: true,
      onclick: function () { openCreateForm(); },
    }, '+ New skill');
    var topRow = h(doc, 'div', { class: 'skill-top' }, usageEl, newBtn);

    var propBadge = h(doc, 'span', { class: 'skill-tab-badge tnum', hidden: true });
    var statusTabs = {
      active: h(doc, 'button', {
        type: 'button', role: 'tab', class: 'skill-status-tab ctl-face is-compact', 'data-status': 'active', 'aria-selected': 'true',
        onclick: function () { setStatusTab('active'); },
      }, 'Active'),
      proposed: h(doc, 'button', {
        type: 'button', role: 'tab', class: 'skill-status-tab ctl-face is-compact', 'data-status': 'proposed', 'aria-selected': 'false', tabindex: '-1', hidden: true,
        onclick: function () { setStatusTab('proposed'); },
      }, 'Proposed', propBadge),
      archived: h(doc, 'button', {
        type: 'button', role: 'tab', class: 'skill-status-tab ctl-face is-compact', 'data-status': 'archived', 'aria-selected': 'false', tabindex: '-1', hidden: true,
        onclick: function () { setStatusTab('archived'); },
      }, 'Archived'),
    };
    var statusTablist = h(doc, 'div', { class: 'skill-status-tabs', role: 'tablist', 'aria-label': 'Skill status filter' },
      statusTabs.active, statusTabs.proposed, statusTabs.archived);

    statusTablist.addEventListener('keydown', function (ev) {
      var visibleKeys = ['active', 'proposed', 'archived'].filter(function (k) { return !statusTabs[k].hidden; });
      if (visibleKeys.length < 2) return;
      var cur = visibleKeys.indexOf(state.statusTab);
      if (cur < 0) cur = 0;
      var next = null;
      if (ev.key === 'ArrowRight') next = visibleKeys[(cur + 1) % visibleKeys.length];
      else if (ev.key === 'ArrowLeft') next = visibleKeys[(cur - 1 + visibleKeys.length) % visibleKeys.length];
      else if (ev.key === 'Home') next = visibleKeys[0];
      else if (ev.key === 'End') next = visibleKeys[visibleKeys.length - 1];
      if (!next) return;
      ev.preventDefault();
      ev.stopPropagation();
      setStatusTab(next, { focus: true });
    });

    var searchInput = h(doc, 'input', {
      type: 'search', class: 'skill-search', placeholder: 'Filter skills\u2026', 'aria-label': 'Filter skills', autocomplete: 'off',
    });
    var searchClear = h(doc, 'button', {
      type: 'button', class: 'quiet skill-search-clear', 'aria-label': 'Clear skill filter', hidden: true, text: '\u00d7',
      onclick: function () {
        searchInput.value = '';
        state.q = '';
        searchClear.hidden = true;
        if (state.searchTimer) { win.clearTimeout(state.searchTimer); state.searchTimer = null; }
        refresh();
        searchInput.focus({ preventScroll: true });
      },
    });
    searchInput.addEventListener('input', function () {
      var val = searchInput.value;
      searchClear.hidden = !val;
      if (state.searchTimer) win.clearTimeout(state.searchTimer);
      state.searchTimer = win.setTimeout(function () {
        state.searchTimer = null;
        state.q = val;
        if (state.active) refresh();
      }, SEARCH_DEBOUNCE_MS);
    });
    searchInput.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && searchInput.value) {
        ev.preventDefault();
        ev.stopPropagation();
        searchInput.value = '';
        state.q = '';
        searchClear.hidden = true;
        if (state.searchTimer) { win.clearTimeout(state.searchTimer); state.searchTimer = null; }
        refresh();
      }
    });

    var controlsRow = h(doc, 'div', { class: 'skill-controls' }, statusTablist,
      h(doc, 'div', { class: 'skill-search-wrap' }, searchInput, searchClear));
    var bar = h(doc, 'div', { class: 'skill-bar' }, topRow, controlsRow);

    var statusBanner = h(doc, 'div', { class: 'skill-status', role: 'status', hidden: true });
    var formSlot = h(doc, 'div', { class: 'skill-form-slot', hidden: true });
    var listEl = h(doc, 'ul', { class: 'skill-list' });
    var emptyEl = h(doc, 'p', { class: 'skill-empty', hidden: true });
    section.append(bar, statusBanner, formSlot, listEl, emptyEl);
    host.replaceChildren(section);

    function currentQueryKey() {
      return state.statusTab + '\0' + String(state.q || '').trim();
    }

    function isHiddenOrClosed() {
      var dlg = section.closest('dialog');
      if (dlg && !dlg.open) return true;
      if (section.closest('[hidden]')) return true;
      return false;
    }

    function clearAbortedLoadingCache() {
      state.detailLoadingId = null;
      state.detailCache.forEach(function (entry, id) {
        if (!entry.loading) return;
        if (entry.skill) {
          entry.loading = false;
          entry.stale = true;
        } else {
          state.detailCache.delete(id);
        }
      });
    }

    function invalidateStaleConfirm(skillId, nextVersion, removed) {
      if (!state.confirmAction || Number(state.confirmAction.id) !== Number(skillId)) return false;
      if (removed) {
        state.confirmAction = null;
        return true;
      }
      if (nextVersion == null || Number(nextVersion) !== Number(state.confirmAction.expectedVersion)) {
        var cid = state.confirmAction.id;
        state.confirmAction = null;
        if (nextVersion != null) {
          state.cardErrors.set(cid, 'Skill changed on the server (now v' + nextVersion + '). Review before confirming again.');
        }
        return true;
      }
      return false;
    }

    var watchedDlg = null;
    var dlgObserver = null;
    function stopDialogWatch() {
      if (dlgObserver) { dlgObserver.disconnect(); dlgObserver = null; }
      watchedDlg = null;
    }
    function ensureDialogWatch() {
      var dlg = section.closest('dialog');
      if (dlg === watchedDlg) return;
      stopDialogWatch();
      if (!dlg || typeof MutationObserver !== 'function') return;
      watchedDlg = dlg;
      dlgObserver = new MutationObserver(function () {
        if (!watchedDlg) return;
        if (!watchedDlg.open) {
          abortRequests();
          state.dirty = true;
          state.dirtyGen++;
        } else if (state.active) {
          activate();
        }
      });
      dlgObserver.observe(dlg, { attributes: true, attributeFilter: ['open'] });
    }

    function viewerId() {
      return typeof o.viewerId === 'function' ? o.viewerId() : o.viewerId;
    }

    function viewerIsOwner() {
      if (typeof o.viewerIsOwner === 'function') return !!o.viewerIsOwner();
      if (o.viewerIsOwner != null) return !!o.viewerIsOwner;
      return !!(state.data && state.data.can_curate);
    }

    function resolvePerson(raw) {
      var p = raw || { display_name: 'Unknown' };
      if (typeof o.lookupPerson === 'function' && p.id != null) {
        var found = o.lookupPerson(p.id);
        if (found) return Object.assign({}, found, p);
      }
      return p;
    }

    function canSeeAdminTabs() {
      if (!state.data) return state.scope !== 'org';
      return !!(state.data.can_curate || state.scope !== 'org');
    }

    function isMutatingFormDirty(f) {
      if (!f) return false;
      if (f.mode === 'create') {
        return !!(String(f.title || '').trim() || String(f.slug || '').trim() || String(f.when_to_use || '').trim() || String(f.body || '').trim());
      }
      if (f.mode === 'edit' && f.base) {
        return String(f.title || '') !== String(f.base.title || '')
          || String(f.slug || '') !== String(f.base.slug || '')
          || String(f.when_to_use || '') !== String(f.base.when_to_use || '')
          || String(f.body || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n')
             !== String(f.base.body || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
      }
      return false;
    }

    function syncDraftRegistration() {
      if (state.form && isMutatingFormDirty(state.form)) {
        setDraft(state.dKey, Object.assign({}, state.form, {
          base: state.form.base ? Object.assign({}, state.form.base) : null,
          saving: false,
          reloading: false,
        }));
      } else {
        clearDraft(state.dKey);
      }
    }

    function closeForm(opts) {
      var cfg = opts || {};
      var f = state.form;
      if (!f || (cfg.onlyForm && f !== cfg.onlyForm)) return;
      state.form = null;
      clearDraft(state.dKey);
      renderForm();
      if (cfg.restoreFocus !== false) {
        if (f.mode === 'create' && newBtn && !newBtn.hidden) {
          newBtn.focus({ preventScroll: true });
        } else if (f.mode === 'edit' && f.id != null) {
          var cardHead = listEl.querySelector('.skill-card[data-skill-id="' + f.id + '"] .skill-card-head');
          if (cardHead) cardHead.focus({ preventScroll: true });
        }
      }
    }

    function focusActiveForm() {
      if (typeof formSlot.scrollIntoView === 'function') formSlot.scrollIntoView({ block: 'nearest' });
      var target = formSlot.querySelector('.skill-in-title:not(:disabled)')
        || formSlot.querySelector('.skill-cancel-btn:not(:disabled)')
        || formSlot.querySelector('.skill-form');
      if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
    }

    function guardFormReplacement(targetMode, targetId) {
      var cur = state.form;
      if (!cur) return true;
      if (cur.mode === targetMode && (targetMode === 'create' || Number(cur.id) === Number(targetId))) {
        focusActiveForm();
        return false;
      }
      if (cur.saving || isMutatingFormDirty(cur)) {
        cur.notice = 'Finish or cancel your current draft first.';
        syncFormState();
        focusActiveForm();
        return false;
      }
      return true;
    }

    function openCreateForm() {
      if (!guardFormReplacement('create', null)) return;
      state.form = {
        mode: 'create',
        title: '',
        slug: '',
        when_to_use: '',
        body: '',
        slugTouched: false,
        saving: false,
        reloading: false,
        error: '',
        conflict: null,
        notice: '',
        draftToken: nextDraftToken++,
      };
      syncDraftRegistration();
      renderForm();
      var titleInput = formSlot.querySelector('.skill-in-title');
      if (titleInput) titleInput.focus({ preventScroll: true });
    }

    function openEditForm(detail) {
      if (!detail) return;
      if (!guardFormReplacement('edit', detail.id)) return;
      state.form = {
        mode: 'edit',
        id: detail.id,
        base: Object.assign({}, detail),
        expectedVersion: detail.version,
        title: detail.title || '',
        slug: detail.slug || '',
        when_to_use: detail.when_to_use || '',
        body: String(detail.body || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n'),
        slugTouched: true,
        saving: false,
        reloading: false,
        error: '',
        conflict: null,
        notice: '',
        draftToken: nextDraftToken++,
      };
      syncDraftRegistration();
      renderForm();
      var titleInput = formSlot.querySelector('.skill-in-title');
      if (titleInput) titleInput.focus({ preventScroll: true });
    }

    async function reloadLatestForEdit() {
      var f = state.form;
      if (!f || f.mode !== 'edit' || f.id == null || !o.api || f.reloading) return;
      var myGen = state.sessionGen;
      f.reloading = true;
      f.error = '';
      syncFormState();
      try {
        var res = await o.api('GET', '/api/v1/skills/' + encodeURIComponent(f.id));
        if (myGen !== state.sessionGen || state.form !== f) return;
        var latest = res && res.skill;
        if (!latest) throw { message: 'Skill is no longer available.' };
        state.detailCache.set(latest.id, { version: latest.version, skill: latest, loading: false, error: '' });
        f.base = Object.assign({}, latest);
        f.expectedVersion = latest.version;
        f.title = latest.title || '';
        f.slug = latest.slug || '';
        f.when_to_use = latest.when_to_use || '';
        f.body = String(latest.body || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
        f.conflict = null;
        f.notice = 'Reloaded server version v' + latest.version + '.';
        f.error = '';
        f.draftToken = nextDraftToken++;
        syncDraftRegistration();
        syncFormInputs();
        syncFormState();
        refresh({ keepDetail: true });
      } catch (err) {
        if (myGen !== state.sessionGen || state.form !== f) return;
        f.error = formatApiError(err);
        syncFormState();
      } finally {
        if (myGen === state.sessionGen && state.form === f) {
          f.reloading = false;
          syncFormState();
        }
      }
    }

    async function submitForm() {
      var f = state.form;
      if (!f || !o.api || f.saving) return;
      var check = validateSkillFields(f);
      if (!check.ok) {
        var firstKey = Object.keys(check.errors)[0];
        f.error = check.errors[firstKey];
        syncFormState();
        return;
      }
      if (f.mode === 'edit') {
        var patch = buildEditPatch(f.base, f, f.expectedVersion);
        if (!patch) {
          closeForm();
          return;
        }
      }
      var myGen = state.sessionGen;
      var myEpoch = draftEpoch;
      var submittedToken = f.draftToken;
      var targetKey = state.dKey;
      var targetScope = state.scope;
      var targetScopeId = state.scopeId;
      var targetTier = state.tier;
      var targetOnMutate = o.onMutate;
      f.saving = true;
      f.error = '';
      f.notice = '';
      state.mutating++;
      syncFormState();
      try {
        var res;
        if (f.mode === 'create') {
          var payload = Object.assign(skillScopePayload(targetScope, targetScopeId, targetTier), check.normalized);
          res = await o.api('POST', '/api/v1/skills', payload);
        } else {
          res = await o.api('PATCH', '/api/v1/skills/' + encodeURIComponent(f.id), patch);
        }
        if (state.destroyed || myEpoch !== draftEpoch) return;
        if (myGen !== state.sessionGen) {
          var curSaved = getDraft(targetKey);
          if (curSaved && curSaved.draftToken === submittedToken) clearDraft(targetKey);
          if (state.dKey === targetKey && state.form && state.form.draftToken === submittedToken) {
            closeForm({ onlyForm: state.form, restoreFocus: false });
          }
          if (state.dKey === targetKey && state.active) refresh({ keepDetail: true });
          if (targetOnMutate) targetOnMutate(null, { scope: targetScope, scopeId: targetScopeId, tier: targetTier });
          return;
        }
        var saved = res && res.skill;
        var sameForm = state.form === f && f.draftToken === submittedToken;
        if (saved) {
          state.detailCache.set(saved.id, { version: saved.version, skill: saved, loading: false, stale: false, error: '' });
          if (sameForm) {
            if (saved.status && saved.status !== state.statusTab && state.scope === 'org' && !(state.data && state.data.can_curate)) {
              if (o.toast) o.toast('Proposed skill "' + saved.slug + '" for Curator review.', 'ok');
            } else if (saved.status === 'proposed' && state.statusTab !== 'proposed') {
              state.statusTab = 'proposed';
            } else if (saved.status === 'active' && state.statusTab !== 'active') {
              state.statusTab = 'active';
            }
            state.expandedId = saved.id;
          }
        }
        if (sameForm) {
          closeForm({ onlyForm: f });
        } else {
          syncDraftRegistration();
        }
        await refresh({ keepDetail: true });
        if (targetOnMutate) targetOnMutate(state.data, { scope: targetScope, scopeId: targetScopeId, tier: targetTier });
      } catch (err) {
        if (state.destroyed || myEpoch !== draftEpoch || myGen !== state.sessionGen || state.form !== f) return;
        var info = _errInfo(err);
        if (info.code === 'version_conflict') {
          f.conflict = { currentVersion: info.currentVersion != null ? info.currentVersion : null };
        }
        f.error = formatApiError(err);
        syncFormState();
      } finally {
        state.mutating = Math.max(0, state.mutating - 1);
        if (!state.destroyed && myEpoch === draftEpoch && myGen === state.sessionGen && state.form === f) {
          f.saving = false;
          syncFormState();
        }
        if (!state.destroyed && myEpoch === draftEpoch) flushPendingRefresh();
      }
    }

    function syncFormInputs() {
      var formEl = formSlot.querySelector('.skill-form');
      var f = state.form;
      if (!formEl || !f) return;
      var inTitle = formEl.querySelector('.skill-in-title');
      var inSlug = formEl.querySelector('.skill-in-slug');
      var inWhen = formEl.querySelector('.skill-in-when');
      var inBody = formEl.querySelector('.skill-in-body');
      if (inTitle && inTitle.value !== f.title) inTitle.value = f.title;
      if (inSlug && inSlug.value !== f.slug) inSlug.value = f.slug;
      if (inWhen && inWhen.value !== f.when_to_use) inWhen.value = f.when_to_use;
      if (inBody && inBody.value !== f.body) inBody.value = f.body;
    }

    function syncFormState() {
      var formEl = formSlot.querySelector('.skill-form');
      var f = state.form;
      if (!formEl || !f) return;
      var v = validateSkillFields(f);

      function updateCounter(sel, raw, max, trimmed) {
        var el = formEl.querySelector(sel);
        if (!el) return;
        var len = textLength(trimmed ? String(raw || '').trim() : String(raw || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n'));
        el.textContent = len.toLocaleString('en-US') + ' / ' + max.toLocaleString('en-US');
        el.classList.toggle('over', len > max);
      }
      updateCounter('.skill-cnt-title', f.title, LIMITS.title, true);
      updateCounter('.skill-cnt-slug', f.slug, LIMITS.slug, true);
      updateCounter('.skill-cnt-when', f.when_to_use, LIMITS.when_to_use, true);
      updateCounter('.skill-cnt-body', f.body, LIMITS.body, false);

      var slugHint = formEl.querySelector('.skill-slug-hint');
      if (slugHint) {
        var badSlug = !!(f.slug && v.errors.slug);
        slugHint.textContent = badSlug ? v.errors.slug : 'Lowercase letters, digits, and hyphens (2\u201348 chars)';
        slugHint.classList.toggle('error', badSlug);
      }

      var noticeEl = formEl.querySelector('.skill-form-notice');
      if (noticeEl) {
        noticeEl.textContent = f.notice || '';
        noticeEl.hidden = !f.notice;
      }

      var errEl = formEl.querySelector('.skill-form-error');
      var conflictBox = formEl.querySelector('.skill-form-conflict');
      var reloadBtn = formEl.querySelector('.skill-reload-btn');
      if (f.conflict && conflictBox) {
        conflictBox.hidden = false;
        var cMsg = conflictBox.querySelector('.skill-conflict-msg');
        if (cMsg) cMsg.textContent = f.error || formatApiError({ error: 'version_conflict' });
        if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
      } else {
        if (conflictBox) conflictBox.hidden = true;
        if (errEl) {
          errEl.textContent = f.error || '';
          errEl.hidden = !f.error;
        }
      }
      if (reloadBtn) reloadBtn.disabled = !!(f.reloading || f.saving);

      var busy = !!(f.saving || f.reloading);
      var saveBtn = formEl.querySelector('.skill-save-btn');
      var cancelBtn = formEl.querySelector('.skill-cancel-btn');
      if (saveBtn) {
        saveBtn.disabled = busy || !v.ok;
        saveBtn.textContent = f.saving
          ? 'Saving\u2026'
          : (f.mode === 'create'
            ? (state.scope === 'org' && !(state.data && state.data.can_curate) ? 'Propose skill' : 'Create skill')
            : 'Save changes');
      }
      if (cancelBtn) cancelBtn.disabled = busy;
      ['.skill-in-title', '.skill-in-slug', '.skill-in-when', '.skill-in-body'].forEach(function (sel) {
        var inp = formEl.querySelector(sel);
        if (inp) inp.disabled = busy;
      });
    }

    function renderForm() {
      var f = state.form;
      if (!f) {
        formSlot.hidden = true;
        formSlot.replaceChildren();
        return;
      }
      formSlot.hidden = false;
      var inTitle = h(doc, 'input', {
        type: 'text', class: 'skill-in-title', placeholder: 'e.g., Release train checklist', autocomplete: 'off',
      });
      inTitle.value = f.title;
      var inSlug = h(doc, 'input', {
        type: 'text', class: 'skill-in-slug', placeholder: 'e.g., lyra-release-deploy', autocomplete: 'off', spellcheck: 'false',
      });
      inSlug.value = f.slug;
      var inWhen = h(doc, 'input', {
        type: 'text', class: 'skill-in-when', placeholder: 'When should an agent load this skill?', autocomplete: 'off',
      });
      inWhen.value = f.when_to_use;
      var inBody = h(doc, 'textarea', {
        class: 'skill-in-body', rows: 6, placeholder: 'Markdown instructions, steps, and edge cases\u2026',
      });
      inBody.value = f.body;

      function bindField(el, fieldName) {
        el.addEventListener('input', function () {
          if (!state.form) return;
          state.form[fieldName] = el.value;
          state.form.error = '';
          state.form.conflict = null;
          if (fieldName === 'slug') {
            state.form.slugTouched = true;
          } else if (fieldName === 'title' && state.form.mode === 'create' && !state.form.slugTouched) {
            state.form.slug = slugifyTitle(el.value);
            if (inSlug.value !== state.form.slug) inSlug.value = state.form.slug;
          }
          state.form.draftToken = nextDraftToken++;
          syncDraftRegistration();
          syncFormState();
        });
      }
      bindField(inTitle, 'title');
      bindField(inSlug, 'slug');
      bindField(inWhen, 'when_to_use');
      bindField(inBody, 'body');

      var headingText = f.mode === 'create' ? 'New skill' : ('Edit skill \u00b7 ' + (f.base ? f.base.slug : ''));
      var noticeEl = h(doc, 'p', { class: 'skill-form-notice muted', role: 'status', hidden: true });
      var errEl = h(doc, 'p', { class: 'skill-form-error error', role: 'alert', hidden: true });
      var reloadBtn = h(doc, 'button', {
        type: 'button', class: 'ghost skill-reload-btn ctl-face', text: 'Reload latest',
        onclick: function () { reloadLatestForEdit(); },
      });
      var conflictBox = h(doc, 'div', { class: 'skill-form-conflict nb-conflict', role: 'alert', hidden: true },
        h(doc, 'p', { class: 'skill-conflict-msg nb-conflict-msg' }),
        h(doc, 'div', { class: 'nb-conflict-btns' }, reloadBtn));
      var cancelBtn = h(doc, 'button', {
        type: 'button', class: 'ghost skill-cancel-btn ctl-face', text: 'Cancel',
        onclick: function () { closeForm(); },
      });
      var saveBtn = h(doc, 'button', { type: 'submit', class: 'primary skill-save-btn ctl-face' });

      var formEl = h(doc, 'form', {
        class: 'skill-form',
        onsubmit: function (ev) {
          ev.preventDefault();
          submitForm();
        },
      },
        h(doc, 'div', { class: 'skill-form-head' },
          h(doc, 'strong', { class: 'skill-form-title', text: headingText }),
          f.mode === 'edit' && f.expectedVersion != null
            ? h(doc, 'span', { class: 'pill skill-ver tnum', text: 'v' + f.expectedVersion })
            : null),
        h(doc, 'label', { class: 'skill-field' },
          h(doc, 'span', { class: 'skill-field-label' },
            h(doc, 'span', { text: 'Title' }),
            h(doc, 'span', { class: 'skill-cnt-title tnum muted' })),
          inTitle),
        h(doc, 'label', { class: 'skill-field' },
          h(doc, 'span', { class: 'skill-field-label' },
            h(doc, 'span', { text: 'Slug' }),
            h(doc, 'span', { class: 'skill-cnt-slug tnum muted' })),
          inSlug,
          h(doc, 'span', { class: 'skill-slug-hint muted' })),
        h(doc, 'label', { class: 'skill-field' },
          h(doc, 'span', { class: 'skill-field-label' },
            h(doc, 'span', { text: 'When to use' }),
            h(doc, 'span', { class: 'skill-cnt-when tnum muted' })),
          inWhen),
        h(doc, 'label', { class: 'skill-field' },
          h(doc, 'span', { class: 'skill-field-label' },
            h(doc, 'span', { text: 'Body (Markdown)' }),
            h(doc, 'span', { class: 'skill-cnt-body tnum muted' })),
          inBody),
        noticeEl,
        conflictBox,
        errEl,
        h(doc, 'div', { class: 'skill-form-foot' },
          h(doc, 'span', { class: 'muted skill-kb-hint', text: 'Esc to cancel \u00b7 Ctrl/Cmd+Enter to save' }),
          h(doc, 'div', { class: 'skill-form-btns' }, cancelBtn, saveBtn)));

      formEl.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          closeForm();
        } else if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
          ev.preventDefault();
          ev.stopPropagation();
          submitForm();
        }
      });

      formSlot.replaceChildren(formEl);
      syncFormState();
    }

    async function loadDetail(skillId, opts) {
      var cfg = opts || {};
      if (!o.api || skillId == null) return null;
      var cached = state.detailCache.get(skillId);
      if (cached && cached.skill && !cached.stale && !cfg.force && (cfg.expectedVersion == null || cached.version === cfg.expectedVersion)) {
        return cached.skill;
      }
      if (state.detailAbort) {
        state.detailAbort.abort();
        state.detailAbort = null;
        clearAbortedLoadingCache();
      }
      var ac = typeof AbortController === 'function' ? new AbortController() : null;
      state.detailAbort = ac;
      state.detailLoadingId = skillId;
      var mySeq = ++state.detailSeq;
      var myGen = state.sessionGen;
      state.detailCache.set(skillId, {
        version: cfg.expectedVersion || (cached && cached.version) || 0,
        skill: cached && cached.skill ? cached.skill : null,
        loading: true,
        stale: false,
        error: '',
      });
      renderList();
      try {
        var res = await o.api('GET', '/api/v1/skills/' + encodeURIComponent(skillId), undefined,
          ac ? { signal: ac.signal } : undefined);
        if (myGen !== state.sessionGen || mySeq !== state.detailSeq) return null;
        if (state.detailAbort === ac) { state.detailAbort = null; state.detailLoadingId = null; }
        var sk = res && res.skill;
        if (sk) {
          state.detailCache.set(skillId, { version: sk.version, skill: sk, loading: false, stale: false, error: '' });
          invalidateStaleConfirm(sk.id, sk.version, false);
        } else {
          state.detailCache.delete(skillId);
        }
        renderList();
        return sk || null;
      } catch (err) {
        if (err && err.name === 'AbortError') {
          if (myGen === state.sessionGen && mySeq === state.detailSeq) {
            if (state.detailAbort === ac) state.detailAbort = null;
            clearAbortedLoadingCache();
          }
          return null;
        }
        if (myGen !== state.sessionGen || mySeq !== state.detailSeq) return null;
        if (state.detailAbort === ac) { state.detailAbort = null; state.detailLoadingId = null; }
        state.detailCache.set(skillId, {
          version: (cached && cached.version) || 0,
          skill: cached && cached.skill ? cached.skill : null,
          loading: false,
          stale: false,
          error: formatApiError(err),
        });
        renderList();
        return null;
      }
    }

    function toggleCard(skill) {
      if (state.expandedId === skill.id) {
        state.expandedId = null;
        if (state.confirmAction && state.confirmAction.id === skill.id) state.confirmAction = null;
        renderList();
        return;
      }
      state.expandedId = skill.id;
      state.confirmAction = null;
      state.cardErrors.delete(skill.id);
      renderList();
      loadDetail(skill.id, { expectedVersion: skill.version });
    }

    async function runCardAction(skill, action, expectedVersion) {
      if (!o.api || !skill || state.busyIds.has(skill.id)) return;
      var myGen = state.sessionGen;
      state.busyIds.add(skill.id);
      state.confirmAction = null;
      state.cardErrors.delete(skill.id);
      state.mutating++;
      renderList();
      try {
        var evVer = expectedVersion != null
          ? expectedVersion
          : (state.detailCache.get(skill.id) && state.detailCache.get(skill.id).skill
            ? state.detailCache.get(skill.id).skill.version
            : skill.version);
        var res;
        if (action === 'delete') {
          res = await o.api('DELETE', '/api/v1/skills/' + encodeURIComponent(skill.id) + '?expected_version=' + encodeURIComponent(evVer));
        } else {
          res = await o.api('POST', '/api/v1/skills/' + encodeURIComponent(skill.id) + '/' + action, { expected_version: evVer });
        }
        if (myGen !== state.sessionGen) return;
        if (action === 'delete' || action === 'reject' || (res && res.removed)) {
          state.detailCache.delete(skill.id);
          if (state.expandedId === skill.id) state.expandedId = null;
        } else if (res && res.skill) {
          state.detailCache.set(skill.id, { version: res.skill.version, skill: res.skill, loading: false, error: '' });
          if (res.skill.status !== state.statusTab && state.expandedId === skill.id) state.expandedId = null;
        }
        await refresh();
        if (o.onMutate) o.onMutate(state.data);
      } catch (err) {
        if (myGen !== state.sessionGen) return;
        var info = _errInfo(err);
        state.cardErrors.set(skill.id, formatApiError(err));
        if (info.code === 'version_conflict' || info.code === 'skill_status') {
          await refresh({ keepDetail: true });
          if (state.expandedId === skill.id) loadDetail(skill.id, { force: true });
        }
      } finally {
        state.busyIds.delete(skill.id);
        state.mutating = Math.max(0, state.mutating - 1);
        if (myGen === state.sessionGen) renderList();
        flushPendingRefresh();
      }
    }

    function cardPermissions(skill, detail) {
      var listData = state.data || {};
      var curate = !!listData.can_curate;
      var write = !!listData.can_write;
      var vid = viewerId();
      var aid = detail && detail.author_id != null ? detail.author_id : skill.author_id;
      var own = write && vid != null && aid != null && Number(aid) === Number(vid);
      var st = (detail && detail.status) || skill.status || 'active';
      var isOwner = viewerIsOwner();
      return {
        canEdit: curate || (own && (state.scope === 'project' || st === 'proposed')),
        canArchive: st === 'active' && (curate || (own && state.scope === 'project')),
        canRestore: st === 'archived' && curate,
        canDecide: st === 'proposed' && curate,
        canDelete: isOwner || (own && st === 'proposed'),
      };
    }

    function buildCardDetail(skill) {
      var detailId = 'skill-detail-' + state.scope + '-' + skill.id;
      var cached = state.detailCache.get(skill.id);
      var detail = cached && cached.skill;
      var loading = !!(cached && cached.loading);
      var err = cached && cached.error;
      var actErr = state.cardErrors.get(skill.id) || '';
      var busy = state.busyIds.has(skill.id);
      var confirming = state.confirmAction && state.confirmAction.id === skill.id ? state.confirmAction.action : null;

      var wrap = h(doc, 'div', { class: 'skill-card-detail', id: detailId });
      if (loading && !detail) {
        wrap.append(h(doc, 'p', { class: 'skill-detail-loading muted', role: 'status', text: 'Loading skill\u2026' }));
        return wrap;
      }
      if (err && !detail) {
        wrap.append(h(doc, 'p', { class: 'skill-card-error error', role: 'alert', text: err }),
          h(doc, 'button', {
            type: 'button', class: 'quiet ctl-face', text: 'Retry',
            onclick: function () { loadDetail(skill.id, { force: true }); },
          }));
        return wrap;
      }
      if (!detail) return wrap;

      var bodyBox = h(doc, 'div', { class: 'skill-body msg-body' });
      bodyBox.append(renderMarkdownDom(doc, detail.body || '', o.renderMarkdown));
      wrap.append(bodyBox);

      var author = resolvePerson(detail.author);
      var ts = detail.updated_at || detail.created_at;
      var meta = h(doc, 'span', { class: 'skill-meta muted', title: mkFullTime(ts) },
        mkAvatar(author, 'xs'),
        h(doc, 'span', { class: 'skill-author', text: author.display_name || author.handle || 'Unknown' }),
        detail.version > 1 ? h(doc, 'span', { text: '\u00b7 updated' }) : null,
        mkAgo(ts, ''));

      var perms = cardPermissions(skill, detail);
      var actions = h(doc, 'div', { class: 'skill-actions' });
      var confirmingVer = (state.confirmAction && state.confirmAction.id === skill.id) ? state.confirmAction.expectedVersion : null;
      var currentVer = detail.version != null ? detail.version : skill.version;
      if (confirming) {
        actions.append(
          h(doc, 'span', { class: 'skill-confirm-label', text: confirming === 'reject' ? 'Reject proposal?' : 'Delete permanently?' }),
          h(doc, 'button', {
            type: 'button', class: 'danger skill-confirm-yes ctl-face is-compact', disabled: busy,
            text: confirming === 'reject' ? 'Reject' : 'Delete',
            onclick: function () { runCardAction(skill, confirming, confirmingVer); },
          }),
          h(doc, 'button', {
            type: 'button', class: 'ghost skill-confirm-no ctl-face is-compact', disabled: busy, text: 'Cancel',
            onclick: function () {
              state.confirmAction = null;
              renderList();
              var origBtn = listEl.querySelector('.skill-card[data-skill-id="' + skill.id + '"] .skill-act-' + confirming);
              if (origBtn) origBtn.focus({ preventScroll: true });
            },
          }));
      } else {
        if (perms.canDecide) {
          actions.append(
            h(doc, 'button', {
              type: 'button', class: 'primary skill-act-approve ctl-face is-compact', disabled: busy, text: 'Approve',
              onclick: function () { runCardAction(skill, 'approve', currentVer); },
            }),
            h(doc, 'button', {
              type: 'button', class: 'ghost skill-act-reject ctl-face is-compact', disabled: busy, text: 'Reject',
              onclick: function () {
                state.confirmAction = { id: skill.id, action: 'reject', expectedVersion: currentVer };
                renderList();
                var yesBtn = listEl.querySelector('.skill-card[data-skill-id="' + skill.id + '"] .skill-confirm-no');
                if (yesBtn) yesBtn.focus({ preventScroll: true });
              },
            }));
        }
        if (perms.canEdit) {
          actions.append(h(doc, 'button', {
            type: 'button', class: 'ghost skill-act-edit ctl-face is-compact', disabled: busy, text: 'Edit',
            onclick: function () { openEditForm(detail); },
          }));
        }
        if (perms.canArchive) {
          actions.append(h(doc, 'button', {
            type: 'button', class: 'ghost skill-act-archive ctl-face is-compact', disabled: busy, text: 'Archive',
            onclick: function () { runCardAction(skill, 'archive', currentVer); },
          }));
        }
        if (perms.canRestore) {
          actions.append(h(doc, 'button', {
            type: 'button', class: 'ghost skill-act-restore ctl-face is-compact', disabled: busy, text: 'Restore',
            onclick: function () { runCardAction(skill, 'restore', currentVer); },
          }));
        }
        if (perms.canDelete) {
          actions.append(h(doc, 'button', {
            type: 'button', class: 'ghost skill-act-delete ctl-face is-compact', disabled: busy, text: 'Delete',
            onclick: function () {
              state.confirmAction = { id: skill.id, action: 'delete', expectedVersion: currentVer };
              renderList();
              var noBtn = listEl.querySelector('.skill-card[data-skill-id="' + skill.id + '"] .skill-confirm-no');
              if (noBtn) noBtn.focus({ preventScroll: true });
            },
          }));
        }
      }

      if (actErr) wrap.append(h(doc, 'p', { class: 'skill-card-error error', role: 'alert', text: actErr }));
      wrap.append(h(doc, 'div', { class: 'skill-detail-foot' }, meta, actions));
      return wrap;
    }

    function cardSignature(skill) {
      var expanded = state.expandedId === skill.id;
      var cached = expanded ? state.detailCache.get(skill.id) : null;
      var conf = (state.confirmAction && state.confirmAction.id === skill.id)
        ? (state.confirmAction.action + ':' + state.confirmAction.expectedVersion)
        : '';
      return [
        skill.version,
        skill.status,
        skill.title,
        skill.slug,
        skill.when_to_use,
        expanded ? 1 : 0,
        cached ? (cached.loading ? 'L' : (cached.error || String(cached.version))) : '',
        cached && cached.skill ? 1 : 0,
        state.busyIds.has(skill.id) ? 1 : 0,
        conf,
        state.cardErrors.get(skill.id) || '',
      ].join('|');
    }

    function buildCard(skill) {
      var expanded = state.expandedId === skill.id;
      var detailId = 'skill-detail-' + state.scope + '-' + skill.id;
      var stPill = skill.status === 'proposed'
        ? h(doc, 'span', { class: 'pill warn skill-state', text: 'Proposed' })
        : (skill.status === 'archived' ? h(doc, 'span', { class: 'pill muted skill-state', text: 'Archived' }) : null);

      var headBtn = h(doc, 'button', {
        type: 'button',
        class: 'skill-card-head',
        'aria-expanded': String(expanded),
        'aria-controls': detailId,
        onclick: function () { toggleCard(skill); },
      },
        h(doc, 'span', { class: 'skill-card-top' },
          svgChevron(doc),
          h(doc, 'span', { class: 'skill-card-title', text: skill.title }),
          h(doc, 'code', { class: 'skill-slug', text: skill.slug }),
          h(doc, 'span', { class: 'pill skill-ver tnum', text: 'v' + skill.version }),
          stPill),
        h(doc, 'span', { class: 'skill-when' },
          h(doc, 'span', { class: 'skill-when-label', text: 'When:' }),
          ' ',
          skill.when_to_use));

      var li = h(doc, 'li', {
        class: 'skill-card' + (expanded ? ' is-open' : '') + (skill.status === 'proposed' ? ' is-proposed' : '')
          + (skill.status === 'archived' ? ' is-archived' : ''),
        'data-skill-id': String(skill.id),
        'data-skill-slug': skill.slug,
      }, headBtn);

      if (expanded) li.append(buildCardDetail(skill));
      li.addEventListener('keydown', function (ev) {
        if (ev.key !== 'Escape') return;
        if (state.expandedId !== skill.id) return;
        ev.preventDefault();
        ev.stopPropagation();
        var cardSel = '.skill-card[data-skill-id="' + skill.id + '"]';
        if (state.confirmAction && state.confirmAction.id === skill.id) {
          var act = state.confirmAction.action;
          state.confirmAction = null;
          renderList();
          var freshCard = listEl.querySelector(cardSel);
          var orig = freshCard && (freshCard.querySelector('.skill-act-' + act) || freshCard.querySelector('.skill-card-head'));
          if (orig) orig.focus({ preventScroll: true });
          return;
        }
        state.expandedId = null;
        renderList();
        var head = listEl.querySelector(cardSel + ' .skill-card-head');
        if (head) head.focus({ preventScroll: true });
      });
      return li;
    }

    function renderList() {
      var data = state.data;
      var statusMatches = !!(data && state.loadedStatus === state.statusTab);
      if (!statusMatches) {
        listEl.replaceChildren();
        listEl.hidden = true;
        emptyEl.hidden = !!state.error;
        if (!state.error) emptyEl.textContent = 'Loading skills\u2026';
        return;
      }
      var skills = (data && Array.isArray(data.skills)) ? data.skills : [];
      var existing = new Map();
      Array.prototype.slice.call(listEl.children).forEach(function (node) {
        if (node.dataset && node.dataset.skillId) existing.set(node.dataset.skillId, node);
      });

      var nextNodes = [];
      skills.forEach(function (skill) {
        var key = String(skill.id);
        var sig = cardSignature(skill);
        var prev = existing.get(key);
        if (prev && prev.dataset.skSig === sig) {
          nextNodes.push(prev);
        } else {
          var fresh = buildCard(skill);
          fresh.dataset.skSig = sig;
          nextNodes.push(fresh);
        }
      });

      var keep = new Set(nextNodes);
      Array.prototype.slice.call(listEl.children).forEach(function (ch) {
        if (!keep.has(ch)) listEl.removeChild(ch);
      });
      var cursor = listEl.firstChild;
      nextNodes.forEach(function (node) {
        if (node === cursor) cursor = cursor.nextSibling;
        else listEl.insertBefore(node, cursor);
      });

      listEl.hidden = skills.length === 0;
      if (skills.length === 0 && (data || !state.error)) {
        emptyEl.hidden = false;
        if (!data) emptyEl.textContent = 'Loading skills\u2026';
        else if (state.q.trim()) emptyEl.textContent = 'No skills matching "' + state.q.trim() + '".';
        else if (state.statusTab === 'proposed') emptyEl.textContent = 'No proposed skills pending review.';
        else if (state.statusTab === 'archived') emptyEl.textContent = 'No archived skills.';
        else emptyEl.textContent = 'No active skills yet.';
      } else {
        emptyEl.hidden = true;
      }
    }

    function renderBarAndStatus() {
      var data = state.data;
      usageEl.replaceChildren();
      if (!data && !state.error) {
        usageEl.append(h(doc, 'span', { class: 'muted skill-loading-lbl', role: 'status', text: 'Loading skills\u2026' }));
      } else if (data) {
        var used = Number(data.used) || 0;
        var cap = Number(data.cap) || CAPS[state.scope] || 25;
        var pct = cap ? (used * 100 / cap) : 0;
        var label = used + ' / ' + cap + ' active';
        usageEl.append(mkMeter('', pct, label, { inline: true, cls: meterTone(used, cap), ariaLabel: label }));
      }

      if (data) {
        var canWrite = !!data.can_write;
        var canCurate = !!data.can_curate;
        var atCap = (Number(data.used) || 0) >= (Number(data.cap) || CAPS[state.scope] || 25);
        var createsActive = state.scope !== 'org' || canCurate;
        newBtn.hidden = !canWrite;
        newBtn.disabled = !!(atCap && createsActive);
        if (atCap && createsActive) newBtn.setAttribute('data-tip', 'Active skill cap reached: archive a skill first.');
        else newBtn.removeAttribute('data-tip');

        var adminTabs = canSeeAdminTabs();
        statusTabs.proposed.hidden = !adminTabs;
        statusTabs.archived.hidden = !adminTabs;
        if (!adminTabs && state.statusTab !== 'active') state.statusTab = 'active';
      }

      ['active', 'proposed', 'archived'].forEach(function (k) {
        var sel = state.statusTab === k;
        statusTabs[k].setAttribute('aria-selected', String(sel));
        statusTabs[k].setAttribute('tabindex', sel ? '0' : '-1');
      });

      var queryMatches = !!(data && state.loadedStatus === state.statusTab && state.loadedQ === String(state.q || '').trim());
      var pCount = (state.statusTab === 'proposed' && queryMatches && !String(state.q || '').trim())
        ? data.skills.length
        : state.proposedCount;
      if (pCount && pCount > 0 && !statusTabs.proposed.hidden) {
        propBadge.textContent = String(pCount);
        propBadge.hidden = false;
      } else {
        propBadge.hidden = true;
      }

      if (state.error) {
        statusBanner.hidden = false;
        statusBanner.replaceChildren(
          h(doc, 'span', { text: state.error + ' ' }),
          h(doc, 'button', {
            type: 'button', class: 'quiet skill-retry-btn ctl-face', disabled: state.loading, text: 'Retry',
            onclick: function () { refresh(); },
          }));
      } else {
        statusBanner.hidden = true;
        statusBanner.replaceChildren();
      }
    }

    function render() {
      renderBarAndStatus();
      renderList();
    }

    function setStatusTab(next, opts) {
      if (next !== 'active' && next !== 'proposed' && next !== 'archived') return;
      if (state.statusTab === next) return;
      state.statusTab = next;
      state.expandedId = null;
      state.confirmAction = null;
      state.dirty = true;
      state.dirtyGen++;
      render();
      if (opts && opts.focus) statusTabs[next].focus({ preventScroll: true });
      refresh();
    }

    async function refreshProposedCount(myGen) {
      if (!o.api || !state.active || !canSeeAdminTabs() || state.scope !== 'org') return;
      if (state.statusTab === 'proposed') return;
      if (state.propAbort) state.propAbort.abort();
      var ac = typeof AbortController === 'function' ? new AbortController() : null;
      state.propAbort = ac;
      var seq = ++state.propSeq;
      try {
        var res = await o.api('GET', skillsQueryPath({
          scope: state.scope, scopeId: state.scopeId, tier: state.tier, status: 'proposed',
        }), undefined, ac ? { signal: ac.signal } : undefined);
        if (myGen !== state.sessionGen || seq !== state.propSeq) return;
        if (state.propAbort === ac) state.propAbort = null;
        state.proposedCount = res && Array.isArray(res.skills) ? res.skills.length : 0;
        renderBarAndStatus();
        if (o.onData && state.data) o.onData({ data: state.data, proposedCount: state.proposedCount });
      } catch (_e) {
        if (state.propAbort === ac) state.propAbort = null;
      }
    }

    function flushPendingRefresh() {
      if (state.pendingRefresh && state.mutating === 0 && state.active) {
        state.pendingRefresh = false;
        refresh({ keepDetail: true });
      }
    }

    async function refresh(opts) {
      var cfg = opts || {};
      if (!o.api) return null;
      if (state.listAbort) state.listAbort.abort();
      var ac = typeof AbortController === 'function' ? new AbortController() : null;
      var reqStatus = state.statusTab;
      var reqQ = String(state.q || '').trim();
      var reqKey = reqStatus + '\0' + reqQ;
      var startDirtyGen = ++state.dirtyGen;
      state.listAbort = ac;
      state.inflightKey = reqKey;
      var mySeq = ++state.listSeq;
      var myGen = state.sessionGen;
      state.loading = true;
      if (!state.data || state.error) renderBarAndStatus();
      try {
        var path = skillsQueryPath({
          scope: state.scope, scopeId: state.scopeId, tier: state.tier, status: reqStatus, q: reqQ,
        });
        var res = await o.api('GET', path, undefined, ac ? { signal: ac.signal } : undefined);
        if (myGen !== state.sessionGen || mySeq !== state.listSeq) return null;
        if (state.listAbort === ac) { state.listAbort = null; state.inflightKey = ''; }
        state.data = res;
        state.loadedStatus = reqStatus;
        state.loadedQ = reqQ;
        state.error = '';
        state.loading = false;
        if (startDirtyGen === state.dirtyGen) state.dirty = false;
        if (reqStatus === 'proposed' && !reqQ && res && Array.isArray(res.skills)) {
          state.proposedCount = res.skills.length;
        }
        // Invalidate stale confirmation and cached detail if server version bumped.
        var expandedSkill = null;
        if (state.confirmAction) {
          var confSkill = (res && Array.isArray(res.skills))
            ? res.skills.find(function (item) { return Number(item.id) === Number(state.confirmAction.id); })
            : null;
          invalidateStaleConfirm(state.confirmAction.id, confSkill ? confSkill.version : null, !confSkill);
        }
        if (res && Array.isArray(res.skills)) {
          res.skills.forEach(function (sk) {
            var cached = state.detailCache.get(sk.id);
            if (cached && cached.skill && (cached.version !== sk.version || cached.stale)) {
              state.detailCache.delete(sk.id);
              if (state.expandedId === sk.id) expandedSkill = sk;
            } else if (state.expandedId === sk.id && (!cached || !cached.skill)) {
              if (cached) state.detailCache.delete(sk.id);
              expandedSkill = sk;
            }
          });
        }
        render();
        if (o.onData) o.onData({ data: state.data, proposedCount: state.proposedCount });
        if (state.data && state.data.can_curate && state.scope === 'org' && state.statusTab !== 'proposed') {
          refreshProposedCount(myGen);
        }
        if (expandedSkill && cfg.keepDetail !== false) {
          loadDetail(expandedSkill.id, { expectedVersion: expandedSkill.version, force: true });
        }
        return res;
      } catch (err) {
        if (err && err.name === 'AbortError') {
          if (myGen === state.sessionGen && mySeq === state.listSeq) {
            if (state.listAbort === ac) { state.listAbort = null; state.inflightKey = ''; }
            state.loading = false;
            state.dirty = true;
            state.dirtyGen++;
          }
          return null;
        }
        if (myGen !== state.sessionGen || mySeq !== state.listSeq) return null;
        if (state.listAbort === ac) { state.listAbort = null; state.inflightKey = ''; }
        state.loading = false;
        state.dirty = true;
        state.dirtyGen++;
        state.error = formatApiError(err);
        render();
        return null;
      }
    }

    function abortRequests() {
      if (state.listAbort) {
        state.listAbort.abort();
        state.listAbort = null;
        state.loading = false;
        state.inflightKey = '';
        state.dirty = true;
        state.dirtyGen++;
      }
      if (state.propAbort) { state.propAbort.abort(); state.propAbort = null; }
      if (state.detailAbort) {
        state.detailAbort.abort();
        state.detailAbort = null;
        clearAbortedLoadingCache();
      }
      if (state.searchTimer) {
        win.clearTimeout(state.searchTimer);
        state.searchTimer = null;
        state.q = searchInput.value;
        state.dirty = true;
        state.dirtyGen++;
      }
      if (state.sseTimer) {
        win.clearTimeout(state.sseTimer);
        state.sseTimer = null;
        state.dirty = true;
        state.dirtyGen++;
      }
    }

    function activate() {
      state.active = true;
      ensureDialogWatch();
      if (isHiddenOrClosed()) return;
      var qKey = currentQueryKey();
      var queryMatches = !!(state.data && state.loadedStatus === state.statusTab && state.loadedQ === String(state.q || '').trim());
      if (state.dirty || !queryMatches) {
        if (!(state.loading && state.inflightKey === qKey)) refresh({ keepDetail: true });
        return;
      }
      if (state.expandedId != null && state.data && Array.isArray(state.data.skills)) {
        var expandedSkill = state.data.skills.find(function (sk) { return Number(sk.id) === Number(state.expandedId); });
        if (expandedSkill) {
          var cached = state.detailCache.get(expandedSkill.id);
          var needsDetail = !cached || !cached.skill || cached.stale || cached.version !== expandedSkill.version;
          if (needsDetail && !(state.detailAbort && state.detailLoadingId === expandedSkill.id)) {
            loadDetail(expandedSkill.id, { expectedVersion: expandedSkill.version, force: !!(cached && cached.stale) });
          }
        }
      }
    }

    function deactivate() {
      state.active = false;
      abortRequests();
    }

    function updateScope(scope, scopeId, tier) {
      var nextKey = scopeKey(scope || 'org', scopeId, tier);
      if (nextKey === state.dKey) return;
      syncDraftRegistration();
      state.sessionGen++;
      abortRequests();
      state.scope = scope || 'org';
      state.scopeId = scopeId != null ? scopeId : null;
      state.tier = tier || (state.scope === 'charter' ? 'senator' : null);
      state.dKey = nextKey;
      state.statusTab = 'active';
      state.q = '';
      searchInput.value = '';
      searchClear.hidden = true;
      state.loadedStatus = null;
      state.loadedQ = '';
      state.inflightKey = '';
      state.data = null;
      state.proposedCount = null;
      state.error = '';
      state.loading = false;
      state.dirty = true;
      state.dirtyGen++;
      state.expandedId = null;
      state.detailCache.clear();
      state.detailLoadingId = null;
      var savedDraft = getDraft(nextKey);
      state.form = savedDraft ? Object.assign({}, savedDraft, {
        base: savedDraft.base ? Object.assign({}, savedDraft.base) : null,
        saving: false,
        reloading: false,
      }) : null;
      state.confirmAction = null;
      state.cardErrors.clear();
      state.busyIds.clear();
      state.pendingRefresh = false;
      renderForm();
      render();
      if (state.active) refresh();
    }

    function onSkillEvent(d) {
      if (!d || d.scope !== state.scope) return;
      if ((state.scope === 'project' || state.scope === 'agent') && Number(d.scope_id) !== Number(state.scopeId)) return;
      ensureDialogWatch();
      if (state.form && state.form.mode === 'edit' && Number(state.form.id) === Number(d.id)
          && d.version != null && Number(d.version) !== Number(state.form.expectedVersion)) {
        state.form.notice = 'Updated elsewhere (v' + d.version + '). Reload latest or save to review conflicts.';
        syncFormState();
      }
      var removed = d.action === 'delete' || d.action === 'deleted'
        || d.action === 'reject' || d.action === 'rejected'
        || d.action === 'archive' || d.action === 'archived';
      var confirmChanged = invalidateStaleConfirm(d.id, d.version, removed);
      if (isHiddenOrClosed() || !state.active) {
        state.dirty = true;
        state.dirtyGen++;
        return;
      }
      if (confirmChanged) renderList();
      if (state.mutating > 0) {
        state.pendingRefresh = true;
        return;
      }
      if (state.sseTimer) win.clearTimeout(state.sseTimer);
      var myGen = state.sessionGen;
      state.sseTimer = win.setTimeout(function () {
        state.sseTimer = null;
        if (myGen === state.sessionGen && state.active) refresh({ keepDetail: true });
      }, SSE_DEBOUNCE_MS);
    }

    function destroy() {
      state.destroyed = true;
      state.sessionGen++;
      stopDialogWatch();
      abortRequests();
      clearDraft(state.dKey);
      activeMounts.delete(handle);
      host.replaceChildren();
    }

    var handle = {
      el: section,
      activate: activate,
      deactivate: deactivate,
      refresh: refresh,
      updateScope: updateScope,
      hasDraft: function () { return !!getDraft(state.dKey); },
      getData: function () { return state.data; },
      destroy: destroy,
      _onEvent: onSkillEvent,
    };

    activeMounts.add(handle);
    render();
    return handle;
  }

  function onEvent(d) {
    Array.from(activeMounts).forEach(function (inst) {
      if (!inst.el || !inst.el.isConnected) {
        activeMounts.delete(inst);
        return;
      }
      inst._onEvent(d);
    });
  }

  root.LyraSkills = {
    CAPS: CAPS,
    LIMITS: LIMITS,
    SLUG_RE: SLUG_RE,
    textLength: textLength,
    scopeKey: scopeKey,
    slugifyTitle: slugifyTitle,
    skillsQueryPath: skillsQueryPath,
    skillScopePayload: skillScopePayload,
    validateSkillFields: validateSkillFields,
    buildEditPatch: buildEditPatch,
    formatApiError: formatApiError,
    hasUnsavedDrafts: hasUnsavedDrafts,
    clearAllDrafts: clearAllDrafts,
    getDraft: getDraft,
    setDraft: setDraft,
    clearDraft: clearDraft,
    onEvent: onEvent,
    mountSkills: mountSkills,
  };
})(typeof window !== 'undefined' ? window : globalThis);
