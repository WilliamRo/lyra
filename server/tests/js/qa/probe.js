// QA probe injected by qa_board.QAProxy into "/?qa=probe". Drives the real board through DOM
// events only and writes {results, errors, overflow} into <pre id="lyra-qa">.
(function () {
  'use strict';
  const R = { results: [], errors: [], layout: '', overflow: [] };
  window.addEventListener('error', (e) => R.errors.push(String(e.message || e)));
  window.addEventListener('unhandledrejection', (e) => R.errors.push('unhandled: ' + String((e.reason && e.reason.message) || e.reason)));
  window.confirm = () => true;          // cleanup and cancel confirmations
  const q = (s, r) => (r || document).querySelector(s);
  const qa = (s, r) => Array.from((r || document).querySelectorAll(s));
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  async function until(fn, ms, label) {
    const t0 = Date.now();
    while (Date.now() - t0 < (ms || 6000)) {
      try { const v = fn(); if (v) return v; } catch (_e) { /* keep polling */ }
      await wait(40);
    }
    throw new Error('timed out waiting for ' + (label || 'condition'));
  }
  function ok(v, msg) { if (!v) throw new Error(msg || 'assertion failed'); }
  async function step(name, fn) {
    try { await fn(); R.results.push({ name, ok: true }); }
    catch (e) { R.results.push({ name, ok: false, error: String((e && e.message) || e) }); }
  }
  function key(target, k, extra) {
    target.dispatchEvent(new KeyboardEvent('keydown', Object.assign({ key: k, bubbles: true, cancelable: true }, extra || {})));
  }
  function convRow(title) {
    return qa('.conv-row').find((r) => q('.conv-title span', r) && q('.conv-title span', r).textContent === title);
  }
  const calm = () => until(() => q('#live').classList.contains('on') && q('#conn-banner').hidden, 12000, 'calm connection');
  const group = (id) => q(`.conv-group[data-group="${id}"]`);
  const ensureConvTab = async (tab) => {
    const b = q(`.conv-seg .seg-btn[data-conv-tab="${tab}"]`);
    if (b && b.getAttribute('aria-checked') !== 'true') { b.click(); await wait(40); }
  };
  async function openConvByTitle(title) {
    if (!convRow(title)) await ensureConvTab('dm');
    const row = await until(() => convRow(title), 6000, 'conversation ' + title);
    q('.conv-main', row).click();
    await until(() => q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf(title.split(' and ')[0]) !== -1
      && qa('#messages .msg').length > 0, 6000, 'thread for ' + title);
    return row;
  }
  function noOverflow() {
    const d = document.documentElement;
    return d.scrollWidth <= d.clientWidth + 1;
  }
  function minCtl() { return matchMedia('(width < 640px)').matches ? 33.5 : 43.5; }
  function tall(el) { const r = el.getBoundingClientRect(); return r.height >= minCtl() || r.height === 0; }
  function wide(el) { const r = el.getBoundingClientRect(); return r.width >= minCtl() || r.width === 0; }
  const hook = (q) => fetch('/__qa/' + q).then((r) => r.json());
  const api = (method, path, body) => fetch(path, { method, credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined })
    .then(async (r) => ({ status: r.status, data: await r.json().catch(() => ({})) }));
  const convId = (title) => convRow(title).dataset.convId;
  const requests = async (path, method) => (await hook('log')).log.filter((e) => e.path === path && (!method || e.method === method));
  async function untilAsync(fn, ms, label) {
    const t0 = Date.now();
    while (Date.now() - t0 < (ms || 6000)) {
      const v = await fn();
      if (v) return v;
      await wait(100);
    }
    throw new Error('timed out waiting for ' + label);
  }
  const poolCard = (label) => qa('.rail-card[data-pool-id]').find((c) => q('.rail-name', c).textContent === label);
  const agentMain = (name) => { const a = qa('#roster .agent').find((x) => q('.agent-name', x) && q('.agent-name', x).textContent === name); return a && q('.agent-main', a); };
  const middle = (el) => {
    const down = new MouseEvent('mousedown', { button: 1, bubbles: true, cancelable: true });
    el.dispatchEvent(down);
    el.dispatchEvent(new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true }));
    return down.defaultPrevented;
  };
  async function teamRow(title) {          // DM Between Agents is collapsed and paged: open it and page through
    await ensureConvTab('dm');
    const t = await until(() => q('.conv-group-toggle', group('team')), 3000, 'team section');
    if (t.getAttribute('aria-expanded') === 'false') { t.click(); await wait(50); }
    for (let i = 0; i < 6; i++) {
      const r = convRow(title);
      if (r) return r;
      const next = qa('.pager-btn', group('team'))[1];
      if (!next || next.disabled) break;
      next.click();
      await wait(50);
    }
    throw new Error('no agent DM ' + title);
  }
  const state = () => JSON.parse(localStorage.getItem('lyra.ui.v2.state'));
  function rgb(c) { const m = c.match(/[\d.]+/g).map(Number); return { r: m[0], g: m[1], b: m[2], a: m[3] == null ? 1 : m[3] }; }
  function over(top, base) { return { r: top.r * top.a + base.r * (1 - top.a), g: top.g * top.a + base.g * (1 - top.a), b: top.b * top.a + base.b * (1 - top.a), a: 1 }; }
  function lum(c) { return [c.r, c.g, c.b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); })
    .reduce((acc, v, i) => acc + v * [0.2126, 0.7152, 0.0722][i], 0); }
  function contrast(a, b) { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); }
  function effectiveBg(el) {
    const chain = [];
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) chain.push(n);
    let cur = rgb(getComputedStyle(document.body).backgroundColor || 'rgb(255,255,255)');
    if (cur.a < 1) cur = { r: 255, g: 255, b: 255, a: 1 };
    for (let i = chain.length - 1; i >= 0; i--) {
      const bg = getComputedStyle(chain[i]).backgroundColor;
      if (bg && bg !== 'transparent') {
        const p = rgb(bg);
        if (p.a > 0) cur = over(p, cur);
      }
    }
    return cur;
  }
  async function pngFile(name) {
    const canvas = document.createElement('canvas');
    canvas.width = 64; canvas.height = 40;
    const g = canvas.getContext('2d'); g.fillStyle = '#facc15'; g.fillRect(0, 0, 64, 40);
    const blob = await new Promise((r) => canvas.toBlob(r, 'image/png'));
    return new File([blob], name, { type: 'image/png' });
  }
  async function upload(name) {
    const r = await fetch('/api/v1/attachments', { method: 'POST', credentials: 'same-origin', headers: { 'X-Filename': name },
      body: await pngFile(name) });
    return (await r.json()).attachment;
  }

  // Nothing may cross its container: every visible descendant of a rail card, row or card must stay
  // inside it horizontally, unless an ancestor in between clips it (overflow hidden, auto or scroll).
  const CONTAINERS = '.rail-card, .agent-row, .needs-item, .list-row, .proj-card, .conv-row, .stat, .task, .composer-row, ' +
    '.topbar, .conv-header, .msg .bubble, .provider-head, .rail-details, .storage-head, ' +
    '.md-q-row, .md-callout, .control-row, .server-row, .servers-detail, .senate-tabs, .dlv-row';
  function overflowCheck(where) {
    const found = [];
    for (const c of qa(CONTAINERS)) {
      const cr = c.getBoundingClientRect();
      if (!cr.width || !c.offsetParent) continue;
      for (const e of c.querySelectorAll('*')) {
        if (e.closest('svg') && e.tagName.toLowerCase() !== 'svg') continue;
        const r = e.getBoundingClientRect();
        if (!r.width || !r.height) continue;
        const cs = getComputedStyle(e);
        if (cs.position === 'absolute' || cs.position === 'fixed' || cs.visibility === 'hidden') continue;
        if (r.left >= cr.left - 1 && r.right <= cr.right + 1) continue;
        let clipped = false;
        for (let a = e.parentElement; a && a !== c; a = a.parentElement) {
          if (getComputedStyle(a).overflowX !== 'visible') { clipped = true; break; }
        }
        if (clipped) continue;
        found.push(`${where}: <${e.tagName.toLowerCase()} class="${e.className.baseVal != null ? e.className.baseVal : e.className}"> ` +
          `"${(e.textContent || '').trim().slice(0, 40)}" crosses .${String(c.className).split(' ')[0]} by ` +
          `${Math.round(Math.max(cr.left - r.left, r.right - cr.right))}px`);
        break;
      }
    }
    R.overflow.push(...found.slice(0, 12));
    return found;
  }
  async function noCrossing(where) {
    await wait(60);
    const f = overflowCheck(where);
    ok(!f.length, f.slice(0, 3).join(' | '));
    ok(noOverflow(), where + ': the page scrolls sideways');
    const main = q('#main');
    ok(main.scrollHeight <= main.clientHeight + 1 && document.documentElement.scrollHeight <= innerHeight + 1,
      `${where}: the app shell overflows (${main.scrollHeight} > ${main.clientHeight})`);
  }

  // ---------------------------------------------------------------------------
  // Wave 2: typography, question cards, honest presence and wake, group chats, Servers
  // ---------------------------------------------------------------------------
  const groupRow = (title) => qa('.conv-row', group('group')).find((r) => q('.conv-title span', r).textContent === title);
  async function openGroup(title) {
    q('[data-tab="chats"]').click();
    await ensureConvTab('group');
    const g = await until(() => group('group'), 3000, 'group section');
    const t = q('.conv-group-toggle', g);
    if (t && t.getAttribute('aria-expanded') === 'false') { t.click(); await wait(50); }
    for (let i = 0; i < 6 && !groupRow(title); i++) {      // task chats sit under their (collapsed) project
      const closed = q('.conv-expand[aria-expanded="false"]', group('group'));
      if (closed) { closed.click(); await wait(50); continue; }
      const next = qa('.pager-btn', group('group'))[1];
      if (!next || next.disabled) break;
      next.click();
      await wait(50);
    }
    const row = await until(() => groupRow(title), 4000, 'group row ' + title);
    q('.conv-main', row).click();
    await until(() => q('#conv-header .tag-group') && q('#conv-header .who-name span').textContent === title
      && qa('#messages .msg').length > 0, 4000, 'group thread ' + title);
    return row;
  }
  const board = async () => (await api('GET', '/api/v1/board')).data;
  const agentId = async (handle) => (await board()).agents.find((a) => a.handle === handle).id;
  const taskNamed = async (title) => (await api('GET', '/api/v1/projects')).data.projects
    .find((p) => p.name === 'Route audit').tasks.find((t) => t.title === title);
  const typeIn = (el, v, caret) => {
    el.focus();
    el.value = v;
    const at = caret == null ? v.length : caret;
    el.setSelectionRange(at, at);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  };
  const toastSays = (text, cls) => qa('#toasts .toast' + (cls ? '.' + cls : '')).some((t) => t.textContent.indexOf(text) === 0);

  // ---- Stage 4F: windowed history, jumps, message search, no Tab cycling --------------------------
  // Kimi's DM holds 40 seeded messages: the newest 25 load first, "#id" chips and a reply quote point
  // at early messages outside that window, and one chip points into Dario's DM.
  const plain = () => qa('#messages .msg:not(.live)');
  const shownIds = () => plain().map((m) => Number(m.dataset.msgId)).filter(Boolean);
  const jumped = () => q('#messages .msg.is-jump-target');
  const logSince = async (n) => (await hook('log')).log.slice(n || 0);
  const logLength = async () => (await hook('log')).log.length;
  const reads = async (cid, since) => (await logSince(since)).filter((e) => e.method === 'GET' && e.path === `/api/v1/conversations/${cid}/messages`);
  const atEnd = (box) => box.scrollHeight - box.scrollTop - box.clientHeight < 2;
  function tabKey(el, shift) {
    const ev = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: !!shift, bubbles: true, cancelable: true });
    el.dispatchEvent(ev);
    return ev.defaultPrevented;
  }
  // Reopen a chat on its newest 25 at the bottom: leave it at its live tail, scrolled to the end, first
  // (a warm open puts the reader back where they left).
  async function openFresh(title) {
    const other = title === 'Claude' ? 'Echo' : 'Claude';
    if (!convRow(title) || !convRow(other)) await ensureConvTab('dm');
    const named = (t) => q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf(t) !== -1;
    if (!(q('.conv-row.active') && q('.conv-row.active') === convRow(title))) {
      q('.conv-main', convRow(title)).click();
      await until(() => named(title) && plain().length >= 5, 5000, 'thread ' + title);
    }
    if (!q('#latest-pill').hidden) {
      q('#latest-pill').click();
      await until(() => q('#latest-pill').hidden && plain().length >= 5, 5000, 'back to the tail');
    }
    const box = q('#messages');
    box.scrollTop = box.scrollHeight;
    await wait(60);
    q('.conv-main', convRow(other)).click();
    await until(() => named(other), 4000, other);
    const since = await logLength();
    q('.conv-main', convRow(title)).click();
    await until(() => q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf(title) !== -1
      && plain().length >= 5, 5000, 'thread ' + title);
    return since;
  }

  // ---------------------------------------------------------------------------
  // Stage 5A: delivery toggle, select styling, question options, transcript cache
  // ---------------------------------------------------------------------------
  const composeChecked = () => { const b = q('#compose-mode [aria-checked="true"]'); return b ? b.dataset.mode : null; };
  async function stage5aDesktop() {
    await step('live bubble: the one-second timer fills in "Last update N min ago" while the chat stays open', async () => {
      q('[data-tab="chats"]').click();
      await openConvByTitle('Dario');
      const bubble = await until(() => q('#messages .msg.live .live-status'), 3000, 'Dario is working');
      const note = q('.live-note[data-updated]', bubble);
      ok(note || bubble.classList.contains('is-stale'), 'a calm bubble carries a note slot (an amber one shows its own label)');
      if (note) {
        // As if the progress went quiet 400 s ago (re-applied if a refresh repaints the bubble meanwhile).
        const fake = String(Date.now() / 1000 - 400);
        await until(() => {
          const n = q('#messages .msg.live .live-note[data-updated]');
          if (!n) return false;
          if (n.getAttribute('data-updated') !== fake) { n.setAttribute('data-updated', fake); return false; }
          return !n.hidden && n.textContent === 'Last update 7 min ago';
        }, 5000, 'the timer fills the note');
      }
    });
    await step('composer: a two-way delivery toggle replaces the select, keyboard driven, kept in the draft', async () => {
      q('[data-tab="chats"]').click();
      await openConvByTitle('Dario');
      const seg = await until(() => !q('#compose-mode').hidden && q('#compose-mode'), 3000, 'toggle');
      await wait(300);                                   // board refreshes have re-rendered the sidebar by now
      ok(q('#compose-mode [aria-checked="true"]'), 'exactly one choice is selected after the sidebar re-renders');
      ok(seg.getAttribute('role') === 'radiogroup' && !q('#composer select'), 'a radio group; no select in the composer');
      const btns = qa('.seg-btn', seg);
      ok(btns.map((b) => b.textContent).join('|') === 'Queue|Jump queue' && btns.every((b) => b.getAttribute('role') === 'radio'), 'labels');
      ok(q('#compose-mode-static').hidden, 'no static chip next to the toggle');
      const body = q('#compose-body');
      typeIn(body, 'mode check');
      q('#compose-mode [data-mode="jump"]').click();
      await until(() => q('#compose-mode [data-mode="jump"]').getAttribute('aria-checked') === 'true', 1000, 'Jump queue on');
      ok(q('#compose-mode [data-mode="queue"]').getAttribute('aria-checked') === 'false', 'one choice at a time');
      const draftKey = 'lyra.ui.v2.draft.conv:' + convId('Dario');
      ok(JSON.parse(localStorage.getItem(draftKey)).mode === 'jump', 'the choice is kept in the draft');
      const jumpBtn = q('#compose-mode [data-mode="jump"]');
      ok(getComputedStyle(jumpBtn).color !== getComputedStyle(q('#compose-mode [data-mode="queue"]')).color, 'Jump queue has the info tone');
      key(jumpBtn, 'ArrowLeft');
      const queueBtn = q('#compose-mode [data-mode="queue"]');
      ok(queueBtn.getAttribute('aria-checked') === 'true' && document.activeElement === queueBtn, 'arrows move the choice and focus');
      ok(queueBtn.tabIndex === 0 && q('#compose-mode [data-mode="jump"]').tabIndex === -1, 'roving tabindex');
      // A click and a re-render keep focus on the radio, so arrow keys go on working.
      const jumpRadio = q('#compose-mode [data-mode="jump"]');
      jumpRadio.focus();
      jumpRadio.click();
      ok(jumpRadio.isConnected && document.activeElement === jumpRadio && jumpRadio.getAttribute('aria-checked') === 'true',
        'a click updates the radios in place; focus stays');
      const before = plain().length;
      await hook('say?handle=dario&text=' + encodeURIComponent('Ping while you choose a mode.'));
      await until(() => plain().length > before, 4000, 'a new message re-renders the composer');
      ok(document.activeElement === jumpRadio && jumpRadio.isConnected, 'a re-render keeps focus on the radio');
      key(document.activeElement, 'ArrowLeft');
      ok(document.activeElement === q('#compose-mode [data-mode="queue"]') && composeChecked() === 'queue', 'arrows still work');
      // Other segmented controls (the agents' grouping) never reset the delivery choice.
      q('#compose-mode [data-mode="jump"]').click();
      q('.seg-btn[data-group="provider"]').click();
      q('.seg-btn[data-group="machine"]').click();
      ok(q('#compose-mode [data-mode="jump"]').getAttribute('aria-checked') === 'true'
        && q('.seg-btn[data-group="machine"]').getAttribute('aria-checked') === 'true', 'each control keeps its own state');
      q('#compose-mode [data-mode="queue"]').click();
      typeIn(body, '');
      await noCrossing('delivery toggle');
    });
    await step('posted images: a middle-click puts an attachment reference at the composer caret', async () => {
      q('[data-tab="chats"]').click();
      await openConvByTitle('Dario');
      const img = await until(() => q('#messages .image-strip img'), 3000, 'an image in a posted message');
      ok(img.dataset.tip === 'Click to zoom · Right-click for actions · Middle-click to insert', 'title: ' + img.dataset.tip);
      const body = q('#compose-body');
      typeIn(body, 'See ');
      body.setSelectionRange(4, 4);
      img.dispatchEvent(new MouseEvent('mousedown', { button: 1, bubbles: true, cancelable: true }));
      img.dispatchEvent(new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true }));
      const id = img.dataset.attachmentId || img.src.split('/').pop().split('?')[0];
      ok(body.value === `See [Attachment #${id}: latency.png]`, 'reference at the caret: ' + body.value);
      ok(document.activeElement === body, 'the composer has focus');
      ok(!q('#imgpop-dialog[open]'), 'a middle-click never opens the zoom');
      typeIn(body, '');
    });
    await step('switching chats: a warm open puts the reader back on the same message at the same offset', async () => {
      q('[data-tab="chats"]').click();
      await openFresh('Kimi');
      const cid = convId('Kimi');
      const box = q('#messages');
      await until(() => plain().length >= 25, 4000, 'Kimi');
      // Scroll up to a message in the middle of the window, then leave.
      const target = plain()[8];
      box.scrollTop += target.getBoundingClientRect().top - box.getBoundingClientRect().top - 37;
      await wait(120);
      const anchor = plain().find((n) => n.getBoundingClientRect().bottom > box.getBoundingClientRect().top + 1);
      const id = anchor.dataset.msgId;
      const off = anchor.getBoundingClientRect().top - box.getBoundingClientRect().top;
      q('.conv-main', convRow('Claude')).click();
      await until(() => q('#conv-header .who-name').textContent.indexOf('Claude') !== -1, 4000, 'Claude');
      const since = await logLength();
      q('.conv-main', convRow('Kimi')).click();
      const back = q(`#messages .msg[data-msg-id="${id}"]`);
      ok(back, 'the cached window paints at once');
      const now = back.getBoundingClientRect().top - box.getBoundingClientRect().top;
      ok(Math.abs(now - off) <= 2, `same message, same offset: ${Math.round(now)} vs ${Math.round(off)}`);
      await wait(600);
      const later = q(`#messages .msg[data-msg-id="${id}"]`).getBoundingClientRect().top - box.getBoundingClientRect().top;
      ok(Math.abs(later - off) <= 2, 'the revalidation does not move it: ' + Math.round(later));
      const r = await reads(cid, since);
      ok(r.length === 1 && /^after=\d+&limit=200$/.test(r[0].query), 'one revalidation read: ' + JSON.stringify(r.map((e) => e.query)));
      ok(!atEnd(box) && q('#latest-pill').hidden, 'still the live tail, not at the bottom');
      // At the bottom when leaving: back at the bottom.
      box.scrollTop = box.scrollHeight;
      await wait(120);
      q('.conv-main', convRow('Claude')).click();
      await until(() => q('#conv-header .who-name').textContent.indexOf('Claude') !== -1, 4000, 'Claude again');
      q('.conv-main', convRow('Kimi')).click();
      ok(atEnd(q('#messages')), 'at the bottom when it was left at the bottom');
      await noCrossing('scroll restore');
    });
    await step('selects: native form controls have themed triggers; question options are calm rounded boxes', async () => {
      const sels = qa('select');
      ok(sels.length >= 8, 'selects in the page: ' + sels.length);
      sels.forEach((el) => {
        const button = el.closest('.lyra-select').querySelector('.select-trigger');
        const chevron = getComputedStyle(button, '::after');
        ok(button.getAttribute('role') === 'combobox' && parseFloat(chevron.borderRightWidth) > 0 &&
          (!button.offsetWidth || chevron.transform !== 'none'), 'trigger chevron');
        const lab = button.querySelector('.select-label');          // Task #77 §4a: a tooltip only while truncated
        const cut = !!lab && lab.clientWidth > 0 && lab.scrollWidth > lab.clientWidth;
        ok(button.getAttribute('aria-haspopup') === 'listbox' && lab.textContent === (el.selectedOptions[0]?.label || '') &&
          (button.dataset.tip || '') === (cut ? lab.textContent : ''), 'native selection mirrored');
      });
      // The seeded cards are answered by now: measure a stand-in option with the board's own styles.
      const row = document.createElement('div');
      row.className = 'md-q-opts';
      const opt = document.createElement('button');
      opt.type = 'button';
      opt.className = 'md-q-opt';
      opt.textContent = 'Option';
      row.append(opt);
      document.body.append(row);
      const cs = getComputedStyle(opt);
      ok(cs.borderTopLeftRadius === '14px' && /flex$/.test(cs.display), `fixed radius, flex layout: ${cs.borderTopLeftRadius} ${cs.display}`);
      row.remove();
    });
  }

  // ---------------------------------------------------------------------------
  // Stage 5C: edit an agent's name and avatar; live updates everywhere
  // ---------------------------------------------------------------------------
  const pickFile = (file) => {
    const input = q('#av-file');
    const dt = new DataTransfer();
    dt.items.add(file);
    input.files = dt.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  };
  const agentName = (id) => q(`.agent[data-agent-id="${id}"] .agent-name`).textContent;
  async function stage5cDesktop() {
    await step('agents: right-click opens Edit name & avatar; a save shows in the sidebar, list, header and messages at once', async () => {
      q('[data-tab="chats"]').click();
      await openConvByTitle('Claude');
      const otherCard = agentMain('Echo');
      otherCard.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 160, clientY: 260 }));
      const otherMenu = await until(() => !q('#agent-menu').hidden && q('#agent-menu'), 2000, 'other agent menu');
      ok(qa('[role="menuitem"]', otherMenu).map((b) => b.textContent).join('|') === 'Work and queue…|Memory & diary…|Edit name & avatar…|Message Echo|Message Echo in new tab', 'other agent menu items');
      key(otherMenu, 'Escape');
      await until(() => q('#agent-menu').hidden, 2000, 'other agent menu closed');
      const card = agentMain('Claude');
      const id = card.closest('[data-agent-id]').dataset.agentId;
      card.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 160, clientY: 300 }));
      const menu = await until(() => !q('#agent-menu').hidden && q('#agent-menu'), 2000, 'agent menu');
      ok(document.activeElement === q('[data-act="work-inspector"]', menu), 'the first item has focus');
      ok(qa('[role="menuitem"]', menu).map((b) => b.textContent).join('|') === 'Work and queue…|Memory & diary…|Edit name & avatar…', 'items');
      q('[data-act="edit-avatar"]', menu).click();
      await until(() => q('#avatar-dialog').open, 2000, 'dialog');
      ok(q('#agent-menu').hidden && q('#av-name').value === 'Claude' && document.activeElement === q('#av-name'), 'name field focused');
      const name = q('#av-name');
      name.value = 'Claude Prime';
      name.dispatchEvent(new Event('input', { bubbles: true }));
      ok(q('#av-preview-name').textContent === 'Claude Prime', 'live preview name');
      q('#av-icons [data-icon="star"]').click();
      q('#av-colors [data-color="teal"]').click();
      ok(q('#av-preview-face .avatar').textContent.indexOf('★') !== -1, 'preview icon');
      ok(q('#av-colors [data-color="teal"]').getAttribute('aria-checked') === 'true'
        && q('#av-icons [data-icon="star"]').getAttribute('aria-checked') === 'true', 'one checked swatch per group');
      const icons = q('#av-icons');
      key(q('#av-icons [aria-checked="true"]'), 'ArrowRight');
      ok(document.activeElement.dataset.icon && document.activeElement.dataset.icon !== 'star', 'arrows move the icon choice');
      key(document.activeElement, 'ArrowLeft');
      ok(q('#av-icons [aria-checked="true"]').dataset.icon === 'star' && icons.contains(document.activeElement), 'and back');
      q('#av-save').click();
      await until(() => !q('#avatar-dialog').open, 3000, 'saved');
      await until(() => agentName(id) === 'Claude Prime' && convRow('Claude Prime')
        && q('#conv-header .who-name').textContent.indexOf('Claude Prime') !== -1, 4000, 'sidebar, list and header');
      const heads = qa('#messages .msg:not(.mine):not(.live) .msg-head strong');
      ok(heads.length > 0 && heads.every((s) => s.textContent === 'Claude Prime'), 'every message already on screen shows the new name');
      ok(q(`.agent[data-agent-id="${id}"] .avatar`).textContent.indexOf('★') !== -1, 'the new icon on the card');
    });
    await step('agents: a picture uploads at once (PNG, JPEG or WebP up to 512 KB), shows everywhere, and resets to the icon', async () => {
      const card = agentMain('Claude Prime');
      const id = card.closest('[data-agent-id]').dataset.agentId;
      key(card, 'F10', { shiftKey: true });                // the keyboard way in
      await until(() => !q('#agent-menu').hidden, 2000, 'menu from the keyboard');
      q('#agent-menu [data-act="edit-avatar"]').click();
      await until(() => q('#avatar-dialog').open, 2000, 'dialog');
      const uploads = async () => (await hook('log')).log.filter((e) => e.method === 'POST' && /\/avatar$/.test(e.path)).length;
      const before = await uploads();
      pickFile(new File([new Uint8Array(600 * 1024)], 'huge.png', { type: 'image/png' }));
      ok(q('#av-error').textContent === 'That image is 600 KB. The limit is 512 KB.', 'size guard: ' + q('#av-error').textContent);
      pickFile(new File([new Uint8Array(64)], 'anim.gif', { type: 'image/gif' }));
      ok(q('#av-error').textContent === 'Use a PNG, JPEG or WebP image.', 'type guard');
      ok(await uploads() === before, 'nothing was sent');
      pickFile(await pngFile('face.png'));
      await until(() => q('#av-image-note').textContent === 'Picture updated.', 4000, 'uploaded');
      ok(await uploads() === before + 1 && q('#av-error').textContent === '', 'one upload');
      const img = (sel) => q(sel + ' img.avatar-img');
      await until(() => img(`.agent[data-agent-id="${id}"] .avatar`) && img('#av-preview-face'), 3000, 'card and preview show the picture');
      const cardImg = img(`.agent[data-agent-id="${id}"] .avatar`);
      ok(/^\/api\/v1\/avatars\/[0-9a-f]{16}\.png$/.test(cardImg.getAttribute('src')), 'the server URL (content hash), never data: ' + cardImg.getAttribute('src'));
      await until(() => cardImg.complete && cardImg.naturalWidth > 0, 4000, 'the uploaded picture decodes');
      await until(() => qa('#messages .msg:not(.mine):not(.live) > .avatar').every((a) => img_in(a)), 3000, 'messages on screen too');
      ok(!q('#av-remove').hidden && q('#av-icons').classList.contains('is-muted'), 'a picture covers the icon');
      // Reset: icon instead of the picture, the old name and colors back.
      q('#av-remove').click();
      const name = q('#av-name');
      name.value = 'Claude';
      name.dispatchEvent(new Event('input', { bubbles: true }));
      q('#av-icons [data-icon="initials"]').click();
      q('#av-colors [data-color="auto"]').click();
      q('#av-save').click();
      await until(() => !q('#avatar-dialog').open && agentName(id) === 'Claude' && !img(`.agent[data-agent-id="${id}"] .avatar`), 4000, 'reset');
      await until(() => qa('#messages .msg:not(.mine):not(.live) .msg-head strong').every((s) => s.textContent === 'Claude'), 3000, 'messages reset');
      ok(!qa('img').some((i) => (i.getAttribute('src') || '').indexOf('data:') === 0), 'no data: images anywhere');
      await noCrossing('avatar edit');
    });
    await step('agents: a slow Save never closes or clears a later dialog; the keyboard reaches every field without Tab', async () => {
      await until(() => agentMain('Claude'), 3000, 'Claude card restored');
      const claude = agentMain('Claude');
      const cid = claude.closest('[data-agent-id]').dataset.agentId;
      const openFor = async (main) => {
        main.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 160, clientY: 300 }));
        await until(() => !q('#agent-menu').hidden, 2000, 'menu');
        q('#agent-menu [data-act="edit-avatar"]').click();
        await until(() => q('#avatar-dialog').open, 2000, 'dialog');
      };
      const typeName = (v) => { const n = q('#av-name'); n.value = v; n.dispatchEvent(new Event('input', { bubbles: true })); };
      // Save Claude while its PATCH is slow, close, then start editing Echo before Claude's save lands.
      await hook(`stall?path=${encodeURIComponent('/api/v1/admin/principals/' + cid)}&ms=1500&count=1`);
      await openFor(claude);
      typeName('Claude Slow');
      q('#av-save').click();
      q('#avatar-dialog').close();
      await openFor(agentMain('Echo'));
      typeName('Echo draft');
      await until(() => agentName(cid) === 'Claude Slow', 5000, "Claude's late save lands");
      await wait(150);
      ok(q('#avatar-dialog').open && q('#av-name').value === 'Echo draft' && q('#av-preview-handle').textContent === '@echo',
        "the late save left Echo's dialog and draft alone");
      ok(q('#av-error').textContent === '' && !q('#av-save').disabled, 'no error, Save still available');
      q('#avatar-dialog [data-close]').click();
      // Keyboard: Name -> Icon -> Color -> picture -> Cancel -> Save with Down; Left and Right inside groups.
      await openFor(agentMain('Claude Slow'));
      typeName('Claude');
      q('#av-name').focus();
      key(q('#av-name'), 'ArrowDown');
      ok(document.activeElement.closest('#av-icons') && document.activeElement.getAttribute('aria-checked') === 'true', 'Down: the icon group');
      key(document.activeElement, 'ArrowRight');
      ok(document.activeElement.closest('#av-icons') && document.activeElement.dataset.icon !== 'initials'
        && document.activeElement.getAttribute('aria-checked') === 'true', 'Right: the next icon, chosen');
      key(document.activeElement, 'ArrowLeft');
      key(document.activeElement, 'ArrowDown');
      ok(document.activeElement.closest('#av-colors'), 'Down: the color group');
      key(document.activeElement, 'ArrowDown');
      ok(document.activeElement === q('#av-upload'), 'Down: Upload image');
      key(document.activeElement, 'ArrowDown');
      ok(document.activeElement === q('#avatar-dialog [data-close]'), 'Down: Cancel');
      key(document.activeElement, 'ArrowRight');
      ok(document.activeElement === q('#av-save'), 'Right: Save');
      key(document.activeElement, 'ArrowUp');
      key(document.activeElement, 'ArrowUp');
      key(document.activeElement, 'ArrowUp');
      key(document.activeElement, 'ArrowUp');
      ok(document.activeElement.closest('#av-icons'), 'Up walks back');
      q('#av-save').click();
      await until(() => !q('#avatar-dialog').open && agentName(cid) === 'Claude', 4000, 'Claude again');
      // A color outside the palette is a checked, focusable "Custom" swatch, kept on Save.
      await fetch('/api/v1/admin/principals/' + cid, { method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ avatar: { color: '#123456' } }) });
      await until(() => q(`.agent[data-agent-id="${cid}"] .avatar`) && getComputedStyle(q(`.agent[data-agent-id="${cid}"] .avatar`)).backgroundColor === 'rgb(18, 52, 86)', 4000, 'custom color applied');
      await openFor(agentMain('Claude'));
      const custom = q('#av-colors [data-color="custom"]');
      ok(custom && custom.getAttribute('aria-checked') === 'true' && custom.tabIndex === 0
        && custom.getAttribute('aria-label') === 'Custom color #123456', 'a checked Custom swatch');
      ok(qa('#av-colors [tabindex="0"]').length === 1 && qa('#av-icons [tabindex="0"]').length === 1, 'one keyboard stop per group');
      q('#av-name').focus();
      key(q('#av-name'), 'ArrowDown');
      key(document.activeElement, 'ArrowDown');
      ok(document.activeElement === custom, 'the keyboard lands on it');
      q('#av-colors [data-color="auto"]').click();
      q('#av-save').click();
      await until(() => !q('#avatar-dialog').open, 3000, 'reset');
    });
  }
  function img_in(a) { return !!a.querySelector('img.avatar-img'); }

  async function stage5cMobile() {
    await step('mobile: the agent drawer opens Edit name & avatar with 44 px swatches', async () => {
      if (q('.chats').dataset.view === 'thread') q('.conv-back').click();
      q('[data-tab="agents"]').click();
      const card = await until(() => agentMain('Claude'), 3000, 'Claude card');
      const id = card.closest('[data-agent-id]').dataset.agentId;
      if (card.getAttribute('aria-expanded') !== 'true') card.click();
      const edit = await until(() => q(`.agent[data-agent-id="${id}"] [data-act="edit-avatar"]`), 3000, 'drawer button');
      ok(tall(edit), 'a 44 px button in the drawer');
      edit.click();
      await until(() => q('#avatar-dialog').open, 2000, 'dialog');
      qa('#av-icons .av-swatch, #av-colors .av-swatch').forEach((b) => ok(tall(b) && wide(b), 'swatch size'));
      const r = q('#avatar-dialog').getBoundingClientRect();
      ok(r.left >= 0 && r.right <= innerWidth + 0.5, 'the dialog fits the phone');
      q('#avatar-dialog [data-close]').click();
      await until(() => !q('#avatar-dialog').open, 2000, 'closed');
      q('[data-tab="chats"]').click();
    });
  }

  // ---------------------------------------------------------------------------
  // Stage 5D: per-agent model and effort from the agent's own catalog
  // ---------------------------------------------------------------------------
  const CATALOG = { hot_switch: true, source: 'qa-connector', updated_at: 1, models: [
    { id: 'model-a', label: 'Model A', efforts: ['low', 'medium', 'high'], default_effort: 'medium', description: 'Balanced' },
    { id: 'model-b', label: 'Model B', efforts: [], default_effort: null, description: null },
    { id: 'model-c', label: 'Model C', efforts: ['fast', 'deep'], default_effort: null, description: 'Two speeds' }] };
  const stubModel = (handle, catalog) => hook(`model?handle=${handle}&catalog=` + encodeURIComponent(catalog ? JSON.stringify(catalog) : 'none'));
  const modelStatus = (handle, status, error) => hook(`model-status?handle=${handle}&status=${status}` + (error ? '&error=' + encodeURIComponent(error) : ''));
  const agentIdOf = (name) => agentMain(name).closest('[data-agent-id]').dataset.agentId;
  const ctl = (id) => q(`.model-ctl[data-agent-id="${id}"]`);
  const badge = (id) => q('.model-state', ctl(id));
  async function openDrawer(name) {
    q('[data-tab="agents"]') && !q('#pane-agents').offsetParent && q('[data-tab="agents"]').click();
    const id = agentIdOf(name);
    if (agentMain(name).getAttribute('aria-expanded') !== 'true') agentMain(name).click();
    await until(() => ctl(id), 3000, name + ' drawer');
    return id;
  }
  const pick = (sel, value) => { sel.value = value; sel.dispatchEvent(new Event('change', { bubbles: true })); };
  async function stage5dDesktop() {
    await step('agents: model and effort come only from the reported catalog; effort follows the model', async () => {
      await stubModel('claude', CATALOG);
      const id = await openDrawer('Claude');
      const models = await until(() => q('select[data-focus^="model-"]', ctl(id)), 3000, 'model select');
      ok(Array.from(models.options).map((o) => o.textContent).join('|') === 'Model A|Model B|Model C', 'exactly the catalog, no invented models');
      const effort = () => q('select[data-focus^="effort-"]', ctl(id));
      ok(models.value === 'model-a' && effort().value === 'medium', 'first model, its default effort');
      ok(q('.model-ctl-desc', ctl(id)).textContent === 'Balanced', 'the model description');
      ok(!q('[data-act="model-apply"]', ctl(id)), 'idle Apply is absent at rest');
      pick(models, 'model-c');
      await until(() => effort() && Array.from(effort().options).map((o) => o.value).join() === 'fast,deep', 2000, 'Model C efforts');
      ok(effort().value === 'fast', 'no default: the first effort');
      pick(q('select[data-focus^="model-"]', ctl(id)), 'model-b');
      await until(() => !effort() && q('.model-ctl-noeffort', ctl(id)), 2000, 'no efforts');
      ok(q('.model-ctl-noeffort', ctl(id)).textContent === 'No effort options for this model', 'explicit note');
      pick(q('select[data-focus^="model-"]', ctl(id)), 'model-a');
      await until(() => effort() && effort().value === 'medium', 2000, 'back to Model A');
      pick(effort(), 'high');
      await until(() => effort().value === 'high', 2000, 'effort picked');
      ok(q('[data-act="model-apply"]', ctl(id)).classList.contains('primary') && !q('[data-act="model-apply"]', ctl(id)).disabled,
        'changed choice turns Apply primary and enables it');
      ok(!badge(id) && !q('[data-act="model-cancel"]', ctl(id)), 'no request yet: no badge, no Cancel');
    });
    await step('agents: Apply queues for the turn end; status, Cancel and the row dot follow the connector', async () => {
      const id = agentIdOf('Claude');
      const row = () => q(`.agent[data-agent-id="${id}"] .model-pending`);
      q('[data-act="model-apply"]', ctl(id)).click();
      await until(() => badge(id) && badge(id).dataset.status === 'queued', 3000, 'queued');
      const cfg = (await board()).agents.find((x) => String(x.id) === String(id)).model_config;
      ok(cfg && cfg.desired_model === 'model-a' && cfg.desired_effort === 'high' && cfg.apply_when === 'turn_end'
        && /^mc_[0-9a-f]{16}$/.test(cfg.request_id), 'the server stored the request ' + JSON.stringify(cfg));
      ok(badge(id).textContent === 'Queued: Model A (high)' && row(), 'Queued, with the row dot');
      await modelStatus('claude', 'pending_turn_end');
      await until(() => badge(id).dataset.status === 'pending_turn_end', 3000, 'pending');
      ok(badge(id).textContent === 'Pending after current turn: Model A (high)' && q('[data-act="model-cancel"]', ctl(id)), 'pending, cancellable');
      q('[data-act="model-cancel"]', ctl(id)).click();
      await until(() => badge(id).dataset.status === 'cancelled' && !row(), 3000, 'cancelled');
      ok(!q('[data-act="model-cancel"]', ctl(id)), 'nothing left to cancel');
      ok(!q('[data-act="model-apply"]', ctl(id)), 'cancelled hides Apply at rest');
      pick(q('select[data-focus^="effort-"]', ctl(id)), 'high');
      await until(() => q('[data-act="model-apply"]', ctl(id)) && !q('[data-act="model-apply"]', ctl(id)).disabled, 2000, 'Apply re-enabled');
      q('[data-act="model-apply"]', ctl(id)).click();
      await until(() => badge(id).dataset.status === 'queued', 3000, 'queued again');
      await modelStatus('claude', 'applying');
      await until(() => badge(id).dataset.status === 'applying', 3000, 'applying');
      ok(badge(id).textContent.indexOf('Applying…') === 0 && row() && !q('[data-act="model-cancel"]', ctl(id)), 'applying: dot, no Cancel');
      await modelStatus('claude', 'applied');
      await until(() => badge(id).dataset.status === 'applied' && !row(), 3000, 'applied');
      ok(badge(id).textContent === 'Confirmed' && /^Model A \((low|medium|high)\)$/.test(badge(id).dataset.tip || '')
        && badge(id).classList.contains('ok'), 'confirmed: ' + badge(id).textContent + ' / ' + (badge(id).dataset.tip || ''));
      // Acks only move forward: pick another choice to trigger the failure case.
      pick(q('select[data-focus^="model-"]', ctl(id)), 'model-c');
      await until(() => q('[data-act="model-apply"]', ctl(id)) && !q('[data-act="model-apply"]', ctl(id)).disabled, 2000, 'Apply enabled for model-c');
      q('[data-act="model-apply"]', ctl(id)).click();
      await until(() => badge(id).dataset.status === 'queued', 3000, 'queued for the failure case');
      await modelStatus('claude', 'applying');
      await until(() => badge(id).dataset.status === 'applying', 3000, 'applying again');
      await modelStatus('claude', 'failed', 'model not available on this plan');
      await until(() => q('.model-ctl-error', ctl(id)), 3000, 'failed');
      ok(q('.model-ctl-error', ctl(id)).textContent === 'model not available on this plan' && badge(id).classList.contains('bad'), 'clear inline error');
    });
    await step('agents: honest read-only states (hot-switch unsupported, no catalog, offline) and Refresh catalog', async () => {
      await stubModel('gem', Object.assign({}, CATALOG, { hot_switch: false }));
      await stubModel('iris', null);
      await stubModel('dario', null);
      await stubModel('codex', CATALOG);
      const noteIs = (id, text) => until(() => q('.model-ctl-note', ctl(id)) && q('.model-ctl-note', ctl(id)).textContent === text, 3000, text);
      const gem = await openDrawer('Gem');
      await noteIs(gem, 'Hot-switch unsupported by connector');
      ok(qa('select', ctl(gem)).every((x) => x.disabled) && !q('[data-act="model-apply"]', ctl(gem)), 'Gem: read only');
      const iris = await openDrawer('Iris');
      await noteIs(iris, 'Catalog not reported');
      ok(!q('select', ctl(iris)), 'Iris: no catalog, no choices');
      const codex = await openDrawer('Codex');
      await noteIs(codex, 'Agent is offline');
      ok(!q('[data-act="model-apply"]', ctl(codex))
        && q('[data-act="model-refresh"]', ctl(codex)).disabled, 'Codex: offline, read only');
      ok(q('[data-act="model-refresh"]', ctl(iris)).disabled, 'Iris is detached (not online): nothing to ask');
      const dario = await openDrawer('Dario');
      await noteIs(dario, 'Catalog not reported');
      const refresh = q('[data-act="model-refresh"]', ctl(dario));
      ok(!refresh.disabled, 'an online agent can be asked for its catalog');
      refresh.click();
      await until(() => q('.model-ctl-msg', ctl(dario)), 3000, 'refresh requested');
      ok(/^Refresh requested/.test(q('.model-ctl-msg', ctl(dario)).textContent), 'refresh note');
      ok((await hook('log')).log.some((e) => e.method === 'POST' && e.path.endsWith('/model-catalog/refresh') && e.status < 300), 'POST refresh accepted');
    });
    await step('agents: a live update keeps the unsaved choice and the focused control', async () => {
      const id = agentIdOf('Claude');
      const models = q('select[data-focus^="model-"]', ctl(id));
      pick(models, 'model-c');
      await until(() => q('select[data-focus^="model-"]', ctl(id)).value === 'model-c', 2000, 'draft');
      const before = q('select[data-focus^="model-"]', ctl(id));
      const trigger = before.parentElement.querySelector('.select-trigger');
      ok(trigger.offsetHeight === 32, 'compact model control');
      trigger.focus();
      key(trigger, 'ArrowDown');
      const menu = q('.select-menu');
      ok(menu && menu.parentElement === document.body, 'drawer listbox portal');
      key(menu, 'Home');
      await stubModel('claude', Object.assign({}, CATALOG, { models: CATALOG.models.map(m => ({ ...m, description: 'Updated description' })) }));   // a real principal event, then a board refresh
      await wait(900);
      const now = q('select[data-focus^="model-"]', ctl(id));
      ok(now.value === 'model-c', 'the unsaved choice survives the refresh');
      // Task #246: the row is reconciled in place, so the select may be the same node; either way the menu stays open.
      ok(document.activeElement === menu && q('.select-menu') === menu, 'open across refresh');
      ok(document.getElementById(menu.getAttribute('aria-activedescendant')).textContent === 'Model A', 'active row survives');
      key(menu, 'Escape');
      ok(document.activeElement === now.parentElement.querySelector('.select-trigger'), 'and keeps trigger focus');
      await noCrossing('model controls');
    });
  }

  async function stage5dMobile() {
    await step('mobile: model controls stack on the phone with 44 px targets', async () => {
      await stubModel('claude', CATALOG);
      if (q('.chats') && q('.chats').dataset.view === 'thread') q('.conv-back').click();
      q('[data-tab="agents"]').click();
      const id = agentIdOf('Claude');
      if (agentMain('Claude').getAttribute('aria-expanded') !== 'true') agentMain('Claude').click();
      await until(() => ctl(id) && q('select', ctl(id)), 3000, 'drawer');
      const sels = qa('.select-trigger', ctl(id));
      ok(sels.length === 2 && sels.every((x) => tall(x)), 'two 44 px selects');
      ok(Math.abs(sels[0].getBoundingClientRect().left - sels[1].getBoundingClientRect().left) < 2, 'stacked, one column');
      qa('.model-ctl-actions button', ctl(id)).forEach((b) => ok(tall(b), 'button ' + b.textContent));
      ok(tall(q('[data-act="model-refresh"]', ctl(id))), 'Refresh icon button is 44px on mobile');
      q('[data-tab="chats"]').click();
    });
  }

  async function stage5aMobile() {
    await step('mobile: back to the list and into another chat, then back: the same message at the same offset', async () => {
      q('[data-tab="chats"]').click();
      if (q('.chats').dataset.view === 'thread') q('.conv-back').click();
      q('.conv-main', await until(() => convRow('Kimi'), 3000, 'Kimi')).click();
      await until(() => q('.chats').dataset.view === 'thread' && plain().length >= 20, 4000, 'Kimi thread');
      const box = q('#messages');
      const target = plain()[10];
      box.scrollTop += target.getBoundingClientRect().top - box.getBoundingClientRect().top - 21;
      await wait(150);
      const anchor = plain().find((n) => n.getBoundingClientRect().bottom > box.getBoundingClientRect().top + 1);
      const id = anchor.dataset.msgId;
      const off = anchor.getBoundingClientRect().top - box.getBoundingClientRect().top;
      q('.conv-back').click();                          // the thread is hidden from here on
      await until(() => q('.chats').dataset.view === 'list', 2000, 'list');
      q('.conv-main', convRow('Claude')).click();
      await until(() => q('.chats').dataset.view === 'thread' && q('#conv-header .who-name').textContent.indexOf('Claude') !== -1, 4000, 'Claude');
      q('.conv-back').click();
      await until(() => q('.chats').dataset.view === 'list', 2000, 'list again');
      q('.conv-main', convRow('Kimi')).click();
      await until(() => q('.chats').dataset.view === 'thread' && q(`#messages .msg[data-msg-id="${id}"]`), 3000, 'Kimi again');
      const now = q(`#messages .msg[data-msg-id="${id}"]`).getBoundingClientRect().top - box.getBoundingClientRect().top;
      ok(Math.abs(now - off) <= 2, `same message, same offset on the phone: ${Math.round(now)} vs ${Math.round(off)}`);
      box.scrollTop = box.scrollHeight;
      q('.conv-back').click();
    });
    await step('mobile: avatars move into the bubble head, bubbles take the row; the search icon never collapses', async () => {
      q('[data-tab="chats"]').click();
      if (q('.chats').dataset.view === 'thread') q('.conv-back').click();
      q('.conv-main', await until(() => convRow('Codex'), 3000, 'Codex')).click();
      await until(() => q('.chats').dataset.view === 'thread' && q('#messages .msg:not(.mine) > .avatar')
        && q('#conv-header .who-name').textContent.indexOf('Codex') !== -1, 4000, 'thread');
      const m = q('#messages .msg:not(.mine):not(.live)');
      const av = q(':scope > .avatar', m);
      const bubble = q(':scope > .bubble', m);
      ok(getComputedStyle(av).position === 'absolute' && av.getBoundingClientRect().width <= 20.5, 'a 20 px avatar in the head');
      ok(Math.abs(bubble.getBoundingClientRect().left - m.getBoundingClientRect().left) <= 1, 'no avatar gutter');
      const a = av.getBoundingClientRect(); const b = bubble.getBoundingClientRect();
      ok(a.left > b.left && a.top > b.top && a.bottom < b.bottom, 'the avatar sits inside the bubble');
      const name = q('.msg-head strong', m).getBoundingClientRect();
      ok(name.left >= a.right, 'the name follows the avatar');
      const opt = q('#messages .md-q-opt');
      if (opt) ok(getComputedStyle(opt).borderTopLeftRadius === '14px', 'question options keep a fixed radius on phones');
      q('.conv-back').click();
      const icon = q('#qs-open svg').getBoundingClientRect();
      ok(icon.width >= 15.5 && icon.height >= 15.5, `search icon ${Math.round(icon.width)}x${Math.round(icon.height)}`);
      await noCrossing('mobile messages');
    });
  }

  // ---------------------------------------------------------------------------
  // Stage 5E: reaction pills, quick actions, the message menu, live and cached reactions
  // ---------------------------------------------------------------------------
  const UP = '👍', PARTY = '🎉';
  const msgByText = (text) => plain().find((m) => q('.msg-body', m) && q('.msg-body', m).textContent.indexOf(text) !== -1);
  const pillOf = (m, e) => m && q(`.rx-pill[data-emoji="${e}"]`, m);
  const rxPath = (id, e) => `/api/v1/messages/${id}/reactions/${encodeURIComponent(e)}`;
  const rxHook = (handle, id, e, remove) => hook(`react?handle=${handle}&message=${id}&emoji=${encodeURIComponent(e)}${remove ? '&remove=1' : ''}`);
  const kimiConv = () => convId('Kimi');
  async function serverReactions(id) {
    const r = await api('GET', `/api/v1/conversations/${kimiConv()}/messages?after=${id - 1}&limit=1`);
    const m = (r.data.messages || []).find((x) => x.id === id);
    return m ? m.reactions : null;
  }
  const mineOn = (list, e) => (list || []).some((r) => r.emoji === e && r.by_name === 'Owner');
  async function openKimiTail() {
    q('[data-tab="chats"]').click();
    if (q('.chats') && q('.chats').dataset.view === 'thread' && !mqWideNow()) q('.conv-back').click();
    q('.conv-main', await until(() => convRow('Kimi'), 3000, 'Kimi')).click();
    await until(() => msgByText('Cross-check: the CSP checklist') && msgByText('Run 17 reproduces'), 6000, 'Kimi tail');
  }
  const mqWideNow = () => matchMedia('(min-width: 1200px)').matches;

  async function stage5eDesktop() {
    await step('reactions: only existing pills render, the shared one pressed, names in the tooltip', async () => {
      await openKimiTail();
      const refs = msgByText('Run 17 reproduces');
      const reply = msgByText('Re the sweep: use 3e-4');
      const up = pillOf(refs, UP);
      ok(up && up.getAttribute('aria-pressed') === 'true' && up.textContent === UP + '2', 'shared thumbs up: ' + (up && up.textContent));
      ok(up.dataset.tip === UP + ' You, Kimi', 'tooltip ' + up.dataset.tip);
      ok(up.getAttribute('aria-label').indexOf('Press to remove yours') !== -1, 'label says what a press does');
      const party = pillOf(reply, PARTY);
      ok(reply.classList.contains('mine') && party && party.getAttribute('aria-pressed') === 'false' && party.dataset.tip === PARTY + ' Kimi',
        'a reaction on an owner bubble');
      const rr = q('.rx-row', reply).getBoundingClientRect(), pr = party.getBoundingClientRect();
      ok(Math.abs(rr.right - pr.right) < 1 && pr.left > rr.left + 4, 'owner bubbles keep pills on their (right) side');
      const rows = qa('#messages .rx-row');
      ok(rows.length === 2, 'no empty reaction bars: ' + rows.length + ' rows');
      ok(rows.every((r) => r.children.length > 0), 'rows always hold pills');
      ok(!qa('#messages .msg:not(.live)').some((m) => !q('.rx-pill', m) && q('.rx-row', m)), 'no row without pills');
      const a = getComputedStyle(up), b = getComputedStyle(party);
      ok(a.borderTopColor !== b.borderTopColor && a.color !== b.color, 'pressed pill is visibly marked');
      for (const pill of [up, party]) {
        const r = pill.getBoundingClientRect(), bub = pill.closest('.bubble').getBoundingClientRect();
        ok(r.height >= 24 && r.left >= bub.left && r.right <= bub.right + 0.5, 'pill fits its bubble');
      }
      await noCrossing('reaction pills');
    });
    await step('reactions: hover actions show on focus; quick thumbs up toggles at once and the server agrees', async () => {
      const id = Number(msgByText('Cross-check: the CSP checklist').dataset.msgId);
      await hook(`stall?path=${encodeURIComponent(rxPath(id, UP))}&ms=900&count=1`);
      const cross = msgByText('Cross-check: the CSP checklist');
      const tools = q('.msg-tools', cross);
      ok(tools && getComputedStyle(tools).pointerEvents === 'none', 'quiet until hover or focus');
      ok(!q('.rx-row', cross), 'no reactions yet');
      const quick = q('.rx-quick', tools);
      quick.focus();
      ok(getComputedStyle(tools).pointerEvents === 'auto', 'focus shows the actions');
      ok(quick.getAttribute('aria-label') === 'React with ' + UP && quick.getAttribute('aria-pressed') === 'false', 'quick label');
      quick.click();
      const pill = pillOf(cross, UP);           // optimistic: drawn before the PUT answers
      ok(pill && pill.textContent === UP + '1' && pill.getAttribute('aria-pressed') === 'true', 'optimistic pill');
      const q2 = q('.rx-quick', cross);
      ok(q2.getAttribute('aria-pressed') === 'true' && q2.getAttribute('aria-label') === 'Remove your ' + UP, 'quick state follows');
      ok(document.activeElement === q2, 'focus stays on the quick action');
      ok(!mineOn(await serverReactions(id), UP), 'the PUT is still stalled');
      await untilAsync(async () => mineOn(await serverReactions(id), UP), 4000, 'server has the reaction');
      await until(() => !q('#msg-menu') || q('#msg-menu').hidden, 1000);
      pillOf(msgByText('Cross-check: the CSP checklist'), UP).click();
      ok(!q('.rx-row', msgByText('Cross-check: the CSP checklist')), 'removing the last reaction removes the row at once');
      await untilAsync(async () => { const l = await serverReactions(id); return l && !mineOn(l, UP); }, 4000, 'server removed it');
      const puts = (await requests(rxPath(id, UP), 'PUT')).length, dels = (await requests(rxPath(id, UP), 'DELETE')).length;
      ok(puts === 1 && dels === 1, `one PUT and one DELETE (${puts}, ${dels})`);
    });
    await step('reactions: a refused toggle reverts and says why', async () => {
      const id = Number(msgByText('Cross-check: the CSP checklist').dataset.msgId);
      await hook(`fail?path=${encodeURIComponent(rxPath(id, UP))}&status=503&count=1`);
      q('.rx-quick', msgByText('Cross-check: the CSP checklist')).click();
      await until(() => toastSays('Reaction not saved', 'is-bad'), 4000, 'error toast');
      ok(!q('.rx-row', msgByText('Cross-check: the CSP checklist')), 'reverted to the server list');
      ok(q('.rx-quick', msgByText('Cross-check: the CSP checklist')).getAttribute('aria-pressed') === 'false', 'quick reverted');
      qa('#toasts .toast').forEach((t) => t.remove());
    });
    await step('reactions: right-click and Shift+F10 open the message menu; Escape returns focus', async () => {
      const cross = msgByText('Cross-check: the CSP checklist');
      const bub = q('.bubble', cross).getBoundingClientRect();
      const ctx = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: bub.left + 30, clientY: bub.top + 30 });
      q('.msg-body', cross).dispatchEvent(ctx);
      ok(ctx.defaultPrevented && !q('#msg-menu').hidden, 'menu opened');
      const items = qa('#msg-menu [role="menuitem"]');
      ok(items.map((i) => i.dataset.act).join() === 'react,reply,favorite,pin,copy-id', 'items ' + items.map((i) => i.dataset.act).join());
      ok(q('#msg-menu .ctx-id').textContent === '#' + cross.dataset.msgId, 'Task #17: the ID trails Copy ID');
      ok(items[0].textContent.indexOf('React with ' + UP) !== -1 && document.activeElement === items[0], 'first item focused');
      ok(q('.msg-more', cross).getAttribute('aria-expanded') === 'true', 'the actions button reports the open menu');
      key(items[0], 'ArrowDown');
      ok(document.activeElement === items[1], 'arrows move');
      key(items[1], 'Escape');
      ok(q('#msg-menu').hidden && document.activeElement === q('.msg-more', cross), 'Escape closes and focuses Message actions');
      ok(q('.msg-more', cross).getAttribute('aria-expanded') === 'false', 'collapsed again');
      key(q('.rx-quick', cross), 'F10', { shiftKey: true });
      ok(!q('#msg-menu').hidden, 'Shift+F10 opens it from the keyboard');
      q('#msg-menu [data-act="react"]').click();
      ok(q('#msg-menu').hidden && pillOf(msgByText('Cross-check: the CSP checklist'), UP), 'menu item reacts');
      const id = Number(cross.dataset.msgId);
      await untilAsync(async () => mineOn(await serverReactions(id), UP), 4000, 'menu reaction saved');
      q('.msg-more', msgByText('Cross-check: the CSP checklist')).click();
      ok(q('#msg-menu [data-act="react"]').textContent.indexOf('Remove your ' + UP) !== -1, 'the menu offers removal now');
      q('#msg-menu [data-act="react"]').click();
      await untilAsync(async () => { const l = await serverReactions(id); return l && !mineOn(l, UP); }, 4000, 'menu removal saved');
      // Task #172: a single-message selection opens #msg-menu in selection mode (Copy + Comment...),
      // while a multi-message selection keeps the browser's native menu.
      const crossMsg = msgByText('Cross-check: the CSP checklist');
      const body = q('.msg-body', crossMsg);
      getSelection().selectAllChildren(body);
      const selEv = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: bub.left + 30, clientY: bub.top + 30 });
      body.dispatchEvent(selEv);
      ok(selEv.defaultPrevented && !q('#msg-menu').hidden
        && !!q('#msg-menu [data-act="copy-selection"]')
        && !!q('#msg-menu [data-act="comment-selection"]'), 'single-message selection opens selection menu');
      key(q('#msg-menu [data-act="copy-selection"]'), 'Escape');
      ok(q('#msg-menu').hidden, 'Escape closes selection menu');
      let prevEl = crossMsg.previousElementSibling;
      while (prevEl && !q('.msg-body', prevEl)) prevEl = prevEl.previousElementSibling;
      const prevBody = prevEl && q('.msg-body', prevEl);
      ok(!!prevBody, 'found prior message for multi-message selection check');
      const mr = document.createRange();
      mr.setStartBefore(prevBody.firstChild);
      mr.setEndAfter(body.lastChild);
      getSelection().removeAllRanges();
      getSelection().addRange(mr);
      const native = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: bub.left + 30, clientY: bub.top + 30 });
      body.dispatchEvent(native);
      ok(!native.defaultPrevented && q('#msg-menu').hidden, 'multi-message selection keeps the native menu');
      getSelection().removeAllRanges();
    });
    await step('reactions: an SSE reaction from Kimi updates the open chat through one single-message read', async () => {
      const cross = msgByText('Cross-check: the CSP checklist');
      const id = Number(cross.dataset.msgId);
      const path = `/api/v1/conversations/${kimiConv()}/messages`;
      await wait(400);                          // re-reads after our own toggles have landed
      const before = (await requests(path)).length;
      await rxHook('kimi', id, PARTY);
      await until(() => pillOf(msgByText('Cross-check: the CSP checklist'), PARTY), 4000, 'live pill');
      const pill = pillOf(msgByText('Cross-check: the CSP checklist'), PARTY);
      ok(pill.getAttribute('aria-pressed') === 'false' && pill.dataset.tip === PARTY + ' Kimi', 'live pill is Kimi\'s');
      const reads = (await requests(path)).slice(before).map((e) => e.query);
      const probe = `after=${id - 1}&limit=1`;
      ok(reads.length >= 1 && reads.every((x) => x === probe), 'only single-message re-reads, no window reload: ' + reads.join(' | '));
      await rxHook('kimi', id, PARTY, true);
      const left = () => { const r = q('.rx-row', msgByText('Cross-check: the CSP checklist')); return r ? r.textContent : 'none'; };
      try { await until(() => left() === 'none', 6000, 'live removal'); } catch (e) {
        throw new Error(`live removal: pills left "${left()}", server ${JSON.stringify(await serverReactions(id))}`);
      }
    });
    await step('reactions: a reaction made while the chat was away paints from the cache on return', async () => {
      const id = Number(msgByText('Cross-check: the CSP checklist').dataset.msgId);
      const path = `/api/v1/conversations/${kimiConv()}/messages`;
      await openConvByTitle('Claude');
      const before = (await requests(path)).length;
      await rxHook('kimi', id, PARTY);
      await untilAsync(async () => (await requests(path)).slice(before).some((e) => e.query === `after=${id - 1}&limit=1` && e.end),
        4000, 'the cached entry was re-read');
      await hook(`stall?path=${encodeURIComponent(path)}&ms=1500&count=1`);
      const t0 = Date.now();
      q('.conv-main', convRow('Kimi')).click();
      const warm = await until(() => msgByText('Cross-check: the CSP checklist'), 1000, 'warm paint');
      ok(Date.now() - t0 < 1400, 'painted from the cache while the read is stalled');
      ok(pillOf(warm, PARTY) && pillOf(warm, PARTY).textContent === PARTY + '1', 'the warm paint already shows it');
      ok(pillOf(msgByText('Run 17 reproduces'), UP).getAttribute('aria-pressed') === 'true', 'and keeps the shared pill');
      await wait(1700);
      ok(pillOf(msgByText('Cross-check: the CSP checklist'), PARTY), 'unchanged by the revalidation');
      await rxHook('kimi', id, PARTY, true);
      // Same budget and diagnostics as the live-removal wait above (a busy machine can take over 4 s).
      const leftover = () => { const r = q('.rx-row', msgByText('Cross-check: the CSP checklist')); return r ? r.textContent : 'none'; };
      try { await until(() => leftover() === 'none', 6000, 'cleanup'); } catch (e) {
        throw new Error(`cleanup: pills left "${leftover()}", server ${JSON.stringify(await serverReactions(id))}`);
      }
    });
    await step('reactions: a read-only agent DM shows pills without reacting; its menu only copies the ID', async () => {
      let row = null;
      await ensureConvTab('dm');
      const t = await until(() => q('.conv-group-toggle', group('team')), 3000, 'team section');
      if (t.getAttribute('aria-expanded') === 'false') { t.click(); await wait(50); }
      for (let i = 0; i < 6; i++) {               // back to the first page: earlier steps may have paged on
        const prev = qa('.pager-btn', group('team'))[0];
        if (!prev || prev.disabled) break;
        prev.click();
        await wait(50);
      }
      row = await teamRow('Dario and Echo');
      q('.conv-main', row).click();
      const m = await until(() => plain().find((x) => q('.rx-pill', x)), 4000, 'pill in the agent DM');
      const pill = q('.rx-pill', m);
      ok(pill.getAttribute('aria-disabled') === 'true' && pill.dataset.tip === UP + ' Dario', 'read-only pill ' + pill.dataset.tip);
      ok(!q('#messages .rx-quick'), 'no quick reaction anywhere');
      ok(qa('.msg-tool', m).map((b) => b.dataset.act).join() === 'more', 'only Message actions (Task #17: the ID)');
      const ctx = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 10, clientY: 10 });
      q('.bubble', m).dispatchEvent(ctx);
      ok(ctx.defaultPrevented && !q('#msg-menu').hidden, 'the message menu opens');
      ok(qa('#msg-menu [role="menuitem"]').map((i) => i.dataset.act).join() === 'favorite,copy-id', 'read-only message actions');
      ok(q('#msg-menu .ctx-id').textContent === '#' + m.dataset.msgId, 'the ID ' + q('#msg-menu .ctx-id').textContent);
      key(q('#msg-menu [role="menuitem"]'), 'Escape');
      ok(q('#msg-menu').hidden, 'Escape closes it');
      pill.click();
      await wait(300);
      ok(!(await requests(rxPath(Number(m.dataset.msgId), UP))).length, 'a click sends nothing');
      await openConvByTitle('Dario');
    });
  }

  // ---------------------------------------------------------------------------
  // Task #21: who did the work (timeline avatars, Posted by) and who is on a task now (card)
  // ---------------------------------------------------------------------------
  async function openRouteAudit() {
    q('[data-tab="projects"]').click();
    await until(() => qa('.proj-card').length >= 2, 4000, 'project cards');
    qa('.proj-card').find((x) => x.textContent.includes('Route audit')).click();
    await until(() => qa('.task').length >= 6, 4000, 'Route audit tasks');
    const all = qa('.proj-toolbar .filter').find((x) => x.textContent.startsWith('All'));
    if (all && all.getAttribute('aria-pressed') !== 'true') all.click();
  }
  const taskRow = (title) => qa('.task').find((t) => q('.task-title', t) && q('.task-title', t).textContent === title);
  async function task21Checks(phone) {
    await openRouteAudit();
    const csp = await until(() => taskRow('CSP style-src-attr'), 4000, 'CSP task');
    const who = q('.task-now .task-now-who .avatar', csp);
    ok(who && who.getAttribute('aria-label') === 'Working now: Gem, Consul', 'card: the active worker leads the line (and its role, Task #27)');
    ok(q('.task-now-text', csp) && q('.task-now-label', csp).textContent === 'Current work', 'card: the current work follows');
    ok(!q('.task-now-who', taskRow('Segment-wise static path checks')), 'nobody on the finished task');
    const wr = who.getBoundingClientRect();
    ok(wr.height >= 18 && wr.height <= 24, 'a small avatar: ' + wr.height);
    // The timeline: two workers on the rail, named in the byline, posted by the owner on the right.
    q('[data-act="history"]', csp).scrollIntoView({ block: 'center' });
    q('[data-act="history"]', csp).click();
    await until(() => qa('#th-list .th-item').length >= 2, 4000, 'CSP timeline');
    // Earlier steps may have edited the task since: find the pair's line by its summary.
    const cur = qa('#th-list .th-item').find((li) => q('.th-summary', li).textContent === 'Pair review of the nonce rollout');
    ok(cur, 'the pair review line');
    ok(qa('.th-who .avatar', cur).length === 2 && q('.th-who', cur).classList.contains('is-many'), 'two worker avatars');
    ok(q('.th-workers', cur).textContent === 'Dario and Gem', 'byline: ' + q('.th-workers', cur).textContent);
    ok(q('.th-poster-name', cur).textContent === 'Owner' && q('.th-posted .avatar', cur), 'Posted by Owner');
    const by = q('.th-byline', cur).getBoundingClientRect(), posted = q('.th-posted', cur).getBoundingClientRect();
    ok(posted.right <= by.right + 1 && posted.right >= by.right - 2, 'Posted by sits at the right');
    const first = q('#th-list .th-item');
    ok(qa('.th-who .avatar', first).length === 1 && !q('.th-posted', first) && q('.th-workers', first).textContent === 'Owner',
      'the creator alone: one avatar, no Posted by');
    if (phone) {
      const d = q('#task-history-dialog').getBoundingClientRect();
      ok(qa('#task-history-dialog .th-byline *').every((el) => { const r = el.getBoundingClientRect(); return r.width === 0 || (r.left >= d.left - 1 && r.right <= d.right + 1); }),
        'byline fits the phone dialog');
    }
    await noCrossing('task timeline workers');
    q('#task-history-dialog [data-close]').click();
    await until(() => !q('#task-history-dialog').open, 2000, 'closed');
  }
  async function task21Desktop() {
    await step('task #21: card shows who is on it now; timeline shows workers and Posted by', async () => { await task21Checks(false); });
  }
  async function task46Checks(phone) {
    await openRouteAudit();
    const row = await until(() => taskRow('Port the legacy migration script'), 4000, 'Task #46 migration task');
    q('[data-act="history"]', row).scrollIntoView({ block: 'center' });
    q('[data-act="history"]', row).click();
    await until(() => qa('#th-list .th-item').length >= 2, 4000, 'Task #46 timeline');
    const item = qa('#th-list .th-item').find((li) => q('.th-summary', li).textContent === 'Pair @gem and Old helper on QA review');
    ok(item, 'Task #46 summary keeps clean textContent');
    const sumChips = qa('.th-summary .th-inline-person', item);
    ok(sumChips.length === 2, 'two inline chips in summary, got ' + sumChips.length);
    ok(!sumChips[0].classList.contains('is-retired') && q('.avatar img.avatar-img', sumChips[0]),
      'active @gem renders live image chip');
    const oldChip = sumChips[1], oldAv = q('.avatar', oldChip);
    ok(oldChip.classList.contains('is-retired') && oldAv.classList.contains('is-retired'), 'retired chip marked gray');
    ok(oldAv.getAttribute('data-retired') === 'true' && getComputedStyle(oldAv).filter.indexOf('grayscale') !== -1,
      'retired inline avatar has grayscale filter');
    ok(!q('.avatar-status', oldAv), 'retired inline avatar has no status dot');
    ok(oldAv.dataset.tip === 'Old helper (Retired)' && (oldAv.getAttribute('aria-label') || '').indexOf('Retired') !== -1,
      'retired inline avatar has accessible Retired label');
    const det = q('.th-detail', item);
    ok(det && det.textContent === 'Inspect server/lyra_server/projects.py, `Claude` in claude.md, boris/task46-history-avatars, 1d982a2e, and coordinate with Dario/Gem.',
      'detail preserves protected paths, inline code, branches, commits');
    const detChips = qa('.th-detail .th-inline-person', item);
    ok(detChips.length === 2 && detChips[0].textContent === 'Dario' && detChips[1].textContent === 'Gem',
      'detail matches Dario/Gem without corrupting paths or backticks, got ' + detChips.map((c) => c.textContent));
    if (phone) {
      const d = q('#task-history-dialog').getBoundingClientRect();
      ok(detChips.concat(sumChips).every((el) => { const r = el.getBoundingClientRect(); return r.width === 0 || (r.left >= d.left - 1 && r.right <= d.right + 1); }),
        'inline chips fit phone dialog');
    }
    await noCrossing('task #46 inline avatars');
    q('#task-history-dialog [data-close]').click();
    await until(() => !q('#task-history-dialog').open, 2000, 'Task #46 dialog closed');
  }
  async function task46Desktop() {
    await step('task #46: inline worker avatars render cleanly, keep code tokens intact, and gray retired agents', async () => { await task46Checks(false); });
  }
  // ---------------------------------------------------------------------------
  // Task #24: project avatars, edited like agent avatars, shown as rounded squares
  // ---------------------------------------------------------------------------
  const projCard = (name) => qa('.proj-card').find((x) => q('.proj-card-name', x) && q('.proj-card-name', x).textContent === name);
  const squared = (av) => !!av && av.classList.contains('is-square') && getComputedStyle(av).borderRadius === '28%';
  const projectRow = (name) => qa('.conv-row[data-kind="project"]', group('group'))
    .find((r) => q('.conv-title span', r).textContent === name);
  async function openProjectRows() {
    q('[data-tab="chats"]').click();
    if (q('.chats').dataset.view === 'thread' && q('.conv-back').offsetParent) q('.conv-back').click();
    await ensureConvTab('group');
    const g = await until(() => group('group'), 3000, 'group section');
    const t = q('.conv-group-toggle', g);
    if (t && t.getAttribute('aria-expanded') === 'false') { t.click(); await wait(50); }
    return until(() => projectRow('Route audit'), 3000, 'the Route audit row');
  }
  const PLUM = 'rgb(123, 44, 191)';
  async function task24Desktop() {
    await step('task #24: Edit project changes the avatar; rounded squares on the card, header, chat row and chat header', async () => {
      await openRouteAudit();
      const pid = Number(projCard('Route audit').dataset.projectId);
      const cardAv = () => q('.proj-card-top .avatar', projCard('Route audit'));
      const headAv = () => q('.proj-head-top > .avatar');
      ok(squared(cardAv()) && squared(headAv()), 'rounded squares before any choice');
      ok(cardAv().textContent === 'RA' && headAv().textContent === 'RA', 'the initials of Route audit');
      ok(cardAv().getAttribute('aria-hidden') === 'true', 'decorative beside the name');
      const auto = getComputedStyle(cardAv()).backgroundColor;
      ok(getComputedStyle(q('.proj-head .people .avatar')).borderRadius === '50%', 'people stay round');
      // Edit project: the avatar row; Down from Name reaches Change avatar, Up goes back.
      qa('.proj-head-top button').find((b) => b.textContent === 'Edit project').click();
      await until(() => q('#project-dialog').open && !q('#pf-avatar-row').hidden, 2000, 'Edit project');
      ok(squared(q('#pf-avatar-face .avatar')) && q('#pf-avatar').getAttribute('aria-label') === 'Change the avatar of Route audit',
        'the avatar row, its button named for the project');
      key(q('#pf-name'), 'ArrowDown');
      ok(document.activeElement === q('#pf-avatar'), 'Down: Change avatar');
      key(q('#pf-avatar'), 'ArrowUp');
      ok(document.activeElement === q('#pf-name'), 'Up: Name');
      key(q('#pf-name'), 'ArrowDown');
      q('#pf-avatar').click();
      await until(() => q('#avatar-dialog').open, 2000, 'the avatar editor');
      ok(q('#avatar-dialog-title').textContent === 'Project avatar' && q('#av-name-field').hidden, 'no name field for a project');
      ok(squared(q('#av-preview-face .avatar')) && q('#av-preview-name').textContent === 'Route audit', 'a square preview');
      ok(document.activeElement.closest('#av-icons') && getComputedStyle(q('#av-icons .av-swatch')).borderRadius !== '50%',
        'focus on the square icon swatches');
      key(document.activeElement, 'ArrowDown');
      ok(document.activeElement.closest('#av-colors'), 'the keyboard route skips the hidden name field');
      q('#av-icons [data-icon="star"]').click();
      q('#av-colors [data-color="plum"]').click();
      ok(q('#av-preview-face .avatar').textContent === '\u2605', 'the preview follows');
      const since = await logLength();
      q('#av-save').click();
      await until(() => !q('#avatar-dialog').open, 3000, 'saved');
      await until(() => document.activeElement === q('#pf-avatar'), 2000, 'back on Change avatar');
      ok(q('#project-dialog').open && q('#pf-avatar-face .avatar').textContent === '\u2605', 'Edit project shows the new avatar');
      const sent = (await logSince(since)).filter((e) => e.method === 'PATCH' && e.path === `/api/v1/projects/${pid}`);
      ok(sent.length === 1, 'one PATCH of the project');
      const server = (await api('GET', '/api/v1/projects')).data.projects.find((x) => x.id === pid);
      ok(JSON.stringify(server.avatar) === JSON.stringify({ icon: 'star', color: 'plum' }), 'saved ' + JSON.stringify(server.avatar));
      q('#project-dialog [data-close]').click();       // Cancel: the avatar was saved on its own
      await until(() => !q('#project-dialog').open, 2000, 'Edit project closed');
      // Projects: the card and the header.
      await until(() => cardAv() && cardAv().textContent === '\u2605' && headAv().textContent === '\u2605', 3000, 'card and header');
      ok(squared(cardAv()) && getComputedStyle(cardAv()).backgroundColor === PLUM && getComputedStyle(headAv()).backgroundColor === PLUM
        && auto !== PLUM, 'plum squares on the card and the header');
      await noCrossing('project avatars in Projects');
      // Conversations: the project row (no folder tile); its task rows show their numbered badges; the chat header.
      const row = await openProjectRows();
      const rowAv = q('.conv-main > .avatar', row);
      ok(squared(rowAv) && rowAv.textContent === '\u2605' && getComputedStyle(rowAv).backgroundColor === PLUM && !q('.group-tile', row),
        'the project row leads with the avatar');
      if (q('.conv-expand', row).getAttribute('aria-expanded') === 'false') q('.conv-expand', row).click();
      const kids = await until(() => qa('.conv-kids .conv-row', group('group')).length && qa('.conv-kids .conv-row', group('group')), 2000, 'task rows');
      ok(kids.every((r) => q('.task-badge .tb-num', r) && !q('.avatar.is-square', r)), 'task rows show their task number');
      q('.conv-main', projectRow('Route audit')).click();
      await until(() => q('#conv-header .tag-group') && q('#conv-header .who-name span').textContent === 'Route audit', 3000, 'project chat');
      ok(squared(q('#conv-header > .avatar')) && q('#conv-header > .avatar').textContent === '\u2605', 'the project chat header');
      await noCrossing('project avatars in Conversations');
    });
    await step('task #24: a picture set elsewhere shows live everywhere; clearing it brings the initials back', async () => {
      const pid = (await api('GET', '/api/v1/projects')).data.projects.find((x) => x.name === 'Route audit').id;
      // Another client (the API here, not the board's own dialog): only a project event reaches this board.
      const up = await fetch(`/api/v1/admin/projects/${pid}/avatar`, { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'image/png' }, body: await pngFile('project.png') });
      ok(up.status === 200, 'upload ' + up.status);
      const url = (await up.json()).url;
      const pic = (el) => el && q('img.avatar-img', el);
      await until(() => pic(q('.conv-main > .avatar', projectRow('Route audit'))) && pic(q('#conv-header > .avatar')), 5000, 'row and header');
      const img = pic(q('.conv-main > .avatar', projectRow('Route audit')));
      ok(img.getAttribute('src') === url && /^\/api\/v1\/avatars\/[0-9a-f]{16}\.png$/.test(url), 'the server URL ' + url);
      await until(() => img.complete && img.naturalWidth > 0, 4000, 'the picture decodes');
      ok(getComputedStyle(img).borderRadius === '28%', 'cropped to the rounded square: ' + getComputedStyle(img).borderRadius);
      q('[data-tab="projects"]').click();
      await until(() => pic(q('.proj-card-top .avatar', projCard('Route audit'))) && pic(q('.proj-head-top > .avatar')), 3000, 'card and header');
      const cleared = await api('PATCH', `/api/v1/projects/${pid}`, { avatar: null });
      ok(cleared.status === 200 && cleared.data.project.avatar === null, 'cleared');
      await until(() => q('.proj-card-top .avatar', projCard('Route audit')).textContent === 'RA'
        && !pic(q('.proj-card-top .avatar', projCard('Route audit'))), 4000, 'initials on the card again');
      q('[data-tab="chats"]').click();
      await until(() => q('.conv-main > .avatar', projectRow('Route audit')).textContent === 'RA'
        && !pic(q('#conv-header > .avatar')), 4000, 'initials in Conversations again');
    });
  }
  async function task24Mobile() {
    await step('mobile: project avatars fit the phone; Change avatar and the square swatches are 44 px', async () => {
      await openRouteAudit();
      await until(() => q('#projects').dataset.view === 'detail', 3000, 'project detail');
      ok(squared(q('.proj-head-top > .avatar')), 'the header avatar');
      await noCrossing('mobile project header');
      qa('.proj-head-top button').find((b) => b.textContent === 'Edit project').click();
      await until(() => q('#project-dialog').open && !q('#pf-avatar-row').hidden, 2000, 'Edit project');
      ok(tall(q('#pf-avatar')), 'Change avatar is a 44 px target');
      const d = q('#project-dialog').getBoundingClientRect(), r = q('#pf-avatar-row').getBoundingClientRect();
      ok(r.left >= d.left && r.right <= d.right + 0.5 && d.right <= innerWidth + 0.5, 'the avatar row fits the dialog');
      q('#pf-avatar').click();
      await until(() => q('#avatar-dialog').open, 2000, 'the avatar editor');
      qa('#av-icons .av-swatch, #av-colors .av-swatch').forEach((b) => ok(tall(b) && wide(b), 'swatch size'));
      ok(tall(q('#av-upload')) && tall(q('#av-save')), 'picture and Save buttons');
      const a = q('#avatar-dialog').getBoundingClientRect();
      ok(a.left >= 0 && a.right <= innerWidth + 0.5, 'the editor fits the phone');
      q('#avatar-dialog [data-close]').click();
      await until(() => !q('#avatar-dialog').open && document.activeElement === q('#pf-avatar'), 2000, 'back to Edit project');
      q('#project-dialog [data-close]').click();
      await until(() => !q('#project-dialog').open, 2000, 'closed');
      q('.proj-back').click();
      await until(() => q('#projects').dataset.view === 'list', 2000, 'project list');
      ok(squared(q('.proj-card-top .avatar', projCard('Route audit'))), 'the card avatar');
      await noCrossing('mobile project cards');
      const row = await openProjectRows();
      ok(squared(q('.conv-main > .avatar', row)) && tall(q('.conv-main', row)), 'the project row: its avatar, a 44 px row');
      await noCrossing('mobile project rows');
    });
  }
  // ---------------------------------------------------------------------------
  // Task #27: an agent's role is one badge on its avatar's top-left corner (the dot keeps the bottom-right)
  // ---------------------------------------------------------------------------
  function roleBadgeAt(av, role, where) {
    ok(av, where + ': no avatar');
    const mark = q(':scope > .avatar-role.is-' + role, av);
    ok(mark && av.dataset.role === role, `${where}: no ${role} badge`);
    const a = av.getBoundingClientRect(), m = mark.getBoundingClientRect();
    ok(m.width >= 9.5 && m.width <= a.width / 2 + 0.5, `${where}: a ${m.width} px badge on a ${a.width} px avatar`);
    ok(m.left < a.left + a.width / 4 && m.top < a.top + a.height / 4 && m.right < a.left + a.width * 0.6
      && m.bottom < a.top + a.height * 0.6, `${where}: the badge is not on the top-left corner`);
    const dot = q(':scope > .avatar-status', av);
    if (dot) {
      const d = dot.getBoundingClientRect();
      ok(d.left > a.left + a.width / 2 && d.top > a.top + a.height / 2, where + ': the presence dot left the bottom-right');
    }
    ok(getComputedStyle(av).boxShadow === 'none', where + ': a ring around the avatar: ' + getComputedStyle(av).boxShadow);
    const label = role === 'consul' ? 'Consul' : 'Senator';
    ok(av.getAttribute('role') === 'img' && /(^|, )(Consul|Senator)$/.test(av.getAttribute('aria-label') || '')
      && av.getAttribute('aria-label').endsWith(label), `${where}: the avatar's name is "${av.getAttribute('aria-label')}"`);
  }
  const gemCard = () => agentMain('Gem') && agentMain('Gem').closest('.agent');
  async function task27Desktop() {
    await step('task #27: Gem\'s role is one badge on the avatar\'s top-left: card, pinned row, chat header, messages', async () => {
      q('[data-tab="chats"]').click();
      const card = await until(gemCard, 3000, 'Gem card');
      roleBadgeAt(q('.agent-face > .avatar', card), 'consul', 'card');
      ok(!q('.pill.consul, .tag-consul', card), 'card: no inline Consul pill on the first row');
      ok(card.classList.contains('is-consul'), 'card: the row accent stays');
      ok(q('.agent-main', card).getAttribute('aria-label') === 'Gem, Consul, details', 'card: ' + q('.agent-main', card).getAttribute('aria-label'));
      const dario = agentMain('Dario').closest('.agent');
      ok(!q('.avatar-role', dario) && q('.agent-face > .avatar', dario).getAttribute('aria-hidden') === 'true', 'no role, no badge');
      // The pinned Gem row: the badge on its avatar, the row's gold bar, no tag beside the name.
      const row = await until(() => qa('.conv-row', group('pinned')).find((r) => q('.conv-title span', r).textContent === 'Gem'), 3000, 'pinned Gem');
      roleBadgeAt(q('.conv-main > .avatar', row), 'consul', 'pinned row');
      ok(!q('.pill.consul, .tag-consul', row) && row.classList.contains('is-consul'), 'pinned row: no inline tag, the bar stays');
      ok(q('.conv-title', row).textContent === 'Gem', 'nothing beside the name: ' + q('.conv-title', row).textContent);
      // Gem's chat header.
      q('.conv-main', row).click();
      await until(() => q('#conv-header .who-name span') && q('#conv-header .who-name span').textContent === 'Gem', 4000, 'Gem chat');
      roleBadgeAt(q('#conv-header > .avatar'), 'consul', 'chat header');
      ok(!q('#conv-header .pill.consul, #conv-header .tag-consul') && q('#conv-header').classList.contains('is-consul'),
        'chat header: no inline pill, the gold underline stays');
      // Gem's messages in the task chat: the badge on each sender avatar, no tag in the heads.
      await openGroup('CSP style-src-attr');
      const fromGem = qa('#messages .msg:not(.mine)').filter((m) => q('.msg-head strong', m) && q('.msg-head strong', m).textContent === 'Gem');
      ok(fromGem.length >= 2, 'messages from Gem: ' + fromGem.length);
      fromGem.forEach((m, i) => roleBadgeAt(q(':scope > .avatar', m), 'consul', 'message ' + (i + 1)));
      ok(!q('#messages .tag-consul, #messages .pill.consul'), 'no inline Consul tag in the message heads');
      const other = qa('#messages .msg:not(.mine)').find((m) => q('.msg-head strong', m) && q('.msg-head strong', m).textContent === 'Dario');
      ok(!other || !q('.avatar-role', other), 'Dario has no badge');
      await noCrossing('role badges in a chat');
    });
    await step('task #27: the drawer and the Senate still name the role; the Senate list and avatar rows carry it', async () => {
      const id = await openDrawer('Gem');
      const dt = qa('.agent-details .kv dt', gemCard()).find((d) => d.textContent === 'Role');
      ok(dt && dt.nextElementSibling.textContent === 'Consul', 'the drawer names the role');
      ok(!qa('.agent-details .kv dt', gemCard()).some((d) => d !== dt && d.textContent === 'Role'), 'once');
      agentMain('Gem').click();
      await until(() => !q('.agent-details', gemCard()), 2000, 'drawer closed');
      q('[data-tab="senate"]').click();
      if (q('#senate-tab-governance') && !q('#senate-tab-governance').hidden) q('#senate-tab-governance').click();
      const ctl = await until(() => q(`.control-row[data-agent-id="${id}"]`), 4000, 'agent control');
      ctl.scrollIntoView({ block: 'center' });
      roleBadgeAt(q('.control-who > .avatar', ctl), 'consul', 'Senate agent control');
      ok(!q('.pill.consul, .tag-consul', ctl), 'agent control: no inline pill');
      q('#senate-status').scrollIntoView({ block: 'center' });
      roleBadgeAt(q('#senate-status .consul-seat > .avatar'), 'consul', 'Senate Consul card');
      // Task #77 §5: the plaque has no Consul pill (the coin, the gold and the beam's count say it); its Dismiss names the role.
      ok(q('#senate-status .consul-name').textContent === 'Gem' &&
        q('#senate-status .consul-dismiss').getAttribute('aria-label') === 'Dismiss Gem as Consul', 'the Senate card names the Consul in text');
      await openRouteAudit();
      ok(qa('.proj-head .avatar-row .avatar').some((a) => a.getAttribute('aria-label') === 'Gem, Consul'), 'member avatars name the role');
      q('[data-tab="chats"]').click();
    });
  }
  async function task27Mobile() {
    await step('mobile: Gem\'s badge on the card, row and header; 20 px message avatars leave it out but keep the role in their name', async () => {
      q('[data-tab="agents"]').click();
      const card = await until(() => gemCard() && gemCard().offsetParent && gemCard(), 3000, 'Gem card');
      card.scrollIntoView({ block: 'center' });
      roleBadgeAt(q('.agent-face > .avatar', card), 'consul', 'phone card');
      ok(!q('.pill.consul, .tag-consul', card), 'no inline pill');
      q('[data-tab="chats"]').click();
      if (q('.chats').dataset.view === 'thread') { q('.conv-back').click(); await wait(50); }
      const row = await until(() => qa('.conv-row', group('pinned')).find((r) => q('.conv-title span', r).textContent === 'Gem'), 3000, 'pinned Gem');
      roleBadgeAt(q('.conv-main > .avatar', row), 'consul', 'phone row');
      q('.conv-main', row).click();
      await until(() => q('.chats').dataset.view === 'thread' && q('#conv-header .who-name span')
        && q('#conv-header .who-name span').textContent === 'Gem', 3000, 'Gem thread');
      roleBadgeAt(q('#conv-header > .avatar'), 'consul', 'phone header');
      await noCrossing('mobile role header');
      q('.conv-back').click();
      await until(() => q('.chats').dataset.view === 'list', 2000, 'list');
      await openGroup('CSP style-src-attr');
      const av = qa('#messages .msg:not(.mine) > .avatar').find((a) => a.dataset.role === 'consul');
      ok(av && Math.round(av.getBoundingClientRect().width) === 20, 'a 20 px sender avatar');
      ok(getComputedStyle(q('.avatar-role', av)).display === 'none', 'no badge at 20 px');
      ok(av.getAttribute('aria-label') === 'Consul' && av.getAttribute('role') === 'img', 'the role stays in its name');
      ok(!q('#messages .tag-consul, #messages .pill.consul'), 'no inline tag');
      await noCrossing('mobile role messages');
      q('.conv-back').click();
      await until(() => q('.chats').dataset.view === 'list', 2000, 'back to the list');
    });
  }
  async function task21Mobile() {
    await step('mobile: task #21 worker avatars and Posted by fit the phone', async () => {
      await task21Checks(true);
      q('[data-tab="chats"]').click();
    });
  }
  async function task46Mobile() {
    await step('mobile: task #46 inline and retired history avatars fit the phone', async () => {
      await task46Checks(true);
      q('[data-tab="chats"]').click();
    });
  }

  // --- Task #26: the Unread quick list (Tab, or a click on the active Chats tab) ---------------------
  const unreadMenu = () => q('#unread-menu');
  const menuIds = () => qa('#unread-menu [role="menuitem"]').map((b) => Number(b.dataset.convId));
  async function chatList() {
    const r = await api('GET', '/api/v1/conversations');
    return Array.isArray(r.data) ? r.data : (r.data.conversations || []);
  }
  async function readAllChats() {
    for (const c of await chatList()) {
      if (c.kind !== 'agent_agent' && c.unread_count) await api('POST', `/api/v1/conversations/${c.id}/read`, {});
    }
    await until(() => q('#tab-unread').hidden && q('#tab-mentions').hidden, 6000, 'every chat read');
  }
  // Three unread chats, oldest first: a DM from Claude, then a mention of the owner in Route audit, then a DM
  // from Kimi. The list must read Route audit (the mention), Kimi (newest), Claude.
  async function unreadThree() {
    const list = await chatList();
    const route = list.find((c) => c.kind === 'project' && c.title === 'Route audit');
    const dm = (handle) => list.find((c) => c.kind === 'owner_agent' && (c.members || []).some((m) => m.handle === handle));
    await hook('say?handle=claude&text=' + encodeURIComponent('Unread one from Claude'));
    await wait(30);
    await hook(`group-say?handle=dario&conv=${route.id}&text=` + encodeURIComponent('@owner can you check the nonce rollout?'));
    await wait(30);
    await hook('say?handle=kimi&text=' + encodeURIComponent('Unread one from Kimi'));
    const want = [route.id, dm('kimi').id, dm('claude').id];
    await until(() => !q('#tab-unread').hidden && q('#tab-unread').textContent === '3', 6000, 'three unread chats');
    return want;
  }
  async function task26Checks(mobile) {
    // A chat that is not one of the three stays open, so none of them is read on arrival.
    q('[data-tab="chats"]').click();
    await openConvByTitle('Codex');
    if (unreadMenu() && !unreadMenu().hidden) key(document.activeElement, 'Escape');
    await readAllChats();
    const want = await unreadThree();
    const tab = q('.tab[data-tab="chats"]');
    if (mobile) {
      if (q('.conv-back') && q('.conv-back').getClientRects().length) q('.conv-back').click();   // back to the list on a phone
      // A tap on Chats while on Chats opens the list.
      tab.click();
      await until(() => !unreadMenu().hidden, 2000, 'the tab opens the list');
      const box = unreadMenu().getBoundingClientRect();
      ok(box.left >= 7 && box.right <= innerWidth - 7, 'fits the phone: ' + Math.round(box.left) + '..' + Math.round(box.right));
      ok(box.top >= tab.getBoundingClientRect().bottom, 'under the Chats tab');
      qa('#unread-menu [role="menuitem"]').forEach((b) => ok(tall(b), 'short row ' + b.getAttribute('aria-label')));
      ok(menuIds().join() === want.join(), 'order ' + menuIds().join() + ' want ' + want.join());
      ok(noOverflow(), 'page overflows');
      await noCrossing('mobile unread list');
      qa('#unread-menu [role="menuitem"]')[1].click();                      // Kimi
      await until(() => unreadMenu().hidden && q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf('Kimi') !== -1,
        4000, 'Kimi opens');
      ok(q('.chats').dataset.view === 'thread', 'the thread view on a phone');
      return;
    }
    // i. Tab from the page opens the list under the Chats tab: mentions first, then newest; the first row focused.
    document.activeElement && document.activeElement.blur && document.activeElement.blur();
    ok(tabKey(document.body), 'Tab is taken');
    await until(() => !unreadMenu().hidden, 2000, 'Tab opens the list');
    ok(menuIds().join() === want.join(), 'order ' + menuIds().join() + ' want ' + want.join());
    const rows = qa('#unread-menu [role="menuitem"]');
    ok(unreadMenu().getAttribute('role') === 'menu' && unreadMenu().getAttribute('aria-label') === 'Unread chats', 'a named menu');
    ok(rows[0].getAttribute('aria-label') === 'Route audit, 1 unread, 1 mention of you', rows[0].getAttribute('aria-label'));
    ok(/^Kimi, 1 unread$/.test(rows[1].getAttribute('aria-label')), rows[1].getAttribute('aria-label'));
    ok(q('.avatar.is-square', rows[0]) && !q('.group-tile', rows[0]), 'the project row leads with its avatar (Task #24)');
    ok(q('.avatar', rows[1]) && !q('.avatar.is-square', rows[1]) && q('.mention-badge', rows[0]) && !q('.mention-badge', rows[1]),
      'a round agent avatar; the @ badge on the mention row');
    const convAv = q(`.conv-row[data-conv-id="${want[0]}"] .conv-main .avatar.is-square`);
    ok(!convAv || q('.avatar.is-square', rows[0]).textContent === convAv.textContent, 'the same project face as its Conversations row');
    ok(q('.um-excerpt', rows[1]).textContent === 'Unread one from Kimi', 'one-line excerpt');
    ok(q('.um-excerpt', rows[0]).textContent.indexOf('Dario: ') === 0, 'group excerpt names the sender');
    ok(document.activeElement === rows[0], 'the first row has focus');
    ok(tab.getAttribute('aria-expanded') === 'true' && tab.getAttribute('aria-haspopup') === 'menu', 'the Chats tab says it is open');
    const mr = unreadMenu().getBoundingClientRect(); const tr = tab.getBoundingClientRect();
    ok(mr.top >= tr.bottom && mr.top - tr.bottom < 12 && Math.abs(mr.left - tr.left) < 2, 'anchored under the Chats tab');
    // ii. Arrows wrap, Home and End; Escape closes and gives focus back (here: to the Chats tab).
    key(rows[0], 'ArrowDown'); ok(document.activeElement === rows[1], 'down');
    key(rows[1], 'ArrowUp'); key(rows[0], 'ArrowUp'); ok(document.activeElement === rows[2], 'up wraps');
    key(rows[2], 'Home'); ok(document.activeElement === rows[0], 'Home');
    key(rows[0], 'End'); ok(document.activeElement === rows[2], 'End');
    key(rows[2], 'Escape');
    ok(unreadMenu().hidden && document.activeElement === tab && tab.getAttribute('aria-expanded') === 'false', 'Escape returns focus');
    // iii. A click on the active Chats tab opens it; a second click, or a click outside, closes it.
    tab.click();
    await until(() => !unreadMenu().hidden, 2000, 'the tab opens the list');
    tab.click();
    ok(unreadMenu().hidden, 'a second click closes it');
    tab.click();
    await until(() => !unreadMenu().hidden, 2000, 'open again');
    q('#messages').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
    ok(unreadMenu().hidden, 'a click outside closes it');
    // QA (Dennis #1356): a click on a blank surface gives focus back to the opener; a field the click focuses
    // keeps it (the real mousedown focuses it before the click settles).
    const qs = q('#qs-open');
    qs.focus();
    ok(tabKey(qs), 'Tab from Search is taken');
    await until(() => !unreadMenu().hidden, 2000, 'Tab from Search opens the list');
    q('#messages').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
    ok(unreadMenu().hidden, 'closed by the outside click');
    q('#messages').dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await until(() => document.activeElement === qs, 2000, 'focus back on Search after a blank click');
    ok(tabKey(qs), 'Tab again');
    await until(() => !unreadMenu().hidden, 2000, 'open again');
    const field = q('#compose-body');
    ok(field && field.getClientRects().length, 'the message box is shown');
    field.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
    field.focus();
    field.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await wait(60);
    ok(unreadMenu().hidden && document.activeElement === field, 'a clicked field keeps focus');
    field.blur();
    // QA round 2 (Dennis #1401): nothing settles while a press lasts; its release does (touch sends its mousedown
    // only then), a cancelled gesture at once, and a control the release focuses keeps focus.
    const pane = q('#messages');
    const press = (type, id) => pane.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerId: id, pointerType: 'touch' }));
    const reopen = async () => {
      qs.focus();
      ok(tabKey(qs), 'Tab again');
      await until(() => !unreadMenu().hidden && unreadMenu().contains(document.activeElement), 2000, 'open again');
    };
    await reopen();
    press('pointerdown', 7);
    await wait(900);                                                   // a long press, past the old 700 ms timer
    ok(unreadMenu().hidden && document.activeElement !== qs, 'nothing settles while the finger is down');
    press('pointerup', 7);
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();   // the release's mousedown
    pane.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await until(() => document.activeElement === qs, 2000, 'focus back on Search after the long press ends');
    await reopen();
    press('pointerdown', 8);
    press('pointercancel', 8);
    await until(() => document.activeElement === qs, 2000, 'focus back after a cancelled gesture');
    await reopen();
    press('pointerdown', 9);
    press('pointerup', 9);
    field.focus();                                                     // the release landed on the message box
    await wait(550);                                                   // past the wait for a touch click
    ok(document.activeElement === field, 'a control the release focused keeps focus');
    field.blur();
    // QA (Dennis #1356): only the current Chats tab carries aria-haspopup and aria-expanded.
    q('[data-tab="projects"]').click();
    const bare = () => !tab.hasAttribute('aria-expanded') && !tab.hasAttribute('aria-haspopup');
    ok(bare(), 'inactive Chats: no popup attributes');
    const projTab = q('.tab[data-tab="projects"]');
    projTab.focus();
    ok(tabKey(projTab), 'Tab on Projects is taken');
    await until(() => !unreadMenu().hidden, 2000, 'Tab on Projects opens the list');
    ok(bare(), 'inactive Chats while the list is open: still none');
    key(document.activeElement, 'Escape');
    ok(unreadMenu().hidden && document.activeElement === projTab && bare(), 'Escape: back on Projects, Chats still bare');
    tab.click();
    await until(() => tab.getAttribute('aria-current') === 'page', 2000, 'back on Chats');
    ok(tab.getAttribute('aria-haspopup') === 'menu' && tab.getAttribute('aria-expanded') === 'false', 'current Chats: haspopup, collapsed');
    // iv. Live: a new unread DM joins the open list in its place.
    tab.click();
    await until(() => !unreadMenu().hidden, 2000, 'open again');
    await hook('say?handle=echo&text=' + encodeURIComponent('Unread one from Echo'));
    await until(() => menuIds().length === 4, 6000, 'the list follows new messages');
    ok(menuIds()[0] === want[0] && menuIds().slice(2).join() === want.slice(1).join(), 'Echo is the newest non-mention: ' + menuIds().join());
    ok(unreadMenu().contains(document.activeElement), 'focus stays in the list');
    // v. Opening the mention row: the chat opens at the first unread mention (#20), and the menu closes.
    q('#unread-menu [role="menuitem"]').click();
    await until(() => unreadMenu().hidden && jumped() && jumped().textContent.indexOf('can you check the nonce rollout') !== -1,
      6000, 'Route audit opens at the mention');
    ok(q('#conv-header').textContent.indexOf('Route audit') !== -1, 'Route audit is open');
    // vi. Tab is inert in the composer and in a dialog.
    const body = await until(() => !q('#composer').hidden && q('#compose-body'), 4000, 'composer');
    body.focus();
    ok(tabKey(body) && unreadMenu().hidden && document.activeElement === body, 'inert in the composer');
    body.blur();
    q('#help-dialog').showModal();
    ok(tabKey(q('#help-dialog')) && unreadMenu().hidden, 'inert with a dialog open');
    ok(q('#help-dialog').textContent.indexOf('Unread chats') !== -1, 'help lists Tab');
    q('#help-dialog').close();
    // vii. Nothing unread: a brief "No unread chats" note in a polite live region, which fades on its own.
    await readAllChats();
    document.activeElement && document.activeElement.blur && document.activeElement.blur();
    ok(tabKey(document.body), 'Tab is taken');
    const note = q('#unread-note');
    await until(() => note.textContent === 'No unread chats' && note.classList.contains('is-shown'), 2000, 'the note');
    ok(unreadMenu().hidden && note.getAttribute('role') === 'status' && note.getAttribute('aria-live') === 'polite', 'a polite status');
    tab.click();
    ok(unreadMenu().hidden, 'the tab shows the note too');
    await until(() => !note.classList.contains('is-shown') && note.textContent === '', 4000, 'the note fades');
  }
  async function task26Desktop() {
    await step('task #26: Tab or the active Chats tab opens the Unread list: order, keys, live rows, mention jump, empty note', async () => {
      await task26Checks(false);
    });
  }
  async function task26Mobile() {
    await step('mobile: task #26 a tap on the active Chats tab opens the Unread list, 44 px rows, a row opens the thread', async () => {
      await task26Checks(true);
    });
  }

  // --- Task #31: Senate -> Governance navigation (a sticky table of contents; a jump bar on phones) -------
  async function task31Checks(mobile) {
    q('[data-tab="senate"]').click();
    if (q('#senate-tab-governance').getAttribute('aria-selected') !== 'true') q('#senate-tab-governance').click();
    const pane = q('#pane-senate');
    await until(() => !q('#senate-governance').hidden && qa('#gov-nav .gov-link').length >= 7, 4000, 'the Governance navigation');
    const heads = qa('#senate-governance > .gov-body > section.admin-section > h2');
    const links = qa('#gov-nav .gov-link');
    ok(links.map((a) => a.textContent).join('|') === heads.map((x) => x.textContent.trim()).join('|'),
      'the links are the h2s: ' + links.map((a) => a.textContent).join('|'));
    ok(links.every((a, i) => a.getAttribute('href') === '#' + heads[i].id), 'each link points at its heading');
    ok(q('#gov-nav').tagName === 'NAV' && q('#gov-nav').getAttribute('aria-label') === 'Governance sections', 'a named navigation');
    const current = () => q('#gov-nav [aria-current="location"]');
    const release = () => pane.dispatchEvent(new WheelEvent('wheel', { bubbles: true }));   // the reader scrolls
    release();
    pane.scrollTop = 0;
    await until(() => current() === links[0], 2000, 'the first section is current at the top');
    ok(qa('#gov-nav [aria-current]').length === 1, 'one current link');
    // A click lands on the heading, moves focus there (or the section's live control) and marks it current; the navigation stays in view.
    const inviteTarget = links.find((a) => a.dataset.section === 'invite-title');
    inviteTarget.click();
    await until(() => document.activeElement === q('#invite-title'), 2000, 'focus on the Invites heading');
    const target = links.find((a) => a.dataset.section === 'pools-title');
    target.click();
    await until(() => {
      const firstPicker = [...document.querySelectorAll('#pools .pool-tile .pool-reporter')]
        .map((box) => [...box.querySelectorAll('.select-trigger, select')]
          .find((el) => !el.disabled && el.tabIndex >= 0 && !el.closest('[aria-hidden="true"]') && el.getClientRects().length > 0))
        .find(Boolean);
      return document.activeElement === (firstPicker || q('#pools-title'));
    }, 2000, 'focus on the Account pools reporter picker or heading');
    const pr = pane.getBoundingClientRect();
    await until(() => { const r = q('#pools-title').getBoundingClientRect(); return r.top >= pr.top - 1 && r.top < pr.top + (mobile ? 140 : 80); },
      3000, 'the heading at the top');
    ok(current() === target, 'the picked section is current');
    const nr = q('#gov-nav').getBoundingClientRect();
    ok(nr.top >= pr.top - 1 && nr.top <= pr.top + 16, 'sticky: ' + Math.round(nr.top - pr.top));
    // Scrolling by the reader moves aria-current: the top, a middle section, the bottom.
    release();
    pane.scrollTop = 0;
    await until(() => current() === links[0], 2000, 'back at the top: the first section');
    pane.scrollTop += heads[3].closest('section').getBoundingClientRect().top - pr.top - 4;
    await until(() => current() === links[3], 2000, 'scrolled to Agent control: ' + (current() && current().textContent));
    pane.scrollTop = pane.scrollHeight;
    await until(() => current() === links[links.length - 1], 2000, 'the bottom: the last section');
    if (mobile) {
      const bar = q('#gov-nav-list');
      ok(getComputedStyle(bar).display === 'flex' && getComputedStyle(bar).overflowX === 'auto', 'a horizontal bar');
      links.forEach((a) => ok(tall(a), 'short link ' + a.textContent));
      const br = q('#gov-nav').getBoundingClientRect();
      ok(br.left >= 0 && br.right <= innerWidth, 'the bar fits: ' + Math.round(br.left) + '..' + Math.round(br.right));
      const lr = bar.getBoundingClientRect(); const cr = current().getBoundingClientRect();
      ok(cr.left >= lr.left - 1 && cr.right <= lr.right + 1, 'the current link is in view on the bar');
      ok(noOverflow(), 'page overflows');
      ok(pane.scrollWidth <= pane.clientWidth + 1, 'the Senate pane does not scroll sideways: ' + pane.scrollWidth + ' > ' + pane.clientWidth);
      qa('.role-tab').forEach((t) => ok(tall(t), 'short role tab ' + t.textContent));
      await noCrossing('mobile governance navigation');
    } else {
      ok(q('#gov-nav').getBoundingClientRect().right <= q('.gov-body').getBoundingClientRect().left, 'beside the sections');
      ok(getComputedStyle(q('#gov-nav-list')).display === 'grid', 'a vertical list');
      ok(getComputedStyle(current()).borderLeftColor === getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()
        || getComputedStyle(current()).color === getComputedStyle(current()).borderLeftColor, 'the current link uses the accent');
    }
    release();
    pane.scrollTop = 0;
  }
  async function task31Desktop() {
    await step('task #31: Governance navigation lists the h2s, a click lands on the heading, scrolling moves aria-current', async () => {
      await task31Checks(false);
    });
  }
  async function task31Mobile() {
    await step('mobile: task #31 the Governance jump bar fits with 44 px links and follows the scroll', async () => {
      await task31Checks(true);
      q('[data-tab="chats"]').click();
    });
  }

  async function stage5eMobile() {
    await step('mobile: reaction pills and quick actions are 44 px; a tap on a bubble shows them', async () => {
      await openKimiTail();
      await until(() => q('.chats').dataset.view === 'thread', 3000, 'thread view');
      const up = pillOf(msgByText('Run 17 reproduces'), UP);
      const ur = up.getBoundingClientRect(), cx = ur.left + ur.width / 2;
      ok(ur.height >= 30 && ur.height < 40, 'a calm 32 px pill: ' + ur.height);
      // ...with a 44 px hit area: 6 px above and below the pill still land on it.
      const hit = (y) => { const e = document.elementFromPoint(cx, y); return e && e.closest('.rx-pill') === up; };
      const at = (y) => { const e = document.elementFromPoint(cx, y); return e ? (e.className || e.tagName) : 'none'; };
      ok(hit(ur.top - 5.5) && hit(ur.bottom + 5.5) && hit(ur.top + ur.height / 2),
        `pill hit area is 44 px tall (above: ${at(ur.top - 5.5)}, below: ${at(ur.bottom + 5.5)})`);
      const cross = msgByText('Cross-check: the CSP checklist');
      const tools = q('.msg-tools', cross);
      const shown = (t) => getComputedStyle(t).display !== 'none' && getComputedStyle(t).pointerEvents !== 'none';
      const h0 = q('.bubble', cross).getBoundingClientRect().height;
      ok(!shown(tools), 'hidden (and taking no room) before the tap');
      q('.msg-body', cross).click();
      ok(cross.classList.contains('is-tools') && shown(tools), 'a tap shows the actions');
      ok(getComputedStyle(tools).position === 'static', 'as a row in the bubble, not over its text');
      const body = q('.msg-body', cross).getBoundingClientRect();
      ok(tools.getBoundingClientRect().top >= body.bottom, 'below the text');
      ok(q('.bubble', cross).getBoundingClientRect().height > h0, 'the bubble makes room for them');
      await hook('say?handle=kimi&text=' + encodeURIComponent('Reaction QA: a new message re-renders the thread.'));
      await until(() => msgByText('Reaction QA: a new message'), 4000, 'new message');
      const again = msgByText('Cross-check: the CSP checklist');
      ok(again === cross, 'a new message does not replace the tapped row');
      ok(again.classList.contains('is-tools') && shown(q('.msg-tools', again)), 'a thread re-render keeps the tapped actions open');
      const tools2 = q('.msg-tools', again);
      ok(qa('.msg-tool', tools2).every(tall), 'quick actions are 44 px');
      const tr = tools2.getBoundingClientRect(), br = q('.bubble', again).getBoundingClientRect();
      ok(tr.right <= br.right + 0.5 && tr.left >= br.left - 0.5 && tr.right <= innerWidth, 'actions stay inside the bubble');
      q('.rx-quick', msgByText('Cross-check: the CSP checklist')).click();
      const id = Number(cross.dataset.msgId);
      ok(pillOf(msgByText('Cross-check: the CSP checklist'), UP), 'tap reacts');
      await untilAsync(async () => mineOn(await serverReactions(id), UP), 4000, 'saved');
      pillOf(msgByText('Cross-check: the CSP checklist'), UP).click();
      await untilAsync(async () => { const l = await serverReactions(id); return l && !mineOn(l, UP); }, 4000, 'removed');
      q('.msg-body', msgByText('Run 17 reproduces')).click();
      ok(!msgByText('Cross-check: the CSP checklist').classList.contains('is-tools'), 'a tap elsewhere hides them');
      ok(!shown(q('.msg-tools', msgByText('Cross-check: the CSP checklist'))), 'hidden again');
      q('.msg-body', msgByText('Run 17 reproduces')).click();
      await noCrossing('mobile reactions');
    });
  }

  async function stage4fDesktop() {
    let cid = null; let firstId = null;
    await step('history: a long thread opens on the newest 25 with a calm Load earlier on top', async () => {
      q('[data-tab="chats"]').click();
      const since = await openFresh('Kimi');
      cid = convId('Kimi');
      await until(() => plain().length === 25 && q('#messages .msg.live'), 4000, '25 and the live bubble');
      // A warm open paints from the cache at once; its revalidation read may still be on its way.
      let r = await reads(cid, since);
      for (let i = 0; i < 20 && !r.length; i++) { await wait(100); r = await reads(cid, since); }
      // A cold open reads the newest 25; a warm one (visited before) paints the cached 25 and re-reads them.
      ok(r.length >= 1 && (r[0].query === 'limit=25' || /^after=\d+&limit=200$/.test(r[0].query)),
        'first read ' + JSON.stringify(r.map((e) => e.query)));
      const edge = q('#messages > .history-edge .load-earlier');
      ok(edge && edge.textContent === 'Load earlier' && q('#messages').firstElementChild === edge.parentElement, 'Load earlier on top');
      ok(q('#latest-pill').hidden && atEnd(q('#messages')), 'at the live tail, at the bottom');
      await noCrossing('long thread');
    });
    await step('jump: a #id chip outside the window loads a window around it, highlighted, with Back to latest', async () => {
      const refs = plain().find((m) => m.textContent.indexOf('Run 17 reproduces') !== -1);
      const chips = qa('.md-msg-ref', refs);
      ok(chips.length === 2 && chips.every((c) => c.tagName === 'BUTTON' && c.type === 'button'
        && /^#\d+$/.test(q('.md-msg-ref-id', c).textContent) && c.getAttribute('aria-label').indexOf('Jump to message #') === 0), 'chips');
      firstId = Number(chips[0].dataset.msgId);
      ok(!shownIds().includes(firstId), 'the reference is outside the newest 25');
      const since = await logLength();
      chips[0].click();
      await until(() => jumped() && Number(jumped().dataset.msgId) === firstId, 5000, 'jumped to #' + firstId);
      const log = await logSince(since);
      const at = (path, query) => log.findIndex((e) => e.path === path && (query == null || e.query === query));
      const loc = at(`/api/v1/messages/${firstId}/location`);
      const win = at(`/api/v1/conversations/${cid}/messages`, `around=${firstId}&limit=30`);
      ok(loc !== -1 && win > loc, 'location, then the window around it');
      ok(!q('#latest-pill').hidden && q('#latest-pill').textContent.trim() === 'Back to latest', 'Back to latest');
      ok(!q('#messages .msg.live') && q('#new-pill').hidden, 'no live bubble or New messages in an older window');
      ok(q('#messages .history-start') && !q('#messages .load-earlier'), 'the window starts at the first message');
      const box = q('#messages').getBoundingClientRect();
      const r = jumped().getBoundingClientRect();
      ok(r.top >= box.top - 1 && r.bottom <= box.bottom + 1, 'the target is on screen');
      ok(qa('#messages .md-q.is-active').length === 0, 'no open question cards in an older window');
      await noCrossing('jump window');
    });
    await step('jump: Back to latest returns to the live tail in one click', async () => {
      const since = await logLength();
      q('#latest-pill').click();
      await until(() => q('#latest-pill').hidden && plain().length === 25 && q('#messages .msg.live'), 4000, 'live tail');
      ok((await reads(cid, since)).some((e) => e.query === 'limit=25'), 'newest 25 again');
      ok(atEnd(q('#messages')), 'scrolled to the bottom');
    });
    await step('jump: the reply quote jumps to the quoted message; scrolling down pages back to the tail', async () => {
      const quote = qa('#messages button.quote').find((b) => b.textContent.indexOf('learning-rate sweep') !== -1);
      ok(quote && quote.type === 'button' && quote.dataset.replyTo, 'the quote is a button');
      const sweep = Number(quote.dataset.replyTo);
      ok(!shownIds().includes(sweep), 'outside the window');
      const since = await logLength();
      quote.click();
      await until(() => jumped() && Number(jumped().dataset.msgId) === sweep, 5000, 'jumped to the quote');
      ok(!q('#latest-pill').hidden, 'older window');
      const box = q('#messages');
      for (let i = 0; i < 12 && !q('#latest-pill').hidden; i++) {
        box.scrollTop = box.scrollHeight;
        box.dispatchEvent(new Event('scroll'));
        await wait(250);
      }
      await until(() => q('#latest-pill').hidden && q('#messages .msg.live'), 5000, 'reached the tail');
      const later = (await reads(cid, since)).filter((e) => e.query.indexOf('after=') === 0 && /&limit=30$/.test(e.query));
      ok(later.length >= 1, 'newer pages: ' + JSON.stringify((await reads(cid, since)).map((e) => e.query)));
      ok(shownIds().includes(firstId) && shownIds().length >= 38, 'one contiguous window: ' + shownIds().length);
    });
    await step('search: Search chat marks matches, and a result jumps to its message', async () => {
      const btn = q('#conv-header .conv-search-btn');
      ok(btn && btn.getAttribute('aria-expanded') === 'false' && btn.getAttribute('aria-label') === 'Search chat', 'toggle');
      btn.click();
      await until(() => !q('#thread-search').hidden && document.activeElement === q('#ts-input'), 2000, 'search bar');
      ok(q('#conv-header .conv-search-btn').getAttribute('aria-expanded') === 'true', 'expanded');
      const since = await logLength();
      typeIn(q('#ts-input'), 'seed 4417');
      await until(() => qa('#ts-results .ts-item').length === 2, 4000, 'two matches');
      const calls = (await logSince(since)).filter((e) => e.path === '/api/v1/messages/search');
      ok(calls.length === 1 && calls[0].query.indexOf(`conversation_id=${cid}`) !== -1
        && calls[0].query.indexOf('q=seed%204417') !== -1, 'one debounced search ' + JSON.stringify(calls.map((c) => c.query)));
      const items = qa('#ts-results .ts-item');
      ok(items.every((i) => q('mark.hit', i) && q('mark.hit', i).textContent.toLowerCase() === 'seed 4417'), 'marked');
      ok(q('#ts-count').textContent === '2 matches' && q('#ts-input').getAttribute('aria-expanded') === 'true', 'count');
      ok(items.every((i) => q('.ts-meta strong', i) && q('.ts-meta time', i)), 'sender and time');
      await noCrossing('thread search');
      items[1].click();                         // the oldest match: Kimi's first log
      await until(() => jumped() && Number(jumped().dataset.msgId) === firstId, 4000, 'jumped from the result');
      ok(q('#ts-results').hidden && !q('#thread-search').hidden, 'the list closes; the bar stays');
      key(q('#ts-input'), 'Escape');
      ok(q('#thread-search').hidden && q('#conv-header .conv-search-btn').getAttribute('aria-expanded') === 'false', 'Esc closes');
    });
    await step('history: scrolling to the top loads 30 earlier messages once and keeps the reader in place', async () => {
      const since = await openFresh('Kimi');
      await until(() => plain().length === 25 && q('#messages .msg.live'), 4000, 'fresh window');
      const box = q('#messages');
      const anchor = plain()[0].dataset.msgId;
      box.scrollTop = 0;
      const pos = () => q(`#messages .msg[data-msg-id="${anchor}"]`).getBoundingClientRect().top - box.getBoundingClientRect().top;
      const before = pos();
      for (let i = 0; i < 6; i++) box.dispatchEvent(new Event('scroll'));
      await until(() => plain().length === 40, 4000, 'older page prepended');
      await wait(400);
      ok(Math.abs(pos() - before) <= 1, `the reader stays in place (${before} -> ${pos()})`);
      const pages = (await reads(cid, since)).filter((e) => e.query.indexOf('before=') === 0);
      ok(pages.length === 1 && pages[0].query === `before=${anchor}&limit=30`, 'one older page ' + JSON.stringify(pages.map((e) => e.query)));
      ok(q('#messages .history-start') && !q('#messages .load-earlier'), 'Start of conversation');
    });
    await step('jump: a #id from another conversation opens that chat at the message', async () => {
      const cross = plain().find((m) => m.textContent.indexOf('Cross-check') !== -1);
      const chip = q('.md-msg-ref', cross);
      const askId = Number(chip.dataset.msgId);
      const since = await logLength();
      chip.click();
      // Task #142: if a visible Task #askId also exists, bare cross-conversation #id opens the disambiguation popover.
      await until(() => !q('#ref-choice-menu').hidden
        || (q('#conv-header .who-name').textContent.indexOf('Dario') !== -1 && jumped() && Number(jumped().dataset.msgId) === askId),
        5000, 'popover or Dario at #' + askId);
      if (!q('#ref-choice-menu').hidden) {
        q('#ref-choice-menu [data-act="message"]').click();
      }
      await until(() => q('#conv-header .who-name').textContent.indexOf('Dario') !== -1 && jumped()
        && Number(jumped().dataset.msgId) === askId, 5000, 'Dario at #' + askId);
      ok(q('.conv-row.active') === convRow('Dario'), 'the list follows');
      const log = await logSince(since);
      ok(log.some((e) => e.path === `/api/v1/messages/${askId}/location`)
        && log.some((e) => e.path === `/api/v1/conversations/${convId('Dario')}/messages` && e.query === `around=${askId}&limit=30`), 'located and opened around it');
      ok(q('#latest-pill').hidden && q('#messages .msg.live'), 'a short thread is the live tail');
    });
    await step('quick switcher: two or more characters also search messages; Enter jumps to one', async () => {
      key(document.body, 'k', { ctrlKey: true });
      await until(() => q('#qs-dialog').open, 2000, 'switcher');
      const input = q('#qs-input');
      const since = await logLength();
      input.value = '4';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await wait(350);
      ok(!(await logSince(since)).some((e) => e.path === '/api/v1/messages/search'), 'one character never searches messages');
      input.value = '4417';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await until(() => q('#qs-list .qs-section') && qa('#qs-list .qs-item.is-message').length === 2, 4000, 'Messages section');
      ok(q('#qs-list .qs-section').textContent === 'Messages' && q('#qs-list .qs-section').getAttribute('role') === 'presentation', 'section');
      const items = qa('#qs-list .qs-item.is-message');
      ok(items.every((i) => q('mark.hit', i)), 'marked');
      ok(items.map((i) => q('.conv-title', i).textContent).sort().join('|') === 'Kimi|You in Kimi', 'names the chat once');
      const all = qa('#qs-list .qs-item');
      for (let i = 0; i < all.indexOf(items[1]); i++) key(input, 'ArrowDown');
      ok(Number(q('#qs-list .qs-item[aria-selected="true"]').dataset.msgId) === firstId, 'selected the oldest');
      key(input, 'Enter');
      await until(() => !q('#qs-dialog').open && q('#conv-header .who-name').textContent.indexOf('Kimi') !== -1
        && jumped() && Number(jumped().dataset.msgId) === firstId, 5000, 'jumped from the switcher');
    });
    await step('keyboard: Tab never moves focus between controls or out of fields; F opens Search chat', async () => {
      // Shift+Tab stays put; Tab opens the Unread quick list (Task #26) or its note, and Escape comes back.
      const stays = (el, label) => {
        el.focus();
        ok(tabKey(el, true) && document.activeElement === el, label + ': Shift+Tab');
        ok(tabKey(el), label + ': Tab is taken');
        const menu = q('#unread-menu');
        if (!menu.hidden) {
          ok(menu.contains(document.activeElement), label + ': Tab opens the Unread list, never the next control');
          ok(tabKey(document.activeElement) && menu.contains(document.activeElement), label + ': Tab is inert inside it');
          key(document.activeElement, 'Escape');
        }
        ok(menu.hidden && document.activeElement === el, label + ': focus is back');
      };
      stays(q('.tab[data-tab="chats"]'), 'toolbar tab');
      stays(q('#pane-agents .seg-btn'), 'sidebar control');
      stays(q('#messages .msg-foot button'), 'message action button');
      const body = q('#compose-body');
      typeIn(body, 'draft');
      ok(tabKey(body) && document.activeElement === body && body.value === 'draft', 'the message box keeps focus, no tab character');
      typeIn(body, '');
      body.blur();
      key(document.body, 'f');
      await until(() => !q('#thread-search').hidden && document.activeElement === q('#ts-input'), 2000, 'F opens Search chat');
      ok(tabKey(q('#ts-input')) && document.activeElement === q('#ts-input'), 'search field keeps focus');
      key(q('#ts-input'), 'Escape');
      ok(q('#thread-search').hidden, 'closed');
      ok(q('#help-dialog').textContent.indexOf('Search the open chat') !== -1, 'help lists F');
    });
  }

  async function wave2Desktop() {
    await step('typography: a clear heading scale, h1 rule, list rhythm, callouts, code pills, table rows', async () => {
      q('[data-tab="chats"]').click();
      await openConvByTitle('Codex');
      const body = await until(() => qa('#messages .msg-body').find((b) => q('.md-h1', b)), 4000, 'release plan');
      const fs = (el) => parseFloat(getComputedStyle(el).fontSize);
      const base = fs(body);
      const [h1, h2, h3, h4] = ['.md-h1', '.md-h2', '.md-h3', '.md-h4'].map((s) => q(s, body));
      ok(h1.tagName === 'H3' && h2.tagName === 'H4' && h3.tagName === 'H5' && h4.tagName === 'H6', 'rendered one level down');
      const ratio = (el) => Math.round(100 * fs(el) / base) / 100;
      ok(ratio(h1) === 1.36 && ratio(h2) === 1.18 && ratio(h3) === 1.04 && ratio(h4) === 0.92,
        `scale ${ratio(h1)} ${ratio(h2)} ${ratio(h3)} ${ratio(h4)}`);
      ok(['740', '700', '660', '650'].join() === [h1, h2, h3, h4].map((e) => getComputedStyle(e).fontWeight).join(), 'weights');
      ok(getComputedStyle(h1).borderBottomStyle === 'solid' && getComputedStyle(h1).borderBottomWidth === '1px', 'h1 hairline');
      ok(getComputedStyle(h4).color === getComputedStyle(q('.conv-excerpt')).color, 'h4 is muted');
      const li = q('.md-list li', body);
      ok(Math.abs(parseFloat(getComputedStyle(li).marginTop) / fs(li) - 0.25) < 0.02, 'list item breathing room');
      const p = q('.md-p', body);
      ok(Math.abs(parseFloat(getComputedStyle(p).marginBottom) / fs(p) - 0.6) < 0.02, 'paragraph spacing');
      const calls = qa('.md-callout', body);
      ok(calls.length === 3 && calls.every((c) => c.getAttribute('role') === 'note' && q('.md-callout-title svg', c)), 'three callouts');
      ok(calls.map((c) => q('.md-callout-title', c).textContent).join() === 'Tip,Warning,Caution', 'labels');
      ok(new Set(calls.map((c) => getComputedStyle(c).borderLeftColor)).size === 3, 'each kind has its own accent');
      ok(calls.every((c) => getComputedStyle(c).borderLeftWidth === '3px' && getComputedStyle(c).backgroundColor !== 'rgba(0, 0, 0, 0)'),
        'bar and wash');
      ok(getComputedStyle(q('.md-table th', body)).fontWeight === '650', 'table header weight');
      const rows = qa('.md-table tbody tr', body);
      ok(getComputedStyle(rows[1].cells[0]).backgroundColor !== getComputedStyle(rows[0].cells[0]).backgroundColor, 'row banding');
      const code = q('.md-p .md-code', body);
      ok(getComputedStyle(code).borderTopStyle === 'solid' && parseFloat(getComputedStyle(code).borderTopLeftRadius) >= 4, 'code pill');
      await noCrossing('typography');
    });
    await step('question cards: an answered card loads read only; the open card validates and keeps focus through refreshes', async () => {
      const cards = await until(() => qa('#messages .md-q').length >= 2 && qa('#messages .md-q'), 4000, 'cards');
      const answered = cards.find((c) => c.classList.contains('is-answered'));
      ok(answered && q('.md-q-state', answered).textContent === 'Answered', 'answered state');
      ok(q('.md-q-answer', answered).textContent === 'Tomorrow morning', 'answer read back from the reply');
      ok(!q('button', answered) && !q('input', answered), 'read only');
      const card = cards.find((c) => c.classList.contains('is-active'));
      ok(card && q('.md-q-title', card).textContent === 'Release branch' && q('.md-q-meta', card).textContent === '3 questions', 'open card');
      ok(qa('.md-q-num', card).map((n) => n.textContent).join() === '1,2,3', 'numbered rows');
      const checks = qa('.md-q-opt[role="checkbox"]', card);
      ok(checks.find((b) => b.textContent === 'Unit tests').getAttribute('aria-checked') === 'true', 'default pick');
      q('.md-q-submit', card).click();
      ok(q('.md-q-row.is-invalid', card) && q('.md-q-error', card).textContent === 'Answer question 1.', 'required: ' + q('.md-q-error', card).textContent);
      ok(document.activeElement.closest('.md-q-row') === q('.md-q-row', card), 'focus goes to the first invalid question');
      const radios = qa('.md-q-opt[role="radio"]', card);
      ok(radios.filter((r) => r.tabIndex === 0).length === 1, 'one tab stop per radio group');
      radios[0].focus();
      key(radios[0], 'ArrowRight');
      ok(radios[1].getAttribute('aria-checked') === 'true' && document.activeElement === radios[1], 'arrows select');
      ok(!q('.md-q-row.is-invalid', card) && q('.md-q-error', card).textContent === '', 'the error clears');
      checks.find((b) => b.textContent === 'Lint').click();
      const note = q('.md-q-input[data-focus="note:text"]', card);
      typeIn(note, 'Rebase after the freeze', 6);
      await hook('say?handle=codex&text=' + encodeURIComponent('Still here.'));
      await until(() => q('#messages').textContent.indexOf('Still here.') !== -1, 5000, 'refresh');
      const again = q('#messages .md-q.is-active');
      ok(again === card, 'an unrelated message leaves the card mounted');
      const n2 = q('.md-q-input[data-focus="note:text"]', again);
      ok(n2 === note && n2.value === 'Rebase after the freeze' && document.activeElement === n2 && n2.selectionStart === 6, 'input, value, focus and caret kept');
      ok(qa('.md-q-opt[aria-checked="true"]', again).map((b) => b.textContent).join() === 'release/2.1,Unit tests,Lint', 'picks kept');
    });
    await step('question cards: Submit replies to the question with a Markdown summary; the card shows the confirmed answer', async () => {
      const card = q('#messages .md-q.is-active');
      const qid = Number(card.closest('[data-msg-id]').dataset.msgId);
      q('.md-q-submit', card).click();
      const done = await until(() => q(`#messages [data-msg-id="${qid}"] .md-q.is-answered`), 5000, 'confirmed answer');
      ok(q('.md-q-state', done).textContent === 'Answered', 'state');
      ok(qa('.md-q-answer', done).map((a) => a.textContent).join('|') === 'release/2.1|Unit tests, Lint|Rebase after the freeze', 'summary');
      const msgs = (await api('GET', `/api/v1/conversations/${convId('Codex')}/messages?limit=300`)).data.messages;
      const reply = msgs.filter((m) => m.reply_to && m.reply_to.id === qid).pop();
      ok(reply && reply.sender.kind === 'owner', 'reply_to the question');
      ok(reply.body === '**Answers: Release branch**\n- **Rebase onto which branch?** release/2.1\n- **Run which checks first?** Unit tests, Lint'
        + '\n- **Note for the changelog:** Rebase after the freeze', 'markdown ' + JSON.stringify(reply.body));
      ok((await requests(`/api/v1/messages/${qid}/reply`, 'POST')).length === 1, 'one reply request');
      ok(qa('#messages .quote').every((x) => x.textContent.indexOf('```') === -1 && x.textContent.indexOf('"questions"') === -1), 'quotes stay plain');
    });
    await step('question cards: malformed JSON stays a literal code block', async () => {
      await hook('say?handle=codex&text=' + encodeURIComponent('```lyra-questions\n{"questions": [oops\n```'));
      const wrap = await until(() => qa('#messages .md-code-wrap').find((w) => q('.md-code-lang', w).textContent === 'lyra-questions'), 4000, 'code');
      ok(q('code', wrap).textContent === '{"questions": [oops', 'literal JSON');
    });
    await step('presence: a detached agent gets a hollow amber ring and a detached pill, never green', async () => {
      const iris = await until(() => qa('#roster .agent').find((a) => q('.agent-name', a) && q('.agent-name', a).textContent === 'Iris'), 4000, 'Iris');
      const pill = q('.pill[data-status="detached"]', iris);
      ok(pill && pill.classList.contains('detached') && pill.textContent === 'detached', 'detached pill');
      const dot = q('.avatar-status', iris);
      ok(dot.classList.contains('is-detached') && !dot.classList.contains('is-on'), 'hollow dot');
      const okColor = getComputedStyle(q('#live')).color;           // --ok while the stream is live
      ok(getComputedStyle(dot).boxShadow.indexOf('inset') !== -1 && getComputedStyle(dot).backgroundColor !== okColor, 'ring, never green');
      ok(getComputedStyle(pill).color !== okColor && getComputedStyle(pill).backgroundColor === 'rgba(0, 0, 0, 0)', 'outlined amber pill');
      const b = await board();
      const a = b.agents.find((x) => x.handle === 'iris');
      ok(a.presence.effective_status === 'detached' && a.presence.online === false, 'server derives detached');
      const online = b.agents.filter((x) => x.status === 'admitted' && x.presence.online).length;
      ok(q('#agents-count').textContent.indexOf(online + '/') === 0, 'not counted online: ' + q('#agents-count').textContent);
    });
    await step('control plane: the drawer shows wake method, target and consumer; Wake confirms with a toast', async () => {
      const id = await agentId('iris');
      if (agentMain('Iris').getAttribute('aria-expanded') !== 'true') agentMain('Iris').click();
      const drawer = await until(() => document.getElementById('agent-details-' + id), 3000, 'drawer');
      const kv = {};
      qa('dt', drawer).forEach((dt) => { kv[dt.textContent] = dt.nextElementSibling.textContent; });
      ok(kv.Wake === 'tmuxlyra:iris.0' && kv.Consumer.indexOf('inactive') === 0 && kv.Status.indexOf('detached') === 0, JSON.stringify(kv));
      q('.wake-btn', drawer).click();
      await until(() => toastSays('Wake signal sent to Iris through tmux.', 'is-ok'), 4000, 'toast');
      ok((await requests(`/api/v1/consul/agents/${id}/wake`, 'POST')).length === 1, 'POST /consul/agents/{id}/wake');
      await hook(`fail?path=/api/v1/consul/agents/${id}/wake&status=409&count=1`);
      q('.wake-btn', await until(() => document.getElementById('agent-details-' + id), 3000, 'drawer again')).click();
      await until(() => toastSays('Could not wake Iris: QA injected 409', 'is-bad'), 4000, 'error toast');
      ok(q('#toasts .toast.is-bad').getAttribute('role') === 'alert', 'errors are alerts');
      qa('#toasts .toast-close').forEach((x) => x.click());
      agentMain('Iris').click();
    });
    await step('conversations: project chats over their active task chats, with tiles, member counts and unread', async () => {
      const csp = await taskNamed('CSP style-src-attr');
      await hook(`group-say?handle=gem&conv=${csp.conversation_id}&text=` + encodeURIComponent('@owner Header list is ready for review.'));
      q('[data-tab="chats"]').click();
      await ensureConvTab('group');
      await until(() => group('group'), 3000, 'group section');
      ok(q('.conv-seg .seg-btn[data-conv-tab="group"]')?.getAttribute('aria-checked') === 'true', 'Projects tab active');
      const b = await board();
      const route = b.projects.find((p) => p.name === 'Route audit');
      const active = route.tasks.filter((t) => ['open', 'planning', 'in_progress', 'in_review', 'blocked'].includes(t.status));
      const liveProjects = b.projects.filter((p) => p.status === 'active');
      ok(qa('.conv-row[data-kind="project"]', group('group')).length === liveProjects.length, 'one top-level row per active project');
      ok(!q('.pager', group('group')), 'two projects fit one page');
      // Level 1: the project whose task just spoke comes first, collapsed, with an unread dot on its toggle.
      const proj = await until(() => qa('.conv-row', group('group'))[0] && q('.conv-title span', qa('.conv-row', group('group'))[0]).textContent === 'Route audit'
        && qa('.conv-row', group('group'))[0], 4000, 'busiest project first');
      const exp = q('.conv-expand', proj);
      if (exp.getAttribute('aria-expanded') === 'true') { exp.click(); await wait(50); }
      const toggle = await until(() => q('.conv-row[data-conv-id="' + route.conversation_id + '"] .conv-expand.has-unread', group('group')),
        4000, 'mention reflected in the collapsed project');
      ok(toggle.getAttribute('aria-expanded') === 'false' && q('.conv-expand-n', toggle).textContent === String(active.length),
        `collapsed (${toggle.getAttribute('aria-expanded')}), with the active task count (${q('.conv-expand-n', toggle).textContent} of ${active.length})`);
      ok(toggle.classList.contains('has-unread') && toggle.getAttribute('aria-label').indexOf('unread') !== -1, 'unread inside a collapsed project');
      ok(!qa('.conv-row.is-child', group('group')).length, 'task chats hidden while collapsed');
      // Level 2 by the chevron: the active task chats only (done and cancelled leave the list), busiest first.
      toggle.click();
      const kids = await until(() => qa('.conv-kids .conv-row', group('group')).length && qa('.conv-kids .conv-row', group('group')), 2000, 'expanded');
      ok(kids.length === active.length && kids.every((r) => r.classList.contains('is-child') && q('.task-badge', r)), 'active tasks under it');
      const top = kids[0];
      ok(q('.conv-title span', top).textContent === 'CSP style-src-attr' && top.classList.contains('unread')
        && q('.conv-excerpt', top).textContent.indexOf('Gem: ') === 0, 'busiest task first, unread');
      ok(!kids.some((r) => ['Segment-wise static path checks', 'Port the legacy migration script'].includes(q('.conv-title span', r).textContent)),
        'finished tasks are not listed');
      const note = q('.conv-elsewhere', group('group'));
      ok(note && q('.conv-elsewhere-label', note).textContent === 'Paused or finished work' && q('.conv-elsewhere-n', note).textContent === '2'
        && note.getAttribute('aria-label') === '2 chats of paused or finished work. Open Projects', 'note: ' + (note && note.textContent));
      const box = note.getBoundingClientRect();
      ok(box.height < 48 && Math.abs(q('.conv-elsewhere-label', note).getBoundingClientRect().left
        - q('.conv-title', q('.conv-row[data-kind="project"]', group('group'))).getBoundingClientRect().left) < 1.5,
        'one line, its label aligned with the chat titles above');
      ok(state().expandedProjectIds.includes(route.id), 'expanded state is kept in the view');
      // Middle-click on a desktop conversation row opens it in a background tab without switching chats (Task #178).
      const main = q('.conv-main', q('.conv-row[data-kind="project"]', group('group')));
      const opened = q('#conv-header .who-name') ? q('#conv-header .who-name').textContent : '';
      main.dispatchEvent(new MouseEvent('mousedown', { button: 1, bubbles: true, cancelable: true }));
      main.dispatchEvent(new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true }));
      await until(() => !q('#chat-tabs').hidden && q(`#chat-tabs .chat-tab[data-tab-key="conv:${route.conversation_id}"]`), 2000, 'middle-click opens background tab');
      ok((q('#conv-header .who-name') ? q('#conv-header .who-name').textContent : '') === opened, 'middle-click did not open the chat');
      q(`#chat-tabs .chat-tab[data-tab-key="conv:${route.conversation_id}"] .chat-tab-close`).click();
      await until(() => q('#chat-tabs').hidden, 2000, 'closing background tab hides strip');
      // Arrow keys work like a tree: left closes, right opens.
      key(q('.conv-main', q('.conv-row[data-kind="project"]', group('group'))), 'ArrowLeft');
      await until(() => !qa('.conv-row.is-child', group('group')).length, 2000, 'ArrowLeft collapses');
      key(q('.conv-main', q('.conv-row[data-kind="project"]', group('group'))), 'ArrowRight');
      await until(() => qa('.conv-row.is-child', group('group')).length === active.length, 2000, 'ArrowRight expands');
      const rows = qa('.conv-row', group('group'));
      ok(rows.every((r) => r.classList.contains('is-group') && (r.dataset.kind === 'project'
        ? q('.conv-main > .avatar.is-square', r) && !q('.group-tile', r) : q('.task-badge', r))), 'tiles');
      ok(rows.some((r) => r.dataset.kind === 'project'), 'project rows (their avatar, Task #24)');
      const quiet = rows.find((r) => q('.conv-members', r));
      ok(quiet && /^\d+$/.test(q('.conv-members', quiet).textContent) && q('.conv-members', quiet).getAttribute('aria-label').indexOf('member') !== -1,
        'member count');
      const taskUnread = Number(q('.count-badge[aria-label$=" unread"]', top).textContent);
      ok(taskUnread > 0 && Number(q('#tab-unread').textContent) >= taskUnread, 'group unread counts for the owner');
      await noCrossing('group list');
    });
    await step('conversations: right-click hides a task or project chat; opening it from Projects brings it back', async () => {
      const row = () => qa('.conv-row', group('group')).find((r) => q('.conv-title span', r).textContent === 'Write QA checklist');
      const target = await until(row, 2000, 'task row');
      const main = q('.conv-main', target);
      ok(main.getAttribute('aria-haspopup') === 'menu', 'task rows have a menu');
      main.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 120, clientY: 200 }));
      const menu = await until(() => !q('#conv-menu').hidden && q('#conv-menu'), 2000, 'menu');
      ok(!q('.ctx-section[aria-label^="Agent DMs"]', menu) && q('[data-act="project"]', menu) &&
        qa('[role="menuitemcheckbox"]', menu).length === 1, 'group notification switch and a way to the project');
      q('[data-act="hide"]', menu).click();
      await until(() => !row() && q('#conv-menu').hidden, 2000, 'hidden');
      const b = await board();
      const qaTask = b.projects.find((p) => p.name === 'Route audit').tasks.find((t) => t.title === 'Write QA checklist');
      ok(state().hiddenConvIds.includes(qaTask.conversation_id), 'hidden ids persist');
      // Project rows: the menu offers the task chats too, and hiding the project hides its tasks.
      const proj = q('.conv-row[data-kind="project"]', group('group'));
      key(q('.conv-main', proj), 'F10', { shiftKey: true });
      const m2 = await until(() => !q('#conv-menu').hidden && q('#conv-menu [data-act="expand"]'), 2000, 'project menu');
      ok(m2.textContent.indexOf('task chats') !== -1, 'expand item: ' + m2.textContent);
      // "Open in Projects" goes to the project; its task chat button restores the hidden chat.
      q('#conv-menu [data-act="project"]').click();
      const task = await until(() => q('[data-tab="projects"]').classList.contains('active')
        && qa('.task').find((t) => q('.task-title', t).textContent === 'Write QA checklist'), 3000, 'project detail');
      q('.task-chat', task).click();
      await until(() => q('#conv-header .who-name span') && q('#conv-header .who-name span').textContent === 'Write QA checklist', 3000, 'task chat');
      q('[data-tab="chats"]').click();
      await until(() => row(), 3000, 'restored under its project');
      ok(!state().hiddenConvIds.includes(qaTask.conversation_id), 'no longer hidden');
      ok(row().classList.contains('active') && row().closest('.conv-kids'), 'listed and current, under its project');
      // Pin one task chat first: a pinned child stays in Pinned when its project is hidden.
      const pinned = qaTask.conversation_id;
      q('.conv-pin', row()).click();
      await until(() => q(`.conv-group[data-group="pinned"] .conv-row[data-conv-id="${pinned}"]`), 2000, 'task chat pinned');
      // Hiding the project hides its task chats with it: no stray row for the open one, and x never reaches them.
      const route = b.projects.find((p) => p.name === 'Route audit');
      const kidIds = route.tasks.map((t) => String(t.conversation_id)).filter((id) => id !== String(pinned));
      const projMain = q('.conv-main', q('.conv-row[data-kind="project"]', group('group')));
      projMain.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 120, clientY: 200 }));
      await until(() => !q('#conv-menu').hidden, 2000, 'project menu');
      q('#conv-menu [data-act="hide"]').click();
      await until(() => state().hiddenConvIds.includes(route.conversation_id), 2000, 'project hidden');
      ok(!qa('.conv-row', group('group')).some((r) => kidIds.includes(r.dataset.convId)), 'no task chat of the hidden project is listed');
      for (let i = 0; i < 3; i++) {
        key(document.body, 'X', { shiftKey: true });
        await wait(250);
        const cur = q('.conv-row.active');
        ok(!cur || !kidIds.includes(cur.dataset.convId), 'x skips task chats of the hidden project');
      }
      ok(state().hiddenConvIds.includes(route.conversation_id), 'x never unhides the project');
      // Opening the pinned child from Pinned leaves the project hidden.
      const pinRow = q(`.conv-group[data-group="pinned"] .conv-row[data-conv-id="${pinned}"]`);
      ok(pinRow, 'the pinned child stays in Pinned');
      q('.conv-main', pinRow).click();
      await until(() => q('#conv-header .who-name span') && q('#conv-header .who-name span').textContent === 'Write QA checklist', 3000, 'pinned child open');
      await wait(150);
      ok(state().hiddenConvIds.includes(route.conversation_id), 'opening a pinned child does not unhide its project');
      q('.conv-pin', q(`.conv-group[data-group="pinned"] .conv-row[data-conv-id="${pinned}"]`)).click();
      await until(() => !q(`.conv-row[data-conv-id="${pinned}"]`), 2000, 'unpinned: hidden with its project again');
      // Opening the project chat explicitly (here from Projects) brings it and its tasks back.
      q('[data-tab="projects"]').click();
      const pc = await until(() => qa('#projects .chat-btn').find((x) => (x.getAttribute('aria-label') || '').indexOf('Route audit project') !== -1),
        3000, 'the Route audit project chat button');
      pc.click();
      await until(() => !state().hiddenConvIds.includes(route.conversation_id), 3000, 'project restored');
      q('[data-tab="chats"]').click();
      await noCrossing('hide and restore');
    });
    await step('group chat: header, per-recipient delivery badges, mention highlights, routing hint', async () => {
      await openGroup('CSP style-src-attr');
      const task = await taskNamed('CSP style-src-attr');
      const hBadge = q('#conv-header .task-badge-btn .task-badge');
      ok(hBadge && q('.tb-num', hBadge).textContent === `#${task.id}` && !q('#conv-header .who-sub') &&
        q('#conv-header .group-stack'), 'desktop task badge without who-sub and with member access');
      ok(q('#conv-header .tag-group').textContent === 'Task', 'kind tag');
      const first = qa('#messages .msg.mine').find((m) => q('.dlv', m));
      ok(qa('.dlv', first).map((d) => d.dataset.handle + ':' + d.dataset.state).join(' ') === 'gem:delivered dario:failed', 'badges');
      const failed = q('.dlv[data-state="failed"]', first);
      ok(failed.classList.contains('is-bad') && failed.dataset.tip.indexOf('connector restarted during handoff') !== -1, 'failed badge and reason');
      ok(q('.dlv[data-state="delivered"]', first).textContent === '@gemdelivered', 'delivered badge');
      ok(qa('.md-mention', first).map((s) => s.textContent).join(' ') === '@gem @dario', 'mentions highlighted');
      const route = q('#compose-route');
      ok(!route.hidden && route.dataset.route === 'leader' && route.textContent === 'Default:@dario', 'routing hint ' + route.textContent);
      ok(q('#compose-mode').hidden && q('#compose-mode-static').hidden, 'no delivery control in groups');
      await noCrossing('group chat');
    });
    await step('group chat: @mention autocomplete lists admitted agent members and is keyboard driven', async () => {
      const body = q('#compose-body');
      typeIn(body, 'Status @');
      await until(() => !q('#mention-list').hidden, 2000, 'list');
      const handles = () => qa('#mention-list .mention-item').map((i) => i.dataset.handle).join();
      const sel = () => q('#mention-list [aria-selected="true"]').dataset.handle;
      ok(handles() === 'dario,gem', 'members only: ' + handles());
      ok(body.getAttribute('aria-activedescendant') === 'mention-opt-0' && q('#mention-list').getAttribute('role') === 'listbox', 'aria');
      ok(q('#mention-list .mention-tag').textContent === 'leader', 'leader tagged');
      key(body, 'ArrowDown'); ok(sel() === 'gem', 'down');
      key(body, 'ArrowDown'); ok(sel() === 'dario', 'wraps');
      key(body, 'ArrowUp'); ok(sel() === 'gem', 'up');
      key(body, 'Escape'); ok(q('#mention-list').hidden, 'Escape closes');
      typeIn(body, 'Status @g');
      ok(handles() === 'gem', 'filtered');
      key(body, 'Tab');
      ok(body.value === 'Status @gem ' && q('#mention-list').hidden, 'Tab inserts ' + JSON.stringify(body.value));
      ok(q('#compose-route').textContent === 'To:@gem', 'the hint follows the mention');
      typeIn(body, 'Ping @da');
      key(body, 'Enter');
      ok(body.value === 'Ping @dario ', 'Enter inserts');
      typeIn(body, 'Ping @kimi please');
      ok(q('#mention-list').hidden && q('#compose-route').dataset.route === 'none'
        && q('#compose-route .route-unknown').textContent === '@kimi not in this chat', 'non-members are never routed');
      typeIn(body, '');
    });
    await step('group chat: Send posts to the conversation; recipients show as waiting; no mention goes to the leader', async () => {
      const cid = q('.conv-row.active').dataset.convId;
      typeIn(q('#compose-body'), '@gem please run the header check again');
      q('#composer').requestSubmit();
      await until(() => qa('#messages .msg.mine').some((m) => m.textContent.indexOf('please run the header check again') !== -1
        && q('.dlv[data-handle="gem"][data-state="waiting"]', m)), 5000, 'waiting badge');
      ok((await requests(`/api/v1/conversations/${cid}/messages`, 'POST')).length === 1, 'POST /conversations/{cid}/messages');
      ok(q('#compose-body').value === '', 'composer cleared');
      typeIn(q('#compose-body'), 'No mention goes to the leader');
      q('#composer').requestSubmit();
      await until(() => qa('#messages .msg.mine').some((m) => m.textContent.indexOf('No mention goes to the leader') !== -1
        && q('.dlv[data-handle="dario"]', m)), 5000, 'leader delivery');
    });
    await step('group chat: a question card answer replies with an @mention of the asking agent', async () => {
      const card = await until(() => q('#messages .md-q.is-active'), 3000, 'card');
      const qid = card.closest('[data-msg-id]').dataset.msgId;
      qa('.md-q-opt', card).find((b) => b.textContent === 'Staging').click();
      q('.md-q-opt.is-other', card).click();
      ok(document.activeElement === q('.md-q-other', card) && !q('.md-q-other', card).hidden, 'Other opens its input');
      typeIn(q('.md-q-other', card), 'Monthly digest');
      q('.md-q-submit', card).click();
      await until(() => q(`#messages [data-msg-id="${qid}"] .md-q.is-answered`), 5000, 'confirmed answer');
      const msgs = (await api('GET', `/api/v1/conversations/${q('.conv-row.active').dataset.convId}/messages?limit=300`)).data.messages;
      const reply = msgs.filter((m) => m.reply_to && String(m.reply_to.id) === qid).pop();
      ok(reply && reply.body.indexOf('@gem **Answers: CSP rollout**\n- **Where should the new policy apply first?** Staging\n'
        + '- **Which reports do you want?** Monthly digest') === 0, 'mention first: ' + (reply && JSON.stringify(reply.body)));
      ok(reply.deliveries.length === 1 && reply.deliveries[0].handle === 'gem', 'routed to the asking agent only');
    });
    await step('projects: chat buttons and middle-click open project and task chats; the leader is tagged', async () => {
      q('[data-tab="projects"]').click();
      const card = await until(() => qa('.proj-card').find((c) => c.textContent.indexOf('Route audit') !== -1), 3000, 'card');
      const chat = q('.proj-chat', card);
      ok(chat && chat.getAttribute('aria-label').indexOf('Open the Route audit project chat') === 0, 'card chat button');
      chat.click();
      await until(() => q('#conv-header .who-sub')?.textContent.startsWith(`Project #${card.dataset.projectId}, managed by Dario,`),
        3000, 'project chat');
      q('[data-tab="projects"]').click();
      qa('.proj-card').find((c) => c.textContent.indexOf('Route audit') !== -1).click();
      const row = await until(() => qa('.task').find((t) => q('.task-title', t).textContent === 'Write QA checklist'), 3000, 'task');
      ok(q('.task-person.is-lead .lead-tag', row).textContent === 'Lead', 'lead tag');
      const csp = qa('.task').find((t) => q('.task-title', t).textContent === 'CSP style-src-attr');
      ok(q('.task-person', csp).classList.contains('is-lead')
        && q('.task-person.is-lead button', csp).getAttribute('aria-label').indexOf('Dario leads this task') === 0, 'the leader comes first');
      middle(row);
      await until(() => q('#conv-header .who-name span') && q('#conv-header .who-name span').textContent === 'Write QA checklist', 3000,
        'task chat by middle-click');
      q('[data-tab="projects"]').click();
      q('.task-chat', qa('.task').find((t) => q('.task-title', t).textContent === 'CSP style-src-attr')).click();
      await until(() => q('#conv-header .who-name span').textContent === 'CSP style-src-attr', 3000, 'task chat button');
      q('[data-tab="projects"]').click();
      await noCrossing('projects with chat buttons');
    });
    await step('tasks: the leader selector offers the assignees and saves leader_principal_id', async () => {
      const row = await until(() => qa('.task').find((t) => q('.task-title', t).textContent === 'CSP style-src-attr'), 3000, 'task');
      qa('button', row).find((b) => b.textContent === 'Edit').click();
      await until(() => q('#task-dialog').open, 2000, 'dialog');
      const chip = name => qa('#tf-assignees .member-chip').find(c => q('.pick-name', c).textContent === name);
      const offer = name => qa('#tf-assignees .member-grid .pick').find(b => q('.pick-name', b).textContent === name);
      ok(chip('Dario') && chip('Gem') && q('.lead-radio', chip('Dario')).getAttribute('aria-checked') === 'true',
        'saved assignees and leader');
      q('.chip-remove', chip('Dario')).click();
      ok(q('#tf-submit').disabled && chip('Gem'), 'an edited task needs an explicit replacement');
      q('.chip-remove', chip('Gem')).click();
      ok(q('#tf-submit').disabled && !q('#tf-assignees .member-chip'), 'no assignees, no leader');
      offer('Dario').click();
      offer('Gem').click();
      const gem = await agentId('gem');
      q('.lead-radio', chip('Gem')).click();
      q('#task-form').requestSubmit();
      await until(() => !q('#task-dialog').open, 3000, 'saved');
      ok((await taskNamed('CSP style-src-attr')).leader_principal_id === gem, 'leader saved');
      await until(() => {
        const r = qa('.task').find((t) => q('.task-title', t).textContent === 'CSP style-src-attr');
        return r && q('.task-person.is-lead button', r).getAttribute('aria-label').indexOf('Gem leads this task') === 0;
      }, 3000, 'the badge follows');
    });
    await step('senate: Agent control lists each admitted agent with wake method, consumer and Wake', async () => {
      q('[data-tab="senate"]').click();
      if (q('#senate-tab-governance').getAttribute('aria-selected') !== 'true') q('#senate-tab-governance').click();
      const b = await board();
      const rows = await until(() => qa('#senate-control .control-row').length && qa('#senate-control .control-row'), 3000, 'rows');
      ok(rows.length === b.agents.filter((a) => a.status === 'admitted').length, 'one row per admitted agent');
      const iris = rows.find((r) => r.textContent.indexOf('@iris') !== -1);
      ok(q('.pill.detached', iris) && q('.wake-target', iris).textContent === 'lyra:iris.0' && q('.consumer.is-off', iris), 'Iris row');
      const dario = rows.find((r) => r.textContent.indexOf('@dario') !== -1);
      ok(q('.wake-kind', dario).textContent === 'Claim wait', 'claim wait');
      q('.wake-btn', dario).click();
      await until(() => toastSays('Wake signal sent to Dario through Claim wait.', 'is-ok'), 4000, 'toast');
      await noCrossing('agent control');
    });
    await step('servers: the Servers tab draws an offline map; pins sync with the list; filters narrow both', async () => {
      ok(qa('.senate-tab').map((t) => t.textContent).join() === 'Governance,Servers' && !q('#senate-tab-servers').hidden, 'tabs');
      q('#senate-tab-servers').click();
      await until(() => !q('#senate-servers').hidden && q('#senate-governance').hidden && qa('.wmap-pin').length === 5, 3000, 'map');
      ok(state().senateTab === 'servers' && q('#senate-tab-servers').getAttribute('aria-selected') === 'true', 'tab persisted');
      ok(q('.wmap-land').getAttribute('d').length > 2000 && q('.wmap-land').getAttribute('fill-rule') === 'evenodd', 'outlines');
      ok(!qa('#servers-map [href], #servers-map [src], #servers-map image, #servers-map img, #servers-map foreignObject').length,
        'no tiles or external references');
      ok(q('.servers-unplaced').textContent.indexOf('1 node has no coordinates') === 0, 'unplaced note');
      ok(qa('.server-row').length === 6 && q('#servers-count').textContent === '6 nodes, 3 active', q('#servers-count').textContent);
      const map = q('.wmap').getBoundingClientRect();
      const at = (name) => { const r = q(`.wmap-pin[aria-label^="${name}"]`).getBoundingClientRect();
        return [(r.left + r.width / 2 - map.left) / map.width, (r.top + r.height / 2 - map.top) / map.height]; };
      const [x, y] = at('Aurora edge');
      ok(Math.abs(x - (103.82 + 180) / 360) < 0.01 && Math.abs(y - (84 - 1.35) / 142) < 0.01, `equirectangular ${x}, ${y}`);
      ok(at('Dune archive')[1] > at('Aurora edge')[1] && at('Cedar build')[0] < at('Boreal relay')[0], 'south below, west left');
      ok(q('.wmap-pin[aria-label^="Cedar build"]').classList.contains('is-maintenance')
        && q('.wmap-pin[aria-label^="Dune archive"]').classList.contains('is-offline')
        && q('.wmap-pin[aria-label^="Ember lab"]').classList.contains('is-retired'), 'status pins');
      q('.wmap-pin[aria-label^="Aurora edge"]').click();
      await until(() => q('.server-row.is-selected') && q('.server-row.is-selected').textContent.indexOf('Aurora edge') !== -1, 2000, 'map selects the row');
      ok(q('.wmap-pin[aria-label^="Aurora edge"]').getAttribute('aria-pressed') === 'true'
        && q('#servers-detail .sv-detail-name').textContent === 'Aurora edge', 'detail');
      ok(['203.0.113.10', '1.35° N, 103.82° E', 'Edge relay for the APAC agents'].every((t) => q('#servers-detail').textContent.indexOf(t) !== -1), 'fields');
      const boreal = qa('.server-row').find((r) => r.textContent.indexOf('Boreal relay') !== -1);
      boreal.dispatchEvent(new PointerEvent('pointerenter'));
      ok(q('.wmap-pin[aria-label^="Boreal relay"]').classList.contains('is-hover'), 'row hover lights its pin');
      boreal.dispatchEvent(new PointerEvent('pointerleave'));
      boreal.click();
      ok(q('.wmap-pin[aria-label^="Boreal relay"]').classList.contains('is-selected'), 'row selects its pin');
      const filter = q('#servers-filter');
      typeIn(filter, 'sydney');
      ok(qa('.server-row').length === 1 && qa('.wmap-pin').length === 1, 'text filter narrows the list and the map');
      typeIn(filter, '');
      qa('#servers-status .filter').find((f) => f.dataset.status === 'maintenance').click();
      ok(qa('.server-row').length === 1 && qa('.server-row')[0].textContent.indexOf('Cedar build') !== -1, 'status filter');
      qa('#servers-status .filter').find((f) => f.dataset.status === 'all').click();
      await noCrossing('servers');
    });
    await step('servers: add with validation, edit, refuse a duplicate slug, delete', async () => {
      const set = (id, v) => { q('#' + id).value = v; };
      q('#server-add').click();
      await until(() => q('#server-dialog').open, 2000, 'dialog');
      ok(document.activeElement === q('#sv-name') && q('#server-dialog-title').textContent === 'Add server', 'add dialog');
      q('#server-form').requestSubmit();
      ok(q('#sv-name').getAttribute('aria-invalid') === 'true' && q('#sv-slug').getAttribute('aria-invalid') === 'true'
        && q('#sv-error').textContent.indexOf('Enter a name.') !== -1, 'required fields');
      set('sv-name', 'Gale probe'); set('sv-slug', 'Gale-HEL-01'); set('sv-city', 'Helsinki'); set('sv-lat', '95'); set('sv-lon', '24.94');
      set('sv-address', '198.51.100.99');
      q('#server-form').requestSubmit();
      ok(q('#sv-lat').getAttribute('aria-invalid') === 'true' && q('#sv-error').textContent.indexOf('Latitude runs from -90 to 90.') !== -1, 'latitude');
      set('sv-lat', '60.17');
      q('#server-form').requestSubmit();
      await until(() => !q('#server-dialog').open, 3000, 'saved');
      await until(() => qa('.wmap-pin').length === 6 && q('.server-row.is-selected')
        && q('.server-row.is-selected').textContent.indexOf('Gale probe') !== -1, 3000, 'pin and selection');
      ok(toastSays('Added Gale probe.', 'is-ok') && q('.server-row.is-selected .sv-slug').textContent === 'gale-hel-01', 'toast, slug lowercased');
      qa('#servers-detail button').find((b) => b.textContent === 'Edit server').click();
      await until(() => q('#server-dialog').open && q('#sv-name').value === 'Gale probe' && q('#sv-lat').value === '60.17', 2000, 'edit dialog');
      q('#sv-status').value = 'maintenance';
      q('#server-form').requestSubmit();
      await until(() => q('.wmap-pin[aria-label^="Gale probe"]') && q('.wmap-pin[aria-label^="Gale probe"]').classList.contains('is-maintenance'),
        3000, 'status follows to the pin');
      await hook('expect?path=/api/v1/servers');
      q('#server-add').click();
      await until(() => q('#server-dialog').open, 2000, 'dialog');
      set('sv-name', 'Copy'); set('sv-slug', 'aurora-sg-01');
      q('#server-form').requestSubmit();
      await until(() => q('#sv-error').textContent === 'A server with this slug already exists. Choose another slug.', 3000, '409');
      q('#server-dialog').close();
      qa('#servers-detail button').find((b) => b.textContent === 'Delete').click();
      await until(() => qa('.wmap-pin').length === 5 && !qa('.server-row').some((r) => r.textContent.indexOf('Gale probe') !== -1), 3000, 'deleted');
      ok(q('#servers-detail .servers-hint') && toastSays('Deleted Gale probe.', 'is-ok'), 'selection cleared');
    });
    await step('servers: a 403 from /servers hides the tab cleanly; it returns when allowed', async () => {
      const node = (await api('GET', '/api/v1/servers')).data.servers.find((n) => n.slug === 'dune-syd-01');
      await hook('fail?path=/api/v1/servers&status=403&count=1');
      await api('PATCH', `/api/v1/servers/${node.id}`, { notes: 'Probe touch' });       // a server event makes the board re-read
      await until(() => q('#senate-tab-servers').hidden && !q('#senate-governance').hidden && q('#senate-servers').hidden, 4000, 'hidden on 403');
      ok(q('#senate-tab-governance').getAttribute('aria-selected') === 'true', 'governance selected');
      await api('PATCH', `/api/v1/servers/${node.id}`, { notes: 'Probe touch again' });
      await until(() => !q('#senate-tab-servers').hidden && !q('#senate-servers').hidden, 4000, 'back when allowed');
      q('#senate-tab-servers').focus();
      key(q('#senate-tab-servers'), 'ArrowLeft');
      ok(q('#senate-tab-governance').getAttribute('aria-selected') === 'true' && document.activeElement === q('#senate-tab-governance'), 'arrow keys');
    });
  }

  async function desktop() {
    await step('boot: board renders agents and conversations', async () => {
      await until(() => !q('#main').hidden && qa('#roster .agent').length >= 6 && qa('.conv-row').length >= 5, 8000, 'board');
    });
    await step('brand: gold-graphite Fu logo, yellow wordmark, SVG favicon', async () => {
      ok(q('.brand .lyra-logo') && qa('.brand .lyra-logo .lyra-yao-gold').length === 6 &&
        qa('.brand .lyra-logo .lyra-yao-grey').length === 5 && q('.brand .lyra-logo stop[stop-color="#facc15"]'), 'logo');
      const link = q('link[rel="icon"]');
      ok(link && /^\/static\/favicon\.svg(?:\?v=[0-9a-f]{8})?$/.test(link.getAttribute('href') || ''), 'favicon link');
      const r = await fetch('/static/favicon.svg');
      ok(r.ok && (r.headers.get('content-type') || '').indexOf('image/svg+xml') === 0, 'favicon served as SVG');
      const svgText = await r.text();
      ok(svgText.indexOf('#facc15') !== -1 && svgText.indexOf('width="24"') !== -1, 'favicon matches Fu mark');
    });
    await step('tabs: Senate replaces Admin & Senate; Agents tab hidden on desktop', async () => {
      ok(q('[data-tab="senate"]') && q('[data-tab="senate"]').textContent.trim() === 'Senate', 'Senate tab');
      ok(!q('[data-tab="admin-senate"]') && !q('[data-tab="usage"]') && !q('[data-tab="admin"]'), 'old tabs still present');
      ok(getComputedStyle(q('.tab-agents')).display === 'none', 'Agents tab visible on desktop');
    });
    await step('theme: toggle switches and persists Dark and Light', async () => {
      const t = q('#themeToggle');
      const before = t.getAttribute('aria-checked');
      t.click();
      await until(() => t.getAttribute('aria-checked') !== before, 2000, 'toggle');
      const want = t.getAttribute('aria-checked') === 'true' ? 'dark' : 'light';
      ok(document.documentElement.getAttribute('data-theme') === want, 'html data-theme');
      ok(JSON.parse(localStorage.getItem('lyra.ui.v2.state')).theme === want, 'persisted');
      const metas = qa('meta[name="theme-color"]').map((m) => m.getAttribute('content'));
      ok(metas.every((c) => c === (want === 'dark' ? '#18191c' : '#eef0f3')), 'theme-color ' + metas);
      t.click();
      await until(() => t.getAttribute('aria-checked') === before, 2000, 'toggle back');
    });
    await step('needs you: input, stalled, unconfirmed and offline mail, counted in the title', async () => {
      await until(() => !q('#needs').hidden && qa('#needs .needs-item').length === 5, 4000, 'two question cards and three agents');
      const rows = qa('#needs .needs-item');
      ok(rows.slice(0, 2).every(r => r.classList.contains('needs-question')), 'questions lead Needs you');
      ok(rows.slice(0, 2).map(r => q('.needs-name', r).textContent).join('|') === 'CSP rollout|Release branch', 'oldest question first');
      const kinds = rows.slice(2).map((n) => n.dataset.kinds).join(' ').split(' ');
      ['input', 'stalled', 'unconfirmed', 'offline'].forEach((k) => ok(kinds.includes(k), 'missing ' + k + ' in ' + kinds));
      ok(q('#needs .needs-item[data-kinds="stalled unconfirmed"] .needs-why').textContent ===
        'Stalled: busy with no activity; delivery unconfirmed: check and retry', 'merged reasons');
      ok(q('#needs-title').textContent === 'Needs you (5)', 'title counts cards and agents');
      const n = Number((document.title.match(/^\((\d+)\) Lyra$/) || [])[1]);
      ok(n === Number(q('#tab-unread').textContent) + rows.length, 'document title ' + document.title);
    });
    await step('agents: honest status chips, held pill, context bands, avatars', async () => {
      const chips = qa('#roster .agent .pill[data-status]').map((p) => p.dataset.status);
      ['needs_input', 'stalled', 'working', 'idle', 'offline'].forEach((k) => ok(chips.includes(k), 'chip ' + k + ' in ' + chips));
      ok(qa('#roster .pill.hold').length === 1, 'held pill');
      ok(q('#roster .ctx-ring.bad[data-pct="86"]') && q('#roster .ctx-ring.warn[data-pct="63"]') &&
        q('#roster .ctx-ring.mid[data-pct="41"]') && q('#roster .ctx-ring.ok[data-pct="12"]'), 'context bands');
      ok(q('#roster .avatar.has-image img.avatar-img'), 'Feishu image avatar');
      await until(() => q('#roster .avatar-img').complete && q('#roster .avatar-img').naturalWidth > 0, 4000, 'avatar image loaded');
    });
    await step('agents: row 1 has the context ring and model; row 2 says what each working agent is on', async () => {
      const agentRow = (name) => qa('#roster .agent').find((a) => q('.agent-name', a) && q('.agent-name', a).textContent === name);
      ok(!q('#roster .agent-handle'), 'no @handle in the rows');
      const gem = agentRow('Gem');
      ok(q('.agent-line1 .ctx-ring', gem) && q('.agent-line1 .agent-model', gem) && !q('.agent-line2 .ctx-ring', gem), 'ring and model on row 1');
      // Gem answered its task chat message (finished), so its open work is the owner's direct message.
      ok(q('.agent-line2 .pill[data-status="working"]', gem).textContent === 'replying', 'Gem replying');
      ok(q('.agent-work', gem).textContent === 'to Owner', 'Gem on: ' + (q('.agent-work', gem) || {}).textContent);
      const dario = agentRow('Dario');
      ok(q('.agent-line2 .pill', dario).textContent === 'replying' && q('.agent-work', dario).textContent === 'to Claude', 'Dario replying');
      ok(q('.pill[data-status="needs_input"]', agentRow('Kimi')) && q('.agent-work', agentRow('Kimi')).textContent === 'to Owner', 'Kimi');
      ok(!q('.agent-work', agentRow('Echo')), 'a stalled agent with no handoff this turn names nothing');
      // The work label is a control on top of the expand button: a real click on the label hits the label,
      // and a click on the name falls through to the button underneath.
      const at = (el) => { const r = el.getBoundingClientRect(); return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); };
      gem.scrollIntoView({ block: 'center' });
      await wait(60);
      ok(q('.agent-work', gem).tagName === 'BUTTON' && at(q('.agent-work', gem)) === q('.agent-work', gem),
        'the label takes its own clicks: ' + (at(q('.agent-work', gem)) || {}).className);
      ok(at(q('.agent-name', gem)) === q('.agent-main', gem), 'the name lets clicks through to the expand button');
    });
    await step('agents: rows follow conversation events (unread sync)', async () => {
      const row = () => qa('#roster .agent').find((a) => a.querySelector('.agent-name') && a.querySelector('.agent-name').textContent === 'Claude');
      await until(() => row().querySelector('.agent-extra').textContent.indexOf('1 unread') !== -1, 3000, 'unread shown');
      const id = convId('Claude');
      const msgs = (await api('GET', `/api/v1/conversations/${id}/messages?limit=300`)).data.messages;
      const r = await api('POST', `/api/v1/conversations/${id}/read`, { last_read_message_id: msgs[msgs.length - 1].id });
      ok(r.status === 200, 'read ' + r.status);
      await until(() => row().querySelector('.agent-extra').textContent.indexOf('unread') === -1, 4000, 'unread cleared by the event');
    });
    await step('agents: a conversation event and a board event in one batch still repaint unread', async () => {
      const row = () => qa('#roster .agent').find((a) => a.querySelector('.agent-name') && a.querySelector('.agent-name').textContent === 'Echo');
      await until(() => row().querySelector('.agent-extra').textContent.indexOf('unread') === -1, 3000, 'echo starts read');
      const say = await hook('say?handle=echo&text=' + encodeURIComponent('Unread from Echo'));
      ok(say.said, 'say');
      await until(() => row().querySelector('.agent-extra').textContent.indexOf('1 unread') !== -1, 4000, 'unread shown');
      const id = convId('Echo');
      const msgs = (await api('GET', `/api/v1/conversations/${id}/messages?limit=300`)).data.messages;
      // Same 200 ms batch: a conversation event (read cursor) and a board event (host alias).
      const [read, patch] = await Promise.all([
        api('POST', `/api/v1/conversations/${id}/read`, { last_read_message_id: msgs[msgs.length - 1].id }),
        api('PUT', '/api/v1/admin/hosts/mac-mini.local', { display_name: 'Lab Mac mini' })]);
      ok(read.status === 200 && patch.status === 200, 'calls ' + read.status + ' ' + patch.status);
      await until(() => row().querySelector('.agent-extra').textContent.indexOf('unread') === -1, 4000, 'unread cleared in the combined batch');
    });
    await step('agents: group switch is a radiogroup with roving tabindex', async () => {
      const m = q('.seg-btn[data-group="machine"]'); const pv = q('.seg-btn[data-group="provider"]');
      ok(m.tabIndex === 0 && pv.tabIndex === -1, 'roving tabindex');
      m.focus();
      key(m, 'ArrowDown');
      await until(() => q('.seg-btn[data-group="provider"]').getAttribute('aria-checked') === 'true', 2000, 'ArrowDown');
      ok(document.activeElement === q('.seg-btn[data-group="provider"]') && q('.seg-btn[data-group="provider"]').tabIndex === 0, 'focus moved');
      key(document.activeElement, 'ArrowUp');
      await until(() => q('.seg-btn[data-group="machine"]').getAttribute('aria-checked') === 'true', 2000, 'ArrowUp');
    });
    await step('quota alert: Show pool stays on the current tab on desktop', async () => {
      const before = state().activeTab;
      q('#quota-alert button').click();
      await until(() => q('.seg-btn[data-group="provider"]').getAttribute('aria-checked') === 'true', 2000, 'provider view');
      ok(state().activeTab === before, 'tab changed to ' + state().activeTab);
      q('.seg-btn[data-group="machine"]').click();
    });
    await step('agents: no Chat buttons; middle-click a row opens its chat; the row says so', async () => {
      ok(!q('.agent-chat') && !qa('#roster button').some((b) => b.textContent.trim() === 'Chat'), 'Chat buttons are gone');
      const gem = agentMain('Gem');
      ok(gem.dataset.tip.startsWith('@gem · Consul') && gem.dataset.tip.split('\n').pop() === 'Middle-click to chat', 'hint: ' + gem.dataset.tip);
      ok(middle(gem), 'mousedown default (autoscroll) prevented');
      await until(() => q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf('Gem') === 0, 3000, 'Gem chat opened');
      ok(gem.getAttribute('aria-expanded') === 'false', 'middle-click does not toggle the drawer');
      // The work label on top of the row keeps the row's secondary gestures (Task #22 review).
      ok(middle(agentMain('Kimi')), 'Kimi middle-click');
      await until(() => q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf('Kimi') === 0, 3000, 'Kimi chat opened');
      const label = q('.agent-work', agentMain('Gem').closest('.agent'));
      ok(label && middle(label), 'middle-click on the work label');
      await until(() => q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf('Gem') === 0, 3000, 'Gem chat from the label');
      ok(agentMain('Gem').getAttribute('aria-expanded') === 'false', 'the label middle-click does not toggle the drawer');
      const ctx = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 160, clientY: 300 });
      q('.agent-work', agentMain('Gem').closest('.agent')).dispatchEvent(ctx);
      await until(() => !q('#agent-menu').hidden, 2000, 'agent menu from the work label');
      ok(ctx.defaultPrevented, 'the browser menu is replaced');
      q('#agent-menu').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      await until(() => q('#agent-menu').hidden, 2000, 'agent menu closed');
      const disclosure = '[aria-controls="revoked-agents"]';
      if (q(disclosure).getAttribute('aria-expanded') === 'false') q(disclosure).click();
      const revoked = agentMain('Old helper');
      ok(revoked.dataset.tip.startsWith('@old') && !/Middle-click/.test(revoked.dataset.tip), 'no chat gesture for a revoked agent: ' + revoked.dataset.tip);
      q(disclosure).click();
    });
    await step('agents: machine and pool cards stand apart from the agent list and the page', async () => {
      const card = q('.rail-card[data-host]');
      const bgCard = rgb(getComputedStyle(card).backgroundColor);
      const bgList = rgb(getComputedStyle(card.parentElement).backgroundColor);
      const page = rgb(getComputedStyle(document.body).backgroundColor);
      const line = rgb(getComputedStyle(card).borderRightColor);
      const dark = getComputedStyle(document.documentElement).colorScheme.indexOf('dark') !== -1 ||
        document.documentElement.getAttribute('data-theme') === 'dark';
      const cl = contrast(bgCard, bgList), cp = contrast(bgCard, page), cb = contrast(line, bgCard);
      ok(cl >= (dark ? 1.15 : 1.08), `card vs list ${cl.toFixed(2)}`);
      ok(cp >= (dark ? 1.3 : 1.03), `card vs page ${cp.toFixed(2)}`);
      ok(cb >= 1.2, `divider ${cb.toFixed(2)}`);
    });
    await step('machines: alias, nowrap host names, explicit GB on bars that fill', async () => {
      q('.seg-btn[data-group="machine"]').click();
      await until(() => qa('.rail-group').length >= 3, 3000, 'host groups');
      const names = qa('.rail-card .rail-name').map((n) => n.textContent);
      ok(names.includes('Lab Mac mini') && names.includes('studio-linux') && names.includes('build-box'), 'hosts ' + names);
      qa('.rail-card .rail-name').forEach((n) => ok(getComputedStyle(n).whiteSpace === 'nowrap', 'host name wraps'));
      const gb = qa('.rail-card .rail-gb').map((n) => n.textContent);
      ok(gb.includes('22.5 / 64 GB') && gb.includes('492 / 1858 GB'), 'GB labels ' + gb);
      const fill = q('.rail-card .mini-meter .fill');
      ok(getComputedStyle(fill).display === 'block' && fill.getBoundingClientRect().height > 0 && fill.getBoundingClientRect().width > 0, 'bar fills');
      await noCrossing('by machine');
    });
    await step('machines: Shift+F10 opens the host menu from the keyboard', async () => {
      const card = qa('.rail-card[data-host]').find((c) => c.textContent.indexOf('build-box') !== -1);
      card.focus();
      key(card, 'F10', { shiftKey: true });
      await until(() => !q('#host-menu').hidden, 2000, 'menu');
      key(q('#host-menu'), 'Escape');
      await until(() => q('#host-menu').hidden && document.activeElement && document.activeElement.dataset.host === 'build-box', 2000, 'focus back');
    });
    await step('machines: right-click menu renames a host without prompt()', async () => {
      const card = qa('.rail-card').find((c) => c.textContent.indexOf('studio-linux') !== -1);
      card.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 60, clientY: 300 }));
      await until(() => !q('#host-menu').hidden, 2000, 'menu');
      ok(document.activeElement === q('#host-menu [data-act="rename"]'), 'menu focus');
      q('#host-menu [data-act="rename"]').click();
      await until(() => q('#host-dialog').open, 2000, 'dialog');
      q('#host-alias').value = 'GPU studio';
      q('#host-form').requestSubmit();
      await until(() => qa('.rail-card .rail-name').some((n) => n.textContent === 'GPU studio'), 4000, 'renamed');
      ok(!q('#host-dialog').open, 'dialog closed');
    });
    await step('agents: drawer offers Hold/Resume, Mute and status since', async () => {
      const byName = (n) => qa('#roster .agent').find((a) => q('.agent-name', a) && q('.agent-name', a).textContent === n);
      const row = byName('Claude');
      q('.agent-main', row).click();
      await until(() => q('#roster .agent-details'), 3000, 'drawer');
      const holdSw = q('#roster .agent-details [data-act="hold"][role="switch"]');
      const muteSw = q('#roster .agent-details [data-act="mute"][role="switch"]');
      ok(holdSw && holdSw.getAttribute('aria-checked') === 'true' && muteSw && muteSw.getAttribute('aria-checked') === 'false',
        'Hold and Mute switches');
      muteSw.click();
      await until(() => JSON.parse(localStorage.getItem('lyra.ui.v2.state')).mutedAgentIds.length === 1, 2000, 'mute persisted');
      q('.agent-main', byName('Claude')).click();
    });
    await step('pools: provider logos, metadata shown once, nothing crosses the rail divider', async () => {
      q('.seg-btn[data-group="provider"]').click();
      await until(() => qa('.provider-section').length >= 4, 3000, 'providers');
      ok(qa('.provider-head .prov svg').length >= 4, 'provider marks');
      const card = q('.rail-card[data-pool-id]') && qa('.rail-card[data-pool-id]').find((c) => c.textContent.indexOf('Google AI Ultra') !== -1);
      ok(card, 'long pool card');
      const bars = (c) => qa('.qbar', c).map((b) => [b.dataset.window, q('.qbar-val', b).textContent,
        q('.fill', b).classList[1], q('.fill', b).style.width, q('.fill', b).getBoundingClientRect().width > 0]);
      ok(JSON.stringify(bars(poolCard('Claude Max'))) === JSON.stringify([['Week', '60%', 'ok', '60%', true], ['5h', '18%', 'warn', '18%', true]]),
        'Claude Max ' + JSON.stringify(bars(poolCard('Claude Max'))));
      ok(JSON.stringify(bars(poolCard('Claude Pro'))) === JSON.stringify([['Week', '29%', 'warn', '29%', true], ['5h', '5%', 'bad', '5%', true]]),
        'Claude Pro ' + JSON.stringify(bars(poolCard('Claude Pro'))));
      ok(!qa('.rail-card[data-pool-id] .pill').some((p) => /% left/.test(p.textContent)), 'no "% left" pills');
      ok(q('.rail-sub', poolCard('Kimi Coding')) && poolCard('Kimi Coding').textContent.indexOf('quota unknown') !== -1, 'unknown quota');
      const repeats = (card.textContent.match(/Google AI Ultra \(Studio Mac\)/g) || []).length;
      ok(repeats === 1, 'label repeated ' + repeats + ' times');
      ok(!q('#quota-alert').hidden && q('#quota-alert').textContent.indexOf('Claude Pro') !== -1, 'quota alert');
      card.click();
      await until(() => q('.rail-details .kv'), 3000, 'pool details');
      // Window bars in the details show what remains, like the "N% left" text and the collapsed bars.
      const winBars = qa('.rail-details .meter').filter((m) => /% left/.test(q('.val', m).textContent));
      ok(winBars.length >= 1, 'quota window bars in the details');
      winBars.forEach((m) => {
        const left = Number(q('.val', m).textContent.match(/(\d+)% left/)[1]);
        const fill = q('.fill', m);
        const band = left < 10 ? 'bad' : left < 30 ? 'warn' : 'ok';
        ok(Math.abs(parseFloat(fill.style.width) - left) <= 1, `bar width ${fill.style.width} for ${left}% left`);
        ok(fill.classList.contains(band), `band ${band} for ${left}% left: ${fill.className}`);
        const aria = q('.track', m).getAttribute('aria-label');
        ok(aria.includes(left + '% left') && (band === 'bad' ? aria.endsWith(', low') : aria.endsWith(left + '% left')),
          'aria-label: ' + aria);
      });
      const open = poolCard('Google AI Ultra (Studio Mac)');
      ok(open.getAttribute('aria-expanded') === 'true' && getComputedStyle(q('.rail-chev svg', open)).transform !== 'none', 'chevron turned');
      ok(getComputedStyle(q('.rail-chev svg', poolCard('Claude Max'))).transform === 'none', 'closed chevron');
      ok(qa('.rail-card').every((c) => q('.rail-chev svg', c) || !c.matches('button')), 'every card toggle is a chevron');
      ok(!qa('.rail-card').some((c) => /Details/.test(Array.from(c.childNodes).filter((n) => !n.classList || !n.classList.contains('rail-title')).map((n) => n.textContent).join(''))), 'no Details text');
      ok(q('.rail-chev .sr-only', open).textContent === 'Hide details' && q('.rail-chev .sr-only', poolCard('Claude Max')).textContent === 'Show details', 'accessible labels');
      await noCrossing('by provider');
      q('.seg-btn[data-group="machine"]').click();
    });
    await step('pools: each reset time shows how long until it, and the countdown ticks', async () => {
      q('.seg-btn[data-group="provider"]').click();
      await until(() => poolCard('Claude Max'), 3000, 'Claude Max card');
      // Seeded resets: the 5-hour window about 1 h 34 min ahead (ISO date), the week about 1 d 20 h ahead (epoch string).
      const titles = qa('.qbar', poolCard('Claude Max')).map((b) => b.dataset.tip);
      // Task #264: a bar with a known window and reset ends with its pace ("· N% of time left").
      ok(/^Weekly window: 60% left, resets .+ \(in 1 d (19|20) h\) · \d+% of time left$/.test(titles[0]), 'week bar: ' + titles[0]);
      ok(/^5-hour window: 18% left, resets .+ \(in 1 h \d+ min\) · \d+% of time left$/.test(titles[1]), '5 h bar: ' + titles[1]);
      ok(q('.track', qa('.qbar', poolCard('Claude Max'))[1]).getAttribute('aria-label') === titles[1], 'bar aria-label matches');
      // A pool with no reset times reported keeps "N% left" alone and is not ticked.
      ok(qa('.qbar', poolCard('Claude Pro')).every((b) => /% left$/.test(b.dataset.tip) && !b.hasAttribute('data-reset-at')),
        'Claude Pro: ' + qa('.qbar', poolCard('Claude Pro')).map((b) => b.dataset.tip).join(' | '));
      poolCard('Claude Max').click();
      await until(() => poolCard('Claude Max').getAttribute('aria-expanded') === 'true' && q('.rail-details .kv'), 3000, 'Claude Max details');
      const vals = () => qa('.rail-details .meter .val').filter((v) => /% left/.test(v.textContent));
      const texts = vals().map((v) => v.textContent);
      ok(texts.some((t) => /^18% left, resets .+ \(in 1 h \d+ min\) · \d+% of time left$/.test(t))
        && texts.some((t) => /^60% left, resets .+ \(in 1 d (19|20) h\) · \d+% of time left$/.test(t)), 'details: ' + texts.join(' | '));
      // The 15-second tick repaints in place: move one reset to about 2 minutes ahead and wait for the new text.
      // (Re-applied on each poll, in case the rail re-renders in between.)
      const target = String(Date.now() / 1000 + 150);
      await until(() => {
        const v = vals().find((x) => /^18% left/.test(x.textContent));
        if (v.getAttribute('data-reset-at') !== target) v.setAttribute('data-reset-at', target);
        return / \(in 2 min\) · \d+% of time left$/.test(v.textContent);
      }, 32000, 'countdown repaint');
      poolCard('Claude Max').click();
      q('.seg-btn[data-group="machine"]').click();
    });
    await step('sidebar: collapse with the button and H, resize with the keyboard, persisted', async () => {
      q('#sidebar-toggle').click();
      await until(() => q('#layout').classList.contains('sidebar-collapsed'), 2000, 'collapsed');
      ok(getComputedStyle(q('#pane-agents')).display === 'none', 'sidebar hidden');
      key(document.body, 'h');
      await until(() => !q('#layout').classList.contains('sidebar-collapsed'), 2000, 'expanded by H');
      q('.seg-btn[data-group="machine"]').focus();
      key(document.activeElement, 'H', { shiftKey: true });
      await until(() => q('#layout').classList.contains('sidebar-collapsed'), 2000, 'collapsed by Shift+H');
      ok(document.activeElement === q('#sidebar-toggle'), 'focus moved out of the hidden sidebar');
      key(document.activeElement, 'h');
      await until(() => !q('#layout').classList.contains('sidebar-collapsed'), 2000, 'expanded again');
      const r = q('#sidebar-resizer');
      r.focus();
      key(r, 'ArrowRight');
      key(r, 'ArrowRight');
      await until(() => getComputedStyle(q('#pane-agents')).width === '392px', 2000, 'width 392 got ' + getComputedStyle(q('#pane-agents')).width);
      ok(JSON.parse(localStorage.getItem('lyra.ui.v2.state')).sidebarWidth === 392, 'persisted width');
      key(r, 'End');
      ok(r.getAttribute('aria-valuenow') === '560', 'clamped max');
      r.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
      await until(() => getComputedStyle(q('#pane-agents')).width === '360px', 2000, 'reset');
    });
    await step('conversations: Direct Message and DM Between Agents; agent chatter never alerts the owner', async () => {
      await ensureConvTab('dm');
      const tabs = qa('.conv-seg .seg-btn').map((b) => q('.seg-label', b).textContent);
      ok(JSON.stringify(tabs) === JSON.stringify(['Direct', 'Projects']), 'tabs ' + tabs);
      const titles = qa('#conv-list .conv-group-title').map((t) => t.textContent);
      ok(JSON.stringify(titles) === JSON.stringify(['Pinned', 'DM Between Agents']), 'groups ' + titles);
      ok(q('#conv-list .conv-group').dataset.group === 'pinned'
        && q('#conv-list .conv-row').closest('.conv-group').dataset.group === 'pinned', 'Pinned sits above tabs');
      ok(q('#conv-list .conv-row').classList.contains('is-consul') && q('#conv-list .conv-row .conv-main > .avatar > .avatar-role.is-consul')
        && !q('#conv-list .conv-row .tag-consul'), 'pinned Gem conversation: the gold bar and the badge on its avatar, no inline tag');
      const toggle = q('.conv-group-toggle', group('team'));
      ok(toggle.getAttribute('aria-expanded') === 'false' && q('.conv-group-body', group('team')).hidden, 'collapsed by default');
      ok(q('.conv-group-count', group('team')).textContent === '10', 'ten agent DMs');
      // (Not Kimi: a new message from an agent closes its pending input request on the server.)
      await hook('say?handle=claude&text=' + encodeURIComponent('Claude checks in'));
      await until(() => convRow('Claude') && q('.count-badge', convRow('Claude')), 4000, 'owner DM badge');
      const convs = (await api('GET', '/api/v1/conversations')).data.conversations;
      // The owner's own chats count: direct messages and the project and task chats it belongs to.
      const ownerUnread = convs.reduce((n, c) => n + (c.kind === 'owner_agent' ? c.unread_count : c.unread_mention_count || 0), 0);
      const teamUnread = convs.filter((c) => c.kind === 'agent_agent').reduce((n, c) => n + c.unread_count, 0);
      ok(teamUnread >= 10, 'agent chatter is unread on the server: ' + teamUnread);
      ok(!q('#tab-unread').hidden && Number(q('#tab-unread').textContent) === ownerUnread, `tab ${q('#tab-unread').textContent} vs ${ownerUnread}`);
      const n = Number((document.title.match(/^\((\d+)\) Lyra$/) || [0, 0])[1]);
      ok(n === ownerUnread + qa('#needs .needs-item').length, 'title ' + document.title);
      toggle.click();
      await until(() => q('.conv-group-toggle', group('team')).getAttribute('aria-expanded') === 'true', 2000, 'expanded');
      ok(!state().collapsedConvGroups.includes('team'), 'expansion persisted');
      const rows = qa('.conv-row', group('team'));
      ok(rows.length === 5, 'five per page: ' + rows.length);
      rows.forEach((r) => ok(!r.classList.contains('unread') && !q('.count-badge', r), 'agent DM row alerts'));
      ok(getComputedStyle(q('.conv-title', rows[0])).fontWeight === '500', 'agent DMs never bold');
      const pg = q('.conv-group-head .pager', group('team'));
      ok(pg && q('.pager-pos', pg).textContent === '1/2', 'pager 1/2');
      ok(pg.getBoundingClientRect().left >= q('.conv-group-toggle', group('team')).getBoundingClientRect().right - 1, 'pager on the right');
      const firstPage = rows.map((r) => r.dataset.convId);
      qa('.pager-btn', group('team'))[1].click();
      await until(() => q('.pager-pos', group('team')).textContent === '2/2', 2000, 'page 2');
      ok(qa('.conv-row', group('team')).every((r) => !firstPage.includes(r.dataset.convId)), 'different conversations on page 2');
      qa('.pager-btn', group('team'))[0].click();
      q('.conv-seg .seg-btn[data-conv-tab="group"]').click();
      await until(() => group('group') && !group('dm') && state().convTab === 'group', 2000, 'Projects tab selected');
      q('.conv-seg .seg-btn[data-conv-tab="dm"]').click();
      await until(() => group('dm') && !group('group') && state().convTab === 'dm', 2000, 'Direct tab restored');
      await noCrossing('conversation groups');
    });
    await step('Direct Message menu: agent DMs with paging, opens threads, pinned cannot be hidden', async () => {
      const gem = q('.conv-main', convRow('Gem'));
      gem.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 420, clientY: 160 }));
      await until(() => !q('#conv-menu').hidden, 2000, 'menu');
      ok(q('#conv-menu .ctx-head').textContent.indexOf('Agent DMs') === 0, 'section 1');
      ok(qa('#conv-menu .ctx-item[data-conv-id]').length === 5 && q('#conv-menu .pager-pos').textContent === '1/2', 'Gem has six agent DMs: 5 + 1');
      ok(document.activeElement && document.activeElement.closest('#conv-menu'), 'focus in the menu');
      qa('#conv-menu .pager-btn')[1].click();
      await until(() => q('#conv-menu .pager-pos').textContent === '2/2' && qa('#conv-menu .ctx-item[data-conv-id]').length === 1, 2000, 'page 2');
      ok(!q('#conv-menu').hidden, 'paging keeps the menu open');
      const hide = q('#conv-menu [data-act="hide"]');
      ok(hide.getAttribute('aria-disabled') === 'true' && hide.textContent.indexOf('Pinned cannot be hidden') !== -1, 'pinned note');
      hide.click();
      ok(!state().hiddenConvIds.length && convRow('Gem'), 'pinned stays');
      const item = q('#conv-menu .ctx-item[data-conv-id]');
      const target = item.dataset.convId;
      item.click();
      await until(() => q('#conv-menu').hidden && q('#conv-header .who-sub') && q('#conv-header .who-sub').textContent === 'DM between agents, read only'
        && q('.conv-row.active') && q('.conv-row.active').dataset.convId === target, 3000, 'agent DM opened and paged into view');
      ok(q('#composer').hidden && !q('#read-only').hidden, 'agent DMs are read only');
    });
    await step('Direct Message menu: Shift+F10, hide a card, middle-click on the agent brings it back', async () => {
      const dario = q('.conv-main', convRow('Dario'));
      dario.focus();
      key(dario, 'F10', { shiftKey: true });
      await until(() => !q('#conv-menu').hidden, 2000, 'menu from the keyboard');
      ok(qa('#conv-menu .ctx-item[data-conv-id]').length === 4 && !q('#conv-menu .pager'), 'Dario has four agent DMs, no pager');
      const hide = q('#conv-menu [data-act="hide"]');
      ok(hide.getAttribute('aria-disabled') === 'false' && hide.textContent === 'Hide conversation', 'hide offered');
      hide.click();
      await until(() => !convRow('Dario') && q('#conv-menu').hidden, 2000, 'hidden');
      ok(state().hiddenConvIds.length === 1, 'hidden persisted');
      middle(agentMain('Dario'));
      await until(() => convRow('Dario') && q('#conv-header .who-name').textContent.indexOf('Dario') === 0, 3000, 'restored and opened');
      ok(state().hiddenConvIds.length === 0, 'unhidden');
    });
    await step('thread: live agent bubble with steps and timer; receipts under owner messages', async () => {
      await openConvByTitle('Dario');
      const box = q('#messages');
      await until(() => q('.katex', box), 5000, 'lazy katex');
      ok(q('.md-table-wrap', box) && q('.katex', box) && q('.md-code-wrap', box) && q('.image-strip img', box), 'rich content');
      const live = await until(() => q('.msg.live', box), 3000, 'live bubble');
      ok(live === box.lastElementChild, 'live bubble is last');
      ok(q('.live-status[data-phase="working"] .work-bullet.is-active', live), 'steps');
      ok(/^\d+:\d\d$/.test(q('.live-timer', live).textContent), 'timer ' + q('.live-timer', live).textContent);
      ok(q('.avatar', live), 'agent avatar');
      ok(!q('.msg.mine .work-card', box), 'no progress under the owner bubble');
      const kinds = qa('.msg.mine .receipt', box).map((r) => r.dataset.kind);
      ok(kinds.includes('replied') && kinds.includes('read'), 'receipts ' + kinds);
      ok(q('.msg.mine .receipt .rc-label', box).textContent === 'Agent read', 'double-check label');
      // Spec 4.6 still holds (Stage 5E): no always-on emoji bar, only pills where someone reacted, and
      // the quick actions stay out of sight until hover, focus or a tap.
      ok(!q('.reaction', box) && !q('.rx-row', box), 'no reaction bar where nobody reacted');
      ok(qa('.msg-tools', box).every((t) => getComputedStyle(t).opacity === '0' || t.closest('.msg:hover, .msg:focus-within')),
        'quick reactions stay hidden until hover or focus');
    });
    await step('details: lifecycle modal with milestones and stage latency', async () => {
      qa('#messages .msg.mine .rc-btn').find((b) => b.textContent === 'Details').click();
      await until(() => q('#lifecycle-dialog').open && qa('#lifecycle-body .dur-row').length === 5, 4000, 'details');
      const steps = qa('#lifecycle-body .lc-steps li').map((li) => li.textContent);
      ok(steps.some((s) => s.indexOf('Received by the server') === 0), 'milestones ' + steps);
      ok(q('#lifecycle-body .dur-row.is-total .val').textContent !== 'n/a', 'round trip');
      ok(q('#lifecycle-body table.attempts tbody tr'), 'attempts');
      q('#lifecycle-dialog [data-close]').click();
    });
    await step('details: a late response never replaces the newer selection', async () => {
      const mine = qa('#messages .msg.mine[data-msg-id]');
      const a = mine[0].dataset.msgId; const b = mine[mine.length - 1].dataset.msgId;
      ok(a !== b, 'two owner messages');
      await hook(`stall?path=/api/v1/messages/${a}/lifecycle&ms=1500&count=1`);
      qa(`#messages .msg[data-msg-id="${a}"] .rc-btn`).find((x) => x.textContent === 'Details').click();
      await wait(100);
      q('#lifecycle-dialog').close();
      qa(`#messages .msg[data-msg-id="${b}"] .rc-btn`).find((x) => x.textContent === 'Details').click();
      await until(() => q('#lifecycle-body .storage-head') && q('#lifecycle-body').textContent.indexOf(`Message #${b}`) !== -1, 4000, 'B shown');
      await wait(1800);
      ok(q('#lifecycle-body').textContent.indexOf(`Message #${b}`) !== -1 && q('#lifecycle-body').textContent.indexOf(`Message #${a}:`) === -1, 'late A overwrote B');
      q('#lifecycle-dialog').close();
    });
    await step('markdown colors follow the board theme, not only the OS', async () => {
      const t = q('#themeToggle');
      t.click();
      await wait(80);
      const el = q('#messages .md-color-green');
      const bubble = el.closest('.bubble');
      const bg = rgb(getComputedStyle(bubble).backgroundColor);
      const fg = rgb(getComputedStyle(el).color);
      const wash = over(rgb(getComputedStyle(el).backgroundColor), bg);
      const cr = contrast(fg, wash);
      t.click();
      ok(cr >= 4.5, `contrast ${cr.toFixed(2)} in ${state().theme || 'system'} theme`);
    });
    await step('a11y: receipts are not live regions, live status keeps text, quick switch is a combobox', async () => {
      ok(!q('#messages .receipt [role="status"]'), 'historical receipts announce');
      ok(q('#live .live-text') && q('#live .live-text').textContent === 'live', 'live text');
      const i = q('#qs-input');
      ok(i.getAttribute('role') === 'combobox' && i.getAttribute('aria-expanded') === 'true' && i.getAttribute('aria-autocomplete') === 'list', 'combobox');
    });
    await step('read receipt clears the unread badge', async () => {
      await until(() => { const r = convRow('Dario'); return r && !q('.count-badge', r); }, 4000, 'badge cleared');
    });
    await step('imgpop: thumbnail opens the zoom dialog and closes', async () => {
      q('#messages .image-strip img').click();
      await until(() => q('#imgpop-dialog') && q('#imgpop-dialog').open && q('.lyra-imgpop-zoom').textContent === '100%', 4000, 'viewer');
      q('.lyra-imgpop-close').click();
      await until(() => !q('#imgpop-dialog').open, 2000, 'viewer closed');
    });
    await step('composer: paperclip control; A -> B -> A keeps a pending upload and Send waits for it', async () => {
      const attach = q('#compose-attach');
      ok(attach.getAttribute('aria-label') === 'Attach image (up to 10 MB)' && attach.getAttribute('aria-disabled') === 'false', 'enabled, cap labelled');
      ok(q('#compose-attach-tip').getAttribute('data-tip') === 'Attach image (up to 10 MB)', 'tooltip');
      ok(q('#compose-attach svg'), 'icon');
      await hook('stall?path=/api/v1/attachments&ms=2500&count=1');
      const dt = new DataTransfer();
      dt.items.add(await pngFile('sketch.png'));
      q('#composer').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
      await until(() => q('#compose-attachments .staged-uploading'), 2000, 'uploading tile');
      await openConvByTitle('Echo');
      ok(!q('#compose-attachments .staged-image'), 'no tile in Echo');
      await openConvByTitle('Dario');
      ok(q('#compose-attachments .staged-uploading'), 'pending placeholder back in Dario');
      const box = q('#compose-body');
      box.value = 'Sketch attached';
      box.dispatchEvent(new Event('input', { bubbles: true }));
      ok(q('#compose-send').disabled, 'Send waits for the upload');
      key(box, 'Enter', { ctrlKey: true });
      ok(!qa('#messages .msg.mine').some((m) => m.textContent.indexOf('Sketch attached') !== -1), 'Ctrl+Enter sent early');
      await until(() => q('#compose-attachments .staged-image img') && !q('#compose-send').disabled, 6000, 'upload finished');
      const keyName = 'lyra.ui.v2.draft.conv:' + convId('Dario');
      ok(JSON.parse(localStorage.getItem(keyName)).attachments.length === 1, 'image in the draft');
      await openConvByTitle('Echo');
      await openConvByTitle('Dario');
      ok(q('#compose-body').value === 'Sketch attached', 'text restored');
      await until(() => q('#compose-attachments .staged-image img'), 3000, 'image restored');
      await noCrossing('composer');
      q('#composer').requestSubmit();
      await until(() => qa('#messages .msg.mine:not(.local)').some((m) => m.dataset.msgId && m.textContent.indexOf('Sketch attached') !== -1
        && m.querySelector('.image-strip img')), 6000, 'accepted by the server with the image');
      const left = localStorage.getItem(keyName);
      ok(!left || JSON.parse(left).attachments.length === 0, 'draft cleared after sending');
      ok(!q('#compose-attachments .staged-image'), 'composer empty');
    });
    await step('draft images: a transient error keeps the image, a 404 removes it', async () => {
      const keep = await upload('keep.png');
      const gone = await upload('gone.png');
      const kimi = convId('Kimi'); const codex = convId('Codex');
      const draft = (img) => JSON.stringify({ text: '', replyToId: null, mode: 'queue', updatedAt: 1,
        attachments: [{ id: img.id, filename: img.filename, mime_type: 'image/png', size_bytes: img.size_bytes }] });
      localStorage.setItem('lyra.ui.v2.draft.conv:' + kimi, draft(keep));       // drafts from an earlier session
      localStorage.setItem('lyra.ui.v2.draft.conv:' + codex, draft(gone));
      // Re-renders may request a thumbnail again, so the injected outage covers a few requests.
      await hook(`fail?path=/api/v1/attachments/${keep.id}&status=503&count=3`);
      await openConvByTitle('Kimi');
      await until(() => q('#compose-attachments .staged-retry'), 4000, 'retry tile after a 503');
      ok(JSON.parse(localStorage.getItem('lyra.ui.v2.draft.conv:' + kimi)).attachments.length === 1, 'kept in the draft');
      await wait(300);
      await hook(`fail?path=/api/v1/attachments/${keep.id}&status=503&count=0`);
      const retry = await until(() => q('#compose-attachments .staged-retry'), 2000, 'still a retry tile');
      retry.click();
      await until(() => q('#compose-attachments .staged-image img') && q('#compose-attachments .staged-image img').naturalWidth > 0, 4000, 'loads on retry');
      await hook(`fail?path=/api/v1/attachments/${gone.id}&status=404&count=8`);
      await openConvByTitle('Codex');
      await until(() => q('#compose-error').textContent.indexOf('no longer on the server') !== -1, 4000, 'pruned after a 404');
      const left = localStorage.getItem('lyra.ui.v2.draft.conv:' + codex);
      ok(!left || JSON.parse(left).attachments.length === 0, 'removed from the draft');
      ok(!q('#compose-attachments .staged-image'), 'no tile');
    });
    await step('composer: middle-click an uploaded thumbnail inserts a reference; left click still zooms; 10 MB cap', async () => {
      await openConvByTitle('Dario');
      const box = q('#compose-body');
      box.value = 'Compare  with last week';
      box.dispatchEvent(new Event('input', { bubbles: true }));
      await hook('stall?path=/api/v1/attachments&ms=1200&count=1');
      const dt = new DataTransfer();
      dt.items.add(await pngFile('chart.png'));
      q('#composer').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
      const uploading = await until(() => q('#compose-attachments .staged-uploading'), 2000, 'uploading');
      box.setSelectionRange(8, 8);
      middle(uploading);
      ok(box.value === 'Compare  with last week', 'an uploading tile inserts nothing');
      const img = await until(() => q('#compose-attachments .staged-image img'), 5000, 'uploaded');
      const id = img.closest('.staged-image').dataset.attachmentId;
      ok(img.dataset.tip.indexOf('Middle-click to insert') !== -1, 'thumbnail hint');
      box.blur();
      box.setSelectionRange(8, 8);
      ok(middle(q('#compose-attachments .staged-image img')), 'autoscroll prevented');
      const ref = `[Attachment #${id}: chart.png]`;
      ok(box.value === `Compare ${ref} with last week`, box.value);
      ok(document.activeElement === box && box.selectionStart === 8 + ref.length && box.selectionEnd === 8 + ref.length, 'caret after the reference');
      ok(JSON.parse(localStorage.getItem('lyra.ui.v2.draft.conv:' + convId('Dario'))).text.indexOf(ref) !== -1, 'draft saved');
      q('#compose-attachments .staged-image img').click();
      await until(() => q('#imgpop-dialog') && q('#imgpop-dialog').open, 3000, 'left click zooms');
      q('.lyra-imgpop-close').click();
      const before = (await requests('/api/v1/attachments', 'POST')).length;
      const big = new DataTransfer();
      big.items.add(new File([new Uint8Array(10485761)], 'huge.png', { type: 'image/png' }));
      q('#composer').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: big }));
      await until(() => q('#compose-error').textContent === 'huge.png exceeds the 10 MB attachment limit.', 2000, 'cap message: ' + q('#compose-error').textContent);
      await wait(300);
      ok((await requests('/api/v1/attachments', 'POST')).length === before, 'nothing uploaded');
      q('#compose-attachments .remove').click();
      box.value = '';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await step('composer: a grown draft keeps its height across tab switches and background refreshes', async () => {
      await openConvByTitle('Claude');
      const box = q('#compose-body');
      box.value = 'line 1\nline 2\nline 3\nline 4\nline 5\nline 6';
      box.dispatchEvent(new Event('input', { bubbles: true }));
      const h1 = box.getBoundingClientRect().height;
      ok(h1 > 100, 'grew to ' + h1);
      q('[data-tab="projects"]').click();
      await hook('say?handle=claude&text=' + encodeURIComponent('A refresh while you are away'));   // re-renders the hidden composer
      await wait(900);
      q('[data-tab="senate"]').click();
      await wait(100);
      q('[data-tab="chats"]').click();
      await wait(120);
      const h2 = q('#compose-body').getBoundingClientRect().height;
      ok(Math.abs(h2 - h1) < 1, `height ${h1} -> ${h2}`);
      box.value = '';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await step('cancel: a message claimed first answers 409 and says it is too late', async () => {
      await openConvByTitle('Codex');
      await until(() => q('#messages .receipt[data-kind="server"] .rc-btn'), 3000, 'Cancel on the waiting message');
      const waitingId = q('#messages .receipt[data-kind="server"]').closest('.msg').dataset.msgId;
      await hook(`expect?path=/api/v1/messages/${waitingId}/cancel`);
      const claimed = await hook('claim?handle=codex&ack=none');
      ok(claimed.message_id, 'codex claimed ' + JSON.stringify(claimed));
      qa('#messages .receipt[data-kind="server"] .rc-btn').find((b) => b.textContent === 'Cancel').click();
      await until(() => q('#compose-error').textContent.indexOf('Too late to cancel') === 0, 4000, '409 message');
    });
    await step('queue: held agent, cancel a waiting message, cancelled receipt, text-only attach', async () => {
      await openConvByTitle('Claude');
      ok(q('#conv-header .pill.hold'), 'held pill in header');
      const labels = qa('#messages .msg.mine .rc-label').map((l) => l.textContent);
      ok(labels.includes('Server, #2 in queue') && labels.includes('Cancelled'), 'labels ' + labels.join(' | '));
      const attach = q('#compose-attach');
      ok(!attach.disabled && attach.getAttribute('aria-disabled') === 'true' && attach.getAttribute('aria-label').indexOf('Text only') === 0, 'text-only attach');
      attach.focus();
      ok(document.activeElement === attach, 'still focusable');
      await until(() => getComputedStyle(q('#compose-attach-tip'), '::after').opacity === '1', 2000, 'tooltip on focus');
      const files = q('#compose-files'); let opened = false;
      const spy = () => { opened = true; };
      files.addEventListener('click', spy, { once: true });
      attach.blur();
      attach.click();
      ok(!opened, 'file picker opened while disabled');
      ok(document.activeElement === attach, 'tap focuses the control (tooltip)');
      ok(!q('#compose-image-note').hidden && q('#compose-image-note').textContent === 'Text only: this agent does not accept images', 'tap explains why');
      files.removeEventListener('click', spy);
      attach.blur();
      const before = qa('#messages .receipt[data-kind="cancelled"]').length;
      q('#messages .receipt[data-kind="server"] .rc-btn').click();
      await until(() => qa('#messages .receipt[data-kind="cancelled"]').length === before + 1, 4000, 'cancelled');
    });
    await step('needs input: live bubble asks for input; N steps through Needs you', async () => {
      document.activeElement && document.activeElement.blur && document.activeElement.blur();
      for (const title of ['CSP rollout', 'Release branch']) {
        key(document.body, 'n');
        await until(() => document.activeElement?.classList.contains('md-q') &&
          q('.md-q-title', document.activeElement)?.textContent === title, 4000, 'N focuses ' + title);
      }
      key(document.body, 'n');
      await until(() => q('#conv-header .who-name') && q('#conv-header .who-name').textContent.indexOf('Kimi') !== -1, 4000, 'Kimi after the questions');
      await until(() => q('#messages .msg.live.is-input_required'), 4000, 'input bubble');
      ok(q('#messages .msg.live .live-label').textContent.indexOf('Needs your input') === 0, 'label');
      key(document.body, 'n');
      await until(() => q('#conv-header .who-name').textContent.indexOf('Echo') !== -1, 4000, 'Echo next');
    });
    await step('unconfirmed: Retry re-queues, the agent claims again, Details shows two attempts', async () => {
      const retryBtn = await until(() => qa('#messages .receipt[data-kind="unconfirmed"] .rc-btn').find((b) => b.textContent === 'Retry'), 4000, 'Retry button');
      const msg = retryBtn.closest('.msg').dataset.msgId;
      retryBtn.click();
      await until(() => q(`#messages .msg[data-msg-id="${msg}"] .receipt[data-kind="server"]`), 4000, 're-queued');
      ok(q(`#messages .msg[data-msg-id="${msg}"] .pill`).textContent === 'retried', 'retried pill');
      const claimed = await hook('claim?handle=echo&ack=delivered');
      ok(String(claimed.message_id) === msg, 'echo claimed ' + JSON.stringify(claimed));
      await until(() => q(`#messages .msg[data-msg-id="${msg}"] .receipt[data-kind="read"], #messages .msg[data-msg-id="${msg}"] .receipt[data-kind="replied"]`), 4000, 'agent read');
      qa(`#messages .msg[data-msg-id="${msg}"] .rc-btn`).find((b) => b.textContent === 'Details').click();
      await until(() => qa('#lifecycle-body table.attempts tbody tr').length === 2, 4000, 'two attempts');
      ok(q('#lifecycle-body table.attempts tbody tr:last-child').textContent.indexOf('delivered') !== -1, 'new attempt delivered');
      q('#lifecycle-dialog').close();
    });
    await step('x jumps to the next unread conversation', async () => {
      document.activeElement && document.activeElement.blur && document.activeElement.blur();
      await hook('say?handle=claude&text=' + encodeURIComponent('Another one from Claude'));
      await until(() => qa('.conv-row.unread').length >= 1, 4000, 'an unread owner DM');
      // x also reaches unread task chats inside collapsed projects: list them all first.
      for (let i = 0; i < 6; i++) { const b = q('.conv-expand[aria-expanded="false"]'); if (!b) break; b.click(); await wait(30); }
      const unread = qa('.conv-row.unread').map((r) => r.dataset.convId);
      key(document.body, 'X', { shiftKey: true });
      await until(() => q('.conv-row.active') && unread.includes(q('.conv-row.active').dataset.convId), 3000, 'X opened an unread conversation');
    });
    await step('agent DM is read only', async () => {
      q('.conv-main', await teamRow('Claude and Dario')).click();
      await until(() => q('#conv-header').textContent.indexOf('Claude and Dario') !== -1, 3000, 'agent DM');
      ok(q('#composer').hidden && !q('#read-only').hidden, 'composer hidden');
    });
    await step('quick switcher: Ctrl+K, fuzzy search, Enter opens', async () => {
      key(document.body, 'k', { ctrlKey: true });
      await until(() => q('#qs-dialog').open, 2000, 'switcher');
      const input = q('#qs-input');
      input.value = 'gem';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      ok(q('#qs-list .qs-item[aria-selected="true"]').textContent.indexOf('Gem') !== -1, 'first result');
      key(input, 'Enter');
      await until(() => !q('#qs-dialog').open && q('#conv-header').textContent.indexOf('Gem') !== -1, 3000, 'opened Gem');
    });
    await step('shortcuts: ? help, Alt+Down steps, / focuses composer', async () => {
      document.activeElement && document.activeElement.blur && document.activeElement.blur();
      key(document.body, '?');
      await until(() => q('#help-dialog').open, 2000, 'help');
      ok(q('#help-dialog').textContent.indexOf('needs you') !== -1, 'help lists N');
      q('#help-dialog').close();
      const before = q('#conv-header').textContent;
      key(document.body, 'ArrowDown', { altKey: true });
      await until(() => q('#conv-header').textContent !== before, 3000, 'next conversation');
      key(document.body, '/');
      ok(document.activeElement === q('#compose-body') || q('#composer').hidden, 'composer focus');
    });
    await step('notifications: explicit toggle turns on once permission is granted', async () => {
      const b = q('#guest-identity');
      b.focus();
      b.click();
      await until(() => q('#avatar-dialog').open && !q('#av-account').hidden, 2000, 'account sheet');
      const desktop = q('#av-desktop-notify');
      ok(desktop.getAttribute('aria-checked') === 'false', 'off by default');
      desktop.click();
      await until(() => desktop.getAttribute('aria-checked') === 'true', 3000, 'on (permission ' + Notification.permission + ')');
      q('#av-account-close').click();
      await until(() => !q('#avatar-dialog').open, 2000, 'account sheet closed');
      ok(document.activeElement === b, 'closing account sheet restores chip focus');
      ok(JSON.parse(localStorage.getItem('lyra.ui.v2.state')).notify === true, 'persisted');
    });
    await step('projects: counts bar, six task states, blocked reason, cancelled', async () => {
      q('[data-tab="projects"]').click();
      await until(() => qa('.proj-card').length === 2, 3000, 'projects');
      ok(q('.proj-card .count-bar span'), 'count bar');
      qa('.proj-card').find((c) => c.textContent.indexOf('Route audit') !== -1).click();
      await until(() => qa('.task').length === 6, 3000, 'tasks');
      const states = qa('.task select').map((s) => s.value).sort();
      ok(JSON.stringify(states) === JSON.stringify(['blocked', 'cancelled', 'done', 'in_progress', 'in_review', 'open']), 'states ' + states);
      ok(q('.task.is-blocked .task-blocked').textContent.indexOf('Blocked: Waiting for the GPU node') === 0, 'blocked reason');
      ok(getComputedStyle(q('.task.is-cancelled .task-title')).textDecorationLine === 'line-through', 'cancelled style');
      const taskFilters = () => qa('[aria-label="Filter tasks by status"] .filter');
      taskFilters().find((f) => f.textContent.indexOf('Cancelled') === 0).click();
      await until(() => qa('.task').length === 1, 2000, 'filtered');
      taskFilters().find((f) => f.textContent === 'All').click();
      await until(() => qa('.task').length === 6, 2000, 'all tasks again');
      await noCrossing('projects');
    });
    await step('tasks: choosing Blocked asks for a reason; saves with expected_version', async () => {
      const t = await until(() => qa('.task').find((x) => x.textContent.indexOf('Write QA checklist') !== -1), 3000, 'task row');
      const sel = q('select', t);
      sel.value = 'blocked';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
      await until(() => q('#task-dialog').open && !q('#tf-blocked-wrap').hidden, 2000, 'blocked dialog');
      ok(document.activeElement === q('#tf-blocked'), 'reason focused');
      q('#tf-blocked').value = 'Needs the final rubric';
      q('#task-form').requestSubmit();
      await until(() => !q('#task-dialog').open, 3000, 'saved');
      await until(() => qa('.task-blocked').some((b) => b.textContent === 'Blocked: Needs the final rubric'), 4000, 'reason shown');
    });
    await step('tasks: a second editor\'s save is never overwritten silently (CAS)', async () => {
      const row = await until(() => qa('.task').find((x) => x.querySelector('.task-title').textContent === 'KaTeX font MIME types'), 3000, 'task');
      qa('button', row).find((b) => b.textContent === 'Edit').click();
      await until(() => q('#task-dialog').open, 2000, 'dialog');
      q('#tf-title').value = 'KaTeX font MIME types (mine)';
      // Another editor saves meanwhile, and a board refresh arrives while the dialog stays open.
      const proj = (await api('GET', '/api/v1/projects')).data.projects.find((p) => p.name === 'Route audit');
      const t = proj.tasks.find((x) => x.title === 'KaTeX font MIME types');
      const other = await api('PATCH', `/api/v1/tasks/${t.id}`, { title: 'KaTeX font MIME types (theirs)', expected_version: t.version });
      ok(other.status === 200, 'other editor ' + other.status);
      await until(() => qa('.task-title').some((x) => x.textContent === 'KaTeX font MIME types (theirs)'), 4000, 'refresh with theirs');
      ok(q('#task-dialog').open && q('#tf-title').value === 'KaTeX font MIME types (mine)', 'edits kept during refresh');
      await hook(`expect?path=/api/v1/tasks/${t.id}`);
      q('#task-form').requestSubmit();
      await until(() => !q('#tf-conflict').hidden, 4000, 'conflict shown');
      ok(q('#tf-conflict-fields').textContent.indexOf('KaTeX font MIME types (theirs)') !== -1, 'their version listed');
      ok(qa('.task-title').some((x) => x.textContent === 'KaTeX font MIME types (theirs)'), 'theirs not overwritten');
      ok(q('#tf-title').value === 'KaTeX font MIME types (mine)', 'my edits kept');
      q('#task-form').requestSubmit();
      await until(() => !q('#task-dialog').open, 4000, 'deliberate save');
      await until(() => qa('.task-title').some((x) => x.textContent === 'KaTeX font MIME types (mine)'), 4000, 'mine saved');
    });
    await step('tasks: a late save for task A never closes the dialog opened for task B', async () => {
      const proj = (await api('GET', '/api/v1/projects')).data.projects.find((p) => p.name === 'Route audit');
      const a = proj.tasks.find((x) => x.title === 'Write QA checklist');
      const rowA = qa('.task').find((x) => x.dataset.taskId === String(a.id));
      qa('button', rowA).find((b) => b.textContent === 'Edit').click();
      await until(() => q('#task-dialog').open && q('#tf-title').value === 'Write QA checklist', 2000, 'dialog A');
      await hook(`stall?path=/api/v1/tasks/${a.id}&ms=1500&count=1`);
      q('#tf-desc').value = 'Edited in dialog A';
      q('#task-form').requestSubmit();
      await wait(100);
      q('#task-dialog').close();
      const rowB = qa('.task').find((x) => x.querySelector('.task-title').textContent === 'Load test on studio-linux');
      qa('button', rowB).find((b) => b.textContent === 'Edit').click();
      await until(() => q('#task-dialog').open && q('#tf-title').value === 'Load test on studio-linux', 2000, 'dialog B');
      await wait(2000);                     // A's save lands meanwhile
      ok(q('#task-dialog').open && q('#tf-title').value === 'Load test on studio-linux', 'dialog B closed or changed by A');
      ok(q('#tf-conflict').hidden && q('#tf-error').textContent === '', 'no stale conflict or error');
      q('#task-dialog').close();
      const fresh = (await api('GET', '/api/v1/projects')).data.projects.find((p) => p.name === 'Route audit').tasks.find((x) => x.id === a.id);
      ok(fresh.description === 'Edited in dialog A', 'A saved');
    });
    await step('task dialog lists only project members and requires one', async () => {
      // The header create buttons are "+" squares named by their label (William's choice E).
      const addTask = q('.proj-detail button.add-btn[aria-label="New task"]') || q('button.add-btn[aria-label="New task"]');
      const addProject = q('button.add-btn[aria-label="New project"]');
      ok(addTask && addProject && addTask.dataset.tip === 'New task' && addProject.dataset.tip === 'New project' && !addTask.textContent.trim()
        && q('svg', addTask), 'icon-only create buttons');
      const r = addProject.getBoundingClientRect();
      ok(Math.abs(r.width - r.height) < 1 && r.width >= 33 && r.width <= 45, 'square: ' + r.width + 'x' + r.height);
      addTask.click();
      await until(() => q('#task-dialog').open, 2000, 'task dialog');
      const names = qa('#tf-assignees .pick').map((p) => p.textContent);
      ok(names.length === 3 && !names.some((n) => n.indexOf('Echo') !== -1), 'assignees ' + names.join(','));
      q('#tf-title').value = 'Probe task';
      q('#task-form').requestSubmit();
      await until(() => q('#tf-error').textContent.indexOf('at least one') !== -1, 2000, 'validation');
      q('#task-dialog').close();
    });
    await step('senate: Consul card, pools with logos, invites, revoked', async () => {
      q('[data-tab="senate"]').click();
      await until(() => q('#senate-status.has-consul'), 3000, 'consul');
      ok(q('#senate-status').textContent.indexOf('Gem') !== -1);
      ok(qa('#pools .pool-tile').length === 5, 'pools');
      ok(qa('#pools .pool-head .prov').length === 5, 'pool provider logos');
      ok(q('#revoked').textContent.indexOf('Old helper') !== -1, 'revoked list');
      await noCrossing('senate');
    });
    await step('storage: usage against the 10 GB quota, breakdown, cleanup refreshes', async () => {
      ok(q('#storage .storage-used').textContent.indexOf('used of 10 GB') !== -1, 'quota ' + q('#storage .storage-used').textContent);
      const stats = qa('#storage .stat dt').map((d) => d.textContent);
      ['Database', 'Attachments', 'Orphaned uploads', 'Backups', 'Events', 'Messages', 'Host disk'].forEach((s) => ok(stats.includes(s), 'stat ' + s));
      // Task #258 R6: one result card per run (Compacted the WAL, or Already clean when nothing shrank).
      const settled = (action) => { const c = q('#cleanup-card'); return !!c && c.dataset.action === action && !c.hasAttribute('aria-busy'); };
      qa('[data-cleanup]').find((b) => b.dataset.cleanup === 'vacuum_wal').click();
      await until(() => settled('vacuum_wal'), 4000, 'cleanup result');
      const walTitle = q('#cleanup-card .cleanup-title').textContent;
      ok(walTitle === 'Compacted the WAL' || walTitle === 'Already clean', 'WAL card ' + walTitle);
      qa('[data-cleanup]').find((b) => b.dataset.cleanup === 'all').click();
      await until(() => settled('all'), 4000, 'full cleanup');
      ok(q('#cleanup-card').getAttribute('role') === 'status', 'full cleanup card role ' + q('#cleanup-card').getAttribute('role'));
      ok(!qa('[data-cleanup]').some((b) => b.disabled), 'cleanup buttons enabled again');
    });
    await wave2Desktop();
    await stage4fDesktop();
    await stage5aDesktop();
    await stage5cDesktop();
    await stage5eDesktop();
    await task21Desktop();
    await task46Desktop();
    await task24Desktop();
    await task27Desktop();
    await stage5dDesktop();
    await task26Desktop();
    await task31Desktop();
    await step('reconnect banner appears on SSE loss and clears on reconnect', async () => {
      await until(() => q('#live').classList.contains('on'), 4000, 'live');
      await fetch('/__qa/drop-sse');
      await until(() => !q('#conn-banner').hidden && q('#conn-text').textContent.indexOf('Reconnecting') !== -1, 5000, 'banner');
      await until(() => q('#live').classList.contains('on'), 8000, 'reconnected');
      await until(() => q('#conn-banner').hidden || q('#conn-banner').classList.contains('is-ok'), 3000, 'banner cleared');
    });
    await step('reset: the reload retries after a 503 and the banner clears', async () => {
      await until(() => q('#live').classList.contains('on') && q('#conn-banner').hidden, 8000, 'calm');
      await hook('fail?path=/api/v1/board&status=503&count=1');
      await hook('reset-next');
      await fetch('/__qa/drop-sse');
      await until(() => !q('#conn-banner').hidden && q('#conn-text').textContent.indexOf('Resyncing') !== -1, 8000, 'resync banner');
      await until(() => q('#conn-banner').hidden && q('#live').classList.contains('on'), 10000, 'resynced');
      ok(qa('#roster .agent').length >= 6, 'board reloaded');
    });
    await step('reset: the cursor stays put while the reload keeps failing', async () => {
      await calm();
      await hook('fail?path=/api/v1/board&status=503&count=2');
      await hook('reset-next');
      const before = (await requests('/api/v1/events')).length;
      await fetch('/__qa/drop-sse');
      await until(() => !q('#conn-banner').hidden && q('#conn-text').textContent.indexOf('Resyncing') !== -1, 8000, 'resync banner');
      ok(q('#live .live-text').textContent !== 'live', 'live label while the board is stale: ' + q('#live .live-text').textContent);
      const first = (await requests('/api/v1/events'))[before];
      await fetch('/__qa/drop-sse');          // the stream drops again before the reload has worked
      const second = await untilAsync(async () => (await requests('/api/v1/events'))[before + 1], 8000, 'second reconnect');
      ok(first.query && second.query === first.query, `cursor moved: ${first.query} -> ${second.query}`);
      await until(() => q('#conn-banner').hidden && q('#live').classList.contains('on'), 15000, 'resynced');
    });
    await step('resync: a failing transcript reload retries, then shows messages sent meanwhile', async () => {
      await openConvByTitle('Dario');
      await calm();
      const id = convId('Dario');
      await hook(`fail?path=/api/v1/conversations/${id}/messages&status=503&count=2`);
      await hook('reset-next');
      await fetch('/__qa/drop-sse');
      await hook('say?handle=dario&text=' + encodeURIComponent('Posted while you were away'));
      await until(() => q('#messages').textContent.indexOf('Posted while you were away') !== -1 && q('#conn-banner').hidden
        && q('#live').classList.contains('on'), 15000, 'transcript reloaded after the retry');
      ok((await requests(`/api/v1/conversations/${id}/messages`)).some((e) => e.status === 503), 'the transcript failed first');
    });
    await step('401 during a resync: sign-in card, no more retries, back after signing in', async () => {
      await calm();
      await hook('fail?path=/api/v1/board&status=401&count=1');
      await hook('reset-next');
      await fetch('/__qa/drop-sse');
      await until(() => !q('#login').hidden && q('#main').hidden, 8000, 'sign-in card');
      const n1 = (await requests('/api/v1/board', 'GET')).length;
      await wait(3500);
      const n2 = (await requests('/api/v1/board', 'GET')).length;
      ok(n1 === n2, `board requested ${n2 - n1} more times after the 401`);
      q('#login-user').value = 'owner';
      q('#login-pass').value = 'correct horse battery';
      q('#login-form').requestSubmit();
      await until(() => !q('#main').hidden && qa('#roster .agent').length >= 6 && q('#live').classList.contains('on'), 10000, 'signed in again');
    });
    await step('reconnect: a stalled /auth/me never delays the banner or the retry', async () => {
      await hook('stall?path=/api/v1/auth/me&ms=8000&count=1');
      await fetch('/__qa/drop-sse');
      const t0 = Date.now();
      await until(() => !q('#conn-banner').hidden && q('#conn-text').textContent.indexOf('Reconnecting') !== -1, 2000, 'banner');
      ok(Date.now() - t0 < 1500, 'banner after ' + (Date.now() - t0) + ' ms');
      await until(() => q('#live').classList.contains('on'), 6000, 'reconnected while /auth/me stalls');
    });
    // Last on desktop: these jumps open Projects and an agent DM, which later steps must not inherit.
    await step('agents: the work label and the drawer link open the task chat; the reply link opens the message', async () => {
      const agentRow = (name) => qa('#roster .agent').find((a) => q('.agent-name', a) && q('.agent-name', a).textContent === name);
      q('[data-tab="chats"]').click();
      await until(() => agentRow('Gem'), 3000, 'roster');
      if (q('.seg-btn[data-group="machine"]')) q('.seg-btn[data-group="machine"]').click();
      // A fresh, unanswered handoff in task #3's chat: the owner asks Gem, and Gem claims until it gets it.
      const board = await (await fetch('/api/v1/board', { credentials: 'same-origin' })).json();
      const route = board.projects.find((x) => x.name === 'Route audit');
      const cid = route.tasks.find((t) => t.id === 3).conversation_id;
      const sent = await (await fetch(`/api/v1/conversations/${cid}/messages`, { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ body: '@gem one more header to check' }) })).json();
      for (let i = 0; i < 10; i++) {
        const got = await (await fetch('/__qa/claim?handle=gem')).json();
        if (got.message_id === sent.message.id || !got.message_id) break;
      }
      await until(() => agentRow('Gem') && q('.agent-work', agentRow('Gem')) &&
        q('.agent-work', agentRow('Gem')).textContent === '#3 CSP style-src-attr', 6000, 'Gem on task #3');
      let gem = agentRow('Gem');
      // The row's own work label is a control on top of the expand button: a real click on the label hits the
      // label, a click on the name falls through to the button, and the label opens the task chat (Task #272)
      // without expanding.
      const wasOpen = q('.agent-main', gem).getAttribute('aria-expanded');
      const taskChat = () => q(`.conv-row[data-conv-id="${cid}"] .conv-main[aria-current="true"]`);
      ok(q('.agent-work', gem).dataset.tip === '#3 CSP style-src-attr\nClick: task chat · Middle-click: DM', 'label tip: ' + q('.agent-work', gem).dataset.tip);
      q('.agent-work', gem).click();
      await until(taskChat, 3000, 'task chat from the row label');
      q('[data-tab="chats"]').click();
      await until(() => agentRow('Gem'), 3000, 'back to chats');
      ok(q('.agent-main', agentRow('Gem')).getAttribute('aria-expanded') === wasOpen, 'the row label does not expand the row');
      gem = agentRow('Gem');
      // Gem's details: the task link opens the task chat too (from another chat, so the switch is visible).
      ok(middle(agentMain('Kimi')), 'open Kimi first');
      await until(() => !taskChat(), 3000, 'left the task chat');
      if (!q('.agent-details', agentRow('Gem'))) q('.agent-main', agentRow('Gem')).click();
      const link = await until(() => q('.agent-details .work-link', agentRow('Gem')), 3000, 'Gem work link');
      ok(link.textContent === 'Route audit › #3 CSP style-src-attr', 'task link: ' + link.textContent);
      ok(link.dataset.tip === 'Open the task chat', 'link tip: ' + link.dataset.tip);
      link.click();
      await until(taskChat, 3000, 'task chat from the drawer');
      q('[data-tab="chats"]').click();
      await until(() => agentRow('Gem') && q('.agent-details', agentRow('Gem')), 3000, 'back to chats');
      q('.agent-main', agentRow('Gem')).click();
      // Dario's details: the reply link opens the conversation at the message being answered.
      if (!q('.agent-details', agentRow('Dario'))) q('.agent-main', agentRow('Dario')).click();
      const reply = await until(() => q('.agent-details .work-link', agentRow('Dario')), 3000, 'Dario reply link');
      ok(/^Replying to Claude #\d+$/.test(reply.textContent), 'reply link: ' + reply.textContent);
      reply.click();
      await until(() => q('.msg.is-jump-target'), 4000, 'message jump');
      q('.agent-main', agentRow('Dario')).click();
    });
    await step('messages: "Task #3" shows full title tooltip, left-click opens task chat, middle-click opens Projects (Task #28 / #141)', async () => {
      q('[data-tab="chats"]').click();
      const sent = await (await fetch('/api/v1/messages', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ to: 'kimi', body: 'Please look at Task #3 next.' }) })).json();
      ok(sent.message && sent.message.id, 'owner message sent');
      ok(middle(agentMain('Kimi')), 'open Kimi');
      const chip = await until(() => q(`#messages .msg[data-msg-id="${sent.message.id}"] .md-task-ref[data-task-id="3"]`), 4000, 'task chip');
      const projects = (await (await fetch('/api/v1/projects', { credentials: 'same-origin' })).json()).projects || [];
      const task3 = projects.flatMap((p) => p.tasks || []).find((t) => t.id === 3);
      ok(chip.textContent.indexOf('Task #3') === 0 && task3 && chip.getAttribute('data-tip').includes(task3.title), 'chip text and full-title tip');
      ok(!q(`#messages .msg[data-msg-id="${sent.message.id}"] .md-msg-ref:not(.md-task-ref)`), 'no message chip for "Task #3"');
      chip.click();
      await until(() => q(`.conv-row[data-conv-id="${task3.conversation_id}"] .conv-main[aria-current="true"]`), 3000, 'left-click opens task chat');
      ok(middle(agentMain('Kimi')), 'return to Kimi');
      const chip2 = await until(() => q(`#messages .msg[data-msg-id="${sent.message.id}"] .md-task-ref[data-task-id="3"]`), 4000, 'task chip again');
      ok(middle(chip2), 'middle-click prevents autoscroll');
      await until(() => document.activeElement && document.activeElement.matches('.task[data-task-id="3"]'), 3000, 'middle-click opens task in Projects');
      q('[data-tab="chats"]').click();
    });
    await task51Checks(false);
    await step('layout: no horizontal page overflow', async () => { ok(noOverflow(), 'page overflows'); });
  }

  async function task51Checks(mob) {
    const pfx = mob ? 'mobile: ' : '';
    const checkPair = (primary, neighbors, label) => {
      const pRect = primary.getBoundingClientRect();
      const pFs = parseFloat(getComputedStyle(primary).fontSize);
      ok(pFs < 14.5, `${label} fontSize ${pFs}px must not inherit 15px body text`);
      for (const n of neighbors) {
        if (!n || n === primary) continue;
        const r = n.getBoundingClientRect();
        const fs = parseFloat(getComputedStyle(n).fontSize);
        ok(Math.abs(pRect.height - r.height) <= 1.5, `${label} height ${pRect.height} vs neighbor ${n.textContent} ${r.height}`);
        ok(Math.abs(pFs - fs) <= 0.25, `${label} fontSize ${pFs} vs neighbor ${n.textContent} ${fs}`);
      }
    };
    await step(pfx + 'task #51: Option B drawer layout, single idle primary, equal heights, and focus order', async () => {
      await stubModel('dario', CATALOG);
      const id = await openDrawer('Dario');
      await until(() => q('select[data-focus^="model-"]', ctl(id)), 4000, 'Dario model select');
      const curDetails = () => q(`#${q(`.agent[data-agent-id="${id}"] .agent-main`).getAttribute('aria-controls')}`);
      const refreshBtn = q('[data-act="model-refresh"]', ctl(id));
      ok(!q('[data-act="model-apply"]', ctl(id)), 'idle Apply is absent at rest');
      ok(refreshBtn && !refreshBtn.classList.contains('primary'), 'Refresh is quiet icon button in head');
      ok(qa('button.primary', curDetails()).length === 1 && qa('button.primary', curDetails())[0].textContent === 'Message',
        'only Message is primary in idle drawer');
      ok(qa('button.primary', ctl(id)).length === 0, 'zero primaries inside idle model panel');
      const models = q('select[data-focus^="model-"]', ctl(id));
      pick(models, 'model-c');
      await until(() => q('[data-act="model-apply"]', ctl(id)) && !q('[data-act="model-apply"]', ctl(id)).disabled, 2000, 'Apply turns enabled');
      ok(q('[data-act="model-apply"]', ctl(id)).classList.contains('primary'), 'changed choice makes Apply primary');
      checkPair(q('[data-act="model-apply"]', ctl(id)), qa('.model-ctl-actions button', ctl(id)), 'model-ctl');
      if (!mob) {
        const mSel = q('select[data-focus^="model-"]', ctl(id));
        const mVis = mSel.closest('.lyra-select')?.querySelector('.select-trigger') || mSel;
        const sH = mVis.getBoundingClientRect().height;
        const aH = q('[data-act="model-apply"]', ctl(id)).getBoundingClientRect().height;
        ok(Math.abs(sH - aH) <= 1.5, `Apply ${aH}px matches select ${sH}px on desktop`);
      }
      pick(q('select[data-focus^="model-"]', ctl(id)), 'model-a');
      await until(() => !q('[data-act="model-apply"]', ctl(id)), 2000, 'Apply hides again when reverted');

      const dEl = curDetails();
      const ctrl = q('.control-ctl', dEl);
      const actBtns = qa('.control-actions button', ctrl);
      const labels = actBtns.map((b) => b.textContent.trim());
      ok(labels.length === 3 && labels[0] === 'Message' && labels[1] === 'Edit profile' && labels[2] === 'Wake',
        'exact drawer primary action order: ' + JSON.stringify(labels));
      const sws = qa('.control-switches [role="switch"]', ctrl);
      ok(sws.length === 2 && sws[0].dataset.act === 'hold' && sws[1].dataset.act === 'mute',
        'two control switches in order');
      const hs = qa('.model-ctl-actions button, .control-danger button', dEl).map((b) => b.getBoundingClientRect().height);
      const minH = Math.min(...hs), maxH = Math.max(...hs);
      ok(maxH - minH <= 1.5 && minH >= (mob ? minCtl() : 31.5), `drawer button heights equal: min=${minH}, max=${maxH}`);
      const aGrp = q('.control-actions', ctrl), sGrp = q('.control-switches', ctrl), dGrp = q('.control-danger', ctrl);
      ok(ctrl && aGrp && sGrp && dGrp, 'control card and three groups present');
      ok(qa('button', dGrp).length === 1 && q('button', dGrp).classList.contains('danger') && q('button', dGrp).textContent.trim() === 'Revoke',
        'Revoke alone in danger group');
      ok(parseFloat(getComputedStyle(dGrp).borderTopWidth) >= 1, 'danger group separated by top rule');
      const maxSwBottom = Math.max(...sws.map((b) => b.getBoundingClientRect().bottom));
      ok(q('button', dGrp).getBoundingClientRect().top >= maxSwBottom - 1, 'Revoke sits below switches on its own line');
      await noCrossing('task #51 drawer');
      await stubModel('dario', null);
    });
    await step(pfx + 'task #51: Style 2 tonal buttons, contrast >= 4.5:1, re-class, and neighbor parity', async () => {
      const solids = qa('button.primary.solid');
      ok(solids.length === 2 && solids.includes(q('#compose-send')) && solids.includes(q('#login-submit')),
        'only Send and Sign in are primary solid: ' + JSON.stringify(solids.map(b => b.id)));
      ok(!q('#help-dialog button.primary') && q('#help-dialog button').classList.contains('ghost'), 'help Close is ghost');
      ok(!q('#lifecycle-dialog [data-close].primary') && q('#lifecycle-dialog [data-close]').classList.contains('ghost'), 'lifecycle Close is ghost');
      ok(!q('#task-history-dialog .sheet-actions [data-close].primary') && q('#task-history-dialog .sheet-actions [data-close]').classList.contains('ghost'), 'history Close is ghost');
      ok(q('[data-cleanup="all"]').classList.contains('danger') && !q('[data-cleanup="all"]').classList.contains('primary'),
        'Run full cleanup is danger');

      // Drawer tonal button contrast & parity
      if (mob) q('[data-tab="agents"]').click();
      const dId = await openDrawer('Dario');
      const dDetails = q(`#${q(`.agent[data-agent-id="${dId}"] .agent-main`).getAttribute('aria-controls')}`);
      const msgBtn = q('.control-actions button.primary', dDetails);
      ok(getComputedStyle(msgBtn).boxShadow === 'none', 'tonal primary has no shadow');
      checkPair(msgBtn, qa('.control-actions button, .control-danger button', dDetails), 'control-actions');
      const crMsg = contrast(rgb(getComputedStyle(msgBtn).color), effectiveBg(msgBtn));
      ok(crMsg >= 4.5, `tonal Message contrast ${crMsg.toFixed(2)} < 4.5`);
      const qaBox = q('#quota-alert');
      const qaBtn = q('#quota-alert button');
      ok(qaBox && !qaBox.hidden && qaBtn, 'quota alert Show pool present');
      ok(Math.abs(parseFloat(getComputedStyle(qaBtn).fontSize) - parseFloat(getComputedStyle(qaBox).fontSize)) <= 0.25,
        `Show pool fontSize ${getComputedStyle(qaBtn).fontSize} must match alert ${getComputedStyle(qaBox).fontSize}`);
      if (!mob) {
        qa('.tab').filter((t) => getComputedStyle(t).display !== 'none').forEach((t) => {
          const fs = parseFloat(getComputedStyle(t).fontSize);
          ok(Math.abs(fs - 15) <= 0.25, `tab ${t.dataset.tab} fontSize ${fs}px != 15px`);
        });
        const srchFs = parseFloat(getComputedStyle(q('#qs-open')).fontSize);
        ok(Math.abs(srchFs - 15) <= 0.25, `search trigger fontSize ${srchFs}px != 15px`);
      }

      // Solid Send contrast + height + font-size in composer
      if (mob) {
        q('[data-tab="chats"]').click();
        if (!q('.chats') || q('.chats').dataset.view !== 'thread') await openConvByTitle('Claude');
      } else if (!q('#composer') || q('#composer').hidden) {
        await openConvByTitle('Claude');
      }
      const sendBtn = q('#compose-send');
      ok(getComputedStyle(sendBtn).boxShadow === 'none', 'solid Send has no shadow');
      const sendRect = sendBtn.getBoundingClientRect();
      if (matchMedia('(width < 640px)').matches) {
        ok(sendRect.height === 34 && parseFloat(getComputedStyle(sendBtn, '::after').height) >= 44, 'compact Send with full tap target');
      } else {
        ok(sendRect.height >= (mob ? 43.5 : 35.5) && parseFloat(getComputedStyle(sendBtn).fontSize) < 14.5, 'Send size ok');
      }
      const crSend = contrast(rgb(getComputedStyle(sendBtn).color), effectiveBg(sendBtn));
      ok(crSend >= 4.5, `solid Send contrast ${crSend.toFixed(2)} < 4.5`);
      const prevTab = state().convTab || 'dm';
      await ensureConvTab('group');
      let expBtn = group('group') && q('.conv-expand', group('group'));
      if (!expBtn && group('group')) {
        const gToggle = q('.conv-group-toggle', group('group'));
        if (gToggle && gToggle.getAttribute('aria-expanded') === 'false') { gToggle.click(); await wait(50); }
        expBtn = q('.conv-expand', group('group'));
      }
      ok(expBtn, 'project row .conv-expand present');
      const expFs = parseFloat(getComputedStyle(expBtn).fontSize);
      ok(Math.abs(expFs - 10.8) <= 0.25, `.conv-expand fontSize ${expFs}px != 10.8px`);
      await ensureConvTab(prevTab);

      // Solid Sign in contrast check on resolved style
      const loginBtn = q('#login-form button[type="submit"]');
      const crLogin = contrast(rgb(getComputedStyle(loginBtn).color), rgb(getComputedStyle(loginBtn).backgroundColor));
      ok(crLogin >= 4.5, `solid Sign in contrast ${crLogin.toFixed(2)} < 4.5`);

      // Dialog neighbor parity (#project-dialog)
      q('[data-tab="projects"]').click();
      await until(() => q('.proj-card-main .proj-card-name') && (q('.proj-head') || q('.proj-toolbar .add-btn')), 3000, 'projects ready');
      const cardNames = qa('.proj-card-main .proj-card-name');
      ok(cardNames.length > 0, 'project card names present');
      cardNames.forEach((n) => {
        const fs = parseFloat(getComputedStyle(n).fontSize);
        ok(Math.abs(fs - 15) <= 0.25, `proj-card-name fontSize ${fs}px != 15px`);
      });
      if (q('.proj-head')) qa('.proj-head-top button').find((b) => b.textContent === 'Edit project').click();
      else q('.proj-toolbar .add-btn').click();
      await until(() => q('#project-dialog').open, 2000, 'project dialog');
      checkPair(q('#pf-submit'), qa('#project-dialog .sheet-actions button'), 'project-dialog');
      ok(getComputedStyle(q('#pf-submit')).boxShadow === 'none', 'dialog primary has no shadow');
      const crDlg = contrast(rgb(getComputedStyle(q('#pf-submit')).color), effectiveBg(q('#pf-submit')));
      ok(crDlg >= 4.5, `dialog tonal primary contrast ${crDlg.toFixed(2)} < 4.5`);
      q('#project-dialog [data-close]').click();
      await until(() => !q('#project-dialog').open, 2000, 'project dialog closed');

      // Senate role charter actions parity
      q('[data-tab="senate"]').click();
      await until(() => q('#role-charter-panel .nb-add-btn'), 3000, 'senate charter add button');
      q('#role-charter-panel .nb-add-btn').click();
      await until(() => q('#role-charter-panel .nb-save'), 2000, 'senate charter composer');
      checkPair(q('#role-charter-panel .nb-save'), qa('#role-charter-panel .nb-composer-btns button'), 'role-charter-actions');
      q('#role-charter-panel .nb-cancel').click();
      await noCrossing('task #51 buttons');
      if (mob) q('[data-tab="chats"]').click();
    });
  }

  async function mobile() {
    await step('mobile boot', async () => {
      await until(() => !q('#main').hidden && qa('.conv-row').length >= 5, 8000, 'board');
    });
    await step('mobile: four tabs fit, Senate label, Agents tab shows the needs count, 44px targets', async () => {
      ok(getComputedStyle(q('.tab-agents')).display !== 'none', 'Agents tab hidden');
      ok(!q('#tab-needs').hidden, 'needs badge');
      qa('.tab').forEach((t) => { ok(tall(t), 'short tab ' + t.textContent); ok(t.getBoundingClientRect().right <= innerWidth, 'tab off screen ' + t.textContent); });
      ok(tall(q('#themeToggle')) && tall(q('#guest-identity')) && tall(q('#qs-open')), 'phone topbar controls');
      ok(getComputedStyle(q('#sidebar-toggle')).display === 'none', 'no desktop sidebar toggle');
      await noCrossing('mobile chats');
    });
    await step('mobile: agents tab with Needs you; pools without overflow', async () => {
      q('[data-tab="agents"]').click();
      await until(() => getComputedStyle(q('#pane-agents')).display !== 'none' && !q('#needs').hidden, 2000, 'agents pane');
      ok(!q('.agent-chat'), 'no Chat buttons on phones either');
      qa('.rail-card').forEach((c) => ok(tall(c), 'short card'));
      await noCrossing('mobile machines');
      q('.seg-btn[data-group="provider"]').click();
      await until(() => qa('.provider-section').length >= 4, 3000, 'providers');
      await noCrossing('mobile pools');
      q('.seg-btn[data-group="machine"]').click();
    });
    await step('mobile: list to thread to list drill-down with the live bubble', async () => {
      q('[data-tab="chats"]').click();
      await ensureConvTab('dm');
      const row = await until(() => convRow('Dario'), 4000, 'row');
      qa('.conv-pin').forEach((b) => ok(tall(b), 'short pin button'));
      ok(tall(q('.conv-seg')), 'short conv seg');
      qa('.conv-seg .seg-btn').forEach((b) => ok(b.getBoundingClientRect().height >= 29.5, 'short conv tab'));
      qa('.conv-group-toggle').forEach((b) => ok(tall(b) && b.getBoundingClientRect().height > 0, 'short group toggle'));
      q('.conv-group-toggle', group('team')).click();
      await until(() => q('.pager-btn', group('team')), 2000, 'pager');
      qa('.pager-btn', group('team')).forEach((b) => ok(wide(b), 'small pager button'));
      q('.conv-group-toggle', group('team')).click();
      q('.conv-main', row).click();
      await until(() => q('.chats').dataset.view === 'thread' && q('#messages .msg.live'), 3000, 'thread view');
      ok(getComputedStyle(q('.conv-list-wrap')).display === 'none', 'list should hide');
      ok(parseFloat(getComputedStyle(q('#compose-attach'), '::after').height) >= 44, 'attach target 44px');
      await noCrossing('mobile thread');
      const back = q('.conv-back');
      ok(back && tall(back), 'back button');
      back.click();
      await until(() => q('.chats').dataset.view === 'list', 2000, 'list view');
    });
    await step('mobile: 44 px targets for receipts, copy, delivery, Show pool; live text stays readable', async () => {
      const big = (el, what) => { const r = el.getBoundingClientRect(); ok(r.height >= minCtl() && r.width > 0, `${what} is ${Math.round(r.width)}x${Math.round(r.height)}`); };
      q('.conv-main', convRow('Dario')).click();
      await until(() => q('.chats').dataset.view === 'thread' && q('#messages .rc-btn') && q('#messages .md-code-copy'), 4000, 'thread');
      qa('#messages .rc-btn').forEach((b) => big(b, 'receipt button'));
      qa('#messages .md-code-copy').forEach((b) => big(b, 'copy button'));
      ok(!q('#compose-mode').hidden, 'delivery toggle for a two-mode agent');
      qa('#compose-mode .seg-btn, #compose-attach').forEach(b =>
        ok(parseFloat(getComputedStyle(b, '::after').height) >= 44, '44px hit area on ' + b.getAttribute('aria-label')));
      ok(q('#live .live-text').textContent === 'live' && q('#live .live-text').getBoundingClientRect().width <= 1, 'visually hidden live text');
      q('.conv-back').click();
      q('[data-tab="agents"]').click();
      await until(() => q('#quota-alert button').getBoundingClientRect().height > 0, 2000, 'agents tab');
      big(q('#quota-alert button'), 'Show pool');
      q('[data-tab="chats"]').click();
    });
    await step('mobile: imgpop uses the near-fullscreen frame', async () => {
      q('.conv-main', convRow('Dario')).click();
      await until(() => q('#messages .image-strip img'), 4000, 'thumb');
      q('#messages .image-strip img').click();
      await until(() => q('#imgpop-dialog').open, 3000, 'viewer');
      const r = q('#imgpop-dialog').getBoundingClientRect();
      ok(Math.abs(r.width - (window.innerWidth - 16)) < 2, 'frame width ' + r.width);
      q('.lyra-imgpop-close').click();
    });
    await step('mobile: task assignee buttons are 44 px', async () => {
      q('[data-tab="projects"]').click();
      await until(() => qa('.proj-card').length === 2, 3000, 'projects');
      qa('.proj-card').find((c) => c.textContent.indexOf('Route audit') !== -1).click();
      await until(() => qa('.task').length === 6, 3000, 'tasks');
      qa('.task-who button').forEach((b) => ok(tall(b) && wide(b), 'short assignee button'));
      qa('button.add-btn').filter((b) => b.getBoundingClientRect().width > 0)       // the list pane is hidden in the detail view
        .forEach((b) => ok(tall(b) && wide(b), 'short create button ' + b.getAttribute('aria-label')));
      ok(qa('button.add-btn').some((b) => b.getBoundingClientRect().width >= minCtl()), 'a visible create button');
      await noCrossing('mobile tasks');
    });
    await step('mobile: senate and storage fit the phone', async () => {
      q('[data-tab="senate"]').click();
      await until(() => q('#storage .storage-used'), 3000, 'storage');
      await noCrossing('mobile senate');
    });
    await step('mobile: question card targets are 44 px; group chats fit the phone', async () => {
      q('[data-tab="chats"]').click();
      if (q('.chats').dataset.view === 'thread') q('.conv-back').click();
      q('.conv-main', await until(() => convRow('Codex'), 3000, 'Codex')).click();
      const card = await until(() => q('#messages .md-q.is-active'), 4000, 'card');
      card.scrollIntoView({ block: 'center' });
      qa('.md-q-opt, .md-q-submit, .md-q-input:not([hidden])', card).forEach((b) => ok(tall(b), 'short ' + b.className));
      ok(parseFloat(getComputedStyle(q('.md-q-input', card)).fontSize) >= 16, 'inputs never zoom on focus');
      await noCrossing('mobile card');
      q('.conv-back').click();
      await until(() => q('.chats').dataset.view === 'list', 2000, 'list');
      await ensureConvTab('group');
      ok(group('group') && qa('.conv-row', group('group')).length >= 2, 'project chats listed');
      const exp = q('.conv-expand', group('group'));
      ok(exp && tall(exp), 'the task chat toggle is a 44 px target');
      exp.click();
      await until(() => qa('.conv-row.is-child', group('group')).length >= 1, 2000, 'task chats under the project');
      qa('.conv-row.is-child .conv-main', group('group')).forEach((b) => ok(tall(b), 'short task row'));
      await noCrossing('mobile groups');
      await ensureConvTab('dm');
    });
    await step('mobile: Servers map, list and agent control fit the phone', async () => {
      q('[data-tab="senate"]').click();
      await until(() => !q('#senate-tab-servers').hidden, 4000, 'servers tab');
      ok(tall(q('#senate-tab-servers')), 'tab target');
      q('#senate-tab-servers').click();
      await until(() => qa('.wmap-pin').length === 5, 3000, 'pins');
      qa('.wmap-pin').forEach((p) => ok(p.getBoundingClientRect().width >= 43.5, 'pin target'));
      qa('.server-row').forEach((r) => ok(tall(r), 'row target'));
      await noCrossing('mobile servers');
      q('#senate-tab-governance').click();
      q('#control-title').scrollIntoView();
      qa('.control-row .wake-btn').forEach((b) => ok(tall(b), 'wake target'));
      await noCrossing('mobile control');
    });
  }

  async function stage4fMobile() {
    await step('mobile: a long thread, a jump with Back to latest, and Search chat fit the phone', async () => {
      q('[data-tab="chats"]').click();
      if (q('.chats').dataset.view === 'thread') { q('.conv-back').click(); await wait(50); }
      const row = await until(() => convRow('Kimi'), 4000, 'Kimi row');
      q('.conv-main', row).click();
      await until(() => q('.chats').dataset.view === 'thread' && plain().length === 25, 4000, 'thread');
      ok(tall(q('#messages .load-earlier')), 'Load earlier target');
      ok(tall(q('#conv-header .conv-search-btn')), 'search target');
      const chip = qa('#messages .md-msg-ref')[0];
      chip.click();
      await until(() => jumped() && !q('#latest-pill').hidden, 5000, 'jump');
      ok(tall(q('#latest-pill')), 'Back to latest target');
      await noCrossing('mobile jump');
      q('#latest-pill').click();
      await until(() => q('#latest-pill').hidden && plain().length === 25, 4000, 'latest');
      q('#conv-header .conv-search-btn').click();
      typeIn(q('#ts-input'), 'seed 4417');
      await until(() => qa('#ts-results .ts-item').length === 2, 4000, 'results');
      qa('#ts-results .ts-item').forEach((i) => ok(tall(i), 'result target'));
      ok(tall(q('#ts-close')), 'close target');
      await noCrossing('mobile search');
      q('#ts-close').click();
      ok(q('#thread-search').hidden, 'closed');
    });
  }

  async function favoriteProbe() {
    await step('favorites: star placements, persistence, filters, undo, errors and sheet width', async () => {
      q('[data-tab="projects"]').click();
      const card = await until(() => q('.proj-card .fav-btn'),6000,'project star');
      const pid = Number(card.closest('.proj-card').dataset.projectId);
      ok(card.parentElement.matches('.proj-card') && !card.closest('.proj-card-main'), 'sibling star');
      card.closest('.proj-card').querySelector('.proj-card-main').click();
      const star = q('.proj-head-top .fav-btn');
      const size = matchMedia('(width < 640px)').matches ? 34 : matchMedia('(pointer:coarse)').matches ? 44 : 32;
      ok(star.offsetWidth === size && getComputedStyle(star).fontSize !== '15px','compact / touch scale');
      const task = q('.task-side > .fav-btn:first-child');
      ok(task,'task star precedes chat and status');
      const before = Number(q('.fav-count').textContent || 0);
      const projectPath = '/api/v1/favorites/project/' + pid;
      star.click(); ok(star.classList.contains('on') && star.getAttribute('aria-pressed') === 'true','optimistic on');
      await untilAsync(async () => (await api('GET','/api/v1/board')).data.favorites.some(f => f.item_type === 'project' && f.item_id === pid),4000,'persisted');
      q('#fav-open').click();
      const row = await until(() => q('.fav-row[data-type="project"]'),4000,'sheet item');
      ok(qa('#fav-filters [role=radio]').length === 4,'four filters');
      q('#fav-filters [data-filter=task]').click();
      ok(q('#fav-empty').textContent === 'No starred tasks yet. Star one from its row.','task empty');
      q('#fav-filters [data-filter=project]').click();
      let btn = q('.fav-row .fav-btn'); btn.focus(); btn.click();
      await untilAsync(async () => !(await api('GET','/api/v1/favorites')).data.favorites.length,4000,'unstar persisted');
      ok(btn.isConnected && btn.getAttribute('aria-pressed') === 'false','retained undo');
      await wait(150); ok(document.activeElement === btn,'focus survives SSE');
      btn.click();
      await until(() => +q('.fav-count').textContent === before + 1,2000,'undo count');
      ok(q('#fav-dialog').scrollWidth <= q('#fav-dialog').clientWidth,'sheet fits');
      q('#fav-close').click(); await until(() => document.activeElement === q('#fav-open'),1500,'focus restored');
      await untilAsync(async () => (await api('GET','/api/v1/favorites')).data.favorites.length === 1,3000,'undo persisted');
      await hook('fail?path=' + encodeURIComponent(projectPath) + '&status=503&count=1');
      q('.proj-head-top .fav-btn').click(); await until(() => q('#toasts .toast.is-bad') && q('.proj-head-top .fav-btn').classList.contains('on'),4000,'failure rollback');
      q('.proj-head-top .fav-btn').click();
      await untilAsync(async () => !(await api('GET','/api/v1/favorites')).data.favorites.length,3000,'cleanup');
      const priorDeletes = (await requests(projectPath,'DELETE')).length;
      await hook('stall?path=/api/v1/favorites&ms=400&count=1');
      const quick = q('.proj-head-top .fav-btn'); quick.click(); quick.click();
      ok(quick.getAttribute('aria-pressed') === 'false','second tap immediately undoes pending add');
      await untilAsync(async () => (await requests(projectPath,'DELETE')).length > priorDeletes,3500,'queued undo');
      await untilAsync(async () => !(await api('GET','/api/v1/favorites')).data.favorites.length,3000,'rapid toggle persisted');
    });
  }

  async function projectPagination(mobile) {
    await step('project task pages: ranges, navigation, jumps, refresh and focus', async () => {
      const detail = '.proj-detail ', pager = detail + '.task-pager ';
      const row = () => qa(detail + '.tasks > .task');
      const range = () => q(pager + '.task-pager-range')?.textContent;
      const control = name => q(pager + `[data-task-page-control="${name}"]`);
      const chip = status => q(detail + `[data-task-filter="${status}"]`);
      const card = name => qa('.proj-card-main').find(b => q('.proj-card-name', b).textContent === name);
      const expect = txt => until(() => range() === txt, 6000, txt);
      const fixture = 'Task pages ' + innerWidth;
      await until(() => !q('#main').hidden && qa('.conv-row').length >= 5, 8000, 'seeded board');
      q('[data-tab="projects"]').click();
      (await until(() => card(fixture), 6000, 'seeded project')).click();
      await expect('1–10 of 25 tasks');
      ok(row().length === 10 && control('prev').disabled, 'first page is bounded');
      control('next').click();
      await expect('11–20 of 25 tasks');
      ok(row().length === 10 && q('.task-title',row()[0]).textContent === 'Work 14', 'activity order across pages');
      ok(document.activeElement === control('next'), 'Next retains focus');
      ok(q('#task-page-status').textContent === 'Page 2 of 3, tasks 11 to 20', 'announced page range');
      const pane = q('.proj-detail'), top = () => q('.proj-toolbar .filters', pane).getBoundingClientRect().top
        - pane.getBoundingClientRect().top - pane.clientTop;
      ok(pane.scrollTop === 0, 'visible status chips preserve the initial scroll position');
      pane.scrollTop = pane.scrollHeight;
      ok(top() < 0, 'status chips scrolled above the pane');
      control('prev').click();
      ok(Math.abs(top()) <= 1, 'page change brings the chips back to the pane top');
      control('next').click();
      key(document.activeElement,'ArrowLeft');
      ok(mobile ? control('pick').contains(document.activeElement) : document.activeElement === control('3'), 'left to adjacent control');
      key(document.activeElement,'ArrowRight');
      ok(document.activeElement === control('next'), 'right returns to Next');
      key(document.activeElement, 'Tab');
      await until(() => !q('#unread-menu').hidden && q('#unread-menu').contains(document.activeElement), 2000, 'Tab from Next opens Unread');
      key(document.activeElement, 'Escape');
      ok(q('#unread-menu').hidden && document.activeElement === control('next'), 'Escape returns from Unread to the same pager control');
      if (mobile) {
        const select = q('select', control('pick'));
        ok(select.selectedOptions[0].textContent === 'Page 2 of 3', 'phone page picker');
        [control('prev'), select, control('next')].forEach(el => {
          ok(tall(el) && wide(el), 'mobile touch target');
        });
        ok(noOverflow() && q(detail + '.task-pager').scrollWidth <= q(detail + '.task-pager').clientWidth + 1, 'pager fits phone');
        select.value = '1';
        select.dispatchEvent(new Event('change', {bubbles:true}));
        await expect('1–10 of 25 tasks');
        control('next').click();
      }
      control('next').click();
      await expect('21–25 of 25 tasks');
      ok(control('next').disabled && row().length === 5, 'last page disables Next');
      ok(mobile ? control('pick').contains(document.activeElement) : document.activeElement === control('3'), 'disabled Next hands off focus');
      card('Route audit').click();
      ok(!q(pager.trim()), 'short project has no pager');
      ok(q('#task-page-status').textContent === '', 'short project clears the previous announcement');
      card(fixture).click();
      await expect('1–10 of 25 tasks');
      chip('done').click();
      ok(row().length === 4 && !q(pager.trim()), 'short status filter has no pager');
      q('[data-tab="chats"]').click();
      await openConvByTitle('Kimi');
      const link = await until(() => qa('#messages .msg').find(m => m.textContent.includes('Paging link ' + innerWidth + ':'))
        ?.querySelector('.md-task-ref'), 4000, 'seeded task link');
      ok(middle(link), 'middle-click task link jumps to Projects page');
      await expect('21–25 of 25 tasks');
      const target = await until(() => {
        const el = q(detail + '.task.is-jump-target');
        return el && el === document.activeElement && el;
      }, 3000, 'task link reveals and focuses its row');
      const fixtureId = card(fixture).closest('[data-project-id]').dataset.projectId;
      ok((await api('PATCH', '/api/v1/projects/' + fixtureId, {description: 'Updated during a task jump'})).status === 200, 'fixture project changed');
      await until(() => !target.isConnected, 3000, 'board refresh replaced the focused row');
      const replacement = row().find(el => el.dataset.taskId === target.dataset.taskId);
      ok(replacement === document.activeElement && replacement.classList.contains('is-jump-target'), 'refresh keeps focus and the task pulse');
      await until(() => !q(detail + '.task.is-jump-target'), 3000, 'pulse expires on the replacement row');
      chip('open').click();
      await expect('1–10 of 21 tasks');
      control('next').click(); control('next').click();
      await expect('21 of 21 tasks');
      const last = row()[0];
      q('[data-act="history"]', last).focus();
      const update = await api('PATCH','/api/v1/tasks/' + last.dataset.taskId,{status:'done'});
      ok(update.status === 200, 'fixture updated');
      await expect('11–20 of 20 tasks');
      ok(q('#task-page-status').textContent === 'Page 2 of 2, tasks 11 to 20', 'refresh announces the clamped range');
      ok(mobile ? control('pick').contains(document.activeElement) : document.activeElement === control('2'), 'lost row focuses the remaining pager');
      q(detail + 'button[aria-label="New task"]').click();
      q('#tf-title').value = 'New task from page two';
      q('#tf-assignees .pick').click();
      q('#task-form').requestSubmit();
      await expect('1–10 of 21 tasks');
      ok(q('.task-title', row()[0]).textContent === 'New task from page two', 'Create returns to the new task');
    });
  }

  window.addEventListener('load', async () => {
    const mob = window.innerWidth < 960;
    R.layout = mob ? 'mobile' : 'desktop';
    R.viewport = [window.innerWidth, window.innerHeight];
    R.theme = document.getElementById('themeToggle').getAttribute('aria-checked') === 'true' ? 'dark' : 'light';
    try { localStorage.clear(); } catch (_e) { /* ignore */ }
    if (new URL(location.href).searchParams.get('case') === 'task-pages') {
      await projectPagination(mob);
    } else {
      if (mob) { await mobile(); await stage4fMobile(); await stage5aMobile(); await stage5cMobile(); await stage5eMobile(); await stage5dMobile(); await task21Mobile(); await task46Mobile(); await task24Mobile(); await task26Mobile(); await task31Mobile(); await task27Mobile(); await task51Checks(true); } else await desktop();
      await favoriteProbe();
    }
    const out = document.createElement('pre');
    out.id = 'lyra-qa';
    out.textContent = JSON.stringify(R);
    document.body.appendChild(out);
  });
})();
