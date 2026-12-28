# =============================================================================
# widget_audio.py: Ephemeral WebRTC DataChannel audio signaling broker,
# strict no-TURN SDP validator, and asset registry (Task #373, Schema v54).
# Zero SDP/ICE/client-IP persistence in SQLite, events, backups, or logs.
# =============================================================================

import base64
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import threading
import time

from .config import IPV4_NON_PUBLIC_NETS, IPV6_GUA_NET, IPV6_NON_PUBLIC_NETS, is_public_unicast_ip
from .events import ApiError
from .guest_redact import reject_secrets

AUDIO_MIME = 'audio/mp4'
AUDIO_CODEC = 'mp4a.40.2'
AUDIO_MAX_BYTES = 128 * 1024 * 1024
AUDIO_MAX_DURATION_MS = 86_400_000
AUDIO_MAX_TITLE_CHARS = 120
AUDIO_MAX_ASSETS_PER_WIDGET = 16
AUDIO_MAX_SESSIONS_PER_ASSET = 4
AUDIO_MAX_SESSIONS_PER_VIEWER_PER_MIN = 10
AUDIO_SESSION_ABSOLUTE_TTL_SEC = 120.0
AUDIO_SESSION_IDLE_TTL_SEC = 30.0
AUDIO_SESSION_TOMBSTONE_TTL_SEC = 30.0
AUDIO_RECEIPT_TTL_SEC = 3600.0
AUDIO_CLAIM_MAX_WAIT = 25.0
AUDIO_MAX_ORG_POLLS = 20
AUDIO_SIGNAL_OUTCOMES = frozenset(('verified', 'cancelled', 'rejected', 'timeout', 'failed', 'dropped', 'completed'))
AUDIO_VIEWER_CANCEL_OUTCOMES = frozenset(('cancelled', 'failed', 'timeout', 'rejected'))
AUDIO_VIEWER_COMPLETE_OUTCOMES = frozenset(('verified',))
AUDIO_SESSION_MODES = frozenset(('direct', 'relay_fallback'))
AUDIO_RELAY_ELIGIBLE_REASONS = frozenset(('ice_failed', 'ice_timeout'))
AUDIO_RELAY_FALLBACK_WINDOW_SEC = 60.0
AUDIO_RELAY_GRANT_TTL_SEC = 30.0
AUDIO_RELAY_TTL_MIN_SEC = 120
AUDIO_RELAY_TTL_MAX_SEC = 900
AUDIO_RELAY_CAP_TOKEN = 'relay_fallback_v1'
AUDIO_VIEWER_SIGNAL_REASONS = frozenset((
  'ice_failed', 'ice_timeout', 'dtls_failed', 'answer_timeout', 'setup_timeout', 'stall_timeout',
  'integrity_failed', 'invalid_mp4', 'bad_offer_sdp', 'bad_answer_sdp', 'unexpected_channel',
  'protocol_error', 'data_error', 'pair_non_direct', 'relay_or_unknown_pair',
  'viewer_cancelled', 'source_rejected', 'source_offline', 'restart', 'retry',
  'denied', 'session_failed', 'transfer_aborted', 'sender_cancelled',
))
AUDIO_BOT_SIGNAL_REASONS = frozenset((
  'busy', 'unknown_asset', 'source_rejected', 'source_offline',
  'relay_not_configured', 'relay_ip_disallowed', 'transfer_aborted',
  'ice_failed', 'ice_timeout', 'dtls_failed', 'pair_non_direct', 'relay_or_unknown_pair',
  'protocol_error', 'data_error', 'stall_timeout', 'setup_timeout', 'viewer_cancelled',
))

_SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}\Z')
_SDP_LINE_RE = re.compile(r'^[a-z]=')
_SDP_O_USER_MOZ_RE = re.compile(r'^mozilla\.\.\.THIS_IS_SDPARTA-[0-9A-Za-z._-]{1,32}\Z')
_SDP_DIGITS_20_RE = re.compile(r'^[0-9]{1,20}\Z')
_SDP_M_RE = re.compile(r'^application ([1-9][0-9]{0,4}) UDP/DTLS/SCTP webrtc-datachannel\Z')
_SDP_FP_RE = re.compile(r'^sha-256 ([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){31})\Z')
_SDP_PORT_RE = re.compile(r'^[1-9][0-9]{0,4}\Z')
_SDP_PORT0_RE = re.compile(r'^(?:0|[1-9][0-9]{0,4})\Z')
_SDP_GEN_RE = re.compile(r'^(?:0|[1-9][0-9]{0,2})\Z')
_SDP_PRIO_RE = re.compile(r'^[1-9][0-9]{0,9}\Z')
_SDP_MAX_MSG_RE = re.compile(r'^[1-9][0-9]{0,9}\Z')
_SDP_C_RE = re.compile(r'^IN (IP4|IP6) (\S+)\Z')
_SDP_MID_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}\Z')
_SDP_UFRAG_RE = re.compile(r'^[A-Za-z0-9+/]{4,256}\Z')
_SDP_PWD_RE = re.compile(r'^[A-Za-z0-9+/]{22,256}\Z')
_SDP_SETUP_SET = frozenset(('actpass', 'active', 'passive'))
_SDP_TCPTYPE_SET = frozenset(('active', 'passive', 'so'))
_SDP_ICE_OPTIONS_ORDER = ('trickle', 'renomination')
_SDP_ICE_OPTIONS_SET = frozenset(_SDP_ICE_OPTIONS_ORDER)
_SDP_MSID_CANON = {
  '': 'a=msid-semantic:',
  'WMS': 'a=msid-semantic: WMS',
  ' WMS': 'a=msid-semantic: WMS',
  'WMS *': 'a=msid-semantic: WMS *',
  ' WMS *': 'a=msid-semantic: WMS *',
}
_SDP_ALLOWED_KEYS = frozenset(('v', 'o', 's', 't', 'm', 'c', 'a'))
_UUID4_LOCAL_RE = re.compile(
  r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.local\Z',
  re.I | re.ASCII,
)
_CAND_FOUNDATION_RE = re.compile(r'^[A-Za-z0-9+/]{1,32}\Z')
_ALLOWED_CAND_EXT = frozenset(('raddr', 'rport', 'generation', 'ufrag', 'network-id', 'network-cost', 'tcptype'))
_SID_RE = re.compile(r'^[A-Za-z0-9_-]{16,64}\Z')
_TID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}\Z')
_ALLOWED_CAND_TYPES = frozenset(('host', 'srflx'))
_MAX_SDP_BYTES = 16 * 1024
_MAX_CANDIDATES = 50
_MAX_CANDIDATE_BYTES = 1024


_IPV4_NON_PUBLIC_NETS = IPV4_NON_PUBLIC_NETS
_IPV6_GUA_NET = IPV6_GUA_NET
_IPV6_NON_PUBLIC_NETS = IPV6_NON_PUBLIC_NETS


def _is_ipv4_mapped(ip):
  return isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None


def _is_public_unicast_ip(ip):
  return is_public_unicast_ip(ip)


def compute_turn_cred_ttl(asset_size_bytes, r_min_bps):
  """Compute dynamic TURN credential TTL: min(900, max(120, ceil(8 * S / r_min) + 60))."""
  size = int(asset_size_bytes)
  rate = int(r_min_bps)
  if size < 1 or rate <= 0:
    raise ValueError('invalid asset size or r_min_bps for TURN TTL')
  raw = math.ceil((8 * size) / rate) + 60
  return min(AUDIO_RELAY_TTL_MAX_SEC, max(AUDIO_RELAY_TTL_MIN_SEC, raw))


def mint_turn_rest_credentials(secret_bytes, ttl_sec, now):
  """Mint coturn REST (use-auth-secret) HMAC-SHA1 credentials with opaque random relay id."""
  if not isinstance(secret_bytes, (bytes, bytearray)) or len(secret_bytes) < 32:
    raise ValueError('TURN shared secret must be at least 32 bytes')
  ttl = int(ttl_sec)
  if not AUDIO_RELAY_TTL_MIN_SEC <= ttl <= AUDIO_RELAY_TTL_MAX_SEC:
    raise ValueError('TURN credential TTL out of bounds')
  exp_unix = int(math.floor(float(now))) + ttl
  relay_id = secrets.token_hex(12)
  username = f'{exp_unix}:{relay_id}'
  digest = hmac.new(bytes(secret_bytes), username.encode('ascii'), hashlib.sha1).digest()
  credential = base64.b64encode(digest).decode('ascii')
  return username, credential, exp_unix, relay_id


def _parse_ip(addr):
  if not addr or '%' in addr or len(addr) > 253:
    return None
  try:
    ip = ipaddress.ip_address(addr)
  except ValueError:
    return None
  if _is_ipv4_mapped(ip):
    return None
  return ip


def _validate_candidate(
    full_line,
    value,
    *,
    mode,
    allow_loopback_srflx=False,
    allowed_relay_ips=None,
    relay_port_min=61000,
    relay_port_max=61031,
):
  if mode not in AUDIO_SESSION_MODES:
    raise ApiError(422, 'invalid_sdp', 'invalid signaling mode')
  if len(full_line.encode('utf-8')) > _MAX_CANDIDATE_BYTES:
    raise ApiError(422, 'invalid_sdp', 'ICE candidate line too long')
  if any(ch in value for ch in ('\t', '\v', '\f')):
    raise ApiError(422, 'invalid_sdp', 'malformed ICE candidate')
  parts = value.split(' ')
  if any(not p for p in parts) or len(parts) < 8 or parts[6].lower() != 'typ':
    raise ApiError(422, 'invalid_sdp', 'malformed ICE candidate')
  foundation, component, transport, priority, addr, port_s, _typ, ctype = parts[:8]
  if not _CAND_FOUNDATION_RE.fullmatch(foundation):
    raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate foundation')
  if component not in ('1', '2'):
    raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate component')
  transport_l = transport.lower()
  if transport_l not in ('udp', 'tcp'):
    raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate transport')
  if not _SDP_PRIO_RE.fullmatch(priority) or not 1 <= int(priority) <= 0xFFFFFFFF:
    raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate priority')
  if not _SDP_PORT_RE.fullmatch(port_s) or not 1 <= int(port_s) <= 65535:
    raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate port')
  port_num = int(port_s)
  ctype_l = ctype.lower()

  cand_ip = _parse_ip(addr)
  if mode == 'direct':
    if ctype_l not in _ALLOWED_CAND_TYPES:
      raise ApiError(422, 'invalid_sdp', 'only host and srflx ICE candidates are permitted')
    if ctype_l == 'host':
      if cand_ip is not None:
        if not _is_public_unicast_ip(cand_ip):
          raise ApiError(422, 'invalid_sdp', 'disallowed host ICE candidate address')
        canon_addr = str(cand_ip)
      elif _UUID4_LOCAL_RE.fullmatch(addr):
        canon_addr = addr.lower()
      else:
        raise ApiError(422, 'invalid_sdp', 'disallowed host ICE candidate address')
    else:  # srflx
      if cand_ip is None:
        raise ApiError(422, 'invalid_sdp', 'disallowed srflx ICE candidate address')
      if not (_is_public_unicast_ip(cand_ip) or (allow_loopback_srflx and cand_ip.is_loopback)):
        raise ApiError(422, 'invalid_sdp', 'disallowed srflx ICE candidate address')
      canon_addr = str(cand_ip)
  else:  # relay_fallback (viewer offer: every candidate MUST be typ relay matching exact canonical configured relay IP & port range)
    if not allowed_relay_ips:
      raise ApiError(422, 'invalid_sdp', 'relay ICE candidates require configured relay IPs')
    if ctype_l != 'relay':
      raise ApiError(422, 'invalid_sdp', 'only relay ICE candidates are permitted in relay_fallback offer')
    if cand_ip is None or cand_ip not in allowed_relay_ips:
      raise ApiError(422, 'invalid_sdp', 'disallowed relay ICE candidate address')
    if not (relay_port_min <= port_num <= relay_port_max):
      raise ApiError(422, 'invalid_sdp', 'relay ICE candidate port outside configured range')
    canon_addr = str(cand_ip)

  ext = parts[8:]
  if len(ext) % 2 != 0:
    raise ApiError(422, 'invalid_sdp', 'malformed ICE candidate extension attributes')
  seen_ext = set()
  ext_out = []
  cand_ufrag = None
  for i in range(0, len(ext), 2):
    k, v = ext[i].lower(), ext[i + 1]
    if k not in _ALLOWED_CAND_EXT or k in seen_ext:
      raise ApiError(422, 'invalid_sdp', 'disallowed ICE candidate extension attribute')
    seen_ext.add(k)
    if k == 'raddr':
      if ctype_l == 'relay':
        expected_unspec = '0.0.0.0' if cand_ip.version == 4 else '::'
        if v != expected_unspec:
          raise ApiError(422, 'invalid_sdp', 'relay ICE candidate raddr must be zeroed')
        canon_v = expected_unspec
      elif ctype_l != 'srflx':
        raise ApiError(422, 'invalid_sdp', 'disallowed raddr on host candidate')
      elif v in ('0.0.0.0', '::'):
        canon_v = v
      elif _UUID4_LOCAL_RE.fullmatch(v):
        canon_v = v.lower()
      else:
        raise ApiError(422, 'invalid_sdp', 'disallowed ICE candidate raddr')
    elif k == 'rport':
      if ctype_l == 'relay':
        if v != '0':
          raise ApiError(422, 'invalid_sdp', 'relay ICE candidate rport must be 0')
        canon_v = '0'
      elif ctype_l != 'srflx':
        raise ApiError(422, 'invalid_sdp', 'disallowed rport on host candidate')
      elif not _SDP_PORT0_RE.fullmatch(v) or not 0 <= int(v) <= 65535:
        raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate rport')
      else:
        canon_v = str(int(v))
    elif k == 'generation':
      if not _SDP_GEN_RE.fullmatch(v) or not 0 <= int(v) <= 999:
        raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate generation')
      canon_v = str(int(v))
    elif k == 'ufrag':
      if not _SDP_UFRAG_RE.fullmatch(v):
        raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate ufrag')
      cand_ufrag = v
      canon_v = v
    elif k == 'network-id':
      if not _SDP_PORT_RE.fullmatch(v) or not 1 <= int(v) <= 65535:
        raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate network-id')
      canon_v = str(int(v))
    elif k == 'network-cost':
      if not _SDP_PORT0_RE.fullmatch(v) or not 0 <= int(v) <= 65535:
        raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate network-cost')
      canon_v = str(int(v))
    else:  # tcptype
      if transport_l != 'tcp' or v.lower() not in _SDP_TCPTYPE_SET:
        raise ApiError(422, 'invalid_sdp', 'invalid ICE candidate tcptype')
      canon_v = v.lower()
    ext_out.extend((k, canon_v))
  if ('raddr' in seen_ext) != ('rport' in seen_ext):
    raise ApiError(422, 'invalid_sdp', 'raddr and rport must appear together')
  if ctype_l == 'relay' and ('raddr' not in seen_ext or 'rport' not in seen_ext):
    raise ApiError(422, 'invalid_sdp', 'relay ICE candidate must include zeroed raddr and rport')

  canon_line = 'a=candidate:' + ' '.join(
    [foundation, component, transport_l, str(int(priority)), canon_addr, str(port_num), 'typ', ctype_l] + ext_out
  )
  if len(canon_line.encode('utf-8')) > _MAX_CANDIDATE_BYTES:
    raise ApiError(422, 'invalid_sdp', 'ICE candidate line too long')
  return canon_line, cand_ip, cand_ufrag


def validate_sdp(raw_sdp, *, allow_loopback_srflx=False):
  """Validate and canonically re-serialize a strict no-TURN WebRTC DataChannel SDP.

  Returns (canonical_sdp, lowercase_dtls_fingerprint). Error messages never echo SDP or IPs.
  """
  return validate_sdp_for_mode(
    raw_sdp, mode='direct', allow_loopback_srflx=allow_loopback_srflx,
  )


def validate_sdp_for_mode(
    raw_sdp,
    *,
    mode,
    allow_loopback_srflx=False,
    allowed_relay_ips=None,
    relay_port_min=61000,
    relay_port_max=61031,
):
  """Validate and canonically re-serialize a WebRTC DataChannel SDP under an explicit mode (no default).

  - mode='direct': strictly host/srflx only (zero relay).
  - mode='relay_fallback': viewer offer requires >=1 candidate, ALL typ relay with exact canonical
    configured relay IP, port in [relay_port_min, relay_port_max], and zeroed raddr/rport.
  """
  if mode not in AUDIO_SESSION_MODES:
    raise ApiError(422, 'invalid_sdp', 'invalid signaling mode')
  relay_ip_set = frozenset(allowed_relay_ips) if allowed_relay_ips else frozenset()
  if mode == 'relay_fallback' and not relay_ip_set:
    raise ApiError(422, 'invalid_sdp', 'relay_fallback SDP validation requires configured relay IPs')
  if not isinstance(raw_sdp, str) or not raw_sdp:
    raise ApiError(422, 'invalid_sdp', 'SDP must be a non-empty string')
  try:
    encoded = raw_sdp.encode('utf-8')
  except UnicodeError:
    raise ApiError(422, 'invalid_sdp', 'SDP must be valid UTF-8') from None
  if len(encoded) > _MAX_SDP_BYTES:
    raise ApiError(422, 'invalid_sdp', 'SDP exceeds maximum size')
  if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]', raw_sdp):
    raise ApiError(422, 'invalid_sdp', 'SDP contains disallowed control characters')
  reject_secrets(raw_sdp)
  norm = raw_sdp.replace('\r\n', '\n')
  if '\r' in norm:
    raise ApiError(422, 'invalid_sdp', 'SDP contains bare CR characters')
  lines = norm.split('\n')
  if lines and lines[-1] == '':
    lines.pop()
  if not lines or any(not ln for ln in lines):
    raise ApiError(422, 'invalid_sdp', 'SDP must not contain empty lines')
  if lines[0] != 'v=0':
    raise ApiError(422, 'invalid_sdp', 'SDP must begin with v=0')

  in_media = False
  seen_v = False
  o_canon = None
  seen_s = False
  seen_t = False
  group_bundle = None
  extmap_allow_mixed = False
  msid_semantic = None
  m_canon = None
  c_ip = None
  c_ver = None
  ice_ufrag = None
  ice_pwd = None
  ice_options = None
  dtls_fingerprint = None
  fp_upper = None
  setup_val = None
  mid_val = None
  sctp_port = None
  max_msg_size = None
  end_of_candidates = False
  candidates = []
  admitted_cand_ips = set()
  cand_ufrags = []

  for idx, ln in enumerate(lines):
    if not _SDP_LINE_RE.match(ln):
      raise ApiError(422, 'invalid_sdp', 'malformed SDP line')
    key, val = ln[0], ln[2:]
    if key not in _SDP_ALLOWED_KEYS:
      raise ApiError(422, 'invalid_sdp', 'disallowed SDP line type')
    if key == 'v':
      if idx != 0 or seen_v or val != '0':
        raise ApiError(422, 'invalid_sdp', 'invalid or duplicate v= line')
      seen_v = True
    elif key == 'o':
      if in_media or o_canon is not None:
        raise ApiError(422, 'invalid_sdp', 'invalid or duplicate o= line')
      toks = val.split(' ')
      if len(toks) != 6 or any(not t for t in toks):
        raise ApiError(422, 'invalid_sdp', 'malformed o= line')
      user, sess_id, sess_ver, nettype, addrtype, o_addr = toks
      if user != '-' and not _SDP_O_USER_MOZ_RE.fullmatch(user):
        raise ApiError(422, 'invalid_sdp', 'disallowed o= username')
      if not _SDP_DIGITS_20_RE.fullmatch(sess_id) or not _SDP_DIGITS_20_RE.fullmatch(sess_ver):
        raise ApiError(422, 'invalid_sdp', 'invalid o= session identifier or version')
      if nettype != 'IN' or addrtype not in ('IP4', 'IP6'):
        raise ApiError(422, 'invalid_sdp', 'invalid o= address type')
      if (addrtype == 'IP4' and o_addr not in ('127.0.0.1', '0.0.0.0')) or (
          addrtype == 'IP6' and o_addr not in ('::1', '::')):
        raise ApiError(422, 'invalid_sdp', 'disallowed o= origin address')
      o_canon = f'o=- {sess_id} {sess_ver} IN IP4 127.0.0.1'
    elif key == 's':
      if in_media or seen_s or val != '-':
        raise ApiError(422, 'invalid_sdp', 's= line must be singleton s=-')
      seen_s = True
    elif key == 't':
      if in_media or seen_t or val != '0 0':
        raise ApiError(422, 'invalid_sdp', 't= line must be singleton t=0 0')
      seen_t = True
    elif key == 'm':
      if m_canon is not None:
        raise ApiError(422, 'invalid_sdp', 'SDP must contain exactly one m= section')
      mm = _SDP_M_RE.match(val)
      if not mm or not 1 <= int(mm.group(1)) <= 65535:
        raise ApiError(422, 'invalid_sdp', 'SDP must contain only a single active WebRTC DataChannel section')
      in_media = True
      m_canon = f'm=application {int(mm.group(1))} UDP/DTLS/SCTP webrtc-datachannel'
    elif key == 'c':
      if c_ip is not None:
        raise ApiError(422, 'invalid_sdp', 'SDP must contain exactly one c= line')
      cm = _SDP_C_RE.match(val)
      if not cm:
        raise ApiError(422, 'invalid_sdp', 'invalid SDP connection line')
      expected_v = 4 if cm.group(1) == 'IP4' else 6
      parsed_c = _parse_ip(cm.group(2))
      if parsed_c is None:
        raise ApiError(422, 'invalid_sdp', 'disallowed SDP connection address')
      if parsed_c.version != expected_v:
        raise ApiError(422, 'invalid_sdp', 'SDP connection address family mismatch')
      c_ip = parsed_c
      c_ver = expected_v
    elif key == 'a':
      if val.startswith('group:BUNDLE '):
        if in_media or group_bundle is not None:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate group:BUNDLE attribute')
        bmid = val[len('group:BUNDLE '):]
        if not _SDP_MID_RE.fullmatch(bmid):
          raise ApiError(422, 'invalid_sdp', 'invalid group:BUNDLE mid')
        group_bundle = bmid
      elif val == 'extmap-allow-mixed':
        if in_media or extmap_allow_mixed:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate extmap-allow-mixed attribute')
        extmap_allow_mixed = True
      elif val.startswith('msid-semantic:'):
        if in_media or msid_semantic is not None:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate msid-semantic attribute')
        rest = val[len('msid-semantic:'):]
        if rest not in _SDP_MSID_CANON:
          raise ApiError(422, 'invalid_sdp', 'disallowed msid-semantic value')
        msid_semantic = _SDP_MSID_CANON[rest]
      elif val.startswith('ice-ufrag:'):
        if ice_ufrag is not None:
          raise ApiError(422, 'invalid_sdp', 'duplicate ice-ufrag attribute')
        u = val[len('ice-ufrag:'):]
        if not _SDP_UFRAG_RE.fullmatch(u):
          raise ApiError(422, 'invalid_sdp', 'invalid ice-ufrag attribute')
        ice_ufrag = u
      elif val.startswith('ice-pwd:'):
        if ice_pwd is not None:
          raise ApiError(422, 'invalid_sdp', 'duplicate ice-pwd attribute')
        p = val[len('ice-pwd:'):]
        if not _SDP_PWD_RE.fullmatch(p):
          raise ApiError(422, 'invalid_sdp', 'invalid ice-pwd attribute')
        ice_pwd = p
      elif val.startswith('ice-options:'):
        if ice_options is not None:
          raise ApiError(422, 'invalid_sdp', 'duplicate ice-options attribute')
        raw_opts = val[len('ice-options:'):]
        if not raw_opts or any(ch in raw_opts for ch in ('\t', '\v', '\f')):
          raise ApiError(422, 'invalid_sdp', 'disallowed ice-options token')
        toks = raw_opts.split(' ')
        if any(not t or t not in _SDP_ICE_OPTIONS_SET for t in toks) or len(set(toks)) != len(toks):
          raise ApiError(422, 'invalid_sdp', 'disallowed ice-options token')
        ice_options = tuple(t for t in _SDP_ICE_OPTIONS_ORDER if t in toks)
      elif val.startswith('fingerprint:'):
        if dtls_fingerprint is not None:
          raise ApiError(422, 'invalid_sdp', 'duplicate DTLS fingerprint in SDP')
        fm = _SDP_FP_RE.match(val[len('fingerprint:'):])
        if not fm:
          raise ApiError(422, 'invalid_sdp', 'SDP fingerprint must use sha-256')
        fp_hex = fm.group(1)
        dtls_fingerprint = 'sha-256 ' + fp_hex.lower()
        fp_upper = fp_hex.upper()
      elif val.startswith('setup:'):
        if not in_media or setup_val is not None:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate setup attribute')
        sval = val[len('setup:'):]
        if sval not in _SDP_SETUP_SET:
          raise ApiError(422, 'invalid_sdp', 'invalid setup attribute')
        setup_val = sval
      elif val.startswith('mid:'):
        if not in_media or mid_val is not None:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate mid attribute')
        mval = val[len('mid:'):]
        if not _SDP_MID_RE.fullmatch(mval):
          raise ApiError(422, 'invalid_sdp', 'invalid mid attribute')
        mid_val = mval
      elif val.startswith('sctp-port:'):
        if not in_media or sctp_port is not None:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate sctp-port in SDP')
        sp = val[len('sctp-port:'):]
        if not _SDP_PORT_RE.fullmatch(sp) or not 1 <= int(sp) <= 65535:
          raise ApiError(422, 'invalid_sdp', 'invalid sctp-port in SDP')
        sctp_port = int(sp)
      elif val.startswith('max-message-size:'):
        if not in_media or max_msg_size is not None:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate max-message-size attribute')
        mms = val[len('max-message-size:'):]
        if not _SDP_MAX_MSG_RE.fullmatch(mms) or not 1 <= int(mms) <= 0x7FFFFFFF:
          raise ApiError(422, 'invalid_sdp', 'invalid max-message-size attribute')
        max_msg_size = int(mms)
      elif val == 'end-of-candidates':
        if not in_media or end_of_candidates:
          raise ApiError(422, 'invalid_sdp', 'invalid or duplicate end-of-candidates attribute')
        end_of_candidates = True
      elif val.startswith('candidate:'):
        if not in_media:
          raise ApiError(422, 'invalid_sdp', 'ICE candidate must appear in media section')
        if len(candidates) >= _MAX_CANDIDATES:
          raise ApiError(422, 'invalid_sdp', 'too many ICE candidates in SDP')
        canon_cand, cand_ip, cand_ufrag = _validate_candidate(
          ln,
          val[len('candidate:'):],
          mode=mode,
          allow_loopback_srflx=allow_loopback_srflx,
          allowed_relay_ips=relay_ip_set,
          relay_port_min=relay_port_min,
          relay_port_max=relay_port_max,
        )
        candidates.append(canon_cand)
        if cand_ip is not None:
          admitted_cand_ips.add((cand_ip.version, cand_ip))
        if cand_ufrag is not None:
          cand_ufrags.append(cand_ufrag)
      else:
        raise ApiError(422, 'invalid_sdp', 'disallowed SDP attribute')

  if not seen_v or o_canon is None or not seen_s or not seen_t:
    raise ApiError(422, 'invalid_sdp', 'SDP missing required v=, o=, s=, or t= session line')
  if m_canon is None or c_ip is None:
    raise ApiError(422, 'invalid_sdp', 'SDP missing required m= or c= line')
  if mode == 'relay_fallback' and not candidates:
    raise ApiError(422, 'invalid_sdp', 'relay_fallback offer must contain at least one relay ICE candidate')
  if not c_ip.is_unspecified and (c_ip.version, c_ip) not in admitted_cand_ips:
    raise ApiError(422, 'invalid_sdp', 'SDP connection address does not match an admitted candidate')
  if ice_ufrag is None or ice_pwd is None or dtls_fingerprint is None:
    raise ApiError(422, 'invalid_sdp', 'SDP missing required ICE or DTLS attributes')
  if setup_val is None or mid_val is None or sctp_port is None:
    raise ApiError(422, 'invalid_sdp', 'SDP missing required setup, mid, or sctp-port attribute')
  if group_bundle is not None and group_bundle != mid_val:
    raise ApiError(422, 'invalid_sdp', 'group:BUNDLE mid does not match media mid')
  if any(cu != ice_ufrag for cu in cand_ufrags):
    raise ApiError(422, 'invalid_sdp', 'ICE candidate ufrag does not match ice-ufrag')

  out = ['v=0', o_canon, 's=-', 't=0 0']
  if group_bundle is not None:
    out.append(f'a=group:BUNDLE {group_bundle}')
  if extmap_allow_mixed:
    out.append('a=extmap-allow-mixed')
  if msid_semantic is not None:
    out.append(msid_semantic)
  out.append(m_canon)
  out.append('c=IN IP4 0.0.0.0' if c_ver == 4 else 'c=IN IP6 ::')
  out.extend(candidates)
  out.append(f'a=ice-ufrag:{ice_ufrag}')
  out.append(f'a=ice-pwd:{ice_pwd}')
  if ice_options:
    out.append('a=ice-options:' + ' '.join(ice_options))
  out.append(f'a=fingerprint:sha-256 {fp_upper}')
  out.append(f'a=setup:{setup_val}')
  out.append(f'a=mid:{mid_val}')
  out.append(f'a=sctp-port:{sctp_port}')
  if max_msg_size is not None:
    out.append(f'a=max-message-size:{max_msg_size}')
  if end_of_candidates:
    out.append('a=end-of-candidates')
  canonical = '\r\n'.join(out) + '\r\n'
  if len(canonical.encode('utf-8')) > _MAX_SDP_BYTES:
    raise ApiError(422, 'invalid_sdp', 'SDP exceeds maximum size')
  return canonical, dtls_fingerprint


def _validate_asset_title(raw):
  if raw is None:
    return None
  if (not isinstance(raw, str) or not raw.strip() or len(raw) > AUDIO_MAX_TITLE_CHARS
      or '/' in raw or '\\' in raw
      or re.search(r'[\x00-\x1f\x7f\ud800-\udfff]', raw)):
    raise ApiError(422, 'bad_audio_title', 'invalid audio title')
  reject_secrets(raw)
  return raw


def _validate_asset_spec(data):
  if not isinstance(data, dict) or data.keys() - {'sha256', 'size', 'mime', 'codec', 'duration_ms', 'title'}:
    raise ApiError(422, 'bad_audio_asset', 'invalid audio asset fields')
  sha = data.get('sha256')
  if not isinstance(sha, str) or not _SHA256_HEX_RE.fullmatch(sha):
    raise ApiError(422, 'bad_audio_sha256', 'sha256 must be 64 lowercase hex characters')
  size = data.get('size')
  if type(size) is not int or not 1 <= size <= AUDIO_MAX_BYTES:
    raise ApiError(422, 'bad_audio_size', f'size must be between 1 and {AUDIO_MAX_BYTES} bytes')
  if data.get('mime') != AUDIO_MIME:
    raise ApiError(422, 'bad_audio_mime', f'only {AUDIO_MIME} is supported')
  if data.get('codec') != AUDIO_CODEC:
    raise ApiError(422, 'bad_audio_codec', f'only {AUDIO_CODEC} is supported')
  duration_ms = data.get('duration_ms')
  if duration_ms is not None and (type(duration_ms) is not int or not 1 <= duration_ms <= AUDIO_MAX_DURATION_MS):
    raise ApiError(422, 'bad_audio_duration', f'duration_ms must be between 1 and {AUDIO_MAX_DURATION_MS}')
  title = _validate_asset_title(data.get('title'))
  return {
    'sha256': sha,
    'size': size,
    'mime': AUDIO_MIME,
    'codec': AUDIO_CODEC,
    'duration_ms': duration_ms,
    'title': title,
  }


def _positive_id(value, code='bad_audio_id'):
  if type(value) is not int or not 0 < value < 2**63:
    raise ApiError(422, code, 'invalid id')
  return value


def _asset_view(row, *, source_online=False, relay_fallback_available=False):
  return {
    'id': row['id'],
    'widget_message_id': row['widget_message_id'],
    'sha256': row['sha256'],
    'size': row['size'],
    'mime': row['mime'],
    'codec': row['codec'],
    'duration_ms': row['duration_ms'],
    'title': row['title'],
    'created_at': row['created_at'],
    'source_online': bool(source_online),
    'relay_fallback_available': bool(relay_fallback_available),
  }


def _parse_wait(raw_wait):
  if type(raw_wait) is bool or not isinstance(raw_wait, (int, float)) or raw_wait != raw_wait:
    raise ApiError(422, 'bad_wait', f'wait must be between 0 and {int(AUDIO_CLAIM_MAX_WAIT)} seconds')
  wait = float(raw_wait)
  if wait < 0 or wait > AUDIO_CLAIM_MAX_WAIT or wait == float('inf'):
    raise ApiError(422, 'bad_wait', f'wait must be between 0 and {int(AUDIO_CLAIM_MAX_WAIT)} seconds')
  return wait


def _normalize_bytes(val):
  if val is None:
    return 0
  if type(val) is not int or not 0 <= val <= AUDIO_MAX_BYTES:
    raise ApiError(422, 'bad_signal', 'invalid bytes_transferred')
  return val


def _validate_signal_reason(raw, allowed_set):
  if raw is None:
    return None
  if not isinstance(raw, str) or raw not in allowed_set:
    raise ApiError(422, 'bad_signal', 'invalid signal reason')
  return raw


def _parse_audio_caps(raw):
  if not raw:
    return frozenset()
  out = set()
  for part in str(raw).split(','):
    tok = part.strip()
    if tok == AUDIO_RELAY_CAP_TOKEN:
      out.add(tok)
  return frozenset(out)


class WidgetAudioMixin:
  """Ephemeral in-memory WebRTC DataChannel signaling broker and asset registry."""

  def _init_widget_audio(self):
    self._audio_lock = threading.Lock()
    self._audio_cv = threading.Condition(self._audio_lock)
    self._audio_sessions = {}           # sid -> session dict
    self._audio_receipts = {}           # sid -> SDP-free/IP-free post-answer transfer receipt
    self._audio_viewer_hist = {}        # viewer_id -> [timestamps]
    self._audio_polls = set()           # active bot_ids in audio/claim
    self._audio_bot_caps = {}           # bot_id -> frozenset of advertised capabilities
    self._audio_relay_grants = {}       # fallback_token -> single-use grant dict
    self._audio_relay_ids = {}          # relay_id -> {expires_at, viewer_id, widget_message_id, asset_id}
    self._audio_relay_viewer_mints = {} # viewer_id -> [timestamps] (1h window)
    self._audio_relay_org_mints = []    # [timestamps] (24h window)
    self._audio_stopping = False

  def _turn_relay_protocol(self):
    urls = self.settings.p2p_turn_url_list()
    has_turns = any(u.startswith('turns:') for u in urls)
    has_udp = any(u.startswith('turn:') and 'transport=tcp' not in u for u in urls)
    has_tcp = any(u.startswith('turn:') and 'transport=tcp' in u for u in urls)
    parts = []
    if has_turns:
      parts.append('turns/tcp')
    if has_udp:
      parts.append('turn/udp')
    if has_tcp:
      parts.append('turn/tcp')
    return '+'.join(parts) or None

  def _bot_supports_relay_locked(self, bot_id):
    return bot_id is not None and AUDIO_RELAY_CAP_TOKEN in self._audio_bot_caps.get(bot_id, ())

  def _expire_relay_grants_locked(self, now):
    for tok, gr in list(self._audio_relay_grants.items()):
      if now >= gr['expires_at']:
        self._audio_relay_grants.pop(tok, None)
    for rid, info in list(self._audio_relay_ids.items()):
      if now >= info['expires_at']:
        self._audio_relay_ids.pop(rid, None)
    for vid in list(self._audio_relay_viewer_mints):
      kept = [t for t in self._audio_relay_viewer_mints[vid] if now - t < 3600.0]
      if kept:
        self._audio_relay_viewer_mints[vid] = kept
      else:
        self._audio_relay_viewer_mints.pop(vid, None)
    self._audio_relay_org_mints = [t for t in self._audio_relay_org_mints if now - t < 86400.0]

  def _count_active_relays_locked(self, *, viewer_id=None, mid=None, asset_id=None):
    seen_sids = set()
    total = 0
    for gr in self._audio_relay_grants.values():
      if viewer_id is not None and gr['viewer_id'] != viewer_id:
        continue
      if mid is not None and gr['widget_message_id'] != mid:
        continue
      if asset_id is not None and gr['asset_id'] != asset_id:
        continue
      total += 1
    for sid, s in self._audio_sessions.items():
      if s.get('mode') != 'relay_fallback' or s['status'] not in ('pending', 'claimed', 'answered'):
        continue
      seen_sids.add(sid)
      if viewer_id is not None and s['viewer_id'] != viewer_id:
        continue
      if mid is not None and s['widget_message_id'] != mid:
        continue
      if asset_id is not None and s['asset_id'] != asset_id:
        continue
      total += 1
    for sid, rcpt in self._audio_receipts.items():
      if sid in seen_sids or rcpt.get('mode') != 'relay_fallback' or rcpt.get('audited'):
        continue
      if viewer_id is not None and rcpt['viewer_id'] != viewer_id:
        continue
      if mid is not None and rcpt['widget_message_id'] != mid:
        continue
      if asset_id is not None and rcpt['asset_id'] != asset_id:
        continue
      total += 1
    return total

  def _audio_allow_loopback_srflx(self):
    from urllib.parse import urlsplit
    from .config import is_loopback
    if not is_loopback(self.settings.bind):
      return False
    pub = (self.settings.public_url or '').strip()
    if not pub:
      return True
    host = (urlsplit(pub).hostname or '').strip()
    return bool(host) and is_loopback(host)

  @staticmethod
  def _session_deadline(sess):
    return min(sess['last_activity_at'] + AUDIO_SESSION_IDLE_TTL_SEC, sess['absolute_expires_at'])

  def _expire_session_locked(self, sid, sess, now, audits):
    if sess['status'] in ('pending', 'claimed', 'answered'):
      if now >= self._session_deadline(sess):
        was_answered_delivered = (sess['status'] == 'answered' and sess.get('answer_delivered'))
        sess['status'] = 'expired'
        sess['reason'] = 'session_expired'
        sess['offer_sdp'] = None
        sess['answer_sdp'] = None
        sess['viewer_dtls_fingerprint'] = None
        sess['expires_at'] = now + AUDIO_SESSION_TOMBSTONE_TTL_SEC
        if not was_answered_delivered:
          self._audio_receipts.pop(sid, None)
          if not sess['audited']:
            sess['audited'] = True
            audits.append(self._session_audit_tuple(sess, 'timeout', sess.get('bytes_transferred', 0)))
        self._audio_cv.notify_all()
        return 'expired'
      return 'live'
    if now >= sess['expires_at']:
      self._audio_sessions.pop(sid, None)
      return 'evicted'
    return 'live'

  def _expire_receipts_locked(self, now, audits):
    for sid, rcpt in list(self._audio_receipts.items()):
      if now >= rcpt['expires_at']:
        self._audio_receipts.pop(sid, None)
        if not rcpt['audited']:
          rcpt['audited'] = True
          audits.append(self._session_audit_tuple(rcpt, 'timeout', 0))

  def _expire_all_locked(self, now, audits):
    for sid, sess in list(self._audio_sessions.items()):
      self._expire_session_locked(sid, sess, now, audits)
    self._expire_receipts_locked(now, audits)
    self._expire_relay_grants_locked(now)

  def _stop_widget_audio(self):
    with self._audio_lock:
      self._audio_stopping = True
      self._audio_cv.notify_all()

  def _audio_ice_servers(self):
    stun = getattr(self, '_stun', None)
    bound_port = stun.bound_port if stun is not None and stun.bound_port > 0 else None
    return self.settings.p2p_ice_servers(stun_port=bound_port)

  def _audio_source_online(self, c, source_bot_id, now):
    if source_bot_id is None:
      return False
    bot = c.execute(
      'SELECT * FROM widget_bot_tokens WHERE id=? AND revoked_at IS NULL AND scope_audio_source=1',
      (source_bot_id,),
    ).fetchone()
    if bot is None or bot['expires_at'] <= now:
      return False
    ref = bot['last_seen_at'] if bot['last_seen_at'] is not None else bot['created_at']
    from .widgets import BOT_OFFLINE_SECONDS
    return (now - ref) <= BOT_OFFLINE_SECONDS

  def _check_audio_viewer_active(self, c, actor):
    p = self._principal(c, actor['id'])
    if not p or p['status'] != 'admitted':
      raise ApiError(403, 'viewer_revoked', 'viewer access revoked')
    if p['kind'] == 'guest':
      u = c.execute("SELECT status FROM users WHERE principal_id=? AND role='guest'", (p['id'],)).fetchone()
      if not u or u['status'] != 'active':
        raise ApiError(403, 'viewer_revoked', 'viewer access revoked')
    elif p['kind'] != 'owner':
      raise ApiError(403, 'forbidden', 'only browser Owner or Guest sessions may access this endpoint')
    return p

  def _session_audit_tuple(self, sess, outcome, bytes_transferred=0):
    return (
      sess['widget_message_id'],
      sess['bot_id'],
      sess['bot_label'],
      sess['asset_id'],
      sess['viewer_id'],
      outcome,
      int(bytes_transferred),
      sess.get('mode') or 'direct',
      sess.get('fallback_of'),
      sess.get('relay_protocol'),
      sess.get('reason'),
    )

  def _record_audio_audits_in_tx(self, c, rows, now):
    for mid, bot_id, bot_label, asset_id, viewer_id, outcome, nbytes, mode, fallback_of, relay_protocol, reason in rows:
      detail = {
        'asset_id': asset_id,
        'viewer_id': viewer_id,
        'mode': mode or 'direct',
        'outcome': outcome,
        'bytes': nbytes,
      }
      if fallback_of:
        detail['fallback_of'] = fallback_of
      if relay_protocol:
        detail['relay_protocol'] = relay_protocol
      if reason:
        detail['reason'] = reason
      c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
        'VALUES(?,?,?,?,?,?)',
        (mid, bot_id, bot_label, 'audio_transfer', json.dumps(detail), now),
      )

  def _record_relay_mint_in_tx(self, c, mid, bot_id, bot_label, asset_id, viewer_id, fallback_of, reason, cred_expires_at, ttl_sec, now):
    c.execute(
      'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,detail_json,created_at) '
      'VALUES(?,?,?,?,?,?)',
      (
        mid,
        bot_id,
        bot_label,
        'audio_relay_minted',
        json.dumps({
          'asset_id': asset_id,
          'viewer_id': viewer_id,
          'fallback_of': fallback_of,
          'reason': reason,
          'cred_expires_at': int(cred_expires_at),
          'ttl_sec': int(ttl_sec),
        }),
        now,
      ),
    )

  def _flush_audio_audits(self, rows, now):
    if not rows:
      return
    with self.db.tx() as c:
      self._record_audio_audits_in_tx(c, rows, now)

  def _drop_audio_sessions_where(self, predicate, *, outcome='dropped', reason='dropped', record=True):
    audits = []
    with self._audio_lock:
      now = self.now()
      touched_sids = set()
      for sid, sess in list(self._audio_sessions.items()):
        if sess['status'] in ('pending', 'claimed', 'answered') and predicate(sess):
          touched_sids.add(sid)
          self._audio_receipts.pop(sid, None)
          sess['status'] = 'cancelled'
          sess['reason'] = reason
          sess['offer_sdp'] = None
          sess['answer_sdp'] = None
          sess['viewer_dtls_fingerprint'] = None
          sess['expires_at'] = now + AUDIO_SESSION_TOMBSTONE_TTL_SEC
          if not sess['audited']:
            sess['audited'] = True
            audits.append(self._session_audit_tuple(sess, outcome, sess.get('bytes_transferred', 0)))
      for sid, rcpt in list(self._audio_receipts.items()):
        if sid not in touched_sids and predicate(rcpt):
          self._audio_receipts.pop(sid, None)
          if not rcpt['audited']:
            rcpt['reason'] = reason
            rcpt['audited'] = True
            audits.append(self._session_audit_tuple(rcpt, outcome, 0))
      for tok, gr in list(self._audio_relay_grants.items()):
        if predicate(gr):
          self._audio_relay_grants.pop(tok, None)
      if audits:
        self._audio_cv.notify_all()
    if record and audits:
      self._flush_audio_audits(audits, now)
    return audits

  def _drop_audio_sessions_for_bot(self, bot_id, *, reason='source_offline', record=True):
    with self._audio_lock:
      self._audio_bot_caps.pop(bot_id, None)
    return self._drop_audio_sessions_where(lambda s: s['bot_id'] == bot_id, outcome='dropped', reason=reason, record=record)

  def _drop_audio_sessions_for_asset(self, mid, aid, *, reason='asset_revoked', record=True):
    return self._drop_audio_sessions_where(
      lambda s: s['widget_message_id'] == mid and s['asset_id'] == aid,
      outcome='dropped', reason=reason, record=record,
    )

  def _drop_audio_sessions_for_widget(self, mid, *, guest_only=False, reason='widget_ended', record=True):
    return self._drop_audio_sessions_where(
      lambda s: s['widget_message_id'] == mid and (not guest_only or s['viewer_kind'] == 'guest'),
      outcome='dropped', reason=reason, record=record,
    )

  def _drop_audio_sessions_for_viewer(self, viewer_id, *, reason='viewer_revoked', record=True):
    return self._drop_audio_sessions_where(
      lambda s: s['viewer_id'] == viewer_id,
      outcome='cancelled', reason=reason, record=record,
    )

  def sweep_widget_audio(self, now=None):
    explicit_now = now
    audits = []
    with self._audio_lock:
      now = self.now() if explicit_now is None else explicit_now
      self._expire_all_locked(now, audits)
      for vid in list(self._audio_viewer_hist):
        kept = [t for t in self._audio_viewer_hist[vid] if now - t < 60.0]
        if kept:
          self._audio_viewer_hist[vid] = kept
        else:
          self._audio_viewer_hist.pop(vid, None)
    if audits:
      self._flush_audio_audits(audits, now)
    return len(audits)

  # --- asset endpoints -----------------------------------------------------

  def _audio_attachment(self, c, actor, w, assets):
    """Resolve an explicit same-chat recording to a file the viewer can already download."""
    if actor['kind'] != 'owner' or not assets:
      return
    public = json.loads(w['public_json'])
    ref = public.get('recording') if isinstance(public, dict) else None
    if not isinstance(ref, dict) or type(ref.get('assetId')) is not int:
      return
    message = ref.get('message')
    asset = next((a for a in assets if a['id'] == ref['assetId']), None)
    if not asset or type(message) is not int or not 0 < message < 2**63:
      return
    row = c.execute(
      "SELECT a.id FROM messages m JOIN message_attachments ma ON ma.message_id=m.id "
      "JOIN attachments a ON a.id=ma.attachment_id "
      "WHERE m.id=? AND m.conversation_id=? AND m.state='delivered' AND m.cancelled_at IS NULL "
      "AND m.sender_id=? AND a.uploader_id=m.sender_id AND a.removed_at IS NULL "
      "AND a.sha256=? AND a.size_bytes=? AND a.mime_type=? ORDER BY ma.position LIMIT 1",
      (message, w['conversation_id'], w['controller_principal_id'], asset['sha256'], asset['size'], asset['mime']),
    ).fetchone()
    if row:
      try:
        self._attachment_row(actor, row['id'], include_all=False)
      except ApiError:
        return
      asset['attachment_id'] = row['id']

  def widget_audio_assets_list(self, actor, mid, *, include_all=False):
    now = self.now()
    with self.db.read() as c:
      self._check_audio_viewer_active(c, actor)
      w = self._widget(c, actor, mid, include_all=include_all)
      allow_guest = bool(w['allow_guest_audio'])
      is_guest = actor['kind'] == 'guest'
      can_transfer = (w['mode'] == 'live' and not w['ended'] and (not is_guest or allow_guest))
      rows = c.execute(
        'SELECT * FROM widget_audio_assets WHERE widget_message_id=? AND revoked_at IS NULL ORDER BY id ASC',
        (mid,),
      ).fetchall()
      turn_enabled = self.settings.p2p_turn_enabled()
      with self._audio_lock:
        bot_caps_snap = dict(self._audio_bot_caps)
      assets = []
      any_relay = False
      for r in rows:
        online = self._audio_source_online(c, r['source_bot_token_id'], now)
        bot_cap = (r['source_bot_token_id'] is not None
                   and AUDIO_RELAY_CAP_TOKEN in bot_caps_snap.get(r['source_bot_token_id'], ()))
        relay_ok = bool(can_transfer and turn_enabled and online and bot_cap)
        if relay_ok:
          any_relay = True
        assets.append(_asset_view(r, source_online=online, relay_fallback_available=relay_ok))
      if can_transfer:
        self._audio_attachment(c, actor, w, assets)
      return {
        'assets': assets,
        'ice_servers': self._audio_ice_servers(),
        'allow_guest_audio': allow_guest,
        'can_transfer': can_transfer,
        'relay_fallback_available': any_relay,
      }

  def widget_bot_audio_assets_list(self, bot, mid):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='audio_source')
    now = self.now()
    dead = False
    newly_revoked = False
    reconnected = False
    out = None
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        rows = c.execute(
          'SELECT * FROM widget_audio_assets WHERE widget_message_id=? AND revoked_at IS NULL ORDER BY id ASC',
          (mid,),
        ).fetchall()
        assets = [
          _asset_view(r, source_online=self._audio_source_online(c, r['source_bot_token_id'], now))
          for r in rows
        ]
        out = {
          'assets': assets,
          'ice_servers': self._audio_ice_servers(),
          'allow_guest_audio': bool(w['allow_guest_audio']),
          'can_transfer': (w['mode'] == 'live' and not w['ended']),
        }
    if newly_revoked:
      self.events.notify()
      self._widget_bot_notify()
    elif reconnected:
      self.events.notify()
    if dead:
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    return out

  def widget_bot_audio_asset_register(self, bot, mid, data):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='audio_source')
    spec = _validate_asset_spec(data)
    now = self.now()
    dead = False
    newly_revoked = False
    reconnected = False
    status = 201
    asset = None
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        if w['mode'] != 'live':
          raise ApiError(400, 'static_widget')
        if w['ended']:
          raise ApiError(409, 'widget_ended')
        reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        existing = c.execute(
          'SELECT * FROM widget_audio_assets WHERE widget_message_id=? AND sha256=? AND revoked_at IS NULL '
          'ORDER BY id DESC LIMIT 1',
          (mid, spec['sha256']),
        ).fetchone()
        if existing is not None:
          if (existing['size'], existing['mime'], existing['codec'], existing['duration_ms'], existing['title']) != (
              spec['size'], spec['mime'], spec['codec'], spec['duration_ms'], spec['title']):
            raise ApiError(409, 'asset_commitment_mismatch', 'existing active asset has a different commitment')
          c.execute(
            'UPDATE widget_audio_assets SET source_bot_token_id=? WHERE id=?',
            (cur_bot['id'], existing['id']),
          )
          row = c.execute('SELECT * FROM widget_audio_assets WHERE id=?', (existing['id'],)).fetchone()
          asset = _asset_view(row, source_online=True)
          status = 200
        else:
          active_count = c.execute(
            'SELECT COUNT(*) FROM widget_audio_assets WHERE widget_message_id=? AND revoked_at IS NULL',
            (mid,),
          ).fetchone()[0]
          if active_count >= AUDIO_MAX_ASSETS_PER_WIDGET:
            raise ApiError(429, 'audio_asset_limit', f'at most {AUDIO_MAX_ASSETS_PER_WIDGET} active audio assets per widget')
          aid = c.execute(
            'INSERT INTO widget_audio_assets(widget_message_id,source_bot_token_id,sha256,size,mime,codec,'
            'duration_ms,title,created_at,revoked_at) VALUES(?,?,?,?,?,?,?,?,?,NULL)',
            (mid, cur_bot['id'], spec['sha256'], spec['size'], spec['mime'], spec['codec'],
             spec['duration_ms'], spec['title'], now),
          ).lastrowid
          row = c.execute('SELECT * FROM widget_audio_assets WHERE id=?', (aid,)).fetchone()
          asset = _asset_view(row, source_online=True)
          status = 201
    if newly_revoked:
      self.events.notify()
      self._widget_bot_notify()
    elif reconnected:
      self.events.notify()
    if dead:
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    return status, {'asset': asset}

  def widget_audio_asset_delete(self, actor, mid, aid):
    _positive_id(aid, 'bad_audio_id')
    now = self.now()
    with self.db.tx() as c:
      if actor['kind'] == 'guest':
        raise ApiError(403, 'forbidden', 'only the Owner, widget controller, or audio source bot may revoke audio assets')
      w = self._widget(c, actor, mid)
      if actor['kind'] != 'owner' and actor['id'] != w['controller_principal_id']:
        raise ApiError(403, 'not_controller')
      row = c.execute(
        'SELECT * FROM widget_audio_assets WHERE id=? AND widget_message_id=? AND revoked_at IS NULL',
        (aid, mid),
      ).fetchone()
      if row is None:
        raise ApiError(404, 'no_audio_asset')
      c.execute('UPDATE widget_audio_assets SET revoked_at=? WHERE id=?', (now, aid))
    self._drop_audio_sessions_for_asset(mid, aid, reason='asset_revoked')
    return {'ok': True, 'asset_id': aid, 'revoked_at': now}

  def widget_bot_audio_asset_delete(self, bot, mid, aid):
    _positive_id(aid, 'bad_audio_id')
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='audio_source')
    now = self.now()
    dead = False
    newly_revoked = False
    reconnected = False
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, now)
      if cur_bot is None:
        dead = True
      else:
        reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, now)
        row = c.execute(
          'SELECT * FROM widget_audio_assets WHERE id=? AND widget_message_id=? AND revoked_at IS NULL',
          (aid, mid),
        ).fetchone()
        if row is None:
          raise ApiError(404, 'no_audio_asset')
        c.execute('UPDATE widget_audio_assets SET revoked_at=? WHERE id=?', (now, aid))
    if newly_revoked:
      self.events.notify()
      self._widget_bot_notify()
    elif reconnected:
      self.events.notify()
    if dead:
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    self._drop_audio_sessions_for_asset(mid, aid, reason='asset_revoked')
    return {'ok': True, 'asset_id': aid, 'revoked_at': now}

  # --- signaling endpoints -------------------------------------------------

  def widget_audio_relay_mint(self, actor, mid, sid, data, *, include_all=False):
    if not _SID_RE.fullmatch(sid or ''):
      raise ApiError(404, 'no_audio_session')
    if not isinstance(data, dict) or data.keys() != {'reason'}:
      raise ApiError(422, 'bad_relay_reason', 'expected reason in (ice_failed, ice_timeout)')
    reason = data.get('reason')
    if not isinstance(reason, str) or reason not in AUDIO_RELAY_ELIGIBLE_REASONS:
      raise ApiError(422, 'bad_relay_reason', 'relay fallback is only permitted for ice_failed or ice_timeout')
    if not self.settings.p2p_turn_enabled():
      raise ApiError(409, 'relay_unavailable', 'self-hosted relay fallback is not configured')

    db_now = self.now()
    with self.db.read() as c:
      viewer = self._check_audio_viewer_active(c, actor)
      w = self._widget(c, actor, mid, include_all=include_all)
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if w['ended']:
        raise ApiError(409, 'widget_ended')
      if viewer['kind'] == 'guest' and not w['allow_guest_audio']:
        raise ApiError(403, 'guest_audio_disabled', 'audio transfers are disabled for Guests on this widget')
      viewer_id, viewer_kind = viewer['id'], viewer['kind']

    with self._audio_lock:
      pre_now = self.now()
      sess = self._audio_sessions.get(sid)
      if sess is None or sess['widget_message_id'] != mid or sess['viewer_id'] != viewer_id:
        raise ApiError(404, 'no_audio_session')
      if sess.get('mode') != 'direct':
        raise ApiError(409, 'relay_not_eligible', 'only a direct session may request relay fallback')
      if sess.get('fallback_consumed'):
        raise ApiError(409, 'relay_already_minted', 'relay fallback was already minted for this session')
      if not sess.get('answer_delivered'):
        raise ApiError(409, 'relay_not_eligible', 'direct session did not complete signaling')
      if sess['status'] == 'answered':
        ref_t = sess.get('answered_at') or sess['created_at']
        if pre_now - ref_t > AUDIO_RELAY_FALLBACK_WINDOW_SEC:
          raise ApiError(409, 'relay_window_expired', 'relay fallback window expired')
      elif sess['status'] == 'expired':
        ref_t = sess.get('answered_at') or sess['created_at']
        rcpt0 = self._audio_receipts.get(sid)
        if rcpt0 is None or rcpt0.get('audited'):
          raise ApiError(409, 'relay_not_eligible', 'session is not eligible for relay fallback')
        if pre_now - ref_t > AUDIO_RELAY_FALLBACK_WINDOW_SEC:
          raise ApiError(409, 'relay_window_expired', 'relay fallback window expired')
      elif sess['status'] == 'cancelled':
        if sess.get('reason') not in AUDIO_RELAY_ELIGIBLE_REASONS:
          raise ApiError(409, 'relay_not_eligible', 'session failure reason is not eligible for relay fallback')
        failed_at = sess.get('failed_at')
        if failed_at is None or pre_now - failed_at > AUDIO_RELAY_FALLBACK_WINDOW_SEC:
          raise ApiError(409, 'relay_window_expired', 'relay fallback window expired')
      else:
        raise ApiError(409, 'relay_not_eligible', 'session is not eligible for relay fallback')
      aid = sess['asset_id']
      expected_bot_id = sess['bot_id']

    db_now = self.now()
    with self.db.read() as c:
      viewer = self._check_audio_viewer_active(c, actor)
      w = self._widget(c, actor, mid, include_all=include_all)
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if w['ended']:
        raise ApiError(409, 'widget_ended')
      if viewer['kind'] == 'guest' and not w['allow_guest_audio']:
        raise ApiError(403, 'guest_audio_disabled', 'audio transfers are disabled for Guests on this widget')
      asset = c.execute(
        'SELECT * FROM widget_audio_assets WHERE id=? AND widget_message_id=? AND revoked_at IS NULL',
        (aid, mid),
      ).fetchone()
      if asset is None:
        raise ApiError(404, 'no_audio_asset')
      source_bot_id = asset['source_bot_token_id']
      if source_bot_id is None or source_bot_id != expected_bot_id or not self._audio_source_online(c, source_bot_id, db_now):
        raise ApiError(409, 'source_offline', 'audio source is offline')
      bot_row = c.execute('SELECT id, label FROM widget_bot_tokens WHERE id=?', (source_bot_id,)).fetchone()
      bot_id, bot_label = bot_row['id'], bot_row['label']
      asset_size = int(asset['size'])
      viewer_id, viewer_kind = viewer['id'], viewer['kind']

    turn_urls = self.settings.p2p_turn_url_list()
    relay_ips = self.settings.p2p_turn_relay_ip_set()
    secret_bytes = self.settings.p2p_turn_secret_bytes()
    if not turn_urls or not relay_ips or not secret_bytes:
      raise ApiError(409, 'relay_unavailable', 'self-hosted relay fallback is not configured')

    ttl = compute_turn_cred_ttl(asset_size, self.settings.p2p_turn_r_min_bps)
    fallback_token = secrets.token_urlsafe(24)
    audits = []
    err = None
    out = None
    mint_audit = None
    with self._audio_lock:
      now = self.now()
      self._expire_all_locked(now, audits)
      sess = self._audio_sessions.get(sid)
      if sess is None or sess['widget_message_id'] != mid or sess['viewer_id'] != viewer_id:
        err = ApiError(404, 'no_audio_session')
      elif sess.get('mode') != 'direct':
        err = ApiError(409, 'relay_not_eligible', 'only a direct session may request relay fallback')
      elif sess.get('fallback_consumed'):
        err = ApiError(409, 'relay_already_minted', 'relay fallback was already minted for this session')
      elif not sess.get('answer_delivered'):
        err = ApiError(409, 'relay_not_eligible', 'direct session did not complete signaling')
      elif not self._bot_supports_relay_locked(bot_id):
        err = ApiError(409, 'relay_unavailable', 'audio source does not support relay fallback')
      elif sess['status'] == 'answered' and (now - (sess.get('answered_at') or sess['created_at']) > AUDIO_RELAY_FALLBACK_WINDOW_SEC):
        err = ApiError(409, 'relay_window_expired', 'relay fallback window expired')
      elif sess['status'] == 'expired' and (
          self._audio_receipts.get(sid) is None
          or self._audio_receipts[sid].get('audited')
          or now - (sess.get('answered_at') or sess['created_at']) > AUDIO_RELAY_FALLBACK_WINDOW_SEC
      ):
        err = ApiError(409, 'relay_window_expired' if (self._audio_receipts.get(sid) is not None and not self._audio_receipts[sid].get('audited')) else 'relay_not_eligible', 'relay fallback window expired')
      elif sess['status'] == 'cancelled' and (
          sess.get('reason') not in AUDIO_RELAY_ELIGIBLE_REASONS
          or sess.get('failed_at') is None
          or now - sess['failed_at'] > AUDIO_RELAY_FALLBACK_WINDOW_SEC
      ):
        err = ApiError(409, 'relay_not_eligible', 'session is not eligible for relay fallback')
      elif sess['status'] not in ('answered', 'cancelled', 'expired'):
        err = ApiError(409, 'relay_not_eligible', 'session is not eligible for relay fallback')
      else:
        v_active = self._count_active_relays_locked(viewer_id=viewer_id)
        a_active = self._count_active_relays_locked(mid=mid, asset_id=aid)
        o_active = self._count_active_relays_locked()
        v_mints = self._audio_relay_viewer_mints.get(viewer_id, [])
        if v_active >= self.settings.p2p_turn_max_active_per_viewer:
          err = ApiError(429, 'audio_relay_viewer_busy', 'already running a relayed audio transfer', retry_after=10)
        elif a_active >= self.settings.p2p_turn_max_active_per_asset:
          err = ApiError(429, 'audio_relay_asset_busy', 'too many active relayed transfers for this asset', retry_after=10)
        elif o_active >= self.settings.p2p_turn_max_active_org:
          err = ApiError(429, 'audio_relay_busy', 'relay capacity reached', retry_after=10)
        elif len(v_mints) >= self.settings.p2p_turn_max_mints_per_viewer_per_hour:
          err = ApiError(429, 'audio_relay_viewer_rate', 'hourly relay fallback limit reached', retry_after=300)
        elif len(self._audio_relay_org_mints) >= self.settings.p2p_turn_max_fallbacks_org_per_day:
          err = ApiError(429, 'audio_relay_org_quota', 'daily relay fallback limit reached', retry_after=3600)
        else:
          sess['fallback_consumed'] = True
          prior_tid = sess['transfer_id']
          if sess['status'] in ('answered', 'expired'):
            sess['status'] = 'cancelled'
            sess['reason'] = reason
            sess['failed_at'] = now
            sess['offer_sdp'] = None
            sess['answer_sdp'] = None
            sess['viewer_dtls_fingerprint'] = None
            sess['expires_at'] = now + AUDIO_SESSION_TOMBSTONE_TTL_SEC
            self._audio_receipts.pop(sid, None)
            if not sess['audited']:
              sess['audited'] = True
              audits.append(self._session_audit_tuple(sess, 'failed', sess.get('bytes_transferred', 0)))
          username, credential, exp_unix, relay_id = mint_turn_rest_credentials(secret_bytes, ttl, now)
          grant_exp = now + AUDIO_RELAY_GRANT_TTL_SEC
          self._audio_relay_grants[fallback_token] = {
            'fallback_token': fallback_token,
            'prior_session_id': sid,
            'prior_transfer_id': prior_tid,
            'widget_message_id': mid,
            'asset_id': aid,
            'bot_id': bot_id,
            'bot_label': bot_label,
            'viewer_id': viewer_id,
            'viewer_kind': viewer_kind,
            'relay_id': relay_id,
            'cred_expires_at': exp_unix,
            'reason': reason,
            'expires_at': grant_exp,
          }
          self._audio_relay_ids[relay_id] = {
            'widget_message_id': mid,
            'asset_id': aid,
            'viewer_id': viewer_id,
            'prior_transfer_id': prior_tid,
            'expires_at': float(exp_unix),
          }
          v_mints = list(v_mints)
          v_mints.append(now)
          self._audio_relay_viewer_mints[viewer_id] = v_mints
          self._audio_relay_org_mints.append(now)
          self._audio_cv.notify_all()
          mint_audit = (mid, bot_id, bot_label, aid, viewer_id, prior_tid, reason, exp_unix, ttl)
          out = {
            'fallback_token': fallback_token,
            'mode': 'relay_fallback',
            'fallback_of': prior_tid,
            'expires_at': grant_exp,
            'cred_expires_at': exp_unix,
            'cred_ttl_sec': ttl,
            'ice_servers': [
              {'urls': [u], 'username': username, 'credential': credential}
              for u in turn_urls
            ],
            'allowed_relay_ips': [str(ip) for ip in relay_ips],
            'relay_port_min': self.settings.p2p_turn_relay_port_min,
            'relay_port_max': self.settings.p2p_turn_relay_port_max,
          }
    if audits or mint_audit is not None:
      with self.db.tx() as c:
        if audits:
          self._record_audio_audits_in_tx(c, audits, now)
        if mint_audit is not None:
          self._record_relay_mint_in_tx(c, *mint_audit, now)
    if err is not None:
      raise err
    return out

  def widget_audio_session_create(self, actor, mid, data, *, include_all=False):
    if not isinstance(data, dict) or data.keys() - {'asset_id', 'offer_sdp', 'mode', 'fallback_token'}:
      raise ApiError(422, 'bad_audio_session', 'invalid audio session payload')
    aid = _positive_id(data.get('asset_id'), 'bad_audio_id')
    mode = data.get('mode', 'direct')
    if not isinstance(mode, str) or mode not in AUDIO_SESSION_MODES:
      raise ApiError(422, 'bad_audio_session', 'mode must be direct or relay_fallback')
    fallback_token = data.get('fallback_token')
    if mode == 'direct':
      if fallback_token is not None:
        raise ApiError(422, 'bad_audio_session', 'fallback_token is not permitted in direct mode')
      offer_sdp, viewer_fp = validate_sdp_for_mode(
        data.get('offer_sdp'),
        mode='direct',
        allow_loopback_srflx=self._audio_allow_loopback_srflx(),
      )
    else:
      if not isinstance(fallback_token, str) or not fallback_token or len(fallback_token) > 128:
        raise ApiError(422, 'bad_audio_session', 'relay_fallback requires fallback_token')
      if not self.settings.p2p_turn_enabled():
        raise ApiError(409, 'relay_unavailable', 'self-hosted relay fallback is not configured')
      relay_ips = self.settings.p2p_turn_relay_ip_set()
      offer_sdp, viewer_fp = validate_sdp_for_mode(
        data.get('offer_sdp'),
        mode='relay_fallback',
        allow_loopback_srflx=self._audio_allow_loopback_srflx(),
        allowed_relay_ips=relay_ips,
        relay_port_min=self.settings.p2p_turn_relay_port_min,
        relay_port_max=self.settings.p2p_turn_relay_port_max,
      )
    db_now = self.now()
    with self.db.read() as c:
      viewer = self._check_audio_viewer_active(c, actor)
      w = self._widget(c, actor, mid, include_all=include_all)
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if w['ended']:
        raise ApiError(409, 'widget_ended')
      if viewer['kind'] == 'guest' and not w['allow_guest_audio']:
        raise ApiError(403, 'guest_audio_disabled', 'audio transfers are disabled for Guests on this widget')
      asset = c.execute(
        'SELECT * FROM widget_audio_assets WHERE id=? AND widget_message_id=? AND revoked_at IS NULL',
        (aid, mid),
      ).fetchone()
      if asset is None:
        raise ApiError(404, 'no_audio_asset')
      source_bot_id = asset['source_bot_token_id']
      if source_bot_id is None or not self._audio_source_online(c, source_bot_id, db_now):
        raise ApiError(409, 'source_offline', 'audio source is offline')
      bot_row = c.execute('SELECT id, label FROM widget_bot_tokens WHERE id=?', (source_bot_id,)).fetchone()
      bot_id, bot_label = bot_row['id'], bot_row['label']
      viewer_id, viewer_kind = viewer['id'], viewer['kind']

    sid = secrets.token_urlsafe(24)
    tid = secrets.token_urlsafe(12)
    audits = []
    err = None
    relay_proto = self._turn_relay_protocol() if mode == 'relay_fallback' else None
    with self._audio_lock:
      now = self.now()
      abs_exp = now + AUDIO_SESSION_ABSOLUTE_TTL_SEC
      expires_at = min(now + AUDIO_SESSION_IDLE_TTL_SEC, abs_exp)
      self._expire_all_locked(now, audits)
      grant = None
      if mode == 'relay_fallback':
        gr = self._audio_relay_grants.get(fallback_token)
        if (gr is None or gr['widget_message_id'] != mid or gr['asset_id'] != aid
            or gr['viewer_id'] != viewer_id or gr['bot_id'] != bot_id or now >= gr['expires_at']):
          err = ApiError(403, 'invalid_fallback_token', 'relay fallback token is invalid or expired')
        elif not self._bot_supports_relay_locked(bot_id):
          self._audio_relay_grants.pop(fallback_token, None)
          err = ApiError(409, 'relay_unavailable', 'audio source does not support relay fallback')
      if err is None:
        hist = [t for t in self._audio_viewer_hist.get(viewer_id, []) if now - t < 60.0]
        if len(hist) >= AUDIO_MAX_SESSIONS_PER_VIEWER_PER_MIN:
          self._audio_viewer_hist[viewer_id] = hist
          err = ApiError(429, 'audio_session_rate', 'too many audio transfer requests', retry_after=60)
        else:
          active_for_asset = sum(
            1 for s in self._audio_sessions.values()
            if s['widget_message_id'] == mid and s['asset_id'] == aid and s['status'] in ('pending', 'claimed', 'answered')
          )
          if active_for_asset >= AUDIO_MAX_SESSIONS_PER_ASSET:
            err = ApiError(429, 'audio_asset_busy', 'too many active transfers for this asset', retry_after=5)
          else:
            if mode == 'relay_fallback':
              # Consume single-use fallback_token ONLY after all 429 checks pass.
              grant = self._audio_relay_grants.pop(fallback_token, None)
            hist.append(now)
            self._audio_viewer_hist[viewer_id] = hist
            self._audio_sessions[sid] = {
              'session_id': sid,
              'transfer_id': tid,
              'widget_message_id': mid,
              'asset_id': aid,
              'bot_id': bot_id,
              'bot_label': bot_label,
              'viewer_id': viewer_id,
              'viewer_kind': viewer_kind,
              'mode': mode,
              'fallback_of': grant['prior_transfer_id'] if grant else None,
              'relay_protocol': relay_proto,
              'relay_id': grant['relay_id'] if grant else None,
              'cred_expires_at': grant['cred_expires_at'] if grant else None,
              'fallback_consumed': (mode != 'direct'),
              'status': 'pending',
              'offer_sdp': offer_sdp,
              'viewer_dtls_fingerprint': viewer_fp,
              'answer_sdp': None,
              'answer_delivered': False,
              'answered_at': None,
              'failed_at': None,
              'reason': None,
              'bytes_transferred': 0,
              'created_at': now,
              'last_activity_at': now,
              'absolute_expires_at': abs_exp,
              'expires_at': expires_at,
              'audited': False,
            }
            self._audio_cv.notify_all()
    if audits:
      self._flush_audio_audits(audits, now)
    if err is not None:
      raise err
    res = {'session_id': sid, 'transfer_id': tid, 'mode': mode, 'expires_at': expires_at}
    if grant:
      res['fallback_of'] = grant['prior_transfer_id']
    return res

  def widget_bot_audio_claim(self, bot, mid, wait=0, *, caps=None, fallback_of=None, limit=None):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='audio_source')
    wait = _parse_wait(wait)
    if fallback_of is not None:
      if not isinstance(fallback_of, str) or not _TID_RE.fullmatch(fallback_of):
        raise ApiError(422, 'bad_widget_fields', 'invalid fallback_of transfer identifier')
    if limit is not None:
      if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 16:
        raise ApiError(422, 'bad_widget_fields', 'limit must be an integer between 1 and 16')
    if wait == 0.0:
      self._charge_zero_wait_poll(bot['id'])
    parsed_caps = _parse_audio_caps(caps)
    with self._audio_lock:
      if bot['id'] in self._audio_polls:
        raise ApiError(409, 'claim_poll_in_flight', 'another audio claim long-poll is already open for this bot')
      if len(self._audio_polls) >= AUDIO_MAX_ORG_POLLS:
        raise ApiError(429, 'bot_poll_cap', 'maximum concurrent audio claim polls reached', retry_after=5)
      self._audio_polls.add(bot['id'])
      self._audio_bot_caps[bot['id']] = parsed_caps
    try:
      deadline = time.monotonic() + wait
      while True:
        db_now = self.now()
        dead = False
        newly_revoked = False
        reconnected = False
        with self.db.tx() as c:
          cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, db_now)
          if cur_bot is None:
            dead = True
          else:
            reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, db_now)
        if dead:
          if newly_revoked:
            self.events.notify()
            self._widget_bot_notify()
          raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
        if reconnected:
          self.events.notify()
        claimed = []
        audits = []
        ice = self._audio_ice_servers()
        relay_ips_str = [str(ip) for ip in self.settings.p2p_turn_relay_ip_set()] if self.settings.p2p_turn_enabled() else []
        done_claim = False
        with self._audio_lock:
          now = self.now()
          self._expire_all_locked(now, audits)
          candidates = [
            sess for sess in self._audio_sessions.values()
            if (sess['widget_message_id'] == mid and sess['bot_id'] == bot['id']
                and sess['status'] == 'pending' and now < self._session_deadline(sess))
          ]
          if fallback_of is not None:
            candidates = [
              sess for sess in candidates
              if sess.get('mode') == 'relay_fallback' and sess.get('fallback_of') == fallback_of
            ]
          else:
            # Prioritize relay_fallback sessions ahead of fresh direct sessions while preserving FIFO order.
            candidates.sort(key=lambda s: 0 if s.get('mode') == 'relay_fallback' else 1)
          if limit is not None:
            candidates = candidates[:limit]
          for sess in candidates:
            sess['status'] = 'claimed'
            sess['last_activity_at'] = now
            sess['expires_at'] = self._session_deadline(sess)
            entry = {
              'session_id': sess['session_id'],
              'transfer_id': sess['transfer_id'],
              'asset_id': sess['asset_id'],
              'mode': sess.get('mode') or 'direct',
              'offer_sdp': sess['offer_sdp'],
              'viewer_dtls_fingerprint': sess['viewer_dtls_fingerprint'],
              'ice_servers': ice,
              'expires_at': sess['expires_at'],
            }
            if sess.get('mode') == 'relay_fallback':
              entry['fallback_of'] = sess.get('fallback_of')
              entry['allowed_relay_ips'] = relay_ips_str
              entry['relay_port_min'] = self.settings.p2p_turn_relay_port_min
              entry['relay_port_max'] = self.settings.p2p_turn_relay_port_max
            claimed.append(entry)
          if claimed:
            self._audio_cv.notify_all()
            done_claim = True
          else:
            rem = deadline - time.monotonic()
            if rem <= 0 or self._audio_stopping:
              done_claim = True
            else:
              self._audio_cv.wait(timeout=min(rem, 1.0))
        if audits:
          self._flush_audio_audits(audits, now)
        if claimed:
          return {'sessions': claimed}
        if done_claim:
          return {'sessions': []}
    finally:
      with self._audio_lock:
        self._audio_polls.discard(bot['id'])

  def widget_bot_audio_signal_get(self, bot, mid, sid):
    """Non-PII, zero-SDP session status poll for the owning audio_source bot (e.g., unblock waitOpen on fallback/cancel)."""
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='audio_source')
    if not _SID_RE.fullmatch(sid or ''):
      raise ApiError(404, 'no_audio_session')
    audits = []
    out = None
    with self._audio_lock:
      now = self.now()
      self._expire_receipts_locked(now, audits)
      sess = self._audio_sessions.get(sid)
      if sess is not None:
        if sess['widget_message_id'] == mid and sess['bot_id'] == bot['id']:
          state = self._expire_session_locked(sid, sess, now, audits)
          if state != 'evicted':
            out = {
              'session_id': sid,
              'status': sess['status'],
              'superseded_by_fallback': bool(sess.get('mode') == 'direct' and sess.get('fallback_consumed')),
            }
            if sess.get('reason') is not None:
              out['reason'] = sess['reason']
      if out is None:
        rcpt = self._audio_receipts.get(sid)
        if rcpt is not None and rcpt['widget_message_id'] == mid and rcpt['bot_id'] == bot['id'] and rcpt['expires_at'] > now:
          out = {
            'session_id': sid,
            'status': rcpt['status'],
            'superseded_by_fallback': False,
          }
          if rcpt.get('reason') is not None:
            out['reason'] = rcpt['reason']
    if audits:
      self._flush_audio_audits(audits, now)
    if out is None:
      raise ApiError(404, 'no_audio_session')
    return out

  def _recheck_viewer_audio_access(self, actor, mid, aid, *, include_all=False):
    with self.db.read() as c:
      viewer = self._check_audio_viewer_active(c, actor)
      w = self._widget(c, actor, mid, include_all=include_all)
      if w['mode'] != 'live':
        raise ApiError(400, 'static_widget')
      if w['ended']:
        raise ApiError(409, 'widget_ended')
      if viewer['kind'] == 'guest' and not w['allow_guest_audio']:
        raise ApiError(403, 'guest_audio_disabled', 'audio transfers are disabled for Guests on this widget')
      if not c.execute(
          'SELECT 1 FROM widget_audio_assets WHERE id=? AND widget_message_id=? AND revoked_at IS NULL',
          (aid, mid),
      ).fetchone():
        raise ApiError(404, 'no_audio_asset')

  def _snapshot_viewer_signal(self, sess):
    out = {
      'session_id': sess['session_id'],
      'transfer_id': sess['transfer_id'],
      'asset_id': sess['asset_id'],
      'mode': sess.get('mode') or 'direct',
      'status': sess['status'],
      'expires_at': sess['expires_at'],
      'ice_servers': self._audio_ice_servers(),
    }
    if sess.get('fallback_of'):
      out['fallback_of'] = sess['fallback_of']
    if sess['status'] == 'answered' and sess['answer_sdp'] is not None:
      out['answer_sdp'] = sess['answer_sdp']
    if sess['reason'] is not None:
      out['reason'] = sess['reason']
    return out

  def widget_audio_signal_get(self, actor, mid, sid, wait=0, *, include_all=False):
    if not _SID_RE.fullmatch(sid or ''):
      raise ApiError(404, 'no_audio_session')
    wait = _parse_wait(wait)
    with self._audio_lock:
      sess = self._audio_sessions.get(sid)
      if sess is None or sess['widget_message_id'] != mid or sess['viewer_id'] != actor['id']:
        raise ApiError(404, 'no_audio_session')
      aid = sess['asset_id']
    self._recheck_viewer_audio_access(actor, mid, aid, include_all=include_all)
    deadline = time.monotonic() + wait
    while True:
      audits = []
      snap = None
      missing = False
      with self._audio_lock:
        now = self.now()
        self._expire_receipts_locked(now, audits)
        sess = self._audio_sessions.get(sid)
        if sess is None or sess['widget_message_id'] != mid or sess['viewer_id'] != actor['id']:
          missing = True
        else:
          state = self._expire_session_locked(sid, sess, now, audits)
          if state == 'evicted':
            missing = True
          elif sess['status'] not in ('pending', 'claimed'):
            if sess['status'] == 'answered' and sess['answer_sdp'] is not None:
              sess['answer_delivered'] = True
              if sess.get('answered_at') is None:
                sess['answered_at'] = now
            snap = self._snapshot_viewer_signal(sess)
          else:
            rem = deadline - time.monotonic()
            if rem <= 0 or self._audio_stopping:
              snap = self._snapshot_viewer_signal(sess)
            else:
              self._audio_cv.wait(timeout=min(rem, 1.0))
      if audits:
        self._flush_audio_audits(audits, now)
      if missing:
        raise ApiError(404, 'no_audio_session')
      if snap is not None:
        break
      # Re-check liveness after waking with zero db.lock held during the wait.
      self._recheck_viewer_audio_access(actor, mid, aid, include_all=include_all)
    self._recheck_viewer_audio_access(actor, mid, aid, include_all=include_all)
    return snap

  def widget_audio_signal_post(self, actor, mid, sid, data, *, include_all=False):
    if not _SID_RE.fullmatch(sid or ''):
      raise ApiError(404, 'no_audio_session')
    if not isinstance(data, dict) or data.keys() - {'type', 'outcome', 'bytes_transferred', 'reason', 'sdp'}:
      raise ApiError(422, 'bad_signal', 'invalid signal payload')
    sig_type = data.get('type')
    if sig_type in ('answer', 'reject'):
      raise ApiError(403, 'viewer_signal_forbidden', 'viewers may only post cancel or complete signals')
    if sig_type not in ('cancel', 'complete'):
      raise ApiError(422, 'bad_signal', 'type must be cancel or complete')
    nbytes = _normalize_bytes(data.get('bytes_transferred'))
    reason = _validate_signal_reason(data.get('reason'), AUDIO_VIEWER_SIGNAL_REASONS)
    outcome = data.get('outcome')
    if sig_type == 'complete':
      if outcome is not None and outcome not in AUDIO_VIEWER_COMPLETE_OUTCOMES:
        raise ApiError(422, 'bad_signal', 'invalid outcome for complete signal')
    else:
      if outcome is not None and outcome not in AUDIO_VIEWER_CANCEL_OUTCOMES:
        raise ApiError(422, 'bad_signal', 'invalid outcome for cancel signal')
    with self.db.read() as c:
      self._check_audio_viewer_active(c, actor)
      self._widget(c, actor, mid, include_all=include_all)
    audits = []
    missing = False
    out = None
    with self._audio_lock:
      now = self.now()
      self._expire_receipts_locked(now, audits)
      sess = self._audio_sessions.get(sid)
      if sess is not None:
        if sess['widget_message_id'] != mid or sess['viewer_id'] != actor['id']:
          missing = True
        elif self._expire_session_locked(sid, sess, now, audits) == 'evicted':
          sess = None
      if not missing:
        eff_outcome = outcome or ('cancelled' if sig_type == 'cancel' else 'verified')
        if sess is not None and sess['status'] in ('pending', 'claimed', 'answered'):
          sess['status'] = 'cancelled' if sig_type == 'cancel' else 'completed'
          eff_reason = reason or ('viewer_cancelled' if sig_type == 'cancel' else None)
          sess['reason'] = eff_reason
          sess['bytes_transferred'] = nbytes
          sess['offer_sdp'] = None
          sess['answer_sdp'] = None
          sess['viewer_dtls_fingerprint'] = None
          if sig_type == 'cancel':
            sess['failed_at'] = now
          keep_tomb = (
            AUDIO_RELAY_FALLBACK_WINDOW_SEC
            if (sig_type == 'cancel' and sess.get('mode') == 'direct'
                and sess.get('answer_delivered') and eff_reason in AUDIO_RELAY_ELIGIBLE_REASONS)
            else AUDIO_SESSION_TOMBSTONE_TTL_SEC
          )
          sess['expires_at'] = now + keep_tomb
          self._audio_receipts.pop(sid, None)
          if not sess['audited']:
            sess['audited'] = True
            audits.append(self._session_audit_tuple(sess, eff_outcome, nbytes))
          self._audio_cv.notify_all()
          out = {'ok': True, 'session_id': sid, 'status': sess['status']}
        else:
          rcpt = self._audio_receipts.get(sid)
          if (rcpt is not None and rcpt['widget_message_id'] == mid
              and rcpt['viewer_id'] == actor['id'] and rcpt['expires_at'] > now):
            if not rcpt['audited']:
              rcpt['status'] = 'cancelled' if sig_type == 'cancel' else 'completed'
              rcpt['reason'] = reason or ('viewer_cancelled' if sig_type == 'cancel' else None)
              rcpt['audited'] = True
              audits.append(self._session_audit_tuple(rcpt, eff_outcome, nbytes))
            out = {'ok': True, 'session_id': sid, 'status': rcpt['status']}
          elif sess is not None:
            out = {'ok': True, 'session_id': sid, 'status': sess['status']}
          else:
            missing = True
    if audits:
      self._flush_audio_audits(audits, now)
    if missing:
      raise ApiError(404, 'no_audio_session')
    return out

  def widget_bot_audio_signal_post(self, bot, mid, sid, data):
    bot = self._ensure_bot_live(bot['id'], expected_mid=mid, require_scope='audio_source')
    if not _SID_RE.fullmatch(sid or ''):
      raise ApiError(404, 'no_audio_session')
    if not isinstance(data, dict) or data.keys() - {'type', 'sdp', 'reason', 'outcome', 'bytes_transferred'}:
      raise ApiError(422, 'bad_signal', 'invalid signal payload')
    sig_type = data.get('type')
    if sig_type not in ('answer', 'reject', 'cancel', 'complete'):
      raise ApiError(422, 'bad_signal', 'type must be answer, reject, cancel, or complete')
    answer_sdp = None
    reason = None
    nbytes = 0
    outcome = data.get('outcome')
    if outcome is not None and outcome not in AUDIO_SIGNAL_OUTCOMES:
      raise ApiError(422, 'bad_signal', 'invalid outcome')
    if sig_type == 'answer':
      # Sender stays strictly direct (host/srflx only) in BOTH direct and relay_fallback modes.
      answer_sdp, _fp = validate_sdp_for_mode(
        data.get('sdp'),
        mode='direct',
        allow_loopback_srflx=self._audio_allow_loopback_srflx(),
      )
    elif sig_type == 'reject':
      reason = _validate_signal_reason(data.get('reason'), AUDIO_BOT_SIGNAL_REASONS) or 'source_rejected'
    else:
      nbytes = _normalize_bytes(data.get('bytes_transferred'))
      reason = _validate_signal_reason(data.get('reason'), AUDIO_BOT_SIGNAL_REASONS)
    db_now = self.now()
    dead = False
    newly_revoked = False
    reconnected = False
    with self.db.tx() as c:
      cur_bot, w, newly_revoked = self._check_bot_live_in_tx(c, bot['id'], mid, db_now)
      if cur_bot is None:
        dead = True
      else:
        reconnected = self._touch_bot_seen_in_tx(c, w, cur_bot, db_now)
    if newly_revoked:
      self.events.notify()
      self._widget_bot_notify()
    elif reconnected:
      self.events.notify()
    if dead:
      raise ApiError(401, 'invalid_bot_token', 'widget bot token is no longer active')
    audits = []
    err = None
    out = None
    with self._audio_lock:
      now = self.now()
      self._expire_receipts_locked(now, audits)
      sess = self._audio_sessions.get(sid)
      if sess is not None:
        if sess['widget_message_id'] != mid or sess['bot_id'] != bot['id']:
          err = ApiError(404, 'no_audio_session')
        elif self._expire_session_locked(sid, sess, now, audits) == 'evicted':
          sess = None
      if err is None:
        if sig_type == 'answer':
          if sess is None:
            err = ApiError(404, 'no_audio_session')
          elif sess['status'] == 'expired':
            err = ApiError(409, 'session_expired', 'audio signaling session has expired')
          elif sess['status'] not in ('pending', 'claimed'):
            err = ApiError(409, 'session_not_pending', 'audio session is no longer awaiting an answer')
          else:
            sess['status'] = 'answered'
            sess['answer_sdp'] = answer_sdp
            sess['offer_sdp'] = None
            sess['answered_at'] = now
            sess['last_activity_at'] = now
            sess['expires_at'] = self._session_deadline(sess)
            rcpt_exp = now + AUDIO_RECEIPT_TTL_SEC
            if sess.get('mode') == 'relay_fallback' and sess.get('cred_expires_at'):
              rcpt_exp = min(rcpt_exp, float(sess['cred_expires_at']) + 300.0)
            self._audio_receipts[sid] = {
              'session_id': sid,
              'widget_message_id': sess['widget_message_id'],
              'asset_id': sess['asset_id'],
              'bot_id': sess['bot_id'],
              'bot_label': sess['bot_label'],
              'viewer_id': sess['viewer_id'],
              'viewer_kind': sess['viewer_kind'],
              'mode': sess.get('mode') or 'direct',
              'fallback_of': sess.get('fallback_of'),
              'relay_protocol': sess.get('relay_protocol'),
              'reason': None,
              'status': 'answered',
              'audited': False,
              'expires_at': rcpt_exp,
            }
            self._audio_cv.notify_all()
            out = {'ok': True, 'session_id': sid, 'status': sess['status']}
        elif sess is not None and sess['status'] in ('pending', 'claimed', 'answered'):
          if sig_type == 'reject':
            sess['status'] = 'rejected'
            eff_outcome = outcome or 'rejected'
          elif sig_type == 'cancel':
            sess['status'] = 'cancelled'
            sess['failed_at'] = now
            eff_outcome = outcome or 'cancelled'
          else:
            sess['status'] = 'completed'
            eff_outcome = outcome or 'completed'
          sess['reason'] = reason
          sess['bytes_transferred'] = nbytes
          sess['offer_sdp'] = None
          sess['answer_sdp'] = None
          sess['viewer_dtls_fingerprint'] = None
          keep_tomb = (
            AUDIO_RELAY_FALLBACK_WINDOW_SEC
            if (sig_type == 'cancel' and sess.get('mode') == 'direct'
                and sess.get('answer_delivered') and reason in AUDIO_RELAY_ELIGIBLE_REASONS)
            else AUDIO_SESSION_TOMBSTONE_TTL_SEC
          )
          sess['expires_at'] = now + keep_tomb
          self._audio_receipts.pop(sid, None)
          if not sess['audited']:
            sess['audited'] = True
            audits.append(self._session_audit_tuple(sess, eff_outcome, nbytes))
          self._audio_cv.notify_all()
          out = {'ok': True, 'session_id': sid, 'status': sess['status']}
        elif sig_type in ('cancel', 'complete'):
          eff_outcome = outcome or ('cancelled' if sig_type == 'cancel' else 'completed')
          rcpt = self._audio_receipts.get(sid)
          if (rcpt is not None and rcpt['widget_message_id'] == mid
              and rcpt['bot_id'] == bot['id'] and rcpt['expires_at'] > now):
            if not rcpt['audited']:
              rcpt['status'] = 'cancelled' if sig_type == 'cancel' else 'completed'
              rcpt['reason'] = reason
              rcpt['audited'] = True
              audits.append(self._session_audit_tuple(rcpt, eff_outcome, nbytes))
            out = {'ok': True, 'session_id': sid, 'status': rcpt['status']}
          elif sess is not None:
            out = {'ok': True, 'session_id': sid, 'status': sess['status']}
          else:
            err = ApiError(404, 'no_audio_session')
        else:  # reject on terminal/evicted session
          if sess is None:
            err = ApiError(404, 'no_audio_session')
          else:
            out = {'ok': True, 'session_id': sid, 'status': sess['status']}
    if audits:
      self._flush_audio_audits(audits, now)
    if err is not None:
      raise err
    return out
