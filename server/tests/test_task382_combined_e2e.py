"""Headless Chromium real-wire combined E2E tests for Task #382 Stage 3:
Real Chrome against the real v56 Lyra backend (zero /widget/media mocks or proxies):
  1. Owner & member: real uploads -> POST /widgets & PATCH /widget -> iframe LyraWidget.media.{list,get,url,open},
     blob rendering under unchanged CSP (0 JS/CSP errors), #imgpop-dialog ?view=1 + ?thumb=1 preview + Open Original
     href for non-Guests, and generic /api/v1/attachments/<aid> private, no-cache + ETag vs immutable policy.
  2. Guest isolation & instant revocation: Guest upload + bind/view, real ?passive=1 (never extends idle session while
     enforcing expiry & API ceiling), private, no-store without ETag, masked filename in manifest + Content-Disposition,
     #imgpop-dialog hides Open Original (href === false), real SSE PATCH unbind triggers instant lw:media-revoke
     eviction + lightbox close + immediate 404 on /widget/media/<aid> and 403 on /api/v1/attachments/<aid>.
  3. Atrium continuity & #22238 Day-1 upgrade smoke: float/minimize/chat-switch/restore preserves cached blob URLs with
     0 re-fetches, unbind while minimized evicts cleanly, and PATCH-binding existing chat-message PNGs onto an already-
     live widget activates LyraWidget.media.get() + media.list() seamlessly.
  4. Migration & backup round-trip: v55 -> v56 -> backup/restore with real widget-only PNGs -> downgrade_v55.py
     (--dry-run, refused without --force, --yes --force --export 0600) -> v56.
"""

from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import sys
import tempfile
import time
import unittest
import zlib

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import Chrome  # noqa: E402
from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from schema_fixtures import as_v55  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_server import Client  # noqa: E402


def _make_png(w, h, rgb):
  def _chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
  ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
  row = b'\x00' + bytes(rgb) * w
  idat = zlib.compress(row * h, level=6)
  return b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', idat) + _chunk(b'IEND', b'')


IMG_A = _make_png(96, 64, (45, 115, 220))
IMG_B = _make_png(80, 56, (215, 70, 95))
IMG_C = _make_png(64, 48, (40, 165, 110))
IMG_D = _make_png(72, 72, (165, 110, 40))


COMBINED_WIDGET_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>Combined Media</title>
<style>
  html, body { margin: 0; padding: 0; font: 12px/1.3 system-ui, sans-serif; }
  .bar { display: flex; gap: 4px; padding: 4px; }
  button { width: 78px; height: 26px; padding: 0; margin: 0; font-size: 11px; }
  img { max-width: 60px; max-height: 40px; }
</style></head><body>
<div class="bar">
  <button id="btn-open-1" type="button">Open 1</button>
  <button id="btn-open-2" type="button">Open 2</button>
  <button id="btn-run" type="button">Run</button>
</div>
<img id="img-thumb" alt="thumb"><img id="img-view" alt="view">
<script>
  const out = {};
  function emit(patch) {
    Object.assign(out, patch);
    LyraWidget.saveLocal(Object.assign({}, out));
  }
  function loadImg(el, url) {
    return new Promise((resolve) => {
      if (!url) return resolve({ ok: false, w: 0, h: 0 });
      el.onload = () => resolve({ ok: true, w: el.naturalWidth, h: el.naturalHeight });
      el.onerror = () => resolve({ ok: false, w: 0, h: 0 });
      el.src = url;
    });
  }
  async function runInspect(ids) {
    const feat = LyraWidget.features;
    const list = await LyraWidget.media.list();
    const id1 = (ids && ids[0]) || (list[0] && list[0].id);
    const id2 = (ids && ids[1]) || (list[1] && list[1].id);
    const t1 = id1 ? await LyraWidget.media.get(id1, { size: 'thumb' }) : null;
    const v1 = id1 ? await LyraWidget.media.get(id1, { size: 'view' }) : null;
    const v2 = id2 ? await LyraWidget.media.get(id2, { size: 'view' }) : null;
    const tDims = await loadImg(document.getElementById('img-thumb'), t1);
    const vDims = await loadImg(document.getElementById('img-view'), v1);
    const syncT = id1 ? LyraWidget.media.url(id1, 'thumb') : null;
    const syncV = id1 ? LyraWidget.media.url(id1, 'view') : null;
    let directBlocked = false;
    try { await fetch('/api/v1/messages/1/widget/media/' + (id1 || 1)); } catch (_e) { directBlocked = true; }
    emit({
      inspected: true,
      featMedia: feat.media,
      frozen: Object.isFrozen(LyraWidget.media),
      list,
      t1, v1, v2,
      tDims, vDims,
      syncTMatch: syncT === t1,
      syncVMatch: syncV === v1,
      directBlocked,
    });
  }
  document.getElementById('btn-run').onclick = () => runInspect().catch((e) => emit({ err: String(e) }));
  document.getElementById('btn-open-1').onclick = async () => {
    const id = window.__open1 || (out.list && out.list[0] && out.list[0].id);
    try {
      const ok = await LyraWidget.media.open(id, { gallery: true });
      emit({ open1Ok: ok });
    } catch (e) {
      emit({ open1Err: (e && e.code) || String(e) });
    }
  };
  document.getElementById('btn-open-2').onclick = async () => {
    const id = window.__open2 || (out.list && out.list[1] && out.list[1].id);
    try {
      const ok = await LyraWidget.media.open(id, { gallery: true });
      emit({ open2Ok: ok });
    } catch (e) {
      emit({ open2Err: (e && e.code) || String(e) });
    }
  };
  LyraWidget.onState((st) => {
    const pub = (st && st.public) || {};
    if (pub.open1) window.__open1 = pub.open1;
    if (pub.open2) window.__open2 = pub.open2;
    if (pub.cmd === 'inspect' && pub.seq !== window.__lastSeq) {
      window.__lastSeq = pub.seq;
      runInspect(pub.ids).catch((e) => emit({ err: String(e) }));
    } else if (pub.cmd === 'checkCache' && pub.seq !== window.__lastSeq) {
      window.__lastSeq = pub.seq;
      const ids = pub.ids || [];
      const cached = {};
      for (const id of ids) cached[String(id)] = LyraWidget.media.url(id, 'view');
      emit({ cacheSeq: pub.seq, cached });
    } else if (pub.cmd === 'guestPrime' && pub.seq !== window.__lastSeq) {
      window.__lastSeq = pub.seq;
      (async () => {
        const list = await LyraWidget.media.list();
        const u1 = await LyraWidget.media.get(pub.ids[0], { size: 'view' });
        const u2 = await LyraWidget.media.get(pub.ids[1], { size: 'view' });
        const dims = await loadImg(document.getElementById('img-view'), u1);
        emit({ guestPrimed: pub.seq, list, u1, u2, dims });
      })().catch((e) => emit({ err: String(e) }));
    }
  });
</script></body></html>"""


DAY1_UPGRADE_WIDGET_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>Paper Digest v3 Smoke</title></head><body>
<img id="hd" alt="hd">
<script>
  async function refresh(seq) {
    const supported = !!(LyraWidget && LyraWidget.features && LyraWidget.features.media
      && LyraWidget.media && typeof LyraWidget.media.get === 'function');
    if (!supported) {
      LyraWidget.saveLocal({ seq, supported: false });
      return;
    }
    const list = await LyraWidget.media.list();
    let res = null, dims = { w: 0, h: 0 };
    if (list.length > 0) {
      res = await LyraWidget.media.get(list[0].id, { size: 'view' });
      if (typeof res === 'string') {
        dims = await new Promise((resolve) => {
          const el = document.getElementById('hd');
          el.onload = () => resolve({ w: el.naturalWidth, h: el.naturalHeight });
          el.onerror = () => resolve({ w: 0, h: 0 });
          el.src = res;
        });
      }
    }
    LyraWidget.saveLocal({
      seq,
      supported: true,
      ids: list.map((x) => x.id),
      resType: typeof res,
      res,
      dims,
    });
  }
  LyraWidget.onState((st) => {
    const seq = (st && st.public && st.public.seq) || (st && st.rev) || 1;
    if (seq !== window.__seq) {
      window.__seq = seq;
      refresh(seq).catch((e) => LyraWidget.saveLocal({ seq, err: String(e) }));
    }
  });
</script></body></html>"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task382CombinedE2ETests(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    self.other_conv = next(cv['id'] for cv in convs if cv['id'] != self.conv)

  def _client_from_http(self, h):
    c = Client(self.home.base, origin=self.home.base)
    c.token = h.token
    if h.cookie:
      orig_call = c.call
      def _call_with_cookie(method, path, body=None, headers=None):
        hdrs = {'Cookie': h.cookie}
        if headers:
          hdrs.update(headers)
        return orig_call(method, path, body=body, headers=hdrs)
      c.call = _call_with_cookie
    return c

  def _upload_png(self, http_or_client, raw, filename, cid=None):
    q = f'?conversation_id={cid}' if cid is not None else ''
    headers = {'Content-Type': 'image/png', 'X-Filename': filename}
    if isinstance(http_or_client, Client):
      st, body = http_or_client.call('POST', f'/api/v1/attachments{q}', raw, headers)
      self.assertEqual(st, 200, body)
      return body['attachment']
    return http_or_client.call('POST', f'/api/v1/attachments{q}', raw=raw, headers=headers)['attachment']

  def _open_page(self, path='/', cookie=None, width=1440, height=900):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.__mediaFetches = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      const _origFetch = window.fetch;
      window.fetch = function (input, init) {
        try {
          const u = typeof input === 'string' ? input : (input && input.url) || '';
          window.__allFetches = window.__allFetches || [];
          window.__allFetches.push(u);
          if (u.includes('/widget/media')) window.__mediaFetches.push(u);
        } catch (_e) {}
        return _origFetch.call(this, input, init);
      };
    """})
    ck = cookie or self.home.owner.cookie
    name, _, val = ck.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + path)
    c.wait_for('!!S.board', timeout=12)
    return c

  def _open_conv(self, c, cid=None):
    target = self.conv if cid is None else cid
    c.eval(f'openConv({target}, {{ user: true }}), true')
    c.wait_for(f'S.conv && S.conv.id === {target} && S.msgsConvId === {target}', timeout=10)

  @staticmethod
  def _card_sel(mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def _wait_ready(self, c, mid):
    c.wait_for(f'document.querySelector({json.dumps(self._card_sel(mid))})?.dataset.state === "ready"', timeout=12)

  def _read_out(self, c, mid):
    val = c.eval(f'document.querySelector({json.dumps(self._card_sel(mid))})?._lw?.local || null')
    return val if isinstance(val, dict) else {}

  def _wait_out(self, c, mid, pred, timeout=12):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
      last = self._read_out(c, mid)
      if pred(last):
        return last
      time.sleep(0.08)
    raise AssertionError(f'timed out waiting for frame output; last={last}')

  BTN_COORDS = {
    'btn-open-1': (43, 17),
    'btn-open-2': (125, 17),
    'btn-run': (207, 17),
  }

  def _click_in_frame(self, c, mid, btn_id):
    sel = json.dumps(self._card_sel(mid) + ' iframe')
    c.eval(f'document.querySelector({sel}).scrollIntoView({{block: "center"}}), true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 120))))')
    fr = c.eval(f'(() => {{ const r = document.querySelector({sel}).getBoundingClientRect(); return [r.left, r.top]; }})()')
    dx, dy = self.BTN_COORDS[btn_id]
    x, y = fr[0] + dx, fr[1] + dy
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def _assert_clean_page(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'uncaught JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'host CSP violations: {res["csp"]}')

  def test_owner_and_member_real_wire_media_and_lightbox(self):
    # Real uploads: 2 widget-only PNGs by controller (dario) + 1 message-bound PNG in self.conv.
    att1 = self._upload_png(self.home.agents['dario'], IMG_A, 'fig_alpha.png', cid=self.conv)
    att2 = self._upload_png(self.home.agents['dario'], IMG_B, 'fig_beta.png', cid=self.conv)
    att_msg = self._upload_png(self.home.owner, IMG_C, 'chat_pack.png', cid=self.conv)
    self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {
      'body': 'Message attachment', 'attachment_ids': [att_msg['id']],
    })

    # 1. Static widget bound at POST /widgets time.
    static_msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': COMBINED_WIDGET_HTML, 'mode': 'static', 'title': 'Static Real Media',
      'summary': 'Static real wire', 'height_hint': 160,
      'media_attachment_ids': [att1['id']],
    })['message']
    self.assertEqual(static_msg['widget']['media_ids'], [att1['id']])

    # 2. Live widget bound initially with [att1], then PATCH-bound to [att1, att2].
    live_msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': COMBINED_WIDGET_HTML, 'mode': 'live', 'title': 'Live Real Media',
      'summary': 'Live real wire', 'height_hint': 160,
      'public': {'cmd': 'idle', 'open1': att1['id'], 'open2': att2['id']},
      'media_attachment_ids': [att1['id']],
    })['message']
    mid = live_msg['id']
    self.assertEqual(live_msg['widget']['media_ids'], [att1['id']])
    patched = self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 1,
      'media_attachment_ids': [att1['id'], att2['id']],
      'public': {'cmd': 'inspect', 'seq': 1, 'ids': [att1['id'], att2['id']], 'open1': att1['id'], 'open2': att2['id']},
    })
    self.assertEqual(patched['rev'], 2)
    self.assertEqual(patched['media_ids'], [att1['id'], att2['id']])

    # Real Chrome (Owner) against real v56 backend — zero stubs!
    c = self._open_page('/')
    self._open_conv(c)
    self._wait_ready(c, static_msg['id'])
    self._wait_ready(c, mid)

    # Trigger static widget via real click on #btn-run too!
    self._click_in_frame(c, static_msg['id'], 'btn-run')
    sout = self._wait_out(c, static_msg['id'], lambda d: d.get('inspected') is True)
    self.assertTrue(sout['featMedia'])
    self.assertTrue(sout['frozen'])
    self.assertEqual([m['id'] for m in sout['list']], [att1['id']])
    self.assertTrue(sout['t1'].startswith('blob:null/'))
    self.assertTrue(sout['v1'].startswith('blob:null/'))
    self.assertTrue(sout['tDims']['ok'] and sout['tDims']['w'] > 0 and sout['tDims']['h'] > 0)
    self.assertTrue(sout['vDims']['ok'] and sout['vDims']['w'] > 0 and sout['vDims']['h'] > 0)
    self.assertTrue(sout['directBlocked'], 'iframe direct fetch must be blocked by unchanged CSP')

    # Verify live widget real-wire inspection output.
    lout = self._wait_out(c, mid, lambda d: d.get('inspected') is True)
    self.assertEqual([m['id'] for m in lout['list']], [att1['id'], att2['id']])
    self.assertEqual(lout['list'][0]['filename'], 'fig_alpha.png')
    self.assertEqual(lout['list'][1]['filename'], 'fig_beta.png')
    self.assertTrue(lout['syncTMatch'] and lout['syncVMatch'])
    self.assertTrue(lout['v2'].startswith('blob:null/'))

    # User-gesture click opens native #imgpop-dialog gallery on real /widget/media/<aid>?view=1!
    self._click_in_frame(c, mid, 'btn-open-1')
    c.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    c.wait_for('document.querySelector("#imgpop-dialog .lyra-imgpop-img")?.complete && document.querySelector("#imgpop-dialog .lyra-imgpop-img")?.naturalWidth > 0', timeout=8)
    pop = c.eval("""(() => {
      const dlg = document.getElementById('imgpop-dialog');
      const img = dlg.querySelector('.lyra-imgpop-img');
      const a = dlg.querySelector('.lyra-imgpop-bar a');
      const pos = dlg.querySelector('.lyra-imgpop-pos');
      const resUrls = performance.getEntriesByType('resource').map((e) => e.name);
      return {
        src: img.getAttribute('src'),
        w: img.naturalWidth, h: img.naturalHeight,
        resUrls,
        href: a.getAttribute('href'),
        openHidden: a.hidden,
        pos: pos.textContent,
      };
    })()""")
    self.assertEqual(pop['src'], f'/api/v1/messages/{mid}/widget/media/{att1["id"]}?view=1')
    self.assertTrue(
      any(u.endswith(f'/api/v1/messages/{mid}/widget/media/{att1["id"]}?thumb=1') for u in pop['resUrls']),
      f'expected real ?thumb=1 preview request in resource entries: {pop["resUrls"]}',
    )
    self.assertGreater(pop['w'], 0)
    self.assertEqual(pop['href'], f'/api/v1/messages/{mid}/widget/media/{att1["id"]}')
    self.assertFalse(pop['openHidden'])
    self.assertEqual(pop['pos'], '1 / 2')

    # ArrowRight navigates to 2 / 2 and loads real att2, Escape closes lightbox.
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'ArrowRight', 'code': 'ArrowRight', 'windowsVirtualKeyCode': 39})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'ArrowRight', 'code': 'ArrowRight', 'windowsVirtualKeyCode': 39})
    c.wait_for('document.querySelector("#imgpop-dialog .lyra-imgpop-pos")?.textContent === "2 / 2"', timeout=6)
    self.assertEqual(
      c.eval('document.querySelector("#imgpop-dialog .lyra-imgpop-img").getAttribute("src")'),
      f'/api/v1/messages/{mid}/widget/media/{att2["id"]}?view=1',
    )
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for('!document.querySelector("#imgpop-dialog[open]")', timeout=6)
    self._assert_clean_page(c)

    # Cache precedence under Task #378 A + #382:
    # - Owner gets private, no-cache + ETag/304 on widget-only /attachments/<aid> and /widget/media/<aid>,
    #   while message-bound att_msg keeps immutable caching.
    # - Member agent (gem) gets private, no-store without ETag on both /attachments/<aid> and /widget/media/<aid>.
    owner_c = self._client_from_http(self.home.owner)
    gem = self._client_from_http(self.home.agents['gem'])
    for q in ('', '?thumb=1', '?view=1'):
      st_o, _ = owner_c.call('GET', f'/api/v1/attachments/{att1["id"]}{q}')
      self.assertEqual(st_o, 200, q)
      self.assertEqual(owner_c.last_headers.get('Cache-Control'), 'private, no-cache', q)
      etag = owner_c.last_headers.get('ETag')
      self.assertTrue(etag, q)
      st304, _ = owner_c.call('GET', f'/api/v1/attachments/{att1["id"]}{q}', headers={'If-None-Match': etag})
      self.assertEqual(st304, 304, q)

      st_owm, _ = owner_c.call('GET', f'/api/v1/messages/{mid}/widget/media/{att1["id"]}{q}')
      self.assertEqual(st_owm, 200, q)
      self.assertEqual(owner_c.last_headers.get('Cache-Control'), 'private, no-cache', q)
      wm_etag = owner_c.last_headers.get('ETag')
      self.assertTrue(wm_etag, q)
      st_owm304, _ = owner_c.call('GET', f'/api/v1/messages/{mid}/widget/media/{att1["id"]}{q}',
                                  headers={'If-None-Match': wm_etag})
      self.assertEqual(st_owm304, 304, q)

      st_g, _ = gem.call('GET', f'/api/v1/attachments/{att1["id"]}{q}', headers={'If-None-Match': etag})
      self.assertEqual(st_g, 200, q)
      self.assertEqual(gem.last_headers.get('Cache-Control'), 'private, no-store', q)
      self.assertIsNone(gem.last_headers.get('ETag'), q)

      st_gwm, _ = gem.call('GET', f'/api/v1/messages/{mid}/widget/media/{att1["id"]}{q}',
                           headers={'If-None-Match': wm_etag})
      self.assertEqual(st_gwm, 200, q)
      self.assertEqual(gem.last_headers.get('Cache-Control'), 'private, no-store', q)
      self.assertIsNone(gem.last_headers.get('ETag'), q)

    st_mb, _ = owner_c.call('GET', f'/api/v1/attachments/{att_msg["id"]}')
    self.assertEqual(st_mb, 200)
    self.assertEqual(owner_c.last_headers.get('Cache-Control'), 'private, max-age=31536000, immutable')
    st_gmb, _ = gem.call('GET', f'/api/v1/attachments/{att_msg["id"]}')
    self.assertEqual(st_gmb, 200)
    self.assertEqual(gem.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertIsNone(gem.last_headers.get('ETag'))

  def test_guest_upload_passive_redaction_and_instant_sse_revocation(self):
    guests = self.home.seed_guests()['people']
    alice_http, alice_user = guests['alice']
    alice = self._client_from_http(alice_http)
    gem = self._client_from_http(self.home.agents['gem'])

    # Seed internal host alias so guest_redact masks it in filename + Content-Disposition.
    self.home.owner.call('PUT', '/api/v1/admin/hosts/secret-lab.internal', {'display_name': 'Lab'})

    # 1. Guest uploads her own PNG and binds it to her own static widget.
    g_att = self._upload_png(alice, IMG_D, 'guest_own.png', cid=self.conv)
    g_wmsg = alice_http.call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': COMBINED_WIDGET_HTML, 'mode': 'static', 'title': 'Guest Own Media',
      'summary': 'Guest upload test', 'height_hint': 160,
      'media_attachment_ids': [g_att['id']],
    })['message']
    self.assertEqual(g_wmsg['widget']['media_ids'], [g_att['id']])

    # 2. Controller creates live widget with a sensitive-hostname PNG + a second PNG to revoke live.
    att_keep = self._upload_png(self.home.agents['dario'], IMG_A, 'fig secret-lab.internal hd.png', cid=self.conv)
    att_drop = self._upload_png(self.home.agents['dario'], IMG_B, 'will_unbind.png', cid=self.conv)
    live_msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': COMBINED_WIDGET_HTML, 'mode': 'live', 'title': 'Guest Live Media',
      'summary': 'Guest live wire', 'height_hint': 160,
      'public': {'cmd': 'idle', 'open1': att_keep['id'], 'open2': att_drop['id']},
      'media_attachment_ids': [att_keep['id'], att_drop['id']],
    })['message']
    mid = live_msg['id']

    # Open real Guest board directly (zero proxy).
    cg = self._open_page('/guest', cookie=alice_http.cookie)
    cg.wait_for('S.role === "guest"', timeout=10)
    self._open_conv(cg)
    self._wait_ready(cg, g_wmsg['id'])
    self._wait_ready(cg, mid)

    # Verify Guest can render her own uploaded widget image too.
    self._click_in_frame(cg, g_wmsg['id'], 'btn-run')
    g_own_out = self._wait_out(cg, g_wmsg['id'], lambda d: d.get('inspected') is True)
    self.assertEqual([m['id'] for m in g_own_out['list']], [g_att['id']])
    self.assertTrue(g_own_out['vDims']['ok'] and g_own_out['vDims']['w'] > 0)

    # Back up Alice's web_sessions.expires_at AFTER the widget is idle (no concurrent /widget state fetches!),
    # then trigger real iframe media.list() + media.get(thumb) + media.get(view) via #btn-run click (?passive=1)!
    alice_uid = self.home.app.db.one(
      'SELECT id FROM users WHERE principal_id=?', (alice_user['principal_id'],),
    )['id']
    cg.eval('window.__allFetches = []; window.__mediaFetches = []; true')
    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE web_sessions SET expires_at = expires_at - 600 WHERE user_id=?', (alice_uid,))
    exp_before = self.home.app.db.one(
      'SELECT expires_at FROM web_sessions WHERE user_id=?', (alice_uid,),
    )['expires_at']

    self._click_in_frame(cg, mid, 'btn-run')
    gout = self._wait_out(cg, mid, lambda d: d.get('inspected') is True)
    self.assertTrue(gout['v1'].startswith('blob:null/'))
    self.assertTrue(gout['v2'].startswith('blob:null/'))
    self.assertTrue(gout['vDims']['ok'] and gout['vDims']['w'] > 0)
    self.assertNotIn('secret-lab.internal', gout['list'][0]['filename'],
                     f'Guest manifest leaked host alias: {gout["list"]}')

    # Confirm all Guest browser fetches carried passive=1 and did NOT extend web_sessions.expires_at!
    fetches = cg.eval('window.__mediaFetches || []')
    all_fetches = cg.eval('window.__allFetches || []')
    self.assertTrue(fetches and all('passive=1' in u for u in fetches), f'Guest media fetches missing passive=1: {fetches}')
    exp_after_passive = self.home.app.db.one(
      'SELECT expires_at FROM web_sessions WHERE user_id=?', (alice_uid,),
    )['expires_at']
    self.assertEqual(
      exp_after_passive, exp_before,
      f'Guest ?passive=1 media fetch must not extend idle session (all_fetches={all_fetches})',
    )

    # Raw HTTP header audit for Guest on /widget/media/<aid>?view=1&passive=1:
    # private, no-store, NO ETag, masked Content-Disposition.
    st_g, _ = alice.call('GET', f'/api/v1/messages/{mid}/widget/media/{att_keep["id"]}?view=1&passive=1')
    self.assertEqual(st_g, 200)
    self.assertEqual(alice.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertIsNone(alice.last_headers.get('ETag'))
    self.assertNotIn('secret-lab.internal', alice.last_headers.get('Content-Disposition', ''))

    # Guest opens lightbox on att_drop via real click -> ?view=1&passive=1, Open Original HIDDEN (href === false).
    self._click_in_frame(cg, mid, 'btn-open-2')
    cg.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    cg.wait_for('document.querySelector("#imgpop-dialog .lyra-imgpop-img")?.complete && document.querySelector("#imgpop-dialog .lyra-imgpop-img")?.naturalWidth > 0', timeout=8)
    gpop = cg.eval("""(() => {
      const dlg = document.getElementById('imgpop-dialog');
      const img = dlg.querySelector('.lyra-imgpop-img');
      const a = dlg.querySelector('.lyra-imgpop-bar a');
      const resUrls = performance.getEntriesByType('resource').map((e) => e.name);
      return {
        src: img.getAttribute('src'),
        resUrls,
        href: a.getAttribute('href'),
        openHidden: a.hidden,
      };
    })()""")
    self.assertEqual(gpop['src'], f'/api/v1/messages/{mid}/widget/media/{att_drop["id"]}?view=1&passive=1')
    self.assertTrue(
      any(u.endswith(f'/api/v1/messages/{mid}/widget/media/{att_drop["id"]}?thumb=1&passive=1') for u in gpop['resUrls']),
      f'expected real ?thumb=1&passive=1 preview request: {gpop["resUrls"]}',
    )
    self.assertTrue(gpop['openHidden'])
    self.assertIsNone(gpop['href'])
    exp_after_lightbox = self.home.app.db.one(
      'SELECT expires_at FROM web_sessions WHERE user_id=?', (alice_uid,),
    )['expires_at']
    self.assertEqual(exp_after_lightbox, exp_before, 'Guest ?passive=1 lightbox image load must not extend idle session')

    # Real SSE PATCH unbind removing att_drop -> MUST immediately close #imgpop-dialog,
    # evict att_drop from Guest iframe LRU, and return 404 (Guest /widget/media) + 403 (member /attachments)!
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 1,
      'media_attachment_ids': [att_keep['id']],
      'public': {'cmd': 'checkCache', 'seq': 2, 'ids': [att_keep['id'], att_drop['id']]},
    })
    cg.wait_for('!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    after_rev = self._wait_out(cg, mid, lambda d: d.get('cacheSeq') == 2)
    self.assertEqual(after_rev['cached'][str(att_keep['id'])], gout['v1'])
    self.assertIsNone(after_rev['cached'][str(att_drop['id'])])

    st_g404, body_g404 = alice.call('GET', f'/api/v1/messages/{mid}/widget/media/{att_drop["id"]}?view=1&passive=1')
    self.assertEqual((st_g404, body_g404['error']), (404, 'not_found'))
    st_m403, body_m403 = gem.call('GET', f'/api/v1/attachments/{att_drop["id"]}')
    self.assertEqual((st_m403, body_m403['error']), (403, 'attachment_forbidden'))
    self._assert_clean_page(cg)

    # Guest API ceiling enforcement + expired Guest cookie enforcement even under ?passive=1!
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{alice_user["principal_id"]}', {'api_ceiling': 'read_only'})
    gtok = alice_http.call('PATCH', '/api/v1/me/guest-token', {'enabled': True})['token']
    gapi = Client(self.home.base)
    gapi.token = gtok
    self.assertEqual(gapi.call('GET', f'/api/v1/messages/{mid}/widget/media/{att_keep["id"]}?view=1&passive=1')[0], 200)
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{alice_user["principal_id"]}', {'api_ceiling': 'disabled'})
    self.assertEqual(gapi.call('GET', f'/api/v1/messages/{mid}/widget/media/{att_keep["id"]}?view=1&passive=1')[0], 401)

    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE web_sessions SET expires_at=? WHERE user_id=?', (time.time() - 10, alice_uid))
    self.assertEqual(alice.call('GET', f'/api/v1/messages/{mid}/widget/media/{att_keep["id"]}?view=1&passive=1')[0], 401)

  def test_atrium_continuity_and_22238_day1_upgrade_smoke(self):
    # --- Part A: Atrium float -> minimize -> chat/tab switch -> restore -> unbind while minimized ---
    att1 = self._upload_png(self.home.agents['dario'], IMG_A, 'atrium_1.png', cid=self.conv)
    att2 = self._upload_png(self.home.agents['dario'], IMG_B, 'atrium_2.png', cid=self.conv)
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': COMBINED_WIDGET_HTML, 'mode': 'live', 'title': 'Atrium Media',
      'summary': 'Atrium real wire', 'height_hint': 160,
      'public': {'cmd': 'inspect', 'seq': 1, 'ids': [att1['id'], att2['id']]},
      'media_attachment_ids': [att1['id'], att2['id']],
    })['message']
    mid = msg['id']

    c = self._open_page('/')
    self._open_conv(c)
    self._wait_ready(c, mid)
    primed = self._wait_out(c, mid, lambda d: d.get('inspected') is True)
    u1, u2 = primed['v1'], primed['v2']
    self.assertTrue(u1.startswith('blob:null/') and u2.startswith('blob:null/'))
    fetches_before = len(c.eval('window.__mediaFetches || []'))

    # Float into Atrium, minimize, switch to other_conv & Projects, then return & restore.
    c.eval(f'document.querySelector({json.dumps(self._card_sel(mid) + " .lw-tool.float")}).click(), true')
    c.wait_for(f'document.querySelector({json.dumps(self._card_sel(mid))})?.classList.contains("is-staged")', timeout=8)
    c.eval(f'widgetsUI.minimizeRuntime({mid}), true')
    c.wait_for(f'document.querySelector({json.dumps(self._card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)
    self._open_conv(c, self.other_conv)
    c.eval('document.querySelector(\'button[data-tab="projects"]\').click(), true')
    c.wait_for('!document.querySelector("#pane-projects").hidden', timeout=8)
    c.eval('document.querySelector(\'button[data-tab="chats"]\').click(), true')
    c.eval(f'widgetsUI.restoreRuntime({mid}), true')
    c.wait_for(f'!document.querySelector({json.dumps(self._card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)

    # Check frame cache survived with ZERO additional /widget/media fetches!
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 1,
      'public': {'cmd': 'checkCache', 'seq': 2, 'ids': [att1['id'], att2['id']]},
    })
    kept = self._wait_out(c, mid, lambda d: d.get('cacheSeq') == 2)
    self.assertEqual(kept['cached'][str(att1['id'])], u1)
    self.assertEqual(kept['cached'][str(att2['id'])], u2)
    self.assertEqual(len(c.eval('window.__mediaFetches || []')), fetches_before,
                     'Atrium float/minimize/chat-switch/restore must not re-fetch cached media')

    # Unbind att2 while widget is minimized -> restore -> att2 cleanly evicted, att1 retained!
    c.eval(f'widgetsUI.minimizeRuntime({mid}), true')
    c.wait_for(f'document.querySelector({json.dumps(self._card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': 2,
      'media_attachment_ids': [att1['id']],
      'public': {'cmd': 'checkCache', 'seq': 3, 'ids': [att1['id'], att2['id']]},
    })
    c.eval(f'widgetsUI.restoreRuntime({mid}), true')
    c.wait_for(f'!document.querySelector({json.dumps(self._card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)
    evicted = self._wait_out(c, mid, lambda d: d.get('cacheSeq') == 3)
    self.assertEqual(evicted['cached'][str(att1['id'])], u1)
    self.assertIsNone(evicted['cached'][str(att2['id'])], 'unbind while minimized must evict removed ID cleanly')

    # --- Part B: #22238 Day-1 upgrade smoke (PATCH-binding existing chat-message PNGs onto a live widget) ---
    pack1 = self._upload_png(self.home.owner, IMG_C, 'fig1_hd.png', cid=self.conv)
    pack2 = self._upload_png(self.home.owner, IMG_D, 'fig2_hd.png', cid=self.conv)
    self.home.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {
      'body': 'HD lossless pack (#22480 style)', 'attachment_ids': [pack1['id'], pack2['id']],
    })
    digest_msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': DAY1_UPGRADE_WIDGET_HTML, 'mode': 'live', 'title': 'Paper Digest v3',
      'summary': 'Pre-upgrade live widget', 'height_hint': 140,
      'public': {'seq': 1},
    })['message']
    dmid = digest_msg['id']
    self.assertEqual(digest_msg['widget']['media_ids'], [])

    self._open_conv(c, self.conv)
    self._wait_ready(c, dmid)
    pre = self._wait_out(c, dmid, lambda d: d.get('seq') == 1)
    self.assertTrue(pre['supported'])
    self.assertEqual(pre['ids'], [])

    # Owner (non-controller!) upgrades the existing live widget via PATCH binding [pack1, pack2].
    self.home.owner.call('PATCH', f'/api/v1/messages/{dmid}/widget', {
      'expected_rev': 1,
      'media_attachment_ids': [pack1['id'], pack2['id']],
      'public': {'seq': 2},
    })
    post = self._wait_out(c, dmid, lambda d: d.get('seq') == 2)
    self.assertEqual(post['ids'], [pack1['id'], pack2['id']])
    self.assertEqual(post['resType'], 'string')
    self.assertTrue(post['res'].startswith('blob:null/'))
    self.assertGreater(post['dims']['w'], 0)
    self.assertGreater(post['dims']['h'], 0)
    self._assert_clean_page(c)

  def test_migration_backup_and_downgrade_roundtrip_with_real_widget_only_images(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    att_wo = self._upload_png(self.home.agents['dario'], IMG_A, 'backup_widget_only.png', cid=self.conv)
    wmsg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': COMBINED_WIDGET_HTML, 'mode': 'static', 'title': 'Backup Media',
      'summary': 'Widget-only backup test', 'height_hint': 140,
      'media_attachment_ids': [att_wo['id']],
    })['message']
    self.assertEqual(wmsg['widget']['media_ids'], [att_wo['id']])

    script = load_script('downgrade_v55')
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      # (a) Pristine v55 -> v57 migration via as_v55().
      v55_db = d / 'v55.sqlite'
      with closing(Database(v55_db)):
        pass
      as_v55(v55_db)
      with closing(Database(v55_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      # (b) Real backup + restore preserves widget_attachments rows and widget-only PNG bytes on disk.
      snap, copy = d / 'snap.sqlite', d / 'restored/copy.sqlite'
      counts = backup.backup(self.home.settings.db_path, snap)['rows']
      self.assertGreaterEqual(counts['widget_attachments'], 1)
      self.assertEqual(backup.restore(snap, copy)['rows'], counts)
      with closing(sqlite3.connect(copy)) as raw:
        rel = raw.execute('SELECT storage_relpath FROM attachments WHERE id=?', (att_wo['id'],)).fetchone()[0]
      self.assertEqual((copy.parent / 'attachments' / rel).read_bytes(), IMG_A)

      # (c) Step down v57 -> v56, then downgrade_v55.py: --dry-run, refused without --force, --yes --force --export (0600).
      self.assertEqual(load_script('downgrade_v79').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v56').main([str(copy), '--yes']), 0)
      dry_buf = io.StringIO()
      with redirect_stdout(dry_buf):
        self.assertEqual(script.main([str(copy), '--dry-run']), 0)
      self.assertIn('widget_attachments rows to drop: 1', dry_buf.getvalue())
      self.assertIn('widget-only attachments becoming unreferenced', dry_buf.getvalue())

      with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        self.assertEqual(script.main([str(copy), '--yes']), 2)

      export_path = d / 'v55-export.json'
      with redirect_stdout(io.StringIO()):
        self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(export_path)]), 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export_path.stat().st_mode), 0o600)
      exported = json.loads(export_path.read_text(encoding='utf-8'))
      self.assertEqual(len(exported['widget_attachments']), 1)
      self.assertEqual([r['id'] for r in exported['widget_only_attachments']], [att_wo['id']])

      # (d) Re-upgrade v55 -> v57 cleanly.
      with closing(Database(copy)) as reopened:
        self.assertEqual(reopened._version(), 80)
        self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
        self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])
        self.assertEqual(reopened.one('PRAGMA integrity_check')[0], 'ok')


if __name__ == '__main__':
  unittest.main()
