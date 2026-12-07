// Lyra agent-memory.js: Owner-only "Memory & diary..." slide-over drawer (Task #184).
// Pure DOM API (zero HTML sinks, zero inline style attributes, ASCII/Unicode escapes only).
(function (root) {
  'use strict';

  var SEARCH_DEBOUNCE_MS = 180;
  var SSE_DEBOUNCE_MS = 150;
  var DIARY_PAGE_SIZE = (root.LyraBoard && root.LyraBoard.LIST_PAGE_SIZE) || 10;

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
    var tabMemory = dialog.querySelector('#am-tab-memory');
    var tabDiary = dialog.querySelector('#am-tab-diary');
    var panelMemory = dialog.querySelector('#am-panel-memory');
    var panelDiary = dialog.querySelector('#am-panel-diary');
    var liveSr = dialog.querySelector('#agent-memory-live');
    var toastsEl = dialog.querySelector('.toasts');

    var reducedMotion = win.matchMedia ? win.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
    var state = null;
    var diaryUi = null;

    function announce(msg) {
      if (liveSr && msg != null) liveSr.textContent = String(msg);
    }

    function showToast(text, tone) {
      if (deps.toast) deps.toast(text, tone || 'ok', null, toastsEl || null);
    }

    function destroyNotebook(s) {
      if (s && s.nb) {
        try { s.nb.destroy(); } catch (_e) { /* ignore */ }
        s.nb = null;
      }
      clear(panelMemory);
    }

    function clearDiaryDom() {
      if (!diaryUi) return;
      clear(diaryUi.listEl);
      clear(diaryUi.tagBar);
      diaryUi.tagBar.hidden = true;
      diaryUi.summaryRow.textContent = '';
      diaryUi.statusRow.textContent = '';
      diaryUi.statusRow.hidden = true;
      clear(diaryUi.pagerEl);
      diaryUi.pagerEl.hidden = true;
      diaryUi.searchInput.value = '';
      diaryUi.fromInput.value = '';
      diaryUi.toInput.value = '';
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
      var fromInput = el(doc, 'input', {
        id: 'am-diary-from',
        type: 'date',
        'aria-label': 'From date',
      });
      var toInput = el(doc, 'input', {
        id: 'am-diary-to',
        type: 'date',
        'aria-label': 'To date',
      });
      var clearBtn = el(doc, 'button', {
        type: 'button',
        id: 'am-diary-clear',
        class: 'ghost am-diary-clear',
        hidden: true,
        text: 'Clear',
      });

      var datesRow = el(doc, 'div', { class: 'am-diary-dates' },
        el(doc, 'label', { class: 'am-diary-date-label' }, el(doc, 'span', { text: 'From' }), fromInput),
        el(doc, 'label', { class: 'am-diary-date-label' }, el(doc, 'span', { text: 'To' }), toInput),
        clearBtn
      );

      var tagBar = el(doc, 'div', {
        id: 'am-diary-tags',
        class: 'am-diary-tags',
        role: 'group',
        'aria-label': 'Filter by tag',
        hidden: true,
      });

      var toolbar = el(doc, 'div', { class: 'am-diary-toolbar' },
        el(doc, 'div', { class: 'am-diary-search-row' }, searchInput),
        datesRow,
        tagBar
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
      fromInput.addEventListener('change', function () {
        if (!state) return;
        state.filters.from = fromInput.value;
        state.filters.page = 1;
        fetchDiary(state);
      });
      toInput.addEventListener('change', function () {
        if (!state) return;
        state.filters.to = toInput.value;
        state.filters.page = 1;
        fetchDiary(state);
      });
      clearBtn.addEventListener('click', function () {
        if (!state) return;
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
        searchInput: searchInput,
        fromInput: fromInput,
        toInput: toInput,
        clearBtn: clearBtn,
        tagBar: tagBar,
        summaryRow: summaryRow,
        statusRow: statusRow,
        listEl: listEl,
        pagerEl: pagerEl,
      };
      return diaryUi;
    }

    function syncFilterInputs(s) {
      if (!diaryUi || !s) return;
      diaryUi.searchInput.value = s.filters.q || '';
      diaryUi.fromInput.value = s.filters.from || '';
      diaryUi.toInput.value = s.filters.to || '';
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
          class: 'am-task-filter',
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
      if (!tags.length) {
        diaryUi.tagBar.hidden = true;
        return;
      }
      diaryUi.tagBar.hidden = false;
      diaryUi.tagBar.appendChild(el(doc, 'button', {
        type: 'button',
        class: 'am-tag-chip',
        'aria-pressed': String(!s.filters.tag),
        onclick: function () {
          if (!s.filters.tag) return;
          s.filters.tag = null;
          s.filters.page = 1;
          fetchDiary(s);
        },
        text: 'All',
      }));
      tags.forEach(function (t) {
        var on = s.filters.tag === t;
        diaryUi.tagBar.appendChild(el(doc, 'button', {
          type: 'button',
          class: 'am-tag-chip',
          'data-tag': t,
          'aria-pressed': String(on),
          onclick: function () {
            s.filters.tag = on ? null : t;
            s.filters.page = 1;
            fetchDiary(s);
          },
          text: '#' + t,
        }));
      });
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
            class: 'ghost',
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
              class: 'danger',
              'data-act': 'confirm-delete',
              disabled: busy,
              onclick: function () { deleteDiaryEntry(s, entry); },
              text: busy ? 'Deleting\u2026' : 'Confirm delete',
            }),
            el(doc, 'button', {
              type: 'button',
              class: 'ghost',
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
            class: 'quiet danger am-diary-del-btn',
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

        var bodyNode = el(doc, 'div', { class: 'am-diary-body', text: entry.body || '' });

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
              class: 'am-tag-chip',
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
              class: 'am-diary-link is-task',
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
              class: 'am-diary-link is-msg',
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
      var target = tab === 'diary' ? 'diary' : 'memory';
      state.activeTab = target;
      var memOn = target === 'memory';
      if (tabMemory) {
        tabMemory.setAttribute('aria-selected', String(memOn));
        tabMemory.tabIndex = memOn ? 0 : -1;
      }
      if (tabDiary) {
        tabDiary.setAttribute('aria-selected', String(!memOn));
        tabDiary.tabIndex = memOn ? -1 : 0;
      }
      if (panelMemory) panelMemory.hidden = !memOn;
      if (panelDiary) panelDiary.hidden = memOn;
      if (opts && opts.focus) {
        var btn = memOn ? tabMemory : tabDiary;
        if (btn) btn.focus({ preventScroll: true });
      }
      if (memOn) {
        var nb = ensureMemoryNotebook(state);
        if (nb) nb.refresh();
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
      var initialTab = opts.tab === 'diary' ? 'diary' : 'memory';

      var sameAgent = !!(state && state.agentId === agentId);
      if (state) {
        stopTimers(state);
        if (!sameAgent) {
          destroyNotebook(state);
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
    if (tabDiary) tabDiary.addEventListener('click', function () { setTab('diary'); });
    var tablist = dialog.querySelector('[role="tablist"]');
    if (tablist) {
      tablist.addEventListener('keydown', function (ev) {
        if (!state) return;
        if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight' || ev.key === 'Home' || ev.key === 'End') {
          ev.preventDefault();
          var next = ev.key === 'Home' ? 'memory'
            : ev.key === 'End' ? 'diary'
              : (state.activeTab === 'memory' ? 'diary' : 'memory');
          setTab(next, { focus: true });
        }
      });
    }
    dialog.addEventListener('click', function (ev) {
      if (ev.target !== dialog) return;
      var r = dialog.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dismiss();
    });
    dialog.addEventListener('cancel', function (ev) {
      ev.preventDefault();
      dismiss();
    });
    dialog.addEventListener('close', finalizeClose);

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
    version: '1.0.0',
    buildDiaryQuery: buildDiaryQuery,
    formatDiaryDate: formatDiaryDate,
    hasDiaryFilters: hasDiaryFilters,
    create: create,
  };
})(typeof window !== 'undefined' ? window : globalThis);
