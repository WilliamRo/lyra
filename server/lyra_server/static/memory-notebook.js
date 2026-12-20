// Lyra memory-notebook.js: Reusable entry-list notebook component (Task #175, Task #184).
// Shared across SPQR Memory (#org-memory-dialog + Senate), Project Memory, Senator Memory, and Agent Memory.
// Zero HTML sinks (DOM API only); pure helpers exported on LyraMemoryNotebook for engine/DOM tests.
(function (root) {
  'use strict';

  var ENTRY_MAX = 300;
  var PAGE_SIZE = (root.LyraBoard && root.LyraBoard.LIST_PAGE_SIZE) || 10;
  var CAPS = { org: 6000, project: 3000, charter: 4000, agent: 2500 };
  var ROLE_TIERS = ['senator'];
  var TIER_LABELS = { senator: 'Senator' };
  var CC_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/;
  var drafts = new Map();
  var draftEpoch = 0;
  var draftListeners = new Set();

  function textLength(raw) {
    return Array.from(String(raw == null ? '' : raw)).length;
  }

  function normalizeBody(raw) {
    return String(raw == null ? '' : raw).trim().replace(/\s+/g, ' ');
  }

  function hasControlChars(raw) {
    return CC_RE.test(String(raw == null ? '' : raw));
  }

  function meterTone(used, cap) {
    if (!cap || cap <= 0) return 'accent';
    if (used >= cap) return 'bad';
    var pct = (used * 100) / cap;
    return pct >= 95 ? 'bad' : pct >= 80 ? 'warn' : 'accent';
  }

  function splitOverMax(text, maxLen) {
    var out = [];
    var rest = Array.from(String(text || '').trim());
    while (rest.length > maxLen) {
      var slice = rest.slice(0, maxLen + 1).join('');
      var cut = -1;
      var rx = /[.!?;](?=\s|$)|[\u3002\uFF01\uFF1F]/g;
      var m;
      while ((m = rx.exec(slice)) !== null) {
        var cpEnd = Array.from(slice.slice(0, m.index + 1)).length;
        if (cpEnd > 0 && cpEnd <= maxLen) cut = cpEnd;
      }
      if (cut <= 0) {
        var chars = rest.slice(0, maxLen + 1);
        for (var i = chars.length - 1; i > 0; i--) {
          if (/\s/.test(chars[i])) { cut = i; break; }
        }
      }
      if (cut <= 0) cut = maxLen;
      var piece = rest.slice(0, cut).join('').trim();
      if (piece) out.push(piece);
      rest = Array.from(rest.slice(cut).join('').trim());
    }
    var tail = rest.join('').trim();
    if (tail) out.push(tail);
    return out;
  }

  function splitPasteText(raw, maxLen) {
    var limit = maxLen || ENTRY_MAX;
    var text = String(raw == null ? '' : raw).replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/g, ' ');
    var lines = text.split('\n');
    var blocks = [];
    var cur = [];
    function flush() {
      if (!cur.length) return;
      var joined = cur.join(' ').trim().replace(/\s+/g, ' ');
      if (joined) blocks.push(joined);
      cur.length = 0;
    }
    lines.forEach(function (line) {
      if (!line.trim()) { flush(); return; }
      var heading = line.match(/^\s{0,3}#{1,6}\s+(.*)$/);
      if (heading) {
        flush();
        var hText = heading[1].trim().replace(/\s+/g, ' ');
        if (hText) blocks.push(hText);
        return;
      }
      var item = line.match(/^\s*(?:[-*+]|\d+[.)])\s+(.*)$/);
      if (item) {
        flush();
        if (item[1].trim()) cur.push(item[1].trim());
        return;
      }
      cur.push(line.trim());
    });
    flush();
    var entries = [];
    blocks.forEach(function (block) {
      if (textLength(block) <= limit) entries.push(block);
      else splitOverMax(block, limit).forEach(function (chunk) { entries.push(chunk); });
    });
    return entries;
  }

  function editorHintText(scope, tier, projectPmName) {
    if (scope === 'charter') {
      return 'Read-only. The Owner, Consuls, and Senators curate Senator memory.';
    }
    if (scope === 'agent') return 'Private personal memory visible only to this agent and the Owner.';
    if (scope === 'org') return 'Read-only. Only the Owner and Consuls curate SPQR memory.';
    return projectPmName
      ? 'Read-only. To change a note, ask the PM (' + projectPmName + ') in the project chat.'
      : 'Read-only. To change a note, ask in the project chat.';
  }

  function draftKey(scope, scopeId, tier) {
    if (scope === 'charter') return 'charter:' + (tier || 'senator');
    if (scope === 'agent') return 'agent:' + String(scopeId);
    if (scope === 'project') return 'project:' + String(scopeId);
    return 'org';
  }

  function notifyDraftChange(key) {
    draftListeners.forEach(function (fn) {
      try { fn(key); } catch (_e) { /* keep isolating listener failures */ }
    });
  }

  function getDraft(key) { return drafts.get(key) || null; }

  function setDraft(key, value) {
    if (!value) drafts.delete(key);
    else drafts.set(key, value);
    notifyDraftChange(key);
  }

  function clearDraft(key) {
    if (drafts.delete(key)) notifyDraftChange(key);
  }

  function hasUnsavedDrafts() {
    var dirty = false;
    drafts.forEach(function (d) {
      if (!d) return;
      if (d.mode === 'add' && String(d.text || '').trim()) dirty = true;
      if (d.mode === 'edit' && normalizeBody(d.text) !== normalizeBody(d.baseBody)) dirty = true;
    });
    return dirty || !!(root.LyraSkills && root.LyraSkills.hasUnsavedDrafts && root.LyraSkills.hasUnsavedDrafts());
  }

  function clearAllDrafts() {
    draftEpoch++;
    if (root.LyraSkills && root.LyraSkills.clearAllDrafts) root.LyraSkills.clearAllDrafts();
    if (!drafts.size) return;
    drafts.clear();
    notifyDraftChange(null);
  }

  function onDraftChange(fn) {
    if (typeof fn !== 'function') return function () {};
    draftListeners.add(fn);
    return function () { draftListeners.delete(fn); };
  }

  function reconcileRemoteUpdate(draftState, entries) {
    if (!draftState || draftState.mode !== 'edit') return { removed: false, changedElsewhere: false, latest: null };
    var latest = (entries || []).find(function (e) { return e.id === draftState.id; }) || null;
    if (!latest) return { removed: true, changedElsewhere: true, latest: null };
    var changed = latest.version !== draftState.baseVersion || latest.body !== draftState.baseBody;
    return { removed: false, changedElsewhere: changed, latest: latest };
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

  function fallbackIcon(doc, name, size) {
    var ns = 'http://www.w3.org/2000/svg';
    var svg = doc.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size || 14));
    svg.setAttribute('height', String(size || 14));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = doc.createElementNS(ns, 'path');
    p.setAttribute('d', name === 'plus' ? 'M12 5.5v13M5.5 12h13' : 'M9 6l6 6-6 6');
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

  function notebookPath(scope, scopeId, tier) {
    if (scope === 'charter') return '/api/v1/memory?scope=charter&tier=' + encodeURIComponent(tier || 'senator');
    if (scope === 'agent') return '/api/v1/memory?scope=agent&agent_id=' + encodeURIComponent(scopeId);
    if (scope === 'project') return '/api/v1/memory?scope=project&id=' + encodeURIComponent(scopeId);
    return '/api/v1/memory?scope=org';
  }

  function mountNotebook(host, opts) {
    var doc = host.ownerDocument || document;
    var o = Object.assign({
      scope: 'org', scopeId: null, tier: null, title: 'Notes', mode: 'read',
      collapsible: false, collapsed: false, projectId: null, projectPmName: '',
      emptyText: 'No notes yet.', loadingText: '', editorHint: '',
      listId: null, statusId: null, viewerId: null, viewerIsOwner: null, skills: true,
      makeEl: null, icon: null, avatar: null, meter: null, agoNode: null, fullTime: null,
      lookupPerson: null, api: null, copyText: null, toast: null, renderMarkdown: null,
      onToggle: null, onData: null, onMutate: null, onRetry: null,
    }, opts || {});

    var dKey = draftKey(o.scope, o.scopeId, o.tier);
    var state = {
      data: null,
      loading: false,
      error: false,
      request: null,
      seq: 0,
      destroyed: false,
      savingKeys: new Set(),
      confirmDeleteId: null,
      busyIds: new Set(),
      collapsed: !!o.collapsed,
      hasRows: false,
      pendingJumpId: null,
      page: 1,
      layer: 'memory',
    };

    function isSaving() {
      return state.savingKeys.has(dKey);
    }

    var mkIcon = o.icon || function (name, sz) { return fallbackIcon(doc, name, sz); };
    var mkAvatar = o.avatar || function (p, sz) { return fallbackAvatar(doc, p, sz); };
    var mkMeter = o.meter || function (_lbl, pct, amt, mOpts) { return fallbackMeter(doc, pct, amt, mOpts && mOpts.cls); };
    var mkFullTime = o.fullTime || function (ts) { return ts ? new Date(ts * 1000).toLocaleString() : ''; };
    var mkAgo = o.agoNode || function (ts) { return h(doc, 'span', { class: 'ago', text: ts ? 'recently' : 'never' }); };

    var sectionCls = (o.scope === 'project' ? 'proj-memory ' : '') + 'nb-root nb-scope-' + o.scope + (o.mode === 'curate' ? ' nb-curate' : ' nb-read');
    var section = h(doc, 'section', { class: sectionCls, 'aria-label': o.title });
    var count = h(doc, 'span', { class: 'proj-mem-count nb-count' });
    var usage = h(doc, 'span', { class: 'proj-mem-usage nb-usage' });
    var addBtn = o.mode === 'curate'
      ? h(doc, 'button', { type: 'button', class: 'primary nb-add-btn ctl-face', hidden: true, onclick: function () { openAddComposer(); } }, '+ Add entry')
      : null;

    var toggle = null;
    var head = null;
    var titleEl = null;
    if (o.collapsible) {
      var bodyId = o.bodyId || ('nb-body-' + o.scope + '-' + (o.scopeId != null ? o.scopeId : (o.tier || 'main')));
      titleEl = h(doc, 'strong', { text: o.title });
      toggle = h(doc, 'button', {
        type: 'button',
        class: 'proj-mem-toggle nb-toggle',
        'aria-controls': bodyId,
        'aria-expanded': String(!state.collapsed),
        onclick: function () {
          state.collapsed = !state.collapsed;
          applyOpenState();
          if (o.onToggle) o.onToggle(state.collapsed);
        },
      }, mkIcon('chevron', 14), titleEl, count, usage);
      section.append(toggle);
    } else {
      var right = h(doc, 'div', { class: 'nb-head-right' }, usage, addBtn);
      titleEl = h(doc, 'span', { class: 'nb-title', text: o.title });
      head = h(doc, 'div', { class: 'nb-head' },
        h(doc, 'div', { class: 'nb-title-wrap' }, titleEl, count),
        right);
      section.append(head);
    }

    var status = h(doc, 'div', Object.assign({ class: 'proj-mem-status nb-status', role: 'status' },
      o.statusId ? { id: o.statusId } : {}));
    var statusText = doc.createTextNode('');
    var retry = h(doc, 'button', {
      type: 'button', class: 'quiet proj-mem-retry nb-retry ctl-face', text: 'Retry',
      onclick: function () { if (o.onRetry) o.onRetry(); else if (!state.request) refresh(); },
    });

    var overCapBanner = h(doc, 'p', { class: 'nb-over-cap', role: 'status', hidden: true });
    var addSlot = h(doc, 'div', { class: 'nb-composer-slot', hidden: true });
    var list = h(doc, 'ul', Object.assign({ class: 'proj-mem-list nb-list' }, o.listId ? { id: o.listId } : {}));
    var pagerSlot = h(doc, 'div', { class: 'nb-pager', hidden: true });
    var empty = h(doc, 'p', { class: 'proj-mem-empty nb-empty', text: o.emptyText });
    var hint = h(doc, 'p', { class: 'proj-mem-hint nb-hint', hidden: true });
    var body = h(doc, 'div', Object.assign({ class: 'nb-body' },
      o.collapsible && toggle ? { id: toggle.getAttribute('aria-controls') } : {}),
      overCapBanner, addSlot, list, pagerSlot, empty, hint);

    var layerBar = null;
    var tabMem = null;
    var tabSkills = null;
    var skillsBadge = null;
    var skillsPanel = null;
    var skillsInst = null;

    if (o.skills !== false && root.LyraSkills) {
      skillsBadge = h(doc, 'span', { class: 'nb-layer-badge tnum', hidden: true });
      tabMem = h(doc, 'button', {
        type: 'button', role: 'tab', class: 'nb-layer-tab', 'data-layer': 'memory', 'aria-selected': 'true',
        onclick: function () { setLayer('memory'); },
      }, 'Memory');
      tabSkills = h(doc, 'button', {
        type: 'button', role: 'tab', class: 'nb-layer-tab', 'data-layer': 'skills', 'aria-selected': 'false', tabindex: '-1',
        onclick: function () { setLayer('skills'); },
      }, 'Skills', skillsBadge);
      var layerTabs = h(doc, 'div', { class: 'nb-layer-tabs ctl-seg', role: 'tablist', 'aria-label': 'Memory and skills' }, tabMem, tabSkills);
      layerTabs.addEventListener('keydown', function (ev) {
        if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight' || ev.key === 'Home' || ev.key === 'End') {
          ev.preventDefault();
          ev.stopPropagation();
          var next = ev.key === 'Home' ? 'memory' : ev.key === 'End' ? 'skills' : (state.layer === 'memory' ? 'skills' : 'memory');
          setLayer(next, { focus: true });
        }
      });
      layerBar = h(doc, 'div', { class: 'nb-layer-bar' }, layerTabs);
      skillsPanel = h(doc, 'div', { class: 'nb-skills-panel', role: 'tabpanel', hidden: true });
      skillsInst = root.LyraSkills.mountSkills(skillsPanel, {
        scope: o.scope,
        scopeId: o.scopeId,
        tier: o.tier,
        viewerId: o.viewerId,
        viewerIsOwner: o.viewerIsOwner,
        lookupPerson: o.lookupPerson,
        api: o.api,
        avatar: o.avatar,
        meter: o.meter,
        agoNode: o.agoNode,
        fullTime: o.fullTime,
        toast: o.toast,
        renderMarkdown: o.renderMarkdown,
        onData: function (info) {
          if (!skillsBadge || !info || !info.data) return;
          var total = Number(info.data.used) || 0;
          var prop = Number(info.proposedCount) || 0;
          var show = total + (o.scope === 'org' ? prop : 0);
          if (show > 0) {
            skillsBadge.textContent = String(show);
            skillsBadge.hidden = false;
          } else {
            skillsBadge.hidden = true;
          }
        },
        onMutate: function (skData, meta) {
          if (o.onMutate) o.onMutate(skData, meta);
        },
      });
    }

    if (o.collapsible) {
      if (layerBar && skillsPanel) {
        body.insertBefore(layerBar, body.firstChild);
        body.append(skillsPanel);
      }
      section.append(status, body);
    } else {
      if (layerBar) {
        section.insertBefore(layerBar, head || null);
      }
      section.append(status, body);
      if (skillsPanel) section.append(skillsPanel);
    }
    host.replaceChildren(section);

    function applyLayerVisibility() {
      var isSkills = !!(skillsInst && state.layer === 'skills');
      if (tabMem && tabSkills) {
        tabMem.setAttribute('aria-selected', String(!isSkills));
        tabMem.setAttribute('tabindex', isSkills ? '-1' : '0');
        tabSkills.setAttribute('aria-selected', String(isSkills));
        tabSkills.setAttribute('tabindex', isSkills ? '0' : '-1');
      }
      section.classList.toggle('is-skills-layer', isSkills);
      if (skillsPanel) skillsPanel.hidden = !isSkills;
      if (o.collapsible) {
        if (isSkills) {
          status.hidden = true;
          overCapBanner.hidden = true;
          addSlot.hidden = true;
          list.hidden = true;
          pagerSlot.hidden = true;
          empty.hidden = true;
          hint.hidden = true;
        }
      } else {
        if (head) head.hidden = isSkills;
        body.hidden = isSkills;
        if (isSkills) status.hidden = true;
      }
    }

    function setLayer(next, cfg) {
      if (!skillsInst) return;
      if (next !== 'memory' && next !== 'skills') return;
      var changed = state.layer !== next;
      state.layer = next;
      if (next === 'skills') {
        applyLayerVisibility();
        skillsInst.activate();
      } else {
        skillsInst.deactivate();
        if (changed) render();
        else applyLayerVisibility();
      }
      if (cfg && cfg.focus) {
        var tgt = next === 'skills' ? tabSkills : tabMem;
        if (tgt) tgt.focus({ preventScroll: true });
      }
      if (changed && typeof o.onLayerChange === 'function') o.onLayerChange(next);
    }

    function applyOpenState() {
      if (!o.collapsible || !toggle) return;
      toggle.setAttribute('aria-expanded', String(!state.collapsed));
      body.hidden = state.collapsed;
      if (skillsInst) {
        if (!state.collapsed && state.layer === 'skills') skillsInst.activate();
        else if (state.collapsed) skillsInst.deactivate();
      }
    }

    function viewerId() {
      return typeof o.viewerId === 'function' ? o.viewerId() : o.viewerId;
    }

    function resolvePerson(raw, fallbackName) {
      var p = raw || { display_name: fallbackName || 'Unknown' };
      if (typeof o.lookupPerson === 'function' && p.id != null) {
        var found = o.lookupPerson(p.id);
        if (found) return Object.assign({}, found, p);
      }
      return p;
    }

    function rowMetaTip(entry, editor, author) {
      var revised = entry.version > 1;
      var date = revised ? (entry.updated_at || entry.created_at) : entry.created_at;
      var who = editor.display_name || editor.handle || 'Unknown';
      var orig = revised && author && editor.id !== author.id
        ? ' (added by ' + (author.display_name || author.handle) + ')'
        : '';
      return (revised ? 'Revised by ' : 'Added by ') + who + ', ' + mkFullTime(date) + orig;
    }

    function buildFormCounter(len, splitCount) {
      if (splitCount && splitCount > 1) return splitCount + ' entries ready (each <= ' + ENTRY_MAX + ' chars)';
      return len.toLocaleString('en-US') + ' / ' + ENTRY_MAX + ' chars';
    }

    function renderAddSlot() {
      if (o.mode !== 'curate') { addSlot.hidden = true; addSlot.replaceChildren(); return; }
      var draft = getDraft(dKey);
      if (!draft || draft.mode !== 'add') {
        addSlot.hidden = true;
        addSlot.replaceChildren();
        return;
      }
      addSlot.hidden = false;
      var existingForm = addSlot.querySelector('form.nb-add-form');
      if (existingForm) {
        syncAddFormState(existingForm, draft);
        return;
      }
      var ta = h(doc, 'textarea', {
        class: 'nb-textarea',
        rows: 3,
        placeholder: 'Write one concise entry (up to ' + ENTRY_MAX + ' characters), or paste paragraphs to split...',
        'aria-label': 'New entry text',
      });
      ta.value = draft.text || '';

      var counter = h(doc, 'span', { class: 'nb-char-count tnum' });
      var errEl = h(doc, 'p', { class: 'nb-error error', role: 'alert', hidden: true });
      var splitPreviewList = h(doc, 'ol', { class: 'nb-split-preview' });
      var splitBtn = h(doc, 'button', {
        type: 'button', class: 'ghost nb-split-toggle ctl-face',
        onclick: function () {
          var d = getDraft(dKey);
          if (!d || d.mode !== 'add') return;
          d.splitAccepted = !d.splitAccepted;
          d.error = '';
          setDraft(dKey, d);
          syncAddFormState(form, d);
        },
      });
      var splitBox = h(doc, 'div', { class: 'nb-split-box', hidden: true },
        h(doc, 'div', { class: 'nb-split-head' },
          h(doc, 'span', { class: 'nb-split-msg', text: 'Long or multi-paragraph text detected.' }),
          splitBtn),
        splitPreviewList);

      var cancelBtn = h(doc, 'button', {
        type: 'button', class: 'ghost nb-cancel ctl-face', text: 'Cancel',
        onclick: function () {
          clearDraft(dKey);
          render();
          if (addBtn && !addBtn.hidden) addBtn.focus({ preventScroll: true });
        },
      });
      var saveBtn = h(doc, 'button', { type: 'submit', class: 'primary nb-save ctl-face' });
      var form = h(doc, 'form', {
        class: 'nb-composer nb-add-form',
        onsubmit: function (ev) {
          ev.preventDefault();
          submitAddForm(form);
        },
      }, ta, splitBox, errEl, h(doc, 'div', { class: 'nb-composer-foot' }, counter,
        h(doc, 'div', { class: 'nb-composer-btns' }, cancelBtn, saveBtn)));

      ta.addEventListener('input', function () {
        var d = getDraft(dKey) || { mode: 'add' };
        d.text = ta.value;
        d.error = '';
        var chunks = splitPasteText(ta.value, ENTRY_MAX);
        var hasMulti = chunks.length > 1 && (/[\r\n]/.test(ta.value) || textLength(normalizeBody(ta.value)) > ENTRY_MAX);
        if (!hasMulti) d.splitAccepted = false;
        setDraft(dKey, d);
        syncAddFormState(form, d);
      });
      ta.addEventListener('paste', function () {
        setTimeout(function () {
          var d = getDraft(dKey);
          if (!d || d.mode !== 'add') return;
          var chunks = splitPasteText(ta.value, ENTRY_MAX);
          if (chunks.length > 1 && (/[\r\n]/.test(ta.value) || textLength(normalizeBody(ta.value)) > ENTRY_MAX)) {
            d.splitOffered = true;
            setDraft(dKey, d);
            syncAddFormState(form, d);
          }
        }, 0);
      });
      ta.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          clearDraft(dKey);
          render();
          if (addBtn && !addBtn.hidden) addBtn.focus({ preventScroll: true });
        } else if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
          ev.preventDefault();
          submitAddForm(form);
        }
      });

      addSlot.replaceChildren(form);
      syncAddFormState(form, draft);
      ta.focus({ preventScroll: true });
    }

    function syncAddFormState(form, draft) {
      var ta = form.querySelector('.nb-textarea');
      if (ta.value !== (draft.text || '')) ta.value = draft.text || '';
      var counter = form.querySelector('.nb-char-count');
      var errEl = form.querySelector('.nb-error');
      var saveBtn = form.querySelector('.nb-save');
      var cancelBtn = form.querySelector('.nb-cancel');
      var splitBox = form.querySelector('.nb-split-box');
      var splitBtn = form.querySelector('.nb-split-toggle');
      var splitList = form.querySelector('.nb-split-preview');

      var norm = normalizeBody(draft.text || '');
      var len = textLength(norm);
      var chunks = splitPasteText(draft.text || '', ENTRY_MAX);
      var showSplitOption = chunks.length > 1 && (/[\r\n]/.test(draft.text || '') || len > ENTRY_MAX);
      var useSplit = !!(showSplitOption && draft.splitAccepted);

      splitBox.hidden = !showSplitOption;
      if (showSplitOption) {
        splitBtn.textContent = useSplit ? 'Back to single entry' : 'Split into ' + chunks.length + ' entries';
        splitList.hidden = !useSplit;
        if (useSplit) {
          splitList.replaceChildren.apply(splitList, chunks.map(function (chunk) {
            return h(doc, 'li', {}, h(doc, 'span', { class: 'nb-split-body', text: chunk }),
              h(doc, 'span', { class: 'muted tnum nb-split-len', text: ' (' + textLength(chunk) + ')' }));
          }));
        } else {
          splitList.replaceChildren();
        }
      } else {
        splitList.replaceChildren();
      }

      counter.textContent = buildFormCounter(len, useSplit ? chunks.length : 0);
      counter.classList.toggle('over', !useSplit && len > ENTRY_MAX);
      var canCurate = !!(state.data && state.data.can_curate);
      var overCap = !!(canCurate && state.data && state.data.over_cap);
      var emptyText = !norm;
      var tooLongSingle = !useSplit && len > ENTRY_MAX;
      var ctrlErr = hasControlChars(draft.text || '') ? 'Remove control characters.' : '';
      var msg = draft.error || ctrlErr || '';
      errEl.textContent = msg;
      errEl.hidden = !msg;

      var saving = isSaving();
      var label = saving
        ? 'Saving...'
        : (useSplit ? ('Save ' + chunks.length + ' entries') : (canCurate ? 'Add entry' : 'Propose entry'));
      saveBtn.textContent = label;
      saveBtn.disabled = !!(saving || emptyText || tooLongSingle || ctrlErr || overCap);
      if (overCap) saveBtn.setAttribute('data-tip', 'Over character cap: remove or shorten existing entries first.');
      else saveBtn.removeAttribute('data-tip');
      cancelBtn.disabled = saving;
      ta.disabled = saving;
    }

    function openAddComposer() {
      var cur = getDraft(dKey);
      if (cur && cur.mode === 'add') {
        var ta = addSlot.querySelector('.nb-textarea');
        if (ta) ta.focus({ preventScroll: true });
        return;
      }
      setDraft(dKey, { mode: 'add', text: '', error: '', splitAccepted: false });
      renderAddSlot();
    }

    function formatApiErr(err) {
      if (!err) return 'Request failed.';
      if (err.code === 'memory_full' || (err.data && err.data.error === 'memory_full')) {
        var d = err.data || {};
        if (d.used != null && d.cap != null) {
          return 'Notebook full (' + d.used + ' / ' + d.cap + ' chars). Remove or shorten entries first.';
        }
        return err.message || 'Notebook is full.';
      }
      return err.message || 'Could not save entry.';
    }

    function addPayloadFor(body, scope, scopeId, tier) {
      var p = { scope: scope, body: body };
      if (scope === 'project') p.project_id = scopeId;
      if (scope === 'charter') p.tier = tier;
      if (scope === 'agent') p.agent_id = scopeId;
      return p;
    }

    async function submitAddForm(form) {
      var targetApi = o.api;
      var targetKey = dKey;
      var targetScope = o.scope;
      var targetScopeId = o.scopeId;
      var targetTier = o.tier;
      var targetOnMutate = o.onMutate;
      var myEpoch = draftEpoch;
      if (!targetApi || state.destroyed || state.savingKeys.has(targetKey)) return;
      var draft = getDraft(targetKey);
      if (!draft || draft.mode !== 'add') return;
      var norm = normalizeBody(draft.text || '');
      if (!norm) return;
      var chunks = splitPasteText(draft.text || '', ENTRY_MAX);
      var useSplit = !!(chunks.length > 1 && (/[\r\n]/.test(draft.text || '') || textLength(norm) > ENTRY_MAX) && draft.splitAccepted);
      var batch = useSplit ? chunks : [draft.text];

      state.savingKeys.add(targetKey);
      draft.error = '';
      syncAddFormState(form, draft);
      var savedAny = false;
      var lastCreatedId = null;
      var idx = 0;
      try {
        for (; idx < batch.length; idx++) {
          if (state.destroyed || myEpoch !== draftEpoch) return;
          var created = await targetApi('POST', '/api/v1/memory', addPayloadFor(batch[idx], targetScope, targetScopeId, targetTier));
          if (state.destroyed || myEpoch !== draftEpoch) return;
          if (created && created.entry && created.entry.id != null) lastCreatedId = created.entry.id;
          savedAny = true;
        }
        if (state.destroyed || myEpoch !== draftEpoch) return;
        if (getDraft(targetKey) === draft) clearDraft(targetKey);
        if (dKey === targetKey) {
          if (lastCreatedId != null) state.pendingJumpId = lastCreatedId;
          await refresh();
        }
        if (savedAny && targetOnMutate) {
          targetOnMutate(dKey === targetKey ? state.data : null, { scope: targetScope, scopeId: targetScopeId, tier: targetTier });
        }
      } catch (err) {
        if (state.destroyed || myEpoch !== draftEpoch || getDraft(targetKey) !== draft) return;
        var remaining = useSplit ? batch.slice(idx).join('\n\n') : draft.text;
        draft.text = remaining;
        draft.error = formatApiErr(err);
        setDraft(targetKey, draft);
        if (savedAny) {
          if (dKey === targetKey) {
            if (lastCreatedId != null) state.pendingJumpId = lastCreatedId;
            await refresh();
          }
          if (targetOnMutate) {
            targetOnMutate(dKey === targetKey ? state.data : null, { scope: targetScope, scopeId: targetScopeId, tier: targetTier });
          }
        }
      } finally {
        state.savingKeys.delete(targetKey);
        if (!state.destroyed && myEpoch === draftEpoch && dKey === targetKey) {
          if (getDraft(targetKey)) renderAddSlot();
          else render();
        }
      }
    }

    function openEditComposer(entry) {
      setDraft(dKey, {
        mode: 'edit',
        id: entry.id,
        text: entry.body,
        baseBody: entry.body,
        baseVersion: entry.version,
        author: entry.updated_by || entry.author || null,
        conflict: null,
        error: '',
      });
      state.confirmDeleteId = null;
      renderRows();
      var ta = list.querySelector('[data-memory-id="' + entry.id + '"] .nb-textarea');
      if (ta) ta.focus({ preventScroll: true });
    }

    function buildEditForm(entry, draft) {
      var ta = h(doc, 'textarea', {
        class: 'nb-textarea',
        rows: 3,
        'aria-label': 'Edit M' + entry.id,
      });
      ta.value = draft.text || '';
      var counter = h(doc, 'span', { class: 'nb-char-count tnum' });
      var errEl = h(doc, 'p', { class: 'nb-error error', role: 'alert', hidden: true });
      var serverBody = h(doc, 'p', { class: 'nb-server-copy' });
      var staleMsg = h(doc, 'p', { class: 'nb-conflict-msg' });
      var replaceBtn = h(doc, 'button', {
        type: 'button', class: 'primary nb-conflict-replace ctl-face', text: 'Replace with mine',
        onclick: function () {
          var d = getDraft(dKey);
          if (!d || d.mode !== 'edit' || !d.conflict || !d.conflict.latest) return;
          d.baseVersion = d.conflict.latest.version;
          d.baseBody = d.conflict.latest.body;
          d.conflict = null;
          d.error = '';
          setDraft(dKey, d);
          submitEditForm(entry, form);
        },
      });
      var reloadBtn = h(doc, 'button', {
        type: 'button', class: 'ghost nb-conflict-reload ctl-face', text: 'Reload latest',
        onclick: function () {
          var d = getDraft(dKey);
          if (!d || d.mode !== 'edit' || !d.conflict || !d.conflict.latest) return;
          var latest = d.conflict.latest;
          d.text = latest.body;
          d.baseBody = latest.body;
          d.baseVersion = latest.version;
          d.conflict = null;
          d.error = '';
          setDraft(dKey, d);
          syncEditFormState(form, entry, d);
        },
      });
      var discardBtn = h(doc, 'button', {
        type: 'button', class: 'ghost nb-conflict-discard ctl-face', text: 'Discard mine',
        onclick: function () {
          clearDraft(dKey);
          render();
        },
      });
      var conflictBox = h(doc, 'div', { class: 'nb-conflict', role: 'status', hidden: true },
        staleMsg, serverBody, h(doc, 'div', { class: 'nb-conflict-btns' }, replaceBtn, reloadBtn, discardBtn));

      var cancelBtn = h(doc, 'button', {
        type: 'button', class: 'ghost nb-cancel ctl-face', text: 'Cancel',
        onclick: function () {
          clearDraft(dKey);
          render();
        },
      });
      var saveBtn = h(doc, 'button', { type: 'submit', class: 'primary nb-save ctl-face', text: 'Save' });
      var form = h(doc, 'form', {
        class: 'nb-composer nb-edit-form',
        onsubmit: function (ev) {
          ev.preventDefault();
          submitEditForm(entry, form);
        },
      }, ta, conflictBox, errEl, h(doc, 'div', { class: 'nb-composer-foot' }, counter,
        h(doc, 'div', { class: 'nb-composer-btns' }, cancelBtn, saveBtn)));

      ta.addEventListener('input', function () {
        var d = getDraft(dKey);
        if (!d || d.mode !== 'edit' || d.id !== entry.id) return;
        d.text = ta.value;
        d.error = '';
        setDraft(dKey, d);
        syncEditFormState(form, entry, d);
      });
      ta.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          clearDraft(dKey);
          render();
        } else if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
          ev.preventDefault();
          submitEditForm(entry, form);
        }
      });
      syncEditFormState(form, entry, draft);
      return form;
    }

    function syncEditFormState(form, entry, draft) {
      var ta = form.querySelector('.nb-textarea');
      if (ta.value !== (draft.text || '')) ta.value = draft.text || '';
      var counter = form.querySelector('.nb-char-count');
      var errEl = form.querySelector('.nb-error');
      var saveBtn = form.querySelector('.nb-save');
      var cancelBtn = form.querySelector('.nb-cancel');
      var conflictBox = form.querySelector('.nb-conflict');
      var staleMsg = form.querySelector('.nb-conflict-msg');
      var serverBody = form.querySelector('.nb-server-copy');
      var replaceBtn = form.querySelector('.nb-conflict-replace');
      var reloadBtn = form.querySelector('.nb-conflict-reload');

      var norm = normalizeBody(draft.text || '');
      var len = textLength(norm);
      counter.textContent = buildFormCounter(len, 0);
      counter.classList.toggle('over', len > ENTRY_MAX);

      var ctrlErr = hasControlChars(draft.text || '') ? 'Remove control characters.' : '';
      var msg = draft.error || ctrlErr || '';
      errEl.textContent = msg;
      errEl.hidden = !msg;

      var conf = draft.conflict;
      conflictBox.hidden = !conf;
      if (conf) {
        if (conf.removed) {
          staleMsg.textContent = 'This entry changed elsewhere (removed).';
          serverBody.textContent = '';
          serverBody.hidden = true;
          replaceBtn.hidden = true;
          reloadBtn.hidden = true;
        } else {
          staleMsg.textContent = conf.fromConflict
            ? 'Version conflict (server v' + conf.latest.version + '). Latest text:'
            : 'This entry changed elsewhere (v' + conf.latest.version + '):';
          serverBody.textContent = conf.latest.body;
          serverBody.hidden = false;
          replaceBtn.hidden = false;
          reloadBtn.hidden = false;
        }
      }

      var saving = isSaving();
      saveBtn.textContent = saving ? 'Saving...' : 'Save';
      saveBtn.disabled = !!(saving || !norm || len > ENTRY_MAX || ctrlErr || (conf && (conf.fromConflict || conf.removed)));
      cancelBtn.disabled = saving;
      ta.disabled = saving;
    }

    async function submitEditForm(entry, form) {
      var targetApi = o.api;
      var targetKey = dKey;
      var targetScope = o.scope;
      var targetScopeId = o.scopeId;
      var targetTier = o.tier;
      var targetOnMutate = o.onMutate;
      var myEpoch = draftEpoch;
      if (!targetApi || state.destroyed || state.savingKeys.has(targetKey)) return;
      var draft = getDraft(targetKey);
      if (!draft || draft.mode !== 'edit' || draft.id !== entry.id) return;
      state.savingKeys.add(targetKey);
      draft.error = '';
      syncEditFormState(form, entry, draft);
      try {
        await targetApi('PATCH', '/api/v1/memory/' + entry.id, {
          body: draft.text,
          expected_version: draft.baseVersion,
        });
        if (state.destroyed || myEpoch !== draftEpoch) return;
        if (getDraft(targetKey) === draft) clearDraft(targetKey);
        if (dKey === targetKey) await refresh();
        if (targetOnMutate) {
          targetOnMutate(dKey === targetKey ? state.data : null, { scope: targetScope, scopeId: targetScopeId, tier: targetTier });
        }
      } catch (err) {
        if (state.destroyed || myEpoch !== draftEpoch || getDraft(targetKey) !== draft) return;
        var code = err && (err.code || (err.data && err.data.error));
        if (err && err.status === 409 && code === 'version_conflict') {
          var latest = null;
          try {
            var fresh = await targetApi('GET', notebookPath(targetScope, targetScopeId, targetTier));
            latest = (fresh && fresh.entries || []).find(function (e) { return e.id === entry.id; }) || null;
          } catch (_e) { /* keep draft even if fetch fails */ }
          if (state.destroyed || myEpoch !== draftEpoch || getDraft(targetKey) !== draft) return;
          draft.conflict = latest
            ? { fromConflict: true, removed: false, latest: latest }
            : { fromConflict: true, removed: true, latest: null };
          draft.error = 'Someone else saved a newer edit first.';
        } else {
          draft.error = formatApiErr(err);
        }
        setDraft(targetKey, draft);
      } finally {
        state.savingKeys.delete(targetKey);
        if (!state.destroyed && myEpoch === draftEpoch && dKey === targetKey && getDraft(targetKey)) renderRows();
      }
    }

    async function runRowAction(actionFn, entryId) {
      var targetKey = dKey;
      var targetScope = o.scope;
      var targetScopeId = o.scopeId;
      var targetTier = o.tier;
      var targetOnMutate = o.onMutate;
      var targetToast = o.toast;
      var myEpoch = draftEpoch;
      if (!o.api || state.destroyed || state.busyIds.has(entryId)) return;
      state.busyIds.add(entryId);
      renderRows();
      try {
        await actionFn();
        if (state.destroyed || myEpoch !== draftEpoch) return;
        if (dKey === targetKey) {
          state.confirmDeleteId = null;
          await refresh();
        }
        if (targetOnMutate) {
          targetOnMutate(dKey === targetKey ? state.data : null, { scope: targetScope, scopeId: targetScopeId, tier: targetTier });
        }
      } catch (err) {
        if (state.destroyed || myEpoch !== draftEpoch) return;
        if (dKey === targetKey && targetToast) targetToast(formatApiErr(err), 'bad', null, toastTarget());
      } finally {
        state.busyIds.delete(entryId);
        if (!state.destroyed && myEpoch === draftEpoch && dKey === targetKey) renderRows();
      }
    }

    function toastTarget() {
      var dlg = section.closest('dialog[open]');
      return dlg ? (dlg.querySelector('.toasts') || doc.getElementById('toasts')) : doc.getElementById('toasts');
    }

    function copyCitation(entryId) {
      if (!o.copyText) return;
      var ref = 'M' + entryId;
      Promise.resolve(o.copyText(ref)).then(function (ok) {
        if (o.toast) o.toast(ok ? 'Copied ' + ref : 'Could not copy ' + ref, ok ? 'ok' : 'bad', null, toastTarget());
      });
    }

    function makeRowElement(entry) {
      var author = entry.author || { display_name: 'Unknown author' };
      var rawEditor = entry.updated_by || author;
      var person = resolvePerson(rawEditor, 'Unknown');
      var revised = entry.version > 1;
      var date = revised ? (entry.updated_at || entry.created_at) : entry.created_at;
      var who = person.display_name || person.handle || 'Unknown';
      var tip = rowMetaTip(entry, person, author);
      var proposed = entry.status === 'proposed';

      var li = h(doc, 'li', {
        class: 'proj-mem-row nb-row' + (proposed ? ' proposed' : ''),
        'data-memory-id': entry.id,
        tabindex: '0',
        'aria-haspopup': 'menu',
      });
      var avNode = mkAvatar(person, 'xs', { title: tip });
      if (o.mode === 'read') {
        li.append(
          avNode,
          h(doc, 'span', { class: 'proj-mem-text nb-text', text: entry.body }),
          h(doc, 'span', { class: 'proj-mem-meta nb-meta', 'data-tip': tip },
            h(doc, 'span', { class: 'memory-citation-id tnum', text: 'M' + entry.id }),
            ' · ',
            proposed ? h(doc, 'span', { class: 'pill warn', text: 'Proposed' }) : null,
            who + ' · ',
            mkAgo(date))
        );
        return li;
      }

      var curDraft = getDraft(dKey);
      var isEditing = !!(curDraft && curDraft.mode === 'edit' && curDraft.id === entry.id);
      if (isEditing) {
        li.classList.add('is-editing');
        li.append(avNode, h(doc, 'div', { class: 'nb-main' }, buildEditForm(entry, curDraft)));
        return li;
      }

      var vid = viewerId();
      var canCurate = !!(state.data && state.data.can_curate);
      var isOwn = vid != null && entry.author && entry.author.id === vid;
      var canEdit = canCurate || (!!(state.data && state.data.can_write) && isOwn && (o.scope === 'project' || proposed));
      var busy = state.busyIds.has(entry.id);

      var actions = h(doc, 'div', { class: 'nb-actions' });
      if (proposed && canCurate) {
        actions.append(
          h(doc, 'button', {
            type: 'button', class: 'ghost nb-approve-btn ctl-face is-compact', disabled: busy, text: 'Approve',
            onclick: function (ev) {
              ev.stopPropagation();
              runRowAction(function () {
                return o.api('POST', '/api/v1/memory/' + entry.id + '/approve', { expected_version: entry.version });
              }, entry.id);
            },
          }),
          h(doc, 'button', {
            type: 'button', class: 'ghost nb-reject-btn ctl-face is-compact', disabled: busy, text: 'Reject',
            onclick: function (ev) {
              ev.stopPropagation();
              runRowAction(function () {
                return o.api('POST', '/api/v1/memory/' + entry.id + '/reject', { expected_version: entry.version });
              }, entry.id);
            },
          })
        );
      }
      if (canEdit) {
        if (state.confirmDeleteId === entry.id) {
          actions.append(
            h(doc, 'span', { class: 'nb-del-prompt', text: 'Delete this entry?' }),
            h(doc, 'button', {
              type: 'button', class: 'danger nb-del-confirm ctl-face is-compact', disabled: busy, text: 'Delete',
              onclick: function (ev) {
                ev.stopPropagation();
                runRowAction(function () {
                  return o.api('DELETE', '/api/v1/memory/' + entry.id + '?expected_version=' + entry.version);
                }, entry.id);
              },
            }),
            h(doc, 'button', {
              type: 'button', class: 'ghost nb-del-cancel ctl-face is-compact', disabled: busy, text: 'Cancel',
              onclick: function (ev) {
                ev.stopPropagation();
                state.confirmDeleteId = null;
                renderRows();
              },
            })
          );
        } else {
          actions.append(
            h(doc, 'button', {
              type: 'button', class: 'quiet nb-edit-btn ctl-face is-compact', disabled: busy, text: 'Edit',
              onclick: function (ev) { ev.stopPropagation(); openEditComposer(entry); },
            }),
            h(doc, 'button', {
              type: 'button', class: 'quiet nb-del-btn ctl-face is-compact', disabled: busy, text: 'Delete',
              onclick: function (ev) { ev.stopPropagation(); state.confirmDeleteId = entry.id; renderRows(); },
            })
          );
        }
      }

      var idBtn = h(doc, 'button', {
        type: 'button',
        class: 'memory-citation-id nb-id-btn tnum',
        'data-tip': 'Copy M' + entry.id,
        text: 'M' + entry.id,
        onclick: function (ev) { ev.stopPropagation(); copyCitation(entry.id); },
      });

      var meta = h(doc, 'span', { class: 'proj-mem-meta nb-meta', 'data-tip': tip },
        idBtn,
        proposed ? h(doc, 'span', { class: 'pill warn', text: 'Proposed' }) : null,
        h(doc, 'span', { class: 'nb-who', text: who }),
        ' · ',
        mkAgo(date));

      var foot = h(doc, 'div', { class: 'nb-row-foot' }, meta, actions.childElementCount ? actions : null);
      li.append(avNode, h(doc, 'div', { class: 'nb-main' },
        h(doc, 'span', { class: 'proj-mem-text nb-text', text: entry.body }), foot));
      return li;
    }

    function rowSignature(entry) {
      var curDraft = getDraft(dKey);
      var isEditing = !!(curDraft && curDraft.mode === 'edit' && curDraft.id === entry.id);
      if (isEditing) {
        return JSON.stringify([entry.id, o.mode, true, viewerId()]);
      }
      return JSON.stringify([
        entry.id, entry.version, entry.body, entry.status, entry.updated_at,
        entry.updated_by_id, o.mode, false,
        state.confirmDeleteId === entry.id, state.busyIds.has(entry.id),
        state.data && state.data.can_curate, state.data && state.data.can_write, viewerId(),
      ]);
    }

    function paginateRows(rows, targetPage) {
      var per = (root.LyraBoard && root.LyraBoard.LIST_PAGE_SIZE) || PAGE_SIZE;
      if (root.LyraBoard && root.LyraBoard.paginate) {
        return root.LyraBoard.paginate(rows, targetPage, per);
      }
      var pages = Math.max(1, Math.ceil(rows.length / per));
      var p = Math.max(1, Math.min(pages, Math.floor(Number(targetPage) || 1)));
      return { items: rows.slice((p - 1) * per, p * per), page: p, pages: pages };
    }

    function computeVisibleRows(data, reconcileDraft) {
      var entries = (data && data.entries) || [];
      var vid = viewerId();
      var active = entries.filter(function (e) { return e.status === 'active'; });
      var proposed = entries.filter(function (e) {
        return e.status === 'proposed' && ((data && data.can_curate) || (e.author && e.author.id === vid));
      });
      var ordered = active.concat(proposed);
      var curDraft = getDraft(dKey);
      if (reconcileDraft && curDraft && curDraft.mode === 'edit' && data) {
        var rec = reconcileRemoteUpdate(curDraft, entries);
        if (rec.changedElsewhere) {
          if (!(curDraft.conflict && curDraft.conflict.fromConflict)) {
            var prevConf = curDraft.conflict;
            var nextVer = rec.latest ? rec.latest.version : null;
            var prevVer = prevConf && prevConf.latest ? prevConf.latest.version : null;
            var nextBody = rec.latest ? rec.latest.body : null;
            var prevBody = prevConf && prevConf.latest ? prevConf.latest.body : null;
            if (!prevConf || prevConf.fromConflict || prevConf.removed !== rec.removed
                || prevVer !== nextVer || prevBody !== nextBody) {
              curDraft.conflict = { fromConflict: false, removed: rec.removed, latest: rec.latest };
              setDraft(dKey, curDraft);
            }
          }
        } else if (curDraft.conflict && !curDraft.conflict.fromConflict) {
          curDraft.conflict = null;
          setDraft(dKey, curDraft);
        }
      }

      var rowsToRender = ordered.slice();
      if (o.mode === 'curate' && curDraft && curDraft.mode === 'edit' && curDraft.conflict && curDraft.conflict.removed
          && !ordered.some(function (e) { return e.id === curDraft.id; })) {
        rowsToRender.push({
          id: curDraft.id,
          body: curDraft.baseBody || '',
          version: curDraft.baseVersion || 1,
          status: 'active',
          author: curDraft.author || { display_name: 'Removed entry' },
          updated_by: curDraft.author || { display_name: 'Removed entry' },
        });
      }
      return { active: active, proposed: proposed, ordered: ordered, rows: rowsToRender, curDraft: curDraft };
    }

    function renderPager(total, paged) {
      var per = (root.LyraBoard && root.LyraBoard.LIST_PAGE_SIZE) || PAGE_SIZE;
      var fallbackEl = toggle || list.querySelector('.nb-row');
      if (root.LyraBoard && root.LyraBoard.syncListPager) {
        root.LyraBoard.syncListPager(pagerSlot, doc, {
          page: paged.page,
          pages: paged.pages,
          total: total,
          pageSize: per,
          label: o.title + ' pages',
          compact: true,
          icon: o.icon,
          fallback: fallbackEl,
          onPage: function (nextPage, dir) {
            state.page = nextPage;
            render();
            root.LyraBoard.restoreListPagerFocus(pagerSlot, dir, fallbackEl);
          },
        });
        return;
      }
      var ae = doc.activeElement;
      var hadDir = ae && pagerSlot.contains(ae) ? ae.getAttribute('data-pager-dir') : null;
      if (paged.pages <= 1) {
        pagerSlot.hidden = true;
        pagerSlot.replaceChildren();
        if (hadDir && fallbackEl && fallbackEl.focus) fallbackEl.focus({ preventScroll: true });
        return;
      }
      var bar = h(doc, 'div', { class: 'list-pager is-compact' },
        h(doc, 'button', { type: 'button', class: 'pager-btn ctl-face is-icon', 'data-pager-dir': 'prev', disabled: paged.page <= 1,
          onclick: function () { state.page = paged.page - 1; render(); } }, '<'),
        h(doc, 'span', { class: 'pager-pos tnum', text: paged.page + '/' + paged.pages }),
        h(doc, 'button', { type: 'button', class: 'pager-btn ctl-face is-icon', 'data-pager-dir': 'next', disabled: paged.page >= paged.pages,
          onclick: function () { state.page = paged.page + 1; render(); } }, '>'));
      pagerSlot.replaceChildren(bar);
      pagerSlot.hidden = false;
      if (hadDir) {
        var btn = pagerSlot.querySelector('.pager-btn[data-pager-dir="' + hadDir + '"]');
        var target = (btn && !btn.disabled) ? btn : (pagerSlot.querySelector('.pager-btn:not(:disabled)') || fallbackEl);
        if (target && target.focus) target.focus({ preventScroll: true });
      }
    }

    function renderRows() {
      var data = state.data;
      var computed = computeVisibleRows(data, true);
      var active = computed.active;
      var proposed = computed.proposed;
      var curDraft = computed.curDraft;
      var allRows = computed.rows;
      state.hasRows = computed.ordered.length > 0;

      var paged = paginateRows(allRows, state.page);
      state.page = paged.page;
      var pageRows = paged.items;
      var hasVisibleRows = pageRows.length > 0;

      var top = list.scrollTop;
      var existing = new Map();
      Array.prototype.slice.call(list.children).forEach(function (node) {
        if (node.dataset && node.dataset.memoryId) existing.set(node.dataset.memoryId, node);
      });

      var nextChildren = [];
      pageRows.forEach(function (entry) {
        var key = String(entry.id);
        var prev = existing.get(key);
        var sig = rowSignature(entry);
        if (prev && prev.dataset.nbSig === sig) {
          prev.classList.toggle('proposed', entry.status === 'proposed');
          if (curDraft && curDraft.mode === 'edit' && curDraft.id === entry.id) {
            var editForm = prev.querySelector('form.nb-edit-form');
            if (editForm) syncEditFormState(editForm, entry, curDraft);
          }
          nextChildren.push(prev);
        } else {
          var fresh = makeRowElement(entry);
          fresh.dataset.nbSig = sig;
          nextChildren.push(fresh);
        }
      });

      // Reconcile list children in place so unchanged nodes stay attached and keep focus.
      var keep = new Set(nextChildren);
      Array.prototype.slice.call(list.children).forEach(function (child) {
        if (!keep.has(child)) list.removeChild(child);
      });
      var cursor = list.firstChild;
      nextChildren.forEach(function (node) {
        if (node === cursor) cursor = cursor.nextSibling;
        else list.insertBefore(node, cursor);
      });

      renderPager(allRows.length, paged);
      list.hidden = !hasVisibleRows;
      empty.hidden = hasVisibleRows || (!data && !!state.error);
      empty.textContent = data ? o.emptyText : (o.loadingText || ('Loading ' + o.title.toLowerCase() + '\u2026'));
      list.scrollTop = top;
      return { active: active, proposed: proposed };
    }

    function render() {
      var data = state.data;
      var counts = renderRows();
      var active = counts.active;
      var proposed = counts.proposed;

      count.replaceChildren();
      if (state.hasRows) {
        count.append(h(doc, 'span', {
          class: 'proj-mem-badge nb-badge',
          'data-tip': active.length + ' active, ' + proposed.length + ' proposed',
          text: String(active.length),
        }));
        if (proposed.length) {
          var isReadProj = o.scope === 'project' && o.mode === 'read';
          count.append(h(doc, 'span', {
            class: isReadProj ? 'proj-mem-proposals' : 'proj-mem-proposals nb-proposals pill warn',
            text: isReadProj ? ('· ' + proposed.length + ' proposed') : (proposed.length + ' proposed'),
          }));
        }
      }

      if (state.error) {
        var retrying = !!(state.request || state.loading);
        statusText.textContent = retrying
          ? (o.loadingText || ('Loading ' + o.title.toLowerCase() + '\u2026 '))
          : ('Could not load ' + o.title.toLowerCase() + '. ');
        retry.setAttribute('aria-disabled', String(retrying));
        if (!retry.parentNode) status.append(statusText, retry);
        status.hidden = false;
      } else {
        if (toggle && doc.activeElement === retry) toggle.focus({ preventScroll: true });
        status.hidden = true;
        status.replaceChildren();
      }

      usage.replaceChildren();
      if (!data && !state.error) {
        usage.append(h(doc, 'span', {
          class: 'proj-mem-loading nb-loading',
          role: 'status',
          text: o.loadingText || ('Loading ' + o.title.toLowerCase() + '\u2026'),
        }));
      }
      if (data) {
        var pct = data.cap ? (data.used * 100 / data.cap) : 0;
        var amount = data.used.toLocaleString('en-US') + ' / ' + data.cap.toLocaleString('en-US') + ' chars';
        usage.append(mkMeter('', pct, amount, { inline: true, cls: meterTone(data.used, data.cap), ariaLabel: amount }));
      }

      if (addBtn) {
        var canOpenAdd = !!(data && (data.can_curate || data.can_write));
        addBtn.hidden = !canOpenAdd;
        var blockedOver = !!(data && data.can_curate && data.over_cap);
        addBtn.disabled = blockedOver;
        if (blockedOver) addBtn.setAttribute('data-tip', 'Over character cap: shorten or delete entries first.');
        else addBtn.removeAttribute('data-tip');
      }

      if (overCapBanner) {
        if (data && data.over_cap) {
          overCapBanner.textContent = 'Over character cap (' + data.used.toLocaleString('en-US') + ' / '
            + data.cap.toLocaleString('en-US') + ' chars): shorten existing entries or remove notes before adding new ones.';
          overCapBanner.hidden = false;
        } else {
          overCapBanner.hidden = true;
        }
      }

      if (o.mode === 'read' || (data && !data.can_curate && !data.can_write)) {
        hint.textContent = o.editorHint || editorHintText(o.scope, o.tier, o.projectPmName);
        hint.hidden = false;
      } else if (o.editorHint && o.mode === 'curate') {
        hint.textContent = o.editorHint;
        hint.hidden = false;
      } else {
        hint.hidden = true;
      }

      renderAddSlot();
      applyOpenState();
      applyLayerVisibility();

      if (state.pendingJumpId != null) {
        var jumpId = state.pendingJumpId;
        state.pendingJumpId = null;
        if (!highlightRow(jumpId)) state.pendingJumpId = jumpId;
      }
    }

    function setData(data, opts) {
      var st = opts || {};
      state.data = data || null;
      state.error = !!st.error;
      state.loading = !!st.loading;
      render();
      if (o.onData && state.data) o.onData(state.data);
    }

    async function refresh() {
      if (!o.api) return null;
      if (skillsInst && state.layer === 'skills') skillsInst.activate();
      if (state.request) state.request.abort();
      var ac = typeof AbortController === 'function' ? new AbortController() : null;
      state.request = ac;
      var mySeq = ++state.seq;
      state.loading = true;
      if (!state.data || state.error) render();
      try {
        var res = await o.api('GET', notebookPath(o.scope, o.scopeId, o.tier), undefined,
          ac ? { signal: ac.signal } : undefined);
        if (mySeq !== state.seq) return null;
        state.data = res;
        state.error = false;
        state.loading = false;
        if (state.request === ac) state.request = null;
        render();
        if (o.onData) o.onData(res);
        return res;
      } catch (err) {
        if (mySeq !== state.seq || (err && err.name === 'AbortError')) return null;
        if (state.request === ac) state.request = null;
        state.error = true;
        state.loading = false;
        render();
        return null;
      }
    }

    function highlightRow(entryId) {
      if (entryId == null) return false;
      if (state.layer !== 'memory') setLayer('memory');
      var computed = computeVisibleRows(state.data, false);
      var idx = computed.rows.findIndex(function (e) { return String(e.id) === String(entryId); });
      if (idx >= 0) {
        var per = (root.LyraBoard && root.LyraBoard.LIST_PAGE_SIZE) || PAGE_SIZE;
        var targetPage = Math.floor(idx / per) + 1;
        if (targetPage !== state.page) {
          state.page = targetPage;
          renderRows();
        }
      }
      var target = list.querySelector('[data-memory-id="' + entryId + '"]');
      if (!target) return false;
      if (o.collapsible && state.collapsed) {
        state.collapsed = false;
        applyOpenState();
        if (o.onToggle) o.onToggle(false);
      }
      target.scrollIntoView({ block: 'center' });
      target.focus({ preventScroll: true });
      target.classList.remove('is-jump-target');
      void target.offsetWidth;
      target.classList.add('is-jump-target');
      setTimeout(function () { target.classList.remove('is-jump-target'); }, 2000);
      return true;
    }

    function setJumpTarget(entryId) {
      state.pendingJumpId = entryId;
      if (entryId != null && highlightRow(entryId)) state.pendingJumpId = null;
    }

    function setCollapsed(next) {
      state.collapsed = !!next;
      applyOpenState();
    }

    function updateOptions(nextOpts, extra) {
      var prevKey = dKey;
      Object.assign(o, nextOpts || {});
      dKey = draftKey(o.scope, o.scopeId, o.tier);
      if (titleEl) titleEl.textContent = o.title;
      section.setAttribute('aria-label', o.title);
      var keyChanged = dKey !== prevKey;
      var hasDataOpt = !!(extra && Object.prototype.hasOwnProperty.call(extra, 'data'));
      if (keyChanged) {
        if (state.request) { state.request.abort(); state.request = null; }
        state.seq++;
        state.page = 1;
        state.confirmDeleteId = null;
        state.busyIds.clear();
        state.error = false;
        state.loading = false;
        state.data = hasDataOpt ? (extra.data || null) : null;
        if (skillsInst) {
          if (skillsBadge) skillsBadge.hidden = true;
          skillsInst.updateScope(o.scope, o.scopeId, o.tier);
          setLayer('memory');
        }
      } else if (hasDataOpt) {
        state.data = extra.data || null;
      }
      render();
      if (hasDataOpt && o.onData && state.data) o.onData(state.data);
    }

    function destroy() {
      state.destroyed = true;
      if (state.request) state.request.abort();
      state.request = null;
      if (skillsInst) skillsInst.destroy();
      host.replaceChildren();
    }

    render();
    return {
      el: section,
      toggle: toggle,
      head: head,
      count: count,
      usage: usage,
      status: status,
      statusText: statusText,
      retry: retry,
      list: list,
      empty: empty,
      hint: hint,
      body: body,
      skills: skillsInst,
      setLayer: setLayer,
      getLayer: function () { return state.layer; },
      getData: function () { return state.data; },
      setData: setData,
      refresh: refresh,
      setCollapsed: setCollapsed,
      highlightRow: highlightRow,
      setJumpTarget: setJumpTarget,
      openAdd: openAddComposer,
      hasDraft: function () { return !!getDraft(dKey) || !!(skillsInst && skillsInst.hasDraft()); },
      updateOptions: updateOptions,
      destroy: destroy,
    };
  }

  root.LyraMemoryNotebook = {
    ENTRY_MAX: ENTRY_MAX,
    CAPS: CAPS,
    ROLE_TIERS: ROLE_TIERS,
    textLength: textLength,
    normalizeBody: normalizeBody,
    hasControlChars: hasControlChars,
    meterTone: meterTone,
    splitPasteText: splitPasteText,
    editorHintText: editorHintText,
    reconcileRemoteUpdate: reconcileRemoteUpdate,
    draftKey: draftKey,
    getDraft: getDraft,
    setDraft: setDraft,
    clearDraft: clearDraft,
    hasUnsavedDrafts: hasUnsavedDrafts,
    clearAllDrafts: clearAllDrafts,
    onDraftChange: onDraftChange,
    mountNotebook: mountNotebook,
  };
})(typeof window !== 'undefined' ? window : globalThis);
