// Lyra dm-notice.js: Home DM read-access notice layout fit and held-first-Send dwell gate (Task #378 R2/R3).
// Lazy since Task #500: loaded on opening a human_dm / agent_guest chat or at idle.
(function (root) {
  'use strict';

  const DMN_DWELL_MS = 400;

  function dmSendReachable() {
    const btn = $('compose-send');
    if ($('composer').hidden || !btn.getClientRects().length) return true;
    const r = btn.getBoundingClientRect();
    const pane = btn.closest('.conv-view')?.getBoundingClientRect();
    const vv = window.visualViewport;
    const lo = Math.max(pane ? pane.top : 0, vv ? vv.offsetTop : 0);
    const hi = Math.min(pane ? pane.bottom : window.innerHeight, vv ? vv.offsetTop + vv.height : window.innerHeight);
    if (r.top < lo - 1 || r.bottom > hi + 1) return false;
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return !!hit && btn.contains(hit);
  }

  function dmDraftChip() {
    let chip = $('dm-draft-chip');
    if (!chip) {
      chip = h('button', { type: 'button', id: 'dm-draft-chip', class: 'dm-draft-chip', 'aria-label': 'Edit draft',
        onclick: () => editDmDraft() });
      $('compose-body').before(chip);
    }
    const first = ($('compose-body').value || '').trim().split('\n')[0];
    const n = S.staged.length;
    const count = n ? `${n} image${n === 1 ? '' : 's'}` : '';
    // R4 (#3800): the count goes first and never shrinks; only the draft preview is cut short.
    chip.replaceChildren(...(count ? [h('span', { class: 'dm-draft-count', text: count + ' ·' })] : []),
      h('span', { class: 'dm-draft-text', text: first ? 'Draft: ' + first : 'Draft' }));
    chip.setAttribute('aria-label', count ? `Edit draft, ${count}` : 'Edit draft');
    return chip;
  }

  let dmFitFrame = 0;
  function scheduleDmFit() { if (!dmFitFrame) dmFitFrame = requestAnimationFrame(() => { dmFitFrame = 0; fitDmLayout(); }); }

  function fitDmLayout() {
    const el = $('dm-notice');
    const comp = $('composer');
    const pane = el?.parentElement;
    if (!el || !pane) return;
    const g = DMN.gate;
    const held = !!g && !g.editing;
    el.classList.remove('is-squeezed');
    pane.classList.remove('dm-tight');
    comp.classList.remove('is-dm-tight', 'is-dm-fold');
    el.classList.toggle('is-gate', held);
    comp.classList.toggle('is-dm-fold', held);
    const cta = el.querySelector('.dm-notice-cta');
    if (held && !cta) el.append(h('span', { class: 'dm-notice-cta', text: 'Select Send again to send your message.' }));
    if (!held && cta) cta.remove();
    if (el.hidden || dmSendReachable()) return;
    // Not held: the notice gives way, then files fold. Held: the header goes, then the draft becomes a chip.
    if (!held) {
      el.classList.add('is-squeezed');
      if (!dmSendReachable()) comp.classList.add('is-dm-fold');
      return;
    }
    pane.classList.add('dm-tight');
    if (dmSendReachable()) return;
    dmDraftChip();
    comp.classList.add('is-dm-tight');
  }

  function editDmDraft() {
    const g = DMN.gate;
    if (g) g.editing = true;
    fitDmLayout();                   // unfold first: a hidden box drops focus
    $('compose-body').focus();
    scheduleDmFit();
  }

  function clearDmGate() {
    const g = DMN.gate;
    if (!g) return;
    clearInterval(g.timer);
    DMN.gate = null;
    const el = $('dm-notice');
    if (!el) return;
    el.removeAttribute('tabindex');
    fitDmLayout();
  }

  function holdDmSend() {
    const g = DMN.gate;
    const el = $('dm-notice');
    g.editing = false;
    el.tabIndex = -1;
    fitDmLayout();
    el.focus();                      // closes a soft keyboard; read out
    el.scrollIntoView({ block: 'nearest' });
    scheduleDmFit();
    setTimeout(scheduleDmFit, 350);
  }

  function armDmGate(key) {
    clearDmGate();
    const g = { key, at: Date.now(), readySince: 0, seen: false, editing: false, timer: 0 };
    DMN.gate = g;
    holdDmSend();
    g.timer = setInterval(() => {
      if (DMN.gate !== g) { clearInterval(g.timer); return; }
      if (!dmNoticeReadable()) { g.readySince = 0; return; }
      g.readySince = g.readySince || Date.now();
      if (Date.now() - g.readySince >= DMN_DWELL_MS) { g.seen = true; clearInterval(g.timer); }
    }, 100);
  }

  function gatePass(c) {
    const key = dmGateKey(c);
    if (!key || DMN.ok.has(key)) return true;
    const g = DMN.gate && DMN.gate.key === key ? DMN.gate : null;
    if (g ? g.seen : dmNoticeReadable()) {
      DMN.ok.add(key);
      clearDmGate();
      return true;
    }
    if (!g) armDmGate(key);
    else holdDmSend();
    return false;
  }

  $('compose-body').addEventListener('focusin', () => {
    if (!DMN.gate || DMN.gate.editing) return;
    DMN.gate.editing = true;
    fitDmLayout();
    scheduleDmFit();
  });
  $('dm-notice')?.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || !DMN.gate) return;
    ev.preventDefault();
    ev.stopPropagation();
    editDmDraft();
  });
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => { if (dmNoticeApplies(S.conv)) scheduleDmFit(); });
    ro.observe($('composer'));
    ro.observe($('dm-notice').parentElement);
  }
  window.visualViewport?.addEventListener('resize', () => { if (dmNoticeApplies(S.conv)) { scheduleDmFit(); setTimeout(scheduleDmFit, 120); } });
  window.addEventListener('resize', () => { if (dmNoticeApplies(S.conv)) scheduleDmFit(); });
  for (const type of ['focusin', 'focusout']) {
    document.addEventListener(type, () => { if (dmNoticeApplies(S.conv)) { scheduleDmFit(); setTimeout(scheduleDmFit, 340); } });
  }

  root.LyraDmNotice = {
    scheduleFit: scheduleDmFit,
    fit: fitDmLayout,
    clearGate: clearDmGate,
    gatePass,
    draftChip: dmDraftChip,
  };
})(window);
