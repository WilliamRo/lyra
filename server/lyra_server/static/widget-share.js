/* Standalone /s/ page. No board session, message API, storage or board bridge. */
(() => {
  'use strict';
  const root = document.getElementById('ws-root');
  const base = location.pathname;
  if (!root || !/^\/s\/[\w-]+$/.test(base)) return;
  const lockedTitle = document.title;
  const scheme = matchMedia('(prefers-color-scheme: dark)');
  let release = () => {};
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  function request(path, signal, options) {
    return fetch(base + path, { cache: 'no-store', credentials: 'same-origin', redirect: 'error', signal, ...options });
  }

  // This function runs only in the existing opaque, network-disabled widget frame.
  // The transferred port accepts image lookups only. No board capabilities are installed.
  function reader(snapshot, nonce) {
    const { state, media } = snapshot;
    let theme = snapshot.theme;
    const themeListeners = new Set();
    const channel = new MessageChannel();
    const port = channel.port1;
    parent.postMessage({ type: 'ws:ready', nonce }, '*', [channel.port2]);
    const pending = new Map(), images = new Map();
    let serial = 0;
    port.onmessage = ({ data }) => {
      if (data.type === 'ws:theme') {
        theme = data.theme;
        applyTheme();
        for (const cb of themeListeners) cb(theme);
        return;
      }
      const resolve = pending.get(data.id);
      pending.delete(data.id);
      if (resolve) resolve(data.blob);
    };
    const item = id => media.find(m => m.key === id || String(m.id) === String(id));
    const sizeOf = opts => typeof opts === 'string' ? opts : opts?.size ?? 'view';
    async function get(id, opts) {
      const file = item(id), size = sizeOf(opts);
      if (!file) return null;
      if (size !== 'thumb' && size !== 'view') throw { code: 'bad_size' };
      const key = file.key + ':' + size;
      if (images.has(key)) return images.get(key);
      const result = new Promise(resolve => {
        pending.set(++serial, resolve);
        port.postMessage({ id: serial, key: file.key, size });
      }).then(blob => {
        // revoke() may run before the host responds.
        if (images.get(key) !== result) return null;
        if (!blob) { images.delete(key); return null; }
        const url = URL.createObjectURL(blob);
        images.set(key, url);
        return url;
      });
      images.set(key, result);
      return result;
    }
    function url(id, opts) {
      const value = images.get(item(id)?.key + ':' + sizeOf(opts));
      return typeof value === 'string' ? value : null;
    }
    function revoke(id, opts) {
      for (const size of opts == null ? ['thumb', 'view'] : [sizeOf(opts)]) {
        const value = url(id, size);
        if (value) URL.revokeObjectURL(value);
        images.delete(item(id)?.key + ':' + size);
      }
    }
    async function open(id, opts) {
      if (!navigator.userActivation?.isActive) throw { code: 'no_gesture' };
      const src = await get(id);
      if (!src) throw { code: 'unavailable' };
      const overlay = document.createElement('dialog');
      overlay.className = 'ws-lightbox';
      overlay.setAttribute('aria-label', 'Image viewer');
      const image = new Image();
      image.alt = opts?.alt || item(id).filename;
      image.src = src;
      const close = document.createElement('button');
      close.textContent = 'Close';
      close.onclick = () => overlay.close();
      const zoom = document.createElement('button');
      zoom.textContent = 'Zoom in';
      zoom.onclick = image.onclick = () => {
        zoom.textContent = image.classList.toggle('zoomed') ? 'Fit image' : 'Zoom in';
      };
      overlay.onclose = () => overlay.remove();
      const controls = document.createElement('div');
      controls.append(zoom, close);
      overlay.append(controls, image);
      document.body.append(overlay);
      overlay.showModal();
    }
    const doc = document.documentElement;
    function applyTheme() {
      doc.dataset.theme = theme.scheme;
      doc.style.colorScheme = theme.scheme;
      for (const [name, value] of Object.entries(theme.tokens)) doc.style.setProperty('--lw-' + name, value);
    }
    // Match the board's isPhoneViewport() without loading board code.
    const noHover = matchMedia('(hover: none), (pointer: coarse)');
    function viewport() {
      const phone = innerWidth <= 640 || (noHover.matches && innerWidth < 960);
      return { width: innerWidth, height: innerHeight, mode: 'expanded', expanded: true,
        pointer: phone ? 'coarse' : 'fine', capped: false, preview: false, visible: true, availableHeight: innerHeight };
    }
    function applyViewport() {
      const v = viewport();
      Object.assign(doc.dataset, { mode: v.mode, pointer: v.pointer, capped: '0', preview: '0', minimized: '0' });
      doc.style.setProperty('--lw-full-h', v.availableHeight + 'px');
    }
    applyTheme();
    applyViewport();
    addEventListener('resize', applyViewport);
    const blocked = () => Promise.reject({ code: 'read_only', message: 'This snapshot is read-only.' });
    const api = Object.freeze({
      version: 1, readOnly: true, viewer: null, state,
      features: Object.freeze({ media: true }),
      media: Object.freeze({ list: async () => media.map(m => ({ ...m })), get, url, revoke, open }),
      get viewport() { return viewport(); },
      onState(cb) { cb(state); },
      onTheme(cb) { themeListeners.add(cb); cb(theme); },
      onViewport(cb) { cb(viewport()); addEventListener('resize', () => cb(viewport())); },
      resize() {}, expand() {}, onRestore() {},
      act: blocked, save: blocked, submit: blocked, open: blocked,
    });
    Object.defineProperty(window, 'LyraWidget', { value: api });
    document.addEventListener('submit', event => event.preventDefault(), true);
    document.addEventListener('DOMContentLoaded', () => {
      for (const el of document.querySelectorAll('[data-lw-act]')) el.inert = true;
    });
  }

  function mount(snapshot, controller) {
    const { signal } = controller;
    const title = snapshot.title || 'Shared widget';
    const bar = node('header');
    bar.append(node('h1', title), node('span', 'Read-only'));
    const frame = node('iframe');
    frame.title = title;
    frame.setAttribute('sandbox', 'allow-scripts');
    frame.referrerPolicy = 'no-referrer';
    const nonce = crypto.getRandomValues(new Uint32Array(4)).join('-');
    const items = snapshot.media.map((m, i) => ({ ...m, id: i + 1, position: i }));
    const allowed = new Set(items.map(m => m.key));
    let port, booted = false, active = 0;
    async function image({ data }) {
      if (!Number.isSafeInteger(data?.id)) return;
      const { key, size, id } = data;
      if (!allowed.has(key) || !['view', 'thumb'].includes(size) || active >= 48) {
        port.postMessage({ id });
        return;
      }
      let blob;
      active++;
      try {
        const res = await request('/media/' + encodeURIComponent(key) + '?variant=' + size, signal);
        if (res.status === 401 && !signal.aborted) return lock();
        if (res.ok && /^image\/(png|webp|jpeg|gif)$/i.test(res.headers.get('Content-Type'))) blob = await res.blob();
      } catch (_) { /* Unavailable images resolve to null. */ }
      finally { active--; }
      if (!signal.aborted) port.postMessage({ id, blob });
    }
    let sentDark;
    function currentTheme() {
      const styles = getComputedStyle(root), tokens = {};
      for (const key of ['bg', 'surface', 'text', 'muted', 'line', 'accent', 'solid', 'solid-text', 'bad', 'ok', 'warn']) {
        tokens[key] = styles.getPropertyValue('--' + key).trim();
      }
      Object.assign(tokens, { raised: tokens.surface, focus: tokens.accent, 'line-strong': tokens.line,
        'primary-bg': tokens.bg, 'primary-line': tokens.line, 'accent-text': tokens.accent,
        radius: '9px', font: 'system-ui, sans-serif', mono: 'ui-monospace, monospace' });
      sentDark = scheme.matches;
      return { scheme: sentDark ? 'dark' : 'light', tokens };
    }
    function syncTheme() {
      if (sentDark !== scheme.matches) port.postMessage({ type: 'ws:theme', theme: currentTheme() });
    }
    function boot(e) {
      if (e.source !== frame.contentWindow || e.origin !== 'null') return;
      if (!booted && e.data?.type === 'lw:shell') {
        booted = true;
        const theme = currentTheme();
        const payload = JSON.stringify({ state: { public: snapshot.public }, theme, media: items });
        const literal = JSON.stringify(payload).replace(/</g, '\\u003c');
        const html = '<!doctype html><html><head><meta charset="utf-8"><style>' + frameStyle +
          '</style><script>(' + reader.toString() + ')(JSON.parse(' + literal + '),"' + nonce + '")</script></head>' + snapshot.html;
        e.source.postMessage({ type: 'lw:boot', html }, '*');
      } else if (booted && e.data?.type === 'ws:ready' && e.data.nonce === nonce && e.ports.length === 1) {
        removeEventListener('message', boot);
        port = e.ports[0];
        port.onmessage = image;
        scheme.addEventListener('change', syncTheme);
        syncTheme(); // A change during frame startup may have preceded the port.
      }
    }
    addEventListener('message', boot);
    frame.src = '/static/widget-frame.html';
    document.title = title + ' · Lyra';
    root.className = 'stage';
    root.replaceChildren(bar, frame);

    // HEAD checks the current grant without counting another view. Hide the old
    // document before restoring a background tab, and discard it on any failure.
    let timer, checking = false;
    function lock() {
      if (!signal.aborted) gate('Access ended. Enter a valid code to reopen.');
    }
    async function check() {
      if (checking || signal.aborted || document.hidden) return;
      checking = true;
      clearTimeout(timer);
      timer = setTimeout(lock, 6000);
      try {
        const res = await request('/data', signal, { method: 'HEAD' });
        if (signal.aborted) return;
        if (!res.ok) return lock();
        clearTimeout(timer);
        if (!document.hidden) {
          root.classList.remove('checking');
          document.title = title + ' · Lyra';
        }
        timer = setTimeout(check, 2000);
      } catch (_) { lock(); }
      finally { checking = false; }
    }
    function visibility() {
      root.classList.add('checking');
      document.title = lockedTitle;
      if (!document.hidden) check();
    }
    timer = setTimeout(check, 2000);
    if (document.hidden) visibility();
    document.addEventListener('visibilitychange', visibility);
    addEventListener('focus', check);
    release = () => {
      controller.abort();
      clearTimeout(timer);
      removeEventListener('message', boot);
      removeEventListener('focus', check);
      document.removeEventListener('visibilitychange', visibility);
      scheme.removeEventListener('change', syncTheme);
      port?.close();
      frame.remove();
    };
  }

  const frameStyle = [
    '*{box-sizing:border-box}body{margin:0;color:var(--lw-text);font:14px/1.45 var(--lw-font)}',
    'button,input,select{font:inherit;accent-color:var(--lw-accent)}button{cursor:pointer}[data-lw-act]{opacity:.55;pointer-events:none}',
    '.muted{color:var(--lw-muted)}.lw-pills,.lw-row{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap}',
    '.lw-btn,.ws-lightbox button{border:1px solid var(--lw-line);border-radius:9px;padding:.5em 1em;background:var(--lw-surface);color:var(--lw-text)}',
    '.lw-btn.primary{color:var(--lw-accent);background:var(--lw-bg)}.lw-btn.solid{background:var(--lw-solid);color:var(--lw-solid-text)}',
    '.ws-lightbox{border:0;background:#101114;color:white;padding:0;width:100%;height:100%;max-width:none;max-height:none;overflow:auto}',
    '.ws-lightbox div{position:sticky;top:0;left:0;display:flex;justify-content:flex-end;gap:8px;padding:6px;background:#101114}',
    '.ws-lightbox button{min-height:44px}.ws-lightbox img{display:block;width:100%;height:calc(100% - 56px);object-fit:contain;cursor:zoom-in}',
    '.ws-lightbox img.zoomed{width:200%;max-width:none;height:auto;cursor:zoom-out}',
  ].join('');

  function gate(message = '') {
    release();
    const controller = new AbortController();
    const { signal } = controller;
    document.title = lockedTitle;
    root.className = 'gate';
    const card = node('form');
    card.autocomplete = 'off';
    const logo = new Image(24, 24);
    logo.src = '/static/favicon.svg';
    logo.alt = '';
    const brand = node('div', null, 'brand');
    brand.append(logo, 'Lyra');
    const label = node('label', 'Access code');
    const code = node('input');
    label.htmlFor = code.id = 'access-code';
    code.type = 'password';
    code.autocomplete = 'off';
    code.spellcheck = false;
    code.autocapitalize = 'none';
    code.required = true;
    code.maxLength = 64;  // up to 32 Unicode code points
    const show = node('button', 'Show', 'show');
    show.type = 'button';
    show.onclick = () => {
      code.type = code.type === 'password' ? 'text' : 'password';
      show.textContent = code.type === 'password' ? 'Show' : 'Hide';
    };
    const field = node('div', null, 'field');
    field.append(code, show);
    const submit = node('button', 'Unlock widget', 'unlock');
    submit.type = 'submit';
    const error = node('p', message, 'error');
    error.id = 'feedback';
    error.setAttribute('role', 'alert');
    code.setAttribute('aria-describedby', error.id);
    card.append(brand, node('h1', 'Shared widget'), node('p', 'Enter the code sent with this link to view a read-only copy.'),
      label, field, error, submit);
    root.replaceChildren(card);
    let retry;
    release = () => { clearTimeout(retry); code.value = ''; controller.abort(); };
    card.onsubmit = async e => {
      e.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      error.textContent = '';
      try {
        const res = await request('/unlock', signal, { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ passcode: code.value }) });
        if (signal.aborted) return;
        code.value = '';
        if (res.ok) return read(true);
        if (res.status === 429) {
          const seconds = Math.max(1, Number(res.headers.get('Retry-After')) || 60);
          error.textContent = 'Too many attempts. Try again in ' + seconds + ' seconds.';
          retry = setTimeout(() => { submit.disabled = false; error.textContent = ''; }, seconds * 1000);
          return;
        }
        error.textContent = 'Incorrect code or unavailable link.';
      } catch (_) { error.textContent = 'Could not connect. Please try again.'; }
      submit.disabled = false;
      code.focus();
    };
  }

  async function read(afterUnlock = false) {
    release();
    const controller = new AbortController();
    release = () => controller.abort();
    const { signal } = controller;
    root.replaceChildren(node('p', 'Opening…'));
    try {
      const res = await request('/data', signal);
      if (!res.ok) {
        if (!signal.aborted) gate(afterUnlock ? 'Could not open this link. Check that cookies are enabled.' : '');
        return;
      }
      const data = await res.json();
      if (!signal.aborted) mount(data, controller);
    } catch (_) {
      if (!signal.aborted) gate('Could not connect. Please try again.');
    }
  }
  addEventListener('pagehide', () => { release(); root.replaceChildren(); document.title = lockedTitle; });
  addEventListener('pageshow', e => { if (e.persisted) read(); });
  read();
})();
