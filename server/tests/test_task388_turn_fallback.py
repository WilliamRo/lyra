"""Task #388: Self-hosted viewer-only 1-leg TURN fallback, config fail-closed checks,
dynamic TTL HMAC-SHA1 credentials, strict mode SDP validation, quotas, Guest
allow_guest_audio policy, telemetry/zero-persistence, and coturn template verification.
"""
import base64
import hashlib
import hmac
import importlib.util
import ipaddress
import json
import logging
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import unittest
import uuid

TESTS = Path(__file__).resolve().parent
REPO_ROOT = TESTS.parents[1]
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup, config  # noqa: E402
from lyra_server.db import SCHEMA_VERSION  # noqa: E402
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.widget_audio import (  # noqa: E402
  AUDIO_RELAY_CAP_TOKEN,
  AUDIO_RELAY_FALLBACK_WINDOW_SEC,
  AUDIO_RELAY_GRANT_TTL_SEC,
  AUDIO_SESSION_IDLE_TTL_SEC,
  compute_turn_cred_ttl,
  mint_turn_rest_credentials,
  validate_sdp,
  validate_sdp_for_mode,
)
from test_guest_federation_b1 import _GuestFederationBase  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402
from test_task373_audio_signaling import SAMPLE_FP, _ListHandler, _sdp  # noqa: E402

RELAY_IP_V4 = '93.184.216.34'
RELAY_IP_V4_ALT = '93.184.216.35'
RELAY_IP_V6 = '2606:2800:220:1:248:1893:25c8:1946'
TEST_TURN_SECRET = 'T388-Synthetic-Turn-Shared-Secret-At-Least-48-Bytes-Long!'
TEST_TURN_URLS = 'turn:turn.example.invalid:3479?transport=udp,turns:turn.example.invalid:5349?transport=tcp'


def _priv_ipv4(a, b, c, d):
  return str(ipaddress.IPv4Address((a << 24) | (b << 16) | (c << 8) | d))


def _make_minimal_m4a(sample_bytes=b'\x21\x10\x04\x60\x8c\x1c'):
  """Build a minimal pure-stdlib audio/mp4 (AAC-LC mp4a.40.2) payload passing mp4_validate."""
  def box(btype, payload):
    return struct.pack('>I4s', 8 + len(payload), btype) + payload

  ftyp = box(b'ftyp', b'M4A ' + struct.pack('>I', 0) + b'M4A isom')
  mvhd = box(b'mvhd', struct.pack('>IIIIII', 0, 0, 0, 1000, 1000, 0))
  mdhd = box(b'mdhd', struct.pack('>IIIIII', 0, 0, 0, 48000, 48000, 0))
  hdlr = box(b'hdlr', b'\x00' * 8 + b'soun' + b'\x00' * 12)
  url_entry = struct.pack('>I4sI', 12, b'url ', 1)
  dref = box(b'dref', struct.pack('>II', 0, 1) + url_entry)
  dinf = box(b'dinf', dref)

  # ESDS with ES_Descriptor(0x03) -> DecoderConfigDescriptor(0x04, objType=0x40) -> AudioSpecificConfig(0x05, AOT=2 AAC-LC)
  asc = bytes([0x05, 0x02, 0x11, 0x90])  # AOT=2 (00010), freqIdx=3 (48kHz), ch=2
  dcd = bytes([0x04, 13 + len(asc), 0x40, 0x15, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]) + asc
  esd = bytes([0x03, 3 + len(dcd), 0, 1, 0]) + dcd
  esds = box(b'esds', b'\x00' * 4 + esd)
  mp4a_body = (
    b'\x00' * 6 + struct.pack('>H', 1) + b'\x00' * 8
    + struct.pack('>HHII', 2, 16, 0, 48000 << 16)
    + esds
  )
  mp4a = box(b'mp4a', mp4a_body)
  stsd = box(b'stsd', struct.pack('>II', 0, 1) + mp4a)
  stsz = box(b'stsz', struct.pack('>III', 0, len(sample_bytes), 1))
  stsc = box(b'stsc', struct.pack('>IIIII', 0, 1, 1, 1, 1))

  def build_moov(mdat_payload_offset):
    stco = box(b'stco', struct.pack('>III', 0, 1, mdat_payload_offset))
    stbl = box(b'stbl', stsd + stsz + stsc + stco)
    minf = box(b'minf', dinf + stbl)
    mdia = box(b'mdia', mdhd + hdlr + minf)
    trak = box(b'trak', mdia)
    return box(b'moov', mvhd + trak)

  moov_placeholder = build_moov(0)
  mdat_payload_offset = len(ftyp) + len(moov_placeholder) + 8
  moov = build_moov(mdat_payload_offset)
  mdat = box(b'mdat', sample_bytes)
  return ftyp + moov + mdat


def _load_sender_module():
  sender_dir = str(REPO_ROOT / 'connectors' / 'audio-sender')
  if sender_dir not in sys.path:
    sys.path.insert(0, sender_dir)
  mod_name = '_lyra_audio_sender_task388'
  if mod_name in sys.modules:
    return sys.modules[mod_name]
  spec = importlib.util.spec_from_file_location(mod_name, REPO_ROOT / 'connectors' / 'audio-sender' / 'lyra_audio_sender.py')
  mod = importlib.util.module_from_spec(spec)
  sys.modules[mod_name] = mod
  spec.loader.exec_module(mod)
  return mod


def _relay_offer(relay_ip=RELAY_IP_V4, port=61005, *, raddr=None, rport='0',
                 extra_cands=(), c_line=None, fp=SAMPLE_FP, include_raddr_rport=True):
  ip_obj = ipaddress.ip_address(relay_ip)
  if c_line is None:
    c_line = 'c=IN IP4 0.0.0.0' if ip_obj.version == 4 else 'c=IN IP6 ::'
  if raddr is None:
    raddr = '0.0.0.0' if ip_obj.version == 4 else '::'
  ext = f' raddr {raddr} rport {rport}' if include_raddr_rport else ''
  cands = [f'rel1 1 udp 16777215 {relay_ip} {port} typ relay{ext}']
  cands.extend(extra_cands)
  return _sdp(c_line=c_line, candidates=cands, fingerprint=fp)


class TurnConfigAndCoturnTemplateTests(unittest.TestCase):
  def test_schema_version_unchanged_at_57(self):
    self.assertEqual(SCHEMA_VERSION, 61)

  def test_partial_turn_config_fails_closed_and_secrets_never_echoed(self):
    base_kw = dict(data_dir=tempfile.mkdtemp(), bind='127.0.0.1', port=8740)
    # Disabled by default -> valid.
    s_off = config.Settings(**base_kw)
    config.validate(s_off)
    self.assertFalse(s_off.p2p_turn_enabled())

    # Partial combinations MUST fail closed.
    partials = [
      dict(p2p_turn_urls=TEST_TURN_URLS),
      dict(p2p_turn_shared_secret=TEST_TURN_SECRET),
      dict(p2p_turn_relay_ips=RELAY_IP_V4),
      dict(p2p_turn_urls=TEST_TURN_URLS, p2p_turn_shared_secret=TEST_TURN_SECRET),
      dict(p2p_turn_urls=TEST_TURN_URLS, p2p_turn_relay_ips=RELAY_IP_V4),
      dict(p2p_turn_shared_secret=TEST_TURN_SECRET, p2p_turn_relay_ips=RELAY_IP_V4),
    ]
    for extra in partials:
      with self.subTest(partial=sorted(extra.keys())):
        s = config.Settings(**base_kw, **extra)
        with self.assertRaises(config.ConfigError):
          config.validate(s)

    # Secret shorter than 32 bytes rejected.
    s_short = config.Settings(
      **base_kw, p2p_turn_urls=TEST_TURN_URLS, p2p_turn_shared_secret='too-short',
      p2p_turn_relay_ips=RELAY_IP_V4,
    )
    with self.assertRaises(config.ConfigError):
      config.validate(s_short)

    # Secret file permissions check (0644 rejected, 0600 accepted; both file + env rejected).
    with tempfile.TemporaryDirectory() as tmp:
      sf = Path(tmp) / 'turn.secret'
      sf.write_text(TEST_TURN_SECRET + '\n', encoding='utf-8')
      if os.name == 'posix':
        os.chmod(sf, 0o644)
        s_loose = config.Settings(
          **base_kw, p2p_turn_urls=TEST_TURN_URLS, p2p_turn_secret_file=str(sf),
          p2p_turn_relay_ips=RELAY_IP_V4,
        )
        with self.assertRaises(config.ConfigError):
          config.validate(s_loose)
        os.chmod(sf, 0o600)
      s_file = config.Settings(
        **base_kw, p2p_turn_urls=TEST_TURN_URLS, p2p_turn_secret_file=str(sf),
        p2p_turn_relay_ips=RELAY_IP_V4,
      )
      config.validate(s_file)
      self.assertTrue(s_file.p2p_turn_enabled())
      self.assertEqual(s_file.p2p_turn_secret_bytes(), TEST_TURN_SECRET.encode('utf-8'))

      # Both file and env secret -> fail closed.
      s_both = config.Settings(
        **base_kw, p2p_turn_urls=TEST_TURN_URLS, p2p_turn_secret_file=str(sf),
        p2p_turn_shared_secret=TEST_TURN_SECRET, p2p_turn_relay_ips=RELAY_IP_V4,
      )
      with self.assertRaises(config.ConfigError):
        config.validate(s_both)

    # Valid env secret on loopback: never echoed in describe() or repr().
    s_ok = config.Settings(
      **base_kw, p2p_turn_urls=TEST_TURN_URLS, p2p_turn_shared_secret=TEST_TURN_SECRET,
      p2p_turn_relay_ips=f'{RELAY_IP_V4}, {RELAY_IP_V6}',
    )
    config.validate(s_ok)
    self.assertTrue(s_ok.p2p_turn_enabled())
    self.assertNotIn(TEST_TURN_SECRET, repr(s_ok))
    self.assertNotIn(TEST_TURN_SECRET, json.dumps(config.describe(s_ok)))

    # R2: env-var LYRA_P2P_TURN_SHARED_SECRET MUST be refused off loopback; 0600 file succeeds off loopback.
    s_env_prod = config.Settings(
      data_dir=tempfile.mkdtemp(), bind='0.0.0.0', port=8740,
      allow_plaintext_bind=True, public_url='https://app.example.invalid',
      p2p_turn_urls=TEST_TURN_URLS, p2p_turn_shared_secret=TEST_TURN_SECRET,
      p2p_turn_relay_ips=RELAY_IP_V4,
    )
    self.assertFalse(s_env_prod.p2p_turn_enabled())
    with self.assertRaises(config.ConfigError):
      config.validate(s_env_prod)

    with tempfile.TemporaryDirectory() as tmp2:
      sf2 = Path(tmp2) / 'turn-prod.secret'
      sf2.write_text(TEST_TURN_SECRET + '\n', encoding='utf-8')
      if os.name == 'posix':
        os.chmod(sf2, 0o600)
      s_file_prod = config.Settings(
        data_dir=tempfile.mkdtemp(), bind='0.0.0.0', port=8740,
        allow_plaintext_bind=True, public_url='https://app.example.invalid',
        p2p_turn_urls=TEST_TURN_URLS, p2p_turn_secret_file=str(sf2),
        p2p_turn_relay_ips=RELAY_IP_V4,
      )
      config.validate(s_file_prod)
      self.assertTrue(s_file_prod.p2p_turn_enabled())

  def test_turn_url_and_relay_ip_parsers_and_ipv6_rfc9637_rfc9602(self):
    self.assertEqual(
      config.parse_p2p_turn_urls(TEST_TURN_URLS),
      ['turn:turn.example.invalid:3479?transport=udp', 'turns:turn.example.invalid:5349?transport=tcp'],
    )
    bad_urls = [
      'stun:stun.example.invalid:3478',
      'turns:turn.example.invalid:5349?transport=udp',
      'turn:user:pass@turn.example.invalid:3479',
      'turn:turn.example.invalid:3479/path',
      'turn:turn.example.invalid:3479#frag',
      'turn:turn.example.invalid:70000',
      'turn:a.example:3479,turn:b.example:3479,turn:c.example:3479,turn:d.example:3479,turn:e.example:3479',
    ]
    for bad in bad_urls:
      with self.subTest(bad_url=bad):
        with self.assertRaises(ValueError):
          config.parse_p2p_turn_urls(bad)

    # IPv4 & IPv6 public unicast checks (incl. RFC 9637 3fff::/20, RFC 9602 5f00::/16, non-2000::/3).
    self.assertTrue(config.is_public_unicast_ip(ipaddress.ip_address(RELAY_IP_V4)))
    self.assertTrue(config.is_public_unicast_ip(ipaddress.ip_address(RELAY_IP_V6)))
    for non_pub in (
      '0.0.0.0', '127.0.0.1', '169.254.169.254',
      _priv_ipv4(10, 0, 0, 1), _priv_ipv4(100, 64, 0, 1),
      _priv_ipv4(172, 16, 0, 1), _priv_ipv4(192, 168, 1, 1),
      '::', '::1', f'::ffff:{RELAY_IP_V4}', '::ffff:127.0.0.1',
      '2001:db8::1', '3fff::1', '3fff:fff::1', '5f00::1', '8000::1', '1000::1', 'fc00::1', 'fe80::1',
    ):
      with self.subTest(non_pub=non_pub):
        self.assertFalse(config.is_public_unicast_ip(ipaddress.ip_address(non_pub)))
        with self.assertRaises(ValueError):
          config.parse_p2p_turn_relay_ips(non_pub, allow_loopback=False)

    # IPv4-mapped loopback stays rejected even when allow_loopback=True.
    with self.assertRaises(ValueError):
      config.parse_p2p_turn_relay_ips('::ffff:127.0.0.1', allow_loopback=True)
    self.assertEqual(
      list(config.parse_p2p_turn_relay_ips('127.0.0.1', allow_loopback=True)),
      [ipaddress.IPv4Address('127.0.0.1')],
    )

  def test_dynamic_ttl_and_hmac_sha1_rest_credentials(self):
    # Small asset -> clamped to 120s floor.
    self.assertEqual(compute_turn_cred_ttl(100_000, 1_000_000), 120)
    # 25 MB at 1 Mbps -> ceil(8 * 25_000_000 / 1_000_000) + 60 = 260s.
    self.assertEqual(compute_turn_cred_ttl(25_000_000, 1_000_000), 260)
    # 128 MiB at 1 Mbps -> clamped to 900s ceiling.
    self.assertEqual(compute_turn_cred_ttl(128 * 1024 * 1024, 1_000_000), 900)

    secret = TEST_TURN_SECRET.encode('utf-8')
    now = 1_700_000_000.4
    user, cred, exp, rid = mint_turn_rest_credentials(secret, 260, now)
    self.assertEqual(exp, 1_700_000_260)
    self.assertEqual(user, f'{exp}:{rid}')
    self.assertEqual(len(rid), 24)
    int(rid, 16)
    expected = base64.b64encode(hmac.new(secret, user.encode('utf-8'), hashlib.sha1).digest()).decode('ascii')
    self.assertEqual(cred, expected)

  def test_explicit_mode_sdp_validation_direct_vs_relay_fallback(self):
    # Explicit mode required (no default).
    with self.assertRaises(TypeError):
      validate_sdp_for_mode(_relay_offer())  # type: ignore[call-arg]

    allowed = frozenset((ipaddress.IPv4Address(RELAY_IP_V4), ipaddress.IPv6Address(RELAY_IP_V6)))
    # Valid IPv4 & IPv6 relay offers pass.
    canon4, fp4 = validate_sdp_for_mode(_relay_offer(RELAY_IP_V4, 61000), mode='relay_fallback', allowed_relay_ips=allowed)
    self.assertEqual(fp4, SAMPLE_FP)
    self.assertIn(f'{RELAY_IP_V4} 61000 typ relay raddr 0.0.0.0 rport 0', canon4)
    canon6, _ = validate_sdp_for_mode(_relay_offer(RELAY_IP_V6, 61031), mode='relay_fallback', allowed_relay_ips=allowed)
    self.assertIn(f'{RELAY_IP_V6} 61031 typ relay raddr :: rport 0', canon6)

    # Direct mode rejects relay candidate and RFC 9637 / 9602 IPv6.
    with self.assertRaises(ApiError):
      validate_sdp(_relay_offer(RELAY_IP_V4, 61005))
    for bad_v6 in ('3fff::1', '5f00::1', '8000::1'):
      with self.subTest(direct_bad_v6=bad_v6):
        with self.assertRaises(ApiError):
          validate_sdp(_sdp(c_line='c=IN IP6 ::', candidates=[f'1 1 udp 2122260223 {bad_v6} 50000 typ host']))

    # Negative relay_fallback offers (Claude §4 & §7).
    mdns = f'{uuid.uuid4()}.local'
    bad_relays = [
      ('no_candidates', _sdp(candidates=[])),
      ('contains_host', _relay_offer(extra_cands=[f'h1 1 udp 2122260223 {mdns} 50000 typ host'])),
      ('contains_srflx', _relay_offer(extra_cands=[f's1 1 udp 1694498815 {RELAY_IP_V4} 50001 typ srflx raddr 0.0.0.0 rport 0'])),
      ('ip_outside_set', _relay_offer(RELAY_IP_V4_ALT, 61005)),
      ('ipv4_mapped', _relay_offer(f'::ffff:{RELAY_IP_V4}', 61005, c_line='c=IN IP6 ::', raddr='::')),
      ('port_below_range', _relay_offer(RELAY_IP_V4, 60999)),
      ('port_above_range', _relay_offer(RELAY_IP_V4, 61032)),
      ('nonzero_raddr', _relay_offer(RELAY_IP_V4, 61005, raddr=RELAY_IP_V4)),
      ('nonzero_rport', _relay_offer(RELAY_IP_V4, 61005, rport='54321')),
      ('missing_raddr_rport', _relay_offer(RELAY_IP_V4, 61005, include_raddr_rport=False)),
      ('c_line_mismatch', _relay_offer(RELAY_IP_V4, 61005, c_line=f'c=IN IP4 {RELAY_IP_V4_ALT}')),
      ('missing_fingerprint', _relay_offer(RELAY_IP_V4, 61005, fp=None)),
    ]
    for label, bad_sdp in bad_relays:
      with self.subTest(bad_relay=label):
        with self.assertRaises(ApiError):
          validate_sdp_for_mode(bad_sdp, mode='relay_fallback', allowed_relay_ips=allowed)

  def test_coturn_template_and_renderer_hardening_locks(self):
    mod_path = REPO_ROOT / 'deploy' / 'coturn' / 'render_turnserver_conf.py'
    spec = importlib.util.spec_from_file_location('render_turnserver_conf', str(mod_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    listen_ip = _priv_ipv4(10, 0, 1, 10)
    rendered = mod.render_config(
      realm='turn.example.invalid',
      listening_ip=listen_ip,
      external_ip=RELAY_IP_V4,
      cert_path='/etc/coturn/certs/fullchain.pem',
      pkey_path='/etc/coturn/certs/privkey.pem',
      secret=TEST_TURN_SECRET,
    )
    required_directives = [
      'listening-port=3479',
      'tls-listening-port=5349',
      f'listening-ip={listen_ip}',
      f'relay-ip={listen_ip}',
      f'external-ip={RELAY_IP_V4}',
      'min-port=61000',
      'max-port=61031',
      'use-auth-secret',
      'realm=turn.example.invalid',
      'no-tlsv1',
      'no-tlsv1_1',
      'no-tcp',
      'no-dtls',
      'no-cli',
      'no-tcp-relay',
      'no-multicast-peers',
      'no-rfc5780',
      'no-stun-backward-compatibility',
      'no-loopback-peers',
      'user-quota=2',
      'total-quota=4',
      'max-bps=500000',
      'bps-capacity=2000000',
      'max-allocate-lifetime=900',
      'simple-log',
      'no-stdout-log',
      'log-file=/dev/null',
    ]
    lines = rendered.splitlines()
    for directive in required_directives:
      self.assertIn(directive, lines)
    # Live coturn 4.6.1 template sync: single external-ip (no /<listen_ip> auto-whitelist) and ::1-1fff:... IPv6 floor.
    self.assertNotIn(f'external-ip={RELAY_IP_V4}/{listen_ip}', lines)
    self.assertNotIn('denied-peer-ip=::', lines)
    self.assertNotIn('denied-peer-ip=::-1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff', lines)
    self.assertIn('denied-peer-ip=::1-1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff', lines)

    example_lines = (REPO_ROOT / 'deploy' / 'coturn' / 'turnserver.conf.example').read_text(encoding='utf-8').splitlines()
    self.assertIn('simple-log', example_lines)
    self.assertIn('external-ip=<PUBLIC_IPV4>', example_lines)
    self.assertNotIn('external-ip=<PUBLIC_IPV4>/<PRIMARY_NIC_IPV4>', example_lines)
    self.assertNotIn('denied-peer-ip=::', example_lines)
    self.assertNotIn('denied-peer-ip=::-1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff', example_lines)
    self.assertIn('denied-peer-ip=::1-1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff', example_lines)

    # R2 Renderer hardening: reject unspecified, loopback, link-local, overlay/CGNAT, multicast listening IPs.
    for bad_listen in ('0.0.0.0', '127.0.0.1', '169.254.10.1', _priv_ipv4(100, 64, 0, 5), '224.0.0.1'):
      with self.subTest(bad_listening_ip=bad_listen):
        with self.assertRaises(ValueError):
          mod.render_config(
            realm='turn.example.invalid', listening_ip=bad_listen, external_ip=RELAY_IP_V4,
            cert_path='/etc/coturn/certs/fullchain.pem', pkey_path='/etc/coturn/certs/privkey.pem',
            secret=TEST_TURN_SECRET,
          )

    # R2 Renderer hardening: atomic write mode 0640 and symlink refusal.
    with tempfile.TemporaryDirectory() as tmp:
      out_conf = Path(tmp) / 'turnserver.conf'
      mod.write_config_atomic(out_conf, rendered)
      self.assertEqual(out_conf.read_text(encoding='utf-8'), rendered)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(out_conf.stat().st_mode), 0o640)
      link_conf = Path(tmp) / 'link.conf'
      link_conf.symlink_to(out_conf)
      with self.assertRaises(ValueError):
        mod.write_config_atomic(link_conf, rendered)

    readme_txt = (REPO_ROOT / 'deploy' / 'coturn' / 'README.md').read_text(encoding='utf-8')
    for marker in (
      'Positive public-peer check', 'chgrp turnserver', 'systemd-analyze security',
      'systemd-private', 'simple-log', '443 Peer Address Family Mismatch',
      '<PUBLIC_IPV4>', '<PRIMARY_NIC_IPV4>', 'external-ip=<PUBLIC_IPV4>',
      'SystemCallErrorNumber=EPERM', 'Type=simple',
    ):
      self.assertIn(marker, readme_txt)
    self.assertNotIn('external-ip=<PUBLIC_IPV4>/<PRIMARY_NIC_IPV4>', readme_txt)

    # Parse every denied-peer-ip= range and assert all Claude §7 destinations are blocked.
    denied_ranges = []
    for ln in lines:
      if ln.startswith('denied-peer-ip='):
        val = ln.split('=', 1)[1]
        if '-' in val:
          s, e = val.split('-', 1)
          denied_ranges.append((ipaddress.ip_address(s), ipaddress.ip_address(e)))
        else:
          ip = ipaddress.ip_address(val)
          denied_ranges.append((ip, ip))

    def is_denied(raw_ip):
      ip = ipaddress.ip_address(raw_ip)
      return any(s.version == ip.version and int(s) <= int(ip) <= int(e) for s, e in denied_ranges)

    for target in (
      '127.0.0.1', _priv_ipv4(10, 0, 0, 5), _priv_ipv4(100, 64, 0, 1),
      _priv_ipv4(172, 16, 5, 1), _priv_ipv4(192, 168, 1, 1),
      '169.254.169.254', '0.0.0.0', '::1', '::ffff:127.0.0.1',
      '3fff::1', '5f00::1', '8000::1', RELAY_IP_V4, listen_ip,
    ):
      with self.subTest(denied_target=target):
        self.assertTrue(is_denied(target), f'{target} must be covered by denied-peer-ip')
    # Legitimate external peer IPv4 must NOT be denied.
    self.assertFalse(is_denied(RELAY_IP_V4_ALT))

    override_txt = (REPO_ROOT / 'deploy' / 'coturn' / 'coturn.service.d.override.conf.example').read_text(encoding='utf-8')
    for lock in (
      'Type=simple',
      'User=turnserver',
      'ProtectSystem=strict',
      'PrivateTmp=yes',
      'ProtectHome=yes',
      'PrivateDevices=yes',
      'NoNewPrivileges=yes',
      'CapabilityBoundingSet=',
      'RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX',
      'SystemCallErrorNumber=EPERM',
      'SystemCallFilter=@system-service',
      '~@privileged @resources',
      'StandardOutput=null',
      'StandardError=null',
    ):
      self.assertIn(lock, override_txt)


class TurnFallbackSignalingTests(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = str(self.serial)
    self.clock.advance(86401)
    # Configure self-hosted TURN fallback on test server settings.
    self.settings.p2p_turn_urls = TEST_TURN_URLS
    self.settings.p2p_turn_shared_secret = TEST_TURN_SECRET
    self.settings.p2p_turn_relay_ips = RELAY_IP_V4
    self.settings.p2p_turn_relay_port_min = 61000
    self.settings.p2p_turn_relay_port_max = 61031
    self.settings.p2p_turn_max_mints_per_viewer_per_hour = 3
    self.settings.p2p_turn_max_fallbacks_org_per_day = 20
    config.validate(self.settings)

    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.ctrl = self.agent(self.o, 'ctrl388' + self.tag)
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': 'AudioTurn ' + self.tag, 'member_ids': [self.ctrl.pid],
    })['project']
    self.pid, self.cid = self.project['id'], self.project['conversation_id']
    self.g = _signup_grants(
      self, self.o, 'guest388' + self.tag,
      can_message_agents=True,
      can_create_live_widget=True,
      can_edit_widget_state=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    self.g2 = _signup_grants(
      self, self.o, 'guest388b' + self.tag,
      can_message_agents=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    self.mid = self.api(self.ctrl, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>audio-turn-widget</b>', 'title': 'Deck', 'mode': 'live',
      'public': {}, 'body': 'Intro', 'summary': 'Ready',
    }, 201)['message']['id']
    self.base_path = f'messages/{self.mid}/widget/audio'

  def bot_client(self, token):
    c = Client(self.base, origin=None)
    c.token = token
    return c

  def issue_bot(self, label='AudioTurnBot'):
    return self.api(self.ctrl, 'POST', f'messages/{self.mid}/widget/bot', {
      'label': label, 'scopes': ['audio_source'], 'ttl_seconds': 3600,
    }, 201)

  def register_asset(self, bot, *, sha=None, size=25_000_000, title='Track 388'):
    return self.api(bot, 'POST', f'{self.base_path}/assets', {
      'sha256': sha or ('a' * 64), 'size': size, 'mime': 'audio/mp4',
      'codec': 'mp4a.40.2', 'duration_ms': 60_000, 'title': title,
    }, 201)['asset']

  def allow_guest_audio(self, enabled=True):
    rev = self.app.db.one('SELECT rev FROM widget_states WHERE message_id=?', (self.mid,))[0]
    return self.api(self.o, 'PATCH', f'messages/{self.mid}/widget', {
      'expected_rev': rev, 'allow_guest_audio': enabled,
    })

  def _claim(self, bot, *, relay_cap=True):
    hdrs = {'X-Lyra-Audio-Caps': AUDIO_RELAY_CAP_TOKEN} if relay_cap else None
    st, res = bot.call('POST', f'/api/v1/{self.base_path}/claim?wait=0', {}, headers=hdrs)
    self.assertEqual(st, 200, res)
    return res

  def _direct_answered_session(self, viewer, bot, asset_id, *, relay_cap=True):
    mdns = f'{uuid.uuid4()}.local'
    offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'])
    answer = _sdp(candidates=[f'2 1 udp 2122260223 {mdns} 51000 typ host'], setup='active')
    created = self.api(viewer, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset_id, 'offer_sdp': offer,
    }, 201)
    sid, tid = created['session_id'], created['transfer_id']
    claimed = self._claim(bot, relay_cap=relay_cap)
    self.assertEqual(len(claimed['sessions']), 1)
    self.assertEqual(claimed['sessions'][0]['mode'], 'direct')
    # Sender claim NEVER receives TURN entries.
    for entry in claimed['sessions'][0]['ice_servers']:
      self.assertNotIn('username', entry)
      self.assertNotIn('credential', entry)
      for u in entry['urls']:
        self.assertTrue(u.startswith(('stun:', 'stuns:')))
    self.api(bot, 'POST', f'{self.base_path}/sessions/{sid}/signal', {'type': 'answer', 'sdp': answer})
    sig = self.api(viewer, 'GET', f'{self.base_path}/sessions/{sid}/signal?wait=0')
    self.assertEqual(sig['status'], 'answered')
    return sid, tid

  def test_assets_board_meta_never_leak_turn_and_capability_gating(self):
    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot)

    # Before bot advertises X-Lyra-Audio-Caps: relay_fallback_v1 -> relay_fallback_available is False.
    res0 = self.api(self.o, 'GET', f'{self.base_path}/assets')
    self.assertFalse(res0['relay_fallback_available'])
    self.assertFalse(res0['assets'][0]['relay_fallback_available'])
    # Zero TURN URLs or credentials on /assets, /widget, /auth/me, or /board.
    for payload in (
      res0,
      self.api(self.o, 'GET', f'messages/{self.mid}/widget'),
      self.api(self.o, 'GET', 'auth/me'),
      self.api(self.o, 'GET', 'board'),
    ):
      blob = json.dumps(payload)
      self.assertNotIn('turn:', blob)
      self.assertNotIn('turns:', blob)
      self.assertNotIn(TEST_TURN_SECRET, blob)

    # Bot claims with relay_fallback_v1 capability -> /assets reports relay_fallback_available=True (still STUN-only).
    self._claim(bot, relay_cap=True)
    res1 = self.api(self.o, 'GET', f'{self.base_path}/assets')
    self.assertTrue(res1['relay_fallback_available'])
    self.assertTrue(res1['assets'][0]['relay_fallback_available'])
    self.assertNotIn('turn:', json.dumps(res1))
    self.assertNotIn('turns:', json.dumps(res1))

    # Claiming again WITHOUT capability header clears capability immediately.
    self._claim(bot, relay_cap=False)
    res2 = self.api(self.o, 'GET', f'{self.base_path}/assets')
    self.assertFalse(res2['relay_fallback_available'])
    self.assertEqual(asset['id'], res2['assets'][0]['id'])

  def test_full_relay_fallback_flow_telemetry_and_zero_persistence(self):
    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot, size=25_000_000)

    log_handler = _ListHandler()
    logging.getLogger('lyra').addHandler(log_handler)
    try:
      direct_sid, direct_tid = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)

      # Mint viewer-only relay fallback after ice_failed.
      st, grant = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{direct_sid}/relay', {'reason': 'ice_failed'})
      self.assertEqual(st, 201, grant)
      self.assertEqual(self.o.last_headers['Cache-Control'], 'private, no-store')
      self.assertEqual(grant['mode'], 'relay_fallback')
      self.assertEqual(grant['fallback_of'], direct_tid)
      self.assertEqual(grant['cred_ttl_sec'], 260)  # 25 MB @ 1 Mbps -> 260s
      self.assertEqual(grant['allowed_relay_ips'], [RELAY_IP_V4])
      self.assertEqual((grant['relay_port_min'], grant['relay_port_max']), (61000, 61031))
      self.assertEqual(len(grant['ice_servers']), 2)
      username = grant['ice_servers'][0]['username']
      credential = grant['ice_servers'][0]['credential']
      self.assertRegex(username, r'^[0-9]+:[0-9a-f]{24}\Z')
      self.assertEqual(int(username.split(':', 1)[0]), grant['cred_expires_at'])
      expected_cred = base64.b64encode(
        hmac.new(TEST_TURN_SECRET.encode('utf-8'), username.encode('utf-8'), hashlib.sha1).digest()
      ).decode('ascii')
      self.assertEqual(credential, expected_cred)

      # Direct session was atomically cancelled; second mint MUST fail with relay_already_minted.
      st_dup, err_dup = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{direct_sid}/relay', {'reason': 'ice_failed'})
      self.assertEqual((st_dup, err_dup['error']), (409, 'relay_already_minted'))

      # Viewer posts relay_fallback session with valid relay offer.
      offer_rel = _relay_offer(RELAY_IP_V4, 61007)
      st_s, rel_sess = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {
        'asset_id': asset['id'], 'offer_sdp': offer_rel,
        'mode': 'relay_fallback', 'fallback_token': grant['fallback_token'],
      })
      self.assertEqual(st_s, 201, rel_sess)
      rel_sid = rel_sess['session_id']
      self.assertEqual(rel_sess['mode'], 'relay_fallback')
      self.assertEqual(rel_sess['fallback_of'], direct_tid)

      # Reusing single-use fallback_token MUST fail with 403.
      st_replay, err_replay = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {
        'asset_id': asset['id'], 'offer_sdp': offer_rel,
        'mode': 'relay_fallback', 'fallback_token': grant['fallback_token'],
      })
      self.assertEqual((st_replay, err_replay['error']), (403, 'invalid_fallback_token'))

      # Sender claims relay_fallback session -> receives STUN-only ice_servers + pinned relay metadata.
      claimed = self._claim(bot, relay_cap=True)
      self.assertEqual(len(claimed['sessions']), 1)
      c0 = claimed['sessions'][0]
      self.assertEqual(c0['mode'], 'relay_fallback')
      self.assertEqual(c0['fallback_of'], direct_tid)
      self.assertEqual(c0['allowed_relay_ips'], [RELAY_IP_V4])
      self.assertEqual((c0['relay_port_min'], c0['relay_port_max']), (61000, 61031))
      self.assertNotIn('turn:', json.dumps(c0['ice_servers']))
      self.assertNotIn(username, json.dumps(c0))
      self.assertNotIn(credential, json.dumps(c0))

      # Sender answer containing a relay candidate MUST be rejected (sender stays strictly direct!).
      st_bad_ans, err_bad_ans = bot.call('POST', f'/api/v1/{self.base_path}/sessions/{rel_sid}/signal', {
        'type': 'answer', 'sdp': _relay_offer(RELAY_IP_V4, 61008),
      })
      self.assertEqual((st_bad_ans, err_bad_ans['error']), (422, 'invalid_sdp'))

      # Valid direct host/srflx answer succeeds.
      mdns = f'{uuid.uuid4()}.local'
      direct_ans = _sdp(candidates=[f'a1 1 udp 2122260223 {mdns} 51000 typ host'], setup='active')
      self.api(bot, 'POST', f'{self.base_path}/sessions/{rel_sid}/signal', {'type': 'answer', 'sdp': direct_ans})
      sig = self.api(self.o, 'GET', f'{self.base_path}/sessions/{rel_sid}/signal?wait=0')
      self.assertEqual((sig['status'], sig['mode'], sig['fallback_of']), ('answered', 'relay_fallback', direct_tid))

      # Relay session CANNOT mint a chained second relay fallback.
      st_chain, err_chain = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{rel_sid}/relay', {'reason': 'ice_failed'})
      self.assertEqual((st_chain, err_chain['error']), (409, 'relay_not_eligible'))

      # Complete verified transfer.
      self.api(self.o, 'POST', f'{self.base_path}/sessions/{rel_sid}/signal', {
        'type': 'complete', 'outcome': 'verified', 'bytes_transferred': 25_000_000,
      })

      # Telemetry rows: direct failed (ice_failed), audio_relay_minted (expiry/non-PII only), relay verified.
      evs = self.app.db.all(
        "SELECT event_kind, detail_json FROM widget_bot_events WHERE widget_message_id=? "
        "AND event_kind IN ('audio_transfer', 'audio_relay_minted') ORDER BY id ASC",
        (self.mid,),
      )
      parsed = [(k, json.loads(j)) for k, j in evs]
      self.assertEqual([k for k, _ in parsed], ['audio_transfer', 'audio_relay_minted', 'audio_transfer'])
      self.assertEqual(parsed[0][1], {
        'asset_id': asset['id'], 'viewer_id': self.o.pid, 'mode': 'direct',
        'outcome': 'failed', 'bytes': 0, 'reason': 'ice_failed',
      })
      self.assertEqual(set(parsed[1][1].keys()), {
        'asset_id', 'viewer_id', 'fallback_of', 'reason', 'cred_expires_at', 'ttl_sec',
      })
      self.assertEqual(parsed[1][1]['fallback_of'], direct_tid)
      self.assertEqual(parsed[1][1]['ttl_sec'], 260)
      self.assertEqual(parsed[2][1], {
        'asset_id': asset['id'], 'viewer_id': self.o.pid, 'mode': 'relay_fallback',
        'fallback_of': direct_tid, 'relay_protocol': 'turns/tcp+turn/udp',
        'outcome': 'verified', 'bytes': 25_000_000,
      })

      # Zero TURN secrets/usernames/credentials/relay IPs/SDP persisted in SQLite backup or logs.
      with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / 'snap.sqlite'
        backup.backup(self.settings.db_path, snap)
        blob = snap.read_bytes().decode('latin-1')
        for secret in (TEST_TURN_SECRET, username, credential, RELAY_IP_V4, 'webrtc-datachannel'):
          self.assertNotIn(secret, blob)
          self.assertFalse(any(secret in rec for rec in log_handler.records))
    finally:
      logging.getLogger('lyra').removeHandler(log_handler)

  def test_mint_denials_never_fallback_reasons_ownership_window_revocation_and_race(self):
    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot, size=4096)

    # 1. Closed-enum rejection on EVERY never-fallback reason & free-text reason.
    sid, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    for bad_reason in (
      'dtls_failed', 'integrity_failed', 'data_error', 'protocol_error',
      'pair_non_direct', 'relay_or_unknown_pair', 'answer_timeout', 'source_rejected',
      'viewer_cancelled', 'invalid_mp4', 'bad_offer_sdp', 'bad_answer_sdp',
      'unexpected_channel', 'setup_timeout', 'stall_timeout', 'custom free text',
    ):
      with self.subTest(bad_reason=bad_reason):
        st, err = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/relay', {'reason': bad_reason})
        self.assertEqual((st, err['error']), (422, 'bad_relay_reason'))

    # Signal endpoint also rejects free-text reason and bogus outcome.
    st_fr, _ = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/signal', {
      'type': 'cancel', 'outcome': 'failed', 'reason': 'free text not allowed',
    })
    self.assertEqual(st_fr, 422)
    st_bo, _ = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/signal', {
      'type': 'complete', 'outcome': 'cancelled',
    })
    self.assertEqual(st_bo, 422)

    # 2. Another viewer cannot mint on Owner's session (Guest with allow_guest_audio enabled -> 404).
    self.allow_guest_audio(True)
    st_other, err_other = self.g.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_other, err_other['error']), (404, 'no_audio_session'))

    # 3. Direct session cancelled with dtls_failed CANNOT mint relay afterwards.
    self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid}/signal', {
      'type': 'cancel', 'outcome': 'failed', 'reason': 'dtls_failed',
    })
    st_dtls, err_dtls = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_dtls, err_dtls['error']), (409, 'relay_not_eligible'))

    # 4. Pending/unanswered direct session cannot mint.
    mdns = f'{uuid.uuid4()}.local'
    offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'])
    pend_sid = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': offer,
    }, 201)['session_id']
    st_p, err_p = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{pend_sid}/relay', {'reason': 'ice_timeout'})
    self.assertEqual((st_p, err_p['error']), (409, 'relay_not_eligible'))
    self.api(self.o, 'POST', f'{self.base_path}/sessions/{pend_sid}/signal', {'type': 'cancel', 'reason': 'viewer_cancelled'})

    # 5. Sender-first ICE cancel race: bot cancels direct session with ice_failed -> viewer STILL mints cleanly!
    sid_race, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    self.api(bot, 'POST', f'{self.base_path}/sessions/{sid_race}/signal', {
      'type': 'cancel', 'outcome': 'failed', 'reason': 'ice_failed',
    })
    st_r, grant_r = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid_race}/relay', {'reason': 'ice_timeout'})
    self.assertEqual(st_r, 201, grant_r)
    # Expire that unused grant so quota frees up.
    self.clock.advance(AUDIO_RELAY_GRANT_TTL_SEC + 1)

    # 6. Idle signaling expiry at 35s (still within 60s window) -> STILL eligible; >60s -> relay_window_expired.
    sid_win, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    self.clock.advance(AUDIO_SESSION_IDLE_TTL_SEC + 5)
    st_mid, grant_mid = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid_win}/relay', {'reason': 'ice_timeout'})
    self.assertEqual(st_mid, 201, grant_mid)
    self.clock.advance(AUDIO_RELAY_GRANT_TTL_SEC + 1)

    # Heartbeat bot so source stays online before testing >60s window expiry.
    self._claim(bot, relay_cap=True)
    sid_old, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    self.clock.advance(AUDIO_RELAY_FALLBACK_WINDOW_SEC + 2)
    self._claim(bot, relay_cap=True)
    st_exp, err_exp = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid_old}/relay', {'reason': 'ice_timeout'})
    self.assertIn(st_exp, (404, 409))

    # Source offline denies mint with 409 source_offline.
    sid_off, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    self.clock.advance(120)
    st_off, err_off = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sid_off}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_off, err_off['error']), (409, 'relay_window_expired'))

    # 7. Guest revocation denies mint with 403 viewer_revoked.
    self._claim(bot, relay_cap=True)
    sid_g, _ = self._direct_answered_session(self.g, bot, asset['id'], relay_cap=True)
    with self.app.db.tx() as c:
      c.execute("UPDATE users SET status='disabled' WHERE principal_id=?", (self.g.pid,))
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (self.g.pid,))
    st_rev, err_rev = self.g.call('POST', f'/api/v1/{self.base_path}/sessions/{sid_g}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_rev, err_rev['error']), (403, 'viewer_revoked'))

  def test_guest_allow_guest_audio_on_vs_off_and_unredacted_relay_creds(self):
    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot, size=4096)
    self._claim(bot, relay_cap=True)

    # allow_guest_audio=False (default): Guest gets relay_fallback_available=False and 403 on /sessions and /relay.
    a0 = self.api(self.g, 'GET', f'{self.base_path}/assets')
    self.assertFalse(a0['allow_guest_audio'])
    self.assertFalse(a0['relay_fallback_available'])
    st_den, err_den = self.g.call('POST', f'/api/v1/{self.base_path}/sessions/{"A" * 24}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_den, err_den['error']), (403, 'guest_audio_disabled'))

    # Owner enables allow_guest_audio -> Guest gets unredacted fallback_token, ice_servers, allowed_relay_ips!
    self.allow_guest_audio(True)
    a1 = self.api(self.g, 'GET', f'{self.base_path}/assets')
    self.assertTrue(a1['relay_fallback_available'])
    g_sid, g_tid = self._direct_answered_session(self.g, bot, asset['id'], relay_cap=True)
    st_gm, g_grant = self.g.call('POST', f'/api/v1/{self.base_path}/sessions/{g_sid}/relay', {'reason': 'ice_failed'})
    self.assertEqual(st_gm, 201, g_grant)
    self.assertEqual(g_grant['fallback_of'], g_tid)
    self.assertEqual(g_grant['allowed_relay_ips'], [RELAY_IP_V4])
    self.assertNotIn('[redacted]', json.dumps(g_grant))
    self.assertTrue(g_grant['ice_servers'][0]['urls'][0].startswith('turn:'))
    self.assertTrue(len(g_grant['fallback_token']) >= 16)

    # Guest can create and complete the relay session.
    rel_s = self.api(self.g, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': _relay_offer(RELAY_IP_V4, 61010),
      'mode': 'relay_fallback', 'fallback_token': g_grant['fallback_token'],
    }, 201)
    self.assertEqual(rel_s['mode'], 'relay_fallback')

    # Turning allow_guest_audio back OFF revokes relay eligibility immediately (403).
    self.allow_guest_audio(False)
    st_off, err_off = self.g.call('POST', f'/api/v1/{self.base_path}/sessions/{g_sid}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_off, err_off['error']), (403, 'guest_audio_disabled'))

  def test_all_five_locked_relay_quotas(self):
    bot = self.bot_client(self.issue_bot()['token'])
    a1 = self.register_asset(bot, sha='1' * 64, size=4096)
    a2 = self.register_asset(bot, sha='2' * 64, size=4096)
    self.allow_guest_audio(True)
    g3 = _signup_grants(
      self, self.o, 'guest388c' + self.tag, can_message_agents=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    g4 = _signup_grants(
      self, self.o, 'guest388d' + self.tag, can_message_agents=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    g5 = _signup_grants(
      self, self.o, 'guest388e' + self.tag, can_message_agents=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )

    # 1) 1 active relay per viewer.
    s_o1, _ = self._direct_answered_session(self.o, bot, a1['id'], relay_cap=True)
    self.api(self.o, 'POST', f'{self.base_path}/sessions/{s_o1}/relay', {'reason': 'ice_failed'}, 201)
    s_o2, _ = self._direct_answered_session(self.o, bot, a2['id'], relay_cap=True)
    st_v, err_v = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{s_o2}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_v, err_v['error']), (429, 'audio_relay_viewer_busy'))

    # 2) 2 active relays per asset (Owner + g1 on a1 -> g2 blocked on a1).
    s_g1, _ = self._direct_answered_session(self.g, bot, a1['id'], relay_cap=True)
    self.api(self.g, 'POST', f'{self.base_path}/sessions/{s_g1}/relay', {'reason': 'ice_failed'}, 201)
    s_g2, _ = self._direct_answered_session(self.g2, bot, a1['id'], relay_cap=True)
    st_a, err_a = self.g2.call('POST', f'/api/v1/{self.base_path}/sessions/{s_g2}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_a, err_a['error']), (429, 'audio_relay_asset_busy'))

    # 3) 4 active relays org-wide (2 on a1 + 2 on a2 -> 5th viewer blocked).
    s_g3, _ = self._direct_answered_session(g3, bot, a2['id'], relay_cap=True)
    self.api(g3, 'POST', f'{self.base_path}/sessions/{s_g3}/relay', {'reason': 'ice_failed'}, 201)
    s_g4, _ = self._direct_answered_session(g4, bot, a2['id'], relay_cap=True)
    self.api(g4, 'POST', f'{self.base_path}/sessions/{s_g4}/relay', {'reason': 'ice_failed'}, 201)
    a3 = self.register_asset(bot, sha='3' * 64, size=4096)
    s_g5, _ = self._direct_answered_session(g5, bot, a3['id'], relay_cap=True)
    st_org, err_org = g5.call('POST', f'/api/v1/{self.base_path}/sessions/{s_g5}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_org, err_org['error']), (429, 'audio_relay_busy'))

    # Expire all active grants so active counts drop to 0.
    self.clock.advance(AUDIO_RELAY_GRANT_TTL_SEC + 2)

    # 4) 3 mints per viewer per hour (Owner already used 1 above -> 2 more succeed, 4th fails).
    for _ in range(2):
      sx, _ = self._direct_answered_session(self.o, bot, a1['id'], relay_cap=True)
      self.api(self.o, 'POST', f'{self.base_path}/sessions/{sx}/relay', {'reason': 'ice_failed'}, 201)
      self.clock.advance(AUDIO_RELAY_GRANT_TTL_SEC + 2)
    sx4, _ = self._direct_answered_session(self.o, bot, a1['id'], relay_cap=True)
    st_hr, err_hr = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sx4}/relay', {'reason': 'ice_failed'})
    self.assertEqual((st_hr, err_hr['error']), (429, 'audio_relay_viewer_rate'))

    # 5) 20 fallbacks org-wide per day (set cap=4 locally or advance 1h across viewers -> test exact cap 20).
    self.settings.p2p_turn_max_mints_per_viewer_per_hour = 25
    # Already have 6 org mints (o:1, g1:1, g3:1, g4:1, o:2). Mint 14 more to reach 20.
    for _ in range(14):
      sy, _ = self._direct_answered_session(self.o, bot, a1['id'], relay_cap=True)
      self.api(self.o, 'POST', f'{self.base_path}/sessions/{sy}/relay', {'reason': 'ice_timeout'}, 201)
      self.clock.advance(AUDIO_RELAY_GRANT_TTL_SEC + 2)
    sy21, _ = self._direct_answered_session(self.o, bot, a1['id'], relay_cap=True)
    st_day, err_day = self.o.call('POST', f'/api/v1/{self.base_path}/sessions/{sy21}/relay', {'reason': 'ice_timeout'})
    self.assertEqual((st_day, err_day['error']), (429, 'audio_relay_org_quota'))

  def test_r2_claim_fallback_of_isolation_waitopen_signal_and_429_preserves_grant(self):
    # Non-audio_source bot MUST be denied GET /signal (403 bot_scope_missing).
    from test_task373_audio_signaling import OTHER_SCOPES
    non_audio = self.bot_client(self.api(self.ctrl, 'POST', f'messages/{self.mid}/widget/bot', {
      'label': 'NoAudio388', 'scopes': list(OTHER_SCOPES), 'ttl_seconds': 3600,
    }, 201)['token'])
    st_na, err_na = non_audio.call('GET', f'/api/v1/{self.base_path}/sessions/{"s" * 24}/signal?wait=0')
    self.assertEqual((st_na, err_na['error']), (403, 'bot_scope_missing'))

    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot, size=4096)
    self.allow_guest_audio(True)

    # 1. Bot GET /signal returns non-PII status and flips superseded_by_fallback immediately on /relay.
    sid_a, tid_a = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    st_s0, sig0 = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_a}/signal?wait=0')
    self.assertEqual(st_s0, 200, sig0)
    self.assertEqual(sig0, {'session_id': sid_a, 'status': 'answered', 'superseded_by_fallback': False})

    # Viewer A mints relay fallback -> bot GET /signal immediately reports cancelled + superseded_by_fallback=True!
    grant_a = self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid_a}/relay', {'reason': 'ice_timeout'}, 201)
    st_s1, sig1 = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_a}/signal?wait=0')
    self.assertEqual(st_s1, 200, sig1)
    self.assertEqual(sig1['status'], 'cancelled')
    self.assertTrue(sig1['superseded_by_fallback'])
    self.assertEqual(sig1['reason'], 'ice_timeout')

    # 2. Both claim orders: Viewer B creates direct session BEFORE Viewer A creates fallback.
    mdns = f'{uuid.uuid4()}.local'
    direct_offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 50000 typ host'])
    sess_b = self.api(self.g, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': direct_offer,
    }, 201)
    sess_a_rel = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': _relay_offer(RELAY_IP_V4, 61009),
      'mode': 'relay_fallback', 'fallback_token': grant_a['fallback_token'],
    }, 201)

    # Filtered claim with fallback_of=tid_a&limit=1 claims ONLY Viewer A's fallback and leaves Viewer B pending!
    st_c1, c1 = bot.call(
      'POST', f'/api/v1/{self.base_path}/claim?wait=0&limit=1&fallback_of={tid_a}', {},
      headers={'X-Lyra-Audio-Caps': AUDIO_RELAY_CAP_TOKEN},
    )
    self.assertEqual(st_c1, 200, c1)
    self.assertEqual([s['session_id'] for s in c1['sessions']], [sess_a_rel['session_id']])
    sig_b_pending = self.api(self.g, 'GET', f'{self.base_path}/sessions/{sess_b["session_id"]}/signal?wait=0')
    self.assertEqual(sig_b_pending['status'], 'pending')

    # Unfiltered claim still picks up Viewer B's untouched direct session.
    c2 = self._claim(bot, relay_cap=True)
    self.assertEqual([s['session_id'] for s in c2['sessions']], [sess_b['session_id']])
    self.api(self.o, 'POST', f'{self.base_path}/sessions/{sess_a_rel["session_id"]}/signal', {'type': 'cancel', 'reason': 'viewer_cancelled'})
    self.api(self.g, 'POST', f'{self.base_path}/sessions/{sess_b["session_id"]}/signal', {'type': 'cancel', 'reason': 'viewer_cancelled'})

    # 3. Reverse order (A_rel before B) + limit=1 with two direct sessions leaves second pending.
    self.clock.advance(61)
    self._claim(bot, relay_cap=True)
    s_d1 = self.api(self.o, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': direct_offer}, 201)
    s_d2 = self.api(self.g, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': direct_offer}, 201)
    st_lim, clim = bot.call('POST', f'/api/v1/{self.base_path}/claim?wait=0&limit=1', {}, headers={'X-Lyra-Audio-Caps': AUDIO_RELAY_CAP_TOKEN})
    self.assertEqual(st_lim, 200)
    self.assertEqual(len(clim['sessions']), 1)
    other_sid = s_d2['session_id'] if clim['sessions'][0]['session_id'] == s_d1['session_id'] else s_d1['session_id']
    other_viewer = self.g if other_sid == s_d2['session_id'] else self.o
    self.assertEqual(self.api(other_viewer, 'GET', f'{self.base_path}/sessions/{other_sid}/signal?wait=0')['status'], 'pending')
    self.api(self.o, 'POST', f'{self.base_path}/sessions/{s_d1["session_id"]}/signal', {'type': 'cancel', 'reason': 'viewer_cancelled'})
    self.api(self.g, 'POST', f'{self.base_path}/sessions/{s_d2["session_id"]}/signal', {'type': 'cancel', 'reason': 'viewer_cancelled'})

    # 4. R2 Folded Hardening: 429 rate-limit in session_create MUST NOT burn the single-use fallback_token!
    self.clock.advance(61)
    self._claim(bot, relay_cap=True)
    sid_429, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    grant_429 = self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid_429}/relay', {'reason': 'ice_failed'}, 201)
    # Fill AUDIO_MAX_SESSIONS_PER_ASSET (4) with other viewers' pending sessions so session_create returns 429 audio_asset_busy.
    fillers = []
    for _ in range(4):
      fillers.append(self.api(self.g, 'POST', f'{self.base_path}/sessions', {'asset_id': asset['id'], 'offer_sdp': direct_offer}, 201)['session_id'])
    st_busy, err_busy = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': _relay_offer(RELAY_IP_V4, 61015),
      'mode': 'relay_fallback', 'fallback_token': grant_429['fallback_token'],
    })
    self.assertEqual((st_busy, err_busy['error']), (429, 'audio_asset_busy'))
    # Free the filler slots -> the SAME fallback_token MUST still succeed (was NOT burned by 429)!
    for fsid in fillers:
      self.api(self.g, 'POST', f'{self.base_path}/sessions/{fsid}/signal', {'type': 'cancel', 'reason': 'viewer_cancelled'})
    st_retry, retry_sess = self.o.call('POST', f'/api/v1/{self.base_path}/sessions', {
      'asset_id': asset['id'], 'offer_sdp': _relay_offer(RELAY_IP_V4, 61015),
      'mode': 'relay_fallback', 'fallback_token': grant_429['fallback_token'],
    })
    self.assertEqual(st_retry, 201, retry_sess)
    self.assertEqual(retry_sess['mode'], 'relay_fallback')

  def test_relay_session_signal_never_reports_superseded_by_fallback(self):
    bot = self.bot_client(self.issue_bot()['token'])
    asset = self.register_asset(bot, size=4096)

    # 1. Active direct session reports superseded_by_fallback=False, then True once /relay supersedes it.
    sid_direct, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
    st_d0, sig_d0 = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_direct}/signal?wait=0')
    self.assertEqual(st_d0, 200, sig_d0)
    self.assertEqual(sig_d0, {'session_id': sid_direct, 'status': 'answered', 'superseded_by_fallback': False})

    grant = self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid_direct}/relay', {'reason': 'ice_timeout'}, 201)
    st_d1, sig_d1 = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_direct}/signal?wait=0')
    self.assertEqual(st_d1, 200, sig_d1)
    self.assertEqual(sig_d1['status'], 'cancelled')
    self.assertIs(sig_d1['superseded_by_fallback'], True)

    # 2. Linked relay_fallback session MUST report superseded_by_fallback=False in pending, claimed, and answered states.
    rel = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
      'asset_id': asset['id'],
      'offer_sdp': _relay_offer(RELAY_IP_V4, 61018),
      'mode': 'relay_fallback',
      'fallback_token': grant['fallback_token'],
    }, 201)
    sid_rel = rel['session_id']
    self.assertEqual(rel['mode'], 'relay_fallback')

    st_r_pend, sig_r_pend = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_rel}/signal?wait=0')
    self.assertEqual(st_r_pend, 200, sig_r_pend)
    self.assertEqual(sig_r_pend, {'session_id': sid_rel, 'status': 'pending', 'superseded_by_fallback': False})

    claimed = self._claim(bot, relay_cap=True)
    self.assertEqual([s['session_id'] for s in claimed['sessions']], [sid_rel])
    st_r_clm, sig_r_clm = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_rel}/signal?wait=0')
    self.assertEqual(st_r_clm, 200, sig_r_clm)
    self.assertEqual(sig_r_clm, {'session_id': sid_rel, 'status': 'claimed', 'superseded_by_fallback': False})

    mdns = f'{uuid.uuid4()}.local'
    ans_sdp = _sdp(candidates=[f'2 1 udp 2122260223 {mdns} 52000 typ host'], setup='active')
    self.api(bot, 'POST', f'{self.base_path}/sessions/{sid_rel}/signal', {'type': 'answer', 'sdp': ans_sdp})
    st_r_ans, sig_r_ans = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_rel}/signal?wait=0')
    self.assertEqual(st_r_ans, 200, sig_r_ans)
    self.assertEqual(sig_r_ans, {'session_id': sid_rel, 'status': 'answered', 'superseded_by_fallback': False})

    # Superseded direct session still reports superseded_by_fallback=True.
    st_d2, sig_d2 = bot.call('GET', f'/api/v1/{self.base_path}/sessions/{sid_direct}/signal?wait=0')
    self.assertEqual(st_d2, 200, sig_d2)
    self.assertIs(sig_d2['superseded_by_fallback'], True)

  def test_sender_delayed_relay_waitopen_survives_and_completes_transfer(self):
    sender_mod = _load_sender_module()
    m4a_bytes = _make_minimal_m4a()
    m4a_sha = hashlib.sha256(m4a_bytes).hexdigest()

    bot_token = self.issue_bot('DelayedRelayBot')['token']
    bot = self.bot_client(bot_token)
    asset = self.register_asset(bot, sha=m4a_sha, size=len(m4a_bytes), title='Delayed Relay Track')

    def make_delayed_cdp(tid, aid, answer_sdp, *, fail_slices=1):
      class DelayedRelayOpenCDP:
        def __init__(self):
          self.wait_calls = 0
          self.closed_sids = []
          self.binary_frames = 0
          self.controls = []
          self._stage = 'ready'

        def eval_js(self, expr, timeout=25.0):  # noqa: ARG002
          if expr.startswith('window.__lyraSender.acceptOffer('):
            return answer_sdp
          if expr.startswith('window.__lyraSender.waitOpen('):
            self.wait_calls += 1
            if self.wait_calls <= fail_slices:
              raise sender_mod.SenderError('WebRTC worker JS error: Error: datachannel open timeout')
            return True
          if expr.startswith('window.__lyraSender.verifyPair('):
            return {'localType': 'host', 'remoteType': 'relay', 'remoteAddress': RELAY_IP_V4}
          if expr.startswith('window.__lyraSender.sendControl('):
            self.controls.append(expr)
            if '"type": "MANIFEST"' in expr:
              self._stage = 'accept'
            elif '"type": "END"' in expr:
              self._stage = 'verified'
            return None
          if expr.startswith('window.__lyraSender.sendBinary('):
            self.binary_frames += 1
            self._stage = 'ack'
            return None
          if expr.startswith('window.__lyraSender.pollMessages('):
            if self._stage == 'ready':
              self._stage = 'wait_manifest'
              return {'closed': False, 'msgs': [json.dumps({
                'type': 'READY', 'v': 1, 'transfer_id': tid, 'asset_id': aid,
              })]}
            if self._stage == 'accept':
              self._stage = 'post_verify'
              return {'closed': False, 'msgs': [json.dumps({
                'type': 'ACCEPT', 'v': 1, 'transfer_id': tid, 'asset_id': aid,
              })]}
            if self._stage == 'ack':
              self._stage = 'wait_end'
              return {'closed': False, 'msgs': [json.dumps({
                'type': 'ACK', 'v': 1, 'transfer_id': tid, 'ack_seq': 0, 'ack_bytes': len(m4a_bytes),
              })]}
            if self._stage == 'verified':
              self._stage = 'done'
              return {'closed': False, 'msgs': [json.dumps({
                'type': 'VERIFIED', 'v': 1, 'transfer_id': tid, 'asset_id': aid,
                'sha256': m4a_sha, 'size': len(m4a_bytes),
              })]}
            return {'closed': False, 'msgs': []}
          if expr.startswith('window.__lyraSender.close('):
            self.closed_sids.append(expr)
            return None
          raise AssertionError(f'unexpected CDP expr: {expr}')

        def close(self):
          pass

      return DelayedRelayOpenCDP()

    with tempfile.TemporaryDirectory(prefix='lyra-t388-relay-open-') as td:
      m4a_path = Path(td) / 'delayed_relay.m4a'
      m4a_path.write_bytes(m4a_bytes)

      for case_name, inject_leaked_flag in (
        ('against_fixed_server', False),
        ('defensive_if_server_leaks_superseded_true', True),
      ):
        with self.subTest(case=case_name):
          self.clock.advance(61)
          self._claim(bot, relay_cap=True)
          sid_d, _ = self._direct_answered_session(self.o, bot, asset['id'], relay_cap=True)
          grant = self.api(self.o, 'POST', f'{self.base_path}/sessions/{sid_d}/relay', {'reason': 'ice_timeout'}, 201)
          rel = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
            'asset_id': asset['id'],
            'offer_sdp': _relay_offer(RELAY_IP_V4, 61020 + int(inject_leaked_flag)),
            'mode': 'relay_fallback',
            'fallback_token': grant['fallback_token'],
          }, 201)
          claimed = self._claim(bot, relay_cap=True)
          self.assertEqual([s['session_id'] for s in claimed['sessions']], [rel['session_id']])
          sess = claimed['sessions'][0]
          self.assertEqual(sess['mode'], 'relay_fallback')

          mdns = f'{uuid.uuid4()}.local'
          ans_sdp = _sdp(candidates=[f'2 1 udp 2122260223 {mdns} 53000 typ host'], setup='active')
          sender = sender_mod.LyraAudioSender(
            server_url=self.base,
            widget_id=self.mid,
            file_path=m4a_path,
            token=bot_token,
            title='Delayed Relay Track',
            revoke_on_exit=False,
            allow_relay_ips=[RELAY_IP_V4],
          )
          sender.asset_id = asset['id']
          cdp = make_delayed_cdp(sess['transfer_id'], asset['id'], ans_sdp, fail_slices=1)
          sender.cdp = cdp

          real_call = sender.client.call
          recorded = []

          def spy_call(method, path, body=None, timeout=35.0, extra_headers=None):
            st, res = real_call(method, path, body, timeout=timeout, extra_headers=extra_headers)
            if inject_leaked_flag and method == 'GET' and '/signal?wait=0' in path and st == 200 and isinstance(res, dict):
              res = dict(res)
              res['superseded_by_fallback'] = True
            recorded.append((method, path, body, st, res))
            return st, res

          sender.client.call = spy_call
          try:
            outcome = sender.serve_session(sess)
          finally:
            sender.close()

          self.assertEqual(outcome['outcome'], 'verified')
          self.assertEqual(outcome['mode'], 'relay_fallback')
          self.assertEqual(outcome['bytes'], len(m4a_bytes))
          self.assertEqual(outcome['acked'], len(m4a_bytes))
          self.assertEqual(cdp.wait_calls, 2)
          self.assertEqual(cdp.binary_frames, 1)

          sig_polls = [(st, res) for m, p, _b, st, res in recorded if m == 'GET' and '/signal?wait=0' in p]
          self.assertEqual(len(sig_polls), 1)
          self.assertEqual(sig_polls[0][0], 200)
          self.assertEqual(sig_polls[0][1]['status'], 'answered')
          self.assertIs(sig_polls[0][1]['superseded_by_fallback'], inject_leaked_flag)
          self.assertFalse(
            any(m == 'POST' and isinstance(b, dict) and b.get('type') == 'cancel' for m, _p, b, _s, _r in recorded),
            f'{case_name}: unexpected cancel POST: {recorded!r}',
          )
          self.assertTrue(
            any(m == 'POST' and isinstance(b, dict) and b.get('type') == 'complete' and st == 200 for m, _p, b, st, _r in recorded),
          )

      # Direct-mode sanity check: superseded_by_fallback=True still aborts direct waitOpen on slice 1.
      with self.subTest(case='direct_mode_still_unblocks_on_superseded_true'):
        self.clock.advance(61)
        self._claim(bot, relay_cap=True)
        mdns = f'{uuid.uuid4()}.local'
        dir_offer = _sdp(candidates=[f'1 1 udp 2122260223 {mdns} 54000 typ host'])
        dir_ans = _sdp(candidates=[f'2 1 udp 2122260223 {mdns} 54001 typ host'], setup='active')
        created_d = self.api(self.o, 'POST', f'{self.base_path}/sessions', {
          'asset_id': asset['id'], 'offer_sdp': dir_offer,
        }, 201)
        claimed_d = self._claim(bot, relay_cap=True)
        sess_d = claimed_d['sessions'][0]
        self.assertEqual(sess_d['session_id'], created_d['session_id'])
        self.assertEqual(sess_d['mode'], 'direct')

        sender_d = sender_mod.LyraAudioSender(
          server_url=self.base,
          widget_id=self.mid,
          file_path=m4a_path,
          token=bot_token,
          title='Direct Unblock Check',
          revoke_on_exit=False,
          allow_relay_ips=[RELAY_IP_V4],
        )
        sender_d.asset_id = asset['id']
        cdp_d = make_delayed_cdp(sess_d['transfer_id'], asset['id'], dir_ans, fail_slices=5)
        sender_d.cdp = cdp_d

        real_call_d = sender_d.client.call
        d_calls = []

        def spy_call_d(method, path, body=None, timeout=35.0, extra_headers=None):
          st, res = real_call_d(method, path, body, timeout=timeout, extra_headers=extra_headers)
          if method == 'POST' and isinstance(body, dict) and body.get('type') == 'answer' and st == 200:
            # Viewer fetches answer and immediately mints /relay fallback so direct session is superseded.
            self.api(self.o, 'GET', f'{self.base_path}/sessions/{sess_d["session_id"]}/signal?wait=0')
            self.api(self.o, 'POST', f'{self.base_path}/sessions/{sess_d["session_id"]}/relay', {'reason': 'ice_timeout'}, 201)
          d_calls.append((method, path, body, st, res))
          return st, res

        sender_d.client.call = spy_call_d
        try:
          with self.assertRaisesRegex(sender_mod.SenderError, 'direct session superseded by fallback'):
            sender_d.serve_session(sess_d)
        finally:
          sender_d.close()

        self.assertEqual(cdp_d.wait_calls, 1)
        self.assertFalse(any(m == 'POST' and isinstance(b, dict) and b.get('type') == 'cancel' for m, _p, b, _s, _r in d_calls))


if __name__ == '__main__':
  unittest.main()
