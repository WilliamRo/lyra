"""Real 3-stage combined E2E test for Task #373 (Widget P2P Audio Transfer).

Exercises all three CR-cleared stages together without proxies or mock brokers:
- Stage 1: Real Lyra HTTP server (`SeededBoard`) + real `StunResponder` on 127.0.0.1
- Stage 2: Real headless Chromium Board UI (`widget-p2p.js` + Task #375 hardened `widget-frame.html`)
- Stage 3: Real `connectors/audio-sender/lyra_audio_sender.py` (`LyraAudioSender`)

Verifies:
1. Live HTTP CSP headers: `WIDGET_FRAME_CSP` on `/static/widget-frame.html` and `OWNER_INDEX_CSP`
   (`media-src 'self' blob:;`) on authenticated `/`.
2. Widget iframe uses `/static/widget-frame.html` with `sandbox="allow-scripts"` (no `allow-same-origin`).
3. End-to-end AAC-LC M4A (> 1.1 MiB, crossing 2+ 512 KiB ACK intervals) transfer over `/widget/audio/*`
   HTTP signaling and WebRTC DataChannel (`LYA1`, `v: 1` control schema, `<= 16,384 B` frames).
4. Receiver SHA-256 verification + `VERIFIED`, strictly non-relay selected candidate pair, and atomic
   IndexedDB commit (`1` row in `assets`, `0` rows in `staging`).
5. Count-only `audio_transfer` audit row in SQLite and zero audio bytes or SDP in DB backup.
6. Stopping sender and revoking the audio-source bot leaves asset metadata intact with
   `source_online: false`; reloading Chrome on the same persistent profile plays and seeks cached audio
   offline with `0` new `RTCPeerConnection`s, `0` JS errors, and `0` CSP violations.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parents[1]
SENDER_DIR = REPO / 'connectors' / 'audio-sender'
for _p in (TESTS.parent, TESTS, TESTS / 'js', SENDER_DIR):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import cdp as cdp_mod  # noqa: E402
from cdp import Chrome, remove_profile  # noqa: E402
import lyra_audio_sender as sender_mod  # noqa: E402
from lyra_server import backup  # noqa: E402
from lyra_server.stun import StunResponder  # noqa: E402
from lyra_server.web import OWNER_INDEX_CSP, WIDGET_FRAME_CSP  # noqa: E402
import qa_board as board  # noqa: E402
from test_task373_e2e import AUDIO_WIDGET_HTML, _clear_stale_devtools_port, build_test_m4a  # noqa: E402

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task373CombinedE2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.fixture_bytes, cls.fixture_sha, cls.fixture_dur_ms = build_test_m4a()

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.stun = StunResponder(bind='127.0.0.1', port=0)
    self.stun_port = self.stun.start()
    self.assertGreater(self.stun_port, 0)
    orig_stun = self.home.app._stun
    orig_pub = self.home.app.settings.p2p_stun_public_host
    orig_bind = self.home.app.settings.p2p_stun_bind
    self.home.app._stun = self.stun
    self.home.app.settings.p2p_stun_bind = '127.0.0.1'
    self.home.app.settings.p2p_stun_public_host = '127.0.0.1'
    self.addCleanup(setattr, self.home.app, '_stun', orig_stun)
    self.addCleanup(setattr, self.home.app.settings, 'p2p_stun_public_host', orig_pub)
    self.addCleanup(setattr, self.home.app.settings, 'p2p_stun_bind', orig_bind)
    self.addCleanup(self.stun.stop)
    self.conv = self.home.task_conv
    self.owner_id = self.home.owner.call('GET', '/api/v1/board')['owner']['id']

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def open_page(self, profile, width=1440, height=900):
    _clear_stale_devtools_port(profile)
    orig_mkdtemp = cdp_mod.tempfile.mkdtemp
    orig_rm = cdp_mod.remove_profile
    cdp_mod.tempfile.mkdtemp = lambda *a, **kw: profile
    cdp_mod.remove_profile = lambda _p: None
    try:
      ch = Chrome(reuse=False)
    finally:
      cdp_mod.tempfile.mkdtemp = orig_mkdtemp
      cdp_mod.remove_profile = orig_rm
    c = ch.open_page(width, height, mobile=width < 640)
    orig_close = c.close
    closed = {'done': False}

    def _close_keep():
      if closed['done']:
        return
      closed['done'] = True
      orig_r = cdp_mod.remove_profile
      cdp_mod.remove_profile = lambda _p: None
      try:
        orig_close()
      finally:
        cdp_mod.remove_profile = orig_r
        _clear_stale_devtools_port(profile)

    c.close = _close_keep
    self.addCleanup(_close_keep)
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      window.__pcCount = 0;
      const _PC = window.RTCPeerConnection;
      if (_PC) {
        window.RTCPeerConnection = function (...args) {
          window.__pcCount += 1;
          return new _PC(...args);
        };
        window.RTCPeerConnection.prototype = _PC.prototype;
      }
    """})
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board', timeout=12)
    return c

  def assert_clean_page(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'uncaught JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def open_conv(self, c):
    c.eval(f'openConv({self.conv}, {{ user: true }}), true')
    c.wait_for(
      f'S.conv && S.conv.id === {self.conv} && S.msgsConvId === {self.conv} '
      '&& document.querySelector("#messages").getBoundingClientRect().height > 0',
      timeout=10,
    )

  def wait_ready(self, c, mid):
    c.wait_for(f'document.querySelector({json.dumps(self.card(mid))})?.dataset.state === "ready"', timeout=12)

  def click_frame_btn(self, c, mid, idx_offset_y=20, dx=44):
    sel = json.dumps(self.card(mid) + ' iframe')
    # Wait for post-ready iframe auto-resize and scrollIntoView layout to settle before reading click coords.
    r = c.eval(f'''(async () => {{
      const f = document.querySelector({sel});
      f.scrollIntoView({{ block: 'center' }});
      let prev = null;
      let stable = 0;
      const deadline = Date.now() + 3000;
      while (Date.now() < deadline) {{
        await new Promise((res) => setTimeout(res, 100));
        const b = f.getBoundingClientRect();
        const cur = [Math.round(b.left), Math.round(b.top), Math.round(b.width), Math.round(b.height)];
        if (prev && prev.every((v, i) => v === cur[i])) {{
          stable += 1;
          if (stable >= 3 && cur[3] !== 140) return cur;
          if (stable >= 8) return cur;
        }} else {{
          stable = 0;
          prev = cur;
        }}
      }}
      const b = f.getBoundingClientRect();
      return [b.left, b.top, b.width, b.height];
    }})()''')
    x, y = r[0] + dx, r[1] + idx_offset_y
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def wait_audio_state(self, c, mid, state, timeout=25):
    sel = json.dumps(self.card(mid) + ' .lw-audio')
    c.wait_for(f'document.querySelector({sel})?.dataset.audioState === {json.dumps(state)}', timeout=timeout)

  def inspect_idb(self, c):
    return c.eval("""(async () => {
      const dbs = (await indexedDB.databases()).filter((d) => d.name && d.name.startsWith('lyra-audio-v1-'));
      if (dbs.length !== 1) return { dbCount: dbs.length, names: dbs.map((d) => d.name) };
      const db = await new Promise((resolve, reject) => {
        const req = indexedDB.open(dbs[0].name);
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
      try {
        const readAll = (storeName) => new Promise((resolve, reject) => {
          const tx = db.transaction([storeName], 'readonly');
          const req = tx.objectStore(storeName).getAll();
          req.onsuccess = () => resolve(req.result || []);
          req.onerror = () => reject(req.error);
        });
        const assets = await readAll('assets');
        const staging = await readAll('staging');
        return {
          dbCount: 1,
          assetCount: assets.length,
          stagingCount: staging.length,
          assets: assets.map((a) => ({ assetId: a.assetId, sha256: a.sha256, size: a.size, blobSize: a.blob ? a.blob.size : -1 })),
        };
      } finally {
        db.close();
      }
    })()""")

  def verify_seek(self, c, mid, targets=(0.2, 2.5, 4.8)):
    seek_sel = json.dumps(self.card(mid) + ' .lw-audio-seek')
    time_sel = json.dumps(self.card(mid) + ' .lw-audio-time')
    for target in targets:
      info = c.eval(f'''(async () => {{
        const btn = document.querySelector({seek_sel});
        const dur = {self.fixture_dur_ms / 1000.0};
        btn.value = String(Math.round(({target} / dur) * 1000));
        btn.dispatchEvent(new Event('change', {{ bubbles: true }}));
        await new Promise((r) => setTimeout(r, 250));
        return document.querySelector({time_sel})?.textContent || '';
      }})()''')
      self.assertIn('/ 00:05', info, f'seek target={target} got {info!r}')
      mm_ss = info.split(' / ', 1)[0]
      mins, secs = [int(p) for p in mm_ss.split(':')]
      self.assertAlmostEqual(mins * 60 + secs, int(target), delta=1, msg=f'target={target} got {info!r}')

  def test_real_three_stage_transfer_atomic_cache_and_offline_reload(self):
    # 1. Verify live CSP headers on Stage 1 server directly (no proxy).
    with NO_PROXY.open(urllib.request.Request(self.home.base + '/static/widget-frame.html'), timeout=10) as resp:
      self.assertEqual(resp.status, 200)
      self.assertEqual(resp.headers.get('Content-Security-Policy'), WIDGET_FRAME_CSP)
    idx_req = urllib.request.Request(self.home.base + '/', headers={'Cookie': self.home.owner.cookie})
    with NO_PROXY.open(idx_req, timeout=10) as resp:
      self.assertEqual(resp.status, 200)
      self.assertEqual(resp.headers.get('Content-Security-Policy'), OWNER_INDEX_CSP)
      self.assertIn("media-src 'self' blob:;", resp.headers.get('Content-Security-Policy'))

    # 2. Publish live widget and issue a real lywb_ audio_source bot.
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': AUDIO_WIDGET_HTML,
      'mode': 'live',
      'title': 'Combined 373 Deck',
      'summary': 'Real 3-stage P2P audio integration test.',
      'public': {},
      'height_hint': 140,
    })['message']
    mid = msg['id']
    issued = self.home.agents['dario'].call('POST', f'/api/v1/messages/{mid}/widget/bot', {
      'label': 'Sender373Combined',
      'scopes': ['audio_source'],
      'ttl_seconds': 3600,
    })

    profile = tempfile.mkdtemp(prefix='lyra-373-combined-prof-')
    self.addCleanup(remove_profile, profile)
    with tempfile.TemporaryDirectory(prefix='lyra-373-combined-') as tmp:
      d = Path(tmp)
      m4a_path = d / 'combined373.m4a'
      m4a_path.write_bytes(self.fixture_bytes)
      tok_file = d / 'bot.tok'
      fd = os.open(str(tok_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
      try:
        os.write(fd, (issued['token'] + '\n').encode('utf-8'))
      finally:
        os.close(fd)
      token = sender_mod.load_token(token_file=tok_file)

      sender = sender_mod.LyraAudioSender(
        server_url=self.home.base,
        widget_id=mid,
        file_path=m4a_path,
        token=token,
        title='Combined 373 Track',
        revoke_on_exit=False,
      )
      self.addCleanup(sender.close)
      sender.register_asset()
      asset_id = sender.asset_id
      self.assertEqual(asset_id, 1)

      assets_view = self.home.owner.call('GET', f'/api/v1/messages/{mid}/widget/audio/assets')
      self.assertEqual(len(assets_view['assets']), 1)
      self.assertIs(assets_view['assets'][0]['source_online'], True)
      self.assertEqual(assets_view['ice_servers'], [{'urls': [f'stun:127.0.0.1:{self.stun_port}']}])

      sender_err = []
      sender_res = []

      def run_sender():
        try:
          st, res = sender.client.call('POST', f'/api/v1/messages/{mid}/widget/audio/claim?wait=25', {}, timeout=35.0)
          if st != 200 or not res.get('sessions'):
            raise RuntimeError(f'claim failed: {st} {res}')
          sender_res.append(sender.serve_session(res['sessions'][0]))
        except Exception as exc:  # noqa: BLE001
          sender_err.append(exc)
        finally:
          sender.close()

      sender_thread = threading.Thread(target=run_sender, daemon=True)
      sender_thread.start()
      c = self.open_page(profile=profile)
      try:
        self.open_conv(c)
        self.wait_ready(c, mid)

        # Verify Task #375 hardened iframe sandbox.
        frame_attrs = c.eval(f'''(() => {{
          const f = document.querySelector({json.dumps(self.card(mid) + ' iframe')});
          return {{ src: f?.getAttribute('src') || '', sandbox: f?.getAttribute('sandbox') || '' }};
        }})()''')
        self.assertIn('/static/widget-frame.html', frame_attrs['src'])
        self.assertIn('allow-scripts', frame_attrs['sandbox'].split())
        self.assertNotIn('allow-same-origin', frame_attrs['sandbox'].split())

        # Present asset from inside sandboxed iframe -> click Get audio.
        self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
        self.wait_audio_state(c, mid, 'uncached', timeout=15)
        c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
        self.wait_audio_state(c, mid, 'cached', timeout=25)
        self.assertEqual(c.eval('window.__pcCount'), 1)

        sender_thread.join(timeout=15)
        self.assertFalse(sender_thread.is_alive(), 'sender thread hung')
        self.assertEqual(sender_err, [], sender_err)
        self.assertEqual(len(sender_res), 1)
        self.assertEqual(sender_res[0]['outcome'], 'verified')
        self.assertEqual(sender_res[0]['bytes'], len(self.fixture_bytes))
        self.assertEqual(sender_res[0]['acked'], len(self.fixture_bytes))
        sender_mod.validate_selected_pair(sender_res[0]['pair'])

        # Atomic IndexedDB commit: exactly 1 asset record, 0 staging records.
        idb = self.inspect_idb(c)
        self.assertEqual(idb['dbCount'], 1, idb)
        self.assertEqual(idb['assetCount'], 1, idb)
        self.assertEqual(idb['stagingCount'], 0, idb)
        self.assertEqual(idb['assets'][0], {
          'assetId': asset_id,
          'sha256': self.fixture_sha,
          'size': len(self.fixture_bytes),
          'blobSize': len(self.fixture_bytes),
        })

        # Verify live decode & seek.
        self.verify_seek(c, mid)

        # Count-only audit row; zero audio bytes or SDP in SQLite backup.
        ev = self.home.app.db.one(
          "SELECT detail_json FROM widget_bot_events WHERE widget_message_id=? AND event_kind='audio_transfer' ORDER BY id DESC LIMIT 1",
          (mid,),
        )
        self.assertIsNotNone(ev)
        self.assertEqual(json.loads(ev[0]), {
          'asset_id': asset_id,
          'viewer_id': self.owner_id,
          'mode': 'direct',
          'outcome': 'verified',
          'bytes': len(self.fixture_bytes),
        })
        snap = d / 'snap.sqlite'
        backup.backup(self.home.settings.db_path, snap)
        blob = snap.read_bytes()
        self.assertNotIn(self.fixture_bytes[:64], blob)
        self.assertNotIn(b'webrtc-datachannel', blob)
        self.assertNotIn(b'a=candidate:', blob)
        self.assert_clean_page(c)
      finally:
        sender.stop()
        sender.close()
        if sender_thread.is_alive():
          sender_thread.join(timeout=5)
        c.close()

      # 3. Revoke audio-source bot (asset metadata preserved, source_online=False) and reload Chrome offline.
      self.home.agents['dario'].call('DELETE', f'/api/v1/messages/{mid}/widget/bot')
      offline_view = self.home.owner.call('GET', f'/api/v1/messages/{mid}/widget/audio/assets')
      self.assertEqual(len(offline_view['assets']), 1)
      self.assertIs(offline_view['assets'][0]['source_online'], False)

      c2 = self.open_page(profile=profile)
      try:
        self.open_conv(c2)
        self.wait_ready(c2, mid)
        self.click_frame_btn(c2, mid, idx_offset_y=20, dx=44)
        self.wait_audio_state(c2, mid, 'cached', timeout=10)
        self.assertEqual(c2.eval('window.__pcCount'), 0, 'offline cache hit must create 0 new RTCPeerConnections')

        c2.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-play")}).click(), true')
        c2.eval('new Promise((r) => setTimeout(() => r(true), 200))')
        self.verify_seek(c2, mid)

        idb2 = self.inspect_idb(c2)
        self.assertEqual(idb2['dbCount'], 1, idb2)
        self.assertEqual(idb2['assetCount'], 1, idb2)
        self.assertEqual(idb2['stagingCount'], 0, idb2)
        self.assert_clean_page(c2)
      finally:
        c2.close()


if __name__ == '__main__':
  unittest.main()
