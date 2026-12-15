// Lyra Senate UI (Governance scene, role badges, Co-Consuls, popovers, Senators,
// Agent control, Account pools, Invites, and Server Storage cleanup).
// Lazy-loaded on demand when the Senate tab opens.
(function (root) {
  'use strict';

  // The single-consul response predates the two-seat Senate.
  const CONSUL_SEATS = 2;

  function listRow(...kids) { return h('div', { class: 'list-row' }, ...kids); }

  // Task #77 §4, §11: the scene's SVGs and columns are built ONCE per page load and reused by every re-render, so the
  // same-document ids they define exist exactly once. Nodes only (createElementNS); colours come from CSS classes.
  function svgEl(tag, attrs, ...kids) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, String(v));
    el.append(...kids);
    return el;
  }
  let senateSceneBuilt = false;
  let senateTexN = 0;
  // A stone part gets an absolutely placed, multiplied texture overlay; neighbouring columns use different seeds (§4.5).
  function senateTex(el, id, ashlar) {
    const t = svgEl('svg', { class: 'tex', 'aria-hidden': 'true', focusable: 'false', preserveAspectRatio: 'none' });
    if (ashlar) t.append(svgEl('rect', { width: '100%', height: '100%', fill: 'url(#senate-ashlar)' }));
    t.append(svgEl('rect', { width: '100%', height: '100%', filter: `url(#${id || 'senate-marble-' + (senateTexN++ % 5 + 1)})` }));
    el.prepend(t);
    return el;
  }
  function senatePillar() { return senateTex(h('span', { class: 'pillar', 'aria-hidden': 'true' }, h('span', { class: 'grime' }))); }

  function buildSenateScene() {
    if (senateSceneBuilt) return;
    senateSceneBuilt = true;
    const host = $('senate-title').closest('section');
    // §4.1 stars: 340 circles from a fixed-seed generator, a third along the faint band, every 17th twinkles.
    const sky = svgEl('svg', { class: 'stars', viewBox: '0 0 1600 400', preserveAspectRatio: 'xMidYMid slice', 'aria-hidden': 'true', focusable: 'false' });
    let seed = 11;
    const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    const stars = svgEl('g');
    for (let i = 0; i < 340; i++) {
      let x = rnd() * 1600, y = Math.pow(rnd(), 1.2) * 330;
      if (rnd() < .35) { x = rnd() * 1600; y = Math.max(4, Math.min(320, .42 * (1600 - x) - 300 + (rnd() - .5) * 120)); }
      const r = .32 + Math.pow(rnd(), 4) * 1.15, t = rnd();
      stars.append(svgEl('circle', { class: 'star' + (t < .2 ? ' cool' : t > .9 ? ' warm' : '') + (i % 17 === 0 ? ' twinkle' : ''),
        cx: x.toFixed(1), cy: y.toFixed(1), r: r.toFixed(2), opacity: (.25 + Math.pow(rnd(), .7) * .75).toFixed(2) }));
    }
    sky.append(stars);
    // §4.1 clouds: an 1800 px stitched noise tile repeated by feTile BEFORE blur and lighting, so the loop has no seam.
    const cloudSvg = svgEl('svg', { viewBox: '0 0 3840 300', width: 3840, height: 300, 'aria-hidden': 'true', focusable: 'false' });
    const cf = svgEl('filter', { id: 'senate-cloud-f', filterUnits: 'userSpaceOnUse', x: 0, y: 0, width: 3840, height: 300, 'color-interpolation-filters': 'sRGB' },
      svgEl('feTurbulence', { type: 'fractalNoise', baseFrequency: '0.0026 0.0068', numOctaves: 5, seed: 23, stitchTiles: 'stitch', x: 0, y: 0, width: 1800, height: 300, result: 'tile' }),
      svgEl('feTile', { in: 'tile', result: 'noise' }),
      svgEl('feColorMatrix', { in: 'noise', type: 'matrix', values: '0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  2.7 0 0 0 -1.18', result: 'mask' }),
      svgEl('feGaussianBlur', { in: 'noise', stdDeviation: 1.2, result: 'soft' }),
      svgEl('feDiffuseLighting', { in: 'soft', 'lighting-color': '#ffffff', surfaceScale: 7, diffuseConstant: 1.25, result: 'lit' },
        svgEl('feDistantLight', { azimuth: 250, elevation: 42 })),
      svgEl('feComposite', { in: 'lit', in2: 'mask', operator: 'in', result: 'cloud' }),
      svgEl('feGaussianBlur', { in: 'cloud', stdDeviation: .8 }));
    cloudSvg.append(svgEl('defs', {}, cf), svgEl('rect', { width: 3840, height: 300, filter: 'url(#senate-cloud-f)' }));
    const skyBox = h('div', { class: 'senate-sky', 'aria-hidden': 'true' }, sky, h('div', { class: 'senate-clouds', 'aria-hidden': 'true' }, cloudSvg));
    // §4.5 materials: the limestone filter (soft tonal drift under fine grain) in five column seeds, a wide and a roof variant,
    // and the ashlar pattern, all in one hidden, zero-size (but rendered) defs SVG.
    const cm = (inp, vals, out) => svgEl('feColorMatrix', { in: inp, type: 'matrix', values: vals, result: out });
    const limestone = (id, sd, inShape) => {
      const f = svgEl('filter', { id, x: 0, y: 0, width: '100%', height: '100%', 'color-interpolation-filters': 'sRGB' },
        svgEl('feTurbulence', { type: 'fractalNoise', baseFrequency: '0.012', numOctaves: 3, seed: sd, result: 'c' }),
        cm('c', '0 0 0 0 .7  0 0 0 0 .68  0 0 0 0 .64  .35 0 0 0 -.12', 'drift'),
        svgEl('feTurbulence', { type: 'fractalNoise', baseFrequency: '0.9', numOctaves: 2, seed: sd + 40, result: 'g' }),
        cm('g', '0 0 0 0 .55  0 0 0 0 .53  0 0 0 0 .5  0 0 0 .22 -.09', 'grain'),
        svgEl('feMerge', { result: 'tex' }, svgEl('feMergeNode', { in: 'drift' }), svgEl('feMergeNode', { in: 'grain' })));
      if (inShape) f.append(svgEl('feComposite', { in: 'tex', in2: 'SourceAlpha', operator: 'in', result: 'texIn' }),
        svgEl('feBlend', { in: 'texIn', in2: 'SourceGraphic', mode: 'multiply' }));
      return f;
    };
    const mdefs = svgEl('defs', {}, ...[3, 7, 11, 19, 29].map((sd, i) => limestone('senate-marble-' + (i + 1), sd)),
      limestone('senate-marble-wide', 5), limestone('senate-marble-roof', 13, true),
      svgEl('pattern', { id: 'senate-ashlar', width: 96, height: 30, patternUnits: 'userSpaceOnUse' },
        svgEl('path', { class: 'ashlar-joint', d: 'M0 .5H96M0 15.5H96M.5 0V15M48.5 15V30' }),
        svgEl('path', { class: 'ashlar-arris', d: 'M0 1.5H96M0 16.5H96' })));
    const defsSvg = svgEl('svg', { class: 'senate-defs', width: 0, height: 0, 'aria-hidden': 'true', focusable: 'false' }, mdefs);
    // §4.2 the roof: cornice, the shadow under it, the recessed tympanum (darkening under the cornice), one acroterion.
    const roofSvg = svgEl('svg', { viewBox: '0 0 720 120', preserveAspectRatio: 'none', 'aria-hidden': 'true', focusable: 'false' },
      svgEl('defs', {}, svgEl('linearGradient', { id: 'senate-tym-g', x1: 0, y1: 0, x2: 0, y2: 1 },
        svgEl('stop', { offset: 0, class: 'tym-1' }), svgEl('stop', { offset: .45, class: 'tym-2' }), svgEl('stop', { offset: 1, class: 'tym-3' }))),
      svgEl('g', { filter: 'url(#senate-marble-roof)' },
        svgEl('polygon', { class: 'r-cornice', points: '0,120 360,6 720,120' }),
        svgEl('polygon', { class: 'r-shadow', points: '24,117 360,17 696,117' }),
        svgEl('polygon', { class: 'r-tympanum', fill: 'url(#senate-tym-g)', points: '38,116 360,25 682,116' }),
        svgEl('path', { class: 'r-acro', d: 'M348,9 C350,-4 356,-9 360,-14 C364,-9 370,-4 372,9 Z' })));
    const roof = h('div', { class: 'senate-roof' }, roofSvg);
    const beam = senateTex(h('div', { class: 'senate-beam' }, h('div', { id: 'senate-counts', class: 'senate-counts' })), 'senate-marble-wide');
    const cols = (cls, n) => { const box = h('div', { class: cls }); for (let i = 0; i < n; i++) box.append(senatePillar()); return box; };
    const wing = (side) => h('div', { class: 'senate-wing ' + side, 'aria-hidden': 'true' }, cols('wing-cols', 30));
    const fill = (side) => h('div', { class: 'porch-fill ' + side, 'aria-hidden': 'true' }, cols('fill-cols', 8));
    const porch = h('div', { class: 'senate-porch' }, senatePillar(), fill('is-left'), $('senate-status'), fill('is-right'), senatePillar());
    senateTex(porch, 'senate-marble-wide', true);
    const steps = h('div', { class: 'senate-steps', 'aria-hidden': 'true' },
      senateTex(h('span'), 'senate-marble-wide'), senateTex(h('span'), 'senate-marble-wide'), senateTex(h('span'), 'senate-marble-wide'));
    const facade = h('div', { class: 'senate-facade' }, roof, beam, wing('is-left'), porch, wing('is-right'), steps);
    $('senate-error').before(h('div', { class: 'senate-scene' }, defsSvg, skyBox, facade));
  }

  // Role badge edits stay in the preview until the owner saves them.
  // Task #77 §4a: short labels in the compact editor; the full names stay the accessible names and tooltips.
  const BADGE_FIELDS = { face: ['Face', 'Face color'], ink: ['Glyph', 'Glyph color'], rim: ['Edge', 'Edge color'] };
  function badgesEnabled() { return !!(S.board && S.board.role_badges && MOD.av && MOD.av.setRoleBadges); }
  const badgeDrafts = new Map();
  let badgeFormKey = '';
  let savingBadge = false;

  function renderRoleBadges() {
    const badges = S.board && S.board.role_badges;
    if (!badgesEnabled()) { if (POP.open === 'badge') closePop(false); return; }
    const role = $('badge-role').value;
    $('badge-pop-title').textContent = `${MOD.av.roleLabel(role)} badge`;
    const draft = badgeDrafts.get(role) || badges[role];
    const key = JSON.stringify([role, draft, badges[role], savingBadge, effectiveTheme()]);
    if (key === badgeFormKey) return;
    badgeFormKey = key;
    const glyph = $('badge-glyph');
    if (!glyph.options.length) {
      for (const value of MOD.av.badgeGlyphs) glyph.append(h('option', { value, text: value[0].toUpperCase() + value.slice(1) }));
      for (const [name, [short, full]] of Object.entries(BADGE_FIELDS)) {
        const input = h('input', { id: 'badge-' + name, type: 'color', 'data-color': name, 'aria-label': full });
        $('badge-colors').append(h('label', { class: 'badge-color', 'data-tip': full }, input, h('span', { 'aria-hidden': 'true', text: short })));
      }
    }
    glyph.value = draft.glyph;
    const preview = MOD.av.el({ display_name: MOD.av.roleLabel(role), role }, 'lg',
      { label: 'Badge preview', badgePreview: draft });
    $('badge-preview').replaceChildren(preview);
    const mark = preview.querySelector('.avatar-role');
    // Resolve the actual light/dark CSS defaults for colors the owner has not overridden.
    const sample = h('span', { 'aria-hidden': true });
    mark.append(sample);
    const ctx = document.createElement('canvas').getContext('2d');
    for (const name of Object.keys(BADGE_FIELDS)) {
      sample.style.color = 'var(--role-' + name + ')';
      ctx.fillStyle = getComputedStyle(sample).color;
      $('badge-' + name).value = draft[name] || ctx.fillStyle;
    }
    sample.remove();
    for (const field of $('role-badge-form').elements) field.disabled = savingBadge;
    $('badge-save').disabled = savingBadge || !badgeDrafts.has(role);
  }


  // Colour inputs send `input` while picking; select.js's glyph select reports a pick as `change` only (john #4673).
  // Both land here, and a repeat with the same value changes nothing.
  function onBadgeField(ev) {
    const field = ev.target;
    const name = field.id === 'badge-glyph' ? 'glyph' : field.dataset.color;
    if (!name || savingBadge) return;
    const role = $('badge-role').value;
    const saved = S.board.role_badges[role];
    const draft = { ...(badgeDrafts.get(role) || saved), [name]: field.value };
    if (Object.keys(saved).every((k) => saved[k] === draft[k])) badgeDrafts.delete(role);
    else badgeDrafts.set(role, draft);
    $('badge-feedback').textContent = '';
    renderRoleBadges();
  }

  async function saveRoleBadge(reset) {
    const role = $('badge-role').value;
    if (savingBadge || (!reset && !badgeDrafts.has(role))) return;
    savingBadge = true;
    renderRoleBadges();
    try {
      const path = '/api/v1/senate/role-badges/' + role;
      if (reset) await api('DELETE', path);
      else await api('PUT', path, badgeDrafts.get(role));
      badgeDrafts.delete(role);
      await loadBoard();
      $('badge-feedback').textContent = reset ? 'Default badge restored.' : 'Badge saved.';
    } catch (err) {
      $('badge-feedback').textContent = err.message || 'Could not save the badge.';
    } finally {
      savingBadge = false;
      renderRoleBadges();
    }
  }

  // --- Governance navigation (Task #321 switch-style tablist/tabpanel) --------------------------
  const GOV = { links: [], key: '', activeId: null };
  const GOV_GROUPS = [
    ['Agent', new Set(['senate-title', 'senators-title', 'control-title', 'invite-title'])],
    ['Knowledge', new Set(['org-memory-title', 'roles-title'])],
    ['Infrastructure', new Set(['connectors-title', 'api-spend-title', 'pools-title', 'storage-title'])],
    ['Rules', new Set(['policy-hooks-title'])],
  ];

  function govGroupFor(id) {
    for (const [label, ids] of GOV_GROUPS) if (ids.has(id)) return label;
    return null;
  }

  function govSections() {
    return Array.from(document.querySelectorAll('#senate-governance > .gov-body > section.admin-section'))
      .filter((sec) => sec.dataset.govUnavailable !== '1' && sec.querySelector(':scope > h2'));
  }

  function scrollGovPillIntoView(entry) {
    const list = $('gov-nav-list');
    if (!entry || !list || list.scrollWidth <= list.clientWidth + 1) return;
    const lr = list.getBoundingClientRect();
    const ar = entry.a.getBoundingClientRect();
    if (!ar.width) return;
    if (ar.left < lr.left) list.scrollLeft -= lr.left - ar.left + 12;
    else if (ar.right > lr.right) list.scrollLeft += ar.right - lr.right + 12;
  }

  function keepFocusedTargetOnscreen(el) {
    if (!el || typeof el.scrollIntoView !== 'function') return;
    try { el.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' }); }
    catch (_e) { el.scrollIntoView(false); }
  }

  function selectGovSection(entry, { focusTab = false, focusHeading = false, scrollPill = true, resetScroll = false } = {}) {
    if (!entry || !GOV.links.length) return;
    const changed = GOV.activeId !== entry.h2.id;
    GOV.activeId = entry.h2.id;
    for (const l of GOV.links) {
      const on = l === entry;
      l.sec.hidden = !on;
      l.a.setAttribute('aria-selected', String(on));
      l.a.tabIndex = on ? 0 : -1;
    }
    const pane = $('pane-senate');
    if ((changed || resetScroll) && pane) pane.scrollTop = 0;
    if ((changed || resetScroll) && scrollPill) scrollGovPillIntoView(entry);
    if (focusTab) {
      keepFocusedTargetOnscreen(entry.a);
      entry.a.focus({ preventScroll: true });
    } else if (focusHeading) {
      const target = entry.h2.id === 'pools-title' ? (poolPickers()[0] || entry.h2) : entry.h2;
      keepFocusedTargetOnscreen(target);
      target.focus({ preventScroll: true });
    }
  }

  function syncGovNav() {
    const secs = govSections();
    const key = secs.map((sec) => sec.querySelector(':scope > h2').id + '=' + sec.querySelector(':scope > h2').textContent.trim()).join('|');
    if (key === GOV.key && GOV.links.length) {
      const active = GOV.links.find((l) => l.h2.id === GOV.activeId) || GOV.links.find((l) => l.h2.id === 'senate-title') || GOV.links[0];
      selectGovSection(active, { scrollPill: false });
      return;
    }
    GOV.key = key;
    const list = clear($('gov-nav-list'));
    let prevGroup = null;
    GOV.links = secs.map((sec, i) => {
      const h2 = sec.querySelector(':scope > h2');
      if (!h2.id) h2.id = 'gov-section-' + (i + 1);
      if (!sec.id) sec.id = 'gov-panel-' + h2.id;
      h2.setAttribute('tabindex', '-1');
      const grp = govGroupFor(h2.id);
      if (grp && grp !== prevGroup) {
        prevGroup = grp;
        list.append(h('div', { class: 'gov-nav-group', role: 'presentation', 'aria-hidden': 'true', text: grp }));
      }
      const tabId = 'gov-tab-' + h2.id;
      const btn = h('button', {
        type: 'button', role: 'tab', id: tabId, class: 'gov-link',
        'data-section': h2.id, 'aria-controls': sec.id, 'aria-selected': 'false', tabindex: '-1',
        text: h2.textContent.trim(),
        onclick: () => selectGovSection(entry, { focusTab: true, resetScroll: true }),
      });
      sec.setAttribute('role', 'tabpanel');
      if (!sec.getAttribute('aria-labelledby')) sec.setAttribute('aria-labelledby', h2.id);
      const entry = { sec, h2, a: btn };
      list.append(btn);
      return entry;
    });
    const active = GOV.links.find((l) => l.h2.id === GOV.activeId)
      || GOV.links.find((l) => l.h2.id === 'senate-title')
      || GOV.links[0];
    if (active) selectGovSection(active, { scrollPill: false });
  }

  // Ctrl+K "/" commands (Task #258 R3) and charter jumps: switch to the Governance section by heading id.
  function goToSection(id, opts) {
    syncGovNav();
    const entry = GOV.links.find((l) => l.h2.id === id);
    if (entry) selectGovSection(entry, { focusHeading: opts?.focus !== false, resetScroll: true });
    return !!entry;
  }

  // --- Agent control: wake method, consumer liveness and a Wake action per admitted agent ------

  function renderControl() {
    // A refresh (Wake itself triggers one) keeps keyboard focus on the same agent's control.
    const ae = document.activeElement;
    const pagerBox = $('senate-control-pager');
    const pagerDir = ae && pagerBox && pagerBox.contains(ae) ? ae.dataset.pagerDir : null;
    const keep = ae && $('senate-control').contains(ae) && ae.closest('.control-row')
      ? ae.closest('.control-row').dataset.agentId : null;
    const box = clear($('senate-control'));
    const agents = stableAgents((S.board.agents || []).filter((a) => a.status === 'admitted'));
    if (!agents.length) {
      S.controlPage = 1;
      renderPagerSlot('senate-control-pager', 1, 1, 0, B.LIST_PAGE_SIZE, 'Agent control pages', () => {});
      box.append(h('p', { class: 'list-empty', text: 'No admitted agents.' }));
      return;
    }
    const paged = B.paginate(agents, S.controlPage || 1, B.LIST_PAGE_SIZE);
    S.controlPage = paged.page;
    for (const a of paged.items) {
      const ctrl = a.control || {};
      box.append(h('div', { class: 'control-row', role: 'row', 'data-agent-id': a.id },
        h('span', { class: 'control-who', role: 'cell' }, avatar(a, 'sm', { status: presenceDot(a) }),
          h('span', { class: 'control-name' }, h('strong', { class: 'clip', text: a.display_name }),
            h('span', { class: 'muted clip', text: '@' + a.handle }))),
        h('span', { class: 'control-status', role: 'cell' }, statusPill(a)),
        h('span', { class: 'control-consumer', role: 'cell' }, consumerNode(a)),
        h('span', { class: 'control-wake', role: 'cell', 'data-tip': ctrl.wake_target || wakeLabel(ctrl) }, wakeNode(ctrl)),
        h('span', { class: 'control-act', role: 'cell' }, wakeButton(a, 'ghost'))));
    }
    renderPagerSlot('senate-control-pager', paged.page, paged.pages, agents.length, B.LIST_PAGE_SIZE,
      'Agent control pages', (p, dir) => {
        S.controlPage = p;
        renderControl();
        focusListPager($('senate-control-pager'), dir, liveControl(box));
      });
    if (keep) {
      const b = box.querySelector(`.control-row[data-agent-id="${CSS.escape(keep)}"] .wake-btn`);
      if (b) b.focus({ preventScroll: true });
    } else if (pagerDir) {
      focusListPager(pagerBox, pagerDir, liveControl(box));
    }
  }

  // Task #77 §5: compact 64 px plaques in the porch, centred; a dashed "+" seat control opens #seat-pop, which holds
  // the existing #senate-form. §4a: the two count badges on the beam open the badge editor (#badge-pop).
  // A board refresh rebuilds the seats, the counts, the Senators bench and the invite rows. Keyboard focus stays on the
  // same control by its data-focus key (the roster's convention), or moves to a fallback when that control is gone
  // (jobs #4849: focus used to drop to <body>).
  function keepFocusIn(box) {
    const ae = document.activeElement;
    const sel = ae && ae.closest && ae.closest('.lyra-select')
      ? ae.closest('.lyra-select').querySelector(':scope > select') : null;
    const key = ae && box.contains(ae)
      ? ((ae.dataset && ae.dataset.focus) || (sel && sel.dataset && sel.dataset.focus) || null) : null;
    return (fallback) => {
      if (!key) return;
      const now = document.activeElement;
      if (now && now !== document.body && now.isConnected) return;        // focus already moved somewhere real
      const back = box.querySelector(`[data-focus="${CSS.escape(key)}"]`);
      const to = back && !back.disabled && (back.getClientRects().length || back.closest('.lyra-select')) ? back : fallback;
      if (to) to.focus({ preventScroll: true });
    };
  }

  function renderConsul() {
    const restoreFocus = keepFocusIn($('senate-title').closest('section'));
    const box = $('senate-status');
    const consuls = boardConsuls();
    const multi = Array.isArray(S.board.consuls);
    const seats = multi ? CONSUL_SEATS : 1;
    const full = consuls.length >= seats;
    box.classList.toggle('has-consul', consuls.length > 0);
    $('senate-title').closest('section').dataset.seats = String(consuls.length);
    const plaque = (consul) => {
      const ca = agentById(consul.id) || consul;
      const dot = presenceDot(Object.assign({ status: 'admitted' }, ca));
      return h('div', { class: 'consul-seat', 'data-consul-id': consul.id },
        avatar(ca, 'lg', { role: 'consul', status: dot }),
        h('div', { class: 'consul-name', text: consul.display_name }),
        h('div', { class: 'consul-meta' }, h('span', { class: 'clip', text: '@' + consul.handle }), statusPill(ca)),
        h('button', { type: 'button', class: 'danger consul-dismiss', 'data-focus': `dismiss-${consul.id}`, 'aria-label': `Dismiss ${consul.display_name} as Consul`,
          onclick: () => dismissConsul(consul, multi) }, 'Dismiss'));
    };
    const seatName = consuls.length ? 'Appoint a second Consul' : 'Appoint a Consul';
    const seatAdd = () => h('button', { type: 'button', id: 'seat-add', class: 'seat-add', 'data-focus': 'seat-add', 'aria-label': seatName, 'data-tip': seatName,
      'aria-haspopup': 'dialog', 'aria-controls': 'seat-pop', 'aria-expanded': String(POP.open === 'seat'),
      onclick: (ev) => togglePop('seat', ev.currentTarget) }, icon('plus', 16));
    // With the same number of seats filled, a refresh replaces only the plaques: the "+" keeps its node, and with it any
    // focus or hover (chris #4854). A change in filled seats rebuilds the hall.
    const shape = `${consuls.length}/${seats}`;
    const old = [...box.querySelectorAll('.consul-seat')];
    if (box.dataset.shape === shape && old.length === consuls.length) old.forEach((el, i) => el.replaceWith(plaque(consuls[i])));
    else {
      clear(box);
      box.dataset.shape = shape;
      if (!consuls.length) box.append(h('div', { class: 'seat-empty' }, seatAdd(), h('span', { class: 'seat-empty-note', text: 'No Consul appointed' })));
      else if (!full) box.append(h('div', { class: 'seat-solo' }, plaque(consuls[0]), seatAdd()));
      else consuls.forEach((c, i) => { if (i) box.append(senatePillar()); box.append(plaque(c)); });
    }
    // The lede is visually hidden (§5) but keeps its copy for screen readers and tests.
    $('senate-lede').textContent = (multi
      ? 'Up to two admitted agents serve together as Co-Consuls. '
      : 'One admitted agent serves as Consul. ')
      + 'Only the Owner appoints or dismisses a Consul, and a dismissed Consul keeps Senator standing. '
      + 'Each Consul may issue one-time agent invites with a recorded reason.';
    if (full) dropSeatPop();
    else {
      ensureSeatPop();
      $('seat-pop-title').textContent = seatName;
      const seated = new Set(consuls.map((c) => c.id));
      const sel = $('senate-agent');
      const keep = sel.value;                                 // the Owner's choice survives board refreshes
      clear(sel);
      const admitted = (S.board.agents || []).filter((a) => a.status === 'admitted' && !seated.has(a.id));
      sel.append(h('option', { value: '', text: admitted.length ? 'Choose an agent' : 'No other admitted agents' }));
      admitted.forEach((a) => sel.append(h('option', { value: a.id, text: `${a.display_name} (@${a.handle})` })));
      sel.value = admitted.some((a) => String(a.id) === keep) ? keep : '';   // ineligible now: choose again
      sel.disabled = !admitted.length;
      $('senate-form').querySelector('button[type="submit"]').disabled = !admitted.length;
    }
    $('senate-seats').textContent = !full ? (multi ? `${consuls.length} of ${CONSUL_SEATS} Consul seats filled.` : '')
      : multi ? 'Both Consul seats are taken. Dismiss a Consul to appoint another.'
        : 'The Consul seat is taken. Dismiss the Consul to appoint another.';
    renderSenateCounts(consuls.length);
    // A refresh rebuilds the seats and counts: re-anchor an open popover (the seat one is gone once the seats are full).
    if (POP.open === 'seat') reanchorPop($('seat-add'));
    else if (POP.open === 'badge') reanchorPop(document.querySelector(`.senate-count.is-${POP.role}`));
    restoreFocus($('senate-status'));
  }

  // The two badges are updated in place, so a board refresh never moves the keyboard or flickers a hovered tooltip
  // (chris #4854, Jobs #4853, §15). One is rebuilt only when it changes kind (button or plain badge); its coin repaints
  // with setRoleBadges like any other.
  function renderSenateCounts(consulCount) {
    const box = $('senate-counts');
    const senators = (S.board.senators || []).filter((x) => x.role !== 'consul').length;
    const editable = badgesEnabled();
    for (const [role, n, one, many] of [['consul', consulCount, 'Consul', 'Consuls'], ['senator', senators, 'Senator', 'Senators']]) {
      let el = box.querySelector(`.senate-count.is-${role}`);
      if (!el || (el.tagName === 'BUTTON') !== editable) {
        const coin = MOD.av && MOD.av.roleMark ? MOD.av.roleMark(role) : null;
        if (coin) coin.removeAttribute('data-tip');
        const kids = [coin, h('span', { class: 'senate-count-n tnum' })];
        const fresh = editable
          ? h('button', { type: 'button', class: `senate-count is-${role}`, 'data-focus': `count-${role}`, 'data-tip': `Edit the ${one} badge`,
            'aria-haspopup': 'dialog', 'aria-controls': 'badge-pop', onclick: (ev) => openBadgeEditor(role, ev.currentTarget) }, ...kids)
          : h('span', { class: `senate-count is-${role}`, role: 'img' }, ...kids);
        if (el) el.replaceWith(fresh); else box.append(fresh);
        el = fresh;
      }
      const label = `${n} ${n === 1 ? one : many}`;
      el.querySelector('.senate-count-n').textContent = String(n);
      el.setAttribute('aria-label', editable ? `${label}. Edit the ${one} badge` : label);
      if (editable) el.setAttribute('aria-expanded', String(POP.open === 'badge' && POP.role === role));
    }
  }

  // --- Task #77: one Senate popover at a time (the seat form or the badge editor) ----------------------------------
  const POP = { open: null, anchor: null, role: null };
  function popEl(kind) { return $(kind === 'seat' ? 'seat-pop' : 'badge-pop'); }

  // §11 (john #4673): the seat popover and its Appoint form are owner-only controls, so they are built here, on the
  // owner render path and only while a seat is free, from an inert <template>; at full seats they are removed.
  function ensureSeatPop() {
    if ($('seat-pop')) return;
    const tpl = $('seat-pop-tpl');
    tpl.after(tpl.content.cloneNode(true));
    bindPopKeys($('seat-pop'), 'seat');
    $('senate-form').addEventListener('submit', submitConsul);
    bindPickToSubmit($('senate-form'));
  }
  function dropSeatPop() {
    const el = $('seat-pop');
    if (!el) return;
    const hadFocus = el.contains(document.activeElement);
    if (POP.open === 'seat') closePop(false);
    el.remove();
    if (hadFocus) $('senate-status').focus({ preventScroll: true });    // the "+" went with the last free seat
  }

  // §5, §7 keyboard route (chris #4714). Tab never moves focus on this board (William's rule), so choosing an agent
  // moves focus to the form's Appoint button, where Enter appoints and Arrow Up returns to the picker. select.js reports
  // every commit (the current value too); a native select on touch reports `change`.
  function bindPickToSubmit(form) {
    const sel = form.querySelector('select'), submit = form.querySelector('button[type="submit"]');
    const go = () => { if (sel.value && !submit.disabled) submit.focus(); };
    sel.addEventListener('change', go);
    sel.addEventListener('lyra-select-commit', go);
    submit.addEventListener('keydown', (ev) => {
      if (ev.key !== 'ArrowUp' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      const picker = liveControl(form);
      if (picker && picker !== submit) { ev.preventDefault(); picker.focus(); }
    });
  }

  // §4a keyboard route (chris #4714): Arrow Up and Down step between the rows (glyph, colours, buttons) and Left and
  // Right move within one. The glyph picker keeps its own arrows (select.js opens its list), and committing a glyph
  // moves focus to Face.
  function badgeRows() {
    return [[liveControl($('badge-pop').querySelector('.badge-glyph'))], [...$('badge-colors').querySelectorAll('input')],
      [$('badge-reset'), $('badge-save')]].map((row) => row.filter((el) => el && !el.disabled));
  }

  function placePop() {
    if (!POP.open || !POP.anchor) return;
    const el = popEl(POP.open);
    const host = $('senate-title').closest('section');
    const sc = typeof viewportScale === 'function' ? viewportScale() : 1;
    const hr = host.getBoundingClientRect(), ar = POP.anchor.getBoundingClientRect();
    const hostW = hr.width / sc;
    const narrow = hostW < 560;
    el.style.right = narrow ? '8px' : '';                   // CSSOM, never a style attribute string (CSP)
    const width = el.offsetWidth;
    let left = narrow ? 8 : (ar.left - hr.left) / sc + (ar.width / sc) / 2 - width / 2;
    left = Math.max(8, Math.min(left, hostW - width - 8));
    el.style.left = `${Math.round(left)}px`;
    el.style.top = `${Math.round((ar.bottom - hr.top) / sc + 8)}px`;
  }

  function openPop(kind, anchor) {
    // A press on another opener (the other badge, the "+") closes this popover on pointerdown and reopens one on click:
    // the outside press's pending refocus is retired, or it would pull focus back to the old opener (jobs #4758).
    cancelOutsideRefocus();
    if (POP.open && (POP.open !== kind)) closePop(false);
    // Switching badges keeps the popover open: only the new trigger is expanded (john #4673, §4a).
    if (POP.anchor && POP.anchor !== anchor) POP.anchor.setAttribute('aria-expanded', 'false');
    POP.open = kind; POP.anchor = anchor;
    popEl(kind).hidden = false;
    anchor.setAttribute('aria-expanded', 'true');
    placePop();
  }

  function closePop(focus) {
    if (!POP.open) return;
    const anchor = POP.anchor;
    const el = popEl(POP.open);
    if (el) el.hidden = true;
    if (anchor) anchor.setAttribute('aria-expanded', 'false');
    POP.open = null; POP.anchor = null; POP.role = null;
    if (focus && anchor && anchor.isConnected) anchor.focus();
  }

  function reanchorPop(anchor) {
    if (!anchor) { closePop(false); return; }
    const hadFocus = POP.anchor && document.activeElement === POP.anchor;
    POP.anchor = anchor;
    anchor.setAttribute('aria-expanded', 'true');
    placePop();
    if (hadFocus) anchor.focus();
  }

  function focusIn(el) { const t = liveControl(el); if (t) t.focus(); }

  function togglePop(kind, anchor) {
    if (POP.open === kind) { closePop(true); return; }
    openPop(kind, anchor);
    focusIn(popEl(kind));
  }

  function openBadgeEditor(role, anchor) {
    if (POP.open === 'badge' && POP.role === role) { closePop(true); return; }
    const sel = $('badge-role');
    if (sel.value !== role) { sel.value = role; sel.dispatchEvent(new Event('change')); }
    openPop('badge', anchor);
    POP.role = role;
    const glyph = liveControl($('badge-pop').querySelector('.badge-glyph'));
    if (glyph) glyph.focus();
  }

  // An outside press closes the popover (§4a, §5; chris #4680). A press on a control keeps the focus it gives; on plain
  // content (the inscription, the hall), where focus would drop to <body>, focus goes back to the opener. The board's
  // outside-click settling (Dennis #1356) waits for the gesture's own focus change, on touch too.
  const POP_CONTROL = 'a[href], button, input, select, textarea, summary';
  // select.js removes an open list (which holds focus) on pointerdown in the document's capture phase, so who held focus
  // is noted first, in the window's capture phase (john #4775, chris #4779).
  let popHeldFocus = false;

  function bindPopKeys(el, kind) {
    el.addEventListener('keydown', (ev) => {
      // An open custom-select menu takes Escape first (select.js listens on window, after this handler).
      if (ev.key !== 'Escape' || POP.open !== kind || document.querySelector('.select-menu')) return;
      ev.preventDefault(); closePop(true);
    });
  }

  async function submitConsul(ev) {
    ev.preventDefault();
    $('senate-error').textContent = '';
    const pid = $('senate-agent').value;
    if (!pid) { $('senate-error').textContent = 'Select an admitted agent to appoint.'; return; }
    const path = Array.isArray(S.board.consuls) ? '/api/v1/senate/consuls' : '/api/v1/senate/consul';
    try { await api('POST', path, { principal_id: Number(pid) }); schedule({ board: true, convs: true }); }
    catch (e) { $('senate-error').textContent = senateError(e); }
  }

  async function dismissConsul(c, multi) {
    $('senate-error').textContent = '';
    if (!window.confirm(`Dismiss ${c.display_name} as Consul? They keep Senator standing.`)) return;
    try {
      await api('DELETE', multi ? `/api/v1/senate/consuls/${c.id}` : '/api/v1/senate/consul');
      $('senate-status').focus({ preventScroll: true });
      schedule({ board: true, convs: true });
    } catch (e) { $('senate-error').textContent = senateError(e); }
  }

  // --- Stage 5H: Senators ------------------------------------------------------------------------

  const SENATE_ERRORS = {
    consul_active: 'A Consul holds Senator standing. Dismiss them as Consul first.',
    consul_limit_reached: 'Both Consul seats are taken. Dismiss a Consul to appoint another.',
    consul_ambiguous: 'Two Consuls are seated. Dismiss one from its own row.',
    not_consul: 'That agent is no longer a Consul.',
    not_admitted: 'Only an admitted agent can hold Senator standing.',
    no_principal: 'That agent no longer exists.',
  };
  function senateError(e) { return (e && e.data && SENATE_ERRORS[e.data.error]) || (e && e.message) || 'Something went wrong.'; }

  // Task #77 §7: Senators as a bench of 56 px tiles, Consuls first, then a dashed "+ Appoint Senator" tile that opens
  // #senator-form as one more bench item. The form node stays in the bench across refreshes, so focus in it survives.
  const SB = { open: false, q: '', page: 1 };

  function renderSenators() {
    const sec = $('senators').closest('section');
    const supported = Array.isArray(S.board.senators);          // a server before schema v11 has no Senators
    const wasUnavailable = sec.dataset.govUnavailable === '1';
    sec.dataset.govUnavailable = supported ? '' : '1';
    if (!supported) {
      sec.hidden = true;
      if (!wasUnavailable && GOV.links.length) syncGovNav();
      return;
    }
    if (wasUnavailable && GOV.links.length) syncGovNav();
    const ae = document.activeElement;
    const pagerBox = $('senators-pager');
    const pagerDir = ae && pagerBox && pagerBox.contains(ae) ? ae.dataset.pagerDir : null;
    const box = $('senators');
    const form = $('senator-form');
    const restoreFocus = keepFocusIn(box);
    for (const kid of [...box.children]) if (kid !== form) kid.remove();
    const roster = B.senatorRoster(S.board.senators, boardConsuls().map((c) => c.id));
    renderSenatorFilter(roster.length);
    const q = SB.q.trim().toLowerCase();
    const shown = q ? roster.filter((x) => { const a = agentById(x.id) || x; return `${a.display_name} ${a.handle}`.toLowerCase().includes(q); })
      : roster;
    const paged = B.paginate(shown, SB.page || 1, B.LIST_PAGE_SIZE);
    SB.page = paged.page;
    const items = [];
    if (!roster.length) items.push(h('p', { class: 'list-empty', role: 'listitem', text: 'No Senators appointed.' }));
    else if (!shown.length) items.push(h('p', { class: 'list-empty', role: 'listitem', text: 'No Senators match.' }));
    for (const sen of paged.items) {
      const a = agentById(sen.id) || sen;
      const consul = sen.role === 'consul';
      items.push(h('div', { class: 'senator-row' + (consul ? ' is-consul' : ''), role: 'listitem', 'data-senator-id': sen.id,
        'data-tip': consul ? 'Holds Senator standing as Consul' : null },
        avatar(a, 'md', { status: presenceDot(Object.assign({ status: 'admitted' }, a)), consul }),
        h('span', { class: 'senator-who' },
          h('span', { class: 'senator-name' }, h('strong', { class: 'clip', text: a.display_name }), roleBadge(sen.role)),
          h('span', { class: 'muted senator-sub clip', text: '@' + a.handle })),
        consul ? null : h('button', { type: 'button', class: 'danger senator-remove', 'data-focus': `senator-remove-${a.id}`, 'aria-label': `Remove Senator standing from ${a.display_name}`,
          onclick: () => removeSenator(a) }, 'Remove')));
    }
    // The list item wraps a native button, so it stays a button for assistive tech (john #4673).
    const add = h('button', { type: 'button', id: 'senator-add', 'data-focus': 'senator-add', class: 'senator-add' + (SB.open ? ' is-open' : ''),
      'aria-expanded': String(SB.open), 'aria-controls': 'senator-form', onclick: () => setSenatorForm(!SB.open, true) },
      h('span', { class: 'plus', 'aria-hidden': 'true' }, icon('plus', 16)), h('span', { text: 'Appoint Senator' }));
    items.push(h('div', { class: 'senator-add-item', role: 'listitem' }, add));
    if (form.parentNode === box) for (const el of items) box.insertBefore(el, form);
    else { box.append(...items, form); }
    form.hidden = !SB.open;
    const keep = $('senator-agent').value;
    const sel = clear($('senator-agent'));
    const candidates = B.senatorCandidates(S.board.agents);
    if (!candidates.length) sel.append(h('option', { value: '', text: 'No admitted agents without a role' }));
    candidates.forEach((a) => sel.append(h('option', { value: a.id, selected: String(a.id) === keep, text: `${a.display_name} (@${a.handle})` })));
    sel.disabled = !candidates.length;
    form.querySelector('button[type="submit"]').disabled = !candidates.length;
    renderPagerSlot('senators-pager', paged.page, paged.pages, shown.length, B.LIST_PAGE_SIZE, 'Senator pages',
      (p, dir) => {
        SB.page = p;
        renderSenators();
        focusListPager($('senators-pager'), dir, $('senator-add'));
      });
    if (pagerDir) focusListPager(pagerBox, pagerDir, $('senator-add'));
    else restoreFocus($('senator-add'));
  }

  // A filter field appears only above 12 members (§7); no filter chips.
  function renderSenatorFilter(count) {
    const sec = $('senators').closest('section');
    let field = sec.querySelector('.senator-filter');
    if (count <= 12) { if (field) field.remove(); if (SB.q) { SB.q = ''; SB.page = 1; } return; }
    if (!field) {
      field = h('label', { class: 'senator-filter' }, h('span', { class: 'sr-only', text: 'Filter Senators' }),
        h('input', { type: 'search', placeholder: 'Filter Senators', autocomplete: 'off', spellcheck: 'false',
          oninput: (ev) => { SB.q = ev.target.value; SB.page = 1; renderSenators(); } }));
      $('senators').before(field);
    }
  }

  function setSenatorForm(open, focus) {
    SB.open = open;
    const form = $('senator-form');
    form.hidden = !open;
    const add = $('senator-add');
    if (add) { add.classList.toggle('is-open', open); add.setAttribute('aria-expanded', String(open)); }
    if (!focus) return;
    if (open) {
      const target = liveControl(form);
      if (target) target.focus();
    } else if (add) add.focus();
  }

  async function removeSenator(a) {
    $('senator-error').textContent = '';
    if (!window.confirm(`Remove Senator standing from ${a.display_name}? They keep their conversations but lose read access to the others.`)) return;
    try { applySenators(await api('DELETE', `/api/v1/senate/senators/${a.id}`)); }
    catch (e) { $('senator-error').textContent = senateError(e); }
  }

  // POST and DELETE answer {senators}: the block updates at once; the board reload that follows
  // brings every badge (roster, chats, message heads) in line.
  function applySenators(r) {
    if (S.board && r && Array.isArray(r.senators)) {
      S.board.senators = r.senators;
      const roles = new Map(r.senators.map((x) => [x.id, x.role]));
      (S.board.agents || []).forEach((a) => { if (a.role !== 'consul') a.role = roles.get(a.id) || null; });
      renderSenators();
    }
    schedule({ board: true, convs: true });
  }

  function poolMemberChip(a, opts = {}) {
    const { isReporter = false, detected = true, held = !!a.hold } = opts;
    const tip = held ? "Held: it can't report usage until the hold ends" : null;
    return h('li', {
      class: 'pool-member'
        + (isReporter ? ' is-reporter' : '')
        + (detected ? '' : ' is-undetected')
        + (held ? ' is-held' : ''),
      'data-tip': tip,
      oncontextmenu: (ev) => openAgentMenu(ev, a, ev.currentTarget),
    },
    avatar(a, 'xs', { status: presenceDot(a) }),
    h('span', { class: 'clip', text: a.display_name }),
    isReporter ? h('span', { class: 'pool-tag', text: 'Reporter' }) : null,
    held ? h('span', { class: 'pool-tag is-held', text: 'Held' }) : null);
  }

  function poolUsageBlock(p, members, name) {
    const box = h('div', { class: 'pool-usage' });
    const rows = poolMeterRows(p, { withPoolName: name });
    const reporter = members.find((m) => m.id === p.reporter_principal_id);
    if (!rows.length) {
      box.append(h('p', { class: 'pool-wait muted', text: reporter
        ? `Waiting for ${possessive(reporter.name)} first usage report.` : 'No usage reported yet.' }));
      return box;
    }
    rows.forEach((row) => box.append(row));
    if (!p.stale && p.reported_at) {
      box.append(h('p', { class: 'pool-fresh muted' }, 'Reported ', agoNode(p.reported_at)));
    } else if (p.stale) {
      box.classList.add('is-stale');
      const why = reporter && !reporter.online ? `${reporter.name} is offline. ` : '';
      box.append(h('p', { class: 'pool-stale', role: 'note' },
        h('span', { text: `${why}Last report ` }), p.reported_at ? agoNode(p.reported_at) : 'unknown',
        h('span', { text: '. Pick an online member to refresh it.' })));
    }
    return box;
  }

  function poolReporterField(p, members, name) {
    const id = `pool-reporter-${p.id}`;
    const able = members.filter((m) => !m.held);
    const opts = able.length
      ? []
      : [h('option', { value: '', text: 'No member can report', selected: true })];
    let matched = false;
    for (const m of members) {
      const note = m.held ? ' (held)' : !m.online ? ' (offline)' : '';
      const isSel = !m.held && p.reporter_principal_id === m.id;
      if (isSel) matched = true;
      opts.push(h('option', { value: String(m.id), selected: isSel, disabled: m.held, text: m.name + note }));
    }
    if (able.length && !matched) {
      const first = opts.find((opt) => !opt.disabled && opt.value !== '');
      if (first) first.selected = true;
    }
    const sel = h('select', {
      id,
      'data-focus': `reporter-${p.id}`,
      'aria-label': `Usage reporter for ${name}`,
      disabled: able.length < 2,
      onchange: (ev) => setReporter(p, ev.target.value, ev.target, name),
    }, ...opts);
    const field = h('span', {
      class: 'tip pool-reporter-field',
      'data-tip': able.length === 1 ? 'The only member that can report' : null,
    }, sel);
    return h('div', { class: 'pool-reporter' }, h('label', { for: id, text: 'Usage reporter' }), field);
  }

  function localPoolTelemetryBlock(p) {
    const li = p.local_info || {};
    const box = h('div', { class: 'pool-local' });
    const specs = h('dl', { class: 'pool-local-specs' });
    const addSpec = (label, value, opts = {}) => {
      if (!value) return;
      const item = h('div', { class: 'local-spec' + (opts.wide ? ' is-wide' : '') },
        h('dt', { text: label }),
        h('dd', { class: opts.mono ? 'tnum' : '' }, value));
      specs.append(item);
    };
    const modelVal = li.model || li.quant
      ? [
        li.model ? h('span', { class: 'local-model-name', text: li.model }) : null,
        li.quant ? h('span', { class: 'local-quant-tag', text: li.quant }) : null,
      ].filter(Boolean)
      : null;
    addSpec('Model & quant', modelVal, { wide: true });
    addSpec('Engine', li.engine);
    addSpec('Context', formatContextTokens(li.context_tokens), { mono: true });
    const slotsTxt = localSlotsText(li);
    addSpec('Speed', localSpeedNode(li), { mono: true, wide: !slotsTxt });
    if (slotsTxt) {
      addSpec('Slots', slotsTxt, { mono: true });
    }
    if (specs.childNodes.length) box.append(specs);
    const vram = localVramBar(li);
    if (vram) box.append(vram);
    if (!specs.childNodes.length && !vram) {
      box.append(h('p', { class: 'pool-wait muted', text: 'Waiting for local runtime telemetry.' }));
    }
    if (p.reported_at) {
      box.append(h('p', { class: 'pool-fresh muted' }, p.stale ? 'Last seen ' : 'Updated ', agoNode(p.reported_at)));
    }
    return box;
  }

  const POOL_NOTICE_MS = 4000;
  const POOL_NOTICE_FADE_MS = 200;

  function poolNoticeNode(poolId) {
    const entry = S.poolNotices.get(poolId);
    if (!entry || entry.until <= Date.now()) return null;
    return h('p', {
      class: 'pool-notice' + (entry.kind ? ' is-' + entry.kind : '') + (entry.fading ? ' is-fading' : ''),
      role: 'status',
    }, icon('check', 14), h('span', { text: entry.text }));
  }

  function clearPoolNotice(poolId) {
    const entry = S.poolNotices.get(poolId);
    if (entry) {
      clearTimeout(entry.fadeTimer);
      clearTimeout(entry.timer);
      S.poolNotices.delete(poolId);
    }
    const tile = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(poolId))}"]`);
    tile?.querySelector('.pool-notice')?.remove();
  }

  function clearAllPoolNotices() {
    for (const entry of S.poolNotices.values()) {
      clearTimeout(entry.fadeTimer);
      clearTimeout(entry.timer);
    }
    S.poolNotices.clear();
  }

  function showPoolNotice(poolId, text, kind = 'ok') {
    clearPoolNotice(poolId);
    const statusEl = $('pool-status');
    if (statusEl) statusEl.textContent = text;
    const reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    const entry = { text, kind, until: Date.now() + POOL_NOTICE_MS, fading: false, fadeTimer: null, timer: null };
    if (!reduced) {
      entry.fadeTimer = setTimeout(() => {
        if (S.poolNotices.get(poolId) !== entry) return;
        entry.fading = true;
        const node = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(poolId))}"] .pool-notice`);
        if (node) node.classList.add('is-fading');
      }, Math.max(0, POOL_NOTICE_MS - POOL_NOTICE_FADE_MS));
    }
    entry.timer = setTimeout(() => {
      if (S.poolNotices.get(poolId) === entry) clearPoolNotice(poolId);
    }, POOL_NOTICE_MS);
    S.poolNotices.set(poolId, entry);
    const tile = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(poolId))}"]`);
    if (tile) {
      tile.querySelector('.pool-notice')?.remove();
      const node = poolNoticeNode(poolId);
      if (node) tile.append(node);
    }
  }

  let editingPool = null;
  function openPoolDialog(pool, displayName, trigger) {
    const detected = pool.detected_label || pool.label;
    editingPool = { id: pool.id, detected, trigger: trigger || null };
    $('pool-dialog-detected').textContent = `Detected as ${detected}`;
    const input = $('pool-name-input');
    input.value = pool.name || '';
    input.placeholder = detected;
    $('pool-dialog-error').textContent = '';
    $('pool-dialog').showModal();
    input.focus();
    input.select();
  }

  async function savePoolName(poolId, rawName) {
    const cleaned = rawName && rawName.trim() ? rawName.trim() : null;
    try {
      const res = await api('PATCH', `/api/v1/admin/pools/${poolId}`, { name: cleaned });
      const updated = res && res.pool;
      const live = (S.board?.pools || []).find((x) => x.id === poolId);
      if (live && updated) {
        live.name = updated.name;
        live.label = updated.label;
        live.detected_label = updated.detected_label;
        for (const a of (S.board?.agents || [])) {
          if (a.pool && a.pool.id === poolId) {
            a.pool.label = updated.label;
            a.pool.name = updated.name;
            a.pool.detected_label = updated.detected_label;
          }
        }
      }
      $('pool-error').textContent = '';
      showPoolNotice(poolId, 'Pool renamed.');
      root.renderPools();
      renderAgents();
      renderQuotaAlert();
      schedule({ board: true });
      return true;
    } catch (e) {
      if ($('pool-dialog').open) $('pool-dialog-error').textContent = e.message;
      else $('pool-error').textContent = e.message;
      return false;
    }
  }

  function renderPoolCard(p, name) {
    const local = isLocalPool(p);
    const bySince = (p.members || []).filter((m) => m.status === 'admitted').map((m) => {
      const a = agentById(m.id) || m;
      return {
        id: m.id,
        agent: a,
        name: a.display_name || m.display_name,
        online: !!(a.presence && a.presence.online),
        held: Boolean(m.held || a.hold),
        detected: m.detected !== false,
      };
    });
    const chipMembers = bySince.slice().sort((a, b) =>
      (b.id === p.reporter_principal_id) - (a.id === p.reporter_principal_id)
      || a.name.localeCompare(b.name));
    const nameId = `pool-name-${p.id}`;
    const detected = local || p.detected !== false;
    const plan = !local && p.subscription && !norm(p.label).includes(norm(p.subscription)) ? p.subscription : null;
    const low = !local && B.quotaLowInfo(p)?.remaining < 10;
    const pagedChips = B.paginate(chipMembers, S.poolMemberPages[p.id] || 1, B.LIST_PAGE_SIZE);
    S.poolMemberPages[p.id] = pagedChips.page;
    const chips = h('ul', { class: 'pool-members', 'aria-label': `Members of ${name}` },
      ...pagedChips.items.map((m) => poolMemberChip(m.agent, {
        isReporter: !local && m.id === p.reporter_principal_id,
        detected: m.detected,
        held: m.held,
      })));
    if (!chipMembers.length) chips.append(h('li', { class: 'muted', text: 'No members' }));
    const memberScope = 'pool-members-' + p.id;
    const chipsPager = pagedChips.pages > 1
      ? h('div', { class: 'pool-members-pager', 'data-pager-scope': memberScope },
          listPagerFor(pagedChips.page, pagedChips.pages, chipMembers.length, B.LIST_PAGE_SIZE, `${name} member pages`,
            (nextPage, dir) => {
              S.poolMemberPages[p.id] = nextPage;
              root.renderPools();
              focusListPager($('pools')?.querySelector(`[data-pager-scope="${CSS.escape(memberScope)}"]`), dir, liveControl($('pools')));
            }, { compact: true }))
      : null;
    const localOffline = local && p.local_info?.runtime_status === 'offline';
    const localSleeping = local && p.local_info?.runtime_status === 'sleeping';
    return h('article', {
      class: 'pool-tile' + (local ? ' is-local' : '') + (detected ? '' : ' is-legacy') + (low ? ' is-low' : ''),
      'data-pool-id': p.id,
      'data-pool-kind': local ? 'local' : 'cloud',
      'aria-labelledby': nameId,
    },
    h('div', { class: 'pool-head' },
      prov(p.provider, 18, providerName(p.provider)),
      h('h3', { id: nameId, class: 'pool-name', text: name }),
      local ? h('span', { class: 'pill ok local-badge', text: 'Local · Unlimited' }) : null,
      localSleeping ? h('span', { class: 'pill muted', text: 'Sleeping' }) : null,
      localOffline ? h('span', { class: 'pill muted', text: 'Engine offline' }) : null,
      plan ? h('span', { class: 'pill info', text: plan }) : null,
      low ? h('span', { class: 'pill bad', text: 'Quota low' }) : null,
      h('button', {
        type: 'button',
        class: 'icon-btn pool-rename-btn',
        'data-focus': `rename-pool-${p.id}`,
        'aria-label': `Rename ${name}`,
        'data-tip': 'Rename pool',
        onclick: (ev) => openPoolDialog(p, name, ev.currentTarget),
      }, icon('edit', 14))),
    local ? localPoolTelemetryBlock(p) : poolUsageBlock(p, bySince, name),
    chips,
    chipsPager,
    local ? null : poolReporterField(p, bySince, name),
    poolNoticeNode(p.id));
  }

  function renderPools() {
    const boxEl = $('pools');
    const ae = document.activeElement;
    const innerEl = ae && boxEl.contains(ae) ? ae.closest('[data-pager-scope]') : null;
    const innerScope = innerEl?.dataset.pagerScope || null;
    const innerDir = innerScope ? ae.dataset.pagerDir : null;
    const poolsPagerBox = $('pools-pager');
    const poolsDir = ae && poolsPagerBox && poolsPagerBox.contains(ae) ? ae.dataset.pagerDir : null;
    const restoreFocus = keepFocusIn(boxEl);
    const box = clear(boxEl);
    box.className = 'pool-tiles';
    const pools = orderedPools((S.board.pools || []).filter((p) => (p.members || []).some((m) => m.status === 'admitted')));
    const names = poolDisplayNames(S.board.pools || []);
    if (!pools.length) {
      box.append(h('p', { class: 'list-empty pool-empty',
        text: 'No account pools yet. A pool appears when an agent signed in to a subscription checks in.' }));
    }
    const pagedPools = B.paginate(pools, S.poolsPage || 1, B.LIST_PAGE_SIZE);
    S.poolsPage = pagedPools.page;
    for (const p of pagedPools.items) box.append(renderPoolCard(p, names.get(p.id) || p.label));
    const loose = (S.board.agents || [])
      .filter((a) => a.status === 'admitted' && !a.pool)
      .slice()
      .sort((a, b) => a.display_name.localeCompare(b.display_name));
    if (loose.length) {
      const pagedLoose = B.paginate(loose, S.poolsLoosePage || 1, B.LIST_PAGE_SIZE);
      S.poolsLoosePage = pagedLoose.page;
      box.append(h('div', { class: 'pool-loose', 'data-pager-scope': 'pools-loose' },
        h('span', { class: 'pool-loose-head', text: 'Not in a pool' }),
        h('ul', { class: 'pool-members', 'aria-label': 'Agents not in a pool' },
          ...pagedLoose.items.map((a) => poolMemberChip(a))),
        pagedLoose.pages > 1 ? listPagerFor(pagedLoose.page, pagedLoose.pages, loose.length, B.LIST_PAGE_SIZE, 'Unpooled agent pages',
          (p, dir) => {
            S.poolsLoosePage = p;
            root.renderPools();
            focusListPager($('pools')?.querySelector('[data-pager-scope="pools-loose"]'), dir, liveControl($('pools')));
          }, { compact: true }) : null,
        h('p', { class: 'muted pool-loose-why',
          text: 'Their check\u2011ins report no subscription account: an API key, detection turned off, or an older connector.' })));
    } else {
      S.poolsLoosePage = 1;
    }
    renderPagerSlot('pools-pager', pagedPools.page, pagedPools.pages, pools.length, B.LIST_PAGE_SIZE, 'Account pool pages',
      (p, dir) => {
        S.poolsPage = p;
        root.renderPools();
        focusListPager($('pools-pager'), dir, liveControl($('pools')));
      });
    if (poolsDir) focusListPager(poolsPagerBox, poolsDir, liveControl(box));
    else if (innerScope && innerDir) focusListPager(box.querySelector(`[data-pager-scope="${CSS.escape(innerScope)}"]`), innerDir, liveControl(box));
    else restoreFocus(liveControl(box));
  }

  function poolPickers() {
    return [...$('pools').querySelectorAll('.pool-tile')]
      .map((t) => liveControl(t.querySelector('.pool-reporter')))
      .filter(Boolean);
  }

  function renderAdmin() {
    renderInviteTables();

    const revEl = $('revoked');
    const ae = document.activeElement;
    const revDir = ae && revEl.contains(ae) && ae.closest('[data-pager-scope="admin-revoked"]') ? ae.dataset.pagerDir : null;
    const rev = clear(revEl);
    const revoked = (S.board.agents || []).filter((a) => a.status !== 'admitted');
    const pagedRev = B.paginate(revoked, S.revokedAdminPage || 1, B.LIST_PAGE_SIZE);
    S.revokedAdminPage = pagedRev.page;
    if (!revoked.length) rev.append(h('p', { class: 'list-empty', text: 'No revoked agents.' }));
    for (const a of pagedRev.items) {
      rev.append(listRow(avatar(a, 'sm'), h('strong', { text: a.display_name }), h('span', { class: 'grow muted', text: '@' + a.handle }),
        h('button', { type: 'button', class: 'ghost', onclick: () => readmit(a) }, 'Re-admit')));
    }
    if (pagedRev.pages > 1) {
      rev.append(h('div', { 'data-pager-scope': 'admin-revoked' },
        listPagerFor(pagedRev.page, pagedRev.pages, revoked.length, B.LIST_PAGE_SIZE, 'Revoked agent pages',
          (p, dir) => {
            S.revokedAdminPage = p;
            renderAdmin();
            focusListPager($('revoked')?.querySelector('[data-pager-scope="admin-revoked"]'), dir, $('revoked')?.querySelector('button'));
          })));
    }
    if (revDir) focusListPager(rev.querySelector('[data-pager-scope="admin-revoked"]'), revDir, rev.querySelector('button'));

    root.renderPools();
  }

  // Task #77 §6: one Open invites table (the Owner's and the Consuls' open invites, newest first), then the closed
  // Consul invites behind a quiet disclosure (collapsed by default; its state survives refreshes for the session).
  const INV = { closedOpen: false, openPage: 1, closedPage: 1 };
  const INVITE_STATE = { redeemed: ['Redeemed', 'ok'], cancelled: ['Cancelled', ''], expired: ['Expired', ''] };

  function inviteIssuer(i) {
    const by = i.issued_by;
    if (by && by.kind === 'agent') {
      const a = agentById(by.id) || by;
      return h('span', { class: 'invite-by' }, avatar(a, 'xs'), h('span', { class: 'clip', text: '@' + (a.handle || by.handle) }));
    }
    const owner = S.board.owner;
    return h('span', { class: 'invite-by' }, owner ? avatar(Object.assign({ kind: 'owner' }, owner), 'xs') : null, h('span', { text: 'Owner' }));
  }

  function inviteReason(i) {
    if (i.reason) return h('span', { class: 'invite-why', 'data-tip': i.reason, text: i.reason });
    return h('span', { class: 'invite-why muted', text: 'No reason given' });
  }

  function inviteTable(items, open) {
    const cols = open ? ['Invitee', 'Issued by', 'Reason', 'Expires'] : ['Invitee', 'Issued by', 'Reason', 'Issued', 'State'];
    const head = h('tr', {}, ...cols.map((c) => h('th', { scope: 'col', text: c })),
      open ? h('th', { scope: 'col' }, h('span', { class: 'sr-only', text: 'Actions' })) : null);
    const rows = items.map((i) => {
      const name = i.display_name || i.handle || `invite ${i.id}`;
      const who = h('td', { class: 'invite-who' }, h('strong', { class: 'clip', text: name }),
        i.handle ? h('span', { class: 'muted clip', text: '@' + i.handle }) : null,
        i.target_principal_id ? h('span', { class: 'pill info', text: 're-admission' }) : null);
      const cells = [who, h('td', {}, inviteIssuer(i)), h('td', {}, inviteReason(i))];
      if (open) {
        cells.push(h('td', { class: 'num', 'data-tip': fullTime(i.expires_at), text: inviteExpiry(i.expires_at) }),
          h('td', { class: 'act' }, h('button', { type: 'button', class: 'danger invite-cancel', 'data-focus': `invite-cancel-${i.id}-${name}`, 'aria-label': `Cancel the invite for ${name}`,
            onclick: () => cancelInvite(i) }, 'Cancel')));
      } else {
        const [label, cls] = INVITE_STATE[i.state] || [i.state, ''];
        cells.push(h('td', { class: 'num', 'data-tip': fullTime(i.created_at), text: shortTime(i.created_at) }),
          h('td', { class: 'state' }, h('span', { class: 'pill' + (cls ? ' ' + cls : ''), text: label })));
      }
      return h('tr', { 'data-invite-id': i.id }, ...cells);
    });
    return h('table', { class: 'invite-table' + (open ? '' : ' is-closed') },
      h('caption', { class: 'sr-only', text: open ? 'Open invites' : 'Closed invites' }), h('thead', {}, head), h('tbody', {}, ...rows));
  }

  function inviteExpiry(t) {
    const d = t - Date.now() / 1000;
    if (d <= 0) return 'expired';
    return d < 3600 ? `in ${Math.max(1, Math.round(d / 60))} min` : `in ${Math.round(d / 3600)} h`;
  }

  function renderInviteTables() {
    const boxEl = $('invites');
    const ae = document.activeElement;
    const pagerScope = ae && boxEl.contains(ae) ? ae.closest('[data-pager-scope]')?.dataset.pagerScope : null;
    const pagerDir = pagerScope ? ae.dataset.pagerDir : null;
    const restoreFocus = keepFocusIn(boxEl);
    const box = clear(boxEl);
    const open = (S.board.invites || []).slice().sort((a, b) => b.created_at - a.created_at || b.id - a.id);
    const closed = (S.board.senate_invites || []).filter((i) => i.state !== 'open').sort((a, b) => b.created_at - a.created_at || b.id - a.id);
    $('invites-count').textContent = String(open.length);
    const pagedOpen = B.paginate(open, INV.openPage || 1, B.LIST_PAGE_SIZE);
    INV.openPage = pagedOpen.page;
    box.append(open.length ? inviteTable(pagedOpen.items, true) : h('p', { class: 'list-empty', text: 'No open invites.' }));
    if (pagedOpen.pages > 1) {
      box.append(h('div', { 'data-pager-scope': 'open-invites' },
        listPagerFor(pagedOpen.page, pagedOpen.pages, open.length, B.LIST_PAGE_SIZE, 'Open invite pages',
          (p, dir) => {
            INV.openPage = p;
            renderInviteTables();
            focusListPager($('invites')?.querySelector('[data-pager-scope="open-invites"]'), dir, $('invites')?.querySelector('.invite-cancel, .invite-disclosure'));
          })));
    }
    const fallback = () => box.querySelector('.invite-cancel, .invite-disclosure');
    if (!closed.length) {
      if (pagerScope && pagerDir) focusListPager(box.querySelector(`[data-pager-scope="${CSS.escape(pagerScope)}"]`), pagerDir, fallback());
      else restoreFocus(fallback());
      return;
    }
    const label = (INV.closedOpen ? 'Hide' : 'Show') + ' closed invites';
    const toggle = h('button', { type: 'button', class: 'quiet-disclosure invite-disclosure', 'data-focus': 'invite-disclosure', 'aria-expanded': String(INV.closedOpen),
      'aria-controls': 'invites-closed', 'aria-label': `${label}, ${closed.length}`,
      onclick: () => { INV.closedOpen = !INV.closedOpen; renderInviteTables(); $('invites').querySelector('.invite-disclosure').focus(); } },
      h('span', { class: 'quiet-disclosure-chevron', 'aria-hidden': 'true' }, icon('chevron', 12)),
      h('span', { text: label }), h('span', { class: 'conv-group-count', 'aria-hidden': 'true', text: String(closed.length) }));
    const group = h('div', { id: 'invites-closed', class: 'invites-closed', role: 'group', 'aria-label': 'Closed invites' });
    if (INV.closedOpen) {
      const pagedClosed = B.paginate(closed, INV.closedPage || 1, B.LIST_PAGE_SIZE);
      INV.closedPage = pagedClosed.page;
      group.append(inviteTable(pagedClosed.items, false));
      if (pagedClosed.pages > 1) {
        group.append(h('div', { 'data-pager-scope': 'closed-invites' },
          listPagerFor(pagedClosed.page, pagedClosed.pages, closed.length, B.LIST_PAGE_SIZE, 'Closed invite pages',
            (p, dir) => {
              INV.closedPage = p;
              renderInviteTables();
              focusListPager($('invites')?.querySelector('[data-pager-scope="closed-invites"]'), dir, $('invites')?.querySelector('.invite-disclosure'));
            })));
      }
    } else group.hidden = true;
    box.append(toggle, group);
    if (pagerScope && pagerDir) focusListPager(box.querySelector(`[data-pager-scope="${CSS.escape(pagerScope)}"]`), pagerDir, fallback());
    else restoreFocus(fallback());
  }

  async function cancelInvite(i) {
    if (!window.confirm('Cancel this invite? The code will stop working.')) return;
    try { await api('DELETE', `/api/v1/admin/invites/${i.id}`); schedule({ board: true }); }
    catch (e) { $('admin-error').textContent = e.message; }
  }

  async function setReporter(p, value, sel, poolName) {
    if (!value) return;
    $('pool-error').textContent = '';
    const chosenId = Number(value);
    const chosenName = (agentById(chosenId) && agentById(chosenId).display_name)
      || ((p.members || []).find((m) => m.id === chosenId)?.display_name)
      || 'Agent';
    const trigger = sel && sel.closest && sel.closest('.lyra-select')
      ? sel.closest('.lyra-select').querySelector('.select-trigger')
      : null;
    for (const el of [sel, trigger]) if (el) el.setAttribute('aria-busy', 'true');
    try {
      await api('PATCH', `/api/v1/admin/pools/${p.id}`, { reporter_principal_id: chosenId });
      p.reporter_principal_id = chosenId;
      showPoolNotice(p.id, `${chosenName} now reports usage.`);
      schedule({ board: true });
    } catch (e) {
      $('pool-error').textContent = e.message;
      if (sel) sel.value = p.reporter_principal_id != null ? String(p.reporter_principal_id) : '';
    } finally {
      for (const el of [sel, trigger]) if (el) el.removeAttribute('aria-busy');
    }
  }

  // --- Lyra Server Storage ------------------------------------------------------

  function renderStorage(st) {
    shownStorage = st || null;
    const box = clear($('storage'));
    if (!st) { box.append(h('p', { class: 'muted', text: 'Storage information is not available.' })); return; }
    const used = pct(st.used_pct);
    const fill = h('span', { class: 'fill ' + (used >= 90 ? 'bad' : used >= 70 ? 'warn' : 'ok') });
    fill.style.width = Math.max(used, used > 0 ? 0.6 : 0) + '%';
    const quota = `${fmtNum(st.quota_gb, 1)} GB`;
    box.append(h('div', { class: 'storage-head' },
      h('span', { class: 'storage-used' }, fmtBytes(st.total_bytes), h('small', { text: ` used of ${quota}` })),
      h('span', { class: 'muted tnum', text: `${fmtNum(st.used_pct, used < 1 ? 2 : 1)}% of quota, ${fmtBytes(st.free_bytes)} free` })),
      h('div', { class: 'storage-bar' }, h('span', { class: 'track', role: 'img', 'aria-label': `${fmtNum(st.used_pct, 1)}% of the storage quota used` }, fill)));
    const disk = st.host_disk || {};
    const stat = (label, value, sub) => h('div', { class: 'stat' }, h('dt', { text: label }), h('dd', {}, value,
      sub ? h('div', { class: 'stat-sub', text: sub }) : null));
    box.append(h('dl', { class: 'storage-grid' },
      stat('Database', fmtBytes(st.db_bytes), 'SQLite with WAL'),
      stat('Attachments', fmtBytes(st.attachments_bytes), `${fmtNum(st.attachments_count)} files`),
      stat('Orphaned uploads', `${fmtNum(st.orphan_attachments_count)}`, fmtBytes(st.orphan_attachments_bytes)),
      stat('Backups', fmtBytes(st.backups_bytes), `${fmtNum(st.backups_count)} files`),
      stat('Events', fmtNum(st.events_count), 'SSE replay log'),
      stat('Messages', fmtNum(st.messages_count)),
      stat('Host disk', disk.free_bytes != null ? `${fmtBytes(disk.free_bytes)} free` : 'unknown',
        disk.total_bytes != null ? `of ${fmtBytes(disk.total_bytes)}` : null),
      stat('Server uptime', st.uptime_sec != null ? uptime(st.uptime_sec) : 'unknown')));
    box.append(h('p', { class: 'muted note', 'data-tip': st.data_dir, text: `Data directory: ${st.data_dir}` }));
  }

  const CLEANUP_CONFIRM = {
    prune_events: 'Delete server events older than 7 days? Live clients that are far behind will do a full reload.',
    prune_backups: 'Delete all but the 5 newest backups?',
    all: 'Run every cleanup step: remove orphaned uploads, prune events older than 7 days, keep the 5 newest backups and compact the WAL?',
  };

  // --- Task #258 R6: one cleanup card under the buttons, built from the storage shown before the run, r.storage and
  //     r.cleaned (no backend change). It stays until dismissed or the next run.
  let shownStorage = null;
  let cleanupSeq = 0;
  const CLEANUP_STEPS = { sweep_orphans: ['orphans'], prune_events: ['events'], prune_backups: ['backups'],
    vacuum_wal: ['wal'], all: ['backups', 'events', 'orphans', 'wal'] };
  const CLEANUP_RUNNING = {
    sweep_orphans: ['Cleaning orphaned uploads…', 'Removing uploads that no message uses.'],
    prune_events: ['Pruning old events…', 'Deleting server events older than 7 days.'],
    prune_backups: ['Pruning old backups…', 'Keeping the 5 newest backups.'],
    vacuum_wal: ['Compacting the WAL…', 'Folding the write-ahead log back into the database.'],
    all: ['Running full cleanup…', 'Removing orphaned uploads, pruning events and backups, then compacting the WAL.'],
  };
  const CLEANUP_DONE = { sweep_orphans: 'Orphan cleanup', prune_events: 'Event pruning', prune_backups: 'Backup pruning',
    vacuum_wal: 'WAL compaction', all: 'Full cleanup' };
  const CLEAN_NOTE = { orphans: 'no orphaned uploads', events: 'no events older than 7 days', backups: 'no backups beyond the newest 5' };
  const CARD_ICON = { ok: 'M12 21a9 9 0 100-18 9 9 0 000 18zM8.5 12.5l2.5 2.5 4.5-5',
    clean: 'M12 21a9 9 0 100-18 9 9 0 000 18zM8.5 12.5l2.5 2.5 4.5-5',
    bad: 'M12 21a9 9 0 100-18 9 9 0 000 18zM12 7.5v5.5M12 16.5h.01', spin: 'M12 3a9 9 0 109 9' };
  const plural = (n, one, many) => `${fmtNum(n)} ${n === 1 ? one : many}`;

  function cardIcon(kind) {
    const svg = icon('check', 18);
    svg.firstChild.setAttribute('d', CARD_ICON[kind]);
    svg.classList.add('cleanup-ico', 'is-' + kind);
    return svg;
  }

  // One row per step the run covered: { step, n (count, null for the WAL), label, bytes (floored at 0), head }.
  function cleanupRows(action, c, before, after) {
    const delta = (f) => (before && after ? Math.max(0, f(before) - f(after)) : 0);
    return CLEANUP_STEPS[action].map((step) => {
      if (step === 'backups') return { step, n: c.backups_removed || 0, label: c.backups_removed === 1 ? 'old backup removed' : 'old backups removed',
        bytes: delta((x) => x.backups_bytes || 0), head: (n) => `Removed ${plural(n, 'old backup', 'old backups')}` };
      if (step === 'events') return { step, n: c.events_deleted || 0, label: c.events_deleted === 1 ? 'old event deleted' : 'old events deleted',
        bytes: 0, head: (n) => `Deleted ${plural(n, 'old event', 'old events')}` };
      if (step === 'orphans') return { step, n: c.orphans_removed || 0, label: c.orphans_removed === 1 ? 'orphaned upload' : 'orphaned uploads',
        bytes: delta((x) => (x.attachments_bytes || 0) + (x.thumbs_bytes || 0)), head: (n) => `Removed ${plural(n, 'orphaned upload', 'orphaned uploads')}` };
      return { step, n: null, label: 'compacted', bytes: delta((x) => x.db_bytes || 0), head: () => 'Compacted the WAL' };
    });
  }

  function cleanupCard(kind, action, parts) {
    const card = h('div', { id: 'cleanup-card', class: 'cleanup-card is-' + kind, 'data-action': action,
      role: kind === 'bad' ? 'alert' : 'status', 'aria-busy': kind === 'run' ? 'true' : null }, ...parts);
    if (kind !== 'run') {
      card.append(h('button', { type: 'button', class: 'icon-btn cleanup-x', 'aria-label': 'Dismiss cleanup result',
        'data-tip': 'Dismiss', onclick: () => dismissCleanupCard(action) }, icon('close', 14)));
    }
    return card;
  }

  function cardHead(kind, title, sub) {
    return [h('div', { class: 'cleanup-head' }, cardIcon(kind === 'run' ? 'spin' : kind), h('span', { class: 'cleanup-title', text: title })),
      sub ? h('p', { class: 'cleanup-sub', text: sub }) : null];
  }

  function showCleanupCard(card) {
    const slot = $('storage-result');
    const old = slot.querySelector('#cleanup-card');
    // Keep a status card in place while its content changes, so the polite live region is announced reliably.
    if (old && old.getAttribute('role') === 'status' && card.getAttribute('role') === 'status') {
      old.className = card.className;
      old.dataset.action = card.dataset.action;
      if (card.hasAttribute('aria-busy')) old.setAttribute('aria-busy', 'true'); else old.removeAttribute('aria-busy');
      old.replaceChildren(...card.childNodes);
      return old;
    }
    slot.replaceChildren(card);
    return card;
  }

  function dismissCleanupCard(action) {
    clear($('storage-result'));
    const back = document.querySelector(`[data-cleanup="${CSS.escape(action)}"]`);
    if (back && back.getClientRects().length) back.focus({ preventScroll: true });
  }

  function cleanupResultCard(action, r, before) {
    const c = r.cleaned || {};
    const after = r.storage || null;
    const rows = cleanupRows(action, c, before, after);
    const freed = before && after ? Math.max(0, (before.total_bytes || 0) - (after.total_bytes || 0)) : 0;
    const counted = rows.filter((x) => x.n > 0);
    if (!counted.length && freed <= 0) {
      const notes = ['orphans', 'events', 'backups'].filter((k) => CLEANUP_STEPS[action].includes(k)).map((k) => CLEAN_NOTE[k]);
      const list = notes.length > 1 ? `${notes.slice(0, -1).join(', ')} and ${notes[notes.length - 1]}` : notes[0];
      const sub = list ? `${list[0].toUpperCase()}${list.slice(1)}. Nothing was removed.` : 'The WAL had nothing to compact. Nothing was removed.';
      return cleanupCard('clean', action, cardHead('clean', 'Already clean', sub));
    }
    const single = action !== 'all';
    const title = !single && freed > 0 ? `Freed ${fmtBytes(freed)}` : (single ? rows[0] : counted[0] || rows[0]).head(single ? rows[0].n : (counted[0] || rows[0]).n);
    const went = before && after && freed > 0 ? ` Storage went from ${fmtBytes(before.total_bytes)} to ${fmtBytes(after.total_bytes)}.` : '';
    const sub = `${CLEANUP_DONE[action]} finished just now.${single && freed > 0 ? ` Freed ${fmtBytes(freed)}.` : ''}${went}`;
    const parts = cardHead('ok', title, sub);
    if (freed > 0) {
      const kept = Math.max(0, Math.min(100, 100 * (after.total_bytes || 0) / Math.max(1, before.total_bytes || 0)));
      const keptEl = h('span', { class: 'cleanup-kept' });
      const freedEl = h('span', { class: 'cleanup-freed' });
      keptEl.style.width = kept + '%';
      freedEl.style.width = (100 - kept) + '%';
      parts.push(h('div', { class: 'cleanup-bar', role: 'img',
        'aria-label': `Storage went from ${fmtBytes(before.total_bytes)} to ${fmtBytes(after.total_bytes)}` }, keptEl, freedEl));
    }
    parts.push(h('ul', { class: 'cleanup-steps' }, rows.map((x) => h('li', { class: x.n === 0 ? 'is-zero' : null, 'data-step': x.step },
      h('span', {}, x.n == null ? h('b', { text: 'WAL' }) : h('b', { class: 'tnum', text: fmtNum(x.n) }), ' ', x.label),
      x.bytes > 0 ? h('span', { class: 'cleanup-bytes tnum', text: fmtBytes(x.bytes) }) : null))));
    return cleanupCard('ok', action, parts);
  }

  async function runCleanup(action, trigger) {
    const seq = ++cleanupSeq;
    const before = shownStorage;
    const buttons = document.querySelectorAll('[data-cleanup]');
    buttons.forEach((x) => { x.disabled = true; });
    const [title, sub] = CLEANUP_RUNNING[action];
    showCleanupCard(cleanupCard('run', action, cardHead('run', title, sub)));
    let card = null;
    try {
      const r = await api('POST', '/api/v1/admin/cleanup', { action });
      if (seq !== cleanupSeq) return;
      card = cleanupResultCard(action, r, before);
      if (r.storage) {
        storageSnapshot = { data: r.storage, readAt: Date.now() };
        renderStorage(r.storage);
      }
      schedule({ board: true });
    } catch (e) {
      if (seq !== cleanupSeq) return;
      card = cleanupCard('bad', action, [...cardHead('bad', 'Cleanup stopped', e.message),
        h('button', { type: 'button', class: 'ghost cleanup-retry', onclick: () => runCleanup(action, trigger) }, 'Try again')]);
    } finally {
      // The buttons stay disabled for the whole run, so no second run can overlap this one.
      buttons.forEach((x) => { x.disabled = false; });
    }
    if (!card) return;
    showCleanupCard(card);
    // Disabling the button dropped its focus; give it back so the keyboard user keeps their place.
    const ae = document.activeElement;
    if ((!ae || ae === document.body) && trigger && trigger.isConnected) trigger.focus({ preventScroll: true });
  }



  let initialized = false;
  function init() {
    if (initialized) return;
    initialized = true;
    $('manage-hooks').addEventListener('click', async () => {
      const session = S.session;
      try {
        await Promise.all([
          MOD.lazy.load('hooks-admin'),
          typeof ensureDrawerResize === 'function' ? ensureDrawerResize() : Promise.resolve(),
        ]);
        if (session === S.session && B.canManageHooks(S.me?.role)) root.LyraHooksAdmin.open();
      } catch (err) { if (session === S.session) toast(err.message, 'bad'); }
    });
    $('badge-role').addEventListener('change', () => {
      $('badge-feedback').textContent = '';
      renderRoleBadges();
    });
    $('role-badge-form').addEventListener('input', onBadgeField);
    $('role-badge-form').addEventListener('change', onBadgeField);
    $('role-badge-form').addEventListener('submit', (ev) => { ev.preventDefault(); saveRoleBadge(false); });
    $('badge-reset').addEventListener('click', () => saveRoleBadge(true));
    $('gov-nav')?.addEventListener('keydown', (ev) => {
      if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing || !GOV.links.length) return;
      const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1, Home: 'first', End: 'last' }[ev.key];
      if (step === undefined) return;
      const curIdx = Math.max(0, GOV.links.findIndex((l) => l.h2.id === GOV.activeId));
      const nextIdx = step === 'first' ? 0 : step === 'last' ? GOV.links.length - 1
        : (curIdx + step + GOV.links.length) % GOV.links.length;
      ev.preventDefault();
      selectGovSection(GOV.links[nextIdx], { focusTab: true, resetScroll: true });
    });
    $('role-badge-form').addEventListener('keydown', (ev) => {
      if (!/^Arrow(Up|Down|Left|Right)$/.test(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      if (ev.target.closest('.badge-glyph')) return;
      const rows = badgeRows();
      const r = rows.findIndex((row) => row.includes(ev.target));
      if (r < 0) return;
      const c = rows[r].indexOf(ev.target);
      // A vertical key never moves sideways: with no row below (or above), focus stays put (john #4775, chris #4779).
      const next = ev.key === 'ArrowUp' || ev.key === 'ArrowDown' ? rows[r + (ev.key === 'ArrowDown' ? 1 : -1)] || [] : null;
      const target = next ? next[Math.min(c, next.length - 1)] : rows[r][c + (ev.key === 'ArrowRight' ? 1 : -1)];
      ev.preventDefault();
      if (target) target.focus();
    });
    for (const type of ['lyra-select-commit', 'change']) {
      $('badge-glyph').addEventListener(type, () => { const face = $('badge-face'); if (face && !face.disabled) face.focus(); });
    }
    window.addEventListener('pointerdown', () => {
      const pop = POP.open && popEl(POP.open), ae = document.activeElement;
      popHeldFocus = !!pop && !!ae && (pop.contains(ae) || ae === POP.anchor
        || (!!ae.closest('.select-menu') && !!pop.querySelector('.select-trigger[aria-expanded="true"]')));
    }, true);
    document.addEventListener('pointerdown', (ev) => {
      if (!POP.open) return;
      const t = ev.target, pop = popEl(POP.open), anchor = POP.anchor;
      if (pop.contains(t) || (anchor && anchor.contains(t)) || (t.closest && t.closest('.select-menu'))) return;
      const hadFocus = popHeldFocus;
      closePop(false);
      if (hadFocus && anchor) {
        refocusAfterOutsideClick(anchor, ev.pointerId, (ae) => (pop.hidden && pop.contains(ae)) || (ae.tabIndex < 0 && !ae.matches(POP_CONTROL)));
      }
    });
    bindPopKeys($('badge-pop'), 'badge');
    window.addEventListener('resize', () => placePop());
    bindPickToSubmit($('senator-form'));
    $('senator-form').addEventListener('keydown', (ev) => {
      // An open custom-select menu takes Escape first (select.js listens on window, after this handler).
      if (ev.key === 'Escape' && SB.open && !ev.defaultPrevented && !document.querySelector('.select-menu')) {
        ev.preventDefault(); setSenatorForm(false, true);
      }
    });

    $('senator-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      $('senator-error').textContent = '';
      const pid = $('senator-agent').value;
      if (!pid) { $('senator-error').textContent = 'Select an admitted agent to appoint.'; return; }
      try { applySenators(await api('POST', '/api/v1/senate/senators', { principal_id: Number(pid) })); setSenatorForm(false, true); }
      catch (e) { $('senator-error').textContent = senateError(e); }
    });
    $('pool-rename-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!editingPool) return;
      const btn = $('pool-rename-form').querySelector('button[type="submit"]');
      if (btn) btn.disabled = true;
      try {
        if (await savePoolName(editingPool.id, $('pool-name-input').value)) $('pool-dialog').close();
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $('pool-dialog').addEventListener('close', () => {
      const prev = editingPool;
      editingPool = null;
      if (!prev || $('main').hidden) return;
      const fresh = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(prev.id))}"] .pool-rename-btn`);
      const back = (prev.trigger && prev.trigger.isConnected) ? prev.trigger : fresh;
      if (back && back.getClientRects().length) back.focus({ preventScroll: true });
    });
    $('pools').addEventListener('keydown', (ev) => {
      if (!/^Arrow(Left|Right)$/.test(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
      if (!ev.target.classList || !ev.target.classList.contains('select-trigger')) return;
      const list = poolPickers();
      const i = list.indexOf(ev.target);
      if (i < 0) return;
      ev.preventDefault();
      const next = list[i + (ev.key === 'ArrowRight' ? 1 : -1)];
      if (next) next.focus({ preventScroll: true });
    });
    $('invite-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      $('admin-error').textContent = '';
      const who = $('inv-name').value;
      const handle = $('inv-handle').value;
      try {
        const r = await api('POST', '/api/v1/admin/invites', { display_name: who || null,
          handle: handle || null });
        showInviteCode(r.code, who, handle);
        $('inv-name').value = ''; $('inv-handle').value = '';
        schedule({ board: true });
      } catch (e) { $('admin-error').textContent = e.message; }
    });
    document.querySelectorAll('[data-cleanup]').forEach((b) => b.addEventListener('click', () => {
      const action = b.dataset.cleanup;
      if (CLEANUP_CONFIRM[action] && !window.confirm(CLEANUP_CONFIRM[action])) return;
      runCleanup(action, b);
    }));
  }

  function renderBody(storage) {
    const hooksSec = $('manage-hooks').closest('section');
    const hooksAvail = B.canManageHooks(S.me?.role);
    hooksSec.dataset.govUnavailable = hooksAvail ? '' : '1';
    if (!hooksAvail) hooksSec.hidden = true;
    const senSec = $('senators').closest('section');
    const senAvail = Array.isArray(S.board.senators);
    senSec.dataset.govUnavailable = senAvail ? '' : '1';
    if (!senAvail) senSec.hidden = true;
    buildSenateScene();
    renderRoleBadges();
    root.LyraSpend?.renderSenate();                 // Task #264: Connectors and API spend join the section index
    root.renderConsul();
    renderSenators();
    renderSenateOrgMemory();
    renderRoles();
    syncGovNav();
    renderControl();
    renderAdmin();
    renderStorage(storage);
  }

  function resetSession() {
    cleanupSeq++;
    root.LyraSpend?.reset();
    shownStorage = null;
    SB.page = 1;
    SB.q = '';
    SB.open = false;
    INV.openPage = 1;
    INV.closedPage = 1;
    INV.closedOpen = false;
    GOV.links = [];
    GOV.key = '';
    GOV.activeId = null;
    document.querySelectorAll('#senate-governance > .gov-body > section.admin-section').forEach((sec) => {
      delete sec.dataset.govUnavailable;
      sec.hidden = false;
    });
    const hooksReset = $('manage-hooks')?.closest('section');
    if (hooksReset) hooksReset.hidden = true;
    dropSeatPop();
    closePop(false);
    clearAllPoolNotices();
    editingPool = null;
    badgeDrafts.clear();
    badgeFormKey = '';
    savingBadge = false;
    const statusBox = $('senate-status');
    if (statusBox) {
      clear(statusBox);
      delete statusBox.dataset.shape;
      statusBox.classList.remove('has-consul');
    }
    const sens = $('senators');
    const senForm = $('senator-form');
    if (sens) {
      for (const kid of [...sens.children]) if (kid !== senForm) kid.remove();
    }
    if (senForm) senForm.hidden = true;
    for (const id of [
      'gov-nav-list', 'senators-pager', 'senator-agent', 'senate-control', 'senate-control-pager',
      'invites', 'revoked', 'pools', 'pools-pager', 'storage',
      'servers-map', 'servers-status', 'servers-list', 'servers-pager', 'servers-detail',
    ]) {
      const node = $(id);
      if (node) clear(node);
    }
    for (const id of [
      'senate-error', 'senator-error', 'senate-seats', 'invites-count', 'admin-error',
      'pool-status', 'pool-error', 'storage-result',
      'servers-count', 'servers-error', 'badge-feedback',
    ]) {
      const node = $(id);
      if (node) node.textContent = '';
    }
    $('invite-form')?.reset();
    const codeBox = $('invite-code');
    if (codeBox) { clear(codeBox); codeBox.hidden = true; }
    const sFilter = $('servers-filter');
    if (sFilter) sFilter.value = '';
  }

  root.renderConsul = renderConsul;
  root.renderPools = renderPools;
  root.renderRoleBadges = renderRoleBadges;
  root.buildSenateScene = buildSenateScene;
  root.LyraSenate = {
    init,
    renderBody,
    renderControl,
    renderRoleBadges,
    isPopoverOpen: () => !!POP.open,
    goToSection,
    syncNav: syncGovNav,
    resetSession,
  };
})(window);
