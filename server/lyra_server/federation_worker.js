'use strict';

(function () {
  let orgOrigin = '';
  let token = '';
  let sseGen = 0;
  let sseAbort = null;
  let sseTimer = null;
  let sseLastId = '';
  let sseBackoffMs = 1000;

  function validateOrigin(raw) {
    if (typeof raw !== 'string' || !raw) {
      throw new Error('orgOrigin required');
    }
    const u = new URL(raw);
    if (u.protocol !== 'https:' || u.origin !== raw) {
      throw new Error('orgOrigin must be canonical https origin');
    }
    return u.origin;
  }

  function sameOriginUrl(path) {
    if (!orgOrigin) {
      throw new Error('worker not initialized');
    }
    if (typeof path !== 'string' || !path.startsWith('/api/v1/')) {
      throw new Error('worker path must start with /api/v1/');
    }
    const u = new URL(path, orgOrigin);
    if (u.origin !== orgOrigin) {
      throw new Error('origin mismatch');
    }
    return u.toString();
  }

  function sniffRasterMime(buf, declaredType) {
    const ct = String(declaredType || '').split(';')[0].trim().toLowerCase();
    const b = new Uint8Array(buf);
    if (b.length >= 8 && b[0] === 0x89 && b[1] === 0x50 && b[2] === 0x4E && b[3] === 0x47
        && b[4] === 0x0D && b[5] === 0x0A && b[6] === 0x1A && b[7] === 0x0A && ct === 'image/png') {
      return 'image/png';
    }
    if (b.length >= 3 && b[0] === 0xFF && b[1] === 0xD8 && b[2] === 0xFF && ct === 'image/jpeg') {
      return 'image/jpeg';
    }
    if (b.length >= 6 && b[0] === 0x47 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x38
        && (b[4] === 0x37 || b[4] === 0x39) && b[5] === 0x61 && ct === 'image/gif') {
      return 'image/gif';
    }
    if (b.length >= 12 && b[0] === 0x52 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x46
        && b[8] === 0x57 && b[9] === 0x45 && b[10] === 0x42 && b[11] === 0x50 && ct === 'image/webp') {
      return 'image/webp';
    }
    return null;
  }

  const ALLOWED_RAW_DOWNLOAD_MIMES = new Set(['text/plain', 'text/x-patch']);
  const RAW_DOWNLOAD_PATH_RE = /^\/api\/v1\/attachments\/\d+$/;
  // Task #341: a filename travels only with a binary upload to the remote's own attachment route.
  const UPLOAD_PATH_RE = /^\/api\/v1\/attachments\?conversation_id=[1-9][0-9]{0,18}$/;

  function closeSse() {
    sseGen += 1;
    if (sseTimer) {
      clearTimeout(sseTimer);
      sseTimer = null;
    }
    if (sseAbort) {
      sseAbort.abort();
      sseAbort = null;
    }
  }

  function scheduleSseReconnect(myGen) {
    if (myGen !== sseGen || !token || !orgOrigin) return;
    const wait = sseBackoffMs;
    sseBackoffMs = Math.min(30000, sseBackoffMs * 2);
    sseTimer = setTimeout(() => {
      sseTimer = null;
      if (myGen === sseGen && token) {
        startSseLoop(myGen);
      }
    }, wait);
  }

  function parseAndDispatchSse(block) {
    let eventName = 'message';
    let idVal = '';
    const dataLines = [];
    const lines = block.split(/\r\n|\n|\r/);
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (!line || line.startsWith(':')) continue;
      const idx = line.indexOf(':');
      const field = idx < 0 ? line : line.slice(0, idx);
      let val = idx < 0 ? '' : line.slice(idx + 1);
      if (val.startsWith(' ')) val = val.slice(1);
      if (field === 'event') eventName = val || 'message';
      else if (field === 'id' && !val.includes('\0')) idVal = val;
      else if (field === 'data') dataLines.push(val);
    }
    if (idVal) sseLastId = idVal;
    if (!dataLines.length && eventName === 'message') return;
    const rawData = dataLines.join('\n');
    let parsed = rawData;
    if (rawData) {
      try {
        parsed = JSON.parse(rawData);
      } catch (_err) {
        parsed = rawData;
      }
    } else {
      parsed = {};
    }
    if (eventName === 'reset' && parsed && parsed.latest_id != null) {
      sseLastId = String(parsed.latest_id);
    }
    if (eventName === 'signed-out') {
      token = '';
      closeSse();
      self.postMessage({ type: 'sse_signed_out' });
      return;
    }
    self.postMessage({ type: 'sse_event', event: eventName, id: idVal || sseLastId, data: parsed });
  }

  async function startSseLoop(myGen) {
    if (myGen !== sseGen || !token || !orgOrigin) return;
    const ctrl = new AbortController();
    sseAbort = ctrl;
    try {
      const headers = { Authorization: 'Bearer ' + token };
      if (sseLastId) {
        headers['Last-Event-ID'] = sseLastId;
      }
      const res = await fetch(sameOriginUrl('/api/v1/events?resume=2'), {
        method: 'GET',
        mode: 'cors',
        credentials: 'omit',
        redirect: 'error',
        referrerPolicy: 'no-referrer',
        headers,
        signal: ctrl.signal,
      });
      if (myGen !== sseGen) return;
      if (res.status === 401 || res.status === 403) {
        if (res.status === 401) token = '';
        closeSse();
        self.postMessage({ type: 'sse_error', status: res.status, fatal: true });
        return;
      }
      if (!res.ok || !res.body) {
        scheduleSseReconnect(myGen);
        return;
      }
      sseBackoffMs = 1000;
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      while (myGen === sseGen) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buf += decoder.decode(chunk.value, { stream: true });
        let m;
        const sep = /\r\n\r\n|\n\n|\r\r/;
        while ((m = sep.exec(buf)) !== null) {
          const block = buf.slice(0, m.index);
          buf = buf.slice(m.index + m[0].length);
          parseAndDispatchSse(block);
          if (myGen !== sseGen) break;
        }
      }
      if (myGen === sseGen && token) {
        scheduleSseReconnect(myGen);
      }
    } catch (err) {
      if (myGen !== sseGen || (err && err.name === 'AbortError')) return;
      scheduleSseReconnect(myGen);
    }
  }

  async function handleRequest(msg) {
    const method = String(msg.method || 'GET').toUpperCase();
    const url = sameOriginUrl(msg.path);
    if (msg.rawDownload && (method !== 'GET' || !RAW_DOWNLOAD_PATH_RE.test(String(msg.path || '')))) {
      self.postMessage({ id: msg.id, ok: false, status: 400, data: { error: 'bad_download_path' } });
      return;
    }
    const headers = {};
    if (msg.auth !== false) {
      if (!token) {
        self.postMessage({ id: msg.id, ok: false, status: 401, data: { error: 'login_required' } });
        return;
      }
      headers.Authorization = 'Bearer ' + token;
    }
    if (msg.filename != null && (method !== 'POST' || !(msg.rawBody instanceof ArrayBuffer) || !msg.contentType
        || !UPLOAD_PATH_RE.test(String(msg.path || '')))) {
      self.postMessage({ id: msg.id, ok: false, status: 400, data: { error: 'bad_upload_path' } });
      return;
    }
    const opts = { method, mode: 'cors', credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer', headers };
    if (msg.rawBody instanceof ArrayBuffer) {
      if (msg.contentType) headers['Content-Type'] = String(msg.contentType);
      if (msg.filename != null) headers['X-Filename'] = encodeURIComponent(String(msg.filename));
      opts.body = msg.rawBody;
    } else if (msg.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(msg.body);
    }
    const res = await fetch(url, opts);
    if (msg.binary) {
      if (!res.ok) {
        self.postMessage({ id: msg.id, ok: false, status: res.status, data: null });
        return;
      }
      const buf = await res.arrayBuffer();
      const maxBytes = typeof msg.maxBytes === 'number' ? msg.maxBytes : 10 * 1024 * 1024;
      if (buf.byteLength > maxBytes) {
        self.postMessage({ id: msg.id, ok: false, status: 413, data: { error: 'image_too_large' } });
        return;
      }
      const mime = sniffRasterMime(buf, res.headers.get('Content-Type'));
      if (!mime) {
        self.postMessage({ id: msg.id, ok: false, status: 415, data: { error: 'unsupported_media_type' } });
        return;
      }
      self.postMessage({ id: msg.id, ok: true, status: res.status, mime, buffer: buf }, [buf]);
      return;
    }
    if (msg.rawDownload) {
      if (!res.ok) {
        self.postMessage({ id: msg.id, ok: false, status: res.status, data: null });
        return;
      }
      const dlMime = String(res.headers.get('Content-Type') || '').split(';')[0].trim().toLowerCase();
      if (!ALLOWED_RAW_DOWNLOAD_MIMES.has(dlMime)) {
        self.postMessage({ id: msg.id, ok: false, status: 415, data: { error: 'unsupported_media_type' } });
        return;
      }
      const dlMaxBytes = Math.min(Math.max(1, typeof msg.maxBytes === 'number' && Number.isFinite(msg.maxBytes) ? msg.maxBytes : 2 * 1024 * 1024), 10 * 1024 * 1024);
      const clHeader = res.headers.get('Content-Length');
      const cl = clHeader != null && clHeader.trim() !== '' ? Number(clHeader) : NaN;
      if (Number.isFinite(cl) && cl > dlMaxBytes) {
        self.postMessage({ id: msg.id, ok: false, status: 413, data: { error: 'file_too_large' } });
        return;
      }
      const dlBuf = await res.arrayBuffer();
      if (dlBuf.byteLength > dlMaxBytes) {
        self.postMessage({ id: msg.id, ok: false, status: 413, data: { error: 'file_too_large' } });
        return;
      }
      self.postMessage({ id: msg.id, ok: true, status: res.status, mime: dlMime, buffer: dlBuf }, [dlBuf]);
      return;
    }
    const ct = (res.headers.get('Content-Type') || '').toLowerCase();
    let data = null;
    if (ct.includes('application/json')) {
      data = await res.json().catch(() => null);
    } else if (res.status !== 204) {
      const txt = await res.text().catch(() => '');
      try {
        data = txt ? JSON.parse(txt) : null;
      } catch (_err) {
        data = { message: txt };
      }
    }
    self.postMessage({
      id: msg.id,
      ok: res.ok,
      status: res.status,
      retryAfter: res.headers.get('Retry-After') || '',
      data,
    });
  }

  self.onmessage = async (ev) => {
    const msg = ev.data || {};
    try {
      if (msg.type === 'init') {
        orgOrigin = validateOrigin(msg.orgOrigin);
        self.postMessage({ id: msg.id, ok: true });
        return;
      }
      if (msg.type === 'set_token') {
        token = typeof msg.token === 'string' ? msg.token : '';
        sseBackoffMs = 1000;
        self.postMessage({ id: msg.id, ok: true });
        return;
      }
      if (msg.type === 'clear_token') {
        token = '';
        closeSse();
        self.postMessage({ id: msg.id, ok: true });
        return;
      }
      if (msg.type === 'login') {
        const url = sameOriginUrl('/api/v1/auth/guest/shell-login');
        const res = await fetch(url, {
          method: 'POST',
          mode: 'cors',
          credentials: 'omit',
          redirect: 'error',
          referrerPolicy: 'no-referrer',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            username: String(msg.username || ''),
            password: String(msg.password || ''),
            remember: !!msg.remember,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data || typeof data.token !== 'string') {
          self.postMessage({
            id: msg.id,
            ok: false,
            status: res.status,
            retryAfter: res.headers.get('Retry-After') || '',
            data,
          });
          return;
        }
        token = data.token;
        sseBackoffMs = 1000;
        const replyData = msg.returnToken
          ? data
          : { expires_at: data.expires_at, ttl_seconds: data.ttl_seconds, user: data.user };
        self.postMessage({ id: msg.id, ok: true, status: res.status, data: replyData });
        return;
      }
      if (msg.type === 'logout') {
        closeSse();
        if (token && orgOrigin) {
          const cur = token;
          token = '';
          try {
            await fetch(sameOriginUrl('/api/v1/auth/guest/shell-logout'), {
              method: 'POST',
              mode: 'cors',
              credentials: 'omit',
              redirect: 'error',
              referrerPolicy: 'no-referrer',
              headers: { Authorization: 'Bearer ' + cur, 'Content-Type': 'application/json' },
              body: '{}',
            });
          } catch (_err) {
            /* best effort */
          }
        }
        self.postMessage({ id: msg.id, ok: true });
        return;
      }
      if (msg.type === 'request') {
        await handleRequest(msg);
        return;
      }
      if (msg.type === 'sse_open') {
        if (!token || !orgOrigin) return;
        if (msg.lastId !== undefined && msg.lastId !== null) {
          sseLastId = String(msg.lastId);
        }
        closeSse();
        const myGen = sseGen;
        startSseLoop(myGen);
        return;
      }
      if (msg.type === 'sse_close') {
        closeSse();
        return;
      }
    } catch (err) {
      self.postMessage({
        id: msg.id,
        ok: false,
        status: 0,
        data: { error: 'worker_error', message: err && err.message ? err.message : 'worker request failed' },
      });
    }
  };
}());
