// Task #351: message widgets. Lazy: loaded only when a thread shows a widget message.
// The board draws the chrome (header, receipt strip, full view) outside the frame, so a widget cannot fake it. The
// author's HTML runs in widget-frame.html inside iframe sandbox="allow-scripts": an opaque origin, Lyra's frame CSP
// (no network, no forms, inline code only) and the board's frame-src 'self' (it cannot navigate itself away).
// Everything it learns or asks goes over one MessagePort handed over after a nonce handshake.
(function (root) {
  'use strict';

  const SVG = 'http://www.w3.org/2000/svg';
  const READY_MS = 5000;           // no hello by then: "This widget didn't start"
  const SLOW_MS = 30000;           // a pending action with no answer: offer Withdraw
  const APPLIED_MS = 6000;         // the Applied receipt fades back to the routing line
  const LOCAL_MAX = 8192;
  const UPDATING = 'This widget is updating. Try again in a moment.';          // saveLocal bytes kept per widget, in memory only
  const COLLAPSE_KEY = 'lyra.widgets.collapsed';
  // Task #356: float (desktop picture-in-picture, phone top dock), the Option A stage and the bridge's v2 parts.
  const FLOAT_KEY = 'lyra.widgets.float';     // the floating rect, for this tab's session only
  const FLOAT_MIN = { w: 300, h: 200 };
  const DOCK_SHARE = 0.44;                    // the phone dock's share of the screen height
  const STAGE_GAP = 48;                       // desktop full view: 24 px above and below the stage
  const AV_PX = 64;                           // avatars reach a frame as 64 x 64 data: URIs only
  const CHAT_MAX = 300;                       // characters in one silent chat line
  const FRAME_CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; " +
    "font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'";
  // Chart tokens (validated: blue/red diverging pair against Lyra's card surface, both themes).
  const CHART = {
    light: { 'div-neg': '#ec4647', 'div-pos': '#257de0', 'div-mid': '#efefef',
      'seq-100': '#cce3fd', 'seq-200': '#9dc8f7', 'seq-300': '#6aabf1', 'seq-400': '#338ced', 'seq-500': '#2370cd', 'seq-600': '#1757ac', 'seq-700': '#0e3d7e' },
    dark: { 'div-neg': '#eb6263', 'div-pos': '#338ced', 'div-mid': '#383838',
      'seq-100': '#0e3d7e', 'seq-200': '#1757ac', 'seq-300': '#2370cd', 'seq-400': '#338ced', 'seq-500': '#519ced', 'seq-600': '#84b9f3', 'seq-700': '#cce3fd' },
  };
  // --lw-* name -> the board token it resolves from.
  const TOKENS = { bg: '--bg', surface: '--card', raised: '--raised', text: '--text', muted: '--muted', line: '--line',
    'line-strong': '--line-strong', accent: '--accent', 'accent-text': '--accent-text', 'primary-bg': '--btn-primary-bg',
    'primary-line': '--btn-primary-border', solid: '--btn-solid-bg', 'solid-text': '--btn-solid-text', ok: '--ok', warn: '--warn',
    bad: '--bad', focus: '--focus' };

  // The widget kit: optional classes an agent-written widget can use to look native. Values come from --lw-*.
  const KIT_CSS = [
    ':root{color-scheme:light dark}:root[data-capped="1"]{overflow:hidden}',
    '*,*::before,*::after{box-sizing:border-box}html,body{margin:0;background:transparent}',
    'body{font:14px/1.4 var(--lw-font);color:var(--lw-text);-webkit-font-smoothing:antialiased}',
    ':focus-visible{outline:2px solid var(--lw-focus);outline-offset:2px}.tnum{font-variant-numeric:tabular-nums}.muted{color:var(--lw-muted)}',
    '.lw-btn{font:inherit;font-size:.84rem;font-weight:600;min-height:32px;padding:0 .8rem;border-radius:var(--lw-radius);border:1px solid var(--lw-line-strong);',
    'background:var(--lw-raised);color:var(--lw-text);cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:.35rem;white-space:nowrap}',
    '.lw-btn:hover{background:color-mix(in srgb,var(--lw-text) 6%,var(--lw-raised))}',
    '.lw-btn.primary{background:var(--lw-primary-bg);border-color:var(--lw-primary-line);color:var(--lw-accent)}',
    '.lw-btn.solid{background:var(--lw-solid);border-color:transparent;color:var(--lw-solid-text)}',
    '.lw-btn[aria-busy="true"]{cursor:progress}.lw-btn[aria-busy="true"]::before{content:"";width:12px;height:12px;border-radius:50%;',
    'border:2px solid currentColor;border-right-color:transparent;animation:lw-spin .8s linear infinite}',
    '.lw-btn:disabled:not([aria-busy="true"]){opacity:.5;cursor:not-allowed}[data-pointer="coarse"] .lw-btn{min-height:44px}',
    '@keyframes lw-spin{to{transform:rotate(360deg)}}@media (prefers-reduced-motion:reduce){*{animation-duration:0s!important}}',
    '.lw-pills{display:flex;gap:.3rem;flex-wrap:wrap}',
    '.lw-pill{font:inherit;font-size:.78rem;font-weight:600;min-height:28px;padding:0 .65rem;border-radius:999px;border:1px solid var(--lw-line-strong);',
    'background:transparent;color:var(--lw-muted);cursor:pointer;white-space:nowrap}',
    '.lw-pill[aria-pressed="true"]{background:var(--lw-primary-bg);border-color:var(--lw-primary-line);color:var(--lw-accent)}',
    '[data-pointer="coarse"] .lw-pill{min-height:36px}',
    '.lw-input{font:inherit;font-size:.84rem;min-height:30px;padding:0 .6rem;border-radius:var(--lw-radius);border:1px solid var(--lw-line-strong);',
    'background:var(--lw-bg);color:var(--lw-text)}.lw-input::placeholder{color:var(--lw-muted)}',
    'input[type="range"].lw-range{-webkit-appearance:none;appearance:none;height:28px;background:transparent;margin:0}',
    '.lw-range::-webkit-slider-runnable-track{height:4px;border-radius:2px;background:linear-gradient(to right,var(--lw-accent) var(--fill,50%),var(--lw-line-strong) var(--fill,50%))}',
    '.lw-range::-webkit-slider-thumb{-webkit-appearance:none;width:18px;height:18px;margin-top:-7px;border-radius:50%;background:var(--lw-raised);',
    'border:2px solid var(--lw-accent);box-shadow:0 1px 2px rgba(0,0,0,.25)}',
    '.lw-range::-moz-range-track{height:4px;border-radius:2px;background:var(--lw-line-strong)}.lw-range::-moz-range-progress{height:4px;background:var(--lw-accent)}',
    '.lw-range::-moz-range-thumb{width:16px;height:16px;border-radius:50%;background:var(--lw-raised);border:2px solid var(--lw-accent)}',
    '[data-pointer="coarse"] .lw-range::-webkit-slider-thumb{width:26px;height:26px;margin-top:-11px}',
    '.lw-table{border-collapse:separate;border-spacing:0;width:100%;font-size:.84rem}',
    '.lw-table th{text-align:left;font-size:.74rem;font-weight:650;color:var(--lw-muted);padding:.35rem .5rem;border-bottom:1px solid var(--lw-line-strong);white-space:nowrap}',
    '.lw-table td{padding:.32rem .5rem;border-bottom:1px solid var(--lw-line)}.lw-table .num{text-align:right;font-variant-numeric:tabular-nums}',
  ].join('');

  // The bridge runs first inside the frame (its source is injected as text, with the nonce as its argument). Before any
  // author code runs it takes its own references to every built-in it relies on, so author code that runs later can
  // neither intercept the handshake, borrow the port, fake a gesture nor read the nonce:
  //  - the handshake listener is registered first, in the capture phase, and stops the event reaching anyone else;
  //  - events, ports and messages are read through cached getters and called with a cached Reflect.apply;
  //  - its own <script> element is removed before the author's HTML is parsed.
  // It never sees another viewer's private state: the host only ever has this viewer's.
  // Task #356: FEAT says which v2 parts this host offers this frame ({ avatars, chat, float }); author code feature-detects
  // LyraWidget.avatars and LyraWidget.chat, which exist only when offered.
  function bridge(NONCE, FEAT) {
    'use strict';
    const apply = Reflect.apply;
    const desc = (proto, name) => Object.getOwnPropertyDescriptor(proto, name);
    const on = EventTarget.prototype.addEventListener, off = EventTarget.prototype.removeEventListener;
    const stopNow = Event.prototype.stopImmediatePropagation, prevent = Event.prototype.preventDefault;
    const evSource = desc(MessageEvent.prototype, 'source').get, evData = desc(MessageEvent.prototype, 'data').get;
    const evPorts = desc(MessageEvent.prototype, 'ports').get;
    const evKey = desc(KeyboardEvent.prototype, 'key').get, evTarget = desc(Event.prototype, 'target').get;
    const evPrevented = desc(Event.prototype, 'defaultPrevented').get;
    const post = MessagePort.prototype.postMessage, start = MessagePort.prototype.start;
    const up = window.parent, upPost = up.postMessage.bind(up);
    const ua = navigator.userActivation || null;
    const uaGet = ua && (desc(Object.getPrototypeOf(ua), 'isActive') || {}).get;
    const RO = ResizeObserver, raf = requestAnimationFrame.bind(window), freeze = Object.freeze, parse = JSON.parse;
    const active = () => !ua || !uaGet || apply(uaGet, ua, []);
    const listen = (target, type, fn, capture) => apply(on, target, [type, fn, !!capture]);
    const me = document.currentScript;
    if (me) me.remove();
    const subs = { state: [], theme: [], viewport: [], restore: [], chat: [], avatars: [] };
    const pending = new Map();
    const calls = new Map();                     // chat and avatar requests waiting for the host's answer
    const faces = Object.create(null);           // principal id -> data: URI (or null) the host has given
    let port = null, ctx = null, seq = 0, cseq = 0, lastH = -1;
    const feat = freeze({ avatars: !!(FEAT && FEAT.avatars), chat: !!(FEAT && FEAT.chat), float: !!(FEAT && FEAT.float) });
    const send = (msg) => { if (port) apply(post, port, [msg]); };
    const report = (e) => send({ type: 'lw:error', message: String((e && e.message) || e).slice(0, 300) });
    const emit = (kind, value) => subs[kind].slice().forEach((cb) => { try { cb(value); } catch (e) { report(e); } });
    function applyTheme(t) {
      const r = document.documentElement;
      r.dataset.theme = t.scheme;
      r.style.colorScheme = t.scheme;
      for (const k of Object.keys(t.tokens)) r.style.setProperty('--lw-' + k, t.tokens[k]);
    }
    function applyViewport(v) {
      const r = document.documentElement;
      r.dataset.mode = v.mode;
      r.dataset.pointer = v.pointer;
      r.dataset.capped = v.capped ? '1' : '0';
      r.style.setProperty('--lw-full-h', typeof v.availableHeight === 'number' ? v.availableHeight + 'px' : 'auto');
    }
    const call = (type, data) => new Promise((resolve, reject) => {
      if (!port) { reject({ code: 'not_ready', message: 'The widget is still starting.' }); return; }
      const id = 'c' + (++cseq);
      calls.set(id, { resolve, reject });
      send(Object.assign({ type, id }, data));
    });
    const keepFaces = (map) => {
      const out = {};
      for (const k of Object.keys(map || {})) { const v = map[k]; faces[k] = out[k] = typeof v === 'string' ? v : null; }
      return out;
    };
    function measure() {
      const h = Math.ceil(document.documentElement.getBoundingClientRect().height);
      if (h !== lastH) { lastH = h; send({ type: 'lw:resize', height: h }); }
    }
    listen(document, 'click', (ev) => {
      const t = apply(evTarget, ev, []);
      const el = t && t.closest && t.closest('[data-lw-act]');
      if (!el || el.disabled) return;
      let payload = {};
      try { payload = parse(el.dataset.lwPayload || '{}'); } catch (_e) { payload = {}; }
      api.act(el.dataset.lwAct, payload, el).catch(() => {});
    }, true);
    listen(document, 'keydown', (ev) => {
      if (apply(evKey, ev, []) === 'Escape' && !apply(evPrevented, ev, [])) { apply(prevent, ev, []); send({ type: 'lw:escape' }); }
    });
    const api = {
      version: 1,
      get viewer() { return ctx && ctx.viewer; },
      get state() { return ctx && ctx.state; },
      get viewport() { return ctx && ctx.viewport; },
      onState(cb) { subs.state.push(cb); if (ctx) cb(ctx.state); },
      onTheme(cb) { subs.theme.push(cb); if (ctx) cb(ctx.theme); },
      onViewport(cb) { subs.viewport.push(cb); if (ctx) cb(ctx.viewport); },
      onRestore(cb) { subs.restore.push(cb); if (ctx && ctx.local) cb(ctx.local); },
      act(name, payload, el) {
        if (!port) return Promise.reject({ code: 'not_ready', message: 'The widget is still starting.' });
        if (!active()) return Promise.reject({ code: 'no_gesture', message: 'Actions need a click or a key press.' });
        if (pending.size) return Promise.reject({ code: 'busy', message: 'The last action is still on its way.' });
        const id = NONCE.slice(0, 8) + '-' + Date.now().toString(36) + '-' + (++seq);
        if (el) { el.setAttribute('aria-busy', 'true'); el.disabled = true; }
        send({ type: 'lw:act', id, name: String(name), payload: payload === undefined ? {} : payload });
        return new Promise((resolve, reject) => pending.set(id, { resolve, reject, el }));
      },
      resize(height) { if (height) send({ type: 'lw:resize', height: Math.ceil(height) }); else measure(); },
      expand() { if (active()) send({ type: 'lw:expand' }); },
      saveLocal(obj) { send({ type: 'lw:local', data: obj }); },
      announce(text) { send({ type: 'lw:announce', text: String(text).slice(0, 200) }); },
      features: feat,
    };
    // The host answers only for people this viewer can already see in this chat or org, always as data: URIs.
    if (feat.avatars) {
      api.avatars = freeze({
        get(ids) {
          const list = (Array.isArray(ids) ? ids : [ids]).slice(0, 64).map(String).filter((x) => /^[0-9]{1,19}$/.test(x));
          return call('lw:avatars', { ids: list }).then(keepFaces);
        },
        url(id) { const v = faces[String(id)]; return typeof v === 'string' ? v : null; },
        onChange(cb) { subs.avatars.push(cb); },
      });
    }
    // Silent chat (live widgets): lines go to this widget's timeline, never to the conversation or an agent's turn.
    if (feat.chat) {
      api.chat = freeze({
        list(opts) {
          const o = opts || {};
          return call('lw:chat-list', { afterId: o.afterId == null ? o.after_id : o.afterId, limit: o.limit });
        },
        send(body) {
          const text = typeof body === 'string' ? body.trim() : '';
          const n = Array.from(text).length;
          if (!n || n > 300) return Promise.reject({ code: 'bad_body', message: 'A chat line takes 1 to 300 characters.' });
          if (!active()) return Promise.reject({ code: 'no_gesture', message: 'Sending needs a click or a key press.' });
          return call('lw:chat-send', { body: text });
        },
        onMessage(cb) { subs.chat.push(cb); },
        onChat(cb) { subs.chat.push(cb); },
      });
    }
    Object.defineProperty(window, 'LyraWidget', { value: freeze(api), enumerable: true });
    function onPort(ev) {
      const m = apply(evData, ev, []);
      if (!m || typeof m !== 'object') return;
      if (m.type === 'lw:state') { ctx.state = m.state; emit('state', m.state); }
      else if (m.type === 'lw:theme') { ctx.theme = m.theme; applyTheme(m.theme); emit('theme', m.theme); }
      else if (m.type === 'lw:viewport') { ctx.viewport = m.viewport; applyViewport(m.viewport); emit('viewport', m.viewport); measure(); }
      else if (m.type === 'lw:act-result') {
        const p = pending.get(m.id);
        if (!p) return;
        pending.delete(m.id);
        if (p.el && p.el.isConnected) { p.el.removeAttribute('aria-busy'); p.el.disabled = false; }
        if (m.ok) p.resolve(m.result); else p.reject(m.error);
      } else if (m.type === 'lw:call-result') {
        const c = calls.get(m.id);
        if (!c) return;
        calls.delete(m.id);
        if (m.ok) c.resolve(m.result); else c.reject(m.error);
      } else if (m.type === 'lw:chat') {
        if (feat.chat && m.message) emit('chat', m.message);
      } else if (m.type === 'lw:avatars') {
        if (feat.avatars) emit('avatars', keepFaces(m.avatars));
      } else if (m.type === 'lw:focus') {
        const t = document.querySelector('[autofocus], [data-lw-act]:not(:disabled), button:not(:disabled), input, select, textarea');
        (t || document.body).focus();
      }
    }
    function init(ev) {
      const data = apply(evData, ev, []);
      if (apply(evSource, ev, []) !== up || !data || data.type !== 'lw:init' || data.nonce !== NONCE) return;
      const ports = apply(evPorts, ev, []);
      if (!ports || !ports[0] || port) return;
      apply(stopNow, ev, []);                      // nobody else sees the port
      apply(off, window, ['message', init, true]);
      port = ports[0];
      apply(on, port, ['message', onPort, false]);
      apply(start, port, []);
      ctx = data;
      applyTheme(ctx.theme);
      applyViewport(ctx.viewport);
      const go = () => {
        emit('theme', ctx.theme); emit('viewport', ctx.viewport); emit('state', ctx.state);
        if (ctx.local) emit('restore', ctx.local);
        new RO(measure).observe(document.documentElement);
        send({ type: 'lw:ready' });
        raf(measure);
      };
      if (document.readyState === 'loading') apply(on, document, ['DOMContentLoaded', go, { once: true }]); else go();
    }
    listen(window, 'message', init, true);
    listen(window, 'error', (e) => report(e.error || e.message));
    upPost({ type: 'lw:hello', nonce: NONCE }, '*');
  }

  // --- small helpers ---------------------------------------------------------------------------
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') n.className = v;
      else if (k === 'text') n.textContent = v;
      else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : String(v));
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) n.append(kid);
    return n;
  }
  const PATHS = {
    widget: ['M1.75 4.45a2.2 2.2 0 0 1 2.2-2.2h8.1a2.2 2.2 0 0 1 2.2 2.2v7.1a2.2 2.2 0 0 1-2.2 2.2h-8.1a2.2 2.2 0 0 1-2.2-2.2zM1.75 5.5h12.5',
      'm6.4 8 1.7 1.6-1.7 1.6M9.4 11.2h1.6'],
    lock: ['M5 7V5.6a3 3 0 0 1 6 0V7M3.8 7h8.4v6.2H3.8z'],
    expand: ['M9.5 2.5h4v4M6.5 13.5h-4v-4M13.5 2.5 9 7M2.5 13.5 7 9'],
    float: ['M13.25 7.25v-3a1.5 1.5 0 0 0-1.5-1.5h-8a1.5 1.5 0 0 0-1.5 1.5v6.5a1.5 1.5 0 0 0 1.5 1.5h2.5', 'M8.75 9.25h5v4h-5z'],
    // Task #357: back into the frame (an arrow ending inside it), unlike float's pop-out and close's cross.
    dock: ['M7 2.75h5.25a1.5 1.5 0 0 1 1.5 1.5v7.5a1.5 1.5 0 0 1-1.5 1.5h-8a1.5 1.5 0 0 1-1.5-1.5V9', 'M2.25 2.25 7.75 7.75M7.75 4.25v3.5h-3.5'],
    pin: ['M6 2.7h4l-.7 3.3 2 2H4.7l2-2L6 2.7z', 'M8 10v3.3'],      // Task #361: the board's pin, at 16 px
    reload: ['M13 8a5 5 0 1 1-1.6-3.7M13 2.5v3h-3'],
    collapse: ['m4 10 4-4 4 4'],
    open: ['m4 6 4 4 4-4'],
    more: ['M3.5 8h.01M8 8h.01M12.5 8h.01'],
    close: ['m4 4 8 8M12 4l-8 8'],
    route: ['M2.5 8h9M8.5 4.5 12 8l-3.5 3.5'],
    ok: ['m3 8.5 3 3 7-7'],
    warn: ['M8 2 15 14H1zM8 6.5V10M8 12v.2'],
    err: ['M8 1.8a6.2 6.2 0 1 1 0 12.4A6.2 6.2 0 0 1 8 1.8zM8 4.8v4M8 11v.2'],
    clock: ['M8 1.8a6.2 6.2 0 1 1 0 12.4A6.2 6.2 0 0 1 8 1.8zM8 4.5V8l2.5 1.5'],
  };
  function ico(name, size) {
    const s = document.createElementNS(SVG, 'svg');
    s.setAttribute('viewBox', '0 0 16 16'); s.setAttribute('width', size || 16); s.setAttribute('height', size || 16);
    s.setAttribute('aria-hidden', 'true'); s.setAttribute('class', 'lw-i'); s.setAttribute('data-icon', name);
    for (const d of PATHS[name]) {
      const p = document.createElementNS(SVG, 'path');
      p.setAttribute('d', d);
      p.setAttribute('fill', 'none'); p.setAttribute('stroke', 'currentColor');
      p.setAttribute('stroke-width', name === 'more' ? '2.6' : '1.5');
      p.setAttribute('stroke-linecap', 'round'); p.setAttribute('stroke-linejoin', 'round');
      s.append(p);
    }
    return s;
  }
  function nonce() {
    const a = new Uint8Array(16);
    root.crypto.getRandomValues(a);
    return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  // A height hint is the author's (or a joined org's) number: never text that reaches a style attribute.
  function heightHint(v) {
    const n = typeof v === 'number' ? v : Number.NaN;
    return Number.isFinite(n) ? Math.min(640, Math.max(96, Math.round(n))) : 240;
  }
  // The viewer's own transient activation (a click or key in a frame activates the board too).
  function gesture() { const u = navigator.userActivation; return !u || u.isActive; }
  function errorCode(e) { return (e && e.data && (e.data.error || e.data.code)) || (e && e.error) || null; }
  function errorText(e, fallback) { return (e && e.data && e.data.message) || (e && e.message) || fallback; }

  // --- Task #356: the host avatar bridge --------------------------------------------------------------
  // A frame never sees an avatar URL: a preset becomes an inline SVG, a picture a 64 x 64 copy drawn offscreen.
  function faceSpec(p) {
    const AV = root.LyraAvatar;
    if (AV && typeof AV.spec === 'function') return AV.spec(p);
    const name = String((p && (p.display_name || p.handle)) || '?');
    return { bg: '#475569', fg: '#ffffff', text: Array.from(name)[0].toUpperCase(), image: null };
  }
  function presetSvg(s) {
    const esc = (t) => String(t).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' })[c]);
    const hex = (v, d) => (/^#[0-9a-fA-F]{6}$/.test(v || '') ? v : d);
    const fs = Array.from(String(s.text || '')).length > 1 ? 26 : 30;
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${AV_PX}" height="${AV_PX}" viewBox="0 0 64 64">` +
      `<rect width="64" height="64" fill="${hex(s.bg, '#475569')}"/><text x="32" y="32" dy=".35em" text-anchor="middle" ` +
      `font-family="system-ui,-apple-system,'Segoe UI',sans-serif" font-size="${fs}" font-weight="600" fill="${hex(s.fg, '#ffffff')}">` +
      `${esc(s.text || '?')}</text></svg>`;
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  }
  // Only the board's own avatar paths or a joined org's worker-made blob: URL are ever drawn (never a remote URL).
  async function downscale(src) {
    const url = await src;
    if (typeof url !== 'string' || !(/^\/(?:static|api\/v1)\/avatars\/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}$/.test(url) || /^blob:/.test(url))) return null;
    const img = new Image();
    img.decoding = 'async';
    img.src = url;
    await img.decode();
    const w = img.naturalWidth, h = img.naturalHeight, side = Math.min(w, h);
    if (!side) return null;
    const c = document.createElement('canvas');
    c.width = c.height = AV_PX;
    const g = c.getContext('2d');
    g.imageSmoothingQuality = 'high';
    g.drawImage(img, (w - side) / 2, (h - side) / 2, side, side, 0, 0, AV_PX, AV_PX);
    const out = c.toDataURL('image/webp', 0.86);
    return /^data:image\/(?:webp|png);base64,/.test(out) ? out : null;
  }
  function chatCount(text) { return Array.from(text).length; }

  // SHA-256 of the UTF-8 text. SubtleCrypto needs a secure context; a LAN board on plain HTTP uses this small fallback.
  const K256 = new Uint32Array([0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb,
    0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f,
    0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);
  function sha256Bytes(bytes) {
    const n = bytes.length, words = ((n + 9 + 63) >> 6) << 4, w = new Uint32Array(words);
    for (let i = 0; i < n; i++) w[i >> 2] |= bytes[i] << (24 - (i & 3) * 8);
    w[n >> 2] |= 0x80 << (24 - (n & 3) * 8);
    w[words - 1] = n * 8; w[words - 2] = Math.floor(n / 0x20000000);
    const H = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
    const W = new Uint32Array(64);
    const rot = (x, r) => (x >>> r) | (x << (32 - r));
    for (let o = 0; o < words; o += 16) {
      for (let t = 0; t < 64; t++) {
        W[t] = t < 16 ? w[o + t] : (rot(W[t - 2], 17) ^ rot(W[t - 2], 19) ^ (W[t - 2] >>> 10)) + W[t - 7] +
          (rot(W[t - 15], 7) ^ rot(W[t - 15], 18) ^ (W[t - 15] >>> 3)) + W[t - 16];
      }
      let [a, b, c, d, e, f, g, h] = H;
      for (let t = 0; t < 64; t++) {
        const t1 = (h + (rot(e, 6) ^ rot(e, 11) ^ rot(e, 25)) + ((e & f) ^ (~e & g)) + K256[t] + W[t]) >>> 0;
        const t2 = ((rot(a, 2) ^ rot(a, 13) ^ rot(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] += a; H[1] += b; H[2] += c; H[3] += d; H[4] += e; H[5] += f; H[6] += g; H[7] += h;
    }
    return Array.from(H, (x) => x.toString(16).padStart(8, '0')).join('');
  }
  async function sha256Hex(text) {
    const bytes = new TextEncoder().encode(text);
    if (root.isSecureContext && root.crypto && root.crypto.subtle) {
      const buf = await root.crypto.subtle.digest('SHA-256', bytes);
      return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('');
    }
    return sha256Bytes(bytes);
  }

  // --- theme ------------------------------------------------------------------------------------
  function resolveTheme() {
    const probe = el('span', { class: 'lw-probe', 'aria-hidden': 'true' });
    document.body.append(probe);
    const tokens = {};
    for (const [name, v] of Object.entries(TOKENS)) {
      probe.style.color = 'var(' + v + ')';
      tokens[name] = getComputedStyle(probe).color;
    }
    probe.style.color = 'light-dark(rgb(0, 0, 0), rgb(255, 255, 255))';
    const scheme = getComputedStyle(probe).color === 'rgb(255, 255, 255)' ? 'dark' : 'light';
    probe.remove();
    const cs = getComputedStyle(document.documentElement);
    Object.assign(tokens, CHART[scheme], { font: cs.getPropertyValue('--font-ui').trim() || 'system-ui, sans-serif',
      mono: cs.getPropertyValue('--font-mono').trim() || 'ui-monospace, monospace', radius: '8px' });
    return { scheme, tokens };
  }

  function readCollapsed() {
    try { return new Set(JSON.parse(root.localStorage.getItem(COLLAPSE_KEY) || '[]')); } catch (_e) { return new Set(); }
  }
  function writeCollapsed(set) {
    try { root.localStorage.setItem(COLLAPSE_KEY, JSON.stringify(Array.from(set).slice(-300))); } catch (_e) { /* private mode */ }
  }
  // Task #360: a personal "pin to banner", per viewer and chat: { "<viewerId>": { "<convId>": <message id> } }. Ids only
  // (no title, summary or content), validated on every read; storage errors leave it unpinned.
  const BANNER_KEY = 'lyra.widget.bannerPin.v1';
  const ID_RE = /^[1-9][0-9]{0,15}$/;
  function posInt(v) { return Number.isSafeInteger(v) && v > 0 ? v : null; }
  // R2 (#3163): a key is a safe positive integer written canonically (9007199254740992 and up are dropped).
  function idKey(k) { return ID_RE.test(k) && !!posInt(Number(k)) && String(Number(k)) === k; }
  function readBanner() {
    try {
      const raw = JSON.parse(root.localStorage.getItem(BANNER_KEY) || '{}'), out = {};
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
      for (const [v, per] of Object.entries(raw)) {
        if (!idKey(v) || !per || typeof per !== 'object' || Array.isArray(per)) continue;
        for (const [c, mid] of Object.entries(per)) if (idKey(c) && posInt(mid)) (out[v] || (out[v] = {}))[c] = mid;
      }
      return out;
    } catch (_e) { return {}; }
  }
  // Task #361: says whether the write happened, so a failed write never shows a pin or a toast.
  function writeBanner(all) {
    try {
      if (Object.keys(all).length) root.localStorage.setItem(BANNER_KEY, JSON.stringify(all));
      else root.localStorage.removeItem(BANNER_KEY);               // nothing pinned: nothing kept
      return true;
    } catch (_e) { return false; }                                 // private mode or full: nothing changed
  }
  function readFloatRect() {
    try {
      const r = JSON.parse(root.sessionStorage.getItem(FLOAT_KEY) || 'null');
      return r && ['x', 'y', 'w', 'h'].every((k) => Number.isFinite(r[k])) ? { x: r.x, y: r.y, w: r.w, h: r.h } : null;
    } catch (_e) { return null; }
  }
  function writeFloatRect(r) {
    try { root.sessionStorage.setItem(FLOAT_KEY, JSON.stringify(r)); } catch (_e) { /* private mode */ }
  }

  // --- the manager ------------------------------------------------------------------------------
  function create(host) {
    // host: { api(method, path, body), copyText(text), toast(text), isPhone(), connected(), messagesBox(), jump(mid),
    //         person(id, convId) (Task #356: a principal this viewer can see there, else null), composer() }
    // A joined org's env brings its own api, person and resolveImage, and v2 when that org serves widget chat.
    const cards = new Map();            // key -> W (key = scope + ':' + message id)
    const bundles = new Map();          // sha256 -> verified html (content addressed, so shared across scopes)
    const trusted = new Set();          // remote widget keys the viewer chose to run this session
    const collapsed = readCollapsed();
    const faceCache = new Map();        // scope -> Map(picture path or preset -> Promise<data: URI>), dropped with the scope
    let theme = resolveTheme();
    let mountedOrder = [];
    let pin = null;
    let rec = null, recSeq = 0, recAbort = null;   // Task #363: the unloaded pin's record (see pinRecord)
    let floatW = null;                  // the one floating card
    let floatRect = readFloatRect();

    // Mount within one screen of the thread's scroller, unmount beyond three. The observers are rooted on that scroller
    // (Home #messages or a joined org's thread): a viewport root would count every clipped card as far away.
    const observers = new Map();
    function observersFor(rootEl) {
      let o = observers.get(rootEl);
      if (o) return o;
      o = {
        near: new IntersectionObserver((entries) => {
          for (const en of entries) {
            const W = en.target._lw;
            if (!W) continue;
            W.near = en.isIntersecting;
            if (en.isIntersecting) { touch(W); if (W.want && !W.frame && !W.failed) load(W); }
          }
        }, { root: rootEl, rootMargin: '100% 0px' }),
        far: new IntersectionObserver((entries) => {
          for (const en of entries) {
            const W = en.target._lw;
            if (W && !en.isIntersecting && W.frame && !W.expanded && !W.floating && !W.card.contains(document.activeElement)) unload(W);
          }
        }, { root: rootEl, rootMargin: '300% 0px' }),
        seen: new IntersectionObserver((entries) => {
          for (const en of entries) {
            const W = en.target._lw;
            if (!W) continue;
            W.visible = en.isIntersecting;
            if (W.visible) { touch(W); if (W.want && !W.frame && !W.failed) load(W); }
          }
          paintPin();
        }, { root: rootEl, threshold: 0.15 }),
      };
      observers.set(rootEl, o);
      return o;
    }
    function observe(W, tries) {
      if (cards.get(W.key) !== W || !W.card) return;
      if (!W.card.isConnected) {                    // the row is still being built: try again next frame
        if ((tries || 0) < 120) requestAnimationFrame(() => observe(W, (tries || 0) + 1));
        return;
      }
      const o = W.obs = observersFor(W.card.closest('#messages, .ext-thread-scroll') || null);
      o.near.observe(W.card); o.far.observe(W.card); o.seen.observe(W.card);
      watchThread(W.card.closest('#ext-thread-view, #messages'));
      schedulePin();
    }
    // R4: a card whose thread goes away (a chat switch, a joined thread closed or rebuilt) gives up its frame, its port and
    // any load or swap still out, at once. What it knew (local UI state, receipt, state, dismissals) stays on W for its next
    // mount. The thread containers persist, so one observer on each sees every row leave.
    const threadRoots = new Set();
    const detachWatch = new MutationObserver((records) => { if (records.some((r) => r.removedNodes.length)) retireDetached(); });
    function watchThread(box) {
      if (!box || threadRoots.has(box)) return;
      threadRoots.add(box);
      detachWatch.observe(box, { childList: true, subtree: true });
    }
    function retireDetached() {
      for (const W of cards.values()) {
        if (!W.card || W.card.isConnected || !(W.frame || W.loading || W.swapToken)) continue;
        if (W.expanded) collapseFull(W, false);
        if (W.floating) dock(W, false, false);
        teardownFrame(W);                            // closes the port and moves the generation on: late reads build nothing
        if (W.obs) { W.obs.near.unobserve(W.card); W.obs.far.unobserve(W.card); W.obs.seen.unobserve(W.card); }
        W.card.dataset.state = 'unmounted';
      }
    }

    function touch(W) { mountedOrder = mountedOrder.filter((x) => x !== W); mountedOrder.push(W); }
    function cap() { return host.isPhone() ? 3 : 6; }
    // Frames are capped. Cards on screen come first: an overscan card never takes a visible card's frame, and a
    // visible card evicts the least recently seen off-screen frame before any visible one.
    function others(W) { return mountedOrder.filter((x) => x !== W && (x.frame || x.loading) && !x.expanded && !x.floating); }
    function hasRoom(W) {
      const o = others(W);
      return o.length < cap() || o.some((x) => !inView(x)) || inView(W) || !!W.floating || !!W.expanded;   // R6: live geometry
    }
    // visible: whether W is on screen (R3 #3191: settle() passes its own reading; the observer's may still say no).
    // R5 (#3216): where a card is now, against its thread's scroller. A load that completes before the observer has
    // reported a card back on screen never takes it for off-screen. W.visible stays the observer's own.
    function inView(W) {
      if (!W.card || !W.card.isConnected) return false;
      const box = W.card.closest('#messages, .ext-thread-scroll');
      const r = W.card.getBoundingClientRect(), b = box ? box.getBoundingClientRect() : { top: 0, bottom: innerHeight };
      return r.height > 0 && r.bottom > b.top && r.top < b.bottom;
    }
    // R6 (#3223): a card holding the keyboard, or just back inline (keepUntil), goes last within its group. An observer
    // batch that touches cards in DOM order can make the returning card the least recently seen; it is still never the
    // first to lose its frame (and a draft in it) while a visible peer could give one up.
    function isKept(x, now) { return !!((x.card && x.card.contains(document.activeElement)) || (x.keepUntil && x.keepUntil > now)); }
    function makeRoom(W, visible = inView(W)) {
      const o = others(W), now = Date.now(), seen = new Map(o.map((x) => [x, inView(x)]));
      const order = (list) => list.filter((x) => !isKept(x, now)).concat(list.filter((x) => isKept(x, now)));
      const victims = order(o.filter((x) => !seen.get(x))).concat(visible || W.floating || W.expanded ? order(o.filter((x) => seen.get(x))) : []);
      for (let over = o.length + 1 - cap(); over > 0 && victims.length; over--) unload(victims.shift());
    }
    function heightCap() { return Math.min(640, Math.round(innerHeight * (host.isPhone() ? 0.6 : 0.7))); }

    // Retheme every mounted frame when the board's theme changes.
    const retheme = () => {
      theme = resolveTheme();
      for (const W of cards.values()) if (W.port) W.port.postMessage({ type: 'lw:theme', theme });
    };
    new MutationObserver(retheme).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
    root.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', retheme);

    // Frames say hello and shell-ready on the window; the source must be a frame we made.
    root.addEventListener('message', (ev) => {
      const d = ev.data;
      if (ev.origin !== 'null' || !d || (d.type !== 'lw:shell' && d.type !== 'lw:hello')) return;
      for (const W of cards.values()) {
        if (!W.frame || ev.source !== W.frame.contentWindow) continue;
        if (d.type === 'lw:shell' && W.html && !W.booted) {
          W.booted = true;
          W.frame.contentWindow.postMessage({ type: 'lw:boot', html: W.html }, '*');
        } else if (d.type === 'lw:hello' && d.nonce === W.nonce && !W.port) {
          connect(W);
        }
        return;
      }
    });

    function key(scope, mid) { return scope + ':' + mid; }
    // A remote widget runs only with the viewer's approval for exactly this bundle: a new digest asks again.
    function trustKey(W) { return W.key + '|' + (W.env.viewerId == null ? '' : W.env.viewerId) + '|' + W.sha; }
    const SHA_RE = /^[0-9a-f]{64}$/;
    // The summary goes with W.sha: mount takes it from the message (or keeps a newer one), and every state read or
    // event that moves the revision brings its own. It never falls back to an older state's text.
    function liveSummary(W) { return W.summaryUnknown ? '' : W.summaryNow || ''; }
    const UNKNOWN_SUMMARY = 'The summary of this version could not be loaded.';
    function shownSummary(W) { return W.summaryUnknown ? UNKNOWN_SUMMARY : liveSummary(W); }
    // The author's text: the server appends the widget summary to the message body (the same rule as the bubble).
    function authorText(m) {
      const sum = m.widget.summary || '', body = m.body || '';
      return sum && body.endsWith(sum) ? body.slice(0, -sum.length).trim() : body;
    }
    // The newest revision seen (events, state reads, the message). A read older than that is superseded.
    function seenRev(W, rev) { if (typeof rev === 'number' && !(W.knownRev >= rev)) W.knownRev = rev; }
    // Older than what this card knows: an older revision, or at that revision another digest than one a 409 named
    // since (a 409 carries no revision, so W.shaAhead marks a digest newer than W.knownRev).
    function behind(W, rev, sha) { return W.knownRev > rev || (!!W.shaAhead && W.knownRev === rev && sha !== W.sha); }
    // A summary only ever moves forward by revision: a late read never brings back an older description.
    function noteSummary(W, text, rev) {
      if (typeof text !== 'string' || !text) return;
      if (typeof rev === 'number') {
        if (W.summaryRev > rev) return;
        W.summaryRev = rev;
      }
      const wasUnknown = W.summaryUnknown;
      W.summaryUnknown = false;
      if (text === W.summaryNow && !wasUnknown) return;
      W.summaryNow = text;
      if (W.summary) W.summary.textContent = text;
      if (wasUnknown && W.card && W.card.dataset.state === 'trust') showTrust(W);
      else if (W.trustSum) W.trustSum.textContent = text;
      paintText(W);
      schedulePin();
    }
    function unknownSummary(W) {
      W.summaryUnknown = true;
      if (W.summary) W.summary.textContent = UNKNOWN_SUMMARY;
      paintText(W);
    }

    // ---- building a card ----
    function mount(slot, m, env) {
      if (!slot || !slot.isConnected) return null;
      const scope = env && env.scope || 'local';
      const k = key(scope, m.id);
      const prev = cards.get(k);
      if (prev) teardown(prev, false);
      const W = Object.assign(prev ? { local: prev.local, receipt: prev.receipt, state: prev.state, dismissed: prev.dismissed,
        contentH: prev.contentH } : {}, {
        key: k, scope, mid: m.id, m, env: env || {}, remote: !!(env && env.remote), want: true,
      });
      // A joined org's widget talks to its own org through that org's worker; a Home widget through the board.
      W.api = (method, path, body) => (W.env.api || host.api)(method, path, body);
      // The digest, the newest revision and the summary move together. A cached message older than what this card
      // already knew keeps the card's (with its summary, or "could not be loaded"); otherwise it brings all three.
      const w = m.widget;
      if (prev && behind(prev, w.rev, w.bundle_sha256)) {
        for (const f of ['sha', 'shaAhead', 'knownRev', 'summaryRev', 'summaryNow', 'summaryUnknown']) W[f] = prev[f];
      } else {
        W.sha = w.bundle_sha256;
        W.shaAhead = false;
        W.knownRev = W.summaryRev = w.rev;
        W.summaryNow = w.summary || '';
        W.summaryUnknown = false;
      }
      // Task #360: an ended Home widget is unpinned (R2: a joined org's widget never touches Home's pins).
      if (scope === 'local' && !(env && env.remote) && w.mode === 'live' && w.ended) bannerClearIf(m.conversation_id, m.id);
      cards.set(k, W);
      W.card = build(W);
      W.card._lw = W;
      slot.replaceWith(W.card);
      observe(W, 0);
      return W.card;
    }

    function build(W) {
      const w = W.m.widget, live = w.mode === 'live';
      W.badge = el('span', { class: 'lw-badge' });
      W.priv = el('span', { class: 'lw-private', 'data-tip': 'Part of this widget is sent only to you', hidden: true },
        ico('lock', 11), el('span', { text: 'Private to you' }));
      W.title = el('span', { class: 'lw-title', text: w.title });
      const tool = (name, label, fn, cls) => el('button', { type: 'button', class: 'lw-tool' + (cls ? ' ' + cls : ''), 'aria-label': label,
        'data-tip': label, onclick: fn }, ico(name));
      W.expandBtn = tool('expand', 'Open full view', () => expand(W));
      W.reloadBtn = tool('reload', 'Reload widget', () => reload(W), 'desk');
      W.collapseBtn = tool(collapsed.has(W.key) ? 'open' : 'collapse', collapsed.has(W.key) ? 'Expand widget' : 'Collapse widget',
        () => toggleCollapse(W), 'desk');
      W.moreBtn = tool('more', 'More', (ev) => openMore(W, ev.currentTarget));
      W.closeBtn = tool('close', 'Close full view', () => collapseFull(W), 'close');
      W.closeBtn.hidden = true;
      // Task #356: Float (desktop picture-in-picture, phone top dock); the dock's own one-tap collapse.
      W.floatBtn = tool('float', 'Float widget', () => toggleFloat(W), 'float');
      W.floatBtn.setAttribute('aria-pressed', 'false');
      W.dockBtn = tool('collapse', 'Collapse dock', () => toggleDockMin(W), 'dockt');
      W.dockBtn.hidden = true;
      W.tools = el('div', { class: 'lw-tools' }, W.dockBtn, W.expandBtn, W.floatBtn, W.reloadBtn, W.collapseBtn, W.moreBtn, W.closeBtn);
      // Task #361: a quiet "Pinned" chip for this viewer's banner pin (a span outside the tools: keyboard and drag unchanged).
      W.pinned = el('span', { class: 'lw-pinned', 'data-tip': 'Pinned to banner — shows when scrolled past', hidden: true },
        ico('pin', 11), el('span', { class: 'lw-pinned-txt', text: 'Pinned' }));
      W.head = el('div', { class: 'lw-head' }, ico('widget'), W.title, W.badge, W.pinned, W.priv, W.tools);
      W.head.addEventListener('pointerdown', (ev) => startDrag(W, ev));
      W.body = el('div', { class: 'lw-body' });
      W.body.style.height = heightHint(w.height_hint) + 'px';
      W.box = el('div', { class: 'lw-frame-box', tabindex: '-1', role: 'group',
        'aria-label': `${w.title}. Enter to use the widget, Escape to leave it.` });
      W.hint = el('span', { class: 'lw-hint', text: live ? 'Enter to play · Esc to leave' : 'Enter to use · Esc to leave' });
      W.box.append(W.body, W.hint);
      W.text = el('div', { class: 'lw-text', hidden: true });
      W.strip = live ? el('div', { class: 'lw-strip', role: 'status' }) : null;
      W.summary = el('div', { class: 'lw-summary', hidden: true });
      W.grip = el('div', { class: 'lw-grip', 'aria-hidden': 'true' });
      W.grip.addEventListener('pointerdown', (ev) => startResize(W, ev));
      const card = el('div', { class: 'lw-card' + (live ? ' is-live' : ''), 'data-widget-mid': W.mid },
        W.head, W.summary, W.box, W.text, W.strip, W.grip);
      card.addEventListener('keydown', (ev) => onKey(W, ev));
      W.box.addEventListener('keydown', (ev) => {
        if ((ev.key === 'Enter' || ev.key === ' ') && ev.target === W.box) { ev.preventDefault(); enterFrame(W); }
      });
      W.card = card;
      card.dataset.state = collapsed.has(W.key) ? 'collapsed' : 'waiting';
      paint(W);
      return card;
    }

    function paint(W) {
      const w = W.m.widget, st = W.state, live = w.mode === 'live';
      const ended = st ? st.ended : w.ended;
      const offline = live && !ended && !host.connected();
      let cls = 'lw-badge', label = 'Static';
      if (W.failed) { cls += ' bad'; label = 'Error'; }
      else if (live && ended) { cls += ' ended'; label = 'Ended'; }
      else if (offline) { cls += ' warn'; label = 'Reconnecting'; }
      else if (live) { cls += ' live'; label = 'Live'; }
      W.badge.className = cls; W.badge.textContent = label;
      W.title.textContent = (st && st.title) || w.title;
      const mine = st ? st.private != null : !!w.has_private;
      W.priv.hidden = !mine || !!ended || host.isPhone() || !!W.floating;   // Task #357: a floating header has no room for it
      W.pinned.hidden = !isPinned(W);
      const isCollapsed = collapsed.has(W.key);
      W.card.classList.toggle('is-collapsed', isCollapsed);
      W.box.hidden = isCollapsed;
      W.summary.hidden = !isCollapsed;
      W.summary.textContent = shownSummary(W);
      W.collapseBtn.replaceChildren(ico(isCollapsed ? 'open' : 'collapse'));
      W.collapseBtn.setAttribute('aria-label', isCollapsed ? 'Expand widget' : 'Collapse widget');
      W.collapseBtn.dataset.tip = isCollapsed ? 'Expand widget' : 'Collapse widget';
      floatLabel(W, !!W.floating);                   // Task #356: 'Float widget' on a desktop, 'Dock at the top' on a phone
      if (W.strip) paintStrip(W, offline, ended, mine);
      schedulePin();
    }

    function controllerName(W) {
      const c = (W.state && W.state.controller) || W.m.widget.controller;
      return c ? (c.display_name || c.handle || 'the controller') : 'the controller';
    }

    function paintStrip(W, offline, ended, mine) {
      const s = W.strip, who = controllerName(W), r = W.receipt;
      s.className = 'lw-strip';
      const parts = [];
      const lock = (host.isPhone() || W.floating) && mine && !ended
        ? el('span', { class: 'lw-private' }, ico('lock', 11), el('span', { text: 'Private to you' })) : null;
      if (ended) {
        parts.push(ico('ok', 13), el('span', { text: `${who} ended this widget` }));
      } else if (offline) {
        s.classList.add('warn');
        parts.push(ico('warn', 13), el('span', { text: 'Offline · actions are paused until Lyra reconnects' }));
      } else if (W.sending) {
        s.classList.add('pending');
        parts.push(el('span', { class: 'lw-spin' }), el('span', {}, el('b', { text: W.sending }), ` sent · waiting for ${who}`));
      } else if (r && r.status === 'pending' && W.slow) {
        s.classList.add('warn');
        parts.push(ico('clock', 13), el('span', { text: `Delivered to ${who}, no answer yet` }),
          el('button', { type: 'button', class: 'lw-act r', onclick: () => withdraw(W) }, 'Withdraw'));
      } else if (r && r.status === 'pending') {
        s.classList.add('pending');
        parts.push(el('span', { class: 'lw-spin' }), el('span', {}, el('b', { text: r.action }), ` delivered · waiting for ${who}`));
      } else if (r && r.status === 'applied' && W.fresh) {
        s.classList.add('done');
        parts.push(ico('ok', 13), el('span', { text: `Your ${r.action} was applied` }),
          r.applied_rev ? el('span', { class: 'r tnum', text: 'rev ' + r.applied_rev }) : null);
      } else if (r && r.status === 'rejected' && W.dismissed !== r.id) {
        s.classList.add('error');
        parts.push(ico('err', 13), el('span', { text: `${who} didn't apply it${r.reason ? ': ' + r.reason : '.'}` }),
          el('button', { type: 'button', class: 'lw-act r', onclick: () => { W.dismissed = r.id; paint(W); } }, 'Dismiss'));
      } else if (W.problem) {
        s.classList.add('error');
        parts.push(ico('err', 13), el('span', { text: W.problem }),
          el('button', { type: 'button', class: 'lw-act r', onclick: () => { W.problem = null; paint(W); } }, 'Dismiss'));
      } else {
        parts.push(ico('route', 13), el('span', {}, 'Actions go to ', el('b', { text: who })),
          W.updatedAt ? el('span', { class: 'r tnum lw-ago', 'data-at': W.updatedAt, text: ago(W.updatedAt) }) : null);
      }
      s.replaceChildren(...[lock, ...parts].filter(Boolean));
    }
    function ago(at) {
      const s = Math.max(0, Math.round(Date.now() / 1000 - at));
      return 'Updated ' + (s < 60 ? s + ' s' : s < 3600 ? Math.round(s / 60) + ' min' : Math.round(s / 3600) + ' h') + ' ago';
    }
    setInterval(() => {
      for (const n of document.querySelectorAll('.lw-ago[data-at]')) n.textContent = ago(Number(n.dataset.at));
    }, 15000);

    // ---- loading a frame ----
    async function load(W) {
      if (W.loading || W.frame || collapsed.has(W.key)) return;
      if (W.remote && !trusted.has(trustKey(W))) { showTrust(W); return; }
      if (W.env.supported === false) { showFailure(W, `${W.env.orgName || 'This org'} runs an older Lyra without widgets.`, false); return; }
      if (!hasRoom(W)) return;                    // an overscan card waits until it is on screen
      W.loading = true;
      W.failed = false;
      W.card.dataset.state = 'loading';
      const gen = W.gen = (W.gen || 0) + 1;
      // Both reads are for one digest. If the state, a 409 or an event names another one meanwhile, this HTML is
      // never run: the load starts again for the newer digest (or asks again, for a joined org's widget).
      const reqSha = W.sha;
      const stateRead = fetchState(W);
      stateRead.catch(() => {});
      let html = null, state = null, changed = null, failure = null;
      try { html = await bundle(W, reqSha); } catch (e) { if (e && e.changed) changed = e.changed; else failure = e; }
      try { state = await stateRead; } catch (e) { if (!failure && !changed) failure = e; }
      if (gen !== W.gen || cards.get(W.key) !== W) return;
      W.loading = false;
      if (state) { seenRev(W, state.rev); noteSummary(W, state.summary, state.rev); }
      const moved = state && state.bundle_sha256 && state.bundle_sha256 !== reqSha ? state.bundle_sha256 : null;
      const target = moved || changed || (W.sha !== reqSha ? W.sha : null);
      if (target) {
        adopt(W, target, !moved);                 // without a moved state, a 409 named it (or an event already did)
        if (W.remote && !trusted.has(trustKey(W))) {
          // The approval names what will run: take the summary that goes with the new digest first.
          // Until a read for it answers, this digest's summary is unknown: the old version's text is not it, and a
          // remount while the read is out (which voids it) keeps saying so, with Retry.
          if (!state || state.bundle_sha256 !== W.sha) {
            unknownSummary(W);
            try {
              const now = await fetchState(W);
              if (gen === W.gen && cards.get(W.key) === W && now.bundle_sha256 === W.sha) {
                seenRev(W, now.rev);
                noteSummary(W, now.summary, now.rev);
              }
            } catch (_e) { /* it stays unknown (Retry) */ }
            if (gen !== W.gen || cards.get(W.key) !== W) return;
          }
          showTrust(W);
        } else if (spend(W)) load(W);
        else showFailure(W, "This widget didn't start.", true);
        return;
      }
      if (failure) {
        showFailure(W, failure.integrity ? 'This widget failed its integrity check and was not run.'
          : errorCode(failure) === 'widget_bundle_unavailable' ? 'This widget is no longer available.' : "This widget didn't start.", !failure.integrity);
        return;
      }
      if (!W.card || !W.card.isConnected) {          // R4: the thread moved on while the bundle was read: build nothing
        if (W.card) W.card.dataset.state = 'unmounted';
        return;
      }
      W.state = newest(W.state, state);
      W.updatedAt = state.updated_at;
      mergeReceipt(W, state.my_action);
      armSlow(W);
      paint(W);
      frame(W, html, reqSha, state);
    }

    // Bundles are content addressed: the read names the digest it expects (cacheable while it matches), and a
    // 409 bundle_changed says which digest is current now. Nothing runs unless its bytes hash to the digest.
    async function bundle(W, sha) {
      sha = sha || W.sha;
      if (bundles.has(sha)) return bundles.get(sha);
      let res;
      try {
        res = await W.api('GET', `/api/v1/messages/${W.mid}/widget/bundle?sha256=${sha}`);
      } catch (e) {
        const cur = e && e.data && e.data.error === 'bundle_changed' ? String(e.data.current_sha256 || '') : '';
        if (SHA_RE.test(cur) && cur !== sha) throw { changed: cur };
        throw e;
      }
      if (!res || res.sha256 !== sha || typeof res.html !== 'string' || await sha256Hex(res.html) !== sha) {
        throw { integrity: true };
      }
      bundles.set(sha, res.html);
      return res.html;
    }

    // ahead: the digest came from a 409, which names no revision (it is newer than W.knownRev).
    function adopt(W, sha, ahead) {
      if (!SHA_RE.test(sha) || sha === W.sha) return false;
      W.sha = sha;
      W.shaAhead = !!ahead;
      return true;
    }

    // A 409 bundle_changed is followed at most twice per operation (a load, a swap); a frame that starts resets it.
    function spend(W) { return (W.follows = (W.follows || 0) + 1) <= 2; }
    function newest(a, b) { return !a ? b : !b ? a : (b.rev >= a.rev ? b : a); }
    function mergeReceipt(W, r) {
      // A settled receipt never goes back to pending, and an older action never replaces a newer one.
      const cur = W.receipt;
      if (!r || (cur && (r.id < cur.id || (r.id === cur.id && cur.status !== 'pending' && r.status === 'pending')))) return false;
      W.receipt = r;
      return true;
    }

    // The controller replaced a live widget's HTML. Home: stage the verified bundle and a state read for that digest
    // together while the old frame keeps running on its own state, then swap frames in place with the newest matching
    // state and the widget's saved UI state. A joined org's widget is unmounted and asks to run again: the viewer
    // approved the old bundle, not this one.
    async function swap(W, sha, ahead) {
      if (!adopt(W, sha, ahead)) return;
      if (W.remote) {
        // Its callers note the summary that came with this digest first; a digest from a 409 comes without one.
        if (ahead) unknownSummary(W);
        if (W.expanded) collapseFull(W);
        if (W.floating) dock(W, false);
        teardownFrame(W);
        if (!collapsed.has(W.key)) showTrust(W);
        return;
      }
      if (!W.frame || collapsed.has(W.key)) return;           // the next mount reads the new digest
      const token = W.swapToken = {}, gen = W.gen;
      let html, st;
      try {
        [html, st] = await Promise.all([bundle(W, sha), fetchState(W)]);
      } catch (e) {
        if (W.swapToken !== token || W.gen !== gen) return;
        W.swapToken = null;
        if (e && e.changed && spend(W)) { swap(W, e.changed, true); return; }
        showFailure(W, e && e.integrity ? 'This widget failed its integrity check and was not run.' : "This widget didn't start.", true);
        return;
      }
      if (W.swapToken !== token || W.gen !== gen || cards.get(W.key) !== W || !W.frame) return;
      if (!W.card || !W.card.isConnected) {                 // R3: the thread moved on: retire the old frame, build none
        teardownFrame(W);
        if (W.card) W.card.dataset.state = 'unmounted';
        return;
      }
      W.swapToken = null;
      if (st.bundle_sha256 && st.bundle_sha256 !== sha) {     // swapped again meanwhile: follow, within the budget
        if (spend(W)) swap(W, st.bundle_sha256);
        else showFailure(W, "This widget didn't start.", true);
        return;
      }
      W.state = newest(W.state, st);
      const boot = W.state && (!W.state.bundle_sha256 || W.state.bundle_sha256 === sha) ? W.state : st;
      seenRev(W, st.rev);
      noteSummary(W, st.summary, st.rev);
      mergeReceipt(W, st.my_action);
      const keepH = W.body.style.height;
      teardownFrame(W, true);
      W.body.style.height = keepH;
      frame(W, html, sha, boot);
    }

    function fetchState(W) {
      return W.api('GET', `/api/v1/messages/${W.mid}/widget`);
    }

    function frame(W, html, sha, state) {
      W.frameSha = sha || W.sha;
      W.frameState = state || W.state;
      W.nonce = nonce();
      W.booted = false;
      W.port = null;
      W.html = '<!doctype html><html><head><meta charset="utf-8">' +
        `<meta http-equiv="Content-Security-Policy" content="${FRAME_CSP}">` +
        '<style>' + KIT_CSS + '</style><script>(' + bridge.toString() + ')(' + JSON.stringify(W.nonce) + ',' +
        JSON.stringify(features(W)) + ');</' + 'script></head>' +
        html;
      W.frame = el('iframe', { class: 'lw-frame', sandbox: 'allow-scripts', title: W.m.widget.title,
        referrerpolicy: 'no-referrer', loading: 'eager' });
      W.frame.style.height = W.body.style.height;
      W.body.replaceChildren(W.frame);
      W.body.classList.remove('is-msg');
      W.frame.src = host.assetUrl('widget-frame.html');
      clearTimeout(W.readyTimer);
      W.readyTimer = setTimeout(() => { if (!W.ready) showFailure(W, "This widget didn't start.", true); }, READY_MS);
      touch(W);
      makeRoom(W);
    }

    // mode stays 'expanded' for full view (the v1 contract widgets already read); Task #356 adds 'float' and the frame's
    // height outside inline (availableHeight, also --lw-full-h inside the frame).
    function viewport(W) {
      const mode = W.floating ? 'float' : W.expanded ? 'expanded' : 'inline';
      return { mode, pointer: host.isPhone() ? 'coarse' : 'fine', capped: !!W.capped && mode === 'inline',
        visible: !!W.visible || !!W.floating, availableHeight: mode === 'inline' ? null : (W.availH || null) };
    }
    function postViewport(W) { if (W.port) W.port.postMessage({ type: 'lw:viewport', viewport: viewport(W) }); }
    function chatOn(W) { return W.m.widget.mode === 'live' && (!W.remote || W.env.v2 === true); }
    function faceSource(W) { return typeof (W.env.person || host.person) === 'function'; }
    function features(W) { return { avatars: faceSource(W), chat: chatOn(W), float: true }; }
    // A frame only ever hears state for the bundle it runs: the newest such state, else the state it booted with.
    function frameState(W) {
      const s = W.state;
      return s && (!s.bundle_sha256 || s.bundle_sha256 === W.frameSha) ? s : W.frameState;
    }
    function postState(W) {
      if (W.port && frameState(W) === W.state) W.port.postMessage({ type: 'lw:state', state: stateFor(W) });
    }
    function stateFor(W) {
      const s = frameState(W) || {};
      return { rev: s.rev, mode: s.mode || W.m.widget.mode, title: s.title, summary: s.summary, ended: !!s.ended,
        public: s.public == null ? {} : s.public, private: s.private == null ? null : s.private,
        recent_chat: chatOn(W) && Array.isArray(s.recent_chat) ? s.recent_chat.map((x) => chatLine(W, x)).filter(Boolean) : [] };
    }
    // One silent chat line as a frame sees it: plain fields only (the frame renders text, never markup).
    function chatLine(W, d) {
      const id = Number(d && (d.id != null ? d.id : d.chat_id));
      if (!Number.isSafeInteger(id) || id <= 0 || typeof d.body !== 'string') return null;
      const s = d.sender && typeof d.sender === 'object' ? d.sender : {};
      const str = (v) => (typeof v === 'string' ? v : '');
      return { id, widget_message_id: W.mid, body: d.body, created_at: Number(d.created_at) || 0,
        sender: { id: Number.isSafeInteger(s.id) ? s.id : null, handle: str(s.handle), display_name: str(s.display_name), kind: str(s.kind) } };
    }

    function connect(W) {
      const ch = new MessageChannel();
      W.port = ch.port1;
      W.port.onmessage = ({ data }) => onPort(W, data);
      const v = W.state && W.state.viewer || {};
      const state = stateFor(W);
      W.frame.contentWindow.postMessage({ type: 'lw:init', version: 1, nonce: W.nonce,
        viewer: { id: v.id, name: v.display_name || v.handle, kind: v.kind, isController: !!v.is_controller },
        theme, viewport: viewport(W), state, local: W.local || null }, '*', [ch.port2]);
      // Chat lines the boot state already holds are not sent again; lines that came while the frame started follow it.
      W.chatIds = new Set(state.recent_chat.map((x) => x.id));
      W.chatFloor = state.recent_chat.reduce((a, x) => Math.max(a, x.id), 0);
      const queued = W.chatQueue || [];
      W.chatQueue = null;
      for (const line of queued) pushChat(W, line);
    }

    // ---- Task #356: silent chat and avatars through the port ----
    function pushChat(W, line) {
      if (!line || !chatOn(W)) return;
      // R3: while a frame is being made (a cold load after its state read, a hot swap, a frame still starting) lines wait
      // for it; its boot state's recent_chat and floor then decide which of them it has not seen.
      if (W.loading || W.swapToken || (W.frame && !W.port)) {
        (W.chatQueue || (W.chatQueue = [])).push(line);
        if (W.chatQueue.length > 100) W.chatQueue.shift();
        return;
      }
      if (!W.port) return;
      if (line.id <= W.chatFloor || W.chatIds.has(line.id)) return;
      W.chatIds.add(line.id);
      if (W.chatIds.size > 400) W.chatIds = new Set(Array.from(W.chatIds).slice(-200));
      W.port.postMessage({ type: 'lw:chat', message: line });
    }
    function answer(W, port, id, ok, extra) {
      if (port && W.port === port) port.postMessage(Object.assign({ type: 'lw:call-result', id, ok }, extra));
    }
    const CHAT_ERRORS = { widget_chat_rate: ['rate_limited', 'Too many chat lines. Wait a few seconds.'],
      rate_limited: ['rate_limited', 'Too many messages. Wait a moment.'], widget_ended: ['ended', 'This widget has ended.'],
      widget_not_live: ['not_allowed', 'This widget takes no chat.'], not_member: ['not_allowed', 'You can’t chat in this widget.'],
      forbidden: ['not_allowed', 'You can’t chat in this widget.'], guest_token_read_only: ['not_allowed', 'You can’t chat in this widget.'],
      guest_dm_one_way: ['not_allowed', 'You can’t chat in this widget.'], credential_rejected: ['rejected', 'Lyra does not send a line that looks like a secret.'] };
    async function chatSend(W, m) {
      const port = W.port, fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      const st = frameState(W);
      if (!chatOn(W)) return fail('not_allowed', 'This widget takes no chat.');
      if (st && st.ended) return fail('ended', 'This widget has ended.');
      if (!host.connected()) return fail('offline', 'Lyra is offline.');
      // Like an action: the click or key happened in this frame, which holds focus.
      if (document.activeElement !== W.frame || !gesture()) return fail('no_gesture', 'Sending needs a click or a key press.');
      const body = typeof m.body === 'string' ? m.body.trim() : '';
      if (!body || chatCount(body) > CHAT_MAX) return fail('bad_body', 'A chat line takes 1 to 300 characters.');
      if (W.chatSending) return fail('busy', 'The last line is still on its way.');
      W.chatSending = true;
      try {
        const res = await W.api('POST', `/api/v1/messages/${W.mid}/widget/chat`, { body });
        const line = chatLine(W, res && res.message);
        answer(W, port, m.id, true, { result: line });
        if (W.port === port) pushChat(W, line);
      } catch (e) {
        const [code, text] = CHAT_ERRORS[errorCode(e)] || ['rejected', errorText(e, 'The line was not sent.')];
        fail(code, text);
      } finally {
        W.chatSending = false;
      }
    }
    async function chatList(W, m) {
      const port = W.port, q = [];
      if (!chatOn(W)) return answer(W, port, m.id, false, { error: { code: 'not_allowed', message: 'This widget takes no chat.' } });
      if (W.chatListing) return answer(W, port, m.id, false, { error: { code: 'busy', message: 'The last read is still on its way.' } });
      W.chatListing = true;
      if (Number.isSafeInteger(m.afterId) && m.afterId >= 0) q.push('after_id=' + m.afterId);
      if (Number.isSafeInteger(m.limit) && m.limit >= 1 && m.limit <= 100) q.push('limit=' + m.limit);
      try {
        const res = await W.api('GET', `/api/v1/messages/${W.mid}/widget/chat` + (q.length ? '?' + q.join('&') : ''));
        answer(W, port, m.id, true, { result: (res && Array.isArray(res.messages) ? res.messages : []).map((x) => chatLine(W, x)).filter(Boolean) });
      } catch (e) {
        answer(W, port, m.id, false, { error: { code: 'rejected', message: errorText(e, 'The chat could not be read.') } });
      } finally {
        W.chatListing = false;
      }
    }
    // Only people the host already shows this viewer there (conversation, org); anyone else is null, like an unknown id.
    function faceFor(W, p) {
      let cache = faceCache.get(W.scope);
      if (!cache) faceCache.set(W.scope, cache = new Map());
      const s = faceSpec(p), preset = 'p|' + s.bg + '|' + s.fg + '|' + s.text;
      const k = s.image ? 'i|' + s.image + '|' + preset : preset;
      if (cache.has(k)) return cache.get(k);
      const svg = presetSvg(s), resolve = W.env.resolveImage || host.resolveImage;
      const job = s.image
        ? downscale(typeof resolve === 'function' ? resolve(s.image) : s.image).then((d) => d || svg, () => svg)
        : Promise.resolve(svg);
      cache.set(k, job);
      if (cache.size > 300) cache.delete(cache.keys().next().value);
      return job;
    }
    async function facesFor(W, ids) {
      const person = W.env.person || host.person, out = {};
      const cid = W.m.conversation_id != null ? W.m.conversation_id : W.env.convId;
      const list = (Array.isArray(ids) ? ids : []).slice(0, 64).map(String).filter((x) => /^[0-9]{1,19}$/.test(x));
      await Promise.all(list.map(async (id) => {
        let p = null;
        try { p = typeof person === 'function' ? person(Number(id), cid) : null; } catch (_e) { p = null; }
        out[id] = p ? await faceFor(W, p).catch(() => null) : null;
      }));
      return out;
    }
    // R3: the ids a frame asked for (at most 64, the newest kept), each with the newest resolve started for it. Ids are
    // registered before any await, an older resolve (a picture still decoding) never overwrites a newer face, and nothing
    // is kept for a frame that has gone. W.faces holds what the frame was last given.
    function watchFaces(W, ids) {
      const list = (Array.isArray(ids) ? ids : []).slice(0, 64).map(String).filter((x) => /^[0-9]{1,19}$/.test(x));
      if (!W.faceIds) W.faceIds = new Map();
      for (const id of list) { W.faceIds.delete(id); W.faceIds.set(id, 0); }
      while (W.faceIds.size > 64) {
        const old = W.faceIds.keys().next().value;
        W.faceIds.delete(old);
        if (W.faces) delete W.faces[old];
      }
      return list;
    }
    async function resolveFaces(W, list) {
      const port = W.port, seq = W.faceSeq = (W.faceSeq || 0) + 1;
      for (const id of list) if (W.faceIds && W.faceIds.has(id)) W.faceIds.set(id, seq);
      const got = await facesFor(W, list);
      if (!port || W.port !== port || !W.faceIds) return null;
      if (!W.faces) W.faces = {};
      return { port, got, newest: new Set(list.filter((id) => W.faceIds.get(id) === seq)) };
    }
    async function faces(W, m) {
      const list = watchFaces(W, m.ids), r = await resolveFaces(W, list);
      if (!r) return;
      const out = {};
      for (const id of list) {
        if (r.newest.has(id)) out[id] = W.faces[id] = r.got[id];
        else out[id] = Object.prototype.hasOwnProperty.call(W.faces, id) ? W.faces[id] : r.got[id];   // a newer resolve owns it
      }
      answer(W, r.port, m.id, true, { result: out });
    }
    // A person's avatar changed (or someone became visible): frames hear only the ids they asked for.
    async function avatarsChanged(scope) {
      for (const W of Array.from(cards.values())) {
        if ((scope && W.scope !== scope) || !W.port || !W.faceIds || !W.faceIds.size) continue;
        const r = await resolveFaces(W, Array.from(W.faceIds.keys()));
        if (!r) continue;
        const diff = {};
        for (const id of r.newest) if (r.got[id] !== W.faces[id]) diff[id] = W.faces[id] = r.got[id];
        if (Object.keys(diff).length) r.port.postMessage({ type: 'lw:avatars', avatars: diff });
      }
    }

    function onPort(W, m) {
      if (!m || typeof m.type !== 'string') return;
      if (m.type === 'lw:ready') {
        W.ready = true;
        clearTimeout(W.readyTimer);
        W.failed = false;
        W.follows = 0;
        if (W.problem === UPDATING) W.problem = null;      // the new version is running: act again
        W.card.dataset.state = 'ready';
        paint(W);
      } else if (m.type === 'lw:resize') {
        size(W, Number(m.height) || 0);
      } else if (m.type === 'lw:act') {
        act(W, m);
      } else if (m.type === 'lw:chat-send') {
        chatSend(W, m);
      } else if (m.type === 'lw:chat-list') {
        chatList(W, m);
      } else if (m.type === 'lw:avatars') {
        if (faceSource(W)) faces(W, m); else answer(W, W.port, m.id, true, { result: {} });
      } else if (m.type === 'lw:escape') {
        if (W.floating) dock(W); else if (W.expanded) W.closeBtn.focus(); else W.box.focus();
      } else if (m.type === 'lw:expand') {
        if (document.activeElement === W.frame && gesture()) expand(W);
      } else if (m.type === 'lw:local') {
        try { const raw = JSON.stringify(m.data); if (raw && raw.length <= LOCAL_MAX) W.local = JSON.parse(raw); } catch (_e) { /* ignore */ }
      } else if (m.type === 'lw:announce') {
        const now = Date.now();
        if (!W.lastAnnounce || now - W.lastAnnounce > 2000) { W.lastAnnounce = now; announce(String(m.text || '').slice(0, 200)); }
      } else if (m.type === 'lw:error') {
        W.errors = (W.errors || 0) + 1;

      }
    }

    function size(W, h) {
      if (!W.frame || h <= 0) return;
      // R5 (#3216): a stage height (full view, float) never becomes the inline content height snapInline() returns to.
      if (W.expanded || W.floating) { fit(W); return; }
      W.contentH = h;
      const before = W.card.getBoundingClientRect();
      const limit = heightCap();
      const shown = Math.max(96, Math.min(h, limit));
      const capped = h > limit;
      W.frame.style.height = shown + 'px';
      W.body.style.height = shown + 'px';
      if (capped !== !!W.capped) {
        W.capped = capped;
        W.port && W.port.postMessage({ type: 'lw:viewport', viewport: viewport(W) });
        W.more && W.more.remove();
        W.more = capped ? el('div', { class: 'lw-more' }, el('button', { type: 'button', class: 'lw-showall', onclick: () => expand(W) },
          ico('expand', 14), 'Show all')) : null;
        if (W.more) W.box.append(W.more);
      }
      // Keep the reader in place when a widget above them changes height (browsers without scroll anchoring).
      const box = host.messagesBox();
      if (box && !CSS.supports('overflow-anchor', 'auto')) {
        const after = W.card.getBoundingClientRect(), top = box.getBoundingClientRect().top;
        if (before.bottom <= top + 1) box.scrollTop += after.height - before.height;
      }
    }

    function unload(W) {
      if (!W.frame && !W.loading) return;            // R6: a load still out counts against the cap, so it can be cancelled
      if (W.frame) W.body.style.height = W.body.getBoundingClientRect().height + 'px';    // hold the space: the thread never jumps
      teardownFrame(W);
      W.card.dataset.state = 'unmounted';
      W.body.replaceChildren(el('div', { class: 'lw-skel', 'aria-hidden': 'true' }));
    }
    // keepChat: a hot swap hands the lines that came while it staged to the frame it builds next.
    function teardownFrame(W, keepChat) {
      clearTimeout(W.readyTimer); clearTimeout(W.slowTimer);
      if (W.port) { try { W.port.close(); } catch (_e) { /* closed */ } }
      W.port = null; W.ready = false; W.booted = false; W.html = null; W.swapToken = null; W.faces = null; W.faceIds = null;
      if (!keepChat) W.chatQueue = null;
      if (W.frame) W.frame.remove();
      W.frame = null;
      W.gen = (W.gen || 0) + 1;
      W.loading = false;
      mountedOrder = mountedOrder.filter((x) => x !== W);
    }
    function teardown(W, forget) {
      if (W.expanded) collapseFull(W, false);
      if (W.floating) dock(W, false, false);
      clearTimeout(W.freshTimer);
      if (W.onDocKey) document.removeEventListener('keydown', W.onDocKey, true);
      teardownFrame(W);
      if (W.card && W.obs) { W.obs.near.unobserve(W.card); W.obs.far.unobserve(W.card); W.obs.seen.unobserve(W.card); }
      if (W.card) W.card._lw = null;
      if (forget) cards.delete(W.key);
    }

    function reload(W) {
      teardownFrame(W);
      W.failed = false;
      W.follows = 0;
      W.body.replaceChildren();
      paint(W);
      load(W);
    }

    function showFailure(W, text, retry) {
      teardownFrame(W);
      W.failed = true;
      W.card.dataset.state = 'error';
      W.body.classList.add('is-msg');
      W.body.replaceChildren(el('div', { class: 'lw-dead' }, el('span', { text }),
        el('span', { class: 'lw-btns' }, retry ? el('button', { type: 'button', class: 'quiet', onclick: () => reload(W) }, 'Reload') : null,
          el('button', { type: 'button', class: 'quiet', onclick: () => toggleText(W, true) }, 'View as text'))));
      paint(W);
    }

    function showTrust(W) {
      W.card.dataset.state = 'trust';
      W.body.style.height = '';
      W.body.classList.add('is-msg');
      const org = W.env.orgName || 'a joined org';
      W.body.replaceChildren(el('div', { class: 'lw-trust' },
        el('b', { text: `Widget from ${org}` }),
        (W.trustSum = el('span', { class: 'lw-trust-sum' + (W.summaryUnknown ? ' muted' : ''),
          text: shownSummary(W) })),
        el('span', { class: 'muted', text: 'It runs sandboxed: no network, no access to your Lyra session.' }),
        el('span', { class: 'lw-btns' }, el('button', { type: 'button', class: 'lw-run', onclick: () => { trusted.add(trustKey(W)); W.body.replaceChildren(); load(W); } }, 'Run widget'),
          W.summaryUnknown ? el('button', { type: 'button', class: 'quiet lw-retry', onclick: () => retrySummary(W) }, 'Retry') : null,
          el('button', { type: 'button', class: 'quiet', onclick: () => toggleText(W, true) }, 'View as text'))));
    }

    async function retrySummary(W) {
      const gen = W.gen;
      let st = null;
      try { st = await fetchState(W); } catch (_e) { st = null; }
      if (cards.get(W.key) !== W || gen !== W.gen || W.card.dataset.state !== 'trust') return;
      if (!st) { if (W.trustSum) W.trustSum.textContent = 'Still unavailable. Try again later.'; return; }
      seenRev(W, st.rev);
      if (st.bundle_sha256 && st.bundle_sha256 !== W.sha) adopt(W, st.bundle_sha256);    // moved on again: still gated
      noteSummary(W, st.summary, st.rev);
      showTrust(W);
    }

    function toggleText(W, show) {
      const on = show === undefined ? W.text.hidden : show;
      W.text.hidden = !on;
      paintText(W);
      fit(W);                                        // R3: full view and float give the frame what the text view leaves
    }
    // The text view says what the card says now: the current summary (or that it could not be loaded), then the
    // author's text without the summary the server appended when the message was sent.
    function paintText(W) {
      if (!W.text || W.text.hidden) return;
      const author = authorText(W.m);
      W.text.replaceChildren(el('p', { class: 'lw-text-sum' + (W.summaryUnknown ? ' muted' : ''), text: shownSummary(W) }),
        author ? el('p', { class: 'muted', text: author }) : null);
      fit(W);                                        // a longer summary arriving live never pushes the strip out
    }

    // ---- actions ----
    async function act(W, m) {
      const reply = (ok, extra) => W.port && W.port.postMessage(Object.assign({ type: 'lw:act-result', id: m.id, ok }, extra));
      const fail = (code, message) => reply(false, { error: { code, message } });
      const st = frameState(W);                       // the revision this frame has shown, not one it has not seen
      if (!st || W.m.widget.mode !== 'live') return fail('static', 'This widget takes no actions.');
      if (W.swapToken || W.frameSha !== W.sha) {
        W.problem = UPDATING;
        paint(W);
        return fail('updating', UPDATING);
      }
      if (st.ended) return fail('ended', 'This widget has ended.');
      if (!host.connected()) return fail('offline', 'Lyra is offline.');
      // The click happened in this frame: it holds focus. (The bridge also checks the frame's own user activation.)
      if (document.activeElement !== W.frame || !gesture()) return fail('no_gesture', 'Actions need a click or a key press.');
      if (W.sending || (W.receipt && W.receipt.status === 'pending')) return fail('busy', 'The last action is still on its way.');
      if (typeof m.name !== 'string' || !/^[A-Za-z0-9_.-]{1,64}$/.test(m.name)) return fail('not_allowed', 'Unknown action.');
      W.sending = m.name;
      W.settled = false;
      W.problem = null;
      paint(W);
      try {
        const res = await W.api('POST', `/api/v1/messages/${W.mid}/widget/actions`,
          { expected_rev: st.rev, action: m.name, payload: m.payload == null ? {} : m.payload, client_action_id: String(m.id).slice(0, 128) });
        W.sending = null;
        if (mergeReceipt(W, res.action)) W.dismissed = null;
        armSlow(W);
        paint(W);
        reply(true, { result: { action_id: res.action.id, status: res.action.status } });
        // The controller may have answered before this 202 arrived: read the settled receipt.
        if (W.settled || res.action.status !== 'pending') refresh(W);
      } catch (e) {
        W.sending = null;
        const code = errorCode(e);
        const map = { stale_rev: ['stale_rev', 'The widget changed. Try again.'], action_busy: ['busy', 'Your last action is still pending.'],
          widget_ended: ['ended', 'This widget has ended.'], widget_action_rate: ['rate_limited', 'Too many actions. Wait a few seconds.'],
          guest_agent_disabled: ['not_allowed', 'You can’t act on this widget.'], not_member: ['not_allowed', 'You can’t act on this widget.'],
          controller_unavailable: ['not_allowed', `${controllerName(W)} can’t take actions right now.`],
          widget_state_too_large: ['too_large', 'That action is too large.'] };
        const [c, text] = map[code] || ['rejected', errorText(e, 'The action was not sent.')];
        W.problem = text;
        paint(W);
        fail(c, text);
        if (code === 'stale_rev') refresh(W);
      }
    }

    function armSlow(W) {
      clearTimeout(W.slowTimer);
      W.slow = false;
      if (W.receipt && W.receipt.status === 'pending') {
        const age = Date.now() / 1000 - (W.receipt.created_at || Date.now() / 1000);
        W.slowTimer = setTimeout(() => { W.slow = true; paint(W); }, Math.max(0, SLOW_MS - age * 1000));
      }
    }

    async function withdraw(W) {
      const r = W.receipt;
      if (!r || r.status !== 'pending') return;
      try {
        const res = await W.api('DELETE', `/api/v1/messages/${W.mid}/widget/actions/${r.id}`);
        W.receipt = res.action;
      } catch (e) {
        W.problem = errorCode(e) === 'already_resolved' ? null : errorText(e, 'Could not withdraw the action.');
      }
      armSlow(W);
      paint(W);
      refresh(W);
    }

    // Coalesced: one read in flight per widget; a newer event while it runs asks for one more.
    async function refresh(W) {
      if (W.refreshing) { W.again = true; return; }
      W.refreshing = true;
      try {
        do {
          W.again = false;
          const gen = W.gen;
          let st;
          try { st = await fetchState(W); } catch (_e) { break; }
          if (cards.get(W.key) !== W) return;
          // Superseded: the frame was replaced or a joined org's widget re-gated since this read left, or a newer
          // revision or digest is already known. Nothing from it is committed (the newer read or the swap owns it).
          if (gen !== W.gen || behind(W, st.rev, st.bundle_sha256)) continue;
          seenRev(W, st.rev);
          // With no frame (asking to run, unloaded, failed) the digest moves with the summary: the approval names both.
          if (!W.frame && st.bundle_sha256) adopt(W, st.bundle_sha256);
          noteSummary(W, st.summary, st.rev);
          const prev = W.receipt;
          if (mergeReceipt(W, st.my_action) && st.my_action.status === 'applied' && (!prev || prev.status !== 'applied' || prev.id !== st.my_action.id)) {
            W.fresh = true;
            clearTimeout(W.freshTimer);
            W.freshTimer = setTimeout(() => { W.fresh = false; paint(W); }, APPLIED_MS);
          }
          armSlow(W);
          if (!W.state || st.rev >= W.state.rev) {                  // never step back to an older revision
            W.state = st;
            W.updatedAt = st.updated_at;
            if (st.ended && W.scope === 'local' && !W.remote) bannerClearIf(convOf(W), W.mid);
            // New HTML: the swap stages it with its own state. The running frame only hears state for its bundle.
            if (W.frame && st.bundle_sha256 && st.bundle_sha256 !== W.frameSha) { if (!W.swapToken) swap(W, st.bundle_sha256); }
            else if (gen === W.gen) postState(W);
          }
          paint(W);
        } while (W.again);
      } finally {
        W.refreshing = false;
      }
    }

    function onEvent(type, d, scope) {
      // Task #360: an end unpins the widget from this viewer's banner even when its card is not mounted.
      if (type === 'widget' && d.ended && (scope || 'local') === 'local') bannerClearIf(d.conversation_id, d.message_id);
      // Task #363: the unloaded pin's banner follows its widget too. An end voids any read still out (it never brings the
      // banner back); a newer revision brings its summary.
      if (type === 'widget' && rec && rec.mid === d.message_id && (scope || 'local') === 'local') {
        if (d.ended) {
          const r = rec;
          recStop();
          rec = bannerGet(r.c) === r.mid ? (suppress(r), r) : null;   // R2: storage refused the clear: suppressed
        }
        else if (typeof d.summary === 'string' && !(rec.rev > d.rev)) { rec.summary = d.summary; rec.rev = d.rev; }
        schedulePin();
      }
      const W = cards.get(key(scope || 'local', d.message_id));
      if (!W) return;
      if (type === 'widget') {
        if (d.ended) {
          W.ended = true;
          if (W.card && W.card.querySelector('.lw-menu')) closeMenus();   // R2: its items (Pin to banner) are stale now
          syncPinned();
        }
        schedulePin();
        // An event older than what the card knows (a replay after a newer read, or before a digest a 409 named)
        // changes neither the summary nor the digest: a swap never adopts a digest without its own summary.
        const old = behind(W, d.rev, d.bundle_sha256);
        seenRev(W, d.rev);
        if (!old) noteSummary(W, d.summary, d.rev);
        if (!old && d.bundle_sha256 && d.bundle_sha256 !== W.sha) {
          swap(W, d.bundle_sha256);
          if (W.swapToken || W.remote) return;       // the swap reads the state itself (a second read would chase 409s)
        }
        if (W.state && d.rev <= W.state.rev && !d.ended) return;
        if (!W.frame && !W.strip) return;
        refresh(W);
      } else if (type === 'widget_action') {
        // Only our own receipt changes what we show (the transcript row is the board's). An action may settle before
        // its 202 arrives: while one is being sent, any settlement is read.
        if (W.sending) { W.settled = true; refresh(W); }
        else if (W.receipt && W.receipt.id === d.action_id) refresh(W);
      } else if (type === 'widget_chat') {
        pushChat(W, chatLine(W, d));            // Task #356: a silent line, to a running frame only (never a turn)
      }
    }

    function connection(up) {
      for (const W of cards.values()) {
        if (W.m.widget.mode !== 'live' || !W.card.isConnected) continue;
        paint(W);
        if (up) refresh(W);
      }
      if (up && rec) { rec.stale = true; rec.failed = 0; schedulePin(); }   // Task #363: read the unloaded pin again
    }

    // Leaving a thread (or signing out): no widget stays in full view or floats, and the pinned bar goes.
    function leave() {
      for (const W of cards.values()) if (W.expanded) collapseFull(W, false);
      if (floatW) dock(floatW, false);
      clearToasts();                                 // R2: no widget toast outlives the thread
      closeMenus();
      recStop();                                     // Task #363: a read still out for the unloaded pin is void
      if (pin) { pin.remove(); pin = null; }
    }
    // Task #363: the thread is on screen again (back from another tab, the phone's list or a joined chat).
    function resume() { schedulePin(); }

    function dropScope(scope) {
      for (const W of Array.from(cards.values())) if (W.scope === scope) teardown(W, true);
      for (const k of Array.from(trusted)) if (k.startsWith(scope + ':')) trusted.delete(k);
      faceCache.delete(scope);                     // Task #356: no avatar copy outlives its scope (sign-out, removal)
      if (scope === 'local' && pin) { pin.remove(); pin = null; }   // Task #360: no banner outlives the account
      if (scope === 'local') { recStop(); rec = null; }             // Task #363: nor its unloaded pin, nor a read for it
      if (scope === 'local') clearToasts();          // R2: nor a widget toast
      // Task #363: no repaint once the account goes (it would start a read for a pin with the session already over);
      // the next thread shown repaints through resume().
      if (scope !== 'local') paintPin();
    }

    // ---- collapse, full view, more ----
    function toggleCollapse(W) {
      if (W.expanded) collapseFull(W, false);
      if (W.floating) dock(W, false);
      if (collapsed.has(W.key)) collapsed.delete(W.key); else collapsed.add(W.key);
      writeCollapsed(collapsed);
      // Either way any read still out is void: a collapsed card mounts nothing, a reopened one starts afresh.
      teardownFrame(W);
      W.body.replaceChildren();
      if (collapsed.has(W.key)) W.card.dataset.state = 'collapsed';
      paint(W);
      if (!collapsed.has(W.key)) load(W);
      paintPin();
      (host.isPhone() ? W.moreBtn : W.collapseBtn).focus();
    }

    function expand(W) {
      if (W.expanded || collapsed.has(W.key)) return;
      // Full view and float never both: no reload either way. R4: not a return inline, so no distance or cap check here.
      if (W.floating) dock(W, false, false);
      W.expanded = true;                             // R5 (#3217): first, so the load below always has room (as float)
      if (!W.frame) load(W);
      W.returnTo = document.activeElement && W.card.contains(document.activeElement) ? document.activeElement : W.expandBtn;
      const rect = W.card.getBoundingClientRect();
      W.held = el('div', { class: 'lw-held', style: `height:${Math.round(rect.height)}px` }, ico('expand', 14), el('span', { text: 'Open in full view' }));
      W.card.after(W.held);
      W.card.classList.add('is-expanded');
      W.closeBtn.hidden = false;
      W.expandBtn.hidden = true;
      // The same element goes to the top layer: the frame is never moved, so it never reloads.
      if (typeof W.card.showPopover === 'function') {
        W.card.popover = 'manual';
        W.card.showPopover();
      }
      W.onDocKey = (ev) => {
        if (ev.key !== 'Escape' || ev.defaultPrevented || ev.target.closest?.('.lw-menu')) return;
        ev.preventDefault();
        ev.stopPropagation();
        collapseFull(W);
      };
      document.addEventListener('keydown', W.onDocKey, true);
      W.onStageResize = () => requestAnimationFrame(() => { if (W.expanded) fit(W); });
      root.addEventListener('resize', W.onStageResize);
      fit(W, true);
      W.closeBtn.focus();
      paintPin();                                    // R4: no pinned bar for a card shown in full view
    }

    // R4 (#3203): back inline at once, without the 160 ms height transition. Shrinking from the stage over 160 ms moved the
    // peers below out of view and back, and a peer that loaded again then took this card's frame (and a draft in it).
    function snapInline(W) {
      W.body.style.transition = 'none';
      if (W.frame) W.frame.style.transition = 'none';
      W.capped = null;
      if (W.frame && W.contentH) size(W, W.contentH);
      else {
        const h = heightHint(W.m.widget.height_hint) + 'px';
        W.body.style.height = h;
        if (W.frame) W.frame.style.height = h;
      }
      void W.card.offsetHeight;                      // apply the height before the transition comes back
      W.body.style.transition = '';
      if (W.frame) W.frame.style.transition = '';
    }

    function collapseFull(W, refocus = true) {
      if (!W.expanded) return;
      W.expanded = false;
      document.removeEventListener('keydown', W.onDocKey, true);
      root.removeEventListener('resize', W.onStageResize);
      if (W.card.matches(':popover-open')) W.card.hidePopover();
      W.card.removeAttribute('popover');
      W.card.classList.remove('is-expanded');
      W.closeBtn.hidden = true;
      W.expandBtn.hidden = false;
      W.held && W.held.remove();
      W.held = null;
      if (W.port) W.port.postMessage({ type: 'lw:viewport', viewport: viewport(W) });
      // Back to the inline size of its content (a fixed-height widget reports no new height), Show all recomputed.
      snapInline(W);
      if (!refocus) { paintPin(); return; }
      const ret = W.returnTo && W.returnTo.isConnected && !W.returnTo.hidden ? W.returnTo : W.expandBtn;
      ret.focus({ preventScroll: true });
      // Closing a popover may restore focus on its own afterwards; the keyboard goes back to where full view began.
      requestAnimationFrame(() => { if (!W.expanded && ret.isConnected && document.activeElement !== ret) ret.focus({ preventScroll: true }); });
      W.keepUntil = Date.now() + 2000;               // R6: just back inline, it gives up its frame last
      settle(W);                                     // R4: back inline, the distance and cap rules apply again
      paintPin();
    }

    // ---- Task #356: the Option A stage and float ----
    // Outside inline the frame fills what its stage leaves after the header, the live strip and an open text view, so
    // a widget at height: 100vh (or var(--lw-full-h)) never runs under the strip.
    function chrome(W) {
      return W.head.offsetHeight + (W.strip ? W.strip.offsetHeight : 0) + (W.text.hidden ? 0 : W.text.offsetHeight);
    }
    function dockHeight() { return Math.round(innerHeight * DOCK_SHARE); }
    function fit(W, force) {
      if (!W.expanded && !W.floating) return;
      const phone = host.isPhone();
      let stage, border = 2;
      if (W.floating && W.dockMode) { stage = dockHeight(); border = 1; }
      else if (W.floating) stage = floatRect ? floatRect.h : FLOAT_MIN.h;
      else if (phone) { stage = innerHeight; border = 0; }
      else stage = innerHeight - STAGE_GAP;
      const avail = Math.max(0, Math.round(stage - border - chrome(W)));
      if (W.frame) W.frame.style.height = avail + 'px';
      W.body.style.height = avail + 'px';
      if (force || avail !== W.availH) { W.availH = avail; postViewport(W); }
    }
    function composerTop() {
      const c = typeof host.composer === 'function' ? host.composer() : null;
      const r = c && c.getClientRects().length ? c.getBoundingClientRect() : null;
      return r && r.height ? Math.min(innerHeight, r.top) : innerHeight;
    }
    // Inside the window and above the composer; a resize keeps the corner it started from, a drag keeps the size.
    function clampRect(r, resize) {
      const floor = composerTop() - 8;
      let { x, y, w, h } = r;
      if (resize) { w = Math.min(w, innerWidth - 8 - x); h = Math.min(h, floor - y); }
      w = Math.max(FLOAT_MIN.w, Math.min(w, innerWidth - 16));
      h = Math.max(FLOAT_MIN.h, Math.min(h, floor - 8));
      x = Math.min(Math.max(8, x), Math.max(8, innerWidth - w - 8));
      y = Math.min(Math.max(8, y), Math.max(8, floor - h));
      return { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) };
    }
    function defaultRect() {
      const w = Math.min(480, Math.max(FLOAT_MIN.w, Math.round(innerWidth * 0.34)));
      const h = Math.min(400, Math.max(FLOAT_MIN.h, Math.round(innerHeight * 0.42)));
      return { x: innerWidth - w - 24, y: composerTop() - h - 16, w, h };
    }
    function placeFloat(W) {
      if (!W.floating) return;
      if (host.isPhone() !== W.dockMode) switchMode(W);       // R3: crossing 640 px moves between the dock and the float
      const s = W.card.style;
      if (W.dockMode) {
        // R3: a thread that is not on screen (another tab, the list) has no top to dock to: put the card back instead.
        const box = W.dockBox && W.dockBox.isConnected && W.dockBox.getClientRects().length ? W.dockBox : null;
        if (!box) { dock(W, false); return; }
        s.top = Math.max(0, Math.round(box.getBoundingClientRect().top)) + 'px';
        s.left = '0px';
        s.width = '100%';
        s.height = W.dockMin ? 'auto' : dockHeight() + 'px';
        box.style.setProperty('--lw-dock-h', (W.dockMin ? W.head.offsetHeight + 1 : dockHeight()) + 'px');
      } else {
        floatRect = clampRect(floatRect || defaultRect());
        s.left = floatRect.x + 'px'; s.top = floatRect.y + 'px'; s.width = floatRect.w + 'px'; s.height = floatRect.h + 'px';
      }
      fit(W);
    }
    function toggleFloat(W) { if (W.floating) dock(W); else float(W); }
    // Task #357 (Option A): floating on a desktop, the Float button becomes a labelled Dock pill (the dock icon and "Dock",
    // at the far right of the header); in the phone top dock it is the dock icon alone, beside the dock's collapse button.
    // Reload and Collapse step aside while floating (Reload moves into More), so the header fits a 300 px float.
    function floatLabel(W, on) {
      const face = !on ? 'float' : W.dockMode ? 'dock' : 'pill';
      const label = face === 'pill' ? 'Dock widget' : face === 'dock' ? 'Put back in the chat'
        : host.isPhone() ? 'Dock at the top' : 'Float widget';
      W.floatBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      W.floatBtn.setAttribute('aria-label', label);
      W.floatBtn.dataset.tip = face === 'pill' ? 'Dock back into the chat (Esc)' : label;
      if (W.floatFace !== face) {
        W.floatFace = face;
        W.floatBtn.classList.toggle('is-pill', face === 'pill');
        W.floatBtn.replaceChildren(...[ico(face === 'float' ? 'float' : 'dock'), face === 'pill' ? el('span', { text: 'Dock' }) : null].filter(Boolean));
      }
      W.reloadBtn.hidden = W.collapseBtn.hidden = !!on;
    }
    // One painter for the dock's collapse button, from float, dock, a collapse and a breakpoint switch.
    function paintDockBtn(W) {
      const label = W.dockMin ? 'Expand dock' : 'Collapse dock';
      W.dockBtn.replaceChildren(ico(W.dockMin ? 'open' : 'collapse'));
      W.dockBtn.setAttribute('aria-label', label);
      W.dockBtn.dataset.tip = label;
      W.dockBtn.hidden = !(W.floating && W.dockMode);
    }
    // Desktop float stays above a composer that grows (a long draft) as well as one that moves.
    function watchComposer(W) {
      if (W.composerRO) { W.composerRO.disconnect(); W.composerRO = null; }
      const c = W.floating && !W.dockMode && typeof host.composer === 'function' ? host.composer() : null;
      if (!c || typeof ResizeObserver !== 'function') return;
      W.composerRO = new ResizeObserver(() => requestAnimationFrame(() => placeFloat(W)));
      W.composerRO.observe(c);
    }
    function heldLabels(W) {
      if (W.heldText) W.heldText.textContent = W.dockMode ? 'Docked at the top' : 'Floating';
      if (W.heldBtn) W.heldBtn.textContent = W.dockMode ? 'Put back here' : 'Dock here';
    }
    function switchMode(W) {
      W.dockMode = host.isPhone();
      W.dockMin = false;
      W.card.classList.toggle('is-dock', W.dockMode);
      W.card.classList.remove('is-min');
      for (const p of ['left', 'top', 'width', 'height']) W.card.style.removeProperty(p);
      if (W.dockBox) {
        W.dockBox.classList.toggle('lw-dock-pad', W.dockMode);
        if (!W.dockMode) W.dockBox.style.removeProperty('--lw-dock-h');
      }
      heldLabels(W);
      floatLabel(W, true);
      paintDockBtn(W);
      watchComposer(W);
    }
    // The same card goes to the top layer as a non-modal popover: the frame never moves, so it never reloads, and the
    // chat, its transcript and the composer stay usable. One card floats at a time.
    function float(W) {
      if (W.floating || collapsed.has(W.key) || !W.card.isConnected || typeof W.card.showPopover !== 'function') return;
      if (floatW && floatW !== W) dock(floatW, false);
      if (W.expanded) collapseFull(W, false);
      const rect = W.card.getBoundingClientRect();
      W.floating = true;
      floatW = W;
      if (!W.frame) load(W);                                   // a floating card always has room for its frame
      W.dockMode = host.isPhone();
      W.dockMin = false;
      W.heldText = el('span');
      W.heldBtn = el('button', { type: 'button', class: 'lw-act', onclick: () => dock(W) });
      W.held = el('div', { class: 'lw-held', style: `height:${Math.round(rect.height)}px` }, ico('float', 14), W.heldText, W.heldBtn);
      heldLabels(W);
      W.card.after(W.held);
      W.dockBox = W.held.closest('#messages, .ext-thread-scroll');
      W.card.classList.add('is-floating');
      W.card.classList.toggle('is-dock', W.dockMode);
      if (W.dockMode && W.dockBox) W.dockBox.classList.add('lw-dock-pad');
      W.card.popover = 'manual';
      W.card.showPopover();
      paint(W);                                                // the Dock face, and the private chip moves into the strip
      paintDockBtn(W);
      W.onFloatKey = (ev) => {
        if (ev.key !== 'Escape' || ev.defaultPrevented || !W.card.contains(ev.target) || ev.target.closest?.('.lw-menu')) return;
        ev.preventDefault();
        ev.stopPropagation();
        dock(W);
      };
      document.addEventListener('keydown', W.onFloatKey, true);
      W.onFloatResize = () => requestAnimationFrame(() => placeFloat(W));
      root.addEventListener('resize', W.onFloatResize);
      watchComposer(W);
      placeFloat(W);
      if (W.floating) fit(W, true);
      paintPin();                                              // R3: the pinned bar for this card goes at once
    }
    // settle false: the card is being torn down (no distance or cap check for a frame that goes anyway).
    function dock(W, refocus = true, settleAfter = true) {
      if (!W.floating) return;
      W.floating = false;
      if (floatW === W) floatW = null;
      document.removeEventListener('keydown', W.onFloatKey, true);
      root.removeEventListener('resize', W.onFloatResize);
      if (W.composerRO) { W.composerRO.disconnect(); W.composerRO = null; }
      if (W.card.matches(':popover-open')) W.card.hidePopover();
      W.card.removeAttribute('popover');
      W.card.classList.remove('is-floating', 'is-dock', 'is-min');
      for (const p of ['left', 'top', 'width', 'height']) W.card.style.removeProperty(p);
      if (W.dockBox) { W.dockBox.classList.remove('lw-dock-pad'); W.dockBox.style.removeProperty('--lw-dock-h'); }
      W.dockBox = null;
      W.dockMode = W.dockMin = false;
      paintDockBtn(W);
      paint(W);                                                // back to Float, with Reload and Collapse
      W.held && W.held.remove();
      W.held = W.heldText = W.heldBtn = null;
      postViewport(W);
      snapInline(W);
      if (refocus && W.card.isConnected) W.floatBtn.focus({ preventScroll: true });
      if (settleAfter) {
        W.keepUntil = Date.now() + 2000;             // R6: just back inline, it gives up its frame last
        settle(W);
      }
      paintPin();
    }
    // R3: back inline, a docked card follows the frame rules again: beyond three screens from the reader it unloads
    // (unless the keyboard is inside its frame), and it never keeps a frame past the cap.
    function settle(W) {
      if (!W.frame || !W.card.isConnected) return;
      const box = W.card.closest('#messages, .ext-thread-scroll');
      const b = box ? box.getBoundingClientRect() : { top: 0, bottom: innerHeight, height: innerHeight };
      const r = W.card.getBoundingClientRect(), h = b.height || innerHeight;
      // Task #361 R2: a local reading only. W.visible stays the observer's: written here, it could stick at true once
      // the card scrolls away (the observer reports nothing new when its last report was already "not visible").
      const visible = inView(W);
      if ((r.bottom < b.top - 3 * h || r.top > b.bottom + 3 * h) && !W.box.contains(document.activeElement)) { unload(W); return; }
      const o = others(W);
      if (o.length >= cap()) {
        if (visible) touch(W);                       // R4: an on-screen card back inline is the most recently seen
        if (visible || o.some((x) => !inView(x))) makeRoom(W, visible);
        else unload(W);
      }
    }
    function toggleDockMin(W) {
      if (!W.floating || !W.dockMode) return;
      W.dockMin = !W.dockMin;
      W.card.classList.toggle('is-min', W.dockMin);
      paintDockBtn(W);
      placeFloat(W);
    }
    function track(W, ev, move) {
      const t = ev.currentTarget;
      try { t.setPointerCapture(ev.pointerId); } catch (_e) { /* the pointer is gone */ }
      if (W.frame) W.frame.style.pointerEvents = 'none';     // the frame never swallows the drag
      let raf = 0, last = null;
      const onMove = (e) => { last = e; if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (last && W.floating) move(last); }); };
      const done = () => {
        t.removeEventListener('pointermove', onMove); t.removeEventListener('pointerup', done); t.removeEventListener('pointercancel', done);
        cancelAnimationFrame(raf);
        if (last && W.floating) move(last);
        if (W.frame) W.frame.style.pointerEvents = '';
        if (W.floating && !W.dockMode) writeFloatRect(floatRect);
      };
      t.addEventListener('pointermove', onMove); t.addEventListener('pointerup', done); t.addEventListener('pointercancel', done);
    }
    function startDrag(W, ev) {
      if (!W.floating || W.dockMode || ev.button !== 0 || ev.target.closest('button, a, input, .lw-menu')) return;
      ev.preventDefault();
      const sx = ev.clientX, sy = ev.clientY, r0 = Object.assign({}, floatRect);
      track(W, ev, (e) => { floatRect = clampRect({ x: r0.x + e.clientX - sx, y: r0.y + e.clientY - sy, w: r0.w, h: r0.h }); placeFloat(W); });
    }
    function startResize(W, ev) {
      if (!W.floating || W.dockMode || ev.button !== 0) return;
      ev.preventDefault();
      ev.stopPropagation();
      const sx = ev.clientX, sy = ev.clientY, r0 = Object.assign({}, floatRect);
      track(W, ev, (e) => { floatRect = clampRect({ x: r0.x, y: r0.y, w: r0.w + e.clientX - sx, h: r0.h + e.clientY - sy }, true); placeFloat(W); });
    }

    function openMore(W, anchor) {
      closeMenus();
      // R2 (#3136): the item goes with the menu, so the keyboard returns to More first (inside the card: Escape still docks).
      const item = (label, fn) => el('button', { type: 'button', role: 'menuitem', class: 'ctx-item', onclick: () => {
        closeMenus();
        if (anchor && anchor.isConnected) anchor.focus({ preventScroll: true });
        fn();
      } }, label);
      const menu = el('div', { class: 'lw-menu', role: 'menu' },
        host.isPhone() || W.floating ? item('Reload widget', () => reload(W)) : null,
        host.isPhone() && !W.floating ? item(collapsed.has(W.key) ? 'Expand widget' : 'Collapse widget', () => toggleCollapse(W)) : null,
        item(W.text.hidden ? 'View as text' : 'Hide text', () => toggleText(W)),
        bannerable(W) ? item(bannerGet(convOf(W)) === W.mid ? 'Unpin from banner' : 'Pin to banner', () => toggleBanner(W)) : null,
        item('Copy link', () => host.copyText('#' + W.mid)));
      W.card.append(menu);
      W.card.classList.add('has-menu');              // R3: a short card (the collapsed phone dock) never clips its menu
      const r = anchor.getBoundingClientRect(), c = W.card.getBoundingClientRect();
      menu.style.top = Math.round(r.bottom - c.top + 4) + 'px';
      menu.style.right = Math.round(c.right - r.right) + 'px';
      menu.querySelector('button').focus();
      menu.addEventListener('keydown', (ev) => {
        const items = Array.from(menu.querySelectorAll('button'));
        const i = items.indexOf(document.activeElement);
        if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
          ev.preventDefault();
          items[(i + (ev.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus();
        } else if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeMenus(); anchor.focus(); }
      });
      setTimeout(() => document.addEventListener('pointerdown', closeOnOutside, true), 0);
    }
    function closeOnOutside(ev) { if (!ev.target.closest('.lw-menu')) closeMenus(); }
    function closeMenus() {
      document.removeEventListener('pointerdown', closeOnOutside, true);
      for (const m of document.querySelectorAll('.lw-menu')) m.remove();
      for (const c of document.querySelectorAll('.lw-card.has-menu')) c.classList.remove('has-menu');
    }

    // ---- keyboard: the board's row keys reach the header tools (they are bubble buttons); the arrows go on from the
    // last tool to the frame and back. Enter on the frame goes in, Esc inside it comes back out to the frame. ----
    function tools(W) { return [...W.tools.querySelectorAll('button')].filter((b) => !b.hidden && b.getClientRects().length > 0); }
    function stops(W) {
      return tools(W).concat(W.box.hidden || W.body.classList.contains('is-msg') ? [...W.body.querySelectorAll('button')] : [W.box]);
    }
    function onKey(W, ev) {
      if (ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey || ev.target.closest('.lw-menu')) return;
      const list = tools(W), canEnter = !W.box.hidden && !W.body.classList.contains('is-msg');
      if (ev.target === list[list.length - 1] && ev.key === 'ArrowRight' && canEnter) {
        ev.preventDefault(); ev.stopPropagation(); W.box.focus();
      } else if (ev.target === W.box && (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') && list.length) {
        ev.preventDefault(); ev.stopPropagation(); list[list.length - 1].focus();
      } else if (ev.target === W.box && ev.key === 'Escape') {
        const row = W.card.closest('.msg');
        if (row) { ev.preventDefault(); ev.stopPropagation(); row.focus(); }
      }
    }
    function enterFrame(W) {
      if (!W.frame || !W.port) return;
      W.frame.focus();
      W.port.postMessage({ type: 'lw:focus' });
    }
    function focusFirst(cardEl) {
      const W = cardEl && cardEl._lw;
      if (!W) return false;
      const list = stops(W);
      if (!list.length) return false;
      list[0].focus();
      return true;
    }

    // ---- pinned bar: a live widget you take part in, scrolled out of view ----
    // ---- Task #360: this viewer's banner pin for a chat (Home live widgets only; message pins are untouched) ----
    function bannerViewer() { return posInt(typeof host.viewerId === 'function' ? host.viewerId() : null); }
    function bannerConv() { return posInt(typeof host.convId === 'function' ? host.convId() : null); }
    function bannerGet(cid) {
      const v = bannerViewer(), c = posInt(cid);
      if (!v || !c) return null;
      const per = readBanner()[v];
      return per ? posInt(per[c]) : null;
    }
    function bannerSet(cid, mid) {
      const v = bannerViewer(), c = posInt(cid);
      if (!v || !c) return false;
      const all = readBanner(), per = all[v] || {};
      if (posInt(mid)) per[c] = mid; else delete per[c];      // one widget per viewer and chat: a new pin replaces the old
      if (Object.keys(per).length) all[v] = per; else delete all[v];
      return writeBanner(all);
    }
    function bannerClearIf(cid, mid) { return !!posInt(mid) && bannerGet(cid) === mid && bannerSet(cid, null); }
    function isEnded(W) { return Boolean(W.ended || (W.state ? W.state.ended : W.m && W.m.widget && W.m.widget.ended)); }
    function convOf(W) { return W.m.conversation_id != null ? W.m.conversation_id : bannerConv(); }
    function isPinned(W) { return bannerable(W) && bannerGet(convOf(W)) === W.mid; }
    function syncPinned() { for (const W of cards.values()) if (W.pinned) W.pinned.hidden = !isPinned(W); }
    function bannerable(W) {
      return W.scope === 'local' && W.m.widget.mode === 'live' && !isEnded(W) && !!bannerViewer() && !!posInt(convOf(W));
    }
    function toggleBanner(W) {
      const cid = convOf(W), on = bannerGet(cid) !== W.mid;
      // R2 (#3163): a menu opened before the widget ended (or was replaced) never pins it or drops the pin before it.
      if (on && !(bannerable(W) && cards.get(W.key) === W && W.card && W.card.isConnected)) { closeMenus(); return; }
      if (!bannerSet(cid, on ? W.mid : null)) return;            // Task #361: storage refused: no chip, no toast
      paintPin();
      showToast(W, on ? 'Pinned to banner — shows when scrolled past' : 'Unpinned from banner');
      announce(on ? 'Pinned to the banner. It shows while the widget is scrolled out of view.' : 'Unpinned from the banner.');
    }
    function unpinBanner(cid, mid) {
      // R2 (#3179): a refused write changes nothing: no repaint (the button keeps focus), no toast, no announcement.
      if (!bannerClearIf(cid, mid)) {
        if (bannerGet(cid) !== mid) paintPin();
        return;
      }
      paintPin();
      showToast(null, 'Unpinned from banner');
      announce('Unpinned from the banner.');
      const next = pin && pin.querySelector('.lw-jump'), box = host.messagesBox();
      if (next) next.focus({ preventScroll: true });
      else if (box) {
        if (!box.hasAttribute('tabindex')) box.setAttribute('tabindex', '-1');
        box.focus({ preventScroll: true });
      }
    }
    // R2 (#3179): a card in full view or floating sits in the top layer, above the board's toasts. Its confirmation goes to
    // a top-layer stack of its own, raised above the card (no aria-live: announce() already speaks it). Inline, it is the
    // board's own toast.
    let toastLayer = null;
    function dropToast(t) {
      t.remove();
      if (toastLayer && !toastLayer.children.length && toastLayer.matches(':popover-open')) toastLayer.hidePopover();
    }
    function clearToasts() {
      if (!toastLayer) return;
      toastLayer.replaceChildren();
      if (toastLayer.matches(':popover-open')) toastLayer.hidePopover();
    }
    function showToast(W, text) {
      if (typeof host.toast !== 'function') return;
      if (!(W && (W.expanded || W.floating)) || typeof HTMLElement.prototype.showPopover !== 'function') { host.toast(text); return; }
      if (!toastLayer || !toastLayer.isConnected) {
        toastLayer = el('div', { class: 'toasts lw-toasts', popover: 'manual' });
        document.body.append(toastLayer);
      }
      const t = el('div', { class: 'toast' }, el('span', { class: 'toast-text', text }),
        el('button', { type: 'button', class: 'toast-close', 'aria-label': 'Dismiss', onclick: () => dropToast(t) }, '×'));
      toastLayer.append(t);
      while (toastLayer.children.length > 3) toastLayer.firstChild.remove();
      if (toastLayer.matches(':popover-open')) toastLayer.hidePopover();
      toastLayer.showPopover();                      // shown last: above the card in the top layer
      setTimeout(() => { t.classList.add('is-leaving'); setTimeout(() => dropToast(t), 200); }, 3200);
    }
    let pinRaf = 0;
    function schedulePin() { if (!pinRaf) pinRaf = requestAnimationFrame(() => { pinRaf = 0; paintPin(); }); }

    // ---- pinned bar: this viewer's pinned widget, else a live widget they take part in, scrolled out of view above ----
    function paintPin() {
      const box = host.messagesBox();
      if (!box) return;
      // Task #363: a hidden thread (another tab, the phone's list) shows no bar and reads nothing; resume() repaints it.
      if (!box.clientHeight) { if (pin) { pin.remove(); pin = null; } return; }
      const bottom = box.getBoundingClientRect().bottom, cid = bannerConv(), saved = bannerGet(cid);
      let manual = null, auto = null;
      for (const W of cards.values()) {
        if (W.scope !== 'local' || !W.card || !W.card.isConnected || !box.contains(W.card) || W.m.widget.mode !== 'live') continue;
        if (isEnded(W)) { if (saved === W.mid) bannerClearIf(convOf(W), W.mid); continue; }
        // Task #363: where the card is now, not the observer's last word (it says off screen while the thread was hidden).
        if (inView(W) || W.floating || W.expanded || collapsed.has(W.key)) continue;
        if (W.card.getBoundingClientRect().top > bottom) continue;     // only above the reader
        if (saved === W.mid) manual = W;
        const st = W.state;
        if (st && st.mode === 'live' && (st.private != null || (W.receipt && W.receipt.status === 'pending')) && (!auto || W.mid > auto.mid)) auto = W;
      }
      syncPinned();                                  // Task #361: the header chip follows every pin, unpin, end and switch
      const r = manual ? null : pinRecord(box, cid, saved);
      const best = manual || r || auto;
      if (!best) { if (pin) { pin.remove(); pin = null; } return; }
      if (!pin || !pin.isConnected) {
        pin = el('div', { class: 'lw-pin', role: 'region', 'aria-label': 'Live widget' });
        box.parentElement.insertBefore(pin, box);
      }
      // The unloaded pin has no card to float: Jump to widget and Unpin only, until its card mounts.
      // R2 (#3254): the optional buttons that do not apply are left out, never a literal "null" text node.
      pin.replaceChildren(...[el('span', { class: 'lw-badge live', text: 'Live' }),
        el('b', { class: 'lw-pin-title', text: r ? r.title : (best.state && best.state.title) || best.m.widget.title }),
        el('span', { class: 'lw-pin-sum', text: r ? r.summary : liveSummary(best) }),
        host.isPhone() || r ? null : el('button', { type: 'button', class: 'lw-pin-float', onclick: () => { float(best); if (best.floating) best.floatBtn.focus({ preventScroll: true }); } },
          ico('float', 14), 'Float'),
        best === manual || r ? el('button', { type: 'button', class: 'lw-pin-unpin', 'aria-label': 'Unpin widget from banner', onclick: () => unpinBanner(r ? r.c : convOf(best), best.mid) }, 'Unpin') : null,
        el('button', { type: 'button', class: 'lw-jump', onclick: () => {
          if (r) { jumpToPin(r); return; }
          best.card.scrollIntoView({ block: 'center' }); best.box.focus({ preventScroll: true }); } }, 'Jump to widget')].filter(Boolean));
    }

    // Task #363: the viewer's pin whose card is outside the loaded window (a cold open under newer messages, a trimmed
    // window, a jump away). Its banner comes from a record of its own, never a card: the frame cap, detach cleanup and the
    // automatic banner never see it. It keeps only what the bar shows (title, summary, revision), never a private part,
    // receipt or chat. Seeded from the card when one was mounted, else read once (location first, then state).
    function recStop() {                             // voids any read still out; a record already read stays
      recSeq++;
      if (recAbort) { recAbort.abort(); recAbort = null; }
      if (rec && !rec.ready) rec = null;
    }
    function pinRecord(box, cid, mid) {
      const v = bannerViewer(), W = mid ? cards.get(key('local', mid)) : null;
      if (!v || !mid) { if (rec) { recStop(); rec = null; } return null; }
      // Its card shows it, or will: the row is in the loaded window (or the window is still loading).
      if ((W && W.card && box.contains(W.card)) || !host.inWindow || host.inWindow(mid)) return null;
      if (!(rec && rec.v === v && rec.c === cid && rec.mid === mid)) {
        recStop();
        rec = { v, c: cid, mid, rev: -1, title: '', summary: '' };
        if (W && convOf(W) === cid && !isEnded(W)) {
          Object.assign(rec, { ready: true, title: (W.state && W.state.title) || W.m.widget.title, summary: liveSummary(W) });
          if (typeof W.knownRev === 'number') rec.rev = W.knownRev;
        }
      }
      // R2 (#3254): a failed read waits 10 s, a warm one too (a reconnect clears failed and reads at once).
      if (!rec.busy && !rec.bad && !(rec.failed > Date.now() - 10000) && (!rec.ready || rec.stale)) readPin(rec);
      return rec.ready ? rec : null;
    }
    function suppress(r) { Object.assign(r, { bad: true, ready: false, stale: false, failed: 0 }); }
    async function readPin(r) {
      const seq = ++recSeq, ctl = new AbortController();
      if (recAbort) recAbort.abort();
      recAbort = ctl;
      r.busy = true;
      // Still this viewer's pin, in this chat, and no switch, unpin, end or newer read since.
      const current = () => seq === recSeq && rec === r && bannerViewer() === r.v && bannerConv() === r.c && bannerGet(r.c) === r.mid;
      // R2 (#3254): confirmed gone. A storage write that fails keeps the record, suppressed: never shown, never read again.
      const gone = () => {
        if (bannerClearIf(r.c, r.mid) || bannerGet(r.c) !== r.mid) rec = null;
        else suppress(r);
        paintPin();
      };
      try {
        const loc = await host.api('GET', `/api/v1/messages/${r.mid}/location`, undefined, ctl.signal);
        if (!current()) return;
        // Another chat's message: the pin is kept but never shown (R2 #3254: nor the text a warm record had).
        if (!loc || loc.conversation_id !== r.c) { suppress(r); paintPin(); return; }
        const st = await host.api('GET', `/api/v1/messages/${r.mid}/widget`, undefined, ctl.signal);
        if (!current()) return;
        if (!st || st.ended || st.mode !== 'live') { gone(); return; }
        r.title = String(st.title || '');
        if (!(r.rev > st.rev)) { r.summary = String(st.summary || ''); r.rev = st.rev; }
        Object.assign(r, { ready: true, stale: false, failed: 0 });
        paintPin();
      } catch (e) {
        if (!current()) return;
        if (e && (e.status === 404 || e.status === 403)) { gone(); return; }
        r.failed = Date.now();                       // 401, 429, 5xx, offline: the pin stays; read again later
      } finally {
        r.busy = false;
        if (recAbort === ctl) recAbort = null;
      }
    }
    async function jumpToPin(r) {
      const { c, mid } = r;
      try { await host.jump(mid, c); } catch (_e) { return; }
      for (let i = 0; i < 120 && bannerConv() === c && bannerViewer() === r.v; i++) {   // the card mounts after the window renders
        const W = cards.get(key('local', mid)), box = host.messagesBox();
        if (W && W.card && box && box.contains(W.card)) { W.box.focus({ preventScroll: true }); return; }
        await new Promise((res) => requestAnimationFrame(res));
      }
    }
    host.messagesBox()?.addEventListener('scroll', () => { if (pin || cards.size) requestAnimationFrame(paintPin); }, { passive: true });

    let live = null;
    function announce(text) {
      if (!live) { live = el('div', { class: 'sr-only', 'aria-live': 'polite' }); document.body.append(live); }
      live.textContent = text;
    }

    return { mount, onEvent, connection, dropScope, leave, resume, focusFirst, retheme, avatarsChanged, count: () => cards.size,
      frames: () => Array.from(cards.values()).filter((W) => W.frame).length };
  }

  root.LyraWidgets = { create, sha256Hex, _sha256Bytes: sha256Bytes };
})(window);
