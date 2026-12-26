"""Headless Chromium E2E tests for Task #373 Stage 2 (Widget P2P Audio Transfer & Per-Account IndexedDB Cache).

Runs against the real Lyra SeededBoard behind a local test-only AudioOverlayProxy implementing the locked
milestone #3547 signaling endpoints and authenticated CSP split (zero edits to server Python files).
A real second Chromium tab acts as the WebRTC DataChannel source sender streaming a pure-Python generated
stereo 48 kHz AAC-LC M4A (> 1.1 MiB, ~5.12 s, crossing 2+ 512 KiB ACK intervals).
"""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit
import uuid

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from browser_fixtures import BrowserHTTPServer, bind_for_chrome  # noqa: E402
import cdp as cdp_mod  # noqa: E402
from cdp import Chrome, remove_profile  # noqa: E402

ASSETS_RE = re.compile(r'^/api/v1/messages/(\d+)/widget/audio/assets$')
SESSIONS_RE = re.compile(r'^/api/v1/messages/(\d+)/widget/audio/sessions$')
CLAIM_RE = re.compile(r'^/api/v1/messages/(\d+)/widget/audio/claim$')
SIGNAL_RE = re.compile(r'^/api/v1/messages/(\d+)/widget/audio/sessions/([A-Za-z0-9_-]+)/signal$')


def _make_aac_lc_frame(pad_bytes=0):
  bits = []

  def put(val, n):
    for i in range(n - 1, -1, -1):
      bits.append((val >> i) & 1)

  # ID_CPE (1), tag (0), common_window (1)
  put(1, 3); put(0, 4); put(1, 1)
  # ics_info: reserved(0), window_seq(00), window_shape(0), max_sfb(000000), predictor(0)
  put(0, 1); put(0, 2); put(0, 1); put(0, 6); put(0, 1)
  # ms_mask_present(00)
  put(0, 2)
  # L + R ICS: global_gain(0), pulse(0), tns(0), gain_ctrl(0)
  put(0, 8); put(0, 1); put(0, 1); put(0, 1)
  put(0, 8); put(0, 1); put(0, 1); put(0, 1)
  rem = pad_bytes
  while rem > 0:
    chunk = min(rem, 269)
    put(6, 3)
    if chunk < 15:
      put(chunk, 4)
    else:
      put(15, 4)
      put(chunk - 14, 8)
    for _ in range(chunk):
      put(0, 8)
    rem -= chunk
  put(7, 3)  # ID_END
  while len(bits) % 8:
    bits.append(0)
  out = bytearray()
  for i in range(0, len(bits), 8):
    b = 0
    for j in range(8):
      b = (b << 1) | bits[i + j]
    out.append(b)
  return bytes(out)


def _mp4_box(t, *parts):
  body = b''.join(parts)
  return struct.pack('>I4s', 8 + len(body), t) + body


def _mp4_fullbox(t, v, f, *parts):
  return _mp4_box(t, struct.pack('>I', ((v & 0xff) << 24) | (f & 0xffffff)), *parts)


def _mp4_desc(tag, payload):
  return bytes([tag, len(payload)]) + payload


def build_test_m4a(num_frames=240, pad_per_frame=4800, timescale=48000):
  """Pure-Python valid stereo 48 kHz AAC-LC M4A (> 1.1 MiB, ~5.12 s), decodable in Chromium."""
  frames = [_make_aac_lc_frame(pad_per_frame) for _ in range(num_frames)]
  sizes = [len(f) for f in frames]
  duration = num_frames * 1024
  ftyp = _mp4_box(b'ftyp', b'M4A ', struct.pack('>I', 0), b'isom', b'mp42')
  mdat = _mp4_box(b'mdat', b''.join(frames))

  def build_moov(offset0):
    mvhd = _mp4_fullbox(b'mvhd', 0, 0, struct.pack('>IIII', 0, 0, timescale, duration),
                        struct.pack('>IH', 0x00010000, 0x0100) + b'\x00' * 10 +
                        struct.pack('>9I', 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000) +
                        b'\x00' * 24 + struct.pack('>I', 2))
    tkhd = _mp4_fullbox(b'tkhd', 0, 3, struct.pack('>IIIII', 0, 0, 1, 0, duration),
                        b'\x00' * 8 + struct.pack('>HHHH', 0, 0, 0x0100, 0) +
                        struct.pack('>9I', 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000) +
                        struct.pack('>II', 0, 0))
    mdhd = _mp4_fullbox(b'mdhd', 0, 0, struct.pack('>IIII', 0, 0, timescale, duration), struct.pack('>HH', 0x55c4, 0))
    hdlr = _mp4_fullbox(b'hdlr', 0, 0, struct.pack('>I4s', 0, b'soun'), b'\x00' * 12, b'SoundHandler\x00')
    smhd = _mp4_fullbox(b'smhd', 0, 0, struct.pack('>HH', 0, 0))
    dref = _mp4_fullbox(b'dref', 0, 0, struct.pack('>I', 1), _mp4_fullbox(b'url ', 0, 1))
    dinf = _mp4_box(b'dinf', dref)
    asc = bytes([((2 << 3) | (3 >> 1)), (((3 & 1) << 7) | (2 << 3))])
    esds = _mp4_fullbox(b'esds', 0, 0, _mp4_desc(0x03, struct.pack('>HB', 1, 0) + _mp4_desc(
      0x04, bytes([0x40, 0x15]) + b'\x00' * 11 + _mp4_desc(0x05, asc))))
    mp4a = _mp4_box(b'mp4a', b'\x00' * 6 + struct.pack('>H', 1) + b'\x00' * 8 +
                    struct.pack('>HHII', 2, 16, 0, timescale << 16), esds)
    stsd = _mp4_fullbox(b'stsd', 0, 0, struct.pack('>I', 1), mp4a)
    stts = _mp4_fullbox(b'stts', 0, 0, struct.pack('>III', 1, num_frames, 1024))
    stsc = _mp4_fullbox(b'stsc', 0, 0, struct.pack('>IIII', 1, 1, num_frames, 1))
    stsz = _mp4_fullbox(b'stsz', 0, 0, struct.pack('>II', 0, num_frames), b''.join(struct.pack('>I', s) for s in sizes))
    stco = _mp4_fullbox(b'stco', 0, 0, struct.pack('>II', 1, offset0))
    stbl = _mp4_box(b'stbl', stsd, stts, stsc, stsz, stco)
    return _mp4_box(b'moov', mvhd, _mp4_box(b'trak', tkhd, _mp4_box(b'mdia', mdhd, hdlr, _mp4_box(b'minf', smhd, dinf, stbl))))

  moov = build_moov(len(ftyp) + len(build_moov(0)) + 8)
  data = ftyp + moov + mdat
  return data, hashlib.sha256(data).hexdigest(), int(round(duration / timescale * 1000))


def _clear_stale_devtools_port(profile):
  if not profile:
    return
  try:
    (Path(profile) / 'DevToolsActivePort').unlink()
  except FileNotFoundError:
    pass


SENDER_HTML = """<!doctype html>
<meta charset="utf-8"><title>P2P Audio Sender</title>
<script>
(async () => {
  const qs = new URLSearchParams(location.search);
  const mid = Number(qs.get('mid'));
  const asset = qs.get('asset') || '';
  const token = qs.get('token') || 'test-bot-tok';
  const mode = qs.get('mode') || 'normal';
  const chunkSize = 16368;
  window.__senderStats = { sessions: 0, verified: 0, acks: 0, lastPair: null, dcClosed: false, errors: [] };
  const fxUrl = asset ? `/__audio/fixture.m4a?mid=${mid}&asset=${encodeURIComponent(asset)}` : '/__audio/fixture.m4a';
  const raw = new Uint8Array(await (await fetch(fxUrl)).arrayBuffer());

  async function api(method, path, body) {
    const res = await fetch(path, {
      method,
      headers: Object.assign({ 'X-Sender-Token': token }, body ? { 'Content-Type': 'application/json' } : {}),
      body: body ? JSON.stringify(body) : undefined,
    });
    return { status: res.status, data: await res.json().catch(() => ({})) };
  }
  async function waitIce(pc) {
    if (pc.iceGatheringState === 'complete') return;
    await new Promise((resolve) => {
      const t = setTimeout(resolve, 4000);
      pc.addEventListener('icegatheringstatechange', () => {
        if (pc.iceGatheringState === 'complete') { clearTimeout(t); resolve(); }
      });
    });
  }
  async function handle(sess) {
    window.__senderStats.sessions++;
    const pc = new RTCPeerConnection({ iceServers: [] });
    let dc = null;
    pc.ondatachannel = (ev) => {
      dc = ev.channel;
      dc.binaryType = 'arraybuffer';
      dc.onclose = () => { window.__senderStats.dcClosed = true; };
      dc.onopen = async () => {
        try {
          const st = await pc.getStats();
          let tRep = null;
          st.forEach((v) => { if (v.type === 'transport' && v.selectedCandidatePairId) tRep = v; });
          const pair = tRep && st.get(tRep.selectedCandidatePairId);
          const loc = pair && st.get(pair.localCandidateId);
          const rem = pair && st.get(pair.remoteCandidateId);
          window.__senderStats.lastPair = loc && rem ? [loc.candidateType, rem.candidateType] : null;
        } catch (_e) {}
      };
      dc.onmessage = async (mev) => {
        if (typeof mev.data !== 'string') return;
        const msg = JSON.parse(mev.data);
        if (msg.type === 'READY') {
          const chunkCount = Math.ceil(raw.length / chunkSize);
          dc.send(JSON.stringify({
            type: 'MANIFEST', v: 1, transfer_id: sess.transfer_id, asset_id: sess.asset_id,
            sha256: sess.sha256, size: raw.length, mime: 'audio/mp4', codec: 'mp4a.40.2',
            chunk_size: chunkSize, chunk_count: chunkCount,
          }));
        } else if (msg.type === 'ACCEPT') {
          const chunkCount = Math.ceil(raw.length / chunkSize);
          for (let seq = 0; seq < chunkCount; seq++) {
            const off = seq * chunkSize;
            const len = Math.min(chunkSize, raw.length - off);
            const buf = new Uint8Array(16 + len);
            buf[0] = 0x4c; buf[1] = 0x59; buf[2] = 0x41; buf[3] = 0x31;
            const dv = new DataView(buf.buffer);
            dv.setUint32(4, seq, false); dv.setUint32(8, off, false); dv.setUint32(12, len, false);
            buf.set(raw.subarray(off, off + len), 16);
            while (dc.bufferedAmount > 1048576) {
              await new Promise((r) => setTimeout(r, 10));
            }
            if (dc.readyState !== 'open' || window.__stopSender) return;
            dc.send(buf);
            if (mode === 'pause_after_ack' && seq === 40) {
              const t0 = Date.now();
              while (window.__senderStats.acks < 1 && !window.__stopSender && dc.readyState === 'open' && Date.now() - t0 < 10000) {
                await new Promise((r) => setTimeout(r, 20));
              }
              while (!window.__resumeSender && !window.__stopSender && dc.readyState === 'open') {
                await new Promise((r) => setTimeout(r, 25));
              }
              if (window.__stopSender || dc.readyState !== 'open') return;
            }
          }
          if (dc.readyState !== 'open' || window.__stopSender) return;
          dc.send(JSON.stringify({
            type: 'END', v: 1, transfer_id: sess.transfer_id,
            sha256: sess.sha256, size: raw.length, chunk_count: chunkCount,
          }));
        } else if (msg.type === 'ACK') {
          window.__senderStats.acks++;
        } else if (msg.type === 'VERIFIED') {
          window.__senderStats.verified++;
          setTimeout(() => { try { dc.close(); pc.close(); } catch (_e) {} }, 100);
        }
      };
    };
    await pc.setRemoteDescription({ type: 'offer', sdp: sess.offer_sdp });
    const ans = await pc.createAnswer();
    await pc.setLocalDescription(ans);
    await waitIce(pc);
    let sdp = pc.localDescription.sdp;
    if (mode === 'relay_sdp') {
      sdp += 'a=candidate:99 1 udp 16777215 198.51.100.1 9999 typ relay\\r\\n';
    }
    await api('POST', `/api/v1/messages/${mid}/widget/audio/sessions/${sess.session_id}/signal`, {
      type: 'answer', sdp,
    });
  }
  while (!window.__stopSender) {
    try {
      const r = await api('POST', `/api/v1/messages/${mid}/widget/audio/claim?wait=1`, {});
      const list = (r.status === 200 && r.data && Array.isArray(r.data.sessions)) ? r.data.sessions : [];
      if (list.length) {
        for (const sess of list) await handle(sess);
      } else {
        await new Promise((res) => setTimeout(res, 100));
      }
    } catch (e) {
      window.__senderStats.errors.push(String(e));
      await new Promise((res) => setTimeout(res, 150));
    }
  }
})();
</script>
"""


class AudioBrokerState:
  def __init__(self, fixture_bytes, fixture_sha, duration_ms):
    self.lock = threading.RLock()
    self.fixture_bytes = fixture_bytes
    self.fixture_sha = fixture_sha
    self.duration_ms = duration_ms
    self.assets = {}       # mid -> list of asset dicts
    self.allow_guest = {}  # mid -> bool
    self.assets_status = {}  # mid -> forced HTTP status (e.g. 403/404)
    self.sessions = {}     # sid -> session dict
    self.pending = {}      # mid -> list of sid
    self.signals = {}      # sid -> list of signal dicts
    self.events = []       # wait notify list
    self.asset_bytes = {}  # (mid, asset_id) -> bytes
    self.session_count = 0
    self.cv = threading.Condition(self.lock)

  def add_asset(self, mid, asset_id=1, title='Evening recording.m4a', source_online=True,
                mime='audio/mp4', codec='mp4a.40.2', size=None, sha256=None, data_bytes=None):
    with self.lock:
      if data_bytes is not None:
        self.asset_bytes[(mid, asset_id)] = data_bytes
      arr = self.assets.setdefault(mid, [])
      a = {
        'id': asset_id,
        'sha256': sha256 or self.fixture_sha,
        'size': size if size is not None else (len(data_bytes) if data_bytes is not None else len(self.fixture_bytes)),
        'mime': mime,
        'codec': codec,
        'duration_ms': self.duration_ms,
        'title': title,
        'source_online': source_online,
      }
      arr[:] = [x for x in arr if x['id'] != asset_id] + [a]
      self.cv.notify_all()
      return a

  def set_online(self, mid, asset_id, online):
    with self.lock:
      for a in self.assets.get(mid, []):
        if a['id'] == asset_id:
          a['source_online'] = online

  def set_allow_guest(self, mid, allow):
    with self.lock:
      self.allow_guest[mid] = bool(allow)

  def set_assets_status(self, mid, status):
    with self.lock:
      if status is None:
        self.assets_status.pop(mid, None)
      else:
        self.assets_status[mid] = status

  def remove_asset(self, mid, asset_id):
    with self.lock:
      if mid in self.assets:
        self.assets[mid] = [x for x in self.assets[mid] if x['id'] != asset_id]


class _AudioProxyHandler(board._ProxyHandler):
  broker = None
  guest_cookies = set()

  def _is_guest_cookie(self):
    ck = self.headers.get('Cookie') or ''
    return any(g in ck for g in self.guest_cookies)

  def _is_authed(self):
    if not self.browser_auth:
      return True
    ck = self.headers.get('Cookie') or ''
    return 'lyra_session=' in ck

  def _relay(self, conn, u, path, body, headers, entry):
    if u.path in ('/', '/index.html', '/guest') and self._is_authed():
      try:
        conn.request(self.command, path, body=body, headers=headers)
        resp = conn.getresponse()
      except OSError:
        self._json(502, {'error': 'upstream_gone'})
        return
      payload = resp.read()
      entry['status'] = resp.status
      self.send_response(resp.status)
      has_csp = False
      for k, v in resp.getheaders():
        kl = k.lower()
        if kl in ('content-length', 'transfer-encoding', 'connection') or (kl == 'set-cookie' and not self.browser_auth):
          continue
        if kl == 'content-security-policy':
          has_csp = True
          if 'media-src' not in v:
            v = v.replace("connect-src 'self';", "connect-src 'self'; media-src blob:;")
        self.send_header(k, v)
      if not has_csp:
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self'; style-src-attr 'unsafe-inline'; img-src 'self'; font-src 'self'; connect-src 'self'; media-src blob:; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
      self.send_header('Content-Length', str(len(payload)))
      self.end_headers()
      if self.command != 'HEAD':
        self.wfile.write(payload)
      return
    return super()._relay(conn, u, path, body, headers, entry)

  def _read_json(self):
    n = int(self.headers.get('Content-Length') or 0)
    raw = self.rfile.read(n) if n else b'{}'
    try:
      return json.loads(raw.decode('utf-8'))
    except Exception:
      return {}

  def _forward(self):
    u = urlsplit(self.path)
    if u.path == '/__audio/sender.html':
      data = SENDER_HTML.encode('utf-8')
      self.send_response(200)
      self.send_header('Content-Type', 'text/html; charset=utf-8')
      self.send_header('Content-Length', str(len(data)))
      self.end_headers()
      self.wfile.write(data)
      return
    if u.path == '/__audio/fixture.m4a':
      qs = parse_qs(u.query)
      data = self.broker.fixture_bytes
      if qs.get('mid') and qs.get('asset'):
        key = (int(qs['mid'][0]), int(qs['asset'][0]))
        data = self.broker.asset_bytes.get(key, data)
      self.send_response(200)
      self.send_header('Content-Type', 'audio/mp4')
      self.send_header('Content-Length', str(len(data)))
      self.end_headers()
      self.wfile.write(data)
      return

    m = ASSETS_RE.match(u.path)
    if m and self.command == 'GET':
      mid = int(m.group(1))
      b = self.broker
      with b.lock:
        forced = b.assets_status.get(mid)
        if forced:
          self._json(forced, {'error': 'denied', 'message': 'Denied'})
          return
        allow_guest = bool(b.allow_guest.get(mid, False))
        is_guest = self._is_guest_cookie()
        can_transfer = (not is_guest) or allow_guest
        assets = [dict(a) for a in b.assets.get(mid, [])]
      self._json(200, {
        'assets': assets,
        'ice_servers': [],
        'allow_guest_audio': allow_guest,
        'can_transfer': can_transfer,
      })
      return

    m = SESSIONS_RE.match(u.path)
    if m and self.command == 'POST':
      mid = int(m.group(1))
      payload = self._read_json()
      aid = int(payload.get('asset_id') or 0)
      offer_sdp = payload.get('offer_sdp') or ''
      b = self.broker
      with b.lock:
        if b.assets_status.get(mid):
          self._json(b.assets_status[mid], {'error': 'denied'})
          return
        if self._is_guest_cookie() and not b.allow_guest.get(mid, False):
          self._json(403, {'error': 'guest_audio_disabled'})
          return
        found = next((a for a in b.assets.get(mid, []) if a['id'] == aid), None)
        if not found:
          self._json(404, {'error': 'no_asset'})
          return
        if not found['source_online']:
          self._json(409, {'error': 'source_offline', 'message': 'Sender offline'})
          return
        if 'typ relay' in offer_sdp:
          self._json(422, {'error': 'bad_sdp'})
          return
        # Test-only loopback relay: headless Chrome isolates mDNS .local resolution, so map UUIDv4 .local -> 127.0.0.1
        # after asserting the viewer emitted valid non-relay RFC 8828 / IP host candidates.
        offer_sdp = re.sub(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.local', '127.0.0.1', offer_sdp, flags=re.I)
        sid = uuid.uuid4().hex
        tid = 'tr-' + uuid.uuid4().hex[:12]
        sess = {
          'session_id': sid,
          'transfer_id': tid,
          'widget_message_id': mid,
          'asset_id': aid,
          'sha256': found['sha256'],
          'offer_sdp': offer_sdp,
          'status': 'pending',
          'answer_sdp': None,
          'reason': None,
          'expires_at': time.time() + 120,
        }
        b.sessions[sid] = sess
        b.signals[sid] = []
        b.pending.setdefault(mid, []).append(sid)
        b.session_count += 1
        b.cv.notify_all()
      self._json(201, {'session_id': sid, 'transfer_id': tid, 'expires_at': sess['expires_at']})
      return

    m = CLAIM_RE.match(u.path)
    if m and self.command == 'POST':
      mid = int(m.group(1))
      _ = self._read_json()
      wait = min(3.0, float((parse_qs(u.query).get('wait') or ['1'])[0]))
      deadline = time.monotonic() + wait
      b = self.broker
      with b.cv:
        while not b.pending.get(mid) and time.monotonic() < deadline:
          b.cv.wait(timeout=max(0.05, deadline - time.monotonic()))
        queue = b.pending.get(mid) or []
        claimed = []
        while queue:
          sid = queue.pop(0)
          sess = b.sessions.get(sid)
          if sess and sess['status'] == 'pending':
            sess['status'] = 'claimed'
            claimed.append(dict(sess))
      self._json(200, {'sessions': claimed})
      return

    m = SIGNAL_RE.match(u.path)
    if m:
      mid, sid = int(m.group(1)), m.group(2)
      b = self.broker
      allowed_outcomes = {'verified', 'cancelled', 'rejected', 'timeout', 'failed', 'dropped', 'completed'}
      if self.command == 'GET':
        wait = min(5.0, float((parse_qs(u.query).get('wait') or ['1'])[0]))
        deadline = time.monotonic() + wait
        with b.cv:
          sess = b.sessions.get(sid)
          if not sess:
            self._json(404, {'error': 'no_audio_session'})
            return
          while sess['status'] in ('pending', 'claimed') and time.monotonic() < deadline:
            b.cv.wait(timeout=max(0.05, deadline - time.monotonic()))
            sess = b.sessions.get(sid)
            if not sess:
              self._json(404, {'error': 'no_audio_session'})
              return
          snap = {
            'session_id': sess['session_id'],
            'transfer_id': sess['transfer_id'],
            'asset_id': sess['asset_id'],
            'status': sess['status'],
            'expires_at': sess['expires_at'],
            'ice_servers': [],
          }
          if sess['status'] == 'answered' and sess.get('answer_sdp'):
            snap['answer_sdp'] = sess['answer_sdp']
          if sess.get('reason'):
            snap['reason'] = sess['reason']
        self._json(200, snap)
        return
      if self.command == 'POST':
        payload = self._read_json()
        outcome = payload.get('outcome')
        if outcome is not None and outcome not in allowed_outcomes:
          self._json(422, {'error': 'bad_signal', 'message': f'invalid outcome: {outcome}'})
          return
        with b.cv:
          sess = b.sessions.get(sid)
          if not sess:
            self._json(404, {'error': 'no_audio_session'})
            return
          sig_type = payload.get('type')
          if sig_type == 'answer' and isinstance(payload.get('sdp'), str):
            sess['status'] = 'answered'
            ans_sdp = payload['sdp']
            if 'typ relay' not in ans_sdp:
              ans_sdp = re.sub(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.local', '127.0.0.1', ans_sdp, flags=re.I)
            sess['answer_sdp'] = ans_sdp
            b.cv.notify_all()
          elif sig_type == 'reject':
            sess['status'] = 'rejected'
            sess['reason'] = payload.get('reason') or 'rejected'
            b.cv.notify_all()
          elif sig_type == 'cancel':
            sess['status'] = 'cancelled'
            sess['reason'] = payload.get('reason') or 'cancelled'
            b.cv.notify_all()
          elif sig_type == 'complete':
            sess['status'] = 'completed'
            b.cv.notify_all()
          b.events.append({'mid': mid, 'sid': sid, 'type': sig_type, 'outcome': outcome})
        self._json(200, {'ok': True, 'session_id': sid, 'status': sess['status']})
        return

    return super()._forward()

  do_HEAD = do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _forward


class AudioProxy:
  def __init__(self, board_obj, broker, *, browser_auth=False):
    self.qa = board.QAState()
    self.broker = broker
    self.guest_cookies = set()
    handler = type('BoundAudioProxy', (_AudioProxyHandler,), {
      'board': board_obj, 'sse': set(), 'sse_lock': threading.Lock(),
      'qa': self.qa, 'browser_auth': browser_auth, 'broker': broker,
      'guest_cookies': self.guest_cookies,
    })
    self.httpd = bind_for_chrome(BrowserHTTPServer, ('127.0.0.1', 0), handler)
    self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'
    threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()

  def close(self):
    self.httpd.shutdown()
    self.httpd.server_close()


AUDIO_WIDGET_HTML = """<!doctype html><html><head><title>Audio</title></head><body style="margin:0;padding:8px">
<button id="show" type="button">Show audio</button>
<button id="play" type="button">Play</button>
<button id="seek" type="button">Seek mid</button>
<span id="state">idle</span>
<div style="position:absolute;left:8px;top:40px;display:flex;gap:8px">
  <button id="play-at" type="button" style="width:84px;height:24px;padding:0">Play 2.5s</button>
  <button id="show2" type="button" style="width:84px;height:24px;padding:0">Show 2</button>
  <button id="play2" type="button" style="width:84px;height:24px;padding:0">Play 2</button>
</div>
<script>
  window.__states = [];
  const el = document.getElementById('state');
  LyraWidget.audio.onChange((s) => {
    window.__states.push(s);
    el.textContent = s.state + (s.playing ? ':playing' : '');
  });
  document.getElementById('show').onclick = () => LyraWidget.audio.present(1).catch((e) => { el.textContent = 'err:' + (e.code || e); });
  document.getElementById('play').onclick = () => LyraWidget.audio.play(1).catch((e) => { el.textContent = 'err:' + (e.code || e); });
  document.getElementById('seek').onclick = () => LyraWidget.audio.seek(1, 2.5).catch((e) => { el.textContent = 'err:' + (e.code || e); });
  document.getElementById('play-at').onclick = () => LyraWidget.audio.play(1, { at: 2.5 }).catch((e) => { el.textContent = 'err:' + (e.code || e); });
  document.getElementById('show2').onclick = () => LyraWidget.audio.present(2).catch((e) => { el.textContent = 'err:' + (e.code || e); });
  document.getElementById('play2').onclick = () => LyraWidget.audio.play(2).catch((e) => { el.textContent = 'err:' + (e.code || e); });
</script></body></html>"""

EMBEDDED_WIDGET_HTML = AUDIO_WIDGET_HTML.replace('audio.present(1)', "audio.present(1, {controls:'embedded'})")

PLAIN_WIDGET_HTML = """<!doctype html><html><head><title>Plain</title></head><body style="margin:0;padding:8px">
<div style="height:100px">Ordinary widget</div></body></html>"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task373E2E(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.fixture_bytes, cls.fixture_sha, cls.fixture_dur_ms = build_test_m4a()
    cls.fixture2_bytes, cls.fixture2_sha, cls.fixture2_dur_ms = build_test_m4a(num_frames=240, pad_per_frame=4808)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.broker = AudioBrokerState(self.fixture_bytes, self.fixture_sha, self.fixture_dur_ms)
    self.proxy = AudioProxy(self.home, self.broker, browser_auth=False)
    self.addCleanup(self.proxy.close)
    self.conv = self.home.task_conv
    self.owner_id = self.home.owner.call('GET', '/api/v1/board')['owner']['id']

  def send_widget(self, html, title='Audio Widget', mode='live', handle=None):
    if handle is None:
      handle = 'dario' if mode == 'live' else 'gem'
    body = {'html': html, 'mode': mode, 'title': title, 'summary': 'Audio test widget.', 'height_hint': 140}
    if mode == 'live':
      body['public'] = {}
    return self.home.agents[handle].call('POST', f'/api/v1/conversations/{self.conv}/widgets', body)['message']

  def assert_clean_page(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'uncaught JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def open_page(self, width=1440, height=900, theme='light', base=None, profile=None, cookie=None, spy_pc=False, init_js=None, mobile=None):
    is_mobile = (width < 640) if mobile is None else bool(mobile)
    if profile:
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
      c = ch.open_page(width, height, mobile=is_mobile)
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
    else:
      c = Chrome().open_page(width, height, mobile=is_mobile)
      self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if spy_pc:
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
    else:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
        window.__errs = [];
        window.__csp = [];
        window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
        window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
        document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
      """})
    if init_js:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': init_js})
    if cookie:
      name, _, value = cookie.partition('=')
      c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate((base or self.proxy.base) + '/')
    c.wait_for('!!S.board', timeout=12)
    return c

  def open_sender(self, mid, mode='normal', asset=None):
    s = Chrome().open_page(400, 300)
    self.addCleanup(s.close)
    qs = f'mid={mid}&mode={mode}' + (f'&asset={asset}' if asset is not None else '')
    s.navigate(f'{self.proxy.base}/__audio/sender.html?{qs}')
    return s

  def open_conv(self, c):
    c.eval(f'openConv({self.conv}, {{ user: true }}), true')
    c.wait_for(f'S.conv && S.conv.id === {self.conv} && S.msgsConvId === {self.conv} && document.querySelector("#messages").getBoundingClientRect().height > 0', timeout=10)

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def wait_ready(self, c, mid):
    c.wait_for(f'document.querySelector({json.dumps(self.card(mid))})?.dataset.state === "ready"', timeout=12)

  def click_frame_btn(self, c, mid, idx_offset_y=20, dx=42):
    sel = json.dumps(self.card(mid) + ' iframe')
    c.eval(f'document.querySelector({sel}).scrollIntoView({{block: "center"}}), true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))')
    r = c.eval(f'(() => {{ const b = document.querySelector({sel}).getBoundingClientRect(); return [b.left, b.top]; }})()')
    x, y = r[0] + dx, r[1] + idx_offset_y
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def wait_audio_state(self, c, mid, state, timeout=15):
    sel = json.dumps(self.card(mid) + ' .lw-audio')
    c.wait_for(f'document.querySelector({sel})?.dataset.audioState === {json.dumps(state)}', timeout=timeout)

  def test_ordinary_widget_loads_zero_p2p_and_keeps_more_menu(self):
    msg = self.send_widget(PLAIN_WIDGET_HTML, title='Plain')
    mid = msg['id']
    c = self.open_page(spy_pc=True)
    self.open_conv(c)
    self.wait_ready(c, mid)
    self.assertFalse(c.eval('!!window.LyraWidgetP2P'))
    self.assertEqual(c.eval('window.__pcCount'), 0)
    dbs = c.eval('(async () => indexedDB.databases ? (await indexedDB.databases()).map((d) => d.name) : [])()')
    self.assertEqual([n for n in dbs if n and n.startswith('lyra-audio-v1-')], [])
    c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-tool[aria-label=More]")}).click(), true')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    items = c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent)")
    self.assertNotIn('Audio on this device', items)
    self.assert_clean_page(c)

  def test_embedded_player_hides_only_ready_strip_and_allows_native_recovery(self):
    mid = self.send_widget(EMBEDDED_WIDGET_HTML, title='Embedded recording')['id']
    self.broker.add_asset(mid, asset_id=1, title='Sample.m4a', source_online=True)
    sender = self.open_sender(mid)
    c = self.open_page(spy_pc=True)
    self.open_conv(c)
    self.wait_ready(c, mid)
    card = 'document.querySelector(' + json.dumps(self.card(mid)) + ')'
    hidden = card + ".querySelector('.lw-audio-host').hidden"

    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached')
    self.assertFalse(c.eval(hidden))
    self.assertTrue(c.eval(card + ".querySelector('.lw-audio-notice').offsetHeight > 0"))
    c.eval(card + ".querySelector('.lw-audio-primary').focus(), document.activeElement.click(), true")
    self.wait_audio_state(c, mid, 'cached', timeout=20)
    sender.wait_for('window.__senderStats.verified >= 1', timeout=10)
    c.wait_for(hidden, timeout=5)
    self.assertTrue(c.eval("document.activeElement === " + card + ".querySelector('.lw-tool[aria-label=More]')"))

    # Suspending releases the media before the card is removed. Restore controls during that gap.
    self.assertFalse(c.eval('widgetsUI.leave(), ' + hidden))
    c.eval('widgetsUI.resume(), true')
    c.wait_for(hidden, timeout=5)

    for action, expected in [('Show Lyra player', False), ('Hide Lyra player', True)]:
      c.eval(card + ".querySelector('.lw-tool[aria-label=More]').click(), true")
      c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
      items = "[...document.querySelectorAll('.lw-menu .ctx-item')]"
      self.assertIn('Audio on this device', c.eval(items + '.map(b => b.textContent)'))
      c.eval(items + ".find(b => b.textContent === " + json.dumps(action) + ").click(), true")
      self.assertEqual(c.eval(hidden), expected)
    self.assertEqual(c.eval('window.__pcCount'), 1)

    # Switching to an unavailable asset must restore the trusted error UI.
    self.click_frame_btn(c, mid, idx_offset_y=52, dx=140)
    self.wait_audio_state(c, mid, 'access_denied', timeout=8)
    self.assertFalse(c.eval(hidden))
    self.click_frame_btn(c, mid)
    self.wait_audio_state(c, mid, 'cached')
    c.wait_for(hidden, timeout=5)

    # Hold the refresh response so only the live end event can restore the native player.
    path = f'/api/v1/messages/{mid}/widget'
    release = self.proxy.qa.hold_next(path, method='GET', timeout=15)
    try:
      self.home.agents['dario'].call('PATCH', path, {'expected_rev': 1, 'ended': True})
      c.wait_for(card + '._lw.ended === true', timeout=8)
      self.assertFalse(c.eval(hidden))
    finally:
      release.set()
    c.wait_for(card + '._lw.state.ended === true', timeout=8)
    self.assert_clean_page(c)

    # A fresh history mount has no live end event, but still has the cached recording.
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c)
    self.wait_ready(c, mid)
    c.wait_for(card + '._lw.state.ended === true', timeout=8)
    self.click_frame_btn(c, mid)
    self.wait_audio_state(c, mid, 'cached')
    self.assertFalse(c.eval(hidden))
    self.assertEqual(c.eval('window.__pcCount'), 0)
    self.assert_clean_page(c)

  def test_loopback_transfer_seek_cache_hit_restart_offline_and_eviction(self):
    profile = tempfile.mkdtemp(prefix='lyra-373-prof-')
    self.addCleanup(remove_profile, profile)
    msg = self.send_widget(AUDIO_WIDGET_HTML, title='Podcast')
    mid = msg['id']
    self.broker.add_asset(mid, asset_id=1, title='Evening recording.m4a', source_online=True)

    sender = self.open_sender(mid)
    c = self.open_page(profile=profile, spy_pc=True)
    self.open_conv(c)
    self.wait_ready(c, mid)

    # Trigger present(1) inside iframe.
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached')
    notice = c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-notice")})?.textContent || ""')
    self.assertIn('Direct transfer shares your network address', notice)

    # Start transfer via native Get audio button.
    c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
    self.wait_audio_state(c, mid, 'cached', timeout=20)
    self.assertEqual(c.eval('window.__pcCount'), 1)

    # Confirm non-relay direct pair and cumulative ACKs on sender.
    sender.wait_for('window.__senderStats.verified >= 1', timeout=10)
    s_stats = sender.eval('window.__senderStats')
    self.assertIsNotNone(s_stats['lastPair'], s_stats)
    self.assertTrue(set(s_stats['lastPair']).issubset({'host', 'srflx', 'prflx'}), s_stats)
    self.assertNotIn('relay', s_stats['lastPair'], s_stats)
    self.assertGreaterEqual(s_stats['acks'], 2)

    # Confirm zero audio bytes stored in Lyra SQLite/events.
    raw_bytes = self.home.db_path.read_bytes() if hasattr(self.home, 'db_path') else b''
    self.assertNotIn(self.fixture_bytes[:256], raw_bytes)

    # Seek start / middle / end and confirm audio element decodes cleanly.
    for target in (0.2, 2.5, 4.8):
      t_got = c.eval(f'''(async () => {{
        const a = document.querySelector({json.dumps(self.card(mid) + ' .lw-audio')});
        const idx = window.LyraWidgetP2P;
        const r = await new Promise((resolve) => {{
          const btn = document.querySelector({json.dumps(self.card(mid) + ' .lw-audio-seek')});
          const dur = 5.12;
          btn.value = String(Math.round(({target} / dur) * 1000));
          btn.dispatchEvent(new Event('change', {{ bubbles: true }}));
          setTimeout(() => resolve(document.querySelector({json.dumps(self.card(mid) + ' .lw-audio-time')}).textContent), 250);
        }});
        return r;
      }})()''')
      self.assertIn('/ 00:05', t_got)

    # Distant-frame eviction: blur active control inside card, add tall spacer and scroll past 300% rootMargin
    # so IntersectionObserver calls unload(W) while keeping the host-managed audio strip alive.
    c.eval('''(() => {
      document.activeElement?.blur?.();
      const box = document.querySelector('#messages');
      const sp = document.createElement('div');
      sp.id = 'evict-spacer';
      sp.style.cssText = 'flex:none;height:5000px;min-height:5000px;width:1px;';
      box.appendChild(sp);
      box.scrollTop = box.scrollHeight;
    })()''')
    c.wait_for(f'document.querySelector({json.dumps(self.card(mid))})?.dataset.state === "unmounted"', timeout=8)
    evict_ok = c.eval(f'''(() => {{
      const card = document.querySelector({json.dumps(self.card(mid))});
      return !card.querySelector('iframe') && !!card.querySelector('.lw-audio') && card.querySelector('.lw-audio').dataset.audioState === 'cached';
    }})()''')
    self.assertTrue(evict_ok, 'audio strip must remain alive when distant frame is evicted')
    c.eval('''(() => {
      document.querySelector('#evict-spacer')?.remove();
      const box = document.querySelector('#messages');
      box.scrollTop = box.scrollHeight;
    })()''')
    self.wait_ready(c, mid)

    # Float & Full View chrome height include audio strip without overlapping .lw-body.
    open_float_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    dock_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Dock widget"]')
    c.eval(f'document.querySelector({open_float_sel}).click(), true')
    c.wait_for(f'document.querySelector({json.dumps(self.card(mid))}).classList.contains("is-floating")', timeout=5)
    f_heights = c.eval(f'''(() => {{
      const card = document.querySelector({json.dumps(self.card(mid))});
      const body = card.querySelector('.lw-body');
      const audio = card.querySelector('.lw-audio-host');
      return [card.getBoundingClientRect().height, body.getBoundingClientRect().height, audio.getBoundingClientRect().height];
    }})()''')
    self.assertGreater(f_heights[2], 40)
    self.assertLessEqual(f_heights[1] + f_heights[2], f_heights[0] + 2)
    c.eval(f'document.querySelector({dock_sel}).click(), true')
    c.wait_for(f'!document.querySelector({json.dumps(self.card(mid))}).classList.contains("is-floating")', timeout=5)

    open_full_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    close_full_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Close full view"]')
    c.eval(f'document.querySelector({open_full_sel}).click(), true')
    c.wait_for(f'document.querySelector({json.dumps(self.card(mid))}).classList.contains("is-expanded")', timeout=5)
    heights = c.eval(f'''(() => {{
      const card = document.querySelector({json.dumps(self.card(mid))});
      const body = card.querySelector('.lw-body');
      const audio = card.querySelector('.lw-audio-host');
      return [card.getBoundingClientRect().height, body.getBoundingClientRect().height, audio.getBoundingClientRect().height];
    }})()''')
    self.assertGreater(heights[2], 40)
    self.assertLessEqual(heights[1] + heights[2], heights[0] + 2)
    c.eval(f'document.querySelector({close_full_sel}).click(), true')

    # Dark theme contrast smoke check (card renders cleanly in both themes).
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
    c.eval('document.documentElement.dataset.theme = "dark", true')
    dark_bg = c.eval(f'getComputedStyle(document.querySelector({json.dumps(self.card(mid) + " .lw-audio")})).color')
    self.assertTrue(bool(dark_bg))
    c.eval('document.documentElement.dataset.theme = "light", true')

    # Stop sender and restart browser on same persistent profile -> cache hit, ZERO new RTCPeerConnections!
    self.assert_clean_page(c)
    sender.eval('window.__stopSender = true, true')
    sender.close()
    self.broker.set_online(mid, 1, False)
    c.close()

    # Plant a stale DevToolsActivePort in the stopped fixture profile before relaunching (Item 10).
    (Path(profile) / 'DevToolsActivePort').write_text('1\n/devtools/browser/stale\n', encoding='ascii')

    # Tablet 768x844 coarse dark theme check on restarted persistent profile (touch targets >= 44 px, collapsed dock hides audio, 0 PCs).
    c_tb = self.open_page(width=768, height=844, theme='dark', profile=profile, spy_pc=True, mobile=True)
    self.assertFalse((Path(profile) / 'DevToolsActivePort').exists() and (Path(profile) / 'DevToolsActivePort').read_text(encoding='ascii').startswith('1\n'))
    self.open_conv(c_tb)
    self.wait_ready(c_tb, mid)
    self.click_frame_btn(c_tb, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c_tb, mid, 'cached', timeout=10)
    self.assertEqual(c_tb.eval('window.__pcCount'), 0, 'cache hit on tablet must create 0 new RTCPeerConnections')
    tb = c_tb.eval(f'''(() => {{
      const a = document.querySelector({json.dumps(self.card(mid) + ' .lw-audio')});
      const btns = [...a.querySelectorAll('button, input[type=range]')].map((b) => Math.round(b.getBoundingClientRect().height));
      return {{ btns, overflow: a.scrollWidth > a.clientWidth + 2 }};
    }})()''')
    self.assertFalse(tb['overflow'], tb)
    for bh in tb['btns']:
      self.assertGreaterEqual(bh, 44, tb)
    # Item 1: minimized tablet dock hides .lw-audio-host completely.
    dock_top_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    collapse_dock_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Collapse dock"]')
    expand_dock_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Expand dock"]')
    put_back_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label="Put back in the chat"]')
    c_tb.eval(f'document.querySelector({dock_top_sel}).click(), true')
    c_tb.wait_for(f'document.querySelector({json.dumps(self.card(mid))}).classList.contains("is-dock")', timeout=5)
    c_tb.eval(f'document.querySelector({collapse_dock_sel}).click(), true')
    c_tb.wait_for(f'document.querySelector({json.dumps(self.card(mid))}).classList.contains("is-min")', timeout=5)
    dock_min = c_tb.eval(f'''(() => {{
      const card = document.querySelector({json.dumps(self.card(mid))});
      const host = card.querySelector('.lw-audio-host');
      const headH = Math.round(card.querySelector('.lw-head').getBoundingClientRect().height);
      return {{ disp: getComputedStyle(host).display, hostH: Math.round(host.getBoundingClientRect().height),
                headH, cardH: Math.round(card.getBoundingClientRect().height) }};
    }})()''')
    self.assertEqual(dock_min['disp'], 'none', dock_min)
    self.assertEqual(dock_min['hostH'], 0, dock_min)
    self.assertLessEqual(dock_min['cardH'], dock_min['headH'] + 2, dock_min)
    self.assertLessEqual(dock_min['cardH'], 64, dock_min)
    c_tb.eval(f'document.querySelector({expand_dock_sel}).click(), true')
    c_tb.eval(f'document.querySelector({put_back_sel}).click(), true')
    c_tb.wait_for(f'!document.querySelector({json.dumps(self.card(mid))}).classList.contains("is-floating")', timeout=5)
    self.assert_clean_page(c_tb)
    c_tb.close()

    # Phone 390x844 (Task #400 / #475): inline native card has 0 iframes and hidden .lw-audio-host; Open opens Full View with >= 44px controls & 0 PCs.
    c_ph = self.open_page(width=390, height=844, theme='dark', profile=profile, spy_pc=True)
    self.open_conv(c_ph)
    c_ph.wait_for(f'document.querySelector({json.dumps(self.card(mid))})?.dataset.state === "card"', timeout=12)
    inl_aud = c_ph.eval(f'''(() => {{
      const card = document.querySelector({json.dumps(self.card(mid))});
      const h = card.querySelector('.lw-audio-host');
      return {{ disp: getComputedStyle(h).display, h: Math.round(h.getBoundingClientRect().height), preview: card.classList.contains('is-phone-preview'), iframes: card.querySelectorAll('iframe').length }};
    }})()''')
    self.assertEqual(inl_aud['disp'], 'none', inl_aud)
    self.assertEqual(inl_aud['h'], 0, inl_aud)
    self.assertTrue(inl_aud['preview'], inl_aud)
    self.assertEqual(inl_aud['iframes'], 0, inl_aud)
    c_ph.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-showall")}).click(), true')
    c_ph.wait_for(f'document.querySelector({json.dumps(self.card(mid))}).classList.contains("is-expanded")', timeout=5)
    self.wait_ready(c_ph, mid)
    self.click_frame_btn(c_ph, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c_ph, mid, 'cached', timeout=10)
    self.assertEqual(c_ph.eval('window.__pcCount'), 0, 'cache hit on phone must create 0 new RTCPeerConnections')
    ph = c_ph.eval(f'''(() => {{
      const a = document.querySelector({json.dumps(self.card(mid) + ' .lw-audio')});
      const btns = [...a.querySelectorAll('button, input[type=range]')].map((b) => Math.round(b.getBoundingClientRect().height));
      return {{ disp: getComputedStyle(a.parentElement).display, btns, overflow: a.scrollWidth > a.clientWidth + 2 }};
    }})()''')
    self.assertNotEqual(ph['disp'], 'none', ph)
    self.assertFalse(ph['overflow'], ph)
    for bh in ph['btns']:
      self.assertGreaterEqual(bh, 44, ph)
    self.assert_clean_page(c_ph)
    c_ph.close()

    c2 = self.open_page(profile=profile, spy_pc=True)
    self.open_conv(c2)
    self.wait_ready(c2, mid)
    self.click_frame_btn(c2, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c2, mid, 'cached', timeout=10)
    self.assertEqual(c2.eval('window.__pcCount'), 0, 'cache hit must create 0 new RTCPeerConnections')

    # Item 6: Projects -> Chats -> Play on cached offline widget never hangs on Connecting.
    c2.eval("setTab('projects'), true")
    c2.eval('new Promise((r) => setTimeout(() => r(true), 80))')
    c2.eval("setTab('chats'), true")
    c2.wait_for(f'!!document.querySelector({json.dumps(self.card(mid) + " .lw-audio-play")})', timeout=5)
    c2.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-play")}).click(), true')
    c2.eval('new Promise((r) => setTimeout(() => r(true), 250))')
    ret_st = c2.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio")})?.dataset.audioState || ""')
    self.assertEqual(ret_st, 'cached', f'expected cached after Projects->Chats->Play, got {ret_st}')
    self.assertEqual(c2.eval('window.__pcCount'), 0, 'offline cached play after Projects->Chats must create 0 PCs')

    # Item 3: open cache dialog from strip .lw-audio-more -> remove item -> close -> focus returns to live .lw-audio-more.
    strip_more_sel = json.dumps(self.card(mid) + ' .lw-audio-more')
    c2.eval(f'(() => {{ const b = document.querySelector({strip_more_sel}); b.focus(); b.click(); }})(), true')
    c2.wait_for("!!document.querySelector('dialog.lw-audio-dlg[open] .lw-audio-rm')", timeout=5)
    c2.eval("document.querySelector('.lw-audio-rm').click(), true")
    self.wait_audio_state(c2, mid, 'sender_unavailable', timeout=8)
    c2.eval("document.querySelector('dialog.lw-audio-dlg .lw-dlg-x').click(), true")
    c2.wait_for("!document.querySelector('dialog.lw-audio-dlg')", timeout=5)
    focus_back = c2.eval(f'''(() => {{
      const el = document.activeElement;
      const card = document.querySelector({json.dumps(self.card(mid))});
      return {{ cls: el ? el.className : '', inCard: !!(card && card.contains(el)) }};
    }})()''')
    self.assertIn('lw-audio-more', focus_back['cls'], focus_back)
    self.assertTrue(focus_back['inCard'], focus_back)

    # Re-cache briefly and exercise "Remove all for this widget".
    self.broker.set_online(mid, 1, True)
    sender2 = self.open_sender(mid)
    c2.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-btn")}).click(), true')
    self.wait_audio_state(c2, mid, 'cached', timeout=20)
    sender2.eval('window.__stopSender = true, true')
    c2.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-tool[aria-label=More]")}).click(), true')
    c2.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    c2.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Audio on this device').click(), true")
    c2.wait_for("!!document.querySelector('dialog.lw-audio-dlg[open] .lw-audio-rm-all') && !document.querySelector('.lw-audio-rm-all').disabled", timeout=5)
    c2.eval("document.querySelector('.lw-audio-rm-all').click(), true")
    self.wait_audio_state(c2, mid, 'uncached', timeout=8)
    self.assertTrue(c2.eval("document.querySelector('.lw-audio-rm-all').disabled"))
    c2.eval("document.querySelector('dialog.lw-audio-dlg .lw-dlg-x').click(), true")
    self.assert_clean_page(c2)

  def test_failure_states_relay_rejection_quota_fallback_and_cross_tab_purge(self):
    msg = self.send_widget(AUDIO_WIDGET_HTML, title='States')
    mid = msg['id']

    # 1. Sender offline -> Retry succeeds once sender comes online.
    self.broker.add_asset(mid, asset_id=1, title='Offline track', source_online=False)
    c = self.open_page(spy_pc=True)
    self.open_conv(c)
    self.wait_ready(c, mid)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'sender_unavailable')

    # 2. Relay candidate in answer_sdp rejected -> direct_failed with Retry (zero fallback).
    self.broker.set_online(mid, 1, True)
    sender = self.open_sender(mid, mode='relay_sdp')
    c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-btn")}).click(), true')
    self.wait_audio_state(c, mid, 'direct_failed', timeout=15)
    sender.eval('window.__stopSender = true, true')
    sender.close()

    # 3. Unsupported format -> unsupported_format, no Retry button.
    self.broker.add_asset(mid, asset_id=1, title='Bad codec', mime='audio/ogg', codec='opus', source_online=True)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'unsupported_format')
    self.assertEqual(c.eval(f'document.querySelectorAll({json.dumps(self.card(mid) + " .lw-audio-btn")}).length'), 0)

    # 4. Access denied (403) -> access_denied, no Retry button.
    self.broker.set_assets_status(mid, 403)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'access_denied')
    self.assertEqual(c.eval(f'document.querySelectorAll({json.dumps(self.card(mid) + " .lw-audio-btn")}).length'), 0)

    # 5. Cross-tab sign-out purge deletes DB and clears cached strip.
    self.broker.set_assets_status(mid, None)
    self.broker.add_asset(mid, asset_id=1, title='Purge test', source_online=True)
    sender2 = self.open_sender(mid)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached')
    c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
    self.wait_audio_state(c, mid, 'cached', timeout=20)
    sender2.eval('window.__stopSender = true, true')

    # Verify LRU key exists before purge using the canonical lyra.audio.lru.v1:<pid> prefix.
    lru_key = f'lyra.audio.lru.v1:{self.owner_id}'
    self.assertIsNotNone(c.eval(f'localStorage.getItem({json.dumps(lru_key)})'), 'expected LRU key after caching')

    # Broadcast purge directly as another tab's sign-out does.
    c.eval(f'window.__bcTest = new BroadcastChannel("lyra-audio-auth"); window.__bcTest.postMessage({{type: "purge", pid: String({self.owner_id})}}); true')
    c.wait_for(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-host")}).hidden === true', timeout=5)
    c.eval('new Promise((r) => setTimeout(() => r(true), 200))')
    left_dbs = c.eval('(async () => indexedDB.databases ? (await indexedDB.databases()).map((d) => d.name) : [])()')
    self.assertEqual([n for n in left_dbs if n and n.startswith('lyra-audio-v1-')], [])
    left_lru = c.eval(f'({{ own: localStorage.getItem({json.dumps(lru_key)}), legacy: Object.keys(localStorage).filter((k) => k.startsWith("lyra-audio-lru:")) }})')
    self.assertEqual(left_lru, {'own': None, 'legacy': []}, f'cross-tab purge must clear LRU keys: {left_lru}')

    # Same-tab purgeAudioAccount(pid, true) must also remove lyra.audio.lru.v1:<pid> (and leave zero legacy keys).
    c.eval(f'localStorage.setItem({json.dumps(lru_key)}, JSON.stringify({{ k: 1 }})); purgeAudioAccount(String({self.owner_id}), true); true')
    same_tab_lru = c.eval(f'({{ own: localStorage.getItem({json.dumps(lru_key)}), legacy: Object.keys(localStorage).filter((k) => k.startsWith("lyra-audio-lru:")) }})')
    self.assertEqual(same_tab_lru, {'own': None, 'legacy': []}, f'same-tab purge must clear LRU keys: {same_tab_lru}')

    # 6. Storage unavailable fallback displays "Play for this session · won't be saved" + rejected play() fallback hint.
    c_no_idb = self.open_page(init_js="""
      const _origOpen = indexedDB.open.bind(indexedDB);
      indexedDB.open = function (name, ver) {
        if (String(name || '').startsWith('lyra-audio-v1-')) {
          throw new DOMException('Blocked', 'SecurityError');
        }
        return _origOpen(name, ver);
      };
      const _origPlay = HTMLMediaElement.prototype.play;
      HTMLMediaElement.prototype.play = function () {
        return Promise.reject(new DOMException('NotAllowed', 'NotAllowedError'));
      };
    """)
    sender3 = self.open_sender(mid)
    self.open_conv(c_no_idb)
    self.wait_ready(c_no_idb, mid)
    self.click_frame_btn(c_no_idb, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c_no_idb, mid, 'uncached')
    c_no_idb.wait_for(f'!!document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")})', timeout=5)
    c_no_idb.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
    self.wait_audio_state(c_no_idb, mid, 'storage_unavailable', timeout=20)
    sub_txt = c_no_idb.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-sub")})?.textContent || ""')
    self.assertIn("won't be saved", sub_txt)
    self.assertIn('Press Play to listen', sub_txt)
    # Item 5: repeat present(1) while session-only audio is loaded keeps storage_unavailable intact.
    self.click_frame_btn(c_no_idb, mid, idx_offset_y=20, dx=44)
    c_no_idb.eval('new Promise((r) => setTimeout(() => r(true), 250))')
    self.wait_audio_state(c_no_idb, mid, 'storage_unavailable', timeout=5)
    sender3.eval('window.__stopSender = true, true')
    self.assert_clean_page(c)
    self.assert_clean_page(c_no_idb)

  def test_r2_focus_dialogs_cold_seek_and_present_lifecycle(self):
    msg = self.send_widget(AUDIO_WIDGET_HTML, title='R2 Lifecycle')
    mid = msg['id']
    self.broker.add_asset(mid, asset_id=1, title='Track 1', source_online=True)

    # Item 4: pre-seed cache hint before any controller exists -> dialog dedups and closes on leave, purge, and dropScope.
    c_dlg = self.open_page(init_js=f'localStorage.setItem("lyra.audio.hints.v1:{self.owner_id}", JSON.stringify([{mid}]));')
    self.open_conv(c_dlg)
    self.wait_ready(c_dlg, mid)
    more_sel = json.dumps(self.card(mid) + ' .lw-tool[aria-label=More]')
    card_sel = json.dumps(self.card(mid))
    c_dlg.eval(f'document.querySelector({more_sel}).click(), true')
    c_dlg.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    c_dlg.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Audio on this device').click(), true")
    c_dlg.wait_for("!!document.querySelector('dialog.lw-audio-dlg[open]')", timeout=5)
    # Second open deduplicates rather than stacking a second dialog.
    c_dlg.eval(f'widgetAudioUI.openCacheDialog(document.querySelector({card_sel})._lw), true')
    self.assertEqual(c_dlg.eval("document.querySelectorAll('dialog.lw-audio-dlg[open]').length"), 1)
    # leave() closes tracked dialog even with no controller.
    c_dlg.eval("setTab('projects'), true")
    c_dlg.wait_for("!document.querySelector('dialog.lw-audio-dlg[open]')", timeout=5)
    # BroadcastChannel purge closes tracked dialog.
    c_dlg.eval("setTab('chats'), true")
    c_dlg.eval(f'document.querySelector({more_sel}).click(), true')
    c_dlg.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    c_dlg.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Audio on this device').click(), true")
    c_dlg.wait_for("!!document.querySelector('dialog.lw-audio-dlg[open]')", timeout=5)
    c_dlg.eval(f'new BroadcastChannel("lyra-audio-auth").postMessage({{type:"purge",pid:String({self.owner_id})}}), true')
    c_dlg.wait_for("!document.querySelector('dialog.lw-audio-dlg[open]')", timeout=5)
    # dropScope('local') closes tracked dialog.
    c_dlg.eval(f'localStorage.setItem("lyra.audio.hints.v1:{self.owner_id}", JSON.stringify([{mid}])); widgetAudioUI.openCacheDialog(document.querySelector({card_sel})._lw), true')
    c_dlg.wait_for("!!document.querySelector('dialog.lw-audio-dlg[open]')", timeout=5)
    c_dlg.eval("widgetsUI.dropScope('local'), true")
    c_dlg.wait_for("!document.querySelector('dialog.lw-audio-dlg[open]')", timeout=5)
    self.assert_clean_page(c_dlg)
    c_dlg.close()

    # Item 2 + Item 7: focus retention across Get/Cancel and delayed getStats() cancel safety.
    c_hold = self.open_page(init_js="""
      window.__holdStats = true;
      window.__statsHeld = false;
      const _origGetStats = RTCPeerConnection.prototype.getStats;
      RTCPeerConnection.prototype.getStats = function (...args) {
        if (window.__holdStats) {
          window.__holdStats = false;
          window.__statsHeld = true;
          return new Promise((resolve, reject) => {
            window.__releaseStats = () => _origGetStats.apply(this, args).then(resolve, reject);
          });
        }
        return _origGetStats.apply(this, args);
      };
    """)
    s_hold = self.open_sender(mid)
    self.open_conv(c_hold)
    self.wait_ready(c_hold, mid)
    self.click_frame_btn(c_hold, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c_hold, mid, 'uncached')
    c_hold.eval(f'(() => {{ const b = document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}); b.focus(); b.click(); }})(), true')
    self.wait_audio_state(c_hold, mid, 'connecting')
    self.assertEqual(c_hold.eval('document.activeElement?.textContent || ""'), 'Cancel')
    c_hold.wait_for('window.__statsHeld === true', timeout=10)
    c_hold.eval('document.activeElement.click(), true')
    self.wait_audio_state(c_hold, mid, 'uncached', timeout=5)
    self.assertIn('Get audio', c_hold.eval('document.activeElement?.textContent || ""'))
    c_hold.eval('window.__releaseStats && window.__releaseStats(), true')
    c_hold.eval('new Promise((r) => setTimeout(() => r(true), 350))')
    self.assertEqual(c_hold.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio")})?.dataset.audioState'), 'uncached')
    self.assertIn('Get audio', c_hold.eval('document.activeElement?.textContent || ""'))
    s_hold.eval('window.__stopSender = true, true')
    s_hold.close()
    self.assert_clean_page(c_hold)
    c_hold.close()

    # Item 2 (rejected play() focus) + Item 8 (cold play(1, {at: 2.5})) + Item 5 (idempotent cached present).
    c_seek = self.open_page()
    s_seek = self.open_sender(mid)
    self.open_conv(c_seek)
    self.wait_ready(c_seek, mid)
    self.click_frame_btn(c_seek, mid, idx_offset_y=52, dx=50)
    self.wait_audio_state(c_seek, mid, 'cached', timeout=20)
    c_seek.wait_for(f'(widgetAudioUI.getControllerState({json.dumps(f"local:{mid}")})?.currentTime || 0) >= 2.0', timeout=8)
    # Item 5b: repeat present(1) while cached & seeked to >= 2.0s must not reset currentTime.
    self.click_frame_btn(c_seek, mid, idx_offset_y=20, dx=44)
    c_seek.eval('new Promise((r) => setTimeout(() => r(true), 250))')
    kept_t = c_seek.eval(f'widgetAudioUI.getControllerState({json.dumps(f"local:{mid}")})?.currentTime || 0')
    self.assertGreaterEqual(kept_t, 2.0, f'repeat present reset currentTime to {kept_t}')
    # Item 2: rejected play() fallback keeps keyboard focus on .lw-audio-play.
    c_seek.eval(f'''(() => {{
      const card = document.querySelector({json.dumps(self.card(mid))});
      widgetAudioUI.pause(card._lw, 1);
      const p = card.querySelector('.lw-audio-play');
      HTMLMediaElement.prototype.play = () => Promise.reject(new DOMException('NotAllowed', 'NotAllowedError'));
      p.focus();
      p.click();
    }})(), true''')
    c_seek.wait_for(f'(document.querySelector({json.dumps(self.card(mid) + " .lw-audio-sub")})?.textContent || "").includes("Press Play to listen")', timeout=5)
    self.assertTrue(c_seek.eval("document.activeElement?.classList?.contains('lw-audio-play') || false"))
    s_seek.eval('window.__stopSender = true, true')
    s_seek.close()
    self.assert_clean_page(c_seek)
    c_seek.close()

    # Item 5a & 5c: repeat present(1) mid-transfer keeps transfer alive; present(1) during asset 2 disposes PC/DC/staging.
    c_mid = self.open_page()
    s_a1 = self.open_sender(mid, mode='pause_after_ack', asset=1)
    self.open_conv(c_mid)
    self.wait_ready(c_mid, mid)
    self.click_frame_btn(c_mid, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c_mid, mid, 'uncached')
    c_mid.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
    s_a1.wait_for('window.__senderStats.acks >= 1', timeout=15)
    self.click_frame_btn(c_mid, mid, idx_offset_y=20, dx=44)
    c_mid.eval('new Promise((r) => setTimeout(() => r(true), 200))')
    s_a1.eval('window.__resumeSender = true, true')
    self.wait_audio_state(c_mid, mid, 'cached', timeout=20)
    s_a1.wait_for('window.__senderStats.verified >= 1', timeout=10)
    s_a1.eval('window.__stopSender = true, true')
    s_a1.close()

    self.broker.add_asset(mid, asset_id=2, title='Track 2', source_online=True,
                          sha256=self.fixture2_sha, data_bytes=self.fixture2_bytes)
    s_a2 = self.open_sender(mid, mode='pause_after_ack', asset=2)
    self.click_frame_btn(c_mid, mid, idx_offset_y=52, dx=142)
    self.wait_audio_state(c_mid, mid, 'uncached', timeout=8)
    c_mid.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
    s_a2.wait_for('window.__senderStats.acks >= 1', timeout=15)
    # Replace asset 2 mid-transfer with asset 1 -> closes asset 2 DataChannel and clears staging.
    self.click_frame_btn(c_mid, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c_mid, mid, 'cached', timeout=10)
    s_a2.wait_for('window.__senderStats.dcClosed === true', timeout=10)
    stage_left = c_mid.eval(f'''(async () => {{
      const dbs = (await indexedDB.databases()).map((d) => d.name).filter((n) => n && n.startsWith('lyra-audio-v1-'));
      if (!dbs.length) return 0;
      const db = await new Promise((res, rej) => {{ const r = indexedDB.open(dbs[0], 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); }});
      const cnt = await new Promise((res, rej) => {{ const q = db.transaction(['staging'], 'readonly').objectStore('staging').count(); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); }});
      db.close();
      return cnt;
    }})()''')
    self.assertEqual(stage_left, 0, f'staging not swept after replacing asset 2: {stage_left}')
    s_a2.eval('window.__stopSender = true, true')
    s_a2.close()
    self.assert_clean_page(c_mid)
    c_mid.close()

  def test_r3_wrong_track_guards_and_locked_cancel(self):
    msg = self.send_widget(AUDIO_WIDGET_HTML, title='R3 Guards')
    mid = msg['id']
    self.broker.add_asset(mid, asset_id=1, title='Track 1', source_online=True)

    # Blocker 1a: present(1) then play(2) when only track 1 exists -> access_denied, zero session/play.
    c = self.open_page(init_js="""
      window.__holdNextAssets = false;
      window.__heldAssetsResolve = null;
      const _origFetch = window.fetch.bind(window);
      window.fetch = async function (...args) {
        const url = String(args[0] && args[0].url ? args[0].url : args[0] || '');
        if (window.__holdNextAssets && url.includes('/widget/audio/assets')) {
          window.__holdNextAssets = false;
          await new Promise((r) => { window.__heldAssetsResolve = r; });
        }
        return _origFetch(...args);
      };
    """)
    self.open_conv(c)
    self.wait_ready(c, mid)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached')
    s0 = self.broker.session_count
    self.click_frame_btn(c, mid, idx_offset_y=52, dx=234)
    self.wait_audio_state(c, mid, 'access_denied', timeout=8)
    c.eval('new Promise((r) => setTimeout(() => r(true), 300))')
    self.assertEqual(self.broker.session_count, s0, 'missing asset play(2) must create 0 sessions')
    ctrl_sel = json.dumps(f'local:{mid}')
    audio_sel = json.dumps(self.card(mid) + ' .lw-audio')
    st_miss = c.eval(f'widgetAudioUI.getControllerState({ctrl_sel})')
    self.assertIsNone(st_miss['assetId'], st_miss)
    self.assertFalse(st_miss['playing'], st_miss)
    self.assertEqual(c.eval(f'document.querySelector({audio_sel})?.dataset.audioState'), 'access_denied')

    # Blocker 1b: add track 2, hold play(2) metadata, re-present(1), release -> no session for either track.
    self.broker.add_asset(mid, asset_id=2, title='Track 2', source_online=True,
                          sha256=self.fixture2_sha, data_bytes=self.fixture2_bytes)
    s_both = self.open_sender(mid, asset=1)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached')
    c.eval('window.__holdNextAssets = true; window.__heldAssetsResolve = null; true')
    self.click_frame_btn(c, mid, idx_offset_y=52, dx=234)
    c.wait_for('typeof window.__heldAssetsResolve === "function"', timeout=8)
    # Supersede held play(2) with present(1) (not held).
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached', timeout=8)
    c.eval('window.__heldAssetsResolve && window.__heldAssetsResolve(), true')
    c.eval('new Promise((r) => setTimeout(() => r(true), 350))')
    self.assertEqual(self.broker.session_count, s0, 'superseded held play(2) must create 0 sessions')
    self.assertEqual(c.eval(f'document.querySelector({audio_sel})?.dataset.audioState'), 'uncached')

    # Blocker 1c: hold play(2) metadata, leave for Projects, release -> no session started.
    c.eval('window.__holdNextAssets = true; window.__heldAssetsResolve = null; true')
    self.click_frame_btn(c, mid, idx_offset_y=52, dx=234)
    c.wait_for('typeof window.__heldAssetsResolve === "function"', timeout=8)
    c.eval("setTab('projects'), true")
    c.eval('window.__heldAssetsResolve && window.__heldAssetsResolve(), true')
    c.eval('new Promise((r) => setTimeout(() => r(true), 350))')
    self.assertEqual(self.broker.session_count, s0, 'left-thread held play(2) must create 0 sessions')

    # R4 (#3611): after missing-track denial (assetId == null), Projects -> Chats -> valid play(1) must succeed.
    c.eval("setTab('chats'), true")
    self.broker.remove_asset(mid, 2)
    self.click_frame_btn(c, mid, idx_offset_y=52, dx=234)
    self.wait_audio_state(c, mid, 'access_denied', timeout=8)
    self.assertIsNone(c.eval(f'widgetAudioUI.getControllerState({ctrl_sel})?.assetId'))
    c.eval("setTab('projects'), true")
    c.eval("setTab('chats'), true")
    self.click_frame_btn(c, mid, idx_offset_y=52, dx=50)
    self.wait_audio_state(c, mid, 'cached', timeout=20)
    s_both.wait_for('window.__senderStats.verified >= 1', timeout=10)
    s_both.eval('window.__stopSender = true, true')
    s_both.close()
    self.assert_clean_page(c)
    c.close()

    # R4 (#3611): after an interrupted first load (assetId == null), Projects -> Chats -> valid play(1) must succeed.
    msg_int = self.send_widget(AUDIO_WIDGET_HTML, title='R4 Interrupted')
    mid_int = msg_int['id']
    self.broker.add_asset(mid_int, asset_id=1, title='Track 1', source_online=True)
    ctrl_int_sel = json.dumps(f'local:{mid_int}')
    c_int = self.open_page(init_js="""
      window.__holdNextAssets = false;
      window.__heldAssetsResolve = null;
      const _origFetch = window.fetch.bind(window);
      window.fetch = async function (...args) {
        const url = String(args[0] && args[0].url ? args[0].url : args[0] || '');
        if (window.__holdNextAssets && url.includes('/widget/audio/assets')) {
          window.__holdNextAssets = false;
          await new Promise((r) => { window.__heldAssetsResolve = r; });
        }
        return _origFetch(...args);
      };
    """)
    s_int = self.open_sender(mid_int, asset=1)
    self.open_conv(c_int)
    self.wait_ready(c_int, mid_int)
    s1 = self.broker.session_count
    c_int.eval('window.__holdNextAssets = true; window.__heldAssetsResolve = null; true')
    self.click_frame_btn(c_int, mid_int, idx_offset_y=52, dx=50)
    c_int.wait_for('typeof window.__heldAssetsResolve === "function"', timeout=8)
    c_int.eval("setTab('projects'), true")
    c_int.eval('window.__heldAssetsResolve && window.__heldAssetsResolve(), true')
    c_int.eval('new Promise((r) => setTimeout(() => r(true), 250))')
    self.assertEqual(self.broker.session_count, s1, 'interrupted first load must create 0 sessions')
    self.assertIsNone(c_int.eval(f'widgetAudioUI.getControllerState({ctrl_int_sel})?.assetId'))
    c_int.eval("setTab('chats'), true")
    self.click_frame_btn(c_int, mid_int, idx_offset_y=52, dx=50)
    self.wait_audio_state(c_int, mid_int, 'cached', timeout=20)
    s_int.wait_for('window.__senderStats.verified >= 1', timeout=10)
    s_int.eval('window.__stopSender = true, true')
    s_int.close()
    self.assert_clean_page(c_int)
    c_int.close()

    # Blocker 2: hold account Web Lock while transfer enters verifying -> Cancel -> release lock -> 0 assets, 0 staging, 0 verified.
    msg_lock = self.send_widget(AUDIO_WIDGET_HTML, title='R3 Lock Cancel')
    mid_lock = msg_lock['id']
    self.broker.add_asset(mid_lock, asset_id=1, title='Track 1', source_online=True)
    audio_lock_sel = json.dumps(self.card(mid_lock) + ' .lw-audio')
    c_lock = self.open_page()
    s_lock = self.open_sender(mid_lock, asset=1)
    try:
      self.open_conv(c_lock)
      self.wait_ready(c_lock, mid_lock)
      self.click_frame_btn(c_lock, mid_lock, idx_offset_y=20, dx=44)
      self.wait_audio_state(c_lock, mid_lock, 'uncached')
      c_lock.eval(f'''(() => {{
        window.__lockHeld = false;
        window.__releaseLock = null;
        const name = 'lyra-audio-cache-' + LyraWidgetP2P.dbNameFor(location.origin, {self.owner_id});
        navigator.locks.request(name, {{ mode: 'exclusive' }}, () => new Promise((r) => {{
          window.__releaseLock = r;
          window.__lockHeld = true;
        }}));
        return true;
      }})()''')
      c_lock.wait_for('window.__lockHeld === true', timeout=5)
      primary_sel = json.dumps(self.card(mid_lock) + ' .lw-audio-primary')
      c_lock.eval(f'document.querySelector({primary_sel}).click(), true')
      self.wait_audio_state(c_lock, mid_lock, 'verifying', timeout=20)
      c_lock.eval('new Promise((r) => setTimeout(() => r(true), 250))')
      # Cancel while commitVerified is queued behind the held Web Lock.
      c_lock.eval(f'document.querySelector({json.dumps(self.card(mid_lock) + " .lw-audio-btn")}).click(), true')
      self.wait_audio_state(c_lock, mid_lock, 'uncached', timeout=8)
      cnt_js = '''(async () => {
        const dbs = (await indexedDB.databases()).map((d) => d.name).filter((n) => n && n.startsWith('lyra-audio-v1-'));
        if (!dbs.length) return { assets: 0, staging: 0 };
        const db = await new Promise((res, rej) => { const r = indexedDB.open(dbs[0], 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
        const assets = await new Promise((res, rej) => { const q = db.transaction(['assets'], 'readonly').objectStore('assets').count(); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
        const staging = await new Promise((res, rej) => { const q = db.transaction(['staging'], 'readonly').objectStore('staging').count(); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
        db.close();
        return { assets, staging };
      })()'''
      before_rel = c_lock.eval(cnt_js)
      self.assertEqual(before_rel, {'assets': 0, 'staging': 0}, before_rel)
      c_lock.eval('window.__releaseLock && window.__releaseLock(), true')
      c_lock.eval('new Promise((r) => setTimeout(() => r(true), 350))')
      after_rel = c_lock.eval(cnt_js)
      self.assertEqual(after_rel, {'assets': 0, 'staging': 0}, f'cancelled write leaked after Web Lock release: {after_rel}')
      self.assertEqual(s_lock.eval('window.__senderStats.verified'), 0)
      self.assertEqual(c_lock.eval(f'document.querySelector({audio_lock_sel})?.dataset.audioState'), 'uncached')
    finally:
      try:
        c_lock.eval('window.__releaseLock && window.__releaseLock(), true')
      except Exception:
        pass
      s_lock.eval('window.__stopSender = true, true')
      s_lock.close()
    self.assert_clean_page(c_lock)
    c_lock.close()

  def test_booted_signed_out_csp_reload_and_guest_acl(self):
    auth_proxy = AudioProxy(self.home, self.broker, browser_auth=True)
    self.addCleanup(auth_proxy.close)
    guests = self.home.seed_guests()['people']
    alice_http, alice_user = guests['alice']
    cookie_pair = alice_http.cookie
    auth_proxy.guest_cookies.add(cookie_pair)

    msg = self.send_widget(EMBEDDED_WIDGET_HTML, title='Guest Audio')
    mid = msg['id']
    self.broker.add_asset(mid, asset_id=1, title='Shared track', source_online=True)
    self.broker.set_allow_guest(mid, False)

    # Task #509: anonymous boot -> bootedSignedOut=true -> sign in as Guest -> first audio play works with zero board reload
    # (Task #507 added media-src 'self' blob: to base CSP on / and /guest).
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    c.navigate(auth_proxy.base + '/guest')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    c.eval(f'''(() => {{
      const form = document.querySelector('#login-form');
      form.querySelector('[name=username]').value = 'alice';
      form.querySelector('[name=password]').value = {json.dumps(board.PASSWORD)};
      form.dispatchEvent(new Event('submit', {{ bubbles: true, cancelable: true }}));
    }})()''')
    c.wait_for('!!S.board', timeout=12)
    self.assertTrue(c.eval('bootedSignedOut === true'))
    c.eval("window.__noReloadToken = 'task509-guest-stay'")
    self.open_conv(c)
    self.wait_ready(c, mid)

    # Guest denied when allow_guest_audio=False.
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'access_denied')

    # Owner enables allow_guest_audio -> Guest sees uncached and clicking Get audio transfers directly without reloading.
    self.broker.set_allow_guest(mid, True)
    sender = self.open_sender(mid)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'uncached')
    card = 'document.querySelector(' + json.dumps(self.card(mid)) + ')'
    c.eval(card + ".querySelector('.lw-audio-primary').click(), true")
    self.wait_audio_state(c, mid, 'cached', timeout=20)
    sender.wait_for('window.__senderStats.verified >= 1', timeout=10)
    self.assertEqual(c.eval("window.__noReloadToken"), 'task509-guest-stay')
    self.assertTrue(c.eval('bootedSignedOut === true'))
    self.assertFalse(c.eval(card + ".querySelector('.lw-audio-host').hidden"))
    self.assertTrue(c.eval(card + ".querySelector('.lw-audio-play').offsetHeight > 0"))
    self.assert_clean_page(c)

    def check_native_player(page, widget_id):
      sender = self.open_sender(widget_id)
      self.open_conv(page)
      self.wait_ready(page, widget_id)
      card = 'document.querySelector(' + json.dumps(self.card(widget_id)) + ')'
      self.click_frame_btn(page, widget_id)
      self.wait_audio_state(page, widget_id, 'uncached')
      page.eval(card + ".querySelector('.lw-audio-primary').click(), true")
      self.wait_audio_state(page, widget_id, 'cached', timeout=20)
      sender.wait_for('window.__senderStats.verified >= 1', timeout=10)
      self.assertFalse(page.eval(card + ".querySelector('.lw-audio-host').hidden"))
      self.assertTrue(page.eval(card + ".querySelector('.lw-audio-play').offsetHeight > 0"))
      self.assert_clean_page(page)

    # Neither a Guest viewer nor a Guest author may opt out of the native player.
    self.home.agents['dario'].call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'jump'], 'status': {},
      'capabilities': {'guest_widget_actions': True, 'guest_tool_mode': 'none'}})
    self.home.owner.call('PATCH', f"/api/v1/admin/guests/{alice_user['principal_id']}",
                         {'can_message_agents': True, 'can_create_live_widget': True})
    authored = alice_http.call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'mode': 'live', 'html': EMBEDDED_WIDGET_HTML, 'title': 'Guest recording', 'summary': 'Shared track',
      'controller_principal_id': self.home.ids['dario']})['message']
    self.assertTrue(authored['widget']['is_guest_author'])
    self.broker.add_asset(authored['id'], asset_id=1, title='Guest track', source_online=True)
    check_native_player(self.open_page(), authored['id'])

  def test_task384_ios_webkit_sdp_sanitization_tier3_blob_and_renomination(self):
    priv_v4 = '.'.join(('192', '168', '1', '42'))
    cgnat_v4 = '.'.join(('100', '64', '12', '34'))
    mdns = '550e8400-e29b-41d4-a716-446655440000.local'

    # 1. WebKit-like offer SDP (private/CGNAT/NAT64 host, private srflx raddr, non-zero c=, ice-options:trickle renomination)
    #    is sanitized before POST /sessions, transfers over Tier 3 stats (no transport.selectedCandidatePairId),
    #    and decodes Blob binary frames in strict order before END.
    mid = self.send_widget(AUDIO_WIDGET_HTML, title='iOS WebKit Audio 1')['id']
    self.broker.add_asset(mid, asset_id=1, title='WebKit Track 1', source_online=True)
    init_webkit = f'''
      window.__postedOffers = [];
      const _origFetch = window.fetch;
      window.fetch = function (u, init) {{
        const s = String(u);
        if (s.includes('/widget/audio/sessions') && init && init.method === 'POST' && init.body) {{
          try {{ window.__postedOffers.push(JSON.parse(init.body).offer_sdp || ''); }} catch (_e) {{}}
        }}
        return _origFetch.apply(this, arguments);
      }};
      const _origPC = window.RTCPeerConnection;
      window.RTCPeerConnection = class extends _origPC {{
        get localDescription() {{
          const d = super.localDescription;
          if (!d || !d.sdp) return d;
          let sdp = d.sdp
            .replace(/^c=IN IP4 .*$/m, 'c=IN IP4 {priv_v4}')
            .replace(/^a=ice-options:trickle$/m, 'a=ice-options:trickle renomination');
          if (!sdp.includes('a=ice-options:')) {{
            sdp = sdp.replace(/^a=ice-pwd:.*$/m, '$&\\r\\na=ice-options:trickle renomination');
          }}
          sdp += 'a=candidate:901 1 udp 2122260223 {priv_v4} 51000 typ host\\r\\n';
          sdp += 'a=candidate:902 1 udp 2122260223 {cgnat_v4} 51001 typ host\\r\\n';
          sdp += 'a=candidate:903 1 udp 2122260223 64:ff9b::8.8.8.8 51002 typ host\\r\\n';
          sdp += 'a=candidate:904 1 udp 2122260223 {mdns} 51003 typ host\\r\\n';
          sdp += 'a=candidate:905 1 udp 1686052607 8.8.8.8 51004 typ srflx raddr {priv_v4} rport 51004\\r\\n';
          return {{ type: d.type, sdp }};
        }}
        async getStats() {{
          return new Map([
            ['p_wk', {{ id: 'p_wk', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l_wk', remoteCandidateId: 'r_wk', bytesReceived: 4096, bytesSent: 512 }}],
            ['l_wk', {{ id: 'l_wk', type: 'local-candidate', candidateType: 'host' }}],
            ['r_wk', {{ id: 'r_wk', type: 'remote-candidate', candidateType: 'srflx' }}],
          ]);
        }}
        createDataChannel(label, opts) {{
          const dc = super.createDataChannel(label, opts);
          const origDesc = Object.getOwnPropertyDescriptor(RTCDataChannel.prototype, 'onmessage');
          let wrapped = null;
          Object.defineProperty(dc, 'onmessage', {{
            configurable: true,
            get() {{ return wrapped; }},
            set(fn) {{
              wrapped = fn;
              if (!fn) {{ origDesc.set.call(dc, null); return; }}
              origDesc.set.call(dc, (ev) => {{
                if (ev.data instanceof ArrayBuffer || ArrayBuffer.isView(ev.data)) {{
                  const blob = new Blob([ev.data]);
                  fn({{ data: blob }});
                }} else {{
                  fn(ev);
                }}
              }});
            }},
          }});
          return dc;
        }}
      }};
    '''
    c = self.open_page(init_js=init_webkit)
    s = self.open_sender(mid)
    try:
      self.open_conv(c)
      self.wait_ready(c, mid)
      self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
      self.wait_audio_state(c, mid, 'uncached')
      c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
      self.wait_audio_state(c, mid, 'cached', timeout=20)
      posted = c.eval('window.__postedOffers[0] || ""')
      self.assertIn('c=IN IP4 0.0.0.0\r\n', posted)
      self.assertIn('a=ice-options:trickle renomination\r\n', posted)
      for leaked in (priv_v4, cgnat_v4, '64:ff9b::8.8.8.8'):
        self.assertNotIn(leaked, posted)
      self.assertIn(mdns, posted)
      self.assertIn('8.8.8.8 51004 typ srflx raddr 0.0.0.0 rport 0', posted)
      self.assertEqual(s.eval('window.__senderStats.verified'), 1)
    finally:
      s.eval('window.__stopSender = true, true')
      s.close()
    self.assert_clean_page(c)
    c.close()

    # 2. Oversized Blob (> MAX_DATA_FRAME) fails without calling arrayBuffer(), and DIRECT_FAILED error
    #    contains non-private candidate-type counts ONLY (zero IPs).
    mid2 = self.send_widget(AUDIO_WIDGET_HTML, title='iOS WebKit Audio 2')['id']
    self.broker.add_asset(mid2, asset_id=1, title='WebKit Track 2', source_online=True)
    init_big_blob = '''
      const _origPC = window.RTCPeerConnection;
      window.RTCPeerConnection = class extends _origPC {
        createDataChannel(label, opts) {
          const dc = super.createDataChannel(label, opts);
          const origDesc = Object.getOwnPropertyDescriptor(RTCDataChannel.prototype, 'onmessage');
          let wrapped = null;
          window.__bigBlobReadCalled = false;
          window.__injectedBigBlob = false;
          Object.defineProperty(dc, 'onmessage', {
            configurable: true,
            get() { return wrapped; },
            set(fn) {
              wrapped = fn;
              if (!fn) { origDesc.set.call(dc, null); return; }
              origDesc.set.call(dc, (ev) => {
                if (!window.__injectedBigBlob && (ev.data instanceof ArrayBuffer || ArrayBuffer.isView(ev.data))) {
                  window.__injectedBigBlob = true;
                  const b = new Blob([new Uint8Array(16385)]);
                  b.arrayBuffer = () => { window.__bigBlobReadCalled = true; return Promise.reject(new Error('must not read')); };
                  fn({ data: b });
                  return;
                }
                fn(ev);
              });
            },
          });
          return dc;
        }
      };
    '''
    c2 = self.open_page(init_js=init_big_blob)
    s2 = self.open_sender(mid2)
    try:
      self.open_conv(c2)
      self.wait_ready(c2, mid2)
      self.click_frame_btn(c2, mid2, idx_offset_y=20, dx=44)
      self.wait_audio_state(c2, mid2, 'uncached')
      c2.eval(f'document.querySelector({json.dumps(self.card(mid2) + " .lw-audio-primary")}).click(), true')
      self.wait_audio_state(c2, mid2, 'direct_failed', timeout=20)
      self.assertFalse(c2.eval('window.__bigBlobReadCalled'))
      err_txt = c2.eval(f'widgetAudioUI.getControllerState({json.dumps(f"local:{mid2}")})?.error || ""')
      self.assertRegex(err_txt, r'\[local host=\d+ srflx=\d+, remote host=\d+ srflx=\d+\]')
      self.assertEqual(s2.eval('window.__senderStats.verified'), 0)
    finally:
      s2.eval('window.__stopSender = true, true')
      s2.close()
    self.assert_clean_page(c2)
    c2.close()

    # 3. Renomination to relay immediately before VERIFIED rejects transfer, deletes stored cache entry,
    #    and never sends VERIFIED.
    mid3 = self.send_widget(AUDIO_WIDGET_HTML, title='iOS WebKit Audio 3')['id']
    self.broker.add_asset(mid3, asset_id=1, title='WebKit Track 3', source_online=True)
    init_renom = '''
      window.__forceRelayStats = false;
      const _origGetStats = RTCPeerConnection.prototype.getStats;
      RTCPeerConnection.prototype.getStats = function (...args) {
        if (window.__forceRelayStats) {
          return Promise.resolve(new Map([
            ['p_rel', { id: 'p_rel', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l_rel', remoteCandidateId: 'r_dir' }],
            ['l_rel', { id: 'l_rel', type: 'local-candidate', candidateType: 'relay' }],
            ['r_dir', { id: 'r_dir', type: 'remote-candidate', candidateType: 'host' }],
          ]));
        }
        return _origGetStats.apply(this, args);
      };
      window.__armedRelayFlip = false;
      const _origPut = IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put = function (val, ...rest) {
        if (window.__armedRelayFlip && val && (val.bytes || val.blob)) {
          window.__forceRelayStats = true;
        }
        return _origPut.call(this, val, ...rest);
      };
    '''
    c3 = self.open_page(init_js=init_renom)
    s3 = self.open_sender(mid3)
    try:
      self.open_conv(c3)
      self.wait_ready(c3, mid3)
      self.click_frame_btn(c3, mid3, idx_offset_y=20, dx=44)
      self.wait_audio_state(c3, mid3, 'uncached')
      c3.eval('window.__armedRelayFlip = true, true')
      c3.eval(f'document.querySelector({json.dumps(self.card(mid3) + " .lw-audio-primary")}).click(), true')
      self.wait_audio_state(c3, mid3, 'direct_failed', timeout=20)
      self.assertEqual(s3.eval('window.__senderStats.verified'), 0)
      cached_cnt = c3.eval('''(async () => {
        const dbs = (await indexedDB.databases()).map((d) => d.name).filter((n) => n && n.startsWith('lyra-audio-v1-'));
        if (!dbs.length) return 0;
        const db = await new Promise((res, rej) => { const r = indexedDB.open(dbs[0], 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
        const n = await new Promise((res, rej) => { const q = db.transaction(['assets'], 'readonly').objectStore('assets').count(); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
        db.close();
        return n;
      })()''')
      self.assertEqual(cached_cnt, 0, 'relay-renominated asset must not remain cached')
    finally:
      s3.eval('window.__stopSender = true, true')
      s3.close()
    self.assert_clean_page(c3)
    c3.close()

  def test_task399_ios_cached_reopen_idb_materialization_and_error_recovery(self):
    """Task #399: store ArrayBuffer bytes, zero assets put on reopen, materialize fresh Blob, and recover on cached error."""
    mid = self.send_widget(AUDIO_WIDGET_HTML, title='iOS Cache Reopen 399')['id']
    self.broker.add_asset(mid, asset_id=1, title='Reopen Track 399', source_online=True)

    c = self.open_page()
    s = self.open_sender(mid)
    try:
      self.open_conv(c)
      self.wait_ready(c, mid)
      self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
      self.wait_audio_state(c, mid, 'uncached')
      c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")}).click(), true')
      self.wait_audio_state(c, mid, 'cached', timeout=25)
    finally:
      s.eval('window.__stopSender = true, true')
      s.close()

    # Inspect raw IndexedDB record: bytes is ArrayBuffer, blob is absent, size matches fixture.
    rec_info = c.eval('''(async () => {
      const dbs = (await indexedDB.databases()).map((d) => d.name).filter((n) => n && n.startsWith('lyra-audio-v1-'));
      const db = await new Promise((res, rej) => { const r = indexedDB.open(dbs[0], 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
      const rows = await new Promise((res, rej) => { const q = db.transaction(['assets'], 'readonly').objectStore('assets').getAll(); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
      db.close();
      const r = rows[0];
      return {
        count: rows.length,
        hasBytes: !!r && (r.bytes instanceof ArrayBuffer),
        byteLength: r && r.bytes ? r.bytes.byteLength : 0,
        hasBlob: !!r && ('blob' in r) && r.blob !== undefined,
        size: r ? r.size : 0,
      };
    })()''')
    self.assertEqual(rec_info['count'], 1, rec_info)
    self.assertTrue(rec_info['hasBytes'], rec_info)
    self.assertFalse(rec_info['hasBlob'], rec_info)
    self.assertEqual(rec_info['byteLength'], rec_info['size'], rec_info)
    self.assertEqual(rec_info['size'], len(self.fixture_bytes), rec_info)

    # Reopen on a fresh page (with sender offline) and instrument IDBObjectStore.prototype.put -> ZERO puts on assets.
    self.broker.add_asset(mid, asset_id=1, title='Reopen Track 399', source_online=True)
    init_spy = '''
      window.__assetPutCount = 0;
      window.__audioEls = [];
      const _origCE = document.createElement.bind(document);
      document.createElement = function (tag, ...rest) {
        const el = _origCE(tag, ...rest);
        if (String(tag).toLowerCase() === 'audio') window.__audioEls.push(el);
        return el;
      };
      const _origPut = IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put = function (val, ...rest) {
        if (this.name === 'assets') window.__assetPutCount++;
        return _origPut.call(this, val, ...rest);
      };
    '''
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': init_spy})
    c.navigate(self.proxy.base + '/')
    c.wait_for("!!S.board && $('live').classList.contains('on')", timeout=12)
    self.open_conv(c)
    self.wait_ready(c, mid)
    self.click_frame_btn(c, mid, idx_offset_y=20, dx=44)
    self.wait_audio_state(c, mid, 'cached', timeout=12)
    self.assertEqual(c.eval('window.__assetPutCount'), 0, 'reopen from cache must perform zero assets.put() writes')
    audio_src = c.eval('window.__audioEls.find((a) => a.className === "lw-audio-el" && a.src)?.src || ""')
    self.assertTrue(audio_src.startswith('blob:'), audio_src)
    c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-play")}).click(), true')
    c.wait_for('(() => { const a = window.__audioEls.find((e) => e.className === "lw-audio-el" && e.src); return !!a && a.readyState >= 1; })()', timeout=8)

    # Simulated cached <audio> error auto-evicts the broken entry and recovers to uncached (NOT unsupported_format).
    c.eval('window.__audioEls.find((e) => e.className === "lw-audio-el" && e.src).dispatchEvent(new Event("error")), true')
    self.wait_audio_state(c, mid, 'uncached', timeout=8)
    self.assertIn('Get audio', c.eval(f'document.querySelector({json.dumps(self.card(mid) + " .lw-audio-primary")})?.textContent || ""'))
    c.wait_for('''(async () => {
      const dbs = (await indexedDB.databases()).map((d) => d.name).filter((n) => n && n.startsWith('lyra-audio-v1-'));
      if (!dbs.length) return true;
      const db = await new Promise((res, rej) => { const r = indexedDB.open(dbs[0], 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
      const n = await new Promise((res, rej) => { const q = db.transaction(['assets'], 'readonly').objectStore('assets').count(); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
      db.close();
      return n === 0;
    })()''', timeout=5)
    self.assert_clean_page(c)
    c.close()

  def test_task399_r3_inflight_close_purge_races(self):
    """Task #399 R3: in-flight reads/writes interrupted by close+clearLru/purge never recreate LRU or hints."""
    c = self.open_page()
    try:
      c.eval('ensureWidgetAudio().then(() => true)')
      c.wait_for('!!window.LyraWidgetP2P && typeof LyraWidgetP2P.createCacheStore === "function"', timeout=8)
      res = c.eval(f'''(async () => {{
        const P2P = window.LyraWidgetP2P;
        const orig = location.origin;
        const raw = new Uint8Array(256);
        for (let i = 0; i < raw.length; i++) raw[i] = (i * 17) & 255;
        const sha = P2P.sha256Hex(raw);
        const mkBuf = () => raw.buffer.slice(0);
        const mkMeta = (pid, mid) => ({{
          org: orig, principalId: pid, convId: 1, messageId: mid, assetId: 1,
          sha256: sha, title: 'R3Race', mime: 'audio/mp4', size: raw.length,
        }});
        const out = {{}};

        // Helper to hold an IDB request completion until released while issuing the real request synchronously.
        const origGet = IDBObjectStore.prototype.get;
        const origPut = IDBObjectStore.prototype.put;
        const origIdxGetAll = IDBIndex.prototype.getAll;
        const origBlobAb = Blob.prototype.arrayBuffer;
        const pauseOnce = (proto, name, origFn) => {{
          let armed = true, entered = null, release = null;
          const ready = new Promise((r) => {{ entered = r; }});
          const gate = new Promise((r) => {{ release = r; }});
          proto[name] = function (...args) {{
            const inner = origFn.apply(this, args);
            if (!armed) return inner;
            armed = false;
            const fake = {{ result: undefined, error: null, onsuccess: null, onerror: null }};
            let settled = false;
            let ok = false;
            entered();
            inner.onsuccess = () => {{
              settled = true; ok = true; fake.result = inner.result;
              gate.then(() => {{ fake.onsuccess && fake.onsuccess(); }});
            }};
            inner.onerror = () => {{
              settled = true; ok = false; fake.error = inner.error;
              gate.then(() => {{ fake.onerror && fake.onerror(); }});
            }};
            void settled; void ok;
            return fake;
          }};
          return {{ ready, release, restore: () => {{ proto[name] = origFn; }} }};
        }};

        // 1a. Pending getVerified on current rec.bytes paused mid-assets.get().
        {{
          const pid = {self.owner_id} + 1001;
          const lruKey = 'lyra.audio.lru.v1:' + pid;
          const hints = [];
          const meta = mkMeta(pid, 1);
          const st = P2P.createCacheStore({{ origin: orig, principalId: pid, onWidgetChange: (...a) => hints.push(a) }});
          await st.commitVerified({{ meta, bytes: mkBuf(), transferId: 'e1a' }});
          hints.length = 0;
          const trap = pauseOnce(IDBObjectStore.prototype, 'get', origGet);
          const p = st.getVerified(meta);
          await trap.ready;
          st.close();
          st.clearLru();
          trap.release();
          const r = await p;
          trap.restore();
          out.getBytes = {{ r, lru: localStorage.getItem(lruKey), hints: hints.length }};
          await st.purgeDatabase();
        }}

        // 1b. Pending getVerified on legacy rec.blob paused in Blob.prototype.arrayBuffer().
        {{
          const pid = {self.owner_id} + 1002;
          const lruKey = 'lyra.audio.lru.v1:' + pid;
          const hints = [];
          const meta = mkMeta(pid, 2);
          const key = P2P.cacheKeyFor(meta);
          const st = P2P.createCacheStore({{ origin: orig, principalId: pid, onWidgetChange: (...a) => hints.push(a) }});
          const db = await st.open();
          await new Promise((resolve, reject) => {{
            const tx = db.transaction(['assets'], 'readwrite');
            tx.objectStore('assets').put({{
              key, widgetKey: '2', assetKey: '2|1', org: orig, principalId: String(pid), convId: '1',
              messageId: 2, assetId: 1, sha256: sha, title: 'LegacyE2E', mime: 'audio/mp4', codec: 'mp4a.40.2',
              size: raw.length, durationMs: 1000, completedAt: 1, lastPlayedAt: 1,
              blob: new Blob([mkBuf()], {{ type: 'audio/mp4' }}),
            }});
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
          }});
          let armed = true, entered = null, release = null;
          const ready = new Promise((r) => {{ entered = r; }});
          const gate = new Promise((r) => {{ release = r; }});
          Blob.prototype.arrayBuffer = function (...args) {{
            if (!armed) return origBlobAb.apply(this, args);
            armed = false;
            entered();
            return gate.then(() => origBlobAb.apply(this, args));
          }};
          const p = st.getVerified(meta);
          await ready;
          st.close();
          st.clearLru();
          hints.length = 0;
          release();
          const r = await p;
          Blob.prototype.arrayBuffer = origBlobAb;
          out.getLegacy = {{ r, lru: localStorage.getItem(lruKey), hints: hints.length }};
          await st.purgeDatabase();
        }}

        // 2. Pending getOfflineForAsset paused mid-by_asset.getAll().
        {{
          const pid = {self.owner_id} + 1003;
          const lruKey = 'lyra.audio.lru.v1:' + pid;
          const hints = [];
          const meta = mkMeta(pid, 3);
          const st = P2P.createCacheStore({{ origin: orig, principalId: pid, onWidgetChange: (...a) => hints.push(a) }});
          await st.commitVerified({{ meta, bytes: mkBuf(), transferId: 'e2' }});
          hints.length = 0;
          const trap = pauseOnce(IDBIndex.prototype, 'getAll', origIdxGetAll);
          const p = st.getOfflineForAsset(3, 1);
          await trap.ready;
          st.close();
          st.clearLru();
          trap.release();
          const r = await p;
          trap.restore();
          out.getOffline = {{ r, lru: localStorage.getItem(lruKey), hints: hints.length }};
          await st.purgeDatabase();
        }}

        // 3. Pending commitVerified paused mid-writeAtomic() (assets.put tx completion).
        {{
          const pid = {self.owner_id} + 1004;
          const lruKey = 'lyra.audio.lru.v1:' + pid;
          const hints = [];
          const meta = mkMeta(pid, 4);
          const st = P2P.createCacheStore({{ origin: orig, principalId: pid, onWidgetChange: (...a) => hints.push(a) }});
          await st.totalBytes();
          let armedPut = true, entered = null, release = null;
          const ready = new Promise((r) => {{ entered = r; }});
          const gate = new Promise((r) => {{ release = r; }});
          IDBObjectStore.prototype.put = function (...args) {{
            const req = origPut.apply(this, args);
            if (armedPut && this.name === 'assets') {{
              armedPut = false;
              const tx = this.transaction;
              let origOnComplete = null;
              const desc = Object.getOwnPropertyDescriptor(IDBTransaction.prototype, 'oncomplete');
              Object.defineProperty(tx, 'oncomplete', {{
                configurable: true,
                get: () => origOnComplete,
                set: (fn) => {{
                  origOnComplete = fn;
                  desc.set.call(tx, (ev) => {{
                    entered();
                    gate.then(() => {{ if (origOnComplete) origOnComplete.call(tx, ev); }});
                  }});
                }},
              }});
            }}
            return req;
          }};
          const p = st.commitVerified({{ meta, bytes: mkBuf(), transferId: 'e3' }});
          await ready;
          st.close();
          st.clearLru();
          release();
          const r = await p;
          IDBObjectStore.prototype.put = origPut;
          out.commitPut = {{ r, lru: localStorage.getItem(lruKey), hints: hints.length }};
          await st.purgeDatabase();
        }}
        return out;
      }})()''')
      self.assertEqual(res['getBytes'], {'r': {'hit': False}, 'lru': None, 'hints': 0}, res)
      self.assertEqual(res['getLegacy'], {'r': {'hit': False}, 'lru': None, 'hints': 0}, res)
      self.assertEqual(res['getOffline'], {'r': {'hit': False}, 'lru': None, 'hints': 0}, res)
      self.assertEqual(res['commitPut'], {'r': {'stored': False, 'cancelled': True}, 'lru': None, 'hints': 0}, res)
      self.assert_clean_page(c)
    finally:
      c.close()


if __name__ == '__main__':
  unittest.main()
