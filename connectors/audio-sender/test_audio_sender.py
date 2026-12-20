"""Task #373 Stage 3: unit tests + live loopback WebRTC transfer E2E against Stage 1 Lyra."""
import hashlib
import io
import ipaddress
import json
import logging
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (HERE, REPO / 'server', REPO / 'server' / 'tests'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import generate_fixture as gf  # noqa: E402
import lyra_audio_sender as sender_mod  # noqa: E402
from mp4_validate import MP4ValidationError, validate_mp4  # noqa: E402

from lyra_server import backup  # noqa: E402
from lyra_server.stun import StunResponder  # noqa: E402
from test_guest_federation_b1 import _GuestFederationBase  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


_RECEIVER_JS = r"""
(() => {
  const PROTOCOL = 'lyra-audio-v1';
  const PROTOCOL_VERSION = 1;
  const MAX_FRAME = 16384;
  const MAX_PAYLOAD = 16368;
  const ACK_INTERVAL = 524288;
  const FORBIDDEN_MANIFEST_KEYS = new Set(['filename', 'fileName', 'path', 'filePath', 'file_path']);

  function waitIceComplete(pc, timeoutMs) {
    if (pc.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise((resolve) => {
      const t = setTimeout(() => { cleanup(); resolve(); }, timeoutMs);
      function onState() {
        if (pc.iceGatheringState === 'complete') { cleanup(); resolve(); }
      }
      function cleanup() {
        clearTimeout(t);
        pc.removeEventListener('icegatheringstatechange', onState);
      }
      pc.addEventListener('icegatheringstatechange', onState);
    });
  }

  async function selectedPair(pc) {
    const stats = await pc.getStats();
    let transport = null;
    stats.forEach((s) => { if (s.type === 'transport' && s.selectedCandidatePairId) transport = s; });
    if (!transport) {
      stats.forEach((s) => { if (s.type === 'candidate-pair' && s.selected) transport = { selectedCandidatePairId: s.id }; });
    }
    if (!transport || !transport.selectedCandidatePairId) return null;
    const pair = stats.get(transport.selectedCandidatePairId);
    if (!pair) return null;
    const loc = stats.get(pair.localCandidateId);
    const rem = stats.get(pair.remoteCandidateId);
    return {
      localType: loc ? loc.candidateType : null,
      remoteType: rem ? rem.candidateType : null,
    };
  }

  function toHex(buf) {
    return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
  }

  window.__lyraRx = {
    async createOffer(iceServers) {
      const pc = new RTCPeerConnection({ iceServers: iceServers || [] });
      const dc = pc.createDataChannel(PROTOCOL, { ordered: true });
      dc.binaryType = 'arraybuffer';
      const st = {
        pc, dc, transferId: null, assetId: null, manifest: null, chunks: [], received: 0, lastAck: 0,
        expectedSeq: 0, done: false, error: null, sha256: null, pair: null,
      };
      const sendErr = (reason) => {
        st.error = reason;
        st.done = true;
        try {
          if (st.transferId) dc.send(JSON.stringify({ type: 'ERROR', v: PROTOCOL_VERSION, transfer_id: st.transferId, reason }));
        } catch (_) {}
      };
      dc.onopen = () => {
        if (!st.transferId || !Number.isInteger(st.assetId)) {
          sendErr('missing transfer_id/asset_id');
          return;
        }
        dc.send(JSON.stringify({
          type: 'READY', v: PROTOCOL_VERSION, transfer_id: st.transferId, asset_id: st.assetId,
        }));
      };
      dc.onmessage = async (ev) => {
        try {
          if (typeof ev.data === 'string') {
            const msg = JSON.parse(ev.data);
            if (msg.v !== PROTOCOL_VERSION || msg.transfer_id !== st.transferId) {
              sendErr('protocol version or transfer_id mismatch');
              return;
            }
            if (msg.type === 'MANIFEST') {
              for (const k of Object.keys(msg)) {
                if (FORBIDDEN_MANIFEST_KEYS.has(k)) {
                  sendErr('forbidden path key in MANIFEST');
                  return;
                }
              }
              if (
                msg.asset_id !== st.assetId
                || !Number.isInteger(msg.chunk_size) || msg.chunk_size < 1 || msg.chunk_size > MAX_PAYLOAD
                || msg.chunk_count !== Math.ceil(msg.size / msg.chunk_size)
              ) {
                sendErr('invalid MANIFEST metadata');
                return;
              }
              st.manifest = msg;
              dc.send(JSON.stringify({
                type: 'ACCEPT', v: PROTOCOL_VERSION, transfer_id: st.transferId, asset_id: st.assetId,
              }));
            } else if (msg.type === 'END') {
              st.pair = await selectedPair(pc);
              const full = new Uint8Array(st.received);
              let off = 0;
              for (const part of st.chunks) { full.set(part, off); off += part.length; }
              const digest = toHex(await crypto.subtle.digest('SHA-256', full));
              st.sha256 = digest;
              if (st.received !== msg.size || st.expectedSeq !== msg.chunk_count || digest !== msg.sha256) {
                sendErr('hash_mismatch');
                return;
              }
              if (st.lastAck < st.received) {
                st.lastAck = st.received;
                dc.send(JSON.stringify({
                  type: 'ACK', v: PROTOCOL_VERSION, transfer_id: st.transferId,
                  ack_seq: st.expectedSeq - 1, ack_bytes: st.received,
                }));
              }
              dc.send(JSON.stringify({
                type: 'VERIFIED', v: PROTOCOL_VERSION, transfer_id: st.transferId,
                asset_id: st.assetId, sha256: digest, size: st.received,
              }));
              st.done = true;
            } else if (msg.type === 'ERROR' || msg.type === 'CANCEL') {
              st.error = msg.reason || msg.type;
              st.done = true;
            }
          } else {
            if (ev.data.byteLength > MAX_FRAME) {
              sendErr('frame_too_large');
              return;
            }
            const view = new DataView(ev.data);
            const magic = String.fromCharCode(view.getUint8(0), view.getUint8(1), view.getUint8(2), view.getUint8(3));
            const seq = view.getUint32(4, false);
            const offset = view.getUint32(8, false);
            const len = view.getUint32(12, false);
            if (magic !== 'LYA1' || len < 1 || len > MAX_PAYLOAD || seq !== st.expectedSeq || offset !== st.received || ev.data.byteLength !== 16 + len) {
              sendErr('bad_frame');
              return;
            }
            const payload = new Uint8Array(ev.data, 16, len);
            st.chunks.push(payload.slice());
            st.received += len;
            st.expectedSeq += 1;
            if (st.received - st.lastAck >= ACK_INTERVAL) {
              st.lastAck = st.received;
              dc.send(JSON.stringify({
                type: 'ACK', v: PROTOCOL_VERSION, transfer_id: st.transferId,
                ack_seq: st.expectedSeq - 1, ack_bytes: st.received,
              }));
            }
          }
        } catch (err) {
          st.error = String(err);
          st.done = true;
        }
      };
      this.st = st;
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await waitIceComplete(pc, 15000);
      return pc.localDescription.sdp;
    },
    async applyAnswer(answerSdp, transferId, assetId) {
      this.st.transferId = transferId;
      this.st.assetId = assetId;
      await this.st.pc.setRemoteDescription({ type: 'answer', sdp: answerSdp });
      return 'ok';
    },
    status() {
      const s = this.st;
      return { done: s.done, error: s.error, received: s.received, sha256: s.sha256, pair: s.pair };
    },
    close() {
      if (!this.st) return;
      try { this.st.dc.close(); } catch (_) {}
      try { this.st.pc.close(); } catch (_) {}
      this.st = null;
    },
  };
  return 'ok';
})();
"""


class AudioSenderUnitTests(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls._tmp = tempfile.TemporaryDirectory(prefix='lyra-audio-unit-')
    cls.tmp_path = Path(cls._tmp.name)
    cls.m4a_path = cls.tmp_path / 'seed373_short.m4a'
    cls.fixture_info = gf.generate_fixture(cls.m4a_path, short=True)
    cls.valid_bytes = cls.m4a_path.read_bytes()

  @classmethod
  def tearDownClass(cls):
    cls._tmp.cleanup()

  def test_mp4_validate_positive_and_moov_at_end(self):
    meta = validate_mp4(self.valid_bytes)
    self.assertEqual(meta['mime'], 'audio/mp4')
    self.assertEqual(meta['codec'], 'mp4a.40.2')
    self.assertEqual(meta['size'], len(self.valid_bytes))
    self.assertGreater(meta['duration_ms'], 4000)
    self.assertEqual(meta['sample_rate'], 48000)
    self.assertEqual(meta['channels'], 2)

    moov_end = gf.make_moov_at_end(self.valid_bytes)
    meta2 = validate_mp4(moov_end)
    self.assertEqual(meta2['duration_ms'], meta['duration_ms'])
    self.assertEqual(meta2['sample_count'], meta['sample_count'])

  def test_mp4_validate_all_negative_fixtures(self):
    negatives = {
      'truncated': gf.make_truncated(self.valid_bytes),
      'corrupted_box_length': gf.make_corrupted_box_length(self.valid_bytes),
      'video_track': gf.make_video_track(self.valid_bytes),
      'external_dref': gf.make_external_dref(self.valid_bytes),
      'encrypted_enca': gf.make_encrypted_enca(self.valid_bytes),
      'mime_mismatched': gf.make_mime_mismatched(),
      'oversized': gf.make_oversized_stream(),
    }
    for name, sample in negatives.items():
      with self.assertRaises(MP4ValidationError, msg=f'{name} must fail validation'):
        validate_mp4(sample)

  def test_generate_fixture_deterministic_wav_seed373(self):
    w1 = self.tmp_path / 'a.wav'
    w2 = self.tmp_path / 'b.wav'
    gf.write_seed_wav(w1, duration_sec=0.5)
    gf.write_seed_wav(w2, duration_sec=0.5)
    self.assertEqual(w1.read_bytes(), w2.read_bytes())
    self.assertTrue(self.fixture_info['encoder'])
    self.assertEqual(len(self.fixture_info['sha256']), 64)
    self.assertEqual(self.fixture_info['size'], len(self.valid_bytes))

  def test_token_mode_0600_cli_secret_refusal_and_https_check(self):
    tok = 'lywb_' + ('x' * 43)
    with self.assertRaises(sender_mod.SenderError):
      sender_mod.reject_cli_secrets(['--token', tok])
    with self.assertRaises(sender_mod.SenderError):
      sender_mod.reject_cli_secrets([f'--foo={tok}'])
    with self.assertRaises(sender_mod.SenderError):
      sender_mod.reject_cli_secrets(['--password', 'abc'])
    with self.assertRaises(sender_mod.SenderError):
      sender_mod.validate_server_url('http://public.example.com')
    self.assertEqual(sender_mod.validate_server_url('https://lyra.example.com/'), 'https://lyra.example.com')
    self.assertEqual(sender_mod.validate_server_url('http://127.0.0.1:8740'), 'http://127.0.0.1:8740')

    tf = self.tmp_path / 'bot.tok'
    tf.write_text(tok + '\n', encoding='utf-8')
    if os.name != 'nt':
      os.chmod(tf, 0o644)
      with self.assertRaises(sender_mod.SenderError):
        sender_mod.load_token(token_file=tf)
      os.chmod(tf, 0o640)
      with self.assertRaises(sender_mod.SenderError):
        sender_mod.load_token(token_file=tf)
      os.chmod(tf, 0o600)
    self.assertEqual(sender_mod.load_token(token_file=tf), tok)
    self.assertEqual(sender_mod.load_token(env={'LYRA_WIDGET_BOT_TOKEN': tok}), tok)
    old_stdin = sys.stdin
    try:
      sys.stdin = io.StringIO(tok + '\n')
      self.assertEqual(sender_mod.load_token(token_stdin=True), tok)
    finally:
      sys.stdin = old_stdin

  def test_file_guard_binary_mode_preserves_0x1a_and_crlf(self):
    payload = b'BIN\x1a\r\n' + (b'\x1a\r\nDATA\x00' * 4000)
    free_box = struct.pack('>I4s', 8 + len(payload), b'free') + payload
    expected = self.valid_bytes + free_box
    p = self.tmp_path / 'ctrl_z_crlf.m4a'
    p.write_bytes(expected)
    guard = sender_mod.FileGuard(p)
    try:
      collected = bytearray()
      for off, chunk in guard.iter_chunks():
        self.assertEqual(off, len(collected))
        collected.extend(chunk)
      self.assertEqual(bytes(collected), expected)
      self.assertEqual(guard.sha256, hashlib.sha256(expected).hexdigest())
      self.assertEqual(guard._seek_read(0, len(expected)), expected)
    finally:
      guard.close()

  def test_file_guard_detects_mid_transfer_modification_and_replacement(self):
    p = self.tmp_path / 'mut.m4a'
    p.write_bytes(self.valid_bytes)
    guard = sender_mod.FileGuard(p)
    try:
      if os.name == 'nt':
        # Windows FILE_SHARE_READ denies write and delete/replace while pinned.
        with self.assertRaises(PermissionError):
          open(p, 'r+b').close()
        alt = self.tmp_path / 'alt_win.m4a'
        alt.write_bytes(self.valid_bytes)
        with self.assertRaises(PermissionError):
          os.replace(alt, p)
      else:
        orig_st = os.stat(p)
        it = guard.iter_chunks(chunk_size=1024)
        first_off, first_chunk = next(it)
        self.assertEqual(first_off, 0)
        self.assertEqual(first_chunk, self.valid_bytes[:1024])
        # Same-size in-place overwrite with restored mtime/atime must still fail before yielding.
        with open(p, 'r+b') as fh:
          fh.seek(2048)
          fh.write(b'XXXX')
        os.utime(p, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
        with self.assertRaises(sender_mod.FileModifiedError):
          list(it)
    finally:
      guard.close()

    # Pure content-only mutation with stat signature bypassed must fail via per-chunk SHA-256 BEFORE yielding.
    if os.name != 'nt':
      p_hash = self.tmp_path / 'mut_hash.m4a'
      p_hash.write_bytes(self.valid_bytes)
      guard_h = sender_mod.FileGuard(p_hash)
      try:
        orig_check = guard_h._check_unchanged
        guard_h._check_unchanged = lambda: None
        with open(p_hash, 'r+b') as fh:
          fh.seek(0)
          fh.write(b'ZZZZ')
        with self.assertRaisesRegex(sender_mod.FileModifiedError, 'SHA-256'):
          next(guard_h.iter_chunks(chunk_size=1024))
        guard_h._check_unchanged = orig_check
      finally:
        guard_h.close()

      # Replace file via rename mid-transfer (POSIX).
      p2 = self.tmp_path / 'rep.m4a'
      p2.write_bytes(self.valid_bytes)
      guard2 = sender_mod.FileGuard(p2)
      try:
        it2 = guard2.iter_chunks(chunk_size=1024)
        next(it2)
        alt = self.tmp_path / 'alt.m4a'
        alt.write_bytes(self.valid_bytes)
        os.replace(alt, p2)
        with self.assertRaises(sender_mod.FileModifiedError):
          next(it2)
      finally:
        guard2.close()
    else:
      # Cross-platform per-chunk SHA-256 check via injected corrupted _chunk_hashes entry.
      p_w = self.tmp_path / 'mut_win_hash.m4a'
      p_w.write_bytes(self.valid_bytes)
      guard_w = sender_mod.FileGuard(p_w)
      try:
        guard_w._chunk_hashes[0] = b'\x00' * 32
        with self.assertRaisesRegex(sender_mod.FileModifiedError, 'SHA-256'):
          next(guard_w.iter_chunks())
      finally:
        guard_w.close()

  def test_lya1_framing_unacked_window_and_relay_rejection(self):
    self.assertEqual(sender_mod.CHUNK_SIZE, 16368)
    self.assertEqual(len(sender_mod.pack_data_frame(0, 0, b'x' * sender_mod.CHUNK_SIZE)), 16384)
    payload = b'abcdef0123456789'
    frame = sender_mod.pack_data_frame(3, 49152, payload)
    self.assertEqual(len(frame), 16 + len(payload))
    seq, offset, data = sender_mod.unpack_data_frame(frame)
    self.assertEqual((seq, offset, data), (3, 49152, payload))
    with self.assertRaises(ValueError):
      sender_mod.unpack_data_frame(b'BAD!' + frame[4:])
    with self.assertRaises(ValueError):
      sender_mod.pack_data_frame(0, 0, b'x' * (sender_mod.CHUNK_SIZE + 1))

    win = sender_mod.UnackedWindow(cap=sender_mod.UNACKED_CAP_BYTES)
    self.assertTrue(win.can_send(sender_mod.CHUNK_SIZE))
    win.mark_sent(sender_mod.UNACKED_CAP_BYTES)
    self.assertFalse(win.can_send(1))
    win.apply_ack(512 * 1024)
    self.assertTrue(win.can_send(512 * 1024))
    with self.assertRaises(sender_mod.SenderError):
      win.apply_ack(1024)

    self.assertEqual(sender_mod.validate_selected_pair({'localType': 'host', 'remoteType': 'host'}), ('host', 'host'))
    for bad_pair in (
      {'localType': 'relay', 'remoteType': 'host'},
      {'localType': 'host', 'remoteType': 'relay'},
      {'localType': 'unknown', 'remoteType': 'host'},
      None,
    ):
      with self.assertRaises(sender_mod.SenderError):
        sender_mod.validate_selected_pair(bad_pair)
    with self.assertRaises(sender_mod.SenderError):
      sender_mod.validate_ice_servers_no_turn([{'urls': ['turn:relay.example.com:3478']}])

  def test_control_schema_v1_validation(self):
    sender = object.__new__(sender_mod.LyraAudioSender)
    win = sender_mod.UnackedWindow(cap=sender_mod.UNACKED_CAP_BYTES)
    win.mark_sent(32736)
    tid = 'tx-373-v1'
    for bad_msg in (
      None,
      {'type': 'ACK', 'v': 2, 'transfer_id': tid, 'ack_bytes': 16368, 'ack_seq': 0},
      {'type': 'ACK', 'v': True, 'transfer_id': tid, 'ack_bytes': 16368, 'ack_seq': 0},
      {'type': 'ACK', 'v': 1, 'transfer_id': 'wrong', 'ack_bytes': 16368, 'ack_seq': 0},
      {'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': True, 'ack_seq': 0},
      {'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 16368, 'ack_seq': True},
      {'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 16368, 'ack_seq': -1},
      {'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 16368, 'ack_seq': 2},
      {'type': 'ACK', 'v': 1, 'transfer_id': tid, 'bytes': 16368},
    ):
      with self.assertRaises(sender_mod.SenderError, msg=f'expected reject for {bad_msg!r}'):
        sender._handle_control(bad_msg, win, tid, chunk_count=2)

    self.assertEqual(
      sender._handle_control({'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 16368, 'ack_seq': 0}, win, tid, chunk_count=2),
      'ACK',
    )
    self.assertEqual((win.acked, win.acked_seq), (16368, 0))
    with self.assertRaises(sender_mod.SenderError):
      sender._handle_control({'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 32736, 'ack_seq': 0}, win, tid, chunk_count=2)
    win.mark_sent(16368)
    self.assertEqual(
      sender._handle_control({'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 32736, 'ack_seq': 1}, win, tid, chunk_count=3),
      'ACK',
    )
    with self.assertRaises(sender_mod.SenderError):
      sender._handle_control({'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 49104, 'ack_seq': 0}, win, tid, chunk_count=3)
    for abort_type in ('CANCEL', 'ERROR'):
      with self.assertRaisesRegex(sender_mod.SenderError, 'receiver aborted transfer'):
        sender._handle_control({'type': abort_type, 'v': 1, 'transfer_id': tid, 'reason': 'user_cancel'}, win, tid, chunk_count=3)

  def test_setup_batch_and_post_verify_pair_aborts_send_zero_data(self):
    tid = 'tx-373-r2'
    sid = 'sess-373-r2'
    asset_id = 1
    ready = json.dumps({'type': 'READY', 'v': 1, 'transfer_id': tid, 'asset_id': asset_id})
    accept = json.dumps({'type': 'ACCEPT', 'v': 1, 'transfer_id': tid, 'asset_id': asset_id})

    class FakeCDP:
      def __init__(self, polls):
        self._polls = list(polls)
        self.send_binary_calls = 0
        self.closed_sids = []
        self.controls = []

      def eval_js(self, expr, timeout=25.0):  # noqa: ARG002
        if expr.startswith('window.__lyraSender.acceptOffer('):
          return 'v=0\r\n'
        if expr.startswith('window.__lyraSender.waitOpen('):
          return True
        if expr.startswith('window.__lyraSender.verifyPair('):
          return {'localType': 'host', 'remoteType': 'host'}
        if expr.startswith('window.__lyraSender.pollMessages('):
          return self._polls.pop(0) if self._polls else {'closed': False, 'msgs': []}
        if expr.startswith('window.__lyraSender.sendControl('):
          self.controls.append(expr)
          return None
        if expr.startswith('window.__lyraSender.sendBinary('):
          self.send_binary_calls += 1
          raise AssertionError('unexpected sendBinary after abort')
        if expr.startswith('window.__lyraSender.close('):
          self.closed_sids.append(expr)
          return None
        raise AssertionError(f'unexpected CDP expr: {expr}')

      def close(self):
        pass

    cases = [
      (
        'setup_accept_then_cancel',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept, json.dumps({'type': 'CANCEL', 'v': 1, 'transfer_id': tid, 'reason': 'user_cancel'})]},
        ],
        'receiver aborted transfer: user_cancel',
      ),
      (
        'setup_accept_then_error',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept, json.dumps({'type': 'ERROR', 'v': 1, 'transfer_id': tid, 'reason': 'peer_err'})]},
        ],
        'receiver aborted transfer: peer_err',
      ),
      (
        'setup_duplicate_accept',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept, accept]},
        ],
        'unexpected duplicate ACCEPT',
      ),
      (
        'setup_accept_then_ack',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept, json.dumps({'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_bytes': 0, 'ack_seq': 0})]},
        ],
        'unexpected control message during setup: ACK',
      ),
      (
        'setup_accept_then_verified',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept, json.dumps({'type': 'VERIFIED', 'v': 1, 'transfer_id': tid, 'asset_id': asset_id, 'sha256': '0' * 64, 'size': 1})]},
        ],
        'unexpected control message during setup: VERIFIED',
      ),
      (
        'setup_accept_before_ready',
        [
          {'closed': False, 'msgs': [accept]},
        ],
        'unexpected ACCEPT before READY',
      ),
      (
        'post_verify_pair_cancel_with_closed',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept]},
          {'closed': True, 'msgs': [json.dumps({'type': 'CANCEL', 'v': 1, 'transfer_id': tid, 'reason': 'pair_cancel'})]},
        ],
        'receiver aborted transfer: pair_cancel',
      ),
      (
        'post_verify_pair_error',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept]},
          {'closed': False, 'msgs': [json.dumps({'type': 'ERROR', 'v': 1, 'transfer_id': tid, 'reason': 'pair_err'})]},
        ],
        'receiver aborted transfer: pair_err',
      ),
      (
        'post_verify_pair_closed',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept]},
          {'closed': True, 'msgs': []},
        ],
        'datachannel closed before transfer',
      ),
      (
        'post_verify_pair_error_flag',
        [
          {'closed': False, 'msgs': [ready]},
          {'closed': False, 'msgs': [accept]},
          {'closed': False, 'msgs': [], 'pairError': 'relay detected'},
        ],
        'relay detected',
      ),
    ]

    for name, polls, expected_re in cases:
      with self.subTest(case=name):
        sender = sender_mod.LyraAudioSender(
          server_url='http://127.0.0.1:8740',
          widget_id=1,
          file_path=self.m4a_path,
          token='lywb_' + ('x' * 43),
          title='R2 Abort Test',
          revoke_on_exit=False,
        )
        sender.asset_id = asset_id
        fake_cdp = FakeCDP(polls)
        sender.cdp = fake_cdp
        signals = []

        def fake_call(method, path, body=None, timeout=35.0):  # noqa: ARG001
          signals.append((method, path, body))
          return 200, {}

        sender.client.call = fake_call
        try:
          with self.assertRaisesRegex(sender_mod.SenderError, expected_re):
            sender.serve_session({
              'session_id': sid,
              'transfer_id': tid,
              'asset_id': asset_id,
              'ice_servers': [],
              'offer_sdp': 'v=0\r\n',
              'viewer_dtls_fingerprint': 'sha-256 ' + ':'.join(f'{i:02x}' for i in range(32)),
            })
        finally:
          sender.close()

        self.assertEqual(fake_cdp.send_binary_calls, 0, name)
        self.assertEqual(len(fake_cdp.closed_sids), 1, name)
        self.assertTrue(
          any(s[2] and s[2].get('type') == 'cancel' for s in signals),
          f'{name}: expected cancel signal, got {signals!r}',
        )

  def test_cdp_browser_args_sandbox_mdns_and_multiblock_partial_ack(self):
    args = sender_mod.CDPSession.build_browser_args('/usr/bin/chrome', '/tmp/ephemeral-prof')
    joined = ' '.join(args)
    for required in (
      '--headless=new',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-extensions',
      '--disable-background-networking',
      '--disable-sync',
      '--remote-debugging-port=0',
      '--remote-debugging-address=127.0.0.1',
      '--user-data-dir=/tmp/ephemeral-prof',
    ):
      self.assertIn(required, args)
    for forbidden in ('--no-sandbox', '--disable-setuid-sandbox', 'WebRtcHideLocalIpsWithMdns'):
      self.assertNotIn(forbidden, joined)

    # Multi-block > 4 MiB transfer with a non-512KiB-aligned final partial block.
    total = (4 * 1024 * 1024) + (123 * 1024) + 777
    win = sender_mod.UnackedWindow(cap=sender_mod.UNACKED_CAP_BYTES)
    sent = 0
    while sent < total:
      want = min(sender_mod.CHUNK_SIZE, total - sent)
      if not win.can_send(want):
        # Must block before exceeding the 4 MiB unacked cap (256 * 16368 B = 4190208 B) until ACK arrives.
        expected_block = (sender_mod.UNACKED_CAP_BYTES // sender_mod.CHUNK_SIZE) * sender_mod.CHUNK_SIZE
        self.assertEqual(win.sent - win.acked, expected_block)
        self.assertGreater((win.sent - win.acked) + want, sender_mod.UNACKED_CAP_BYTES)
        win.apply_ack(win.acked + sender_mod.ACK_INTERVAL)
        self.assertTrue(win.can_send(want))
      win.mark_sent(want)
      sent += want
    self.assertEqual(win.sent, total)
    self.assertLess(win.acked, total)
    win.apply_ack(total)
    self.assertEqual(win.acked, total)
    self.assertEqual(win.sent - win.acked, 0)

  def test_cdp_env_isolation_and_checked_profile_cleanup(self):
    sample_env = {
      'PATH': '/usr/bin',
      'HOME': '/tmp/h',
      'TEMP': '/tmp',
      'SystemRoot': 'C:\\Windows',
      'LYRA_WIDGET_BOT_TOKEN': 'lywb_' + ('z' * 43),
      'LYRA_OTHER': 'secret',
      'lyra_lower': 'secret',
      'OPENAI_API_KEY': 'not-allowed',
    }
    posix_env = sender_mod.CDPSession.build_browser_env(sample_env, is_windows=False)
    self.assertEqual(posix_env, {'PATH': '/usr/bin', 'HOME': '/tmp/h', 'TEMP': '/tmp'})
    win_env = sender_mod.CDPSession.build_browser_env(sample_env, is_windows=True)
    self.assertEqual(win_env, {'PATH': '/usr/bin', 'TEMP': '/tmp', 'SystemRoot': 'C:\\Windows'})

    # Normal launch & close with LYRA_WIDGET_BOT_TOKEN present in parent environment.
    with mock.patch.dict(os.environ, {'LYRA_WIDGET_BOT_TOKEN': 'lywb_' + ('z' * 43)}):
      cdp = sender_mod.CDPSession()
      prof = cdp.profile
      self.assertTrue(os.path.isdir(prof))
      cdp.close()
      self.assertFalse(os.path.exists(prof))

    # Post-Popen startup failure must kill the process and remove the profile directory.
    created_profs = []
    orig_mkdtemp = tempfile.mkdtemp
    def track_mkdtemp(*a, **kw):
      d = orig_mkdtemp(*a, **kw)
      created_profs.append(d)
      return d
    with mock.patch.object(tempfile, 'mkdtemp', side_effect=track_mkdtemp), \
         mock.patch.object(sender_mod.CDPSession, '_wait_port_file', side_effect=sender_mod.SenderError('boom')):
      with self.assertRaisesRegex(sender_mod.SenderError, 'boom'):
        sender_mod.CDPSession()
    self.assertEqual(len(created_profs), 1)
    self.assertFalse(os.path.exists(created_profs[0]))

    # Popen launch failure must also remove the created profile directory.
    created_profs.clear()
    with mock.patch.object(tempfile, 'mkdtemp', side_effect=track_mkdtemp), \
         mock.patch.object(subprocess, 'Popen', side_effect=OSError('exec_failed')):
      with self.assertRaises(OSError):
        sender_mod.CDPSession()
    self.assertEqual(len(created_profs), 1)
    self.assertFalse(os.path.exists(created_profs[0]))

    # Persistent rmtree failure must raise SenderError instead of being silently swallowed.
    stuck = self.tmp_path / 'stuck_prof'
    stuck.mkdir()
    with mock.patch.object(sender_mod.shutil, 'rmtree', side_effect=OSError('busy')):
      with self.assertRaisesRegex(sender_mod.SenderError, 'failed to remove ephemeral browser profile'):
        sender_mod._remove_profile_dir(str(stuck), timeout=0.2)

  def test_ice_pair_gating_and_single_reliable_ordered_channel(self):
    fp = 'sha-256 ' + ':'.join(f'{i:02x}' for i in range(32))
    dummy_sdp = f'v=0\r\na=fingerprint:{fp}\r\n'
    with sender_mod.CDPSession() as cdp:
      result = cdp.eval_js(
        f"""(async () => {{
          const bootstrap = {json.dumps(sender_mod._SENDER_BOOTSTRAP_JS)};
          const fp = {json.dumps(fp)};
          const offer = {json.dumps(dummy_sdp)};
          const makeStats = (pair) => {{
            const m = new Map();
            if (pair) {{
              m.set('t', {{ id: 't', type: 'transport', selectedCandidatePairId: 'cp' }});
              m.set('cp', {{ id: 'cp', type: 'candidate-pair', localCandidateId: 'l', remoteCandidateId: 'r' }});
              m.set('l', {{ id: 'l', type: 'local-candidate', candidateType: pair.localType }});
              m.set('r', {{ id: 'r', type: 'remote-candidate', candidateType: pair.remoteType }});
            }}
            return m;
          }};
          const makeMock = (statsFn) => {{
            class FakeTarget {{
              constructor() {{ this._ls = new Map(); }}
              addEventListener(t, fn) {{
                if (!this._ls.has(t)) this._ls.set(t, []);
                this._ls.get(t).push(fn);
              }}
              removeEventListener(t, fn) {{
                const arr = this._ls.get(t);
                if (!arr) return;
                const i = arr.indexOf(fn);
                if (i >= 0) arr.splice(i, 1);
              }}
              dispatch(t) {{
                for (const fn of (this._ls.get(t) || []).slice()) fn();
              }}
            }}
            class FakeDC extends FakeTarget {{
              constructor(opts) {{
                super();
                this.label = opts.label ?? 'lyra-audio-v1';
                this.ordered = opts.ordered ?? true;
                this.maxRetransmits = opts.maxRetransmits ?? null;
                this.maxPacketLifeTime = opts.maxPacketLifeTime ?? null;
                this.readyState = 'open';
                this.bufferedAmount = opts.bufferedAmount ?? 0;
                this.sent = 0;
                this.closed = false;
              }}
              send() {{ this.sent += 1; }}
              close() {{ this.closed = true; this.readyState = 'closed'; }}
            }}
            let lastPc = null;
            class FakePC extends FakeTarget {{
              constructor() {{
                super();
                this.iceGatheringState = 'complete';
                this.connectionState = 'connected';
                this.iceConnectionState = 'connected';
                this.localDescription = {{ sdp: offer }};
                this.iceTransport = new FakeTarget();
                this.sctp = {{ transport: {{ iceTransport: this.iceTransport }} }};
                this.closed = false;
                lastPc = this;
              }}
              async setRemoteDescription() {{}}
              async createAnswer() {{ return {{ type: 'answer', sdp: offer }}; }}
              async setLocalDescription() {{}}
              async getStats() {{ return statsFn(this); }}
              close() {{ this.closed = true; this.connectionState = 'closed'; }}
            }}
            return {{ FakePC, FakeDC, getLast: () => lastPc }};
          }};

          const resetWith = (mockEnv) => {{
            delete window.__lyraSender;
            window.RTCPeerConnection = mockEnv.FakePC;
            (0, eval)(bootstrap);
          }};

          // 1. Reject unordered, maxRetransmits, maxPacketLifeTime, and duplicate channel.
          const rejects = [];
          for (const badOpts of [
            {{ ordered: false }},
            {{ maxRetransmits: 0 }},
            {{ maxPacketLifeTime: 50 }},
          ]) {{
            const env = makeMock(() => makeStats({{ localType: 'host', remoteType: 'host' }}));
            resetWith(env);
            await window.__lyraSender.acceptOffer('bad', offer, fp, []);
            const dc = new env.FakeDC(badOpts);
            env.getLast().ondatachannel({{ channel: dc }});
            const pm = window.__lyraSender.pollMessages('bad');
            rejects.push({{ closed: pm.closed, hasErr: Boolean(pm.pairError), dcClosed: dc.closed }});
          }}
          {{
            const env = makeMock(() => makeStats({{ localType: 'host', remoteType: 'host' }}));
            resetWith(env);
            await window.__lyraSender.acceptOffer('dup', offer, fp, []);
            const dc1 = new env.FakeDC({{}});
            const dc2 = new env.FakeDC({{}});
            env.getLast().ondatachannel({{ channel: dc1 }});
            env.getLast().ondatachannel({{ channel: dc2 }});
            const pm = window.__lyraSender.pollMessages('dup');
            rejects.push({{ closed: pm.closed, hasErr: Boolean(pm.pairError), dcClosed: dc1.closed && dc2.closed }});
          }}

          // 2. Pause sendBinary during pending pair revalidation; abort with 0 sends on relay.
          let releaseRelay;
          let holdRelay = false;
          const envRelay = makeMock(() => {{
            if (!holdRelay) return makeStats({{ localType: 'host', remoteType: 'host' }});
            return new Promise((r) => {{ releaseRelay = () => r(makeStats({{ localType: 'relay', remoteType: 'host' }})); }});
          }});
          resetWith(envRelay);
          await window.__lyraSender.acceptOffer('rel', offer, fp, []);
          const dcRel = new envRelay.FakeDC({{}});
          envRelay.getLast().ondatachannel({{ channel: dcRel }});
          await window.__lyraSender.verifyPair('rel', 1000);
          holdRelay = true;
          envRelay.getLast().iceTransport.dispatch('selectedcandidatepairchange');
          const sendPromise = window.__lyraSender.sendBinary('rel', btoa('abc'), 1000);
          await new Promise((r) => setTimeout(r, 20));
          const sentWhilePending = dcRel.sent;
          releaseRelay();
          let relayRejected = false;
          try {{ await sendPromise; }} catch (_) {{ relayRejected = true; }}

          // 3. Re-validate after bufferedamountlow wait; abort with 0 sends if pair flips to relay.
          let curPair = {{ localType: 'host', remoteType: 'host' }};
          const envBp = makeMock(() => makeStats(curPair));
          resetWith(envBp);
          await window.__lyraSender.acceptOffer('bp', offer, fp, []);
          const dcBp = new envBp.FakeDC({{ bufferedAmount: 2097152 }});
          envBp.getLast().ondatachannel({{ channel: dcBp }});
          await window.__lyraSender.verifyPair('bp', 1000);
          const bpSend = window.__lyraSender.sendBinary('bp', btoa('xyz'), 1000);
          await new Promise((r) => setTimeout(r, 20));
          curPair = {{ localType: 'relay', remoteType: 'host' }};
          envBp.getLast().iceTransport.dispatch('selectedcandidatepairchange');
          dcBp.bufferedAmount = 0;
          dcBp.dispatch('bufferedamountlow');
          let bpRejected = false;
          try {{ await bpSend; }} catch (_) {{ bpRejected = true; }}

          // 4. Bounded retry succeeds when initial stats return null twice, then host/host on attempt 3.
          let nullCount = 0;
          const envRetry = makeMock(() => {{
            nullCount += 1;
            return nullCount < 3 ? makeStats(null) : makeStats({{ localType: 'host', remoteType: 'host' }});
          }});
          resetWith(envRetry);
          await window.__lyraSender.acceptOffer('retry', offer, fp, []);
          const dcRetry = new envRetry.FakeDC({{}});
          envRetry.getLast().ondatachannel({{ channel: dcRetry }});
          const retryPair = await window.__lyraSender.verifyPair('retry', 2000);

          // 5. Missing stats forever fails closed with 0 sends.
          const envNull = makeMock(() => makeStats(null));
          resetWith(envNull);
          await window.__lyraSender.acceptOffer('miss', offer, fp, []);
          const dcNull = new envNull.FakeDC({{}});
          envNull.getLast().ondatachannel({{ channel: dcNull }});
          let missRejected = false;
          try {{ await window.__lyraSender.sendBinary('miss', btoa('no'), 250); }} catch (_) {{ missRejected = true; }}

          // 6. Silent missing/null and relay stats during backpressure wait WITHOUT selectedcandidatepairchange event.
          const silentBpCases = [];
          for (const flippedPair of [null, {{ localType: 'relay', remoteType: 'host' }}]) {{
            let bpPair = {{ localType: 'host', remoteType: 'host' }};
            const envSilent = makeMock(() => makeStats(bpPair));
            resetWith(envSilent);
            await window.__lyraSender.acceptOffer('silent', offer, fp, []);
            const dcSilent = new envSilent.FakeDC({{ bufferedAmount: 2097152 }});
            envSilent.getLast().ondatachannel({{ channel: dcSilent }});
            await window.__lyraSender.verifyPair('silent', 1000);
            const silentSend = window.__lyraSender.sendBinary('silent', btoa('silent'), 250);
            await new Promise((r) => setTimeout(r, 20));
            bpPair = flippedPair;
            dcSilent.bufferedAmount = 0;
            dcSilent.dispatch('bufferedamountlow');
            let rejected = false;
            try {{ await silentSend; }} catch (_) {{ rejected = true; }}
            silentBpCases.push({{ rejected, sent: dcSilent.sent }});
          }}

          return {{
            rejects,
            sentWhilePending,
            relayRejected,
            relaySent: dcRel.sent,
            bpRejected,
            bpSent: dcBp.sent,
            retryPair,
            missRejected,
            missSent: dcNull.sent,
            silentBpCases,
          }};
        }})()""",
        timeout=15.0,
      )
      for item in result['rejects']:
        self.assertTrue(item['closed'] and item['hasErr'] and item['dcClosed'], item)
      self.assertEqual((result['sentWhilePending'], result['relayRejected'], result['relaySent']), (0, True, 0))
      self.assertEqual((result['bpRejected'], result['bpSent']), (True, 0))
      self.assertEqual(result['retryPair'], {'localType': 'host', 'remoteType': 'host'})
      self.assertEqual((result['missRejected'], result['missSent']), (True, 0))
      for item in result['silentBpCases']:
        self.assertEqual((item['rejected'], item['sent']), (True, 0), item)

  def test_task388_relay_pinning_caps_header_offer_and_pair_validation(self):
    relay_v4 = '93.184.216.34'
    relay_alt = '93.184.216.35'
    relay_v6 = '2606:2800:220:1:248:1893:25c8:1946'
    priv_a = str(ipaddress.IPv4Address((10 << 24) | 1))
    priv_cgnat = str(ipaddress.IPv4Address((100 << 24) | (64 << 16) | 1))

    # RFC 9637 (3fff::/20), RFC 9602 (5f00::/16), outside 2000::/3, IPv4-mapped all rejected.
    self.assertTrue(sender_mod.is_public_unicast_ip(relay_v4))
    self.assertTrue(sender_mod.is_public_unicast_ip(relay_v6))
    for bad in ('3fff::1', '5f00::1', '8000::1', '1000::1', f'::ffff:{relay_v4}', priv_a, priv_cgnat, '127.0.0.1'):
      self.assertFalse(sender_mod.is_public_unicast_ip(bad), bad)
      with self.assertRaises(sender_mod.SenderError):
        sender_mod.parse_allowed_relay_ips([bad], allow_loopback=False)
    self.assertEqual(sender_mod.parse_allowed_relay_ips(f'{relay_v4}, {relay_v6}'), (relay_v4, relay_v6))

    fp = 'sha-256 ' + ':'.join(f'{i:02x}' for i in range(32))
    good_relay_offer = (
      'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
      'm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\n'
      f'a=candidate:r1 1 udp 16777215 {relay_v4} 61005 typ relay raddr 0.0.0.0 rport 0\r\n'
      f'a=fingerprint:{fp}\r\na=setup:actpass\r\na=mid:0\r\na=sctp-port:5000\r\n'
    )

    # Default sender (empty allow_relay_ips) omits X-Lyra-Audio-Caps and rejects relay with relay_not_configured.
    s_default = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='NoRelay', revoke_on_exit=False,
    )
    s_default.asset_id = 7
    self.assertIsNone(s_default._claim_headers())
    posted = []
    s_default.client.call = lambda m, p, b=None, timeout=35.0: (posted.append((m, p, b)) or (200, {}))
    try:
      res = s_default.serve_session({
        'session_id': 'sid_norelay_0123456789', 'transfer_id': 'tid_nr', 'asset_id': 7,
        'mode': 'relay_fallback', 'ice_servers': [], 'offer_sdp': good_relay_offer,
        'viewer_dtls_fingerprint': fp, 'allowed_relay_ips': [relay_v4],
        'relay_port_min': 61000, 'relay_port_max': 61031,
      })
      self.assertEqual(res, {'outcome': 'rejected', 'reason': 'relay_not_configured', 'bytes': 0})
      self.assertEqual(posted[-1][2], {'type': 'reject', 'reason': 'relay_not_configured'})
      self.assertIsNone(s_default.cdp)
    finally:
      s_default.close()

    # Pinned sender advertises X-Lyra-Audio-Caps: relay_fallback_v1, rejects unpinned IP & non-zero raddr & TURN creds.
    s_pin = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='PinnedRelay', revoke_on_exit=False,
      allow_relay_ips=[relay_v4],
    )
    s_pin.asset_id = 7
    self.assertEqual(s_pin._claim_headers(), {'X-Lyra-Audio-Caps': 'relay_fallback_v1'})
    posted2 = []
    s_pin.client.call = lambda m, p, b=None, timeout=35.0: (posted2.append((m, p, b)) or (200, {}))
    try:
      # Unpinned relay IP in offer -> relay_ip_disallowed.
      bad_ip_offer = good_relay_offer.replace(relay_v4, relay_alt)
      r_bad = s_pin.serve_session({
        'session_id': 'sid_badip_0123456789', 'transfer_id': 'tid_bi', 'asset_id': 7,
        'mode': 'relay_fallback', 'ice_servers': [], 'offer_sdp': bad_ip_offer,
        'viewer_dtls_fingerprint': fp, 'allowed_relay_ips': [relay_alt],
        'relay_port_min': 61000, 'relay_port_max': 61031,
      })
      self.assertEqual(r_bad['reason'], 'relay_ip_disallowed')
      self.assertEqual(posted2[-1][2], {'type': 'reject', 'reason': 'relay_ip_disallowed'})

      # Non-zero raddr in offer -> relay_ip_disallowed.
      bad_raddr = good_relay_offer.replace('raddr 0.0.0.0', f'raddr {relay_v4}')
      r_ra = s_pin.serve_session({
        'session_id': 'sid_badra_0123456789', 'transfer_id': 'tid_ra', 'asset_id': 7,
        'mode': 'relay_fallback', 'ice_servers': [], 'offer_sdp': bad_raddr,
        'viewer_dtls_fingerprint': fp, 'allowed_relay_ips': [relay_v4],
        'relay_port_min': 61000, 'relay_port_max': 61031,
      })
      self.assertEqual(r_ra['reason'], 'relay_ip_disallowed')

      # Sender MUST still refuse TURN entries in ice_servers even in relay_fallback mode.
      with self.assertRaisesRegex(sender_mod.SenderError, 'TURN|credential'):
        s_pin.serve_session({
          'session_id': 'sid_turn_0123456789', 'transfer_id': 'tid_tn', 'asset_id': 7,
          'mode': 'relay_fallback',
          'ice_servers': [{'urls': ['turn:turn.example.invalid:3479'], 'username': 'u', 'credential': 'c'}],
          'offer_sdp': good_relay_offer, 'viewer_dtls_fingerprint': fp,
          'allowed_relay_ips': [relay_v4], 'relay_port_min': 61000, 'relay_port_max': 61031,
        })
    finally:
      s_pin.close()

    # validate_selected_pair in relay_fallback mode (viewer-only 1-leg).
    self.assertEqual(
      sender_mod.validate_selected_pair(
        {'localType': 'srflx', 'remoteType': 'relay', 'remoteAddress': relay_v4},
        mode='relay_fallback', allowed_relay_ips=(relay_v4,),
      ),
      ('srflx', 'relay'),
    )
    self.assertEqual(
      sender_mod.validate_selected_pair(
        {'localType': 'host', 'remoteType': 'relay', 'remoteAddress': relay_v4},
        mode='relay_fallback', allowed_relay_ips=(relay_v4,),
      ),
      ('host', 'relay'),
    )
    for bad_pair in (
      {'localType': 'relay', 'remoteType': 'relay', 'remoteAddress': relay_v4},
      {'localType': 'host', 'remoteType': 'host', 'remoteAddress': relay_v4},
      {'localType': 'srflx', 'remoteType': 'relay', 'remoteAddress': relay_alt},
      {'localType': 'srflx', 'remoteType': 'relay', 'remoteAddress': f'::ffff:{relay_v4}'},
      {'localType': 'srflx', 'remoteType': 'relay'},
    ):
      with self.subTest(bad_pair=bad_pair):
        with self.assertRaises(sender_mod.SenderError):
          sender_mod.validate_selected_pair(bad_pair, mode='relay_fallback', allowed_relay_ips=(relay_v4,))

  def test_task388_cli_survival_after_failed_direct_in_normal_and_once_modes(self):
    relay_v4 = '93.184.216.34'
    s_direct = {'session_id': 'sid_d1_0123456789abcd', 'transfer_id': 'tid_d1', 'asset_id': 7, 'mode': 'direct'}
    s_relay = {
      'session_id': 'sid_r1_0123456789abcd', 'transfer_id': 'tid_r1', 'asset_id': 7,
      'mode': 'relay_fallback', 'fallback_of': 'tid_d1',
    }

    # 1. Normal mode (once=False): survives failed direct session and claims + verifies relay fallback.
    s1 = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='SurviveNormal', revoke_on_exit=False,
      allow_relay_ips=[relay_v4],
    )
    claim_seq = [[s_direct], [s_relay]]
    claim_hdrs = []
    served = []

    def fake_call_1(method, path, body=None, timeout=35.0, extra_headers=None):  # noqa: ARG001
      if path.endswith('/audio/assets'):
        return 201, {'asset': {'id': 7}}
      if '/audio/claim' in path:
        claim_hdrs.append(extra_headers)
        return 200, {'sessions': claim_seq.pop(0) if claim_seq else []}
      return 200, {}

    def fake_serve_1(sess):
      served.append(sess['mode'])
      if sess['mode'] == 'direct':
        raise sender_mod.SenderError('ice connection failed')
      s1.stop()
      return {'outcome': 'verified', 'mode': 'relay_fallback', 'bytes': 100}

    s1.client.call = fake_call_1
    s1.serve_session = fake_serve_1
    s1.run(once=False)
    self.assertEqual(served, ['direct', 'relay_fallback'])
    self.assertTrue(all(h == {'X-Lyra-Audio-Caps': 'relay_fallback_v1'} for h in claim_hdrs))

    # 2. --once mode (once=True) with relay pin: survives failed direct and finishes on linked relay fallback (exit 0).
    s2 = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='SurviveOnce', revoke_on_exit=False,
      allow_relay_ips=[relay_v4],
    )
    claim_seq2 = [[s_direct], [s_relay]]
    served2 = []

    def fake_call_2(method, path, body=None, timeout=35.0, extra_headers=None):  # noqa: ARG001
      if path.endswith('/audio/assets'):
        return 201, {'asset': {'id': 7}}
      if '/audio/claim' in path:
        return 200, {'sessions': claim_seq2.pop(0) if claim_seq2 else []}
      return 200, {}

    def fake_serve_2(sess):
      served2.append(sess['mode'])
      if sess['mode'] == 'direct':
        raise sender_mod.SenderError('ice connection failed')
      return {'outcome': 'verified', 'mode': 'relay_fallback', 'bytes': 100}

    s2.client.call = fake_call_2
    s2.serve_session = fake_serve_2
    s2.run(once=True)
    self.assertEqual(served2, ['direct', 'relay_fallback'])

    # 3. --once mode grace expiry with no fallback -> raises original direct SenderError.
    s3 = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='OnceTimeout', revoke_on_exit=False,
      allow_relay_ips=[relay_v4],
    )
    s3.fallback_claim_grace_sec = 0.05
    claim_seq3 = [[s_direct]]

    def fake_call_3(method, path, body=None, timeout=35.0, extra_headers=None):  # noqa: ARG001
      if path.endswith('/audio/assets'):
        return 201, {'asset': {'id': 7}}
      if '/audio/claim' in path:
        if not claim_seq3:
          time.sleep(0.03)
          return 200, {'sessions': []}
        return 200, {'sessions': claim_seq3.pop(0)}
      return 200, {}

    s3.client.call = fake_call_3
    s3.serve_session = lambda _sess: (_ for _ in ()).throw(sender_mod.SenderError('ice connection failed'))
    with self.assertRaisesRegex(sender_mod.SenderError, 'ice connection failed'):
      s3.run(once=True)

    # 4. --once mode FileModifiedError exits immediately (never waits for fallback).
    s4 = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='TamperFatal', revoke_on_exit=False,
      allow_relay_ips=[relay_v4],
    )
    claims4 = []

    def fake_call_4(method, path, body=None, timeout=35.0, extra_headers=None):  # noqa: ARG001
      if path.endswith('/audio/assets'):
        return 201, {'asset': {'id': 7}}
      if '/audio/claim' in path:
        claims4.append(1)
        return 200, {'sessions': [s_direct]}
      return 200, {}

    s4.client.call = fake_call_4
    s4.serve_session = lambda _sess: (_ for _ in ()).throw(sender_mod.FileModifiedError('file changed'))
    with self.assertRaises(sender_mod.FileModifiedError):
      s4.run(once=True)
    self.assertEqual(len(claims4), 1)

  def test_task388_cdp_bootstrap_relay_mode_pair_gating(self):
    if not sender_mod.find_browser():
      self.skipTest('No Chrome/Chromium/Edge binary available')
    relay_v4 = '93.184.216.34'
    relay_alt = '93.184.216.35'
    fp = 'sha-256 ' + ':'.join(f'{i:02x}' for i in range(32))
    offer_sdp = f'v=0\r\na=fingerprint:{fp}\r\n'
    with sender_mod.CDPSession() as cdp:
      cdp.eval_js(sender_mod._SENDER_BOOTSTRAP_JS)
      res = cdp.eval_js(
        f"""(async () => {{
          const fp = {json.dumps(fp)};
          const offer = {json.dumps(offer_sdp)};
          let curPair = {{ lt: 'srflx', la: '198.51.101.9', rt: 'relay', ra: {json.dumps(relay_v4)} }};
          let lastPc = null;
          class FakeDC {{
            constructor() {{
              this.label = 'lyra-audio-v1'; this.ordered = true;
              this.maxRetransmits = null; this.maxPacketLifeTime = null;
              this.readyState = 'open'; this.bufferedAmount = 0; this.sent = 0;
              this._ls = {{}};
            }}
            addEventListener(t, fn) {{ (this._ls[t] = this._ls[t] || []).push(fn); }}
            removeEventListener() {{}}
            send() {{ this.sent++; }}
            close() {{ this.readyState = 'closed'; if (this.onclose) this.onclose(); }}
          }}
          class FakePC {{
            constructor() {{
              lastPc = this;
              this.iceGatheringState = 'complete';
              this.iceConnectionState = 'connected';
              this.connectionState = 'connected';
              this.localDescription = {{ type: 'answer', sdp: 'v=0\\r\\na=candidate:1 1 udp 1 198.51.101.9 5000 typ host\\r\\n' }};
              this._iceLs = [];
              this.sctp = {{ transport: {{ iceTransport: {{ addEventListener: (t, fn) => {{ if (t === 'selectedcandidatepairchange') this._iceLs.push(fn); }} }} }} }};
            }}
            addEventListener() {{}}
            removeEventListener() {{}}
            async setRemoteDescription() {{}}
            async createAnswer() {{ return this.localDescription; }}
            async setLocalDescription(a) {{ this.localDescription = a; }}
            async getStats() {{
              return new Map([
                ['t1', {{ type: 'transport', selectedCandidatePairId: 'p1' }}],
                ['p1', {{ type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }}],
                ['l1', {{ type: 'local-candidate', candidateType: curPair.lt, address: curPair.la }}],
                ['r1', {{ type: 'remote-candidate', candidateType: curPair.rt, address: curPair.ra }}],
              ]);
            }}
            firePairChange() {{ this._iceLs.forEach((fn) => fn()); }}
            close() {{ this.connectionState = 'closed'; }}
          }}
          window.RTCPeerConnection = FakePC;

          // 1. Valid 1-leg relay pair (local srflx + remote relay@pinned IP) passes and sends.
          await window.__lyraSender.acceptOffer('rel_ok', offer, fp, [], 'relay_fallback', [{json.dumps(relay_v4)}]);
          const dc1 = new FakeDC();
          lastPc.ondatachannel({{ channel: dc1 }});
          const p1 = await window.__lyraSender.verifyPair('rel_ok', 1000);
          await window.__lyraSender.sendBinary('rel_ok', btoa('ok'), 500);
          const sentOk = dc1.sent;

          // 2. Mid-transfer pair switch to unpinned relay IP MUST abort with zero subsequent frames.
          curPair = {{ lt: 'srflx', la: '198.51.101.9', rt: 'relay', ra: {json.dumps(relay_alt)} }};
          lastPc.firePairChange();
          await new Promise((r) => setTimeout(r, 40));
          let switchedRejected = false;
          try {{ await window.__lyraSender.sendBinary('rel_ok', btoa('bad'), 500); }} catch (_) {{ switchedRejected = true; }}
          const sentAfterSwitch = dc1.sent;
          window.__lyraSender.close('rel_ok');

          // 3. Local relay candidate in relay_fallback mode MUST fail closed.
          curPair = {{ lt: 'relay', la: {json.dumps(relay_v4)}, rt: 'relay', ra: {json.dumps(relay_v4)} }};
          await window.__lyraSender.acceptOffer('rel_bad_loc', offer, fp, [], 'relay_fallback', [{json.dumps(relay_v4)}]);
          const dc2 = new FakeDC();
          lastPc.ondatachannel({{ channel: dc2 }});
          let localRelayRejected = false;
          try {{ await window.__lyraSender.verifyPair('rel_bad_loc', 500); }} catch (_) {{ localRelayRejected = true; }}
          window.__lyraSender.close('rel_bad_loc');

          return {{ p1, sentOk, switchedRejected, sentAfterSwitch, localRelayRejected }};
        }})()""",
        timeout=15.0,
      )
      self.assertEqual(res['p1']['localType'], 'srflx')
      self.assertEqual(res['p1']['remoteType'], 'relay')
      self.assertEqual(res['p1']['remoteAddress'], relay_v4)
      self.assertEqual((res['sentOk'], res['switchedRejected'], res['sentAfterSwitch']), (1, True, 1))
      self.assertTrue(res['localRelayRejected'])

  def test_task388_r2_once_isolation_waitopen_unblock_malformed_json_and_local_pins(self):
    relay_v4 = '93.184.216.34'
    fp = 'sha-256 ' + ':'.join(f'{i:02x}' for i in range(32))

    # 1. Parser rejections: hostname, CIDR, IPv6 zone IDs.
    for bad_pin in ('turn.example.invalid', f'{relay_v4}/32', 'fe80::1%en0', '2606:2800:220:1::1%eth0'):
      with self.subTest(bad_pin=bad_pin):
        with self.assertRaises(sender_mod.SenderError):
          sender_mod.parse_allowed_relay_ips([bad_pin])

    # 2. Local relay pin enforces UDP-only and 61000-61031 EVEN if server passes widened 1..65535.
    base_rel = (
      'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
      'm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\n'
      '{cand}\r\n'
      f'a=fingerprint:{fp}\r\na=setup:actpass\r\na=mid:0\r\na=sctp-port:5000\r\n'
    )
    ok_udp, _ = sender_mod.validate_relay_offer_sdp(
      base_rel.format(cand=f'a=candidate:r1 1 udp 16777215 {relay_v4} 61005 typ relay raddr 0.0.0.0 rport 0'),
      allowed_relay_ips=(relay_v4,), port_min=1, port_max=65535,
    )
    self.assertTrue(ok_udp)
    for bad_cand in (
      f'a=candidate:r1 1 tcp 16777215 {relay_v4} 61005 typ relay raddr 0.0.0.0 rport 0',
      f'a=candidate:r1 1 udp 16777215 {relay_v4} 60999 typ relay raddr 0.0.0.0 rport 0',
      f'a=candidate:r1 1 udp 16777215 {relay_v4} 61032 typ relay raddr 0.0.0.0 rport 0',
    ):
      ok_c, reason_c = sender_mod.validate_relay_offer_sdp(
        base_rel.format(cand=bad_cand), allowed_relay_ips=(relay_v4,), port_min=1, port_max=65535,
      )
      self.assertFalse(ok_c, bad_cand)
      self.assertEqual(reason_c, 'relay_ip_disallowed')

    # 3. Viewer abort text control-char stripping & NEVER classified as ice_failed / dtls_failed.
    s_ctl = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='SanitizeAbort', revoke_on_exit=False,
    )
    try:
      win = sender_mod.UnackedWindow()
      with self.assertRaises(sender_mod.ViewerAbortError) as ctx_ab:
        s_ctl._handle_control({
          'type': 'CANCEL', 'v': 1, 'transfer_id': 'tid_x',
          'reason': 'ice connection failed\r\n\x1b[31mFAKE_LOG',
        }, win, 'tid_x')
      self.assertNotIn('\r', str(ctx_ab.exception))
      self.assertNotIn('\n', str(ctx_ab.exception))
      self.assertNotIn('\x1b', str(ctx_ab.exception))
      self.assertEqual(sender_mod._classify_bot_cancel_reason(ctx_ab.exception), ('cancelled', 'viewer_cancelled'))
    finally:
      s_ctl.close()

    # 4. Must-Fix #5: Malformed DataChannel JSON wrapped into SenderError and survived in run(once=False).
    for bad_raw in ('{not valid json', '[1, 2, 3]', '42', '"just-a-string"'):
      with self.subTest(bad_json=bad_raw):
        with self.assertRaises(sender_mod.SenderError) as ctx_j:
          sender_mod._parse_control_json(bad_raw)
        self.assertEqual(sender_mod._classify_bot_cancel_reason(ctx_j.exception), ('failed', 'protocol_error'))

    class MalformedJsonCDP:
      def __init__(self):
        self.closed = []
      def eval_js(self, expr, timeout=25.0):  # noqa: ARG002
        if 'acceptOffer(' in expr:
          return 'v=0\r\nc=IN IP4 0.0.0.0\r\n'
        if 'waitOpen(' in expr:
          return True
        if 'pollMessages(' in expr:
          return {'closed': False, 'msgs': ['{broken-json']}
        if 'close(' in expr:
          self.closed.append(expr)
          return None
        return None
      def close(self):
        pass

    s_json = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='MalformedJsonSurvive', revoke_on_exit=False,
    )
    s_json.cdp = MalformedJsonCDP()
    s_json_signals = []
    json_claims = [[{
      'session_id': 'sid_badjson_0123456789', 'transfer_id': 'tid_bj', 'asset_id': 7,
      'mode': 'direct', 'ice_servers': [], 'offer_sdp': 'v=0\r\n', 'viewer_dtls_fingerprint': fp,
    }]]

    def fake_json_call(method, path, body=None, timeout=35.0, extra_headers=None):  # noqa: ARG001
      if path.endswith('/audio/assets'):
        return 201, {'asset': {'id': 7}}
      if '/audio/claim' in path:
        if json_claims:
          return 200, {'sessions': json_claims.pop(0)}
        s_json.stop()
        return 200, {'sessions': []}
      if path.endswith('/signal'):
        s_json_signals.append(body)
        return 200, {}
      return 200, {}

    s_json.client.call = fake_json_call
    s_json.run(once=False)  # MUST survive malformed JSON without crashing!
    self.assertTrue(any(b.get('type') == 'cancel' and b.get('reason') == 'protocol_error' for b in s_json_signals))

    # 5. Must-Fix #1: Prompt waitOpen unblock when server reports superseded_by_fallback=True.
    class SlowOpenCDP:
      def __init__(self):
        self.wait_calls = 0
      def eval_js(self, expr, timeout=25.0):  # noqa: ARG002
        if 'acceptOffer(' in expr:
          return 'v=0\r\nc=IN IP4 0.0.0.0\r\n'
        if 'waitOpen(' in expr:
          self.wait_calls += 1
          raise sender_mod.SenderError('WebRTC worker JS error: Error: datachannel open timeout')
        return None
      def close(self):
        pass

    s_unblk = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='UnblockWaitOpen', revoke_on_exit=False,
      allow_relay_ips=[relay_v4],
    )
    s_unblk.asset_id = 7
    s_unblk.cdp = SlowOpenCDP()
    unblk_calls = []

    def fake_unblk_call(method, path, body=None, timeout=35.0, extra_headers=None):  # noqa: ARG001
      unblk_calls.append((method, path, body))
      if method == 'GET' and '/signal?wait=0' in path:
        return 200, {'session_id': 'sid_u1_0123456789abcd', 'status': 'cancelled', 'superseded_by_fallback': True, 'reason': 'ice_timeout'}
      return 200, {}

    s_unblk.client.call = fake_unblk_call
    try:
      with self.assertRaisesRegex(sender_mod.SenderError, 'superseded by fallback'):
        s_unblk.serve_session({
          'session_id': 'sid_u1_0123456789abcd', 'transfer_id': 'tid_u1', 'asset_id': 7,
          'mode': 'direct', 'ice_servers': [], 'offer_sdp': 'v=0\r\n', 'viewer_dtls_fingerprint': fp,
        })
      # Unblocked on the VERY FIRST slice (1 call, NOT 20s!), and skipped redundant cancel POST!
      self.assertEqual(s_unblk.cdp.wait_calls, 1)
      self.assertFalse(any(m == 'POST' and b and b.get('type') == 'cancel' for m, _p, b in unblk_calls))
    finally:
      s_unblk.close()

    # 6. Must-Fix #1: --once linked-fallback isolation across BOTH claim orders AND split batches!
    s_a_dir = {'session_id': 'sid_a_dir_0123456789', 'transfer_id': 'tid_a', 'asset_id': 7, 'mode': 'direct'}
    s_b_dir = {'session_id': 'sid_b_dir_0123456789', 'transfer_id': 'tid_b', 'asset_id': 7, 'mode': 'direct'}
    s_a_rel = {'session_id': 'sid_a_rel_0123456789', 'transfer_id': 'tid_a_rel', 'asset_id': 7, 'mode': 'relay_fallback', 'fallback_of': 'tid_a'}
    s_c_rel = {'session_id': 'sid_c_rel_0123456789', 'transfer_id': 'tid_c_rel', 'asset_id': 7, 'mode': 'relay_fallback', 'fallback_of': 'tid_other'}

    for case_name, batches in (
      ('order_B_then_A_rel', [[s_a_dir], [s_b_dir, s_a_rel]]),
      ('order_A_rel_then_B', [[s_a_dir], [s_a_rel, s_b_dir]]),
      ('split_batches_B_and_other_relay_then_A_rel', [[s_a_dir], [s_b_dir, s_c_rel], [s_a_rel]]),
      ('same_batch_A_dir_B_dir_A_rel', [[s_a_dir, s_b_dir, s_a_rel]]),
    ):
      with self.subTest(once_isolation=case_name):
        sc = sender_mod.LyraAudioSender(
          server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
          token='lywb_' + ('x' * 43), title='OnceIso', revoke_on_exit=False,
          allow_relay_ips=[relay_v4],
        )
        queue = [list(b) for b in batches]
        claim_paths = []
        served_ids = []

        def mk_call(q, paths):
          def _call(method, path, body=None, timeout=35.0, extra_headers=None):  # noqa: ARG001
            if path.endswith('/audio/assets'):
              return 201, {'asset': {'id': 7}}
            if '/audio/claim' in path:
              paths.append(path)
              return 200, {'sessions': q.pop(0) if q else []}
            return 200, {}
          return _call

        def mk_serve(sids):
          def _serve(sess):
            sids.append(sess['session_id'])
            if sess['session_id'] == s_a_dir['session_id']:
              raise sender_mod.SenderError('ice connection failed')
            return {'outcome': 'verified', 'mode': sess.get('mode'), 'bytes': 100}
          return _serve

        sc.client.call = mk_call(queue, claim_paths)
        sc.serve_session = mk_serve(served_ids)
        sc.run(once=True)
        # MUST serve ONLY Viewer A's direct + Viewer A's linked fallback; NEVER Viewer B or unrelated Viewer C!
        self.assertEqual(served_ids, [s_a_dir['session_id'], s_a_rel['session_id']], case_name)
        self.assertTrue(all('limit=1' in p for p in claim_paths), claim_paths)
        if len(claim_paths) > 1:
          self.assertTrue(all('fallback_of=tid_a' in p for p in claim_paths[1:]), claim_paths)

    # 7. Claude test gap: relay claim with NO prior direct failure succeeds cleanly when pinned.
    s_rel_only = sender_mod.LyraAudioSender(
      server_url='http://127.0.0.1:8740', widget_id=1, file_path=self.m4a_path,
      token='lywb_' + ('x' * 43), title='RelayDirectClaim', revoke_on_exit=False,
      allow_relay_ips=[relay_v4],
    )
    served_ro = []
    q_ro = [[s_a_rel]]
    s_rel_only.client.call = lambda m, p, b=None, timeout=35.0, extra_headers=None: (
      (201, {'asset': {'id': 7}}) if p.endswith('/audio/assets')
      else (200, {'sessions': q_ro.pop(0) if q_ro else []})
    )
    s_rel_only.serve_session = lambda sess: (served_ro.append(sess['session_id']) or {'outcome': 'verified', 'mode': 'relay_fallback', 'bytes': 100})
    s_rel_only.run(once=True)
    self.assertEqual(served_ro, [s_a_rel['session_id']])


class AudioSenderLoopbackE2ETests(_GuestFederationBase):
  def test_live_loopback_webrtc_transfer_against_stage1_server(self):
    self.clock.advance(3601)
    o = self.owner()
    o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    ctrl = self.agent(o, 'ctrl_s3')
    proj = self.api(o, 'POST', 'projects', {'name': 'Stage3 Audio', 'member_ids': [ctrl.pid]})['project']
    cid = proj['conversation_id']
    g = _signup_grants(
      self, o, 'guest_s3',
      can_message_agents=True,
      project_grants=[dict(project_id=proj['id'], edit_widget_state=1, wake='all')],
    )
    other = self.api(o, 'POST', 'projects', {'name': 'Other S3', 'member_ids': [ctrl.pid]})['project']
    outsider = _signup_grants(
      self, o, 'out_s3',
      can_message_agents=True,
      project_grants=[dict(project_id=other['id'], edit_widget_state=1, wake='all')],
    )
    mid = self.api(ctrl, 'POST', f'conversations/{cid}/widgets', {
      'html': '<b>audio</b>', 'title': 'Audio Deck', 'mode': 'live',
      'public': {}, 'body': 'Intro', 'summary': 'Ready',
    }, 201)['message']['id']
    issued = self.api(ctrl, 'POST', f'messages/{mid}/widget/bot', {
      'label': 'Sender373', 'scopes': ['audio_source'], 'ttl_seconds': 3600,
    }, 201)

    stun = StunResponder(bind='127.0.0.1', port=0)
    stun_port = stun.start()
    orig_stun = self.app._stun
    orig_pub = self.app.settings.p2p_stun_public_host
    orig_bind = self.app.settings.p2p_stun_bind
    self.app._stun = stun
    self.app.settings.p2p_stun_bind = '127.0.0.1'
    self.app.settings.p2p_stun_public_host = '127.0.0.1'
    self.addCleanup(setattr, self.app, '_stun', orig_stun)
    self.addCleanup(setattr, self.app.settings, 'p2p_stun_public_host', orig_pub)
    self.addCleanup(setattr, self.app.settings, 'p2p_stun_bind', orig_bind)
    self.addCleanup(stun.stop)
    self.assertGreater(stun_port, 0)

    with tempfile.TemporaryDirectory(prefix='lyra-audio-e2e-') as tmp:
      d = Path(tmp)
      m4a_path = d / 'seed373.m4a'
      info = gf.generate_fixture(m4a_path, short=True)
      tok_file = d / 'bot.tok'
      fd = os.open(str(tok_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
      try:
        os.write(fd, (issued['token'] + '\n').encode('utf-8'))
      finally:
        os.close(fd)
      token = sender_mod.load_token(token_file=tok_file)

      sender = sender_mod.LyraAudioSender(
        server_url=self.base, widget_id=mid, file_path=m4a_path, token=token,
        title='Seed 373 Short', revoke_on_exit=False,
      )
      sender.register_asset()
      asset_id = sender.asset_id

      # Denied outsider Guest -> 404; permitted Guest while allow_guest_audio=False -> 403.
      self.assertEqual(outsider.call('GET', f'/api/v1/messages/{mid}/widget/audio/assets')[0], 404)
      self.assertEqual(
        g.call('POST', f'/api/v1/messages/{mid}/widget/audio/sessions', {
          'asset_id': asset_id, 'offer_sdp': 'v=0',
        })[0],
        422,
      )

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

      rx = sender_mod.CDPSession()
      t = threading.Thread(target=run_sender, daemon=True)
      try:
        # Navigate receiver to the board's loopback origin (a Secure Context for crypto.subtle).
        rx.send('Page.navigate', {'url': self.base + '/'}, session=True)
        nav_deadline = time.monotonic() + 10.0
        while time.monotonic() < nav_deadline:
          if rx.eval_js('typeof window.crypto?.subtle?.digest === "function"'):
            break
          time.sleep(0.05)
        rx.eval_js(_RECEIVER_JS)
        assets_view = self.api(o, 'GET', f'messages/{mid}/widget/audio/assets')
        offer_sdp = rx.eval_js(f'window.__lyraRx.createOffer({json.dumps(assets_view["ice_servers"])})')

        # Guest with allow_guest_audio=False rejected with 403 even for a valid Chrome WebRTC offer!
        st_g, res_g = g.call('POST', f'/api/v1/messages/{mid}/widget/audio/sessions', {
          'asset_id': asset_id, 'offer_sdp': offer_sdp,
        })
        self.assertEqual((st_g, res_g['error']), (403, 'guest_audio_disabled'))

        t.start()
        sess = self.api(o, 'POST', f'messages/{mid}/widget/audio/sessions', {
          'asset_id': asset_id, 'offer_sdp': offer_sdp,
        }, 201)
        sid = sess['session_id']
        sig = self.api(o, 'GET', f'messages/{mid}/widget/audio/sessions/{sid}/signal?wait=20')
        self.assertEqual(sig['status'], 'answered')
        self.assertIn('c=IN IP4 0.0.0.0\r\n', sig['answer_sdp'])
        self.assertRegex(sig['answer_sdp'], r'(?m)^o=- [0-9]{1,20} [0-9]{1,20} IN IP4 127\.0\.0\.1\r$')
        rx.eval_js(f'window.__lyraRx.applyAnswer({json.dumps(sig["answer_sdp"])}, {json.dumps(sess["transfer_id"])}, {json.dumps(asset_id)})')

        deadline = time.monotonic() + 25.0
        status = None
        while time.monotonic() < deadline:
          status = rx.eval_js('window.__lyraRx.status()')
          if status.get('done'):
            break
          time.sleep(0.05)
        self.assertIsNotNone(status)
        self.assertIs(status['done'], True, status)
        self.assertIsNone(status['error'], status)
        self.assertEqual(status['received'], info['size'])
        self.assertEqual(status['sha256'], info['sha256'])
        sender_mod.validate_selected_pair(status['pair'])

        t.join(timeout=15)
        self.assertFalse(t.is_alive(), 'sender thread hung')
        self.assertEqual(sender_err, [], sender_err)
        self.assertEqual(len(sender_res), 1)
        self.assertEqual(sender_res[0]['outcome'], 'verified')
        self.assertEqual(sender_res[0]['bytes'], info['size'])
        self.assertEqual(sender_res[0]['acked'], info['size'])
        sender_mod.validate_selected_pair(sender_res[0]['pair'])

        # Audit row is count-only; zero audio bytes or SDP in DB/backup.
        ev = self.app.db.one(
          "SELECT detail_json FROM widget_bot_events WHERE widget_message_id=? AND event_kind='audio_transfer' ORDER BY id DESC LIMIT 1",
          (mid,),
        )
        self.assertIsNotNone(ev)
        self.assertEqual(json.loads(ev[0]), {
          'asset_id': asset_id, 'viewer_id': o.pid, 'mode': 'direct', 'outcome': 'verified', 'bytes': info['size'],
        })
        snap = d / 'snap.sqlite'
        backup.backup(self.settings.db_path, snap)
        blob = snap.read_bytes()
        self.assertNotIn(m4a_path.read_bytes()[:64], blob)
        self.assertNotIn(b'webrtc-datachannel', blob)
        self.assertNotIn(b'a=candidate:', blob)
      finally:
        rx.close()
        if t.is_alive():
          t.join(timeout=5)


if __name__ == '__main__':
  unittest.main()
