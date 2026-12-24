// Lyra senate-panel.js: the Senate governance notebooks (SPQR and Senator memory), the invite code
// display and the Servers UI. Loaded with senate.js in the lazy "senate" bundle (Task #246 moved it out of
// the cold app.js). Classic script: it shares app.js globals ($, h, S, api, MOD, ...) and declares its
// functions globally because senate.js and app.js call them by name once the bundle has loaded.
'use strict';

// --- Task #175 / Task #184: Unified MemoryNotebook for Senate SPQR Memory and Senator Memory ----

const CHARTER_DISMISSED_KEY = 'lyra.charterMigrationDismissed';
const SENATE_NB = {
  org: null,
  orgDirty: true,
  orgData: null,
  charter: null,
  charterCache: new Map(),
  charterDirty: new Set(B.ROLE_TIERS),
  tier: 'senator',
  charterJump: null,
};

function clearSenateNotebooks() {
  if (SENATE_NB.org) { SENATE_NB.org.destroy(); SENATE_NB.org = null; }
  if (SENATE_NB.charter) { SENATE_NB.charter.destroy(); SENATE_NB.charter = null; }
  SENATE_NB.orgDirty = true;
  SENATE_NB.orgData = null;
  SENATE_NB.charterCache.clear();
  SENATE_NB.charterDirty = new Set(B.ROLE_TIERS);
  SENATE_NB.charterJump = null;
}

function ensureSenateOrgNotebook() {
  const host = $('senate-org-memory-host');
  if (!host || !window.LyraMemoryNotebook) return null;
  if (SENATE_NB.org && host.firstElementChild === SENATE_NB.org.el) return SENATE_NB.org;
  SENATE_NB.org = window.LyraMemoryNotebook.mountNotebook(host, {
    ...nbSharedAdapters(),
    scope: 'org',
    title: 'SPQR notes',
    mode: 'curate',
    emptyText: 'No SPQR notes yet.',
    loadingText: 'Loading SPQR memory\u2026',
    onData: (res) => {
      if (res) {
        SENATE_NB.orgData = res;
        SENATE_NB.orgDirty = false;
      }
    },
    onMutate: () => {
      safeRefreshMemoryCitations();
      if (typeof refreshOpenOrgDialog === 'function') refreshOpenOrgDialog();
      schedule({ board: true });
    },
  });
  if (SENATE_NB.orgData) SENATE_NB.org.setData(SENATE_NB.orgData);
  return SENATE_NB.org;
}

function renderSenateOrgMemory() {
  const sec = $('senate-org-memory-section');
  if (!sec) return;
  const visible = !isGuest() && !!S.board;
  const wasUnavailable = sec.dataset.govUnavailable === '1';
  sec.dataset.govUnavailable = visible ? '' : '1';
  if (!visible) { sec.hidden = true; if (!wasUnavailable) window.LyraSenate?.syncNav?.(); return; }
  if (wasUnavailable) window.LyraSenate?.syncNav?.();
  ensureSenateOrgNotebook();
}

function invalidateOrgNotebooks(opts) {
  SENATE_NB.orgDirty = true;
  if (SENATE_NB.org && currentTab() === 'senate' && senateTab() === 'governance' && !$('senate-governance')?.hidden) {
    SENATE_NB.orgDirty = false;
    SENATE_NB.org.refresh();
  }
  if (!opts?.skipDialog && typeof refreshOpenOrgDialog === 'function') refreshOpenOrgDialog();
}

function ensureCharterNotebook() {
  const host = $('role-charter-panel');
  if (!host || !window.LyraMemoryNotebook) return null;
  if (SENATE_NB.charter && host.firstElementChild === SENATE_NB.charter.el) return SENATE_NB.charter;
  const tier = 'senator';
  SENATE_NB.charter = window.LyraMemoryNotebook.mountNotebook(host, {
    ...nbSharedAdapters(),
    scope: 'charter',
    tier,
    title: 'Senator notes',
    mode: 'curate',
    emptyText: 'No Senator memory entries yet.',
    loadingText: 'Loading Senator memory\u2026',
    onData: (res) => {
      if (!res || !res.tier) return;
      SENATE_NB.charterCache.set(res.tier, res);
      SENATE_NB.charterDirty.delete(res.tier);
      if (S.board?.charter_counts?.[res.tier]) {
        const active = (res.entries || []).filter((e) => e.status === 'active').length;
        const proposed = (res.entries || []).filter((e) => e.status === 'proposed').length;
        S.board.charter_counts[res.tier] = { active, proposed };
      }
      finishCharterJump();
    },
    onMutate: () => {
      safeRefreshMemoryCitations();
      schedule({ board: true });
    },
  });
  const cached = SENATE_NB.charterCache.get(tier);
  if (cached) SENATE_NB.charter.setData(cached);
  return SENATE_NB.charter;
}

function invalidateCharterNotebooks(tier) {
  const target = tier || 'senator';
  if (!B.ROLE_TIERS.includes(target)) return;
  SENATE_NB.charterDirty.add(target);
  if (SENATE_NB.charter
      && currentTab() === 'senate' && senateTab() === 'governance' && !$('senate-governance')?.hidden) {
    SENATE_NB.charterDirty.delete(target);
    SENATE_NB.charter.refresh();
  }
}

let senateNbLoading = false;
function loadSenateNotebooksLazy() {
  if (window.LyraMemoryNotebook && typeof nbSharedAdapters === 'function') return;
  if (senateNbLoading) return;
  senateNbLoading = true;
  const orgHost = $('senate-org-memory-host');
  const chHost = $('role-charter-panel');
  if (orgHost && !orgHost.childElementCount) orgHost.append(h('p', { class: 'muted', text: 'Loading SPQR memory\u2026' }));
  if (chHost && !chHost.childElementCount) chHost.append(h('p', { class: 'muted', text: 'Loading Senator memory\u2026' }));
  ensureMemoryNotebook().then(() => {
    senateNbLoading = false;
    if (orgHost && !SENATE_NB.org) clear(orgHost);
    if (chHost && !SENATE_NB.charter) clear(chHost);
    renderSenateOrgMemory();
    renderRoles();
    syncSenateNotebooks();
  }, (err) => {
    senateNbLoading = false;
    if (orgHost) renderLazyError(orgHost, () => syncSenateNotebooks(), err);
    if (chHost) renderLazyError(chHost, () => syncSenateNotebooks(), err);
  });
}

function syncSenateNotebooks() {
  if (isGuest() || !S.board || currentTab() !== 'senate' || senateTab() !== 'governance' || $('senate-governance')?.hidden) return;
  if (!window.LyraMemoryNotebook || typeof nbSharedAdapters !== 'function') {
    loadSenateNotebooksLazy();
    return;
  }
  const orgNb = ensureSenateOrgNotebook();
  if (orgNb && SENATE_NB.orgDirty) {
    SENATE_NB.orgDirty = false;
    orgNb.refresh();
  }
  const chNb = ensureCharterNotebook();
  if (chNb && SENATE_NB.charterDirty.has('senator')) {
    SENATE_NB.charterDirty.delete('senator');
    chNb.refresh();
  }
  if (orgNb && orgNb.getLayer && orgNb.getLayer() === 'skills' && orgNb.skills) orgNb.skills.activate();
  if (chNb && chNb.getLayer && chNb.getLayer() === 'skills' && chNb.skills) chNb.skills.activate();
}

function finishCharterJump() {
  const jump = SENATE_NB.charterJump;
  if (!jump || jump.tier !== 'senator' || !SENATE_NB.charter) return;
  if (SENATE_NB.charter.highlightRow(jump.id)) SENATE_NB.charterJump = null;
}

// A charter citation jump (openSenateCharter in app.js) lands here once this bundle has loaded.
function senateJumpToCharter(entryId) {
  SENATE_NB.charterJump = entryId != null ? { tier: 'senator', id: entryId } : null;
  renderSenate(false);
  window.LyraSenate?.goToSection?.('roles-title', { focus: false });
  const chNb = ensureCharterNotebook();
  if (chNb && entryId != null) chNb.setJumpTarget(entryId);
}

function isMigrationDismissed() {
  try { return localStorage.getItem(CHARTER_DISMISSED_KEY) === '1'; } catch (_e) { return false; }
}

function renderCharterMigrationBanner() {
  const banner = $('charter-migration-banner');
  if (!banner) return;
  const notice = S.board?.charter_migration_notice;
  const show = S.role === 'owner' && !!(notice && notice.imported_count > 0) && !isMigrationDismissed();
  banner.hidden = !show;
  if (show) {
    const n = notice.imported_count;
    $('charter-migration-text').textContent =
      `Imported ${n} entr${n === 1 ? 'y' : 'ies'} from legacy Info and Charter texts: please review the entry split.`;
  }
}

$('charter-migration-dismiss')?.addEventListener('click', () => {
  try { localStorage.setItem(CHARTER_DISMISSED_KEY, '1'); } catch (_e) {}
  renderCharterMigrationBanner();
});

function renderRoles() {
  const sec = $('role-charters-section');
  const supported = !!(S.board && (S.board.charter_revisions || S.board.charter_counts));
  if (sec) {
    const wasUnavailable = sec.dataset.govUnavailable === '1';
    sec.dataset.govUnavailable = supported ? '' : '1';
    if (!supported) { sec.hidden = true; if (!wasUnavailable) window.LyraSenate?.syncNav?.(); return; }
    if (wasUnavailable) window.LyraSenate?.syncNav?.();
  } else if (!supported) return;
  renderCharterMigrationBanner();
  ensureCharterNotebook();
}

async function showInviteCode(code, who, handle) {
  const seq = ++showCodeSeq;
  const box = clear($('invite-code'));
  box.hidden = false;
  if (!window.LyraConnectPrompt) {
    box.append(h('p', { class: 'muted', text: 'Loading connect prompt\u2026' }));
    try {
      await ensureConnectPrompt();
    } catch (err) {
      if (seq === showCodeSeq) renderLazyError(box, () => showInviteCode(code, who, handle), err);
      return;
    }
    if (seq !== showCodeSeq || !S.me || $('main').hidden || !window.LyraConnectPrompt) return;
    clear(box);
  }
  if (seq !== showCodeSeq || !S.me || $('main').hidden) return;
  const CP = window.LyraConnectPrompt;
  let mode = CP.DEFAULT_MODE;
  let flashTimer = null;
  const status = h('span', { class: 'invite-status', role: 'status', 'aria-live': 'polite' });

  const promptText = (m) => CP.buildInviteConnectPrompt({ mode: m, code: code, handle: handle || '', displayName: who || '' });
  const pre = h('pre', { class: 'connect-prompt', tabindex: '0', 'aria-label': 'Connect prompt', text: promptText(mode) });
  const codeNode = h('code', { text: code });

  const modeEntries = [];
  const toggle = h('div', { class: 'seg ctl-seg invite-mode', role: 'radiogroup', 'aria-label': 'Connect prompt style' });
  CP.MODES.forEach((m) => {
    const on = m.id === mode;
    const btn = h('button', {
      type: 'button', class: 'seg-btn', role: 'radio', 'data-invite-mode': m.id,
      'aria-checked': String(on), tabindex: on ? '0' : '-1',
      onclick: () => setMode(m.id, false),
    }, m.label);
    modeEntries.push({ id: m.id, btn });
    toggle.append(btn);
  });
  function setMode(next, focus) {
    if (next !== mode) {
      mode = next;
      modeEntries.forEach((e) => {
        const on = e.id === mode;
        e.btn.setAttribute('aria-checked', String(on));
        e.btn.tabIndex = on ? 0 : -1;
      });
      pre.textContent = promptText(mode);
    }
    if (focus) {
      const active = modeEntries.find((e) => e.id === mode);
      if (active) active.btn.focus();
    }
  }
  toggle.addEventListener('keydown', (ev) => {
    if (ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    let idx = modeEntries.findIndex((e) => e.id === mode);
    if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') idx = (idx + 1) % modeEntries.length;
    else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') idx = (idx - 1 + modeEntries.length) % modeEntries.length;
    else if (ev.key === 'Home') idx = 0;
    else if (ev.key === 'End') idx = modeEntries.length - 1;
    else return;
    ev.preventDefault();
    setMode(modeEntries[idx].id, true);
  });

  const say = (text, ok) => {
    clearTimeout(flashTimer);
    status.textContent = text;
    status.classList.toggle('is-ok', !!ok);
    flashTimer = setTimeout(() => { status.textContent = ''; status.classList.remove('is-ok'); }, 2400);
  };
  const copyOrFail = async (text, selectNode) => {
    // Use async Clipboard API when available, or hidden textarea fallback on plain-HTTP LANs.
    const ok = await copyText(text);
    say(ok ? 'Copied' : 'Select the text and copy it', ok);
    if (!ok && selectNode) {
      const range = document.createRange();
      range.selectNodeContents(selectNode);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    }
  };

  box.append(
    h('strong', { text: `One-time invite${who ? ` for ${who}` : ''} (shown once, expires in 24 hours)` }),
    codeNode,
    toggle, pre,
    h('div', { class: 'invite-actions' },
      h('button', { type: 'button', class: 'primary ctl-face', onclick: () => copyOrFail(promptText(mode), pre) }, 'Copy connect prompt'),
      h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => copyOrFail(code, codeNode) }, 'Copy code'),
      status),
    h('span', { class: 'muted', text: 'Paste into an AI agent on the target host to connect via Legatus (recommended; see docs/QUICK_CONNECT.md). For an open Claude Code session, /lyra-link join also works.' }));
  box.scrollIntoView({ block: 'nearest' });
}

// --- Senate Servers: node list, detail, add, edit and delete (loading stays in app.js) ---------

function fmtCoord(lat, lon) {
  if (lat == null || lon == null) return null;
  const f = (v, pos, neg) => `${fmtNum(Math.abs(v), 2)}° ${v >= 0 ? pos : neg}`;
  return `${f(lat, 'N', 'S')}, ${f(lon, 'E', 'W')}`;
}

function serverWhere(n) { return [n.city, n.region].filter(Boolean).join(', '); }

function serverPill(status) {
  const cls = { active: 'ok', maintenance: 'warn', offline: 'bad' }[status] || '';
  return h('span', { class: 'pill ' + cls, text: SERVER_STATUS_LABEL[status] || status });
}

function renderServers() {
  const sv = S.servers;
  const ae = document.activeElement;
  const pagerBox = $('servers-pager');
  const pagerDir = ae && pagerBox && pagerBox.contains(ae) ? ae.dataset.pagerDir : null;
  const counts = B.serverCounts(sv.list);
  $('servers-count').textContent = !sv.loaded ? 'Loading…'
    : `${counts.total} node${counts.total === 1 ? '' : 's'}, ${counts.active} active`;
  $('servers-error').textContent = sv.error;
  const chips = clear($('servers-status'));
  [['all', 'All', counts.total]].concat(B.SERVER_STATUSES.map((s) => [s, SERVER_STATUS_LABEL[s], counts[s]])).forEach(([k, label, n]) =>
    chips.append(h('button', { type: 'button', class: 'filter ctl-face is-compact', 'aria-pressed': String(sv.status === k), 'data-status': k,
      onclick: () => { sv.status = k; sv.page = 1; renderServers(); } },
    k === 'all' ? null : h('span', { class: 'sv-dot is-' + k, 'aria-hidden': 'true' }), label,
    h('span', { class: 'filter-n tnum', text: String(n) }))));
  const shown = B.filterServers(sv.list, { text: sv.text, status: sv.status });
  const unplaced = MOD.map ? shown.filter((n) => !MOD.map.project(n.lat, n.lon)).length : 0;

  const mapBox = clear($('servers-map'));
  if (MOD.map) {
    mapBox.append(MOD.map.render(document, { nodes: shown, selectedId: sv.selectedId, hoverId: sv.hoverId,
      label: `Server locations, ${shown.length - unplaced} on the map`,
      onSelect: (n) => selectServer(n.id, { fromMap: true }), onHover: (n) => hoverServer(n ? n.id : null) }));
  } else if (sv.mapErr) {
    renderLazyError(mapBox, () => { sv.mapErr = null; renderServers(); }, sv.mapErr);
  } else {
    mapBox.append(h('p', { class: 'muted', text: 'Loading map\u2026' }));
    if (!sv.mapLoading) {
      sv.mapLoading = true;
      ensureWorldMap().then(() => {
        sv.mapLoading = false;
        sv.mapErr = null;
        renderServers();
      }, (err) => {
        sv.mapLoading = false;
        sv.mapErr = err;
        renderServers();
      });
    }
  }
  if (unplaced) {
    mapBox.append(h('p', { class: 'muted note servers-unplaced',
      text: `${unplaced} node${unplaced === 1 ? ' has' : 's have'} no coordinates and ${unplaced === 1 ? 'is' : 'are'} listed only.` }));
  }

  const paged = B.paginate(shown, sv.page || 1, B.LIST_PAGE_SIZE);
  sv.page = paged.page;
  const list = clear($('servers-list'));
  if (!shown.length) {
    list.append(h('p', { class: 'list-empty', text: !sv.loaded ? 'Loading servers…'
      : sv.list.length ? 'No servers match this filter.' : 'No servers yet. Add the first one.' }));
  }
  for (const n of paged.items) {
    const sel = n.id === sv.selectedId;
    const row = h('button', { type: 'button', class: 'server-row' + (sel ? ' is-selected' : '') + (n.id === sv.hoverId ? ' is-hover' : ''),
      'aria-pressed': String(sel), 'data-id': n.id,
      onclick: () => selectServer(n.id, {}),
      onpointerenter: () => hoverServer(n.id), onpointerleave: () => hoverServer(null) },
    h('span', { class: 'sv-dot is-' + n.status, 'aria-hidden': 'true' }),
    h('span', { class: 'sv-name' }, h('strong', { class: 'clip', text: n.name || n.slug }),
      h('span', { class: 'muted clip sv-slug', text: n.slug })),
    h('span', { class: 'sv-status', text: SERVER_STATUS_LABEL[n.status] || n.status }),
    h('span', { class: 'sv-where clip', text: serverWhere(n) || 'No location' }),
    h('span', { class: 'sv-addr clip', text: n.address || '' }));
    list.append(h('div', { role: 'listitem', class: 'server-item' }, row));
  }
  renderPagerSlot('servers-pager', paged.page, paged.pages, shown.length, B.LIST_PAGE_SIZE, 'Server pages',
    (p, dir) => {
      sv.page = p;
      renderServers();
      focusListPager($('servers-pager'), dir, list.querySelector('.server-row'));
    });
  if (pagerDir) focusListPager(pagerBox, pagerDir, list.querySelector('.server-row'));
  renderServerDetail();
}

function renderServerDetail() {
  const sv = S.servers;
  const box = clear($('servers-detail'));
  const n = sv.list.find((x) => x.id === sv.selectedId);
  if (!n) {
    box.append(h('p', { class: 'muted servers-hint', text: sv.list.length
      ? 'Select a server on the map or in the list to see its details.' : 'Servers you add appear on the map and here.' }));
    return;
  }
  const kv = h('dl', { class: 'kv' });
  const add = (k, v) => { if (v != null && v !== '') kv.append(h('dt', { text: k }), h('dd', {}, v)); };
  add('Slug', h('code', { class: 'sv-code', text: n.slug }));
  add('Kind', SERVER_KIND_LABEL[n.kind] || n.kind);
  add('Provider', n.provider);
  add('Location', serverWhere(n));
  add('Coordinates', fmtCoord(n.lat, n.lon) || 'not set');
  add('Address', n.address ? h('code', { class: 'sv-code', text: n.address }) : null);
  add('Lyra host', n.host_ref ? (hostRow(n.host_ref) ? `${hostName(n.host_ref)} (${n.host_ref})` : n.host_ref) : null);
  add('Purpose', n.purpose);
  add('Notes', n.notes);
  add('Updated', n.updated_at ? agoNode(n.updated_at) : null);
  box.append(h('div', { class: 'sv-detail-head' }, h('span', { class: 'sv-dot is-' + n.status, 'aria-hidden': 'true' }),
    h('h3', { class: 'sv-detail-name', text: n.name || n.slug }), serverPill(n.status)),
  kv,
  h('div', { class: 'rail-actions' },
    h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => openServerDialog(n) }, 'Edit server'),
    h('button', { type: 'button', class: 'danger ctl-face', onclick: () => deleteServer(n) }, 'Delete')));
}

function selectServer(id, opts) {
  const sv = S.servers;
  sv.selectedId = sv.selectedId === id && !(opts && opts.fromMap) ? null : id;
  if (opts && opts.fromMap) {
    const shown = B.filterServers(sv.list, { text: sv.text, status: sv.status });
    const idx = shown.findIndex((x) => x.id === id);
    if (idx >= 0) {
      const wantPage = B.pageForIndex(idx, B.LIST_PAGE_SIZE);
      if (wantPage !== (sv.page || 1)) {
        sv.page = wantPage;
        renderServers();
      }
    }
  }
  const map = document.querySelector('#servers-map .wmap');
  if (map && MOD.map) MOD.map.mark(map, { selectedId: sv.selectedId, hoverId: sv.hoverId });
  document.querySelectorAll('.server-row').forEach((r) => {
    const sel = sv.selectedId != null && r.dataset.id === String(sv.selectedId);
    r.classList.toggle('is-selected', sel);
    r.setAttribute('aria-pressed', String(sel));
  });
  renderServerDetail();
  const row = document.querySelector(`.server-row[data-id="${id}"]`);
  if (row && opts && opts.fromMap) row.scrollIntoView({ block: 'nearest' });
}

// Hover links a pin and its row without rebuilding either.
function hoverServer(id) {
  const sv = S.servers;
  if (sv.hoverId === id) return;
  sv.hoverId = id;
  const map = document.querySelector('#servers-map .wmap');
  if (map && MOD.map) MOD.map.mark(map, { selectedId: sv.selectedId, hoverId: id });
  document.querySelectorAll('.server-row').forEach((r) => r.classList.toggle('is-hover', id != null && r.dataset.id === String(id)));
}

$('servers-filter').addEventListener('input', (ev) => { S.servers.text = ev.target.value; S.servers.page = 1; renderServers(); });
$('server-add').addEventListener('click', () => openServerDialog(null));

const SERVER_FIELDS = { name: 'sv-name', slug: 'sv-slug', kind: 'sv-kind', status: 'sv-status', provider: 'sv-provider',
  city: 'sv-city', region: 'sv-region', lat: 'sv-lat', lon: 'sv-lon', address: 'sv-address', host_ref: 'sv-host',
  purpose: 'sv-purpose', notes: 'sv-notes' };

function openServerDialog(n) {
  editingServer = n;
  $('server-dialog-title').textContent = n ? 'Edit server' : 'Add server';
  $('sv-submit').textContent = n ? 'Save server' : 'Add server';
  const kind = clear($('sv-kind'));
  B.SERVER_KINDS.forEach((k) => kind.append(h('option', { value: k, text: SERVER_KIND_LABEL[k] || k })));
  const status = clear($('sv-status'));
  B.SERVER_STATUSES.forEach((k) => status.append(h('option', { value: k, text: SERVER_STATUS_LABEL[k] || k })));
  for (const [key, id] of Object.entries(SERVER_FIELDS)) {
    const v = n ? n[key] : (key === 'kind' ? 'server' : key === 'status' ? 'active' : '');
    $(id).value = v == null ? '' : String(v);
    $(id).removeAttribute('aria-invalid');
  }
  $('sv-error').textContent = '';
  $('server-dialog').showModal();
  $('sv-name').focus();
}

function readServerForm() {
  const out = {};
  for (const [key, id] of Object.entries(SERVER_FIELDS)) out[key] = $(id).value.trim();
  out.slug = out.slug.toLowerCase();
  return out;
}

$('server-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const f = readServerForm();
  const errs = B.serverErrors(f);
  for (const [key, id] of Object.entries(SERVER_FIELDS)) {
    if (errs[key]) $(id).setAttribute('aria-invalid', 'true'); else $(id).removeAttribute('aria-invalid');
  }
  const keys = Object.keys(SERVER_FIELDS).filter((k) => errs[k]);
  if (keys.length) {
    $('sv-error').textContent = keys.map((k) => errs[k]).join(' ');
    $(SERVER_FIELDS[keys[0]]).focus();
    return;
  }
  const opt = (v) => (v === '' ? null : v);
  const body = { slug: f.slug, name: f.name, kind: f.kind || 'server', status: f.status || 'active',
    provider: opt(f.provider), city: opt(f.city), region: opt(f.region), address: opt(f.address), host_ref: opt(f.host_ref),
    purpose: opt(f.purpose), notes: opt(f.notes),
    lat: f.lat === '' ? null : Number(f.lat), lon: f.lon === '' ? null : Number(f.lon) };
  const was = editingServer;
  $('sv-submit').disabled = true;
  try {
    const r = was ? await api('PATCH', `/api/v1/servers/${was.id}`, body) : await api('POST', '/api/v1/servers', body);
    $('server-dialog').close();
    S.servers.selectedId = r.server.id;
    toast(`${was ? 'Saved' : 'Added'} ${r.server.name}.`, 'ok');
    await loadServers();
  } catch (e) {
    $('sv-error').textContent = e.data && e.data.error === 'server_exists'
      ? 'A server with this slug already exists. Choose another slug.' : e.message;
    if (e.data && e.data.error === 'server_exists') { $('sv-slug').setAttribute('aria-invalid', 'true'); $('sv-slug').focus(); }
  } finally {
    $('sv-submit').disabled = false;
  }
});

async function deleteServer(n) {
  if (!await confirmDialog('delete-server', { id: n.id, display_name: n.name })) return;
  try {
    await api('DELETE', `/api/v1/servers/${n.id}`);
    if (S.servers.selectedId === n.id) S.servers.selectedId = null;
    toast(`Deleted ${n.name}.`, 'ok');
    await loadServers();
  } catch (e) {
    toast(`Could not delete ${n.name}: ${e.message}`, 'bad');
  }
}
