"""Task #373 Stage 1: Widget P2P audio signaling, schema v54, STUN responder, and strict no-TURN guards."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import ipaddress
import json
import logging
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import uuid

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup, config  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.stun import (  # noqa: E402
  ATTR_ERROR_CODE, ATTR_UNKNOWN_ATTRIBUTES, ATTR_XOR_MAPPED_ADDRESS,
  BINDING_ERROR, BINDING_REQUEST, BINDING_SUCCESS, MAGIC_COOKIE, StunResponder,
  build_binding_response,
)
from lyra_server.widget_audio import (  # noqa: E402
  AUDIO_RECEIPT_TTL_SEC, AUDIO_SESSION_ABSOLUTE_TTL_SEC, AUDIO_SESSION_IDLE_TTL_SEC,
  validate_sdp,
)
from lyra_server.widgets import BOT_SCOPES  # noqa: E402
from schema_fixtures import as_v53  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402

SAMPLE_FP = 'sha-256 ' + ':'.join(f'{i:02x}' for i in range(32))
OTHER_SCOPES = [s for s in BOT_SCOPES if s != 'audio_source']


def _sdp(*, o_line='o=- 123456 2 IN IP4 127.0.0.1', s_line='s=-', t_line='t=0 0',
         c_line='c=IN IP4 0.0.0.0', candidates=(), session_extra=(), extra_lines=(),
         m_line='m=application 9 UDP/DTLS/SCTP webrtc-datachannel',
         group_bundle='0', mid='0', setup='actpass',
         fingerprint=SAMPLE_FP, sctp_port='5000', ice_ufrag='ufrag1',
         ice_pwd='SecretIcePwdToken123456', ice_options_trickle=False, max_msg_size=None):
  lines = ['v=0']
  if o_line is not None:
    lines.append(o_line)
  if s_line is not None:
    lines.append(s_line)
  if t_line is not None:
    lines.append(t_line)
  if group_bundle is not None:
    lines.append(f'a=group:BUNDLE {group_bundle}')
  lines.extend(session_extra)
  if m_line is not None:
    lines.append(m_line)
  if c_line is not None:
    lines.append(c_line)
  lines.extend(f'a=candidate:{c}' for c in candidates)
  if ice_ufrag is not None:
    lines.append(f'a=ice-ufrag:{ice_ufrag}')
  if ice_pwd is not None:
    lines.append(f'a=ice-pwd:{ice_pwd}')
  if ice_options_trickle:
    lines.append('a=ice-options:trickle')
  if fingerprint is not None:
    lines.append(f'a=fingerprint:{fingerprint}')
  if setup is not None:
    lines.append(f'a=setup:{setup}')
  if mid is not None:
    lines.append(f'a=mid:{mid}')
  if sctp_port is not None:
    lines.append(f'a=sctp-port:{sctp_port}')
  if max_msg_size is not None:
    lines.append(f'a=max-message-size:{max_msg_size}')
  lines.extend(extra_lines)
  return '\r\n'.join(lines) + '\r\n'


class _ListHandler(logging.Handler):
  def __init__(self):
    super().__init__()
    self.records = []

  def emit(self, record):
    self.records.append(self.format(record))


class WidgetAudioSignalingTests(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = str(self.serial)
    self.clock.advance(3601)
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.ctrl = self.agent(self.o, 'ctrl373' + self.tag)
    self.peer = self.agent(self.o, 'peer373' + self.tag)
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': 'Audio ' + self.tag, 'member_ids': [self.ctrl.pid, self.peer.pid],
    })['project']
    self.pid, self.cid = self.project['id'], self.project['conversation_id']
    self.g = _signup_grants(
      self, self.o, 'guest373' + self.tag,
      can_message_agents=True,
      can_create_live_widget=True,
      can_edit_widget_state=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    self.other_proj = self.api(self.o, 'POST', 'projects', {
      'name': 'Other ' + self.tag, 'member_ids': [self.ctrl.pid],
    })['project']
    self.outsider = _signup_grants(
      self, self.o, 'out373' + self.tag,
      can_message_agents=True,
      project_grants=[dict(project_id=self.other_proj['id'], edit_widget_state=1, wake='all')],
    )
    self.mid = self.publish()
    self.base_path = f'messages/{self.mid}/widget/audio'

  def publish(self, cid=None):
    cid = self.cid if cid is None else cid
    return self.api(self.ctrl, 'POST', f'conversations/{cid}/widgets', {
      'html': '<b>audio-widget</b>', 'title': 'Deck', 'mode': 'live',
      'public': {}, 'body': 'Intro', 'summary': 'Ready',
    }, 201)['message']['id']

  def bot_client(self, token):
    c = Client(self.base, origin=None)
    c.token = token
    return c

  def issue_bot(self, mid=None, *, scopes=('audio_source',), label='AudioBot', ttl_seconds=3600):
    mid = self.mid if mid is None else mid
    return self.api(self.ctrl, 'POST', f'messages/{mid}/widget/bot', {
      'label': label, 'scopes': list(scopes), 'ttl_seconds': ttl_seconds,
    }, 201)

  def register_asset(self, bot, mid=None, *, sha=None, size=4096, mime='audio/mp4',
                     codec='mp4a.40.2', duration_ms=12000, title='Track 1', expected=201):
    mid = self.mid if mid is None else mid
    body = {'sha256': sha or ('1' * 64), 'size': size, 'mime': mime, 'codec': codec}
    if duration_ms is not None:
      body['duration_ms'] = duration_ms
    if title is not None:
      body['title'] = title
    return self.api(bot, 'POST', f'messages/{mid}/widget/audio/assets', body, expected)

  def allow_guest_audio(self, mid=None, enabled=True):
    mid = self.mid if mid is None else mid
    rev = self.app.db.one('SELECT rev FROM widget_states WHERE message_id=?', (mid,))[0]
    return self.api(self.o, 'PATCH', f'messages/{mid}/widget', {
      'expected_rev': rev, 'allow_guest_audio': enabled,
    })

  # 1. Schema v54 migration + backup/restore round-trip
  def test_schema_v54_migration_and_backup_roundtrip(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('widget_audio_assets', backup.TABLES)
    issued = self.issue_bot()
    bot = self.bot_client(issued['token'])
    aid = self.register_asset(bot)['asset']['id']
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      v53_db = d / 'v53.sqlite'
      with closing(Database(v53_db)):
        pass
      as_v53(v53_db)
      with closing(Database(v53_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])
      snap, copy = d / 'snap.sqlite', d / 'copy.sqlite'
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertGreaterEqual(counts['widget_audio_assets'], 1)
      restored = backup.restore(snap, copy)['rows']
      self.assertEqual(restored, counts)
      with closing(Database(copy)) as rdb:
        self.assertEqual(rdb.one('SELECT id FROM widget_audio_assets WHERE id=?', (aid,))[0], aid)

  # 2. Asset lifecycle, immutability, re-bind, validation, caps, revoke
  def test_asset_lifecycle_validation_rebind_and_caps(self):
    issued = self.issue_bot()
    bot = self.bot_client(issued['token'])
    a1 = self.register_asset(bot, sha='a' * 64, size=1000, title='Clip A', expected=201)['asset']
    # Re-bind with identical commitment -> 200 same ID.
    a1_again = self.register_asset(bot, sha='a' * 64, size=1000, title='Clip A', expected=200)['asset']
    self.assertEqual(a1_again['id'], a1['id'])
    # Re-bind after rotating bot keeps same asset ID and points at new bot.
    issued2 = self.issue_bot(label='AudioBot2')
    bot2 = self.bot_client(issued2['token'])
    rebound = self.register_asset(bot2, sha='a' * 64, size=1000, title='Clip A', expected=200)['asset']
    self.assertEqual(rebound['id'], a1['id'])
    # Commitment mismatch -> 409.
    st, res = bot2.call('POST', f'/api/v1/{self.base_path}/assets', {
      'sha256': 'a' * 64, 'size': 2000, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2',
      'duration_ms': 12000, 'title': 'Clip A',
    })
    self.assertEqual((st, res['error']), (409, 'asset_commitment_mismatch'))
    # Validation failures -> 422.
    for bad in (
      {'sha256': 'A' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2'},
      {'sha256': 'b' * 64, 'size': 0, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2'},
      {'sha256': 'b' * 64, 'size': 134_217_729, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2'},
      {'sha256': 'b' * 64, 'size': 10, 'mime': 'audio/webm', 'codec': 'mp4a.40.2'},
      {'sha256': 'b' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'opus'},
      {'sha256': 'b' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2', 'duration_ms': 0},
      {'sha256': 'b' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2', 'duration_ms': 86_400_001},
      {'sha256': 'b' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2', 'title': 'bad/name'},
      {'sha256': 'b' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2', 'title': 'x\nname'},
      {'sha256': 'b' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2', 'title': 'Bearer ' + 'a1' * 16},
    ):
      st, _ = bot2.call('POST', f'/api/v1/{self.base_path}/assets', bad)
      self.assertEqual(st, 422, bad)

    # Cap 16 active assets per widget.
    for i in range(1, 16):
      self.register_asset(bot2, sha=f'{i:064x}', size=100 + i, expected=201)
    st, res = bot2.call('POST', f'/api/v1/{self.base_path}/assets', {
      'sha256': 'f' * 64, 'size': 100, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2',
    })
    self.assertEqual((st, res['error']), (429, 'audio_asset_limit'))

    # Guest and non-controller agent cannot delete; bot / controller / Owner can.
    for caller in (self.g, self.peer):
      st, _ = caller.call('DELETE', f'/api/v1/{self.base_path}/assets/{a1["id"]}')
      self.assertEqual(st, 403)
    self.api(bot2, 'DELETE', f'{self.base_path}/assets/{a1["id"]}', expected=200)
    # Re-registering revoked commitment creates a NEW asset ID (201).
    a1_new = self.register_asset(bot2, sha='a' * 64, size=1000, title='Clip A', expected=201)['asset']
    self.assertNotEqual(a1_new['id'], a1['id'])
    # Controller and Owner can delete.
    self.api(self.ctrl, 'DELETE', f'{self.base_path}/assets/{a1_new["id"]}', expected=200)
    a2 = self.app.db.one(
      'SELECT id FROM widget_audio_assets WHERE widget_message_id=? AND revoked_at IS NULL LIMIT 1', (self.mid,),
    )[0]
    self.api(self.o, 'DELETE', f'{self.base_path}/assets/{a2}', expected=200)

  def test_opt_in_attachment_source_is_exact_same_chat_owner_only(self):
    from test_task373_e2e import build_test_m4a
    data, sha, duration = build_test_m4a(num_frames=48, pad_per_frame=256)
    bot = self.bot_client(self.issue_bot()['token'])
    a = self.register_asset(bot, sha=sha, size=len(data), duration_ms=duration)['asset']
    self.allow_guest_audio()

    def message(sender, cid):
      uploader = dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (sender.pid,)))
      upload = self.app.start_upload(uploader, 'sample.m4a', len(data))['upload']
      aid = self.app.upload_part(uploader, upload['id'], 0, data)['attachment']['id']
      mid = self.api(sender, 'POST', f'conversations/{cid}/messages', {
        'body': 'Audio', 'attachment_ids': [aid],
      })['message']['id']
      return mid, aid

    def source(viewer):
      return self.api(viewer, 'GET', f'{self.base_path}/assets')['assets'][0].get('attachment_id')

    def select(mid, asset_id=a['id']):
      public = {'recording': {'message': mid, 'assetId': asset_id}}
      with self.app.db.tx() as c:
        c.execute('UPDATE widget_states SET public_json=? WHERE message_id=?', (json.dumps(public), self.mid))

    mid, aid = message(self.ctrl, self.cid)
    self.assertIsNone(source(self.o))
    for other in (message(self.ctrl, self.other_proj['conversation_id'])[0], message(self.peer, self.cid)[0],
                  True, [], str(mid), 2**64):
      select(other)
      self.assertIsNone(source(self.o))
    select(mid, True)
    self.assertIsNone(source(self.o))
    select(mid)
    self.assertEqual(source(self.o), aid)
    self.assertIsNone(source(self.g))
    self.assertIsNone(source(bot))
    for column, bad, correct in [('sha256', 'a' * 64, a['sha256']), ('size_bytes', 123, a['size']),
                                 ('mime_type', 'video/mp4', a['mime']), ('removed_at', self.app.now(), None)]:
      with self.app.db.tx() as c:
        c.execute(f'UPDATE attachments SET {column}=? WHERE id=?', (bad, aid))
      self.assertIsNone(source(self.o))
      with self.app.db.tx() as c:
        c.execute(f'UPDATE attachments SET {column}=? WHERE id=?', (correct, aid))
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (mid,))
    self.assertIsNone(source(self.o))

  # 3. Least-privilege scope_audio_source isolation & Owner-only allow_guest_audio
  def test_scope_audio_source_isolation_and_owner_only_toggle(self):
    # Solo audio_source bot has zero general bot privileges.
    solo = self.bot_client(self.issue_bot(scopes=('audio_source',))['token'])
    for method, path, body in (
      ('GET', f'messages/{self.mid}/widget', None),
      ('PATCH', f'messages/{self.mid}/widget', {'expected_rev': 1, 'public': {'x': 1}}),
      ('POST', f'messages/{self.mid}/widget/actions/claim?wait=0', {}),
      ('POST', f'messages/{self.mid}/widget/actions/1/escalate', {}),
      ('POST', f'messages/{self.mid}/widget/chat', {'body': 'nope'}),
      ('POST', f'messages/{self.mid}/widget/wake', {'targets': [self.peer.pid], 'reason': 'your_turn'}),
    ):
      st, res = solo.call(method, f'/api/v1/{path}', body)
      self.assertEqual((st, res['error']), (403, 'bot_scope_missing'), (method, path, st, res))

    # Bot with all other 8 scopes cannot call any audio endpoint.
    non_audio = self.bot_client(self.issue_bot(scopes=OTHER_SCOPES, label='NoAudio')['token'])
    for method, path, body in (
      ('GET', f'{self.base_path}/assets', None),
      ('POST', f'{self.base_path}/assets', {'sha256': '2' * 64, 'size': 10, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2'}),
      ('DELETE', f'{self.base_path}/assets/1', None),
      ('POST', f'{self.base_path}/claim?wait=0', {}),
      ('POST', f'{self.base_path}/sessions/' + 's' * 24 + '/signal', {'type': 'reject', 'reason': 'no'}),
    ):
      st, res = non_audio.call(method, f'/api/v1/{path}', body)
      self.assertEqual((st, res['error']), (403, 'bot_scope_missing'), (method, path, st, res))

    # allow_guest_audio forbidden for bots (403 bot_field_forbidden), controller (403 owner_only), Guest (403 owner_only).
    st, res = non_audio.call('PATCH', f'/api/v1/messages/{self.mid}/widget', {
      'expected_rev': 1, 'allow_guest_audio': True,
    })
    self.assertEqual((st, res['error']), (403, 'bot_field_forbidden'))
    for caller in (self.ctrl, self.g):
      st, res = caller.call('PATCH', f'/api/v1/messages/{self.mid}/widget', {
        'expected_rev': 1, 'allow_guest_audio': True,
      })
      self.assertEqual((st, res['error']), (403, 'owner_only'))
    # Owner succeeds.
    patched = self.allow_guest_audio(enabled=True)
    self.assertIs(patched['allow_guest_audio'], True)

  # 4. Full viewer-bot 2-hop signaling, no viewer PII, reject/cancel, Cache-Control: private, no-store
  def test_full_signaling_flow_no_pii_and_cache_control(self):
    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot)['asset']
    offer = _sdp(candidates=['1 1 udp 2122260223 1.1.1.1 50000 typ host'])
    answer = _sdp(candidates=['2 1 udp 1686052607 8.8.8.8 51000 typ srflx raddr 0.0.0.0 rport 0'], setup='active')
    canon_answer, _ = validate_sdp(answer)

    st, created = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': offer,
    })
    self.assertEqual(st, 201)
    self.assertEqual(self.o.last_headers['Cache-Control'], 'private, no-store')
    sid = created['session_id']

    # Viewer cannot post answer/reject.
    for bad_type in ('answer', 'reject'):
      st, res = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/signal', {'type': bad_type})
      self.assertEqual((st, res['error']), (403, 'viewer_signal_forbidden'))

    # Bot claims session -> zero viewer PII.
    st, claimed = bot.call('POST', f'/api/v1/{self.base_path}/claim?wait=0', {})
    self.assertEqual(st, 200)
    self.assertEqual(bot.last_headers['Cache-Control'], 'private, no-store')
    self.assertEqual(len(claimed['sessions']), 1)
    s0 = claimed['sessions'][0]
    self.assertEqual(set(s0.keys()), {
      'session_id', 'transfer_id', 'asset_id', 'mode', 'offer_sdp',
      'viewer_dtls_fingerprint', 'ice_servers', 'expires_at',
    })
    self.assertEqual(s0['mode'], 'direct')
    self.assertEqual(s0['viewer_dtls_fingerprint'], SAMPLE_FP)

    # Bot answers; viewer gets answer_sdp and posts complete.
    st, _ = bot.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/signal', {
      'type': 'answer', 'sdp': answer,
    })
    self.assertEqual(st, 200)
    self.assertEqual(bot.last_headers['Cache-Control'], 'private, no-store')

    st, sig = self.o.call('GET', f'/api/v1/{self.base_path}/sessions/{sid}/signal?wait=0')
    self.assertEqual(st, 200)
    self.assertEqual(self.o.last_headers['Cache-Control'], 'private, no-store')
    self.assertEqual(sig['status'], 'answered')
    self.assertEqual(sig['answer_sdp'], canon_answer)

    st, done = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/signal', {
      'type': 'complete', 'outcome': 'verified', 'bytes_transferred': 4096,
    })
    self.assertEqual(st, 200)
    self.assertEqual(done['status'], 'completed')

    # Assets list also carries private, no-store.
    st, _ = self.o.call('GET', f'/api/v1/{self.base_path}/assets')
    self.assertEqual(st, 200)
    self.assertEqual(self.o.last_headers['Cache-Control'], 'private, no-store')

    # Reject path.
    sid2 = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': offer,
    }, 201)['session_id']
    self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})
    self.api(bot, 'POST', f'{self.base_path}/sessions/{sid2}/signal', {'type': 'reject', 'reason': 'busy'})
    sig2 = self.api(self.o, 'GET', f'{self.base_path}/sessions/{sid2}/signal?wait=0')
    self.assertEqual((sig2['status'], sig2['reason']), ('rejected', 'busy'))

  # 5. Strict SDP allowlist rejection matrix & canonical re-serialization
  def test_strict_sdp_rejection_matrix(self):
    mdns = f'{uuid.uuid4()}.local'
    rfc1918 = '.'.join(('192', '168', '1', '23'))
    rfc10 = '.'.join(('10', '0', '0', '5'))
    cgnat = '.'.join(('100', '64', '0', '1'))
    alice_path = '/' + 'Users' + '/alice/Music'
    fp_upper = 'sha-256 ' + ':'.join(f'{i:02X}' for i in range(32))

    # Positive canonical cases (public unicast, RFC 8828 UUIDv4 .local, Chrome 159 attrs).
    for ok_sdp in (
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 2606:4700::1111 50000 typ host'], c_line='c=IN IP6 ::'),
      _sdp(candidates=[f'1 1 udp 1686052607 8.8.8.8 50000 typ srflx raddr {mdns} rport 50001']),
      _sdp(
        candidates=[
          f'1497464960 1 udp 2113937151 {mdns} 52760 typ host generation 0 network-cost 999',
          '3980802203 1 udp 1677729535 1.1.1.1 52760 typ srflx raddr 0.0.0.0 rport 0 generation 0 network-cost 999',
        ],
        c_line='c=IN IP4 1.1.1.1',
        session_extra=['a=extmap-allow-mixed', 'a=msid-semantic: WMS'],
        ice_options_trickle=True,
        max_msg_size='262144',
        extra_lines=['a=end-of-candidates'],
      ),
    ):
      out, fp = validate_sdp(ok_sdp)
      self.assertEqual(fp, SAMPLE_FP)
      self.assertIn(f'a=fingerprint:{fp_upper}\r\n', out)
      self.assertTrue(out.endswith('\r\n'))

    # Chrome 159 loopback offer/answer canonicalized when allow_loopback_srflx=True, rejected when False.
    chrome_loopback = _sdp(
      o_line='o=mozilla...THIS_IS_SDPARTA-99.0 4268777780712913019 2 IN IP4 127.0.0.1',
      m_line='m=application 52760 UDP/DTLS/SCTP webrtc-datachannel',
      c_line='c=IN IP4 127.0.0.1',
      session_extra=['a=extmap-allow-mixed', 'a=msid-semantic: WMS'],
      candidates=[
        f'1497464960 1 udp 2113937151 {mdns} 52760 typ host generation 0 network-cost 999',
        '3980802203 1 udp 1677729535 127.0.0.1 52760 typ srflx raddr 0.0.0.0 rport 0 generation 0 network-cost 999',
      ],
      ice_options_trickle=True,
      max_msg_size='262144',
    )
    canon_cb, fp_cb = validate_sdp(chrome_loopback, allow_loopback_srflx=True)
    self.assertEqual(fp_cb, SAMPLE_FP)
    self.assertIn('o=- 4268777780712913019 2 IN IP4 127.0.0.1\r\n', canon_cb)
    self.assertIn('c=IN IP4 0.0.0.0\r\n', canon_cb)
    self.assertIn('a=ice-options:trickle\r\n', canon_cb)
    self.assertNotIn('mozilla...', canon_cb)
    with self.assertRaises(ApiError):
      validate_sdp(chrome_loopback, allow_loopback_srflx=False)

    # Exact 1,025-byte full candidate line (`a=candidate:...`) triggers length guard.
    base_c = f'1 1 udp 2122260223 {mdns} 50000 typ host ufrag '
    over_line = base_c + ('a' * (1025 - len('a=candidate:') - len(base_c)))
    self.assertEqual(len(('a=candidate:' + over_line).encode('utf-8')), 1025)
    with self.assertRaises(ApiError) as cm_1025:
      validate_sdp(_sdp(candidates=[over_line]))
    self.assertEqual(cm_1025.exception.status, 422)
    self.assertIn('too long', str(cm_1025.exception))

    bad_cases = [
      '',
      _sdp() + 'a=pad:' + ('x' * 16500) + '\r\n',
      _sdp(m_line='m=audio 9 UDP/TLS/RTP/SAVPF 111'),
      _sdp(m_line='m=video 9 UDP/TLS/RTP/SAVPF 96'),
      _sdp(m_line='m=application 0 UDP/DTLS/SCTP webrtc-datachannel'),
      _sdp(extra_lines=['m=application 10 UDP/DTLS/SCTP webrtc-datachannel']),
      _sdp(fingerprint=None),
      _sdp(extra_lines=[f'a=fingerprint:{SAMPLE_FP}']),
      _sdp(sctp_port=None),
      _sdp(extra_lines=['a=sctp-port:5001']),
      _sdp(extra_lines=['a=sctp-port:5000']),
      _sdp(s_line='s=build-server.corp.internal'),
      _sdp(o_line='o=alice 1 1 IN IP4 nas.home.lan'),
      _sdp(session_extra=[f'i=Hello Guest see http://{rfc10}/files']),
      _sdp(session_extra=['u=https://example.com']),
      _sdp(session_extra=['e=user' + '@' + 'example.com']),
      _sdp(session_extra=['p=+1234567890']),
      _sdp(session_extra=['b=AS:100']),
      _sdp(session_extra=['k=clear:foo']),
      _sdp(session_extra=['z=0 0']),
      _sdp(session_extra=['r=0 0']),
      _sdp(extra_lines=[f'a=x-note:Internal path {alice_path}']),
      _sdp(extra_lines=['a=custom-attr:1']),
      _sdp(extra_lines=['a=note:Bearer ' + 'a1' * 16]),
      _sdp(group_bundle='0', mid='1'),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host ufrag wrongufrag']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host foo bar']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host tcptype passive']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host raddr 0.0.0.0 rport 0']),
      _sdp(candidates=[f'{i} 1 udp 2122260223 1.1.1.1 {10000 + i} typ host' for i in range(51)]),
      _sdp(candidates=['1 1 udp 100 8.8.8.8 50000 typ relay raddr 0.0.0.0 rport 0']),
      _sdp(candidates=['1 1 udp 100 8.8.8.8 50000 typ prflx']),
      _sdp(candidates=['1 1 udp 2122260223 mybox.local 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 host.internal 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 example.com 50000 typ host']),
      _sdp(candidates=[f'1 1 udp 2122260223 {rfc1918} 50000 typ host']),
      _sdp(candidates=[f'1 1 udp 2122260223 {rfc10} 50000 typ host']),
      _sdp(candidates=[f'1 1 udp 2122260223 {cgnat} 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 169.254.1.1 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 127.0.0.1 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 224.0.0.1 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 192.0.2.10 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 fd12::1 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 fe80::1 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 ::1 50000 typ host']),
      _sdp(candidates=['1 1 udp 2122260223 2001:db8::1 50000 typ host']),
      _sdp(candidates=[f'1 1 udp 1686052607 8.8.8.8 50000 typ srflx raddr {rfc1918} rport 50001']),
      _sdp(candidates=['1 1 udp 1686052607 8.8.8.8 50000 typ srflx raddr 127.0.0.1 rport 50001']),
      _sdp(candidates=['1 1 udp 1686052607 8.8.8.8 50000 typ srflx raddr 1.1.1.1 rport 50001']),
      _sdp(candidates=['1 1 udp 1686052607 8.8.8.8 50000 typ srflx raddr badhost.local rport 50001']),
      _sdp(candidates=[f'1 1 udp 1686052607 {mdns} 50000 typ srflx raddr 0.0.0.0 rport 0']),
      _sdp(candidates=['1 1 udp 1686052607 127.0.0.1 50000 typ srflx raddr 0.0.0.0 rport 0']),
      _sdp(c_line='c=IN IP4 8.8.8.8', candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host']),
      _sdp(c_line='c=IN IP4 127.0.0.1', candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host']),
    ]
    for idx, bad in enumerate(bad_cases):
      with self.assertRaises(ApiError, msg=f'case {idx} should reject') as cm:
        validate_sdp(bad, allow_loopback_srflx=False)
      self.assertEqual(cm.exception.status, 422)

    # Non-loopback public_url disables loopback srflx even when bind='127.0.0.1'.
    orig_bind, orig_pub, orig_origin = self.settings.bind, self.settings.public_url, self.o.origin
    try:
      self.settings.bind = '127.0.0.1'
      self.settings.public_url = ''
      self.assertTrue(self.app._audio_allow_loopback_srflx())
      bot = self.bot_client(self.issue_bot(label='LoopGuard')['token'])
      asset = self.register_asset(bot, sha='c' * 64)['asset']
      self.settings.public_url = 'https://lyra.example.com'
      self.o.origin = 'https://lyra.example.com'
      self.assertFalse(self.app._audio_allow_loopback_srflx())
      st, res = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {
        'asset_id': asset['id'], 'offer_sdp': chrome_loopback,
      })
      self.assertEqual((st, res['error']), (422, 'invalid_sdp'))
      self.settings.bind = '0.0.0.0'
      self.settings.public_url = ''
      self.assertFalse(self.app._audio_allow_loopback_srflx())
    finally:
      self.settings.bind, self.settings.public_url, self.o.origin = orig_bind, orig_pub, orig_origin

    # Guest never receives raw uncanonicalized answer metadata.
    self.allow_guest_audio(enabled=True)
    bot2 = self.bot_client(self.issue_bot(label='CanonBot')['token'])
    asset2 = self.register_asset(bot2, sha='d' * 64)['asset']
    good_offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'])
    sid = self.api(self.g, 'POST', f'{self.base_path}/sessions', {'asset_id': asset2['id'], 'offer_sdp': good_offer}, 201)['session_id']
    self.api(bot2, 'POST', f'{self.base_path}/claim?wait=0', {})
    for bad_ans in (
      _sdp(s_line='s=build-server.corp.internal'),
      _sdp(extra_lines=[f'a=x-note:Internal path {alice_path}']),
      _sdp(candidates=[f'1 1 udp 2122260223 {rfc1918} 50000 typ host']),
      _sdp(m_line='m=application 0 UDP/DTLS/SCTP webrtc-datachannel'),
    ):
      st, res = bot2.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/signal', {'type': 'answer', 'sdp': bad_ans})
      self.assertEqual((st, res['error']), (422, 'invalid_sdp'))
    self.api(bot2, 'POST', f'{self.base_path}/sessions/{sid}/signal', {'type': 'answer', 'sdp': chrome_loopback})
    gsig = self.api(self.g, 'GET', f'{self.base_path}/sessions/{sid}/signal?wait=0')
    self.assertIn('o=- 4268777780712913019 2 IN IP4 127.0.0.1\r\n', gsig['answer_sdp'])
    self.assertIn('c=IN IP4 0.0.0.0\r\n', gsig['answer_sdp'])
    self.assertNotIn('mozilla...', gsig['answer_sdp'])

  # 5b. Claude #3559 P2 #1: 401 login_required on core routes, 403 viewer_revoked strictly on audio endpoints
  def test_revoked_viewer_401_on_core_routes_403_on_audio_only(self):
    revoked_guest = _signup_grants(
      self, self.o, 'rev373' + self.tag,
      can_message_agents=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    with self.app.db.tx() as c:
      c.execute("UPDATE users SET status='disabled' WHERE principal_id=?", (revoked_guest.pid,))
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (revoked_guest.pid,))
    for core_path in ('/api/v1/auth/me', '/api/v1/board'):
      st, res = revoked_guest.call('GET', core_path)
      self.assertEqual((st, res['error']), (401, 'login_required'), core_path)
    st, res = revoked_guest.call('GET', f'/api/v1/{self.base_path}/assets')
    self.assertEqual((st, res['error']), (403, 'viewer_revoked'))
    st, res = revoked_guest.call('POST', f'/api/v1/{self.base_path}/sessions', {
      'asset_id': 1, 'offer_sdp': _sdp(candidates=[f'1 1 udp 2122260223 {uuid.uuid4()}.local 50000 typ host']),
    })
    self.assertEqual((st, res['error']), (403, 'viewer_revoked'))

  # 5c. Dennis #3561 P1 #1: atomic 120s absolute / 30s idle expiry + SDP-free transfer receipts
  def test_atomic_session_expiry_and_transfer_receipts(self):
    self.assertEqual(AUDIO_SESSION_ABSOLUTE_TTL_SEC, 120.0)
    self.assertEqual(AUDIO_SESSION_IDLE_TTL_SEC, 30.0)
    bot = self.bot_client(self.issue_bot(label='TtlBot', ttl_seconds=3600)['token'])
    asset = self.register_asset(bot, sha='e' * 64)['asset']
    mdns = f'{uuid.uuid4()}.local'
    offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'])
    answer = _sdp(candidates=[f'2 1 udp 2122260223 {mdns} 51000 typ host'], setup='active')

    # Case 1: Pending session idle 31 s read without prior sweep -> expired.
    sid_p = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
    self.clock.advance(31)
    sig_p = self.api(self.o, 'GET', f'{self.base_path}/sessions/{sid_p}/signal?wait=0')
    self.assertEqual(sig_p['status'], 'expired')
    self.assertNotIn('answer_sdp', sig_p)

    # Case 2: Claimed session idle 31 s (passive GET polls do NOT extend idle TTL) -> expired.
    sid_c = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
    self.clock.advance(10)
    self.assertEqual(len(self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})['sessions']), 1)
    for dt in (10, 10, 9):
      self.clock.advance(dt)
      self.assertEqual(self.api(self.o, 'GET', f'{self.base_path}/sessions/{sid_c}/signal?wait=0')['status'], 'claimed')
    self.clock.advance(2)
    self.assertEqual(self.api(self.o, 'GET', f'{self.base_path}/sessions/{sid_c}/signal?wait=0')['status'], 'expired')

    # Case 3: Answer submitted after 61 s without prior sweep -> HTTP 409 session_expired.
    sid_a = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
    self.clock.advance(61)
    st, res = bot.call('POST', f'/api/v1/{self.base_path}/sessions/{sid_a}/signal', {'type': 'answer', 'sdp': answer})
    self.assertEqual((st, res['error']), (409, 'session_expired'))

    # Case 4: Answered session expires <= 120 s (no 300 s extension); SDP wiped; receipt survives 30 min transfer.
    sid_l = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
    t0 = self.app.now()
    self.clock.advance(15)
    self.assertEqual(len(self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})['sessions']), 1)
    self.clock.advance(15)
    self.api(bot, 'POST', f'{self.base_path}/sessions/{sid_l}/signal', {'type': 'answer', 'sdp': answer})
    sig_ok = self.api(self.o, 'GET', f'{self.base_path}/sessions/{sid_l}/signal?wait=0')
    self.assertEqual(sig_ok['status'], 'answered')
    self.assertLessEqual(sig_ok['expires_at'], t0 + AUDIO_SESSION_ABSOLUTE_TTL_SEC)
    rcpt = self.app._audio_receipts[sid_l]
    for forbidden in ('offer_sdp', 'answer_sdp', 'viewer_dtls_fingerprint'):
      self.assertNotIn(forbidden, rcpt)
    self.clock.advance(94)  # total 124 s since t0 -> expired tombstone, answer_sdp wiped
    st, sig_exp = self.o.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_l}/signal?wait=0')
    self.assertEqual((st, sig_exp['status']), (200, 'expired'))
    self.assertNotIn('answer_sdp', sig_exp)
    self.clock.advance(31)  # past 30 s tombstone retention -> evicted (404)
    st, _ = self.o.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_l}/signal?wait=0')
    self.assertEqual(st, 404)
    self.assertLess(1800, AUDIO_RECEIPT_TTL_SEC)
    self.clock.advance(1800)
    done = self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid_l}/signal', {
      'type': 'complete', 'outcome': 'verified', 'bytes_transferred': 8192,
    })
    self.assertEqual(done['status'], 'completed')
    ev = self.app.db.one(
      "SELECT detail_json FROM widget_bot_events WHERE widget_message_id=? AND event_kind='audio_transfer' ORDER BY id DESC LIMIT 1",
      (self.mid,),
    )
    self.assertEqual(json.loads(ev[0]), {
      'asset_id': asset['id'], 'viewer_id': self.o.pid, 'mode': 'direct', 'outcome': 'verified', 'bytes': 8192,
    })

  # 5d. Stage 1 R3: clock advance during pre-lock DB tx must never resurrect claim or answer
  def test_mid_transaction_clock_advance_cannot_resurrect_claim_or_answer(self):
    bot = self.bot_client(self.issue_bot(label='RaceTtlBot', ttl_seconds=3600)['token'])
    asset = self.register_asset(bot, sha='f' * 64)['asset']
    mdns = f'{uuid.uuid4()}.local'
    offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'])
    answer = _sdp(candidates=[f'2 1 udp 2122260223 {mdns} 51000 typ host'], setup='active')

    orig_touch = self.app._touch_bot_seen_in_tx

    def arm_advance(seconds):
      armed = {'done': False}

      def wrapped(c, w, cur_bot, now):
        res = orig_touch(c, w, cur_bot, now)
        if not armed['done']:
          armed['done'] = True
          self.clock.advance(seconds)
        return res

      self.app._touch_bot_seen_in_tx = wrapped

    try:
      # Claim: create at t=0, advance +29 s, advance +2 s inside DB tx -> lock sees t=31 (>30), expires instead of claiming.
      sid_c = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
      self.clock.advance(29)
      arm_advance(2)
      claimed = self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})
      self.assertEqual(claimed['sessions'], [])
      sig_c = self.api(self.o, 'GET', f'{self.base_path}/sessions/{sid_c}/signal?wait=0')
      self.assertEqual(sig_c['status'], 'expired')
      self.assertNotIn('answer_sdp', sig_c)

      # Answer: create at t=0, claim at +5 s (idle deadline +35 s), advance +29 s (to +34 s), advance +2 s inside DB tx -> 409 session_expired.
      self.app._touch_bot_seen_in_tx = orig_touch
      sid_a = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
      self.clock.advance(5)
      self.assertEqual(len(self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})['sessions']), 1)
      self.clock.advance(29)
      arm_advance(2)
      st, res = bot.call('POST', f'/api/v1/{self.base_path}/sessions/{sid_a}/signal', {'type': 'answer', 'sdp': answer})
      self.assertEqual((st, res['error']), (409, 'session_expired'))
      sig_a = self.api(self.o, 'GET', f'{self.base_path}/sessions/{sid_a}/signal?wait=0')
      self.assertEqual(sig_a['status'], 'expired')
      self.assertNotIn('answer_sdp', sig_a)

      # Sweep: create pending session at t=0, advance +29 s, advance +2 s inside sweep_widget_bots() DB tx -> expired & SDP cleared.
      self.app._touch_bot_seen_in_tx = orig_touch
      sid_s = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
      self.clock.advance(29)
      orig_tx = self.app.db.tx
      armed_tx = {'done': False}
      from contextlib import contextmanager

      @contextmanager
      def wrapped_tx():
        with orig_tx() as conn:
          yield conn
          if not armed_tx['done']:
            armed_tx['done'] = True
            self.clock.advance(2)

      self.app.db.tx = wrapped_tx
      try:
        self.app.sweep_widget_bots()
      finally:
        self.app.db.tx = orig_tx
      self.assertTrue(armed_tx['done'])
      sess_s = self.app._audio_sessions[sid_s]
      self.assertEqual(sess_s['status'], 'expired')
      self.assertIsNone(sess_s['offer_sdp'])
      self.assertIsNone(sess_s['viewer_dtls_fingerprint'])
    finally:
      self.app._touch_bot_seen_in_tx = orig_touch

  # 6. Caps, single in-flight claim, bot expiry drops sessions while preserving asset row
  def test_caps_and_bot_expiry_preserves_asset_metadata(self):
    issued = self.issue_bot(ttl_seconds=60)
    bot = self.bot_client(issued['token'])
    asset = self.register_asset(bot)['asset']
    offer = _sdp(candidates=['1 1 udp 2122260223 1.1.1.1 50000 typ host'])

    # Max 4 active sessions per asset.
    sids = [
      self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
      for _ in range(4)
    ]
    st, res = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer})
    self.assertEqual((st, res['error']), (429, 'audio_asset_busy'))

    # Single in-flight claim per bot.
    with ThreadPoolExecutor(max_workers=2) as pool:
      # Drain pending first so the first claim actually waits.
      self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})
      f1 = pool.submit(bot.call, 'POST', f'/api/v1/{self.base_path}/claim?wait=2', {})
      time.sleep(0.25)
      st2, res2 = bot.call('POST', f'/api/v1/{self.base_path}/claim?wait=0', {})
      self.assertEqual((st2, res2['error']), (409, 'claim_poll_in_flight'))
      # Cancel one session or stop wait naturally.
      self.assertEqual(f1.result()[0], 200)

    # Max 10 sessions per minute per viewer (cancel active ones to avoid asset cap).
    for sid in sids:
      self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid}/signal', {'type': 'cancel'})
    for _ in range(6):
      sid = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
      self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid}/signal', {'type': 'cancel'})
    st, res = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer})
    self.assertEqual((st, res['error']), (429, 'audio_session_rate'))

    # Create one fresh active session after 61s rate reset? Instead test expiry directly with a new asset & bot.
    self.clock.advance(61)
    issued2 = self.issue_bot(label='ExpBot', ttl_seconds=60)
    bot2 = self.bot_client(issued2['token'])
    asset2 = self.register_asset(bot2, sha='9' * 64)['asset']
    live_sid = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset2['id'], 'offer_sdp': offer,
    }, 201)['session_id']

    # Expire bot -> active signaling session dropped, asset revoked_at stays NULL, new sessions return 409 source_offline.
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    self.assertIsNone(self.app.db.one('SELECT revoked_at FROM widget_audio_assets WHERE id=?', (asset2['id'],))[0])
    sig = self.api(self.o, 'GET', f'{self.base_path}/sessions/{live_sid}/signal?wait=0')
    self.assertEqual(sig['status'], 'cancelled')
    assets_list = self.api(self.o, 'GET', f'{self.base_path}/assets')['assets']
    a2_view = next(x for x in assets_list if x['id'] == asset2['id'])
    self.assertIs(a2_view['source_online'], False)
    st, res = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {'asset_id': asset2['id'], 'offer_sdp': offer})
    self.assertEqual((st, res['error']), (409, 'source_offline'))

  # 7. Guest access, allow_guest_audio toggle, mDNS answer_sdp preserved, no db.lock hold, lyg_/lygs_ rejected
  def test_guest_access_mdns_preserved_no_dblock_and_bearer_rejected(self):
    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot)['asset']
    mdns = f'{uuid.uuid4()}.local'
    ice_pwd = 'HostInternalPwdToken123456'
    offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'])
    answer = _sdp(candidates=[f'2 1 udp 2122260223 {mdns} 51000 typ host'], ice_pwd=ice_pwd, setup='active')
    canon_answer, _ = validate_sdp(answer)

    # Default off for Guest.
    g_list = self.api(self.g, 'GET', f'{self.base_path}/assets')
    self.assertIs(g_list['allow_guest_audio'], False)
    self.assertIs(g_list['can_transfer'], False)
    st, res = self.g.call('POST', f'/api/v1/{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer})
    self.assertEqual((st, res['error']), (403, 'guest_audio_disabled'))

    # Non-member Guest gets 404.
    st, _ = self.outsider.call('GET', f'/api/v1/{self.base_path}/assets')
    self.assertEqual(st, 404)

    # lyg_ and lygs_ bearers rejected on audio endpoints.
    lyg = Client(self.base, origin=None)
    lyg.token = self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    st, _ = lyg.call('GET', f'/api/v1/{self.base_path}/assets')
    self.assertEqual(st, 401)
    st, _ = lyg.call('POST', f'/api/v1/{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer})
    self.assertEqual(st, 401)
    # Real lygs_ shell bearer from a trusted origin is absent from GUEST_SHELL_API.
    self._trust(self.o, self.g, TRUSTED_HOME)
    shell, _ = self._shell_login('guest373' + self.tag)
    st, _ = shell.call('GET', f'/api/v1/{self.base_path}/assets')
    self.assertEqual(st, 401)
    st, _ = shell.call(
      'POST', f'/api/v1/{self.base_path}/sessions',
      {'asset_id': asset['id'], 'offer_sdp': offer},
    )
    self.assertEqual(st, 401)

    # Owner enables allow_guest_audio -> Guest long-poll does NOT hold db.lock and answer_sdp keeps UUIDv4 .local & ice-pwd!
    self.allow_guest_audio(enabled=True)
    g_list2 = self.api(self.g, 'GET', f'{self.base_path}/assets')
    self.assertIs(g_list2['allow_guest_audio'], True)
    self.assertIs(g_list2['can_transfer'], True)
    sid = self.api(self.g, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
    self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})

    with ThreadPoolExecutor(max_workers=1) as pool:
      wait_fut = pool.submit(self.g.call, 'GET', f'/api/v1/{self.base_path}/sessions/{sid}/signal?wait=3')
      time.sleep(0.25)
      # Concurrent write tx must succeed immediately (proves db.lock is NOT held by Guest long-poll).
      t0 = time.monotonic()
      with self.app.db.tx() as c:
        c.execute("UPDATE meta SET value='ok' WHERE key='audio_lock_probe'")
      self.assertLess(time.monotonic() - t0, 1.0)
      self.api(bot, 'POST', f'{self.base_path}/sessions/{sid}/signal', {'type': 'answer', 'sdp': answer})
      st, sig = wait_fut.result(timeout=5)
      self.assertEqual(st, 200)
      self.assertEqual(sig['answer_sdp'], canon_answer)
      self.assertIn(mdns, sig['answer_sdp'])
      self.assertIn(ice_pwd, sig['answer_sdp'])

    # Mid-wait allow_guest_audio toggle off wakes and rejects Guest with 403.
    sid2 = self.api(self.g, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
    with ThreadPoolExecutor(max_workers=1) as pool:
      wait_fut = pool.submit(self.g.call, 'GET', f'/api/v1/{self.base_path}/sessions/{sid2}/signal?wait=5')
      time.sleep(0.25)
      self.allow_guest_audio(enabled=False)
      st, res = wait_fut.result(timeout=5)
      self.assertEqual((st, res['error']), (403, 'guest_audio_disabled'))

    # Mid-wait Guest revocation wakes and rejects with 403.
    self.allow_guest_audio(enabled=True)
    sid3 = self.api(self.g, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': offer}, 201)['session_id']
    with ThreadPoolExecutor(max_workers=1) as pool:
      wait_fut = pool.submit(self.g.call, 'GET', f'/api/v1/{self.base_path}/sessions/{sid3}/signal?wait=5')
      time.sleep(0.25)
      self.api(self.o, 'DELETE', f'admin/guests/{self.g.pid}')
      st, res = wait_fut.result(timeout=5)
      self.assertEqual((st, res['error']), (403, 'viewer_revoked'))

  # 8. STUN-only config validation & loopback RFC 5389 UDP responder
  def test_stun_config_validation_and_loopback_responder(self):
    with tempfile.TemporaryDirectory() as tmp:
      for bad_urls in (
        'turn:relay.example.com:3478',
        'turns:relay.example.com:5349',
        'stun:user:pw' + '@' + 'stun.example.com:3478',
        'stun:stun.example.com:3478/path',
        'stun:stun.example.com:3478?transport=udp',
        'stun:stun.example.com#frag',
        'stun://stun.example.com:3478',
        'stun:stun.example.com:3478?username=a',
        'stun:stun.example.com:3478?credential=b',
        ','.join(f'stun:s{i}.example.com:3478' for i in range(9)),
      ):
        s = config.Settings(data_dir=tmp, p2p_stun_urls=bad_urls)
        with self.assertRaises(config.ConfigError, msg=bad_urls):
          config.validate(s)

      ok = config.Settings(
        data_dir=tmp,
        p2p_stun_urls='stun:stun.example.com:3478,stuns:[2001:db8::1]:5349',
        p2p_stun_bind='127.0.0.1',
        p2p_stun_port=0,
        p2p_stun_public_host='127.0.0.1',
      )
      config.validate(ok)
      ice = ok.p2p_ice_servers(stun_port=3478)
      self.assertEqual(ice, [
        {'urls': ['stun:stun.example.com:3478']},
        {'urls': ['stuns:[2001:db8::1]:5349']},
        {'urls': ['stun:127.0.0.1:3478']},
      ])
      for entry in ice:
        self.assertEqual(set(entry.keys()), {'urls'})
        self.assertTrue(all(u.startswith(('stun:', 'stuns:')) for u in entry['urls']))

    log_handler = _ListHandler()
    root_log = logging.getLogger('lyra')
    root_log.addHandler(log_handler)
    responder = StunResponder(bind='127.0.0.1', port=0)
    try:
      port = responder.start()
      self.assertGreater(port, 0)
      tx_id = b'\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\xcc'
      req = struct.pack('!HHI12s', BINDING_REQUEST, 0, MAGIC_COOKIE, tx_id)
      with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as cli:
        cli.settimeout(2.0)
        cli.bind(('127.0.0.1', 0))
        cli_port = cli.getsockname()[1]
        # Malformed packet is silently ignored.
        cli.sendto(b'not-a-stun-packet', ('127.0.0.1', port))
        cli.sendto(req, ('127.0.0.1', port))
        resp, _ = cli.recvfrom(512)
      msg_type, msg_len, cookie, rtx = struct.unpack_from('!HHI12s', resp, 0)
      self.assertEqual((msg_type, cookie, rtx), (BINDING_SUCCESS, MAGIC_COOKIE, tx_id))
      atype, alen, _zero, fam, xport = struct.unpack_from('!HHBBH', resp, 20)
      self.assertEqual((atype, alen, fam, msg_len), (ATTR_XOR_MAPPED_ADDRESS, 8, 0x01, 12))
      mapped_port = xport ^ (MAGIC_COOKIE >> 16)
      mapped_ip = bytes(a ^ b for a, b in zip(resp[28:32], struct.pack('!I', MAGIC_COOKIE)))
      self.assertEqual(str(ipaddress.ip_address(mapped_ip)), '127.0.0.1')
      self.assertEqual(mapped_port, cli_port)
      self.assertFalse(any('127.0.0.1' in rec for rec in log_handler.records))
    finally:
      responder.stop()
      responder.stop()  # idempotent
      root_log.removeHandler(log_handler)

  # 8b. Dennis #3561 P2 #3: RFC 5389 §7.3.1 STUN attribute validation & 420 Unknown Attribute
  def test_stun_rfc5389_attribute_validation(self):
    tx_id = b'\xaa\xbb\xcc\xdd\x01\x02\x03\x04\x05\x06\x07\x08'
    peer = ('127.0.0.1', 54321)

    def make_pkt(attrs_bytes):
      return struct.pack('!HHI12s', BINDING_REQUEST, len(attrs_bytes), MAGIC_COOKIE, tx_id) + attrs_bytes

    def pack_attr(atype, val):
      pad = b'\x00' * ((-len(val)) & 3)
      return struct.pack('!HH', atype, len(val)) + val + pad

    # 1. Valid empty Binding Request -> Binding Success.
    resp_empty = build_binding_response(make_pkt(b''), peer)
    self.assertEqual(struct.unpack_from('!H', resp_empty, 0)[0], BINDING_SUCCESS)

    # 2. Unknown comprehension-optional (>= 0x8000) including non-4-byte padded value -> ignored, Binding Success.
    opt_attrs = pack_attr(0x8022, b'Lyra!') + pack_attr(0x8050, b'\x01\x02')
    resp_opt = build_binding_response(make_pkt(opt_attrs), peer)
    self.assertEqual(struct.unpack_from('!H', resp_opt, 0)[0], BINDING_SUCCESS)

    # 3. Unknown comprehension-required (< 0x8000): odd (1) and even (2) + mixed optional -> 420 Unknown Attribute.
    for req_types, extra_opt in (([0x0001], b''), ([0x0010, 0x0022], pack_attr(0x8022, b'abc'))):
      req_attrs = extra_opt + b''.join(pack_attr(t, b'\x00\x00\x00\x00') for t in req_types)
      resp_err = build_binding_response(make_pkt(req_attrs), peer)
      self.assertIsNotNone(resp_err)
      mtype, mlen, cookie, rtx = struct.unpack_from('!HHI12s', resp_err, 0)
      self.assertEqual((mtype, cookie, rtx, 20 + mlen), (BINDING_ERROR, MAGIC_COOKIE, tx_id, len(resp_err)))
      parsed = {}
      pos = 20
      while pos < 20 + mlen:
        at, al = struct.unpack_from('!HH', resp_err, pos)
        pos += 4
        parsed[at] = resp_err[pos:pos + al]
        pos += (al + 3) & ~3
      self.assertIn(ATTR_ERROR_CODE, parsed)
      _z, ecls, enum = struct.unpack_from('!HBB', parsed[ATTR_ERROR_CODE], 0)
      self.assertEqual((ecls, enum, parsed[ATTR_ERROR_CODE][4:]), (4, 20, b'Unknown Attribute'))
      self.assertIn(ATTR_UNKNOWN_ATTRIBUTES, parsed)
      unk_raw = parsed[ATTR_UNKNOWN_ATTRIBUTES]
      self.assertEqual(len(unk_raw), 2 * len(req_types))
      got_types = list(struct.unpack(f'!{len(req_types)}H', unk_raw))
      self.assertEqual(got_types, req_types)

    # 4. Truncated attribute header / overrun length / missing padding -> None (never Binding Success).
    bad_pkts = [
      struct.pack('!HHI12s', BINDING_REQUEST, 4, MAGIC_COOKIE, tx_id) + b'\x00\x01\x00\x08',
      struct.pack('!HHI12s', BINDING_REQUEST, 4, MAGIC_COOKIE, tx_id) + b'\x80\x22\x00\x08',
      struct.pack('!HHI12s', BINDING_REQUEST, 4, MAGIC_COOKIE, tx_id) + b'\x00\x01\x00\x01',
      struct.pack('!HHI12s', BINDING_REQUEST, 2, MAGIC_COOKIE, tx_id) + b'\x00\x01',
      struct.pack('!HHI12s', BINDING_REQUEST, 8, MAGIC_COOKIE, tx_id) + struct.pack('!HH', 0x0001, 5) + b'abcd',
    ]
    for bad in bad_pkts:
      self.assertIsNone(build_binding_response(bad, peer))

  # 9. Zero SDP/IP/mDNS persistence in DB, events, backups, or logs + count-only audit
  def test_zero_persistence_and_count_only_audit(self):
    log_handler = _ListHandler()
    logging.getLogger('lyra').addHandler(log_handler)
    try:
      bot = self.bot_client(self.issue_bot()['token'])
      asset = self.register_asset(bot)['asset']
      sentinel_ip = '93.184.216.34'
      sentinel_mdns = f'{uuid.uuid4()}.local'
      sentinel_pwd = 'ZeroPersistIcePwd998877'
      offer = _sdp(candidates=[f'1 1 udp 2122260223 {sentinel_ip} 50000 typ host'], ice_pwd=sentinel_pwd)
      answer = _sdp(candidates=[f'2 1 udp 2122260223 {sentinel_mdns} 51000 typ host'], ice_pwd=sentinel_pwd, setup='active')
      sid = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
        'asset_id': asset['id'], 'offer_sdp': offer,
      }, 201)['session_id']
      self.api(bot, 'POST', f'{self.base_path}/claim?wait=0', {})
      self.api(bot, 'POST', f'{self.base_path}/sessions/{sid}/signal', {'type': 'answer', 'sdp': answer})
      self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid}/signal', {
        'type': 'complete', 'outcome': 'verified', 'bytes_transferred': 2048,
      })
      # Audit row is strictly count-only.
      ev = self.app.db.one(
        "SELECT detail_json FROM widget_bot_events WHERE widget_message_id=? AND event_kind='audio_transfer' ORDER BY id DESC LIMIT 1",
        (self.mid,),
      )
      self.assertIsNotNone(ev)
      detail = json.loads(ev[0])
      self.assertEqual(detail, {
        'asset_id': asset['id'], 'viewer_id': self.o.pid, 'mode': 'direct', 'outcome': 'verified', 'bytes': 2048,
      })
      with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / 'snap.sqlite'
        backup.backup(self.settings.db_path, snap)
        blob = snap.read_bytes().decode('latin-1')
        for secret in (sentinel_ip, sentinel_mdns, sentinel_pwd, 'webrtc-datachannel'):
          self.assertNotIn(secret, blob)
          self.assertFalse(any(secret in rec for rec in log_handler.records))
    finally:
      logging.getLogger('lyra').removeHandler(log_handler)

  # 10. Task #384: ice-options allowlist, shared RFC 6890 IP table, sender SDP sanitizer
  def test_task384_ice_options_rfc6890_and_sender_sanitizer(self):
    import importlib.util
    import ipaddress
    from lyra_server.widget_audio import _is_public_unicast_ip

    sender_path = Path(__file__).resolve().parents[2] / 'connectors' / 'audio-sender' / 'lyra_audio_sender.py'
    spec = importlib.util.spec_from_file_location('audio_sender_mod', str(sender_path))
    sender_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sender_mod)

    mdns = f'{uuid.uuid4()}.local'

    # (a) a=ice-options strict token allowlist & canonical order.
    for raw_opt, expected_line in (
      ('trickle', 'a=ice-options:trickle\r\n'),
      ('renomination', 'a=ice-options:renomination\r\n'),
      ('trickle renomination', 'a=ice-options:trickle renomination\r\n'),
      ('renomination trickle', 'a=ice-options:trickle renomination\r\n'),
    ):
      out, _fp = validate_sdp(_sdp(
        candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'],
        extra_lines=[f'a=ice-options:{raw_opt}'],
      ))
      self.assertIn(expected_line, out)
    # Also allowed at session level (singleton across session + media).
    out_sess, _fp = validate_sdp(_sdp(
      candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'],
      session_extra=['a=ice-options:renomination trickle'],
    ))
    self.assertIn('a=ice-options:trickle renomination\r\n', out_sess)
    for bad_sdp in (
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], extra_lines=['a=ice-options:']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], extra_lines=['a=ice-options:trickle  renomination']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], extra_lines=['a=ice-options:trickle\trenomination']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], extra_lines=['a=ice-options:trickle trickle']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], extra_lines=['a=ice-options:ice2']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], extra_lines=['a=ice-options:trickle google-ice']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], extra_lines=['a=ice-options:trickle', 'a=ice-options:renomination']),
      _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'], session_extra=['a=ice-options:trickle'], extra_lines=['a=ice-options:renomination']),
    ):
      with self.assertRaises(ApiError) as cm:
        validate_sdp(bad_sdp)
      self.assertEqual(cm.exception.status, 422, bad_sdp)

    # (b) Exact shared RFC 6890 + multicast vector table (mirrors test_task373_frontend_unit.js).
    j4 = lambda *p: '.'.join(str(x) for x in p)
    vectors = [
      # Non-public IPv4 (14 CIDRs)
      (j4(0, 1, 2, 3), False),
      (j4(10, 0, 0, 5), False),
      (j4(100, 64, 0, 1), False),
      (j4(100, 127, 255, 254), False),
      (j4(127, 0, 0, 1), False),
      (j4(169, 254, 1, 2), False),
      (j4(172, 16, 0, 1), False),
      (j4(172, 31, 255, 254), False),
      (j4(192, 0, 0, 1), False),
      (j4(192, 0, 2, 1), False),
      (j4(192, 168, 1, 42), False),
      (j4(198, 18, 0, 1), False),
      (j4(198, 19, 255, 254), False),
      (j4(198, 51, 100, 1), False),
      (j4(203, 0, 113, 1), False),
      (j4(224, 0, 0, 1), False),
      (j4(239, 255, 255, 250), False),
      (j4(240, 0, 0, 1), False),
      (j4(255, 255, 255, 255), False),
      # Public IPv4 boundaries
      (j4(1, 1, 1, 1), True),
      (j4(8, 8, 8, 8), True),
      (j4(93, 184, 216, 34), True),
      (j4(100, 63, 255, 255), True),
      (j4(100, 128, 0, 1), True),
      (j4(172, 15, 255, 255), True),
      (j4(172, 32, 0, 1), True),
      (j4(198, 17, 255, 255), True),
      (j4(198, 20, 0, 1), True),
      (j4(223, 255, 255, 254), True),
      # Non-public IPv6 (12 CIDRs)
      ('::', False),
      ('::1', False),
      ('::ffff:8.8.8.8', False),
      ('::ffff:' + j4(192, 168, 1, 1), False),
      ('64:ff9b::8.8.8.8', False),
      ('64:ff9b:1::1', False),
      ('100::1', False),
      ('2001::1', False),
      ('2001:1ff::1', False),
      ('2001:db8::1', False),
      ('2002:c000:0201::1', False),
      ('fc00::1', False),
      ('fd12:3456::1', False),
      ('fe80::1', False),
      ('ff02::1', False),
      # Public IPv6 boundaries
      ('2001:200::1', True),
      ('2606:4700:4700::1111', True),
      ('2001:4860:4860::8888', True),
    ]
    for addr, expected in vectors:
      ip_obj = ipaddress.ip_address(addr)
      self.assertIs(_is_public_unicast_ip(ip_obj), expected, f'widget_audio {addr}')
      self.assertIs(sender_mod.is_public_unicast_ip(addr), expected, f'sender {addr}')

    # (c) Sender sanitize_outgoing_sdp: drops private/non-public/scoped host, scrubs srflx raddr/rport,
    #     normalizes c=, keeps relay/unknown hostnames verbatim so validate_sdp rejects them.
    priv_v4 = j4(192, 168, 1, 42)
    cgnat_v4 = j4(100, 64, 12, 34)
    raw_ans = _sdp(
      c_line=f'c=IN IP4 {priv_v4}',
      candidates=[
        f'1 1 udp 2122260223 {priv_v4} 50000 typ host',
        f'2 1 udp 2122260223 {cgnat_v4} 50001 typ host',
        '3 1 udp 2122260223 fd12:3456::1 50002 typ host',
        '4 1 udp 2122260223 64:ff9b::8.8.8.8 50003 typ host',
        '5 1 udp 2122260223 fe80::1%en0 50004 typ host',
        f'6 1 udp 2122260223 {mdns} 50005 typ host',
        '7 1 udp 2122260223 93.184.216.34 50006 typ host',
        f'8 1 udp 1686052607 8.8.8.8 50007 typ srflx raddr {priv_v4} rport 50007 generation 0',
      ],
      extra_lines=['a=ice-options:renomination trickle'],
      setup='active',
    )
    san = sender_mod.sanitize_outgoing_sdp(raw_ans)
    self.assertIn('c=IN IP4 0.0.0.0\r\n', san)
    for leaked in (priv_v4, cgnat_v4, 'fd12:3456::1', '64:ff9b::8.8.8.8', 'fe80::1%en0'):
      self.assertNotIn(leaked, san)
    self.assertIn(mdns, san)
    self.assertIn('93.184.216.34', san)
    self.assertIn('8.8.8.8 50007 typ srflx raddr 0.0.0.0 rport 0 generation 0', san)
    canon, _fp = validate_sdp(san)
    self.assertIn('a=ice-options:trickle renomination\r\n', canon)

    # Loopback srflx preserved intact for local tests (never rewritten to public/dropped).
    loop_ans = _sdp(
      c_line='c=IN IP4 127.0.0.1',
      candidates=['1 1 udp 1686052607 127.0.0.1 50007 typ srflx raddr 127.0.0.1 rport 50007'],
      setup='active',
    )
    san_loop = sender_mod.sanitize_outgoing_sdp(loop_ans)
    self.assertIn('127.0.0.1 50007 typ srflx raddr 0.0.0.0 rport 0', san_loop)
    validate_sdp(san_loop, allow_loopback_srflx=True)
    with self.assertRaises(ApiError):
      validate_sdp(san_loop, allow_loopback_srflx=False)

    # Relay and unknown hostnames remain verbatim -> fail closed at validate_sdp.
    for fail_sdp in (
      _sdp(candidates=[f'1 1 udp 100 8.8.8.8 50000 typ relay raddr {priv_v4} rport 50000']),
      _sdp(candidates=['1 1 udp 2122260223 mybox.local 50000 typ host']),
    ):
      san_fail = sender_mod.sanitize_outgoing_sdp(fail_sdp)
      with self.assertRaises(ApiError) as cm_f:
        validate_sdp(san_fail)
      self.assertEqual(cm_f.exception.status, 422)


if __name__ == '__main__':
  unittest.main()
