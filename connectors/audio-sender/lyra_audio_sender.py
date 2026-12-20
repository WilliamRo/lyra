#!/usr/bin/env python3
# =============================================================================
# lyra_audio_sender.py: Foreground-only portable WebRTC DataChannel audio
# source sender (Task #373 Stage 3). Pure Python 3.9+ stdlib + isolated
# ephemeral headless Chrome/Edge WebRTC worker over loopback-only CDP WS.
# Zero inbound HTTP file server, zero permanent daemon, zero CLI secrets.
# =============================================================================

import argparse
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
  sys.path.insert(0, str(HERE))

from mp4_validate import MAX_AUDIO_BYTES, validate_mp4  # noqa: E402

PROTOCOL = 'lyra-audio-v1'
PROTOCOL_VERSION = 1
DATA_MAGIC = b'LYA1'
DATA_HEADER_FMT = '>4sIII'
DATA_HEADER_SIZE = 16
CHUNK_SIZE = 16 * 1024 - DATA_HEADER_SIZE
ACK_INTERVAL = 512 * 1024
HIGH_WATER_BYTES = 1024 * 1024
LOW_WATER_BYTES = 256 * 1024
UNACKED_CAP_BYTES = 4 * 1024 * 1024
SETUP_TIMEOUT_SEC = 20.0
STALL_TIMEOUT_SEC = 30.0
WAIT_OPEN_SLICE_SEC = 1.0
FALLBACK_CLAIM_GRACE_SEC = 75.0
RELAY_PORT_MIN = 61000
RELAY_PORT_MAX = 61031
ALLOWED_PAIR_TYPES = frozenset(('host', 'srflx', 'prflx'))
ALLOWED_LOCAL_RELAY_MODE_TYPES = frozenset(('host', 'srflx'))
ALLOWED_MODES = frozenset(('direct', 'relay_fallback'))
RELAY_CAP_TOKEN = 'relay_fallback_v1'
RELAY_CAP_HEADER = 'X-Lyra-Audio-Caps'
MAX_ALLOWED_RELAY_IPS = 4
_CTRL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f-\x9f]+')

_FORBIDDEN_CLI_FLAGS = frozenset((
  '--token', '-t', '--bearer', '--secret', '--password', '--bot-token',
))


class SenderError(RuntimeError):
  """Raised on sender configuration, integrity, signaling, or protocol errors."""


class FileModifiedError(SenderError):
  """Raised if the pinned audio file changes or is replaced mid-transfer."""


class ViewerAbortError(SenderError):
  """Raised when the viewer sends a CANCEL or ERROR DataChannel control message."""


def _sanitize_log_text(raw, limit=120):
  clean = _CTRL_CHARS_RE.sub(' ', str(raw or '')).strip()
  return clean[:limit] if len(clean) > limit else clean


def _parse_control_json(raw):
  try:
    msg = json.loads(raw)
  except (TypeError, ValueError) as exc:
    raise SenderError('malformed control JSON from viewer') from exc
  if not isinstance(msg, dict):
    raise SenderError('invalid control message')
  return msg


# --- framing & backpressure --------------------------------------------------

def pack_data_frame(seq, offset, payload):
  if not isinstance(payload, (bytes, bytearray, memoryview)):
    raise ValueError('payload must be bytes-like')
  n = len(payload)
  if not 1 <= n <= CHUNK_SIZE:
    raise ValueError(f'chunk length must be 1..{CHUNK_SIZE}')
  if seq < 0 or offset < 0:
    raise ValueError('seq and offset must be nonnegative')
  return struct.pack(DATA_HEADER_FMT, DATA_MAGIC, seq, offset, n) + bytes(payload)


def unpack_data_frame(frame):
  if not isinstance(frame, (bytes, bytearray, memoryview)) or len(frame) < DATA_HEADER_SIZE + 1:
    raise ValueError('data frame too short')
  magic, seq, offset, length = struct.unpack_from(DATA_HEADER_FMT, frame, 0)
  if magic != DATA_MAGIC:
    raise ValueError('invalid LYA1 magic')
  if not 1 <= length <= CHUNK_SIZE or len(frame) != DATA_HEADER_SIZE + length:
    raise ValueError('invalid LYA1 payload length')
  return seq, offset, bytes(frame[DATA_HEADER_SIZE:])


class UnackedWindow:
  """Tracks in-flight DataChannel bytes against the 4 MiB unacked cap."""

  def __init__(self, cap=UNACKED_CAP_BYTES):
    self.cap = int(cap)
    self.sent = 0
    self.acked = 0
    self.acked_seq = -1

  def can_send(self, n):
    return (self.sent - self.acked) + n <= self.cap

  def mark_sent(self, n):
    self.sent += int(n)

  def apply_ack(self, ack_bytes, ack_seq=None):
    if type(ack_bytes) is not int:
      raise SenderError('invalid cumulative ACK offset')
    val = ack_bytes
    if val < self.acked or val > self.sent:
      raise SenderError('invalid cumulative ACK offset')
    if ack_seq is not None:
      if type(ack_seq) is not int or ack_seq < 0:
        raise SenderError('invalid cumulative ACK sequence')
      if self.acked_seq >= 0 and ack_seq < self.acked_seq:
        raise SenderError('regressive cumulative ACK sequence')
      if val > self.acked and ack_seq <= self.acked_seq:
        raise SenderError('cumulative ACK sequence did not advance')
      self.acked_seq = ack_seq
    self.acked = val


def _is_ipv4_mapped(ip):
  return isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None


def parse_allowed_relay_ips(raw_items, *, allow_loopback=False):
  """Parse and canonicalize locally pinned relay IPs (public unicast unless allow_loopback)."""
  if raw_items is None:
    return ()
  if isinstance(raw_items, str):
    tokens = [tok.strip() for tok in re.split(r'[\s,]+', raw_items) if tok.strip()]
  else:
    tokens = []
    for item in raw_items:
      if isinstance(item, str):
        tokens.extend(tok.strip() for tok in re.split(r'[\s,]+', item) if tok.strip())
      elif isinstance(item, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        tokens.append(str(item))
      else:
        raise SenderError('invalid relay IP entry')
  out = []
  seen = set()
  for tok in tokens:
    ip = _parse_ip_no_zone(tok)
    if ip is None or _is_ipv4_mapped(ip):
      raise SenderError('disallowed relay IP address')
    if not (is_public_unicast_ip(ip) or (allow_loopback and ip.is_loopback)):
      raise SenderError('relay IP must be a public unicast address')
    canon = str(ip)
    if canon not in seen:
      seen.add(canon)
      out.append(canon)
  if len(out) > MAX_ALLOWED_RELAY_IPS:
    raise SenderError(f'too many pinned relay IPs (max {MAX_ALLOWED_RELAY_IPS})')
  return tuple(out)


def validate_relay_offer_sdp(offer_sdp, *, allowed_relay_ips, port_min=RELAY_PORT_MIN, port_max=RELAY_PORT_MAX):
  """Validate viewer offer SDP for relay_fallback mode against pinned relay IPs, UDP transport, and local 61000-61031 pin."""
  if not allowed_relay_ips:
    return False, 'relay_not_configured'
  if not isinstance(offer_sdp, str) or not offer_sdp:
    return False, 'relay_ip_disallowed'
  try:
    req_min = int(port_min)
    req_max = int(port_max)
  except (TypeError, ValueError):
    return False, 'relay_ip_disallowed'
  if req_min < 1 or req_max > 65535 or req_min > req_max:
    return False, 'relay_ip_disallowed'
  # Locally pin to RELAY_PORT_MIN..RELAY_PORT_MAX (61000-61031) regardless of wider server range.
  pmin = max(RELAY_PORT_MIN, req_min)
  pmax = min(RELAY_PORT_MAX, req_max)
  if pmin > pmax:
    return False, 'relay_ip_disallowed'
  allowed_set = set(allowed_relay_ips)
  norm = offer_sdp.replace('\r\n', '\n')
  if '\r' in norm:
    return False, 'relay_ip_disallowed'
  cand_count = 0
  for ln in norm.split('\n'):
    if not ln.startswith('a=candidate:'):
      continue
    cand_count += 1
    val = ln[len('a=candidate:'):]
    if any(ch in val for ch in ('\t', '\v', '\f')):
      return False, 'relay_ip_disallowed'
    parts = val.split(' ')
    if len(parts) < 8 or any(not p for p in parts) or parts[6].lower() != 'typ':
      return False, 'relay_ip_disallowed'
    if parts[2].lower() != 'udp':
      return False, 'relay_ip_disallowed'
    if parts[7].lower() != 'relay':
      return False, 'relay_ip_disallowed'
    ip = _parse_ip_no_zone(parts[4])
    if ip is None or _is_ipv4_mapped(ip) or str(ip) not in allowed_set:
      return False, 'relay_ip_disallowed'
    try:
      port = int(parts[5])
    except ValueError:
      return False, 'relay_ip_disallowed'
    if not (pmin <= port <= pmax):
      return False, 'relay_ip_disallowed'
    ext = parts[8:]
    if len(ext) % 2 != 0:
      return False, 'relay_ip_disallowed'
    expected_raddr = '0.0.0.0' if ip.version == 4 else '::'
    got_raddr = None
    got_rport = None
    for i in range(0, len(ext), 2):
      k = ext[i].lower()
      if k == 'raddr':
        got_raddr = ext[i + 1]
      elif k == 'rport':
        got_rport = ext[i + 1]
    if got_raddr != expected_raddr or got_rport != '0':
      return False, 'relay_ip_disallowed'
  if cand_count < 1:
    return False, 'relay_ip_disallowed'
  return True, None


def validate_selected_pair(stats, *, mode='direct', allowed_relay_ips=None):
  """Verify getStats() selectedCandidatePairId matches direct or 1-leg relay_fallback policy."""
  if mode not in ALLOWED_MODES:
    raise SenderError('invalid session mode for candidate pair check')
  if not isinstance(stats, dict):
    raise SenderError('missing WebRTC stats for candidate pair check')
  local_type = stats.get('localType')
  remote_type = stats.get('remoteType')
  if mode == 'direct':
    if local_type == 'relay' or remote_type == 'relay':
      raise SenderError('relay candidate pair detected and rejected (no-TURN policy)')
    if local_type not in ALLOWED_PAIR_TYPES or remote_type not in ALLOWED_PAIR_TYPES:
      raise SenderError('unknown or unverified ICE candidate pair type')
    return local_type, remote_type
  # relay_fallback (viewer-only 1-leg relay): sender stays direct (host/srflx), remote MUST be pinned relay IP.
  if not allowed_relay_ips:
    raise SenderError('relay fallback candidate pair rejected: no pinned relay IPs')
  if local_type not in ALLOWED_LOCAL_RELAY_MODE_TYPES:
    raise SenderError('sender local candidate must be host or srflx in relay_fallback mode')
  if remote_type != 'relay':
    raise SenderError('remote candidate must be relay in relay_fallback mode')
  raw_rem = stats.get('remoteAddress')
  rem_ip = _parse_ip_no_zone(raw_rem) if isinstance(raw_rem, str) else None
  if rem_ip is None or _is_ipv4_mapped(rem_ip) or str(rem_ip) not in set(allowed_relay_ips):
    raise SenderError('remote relay IP does not match pinned relay IP set')
  return local_type, remote_type


def validate_ice_servers_no_turn(ice_servers):
  out = []
  for entry in (ice_servers or ()):
    if not isinstance(entry, dict) or set(entry.keys()) - {'urls'}:
      raise SenderError('disallowed ICE server credential field')
    urls = entry.get('urls', ())
    if isinstance(urls, str):
      urls = [urls]
    clean = []
    for u in urls:
      if not isinstance(u, str):
        raise SenderError('invalid ICE server URL')
      low = u.lower()
      if low.startswith(('turn:', 'turns:')) or 'username' in low or 'credential' in low or '@' in u:
        raise SenderError('TURN/credential ICE server forbidden')
      if not low.startswith(('stun:', 'stuns:')):
        raise SenderError('only stun:/stuns: ICE servers are permitted')
      clean.append(u)
    if clean:
      out.append({'urls': clean})
  return out


# Explicit RFC 6890 special-purpose + multicast blocks matching widget_audio.py and widget-p2p.js.
_UUID4_LOCAL_RE = re.compile(
  r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.local\Z',
  re.I | re.ASCII,
)
_IPV4_NON_PUBLIC_NETS = (
  ipaddress.IPv4Network('0.0.0.0/8'),
  ipaddress.IPv4Network((10 << 24, 8)),                 # RFC 1918 /8
  ipaddress.IPv4Network(((100 << 24) | (64 << 16), 10)),  # RFC 6598 CGNAT /10
  ipaddress.IPv4Network('127.0.0.0/8'),
  ipaddress.IPv4Network('169.254.0.0/16'),
  ipaddress.IPv4Network(((172 << 24) | (16 << 16), 12)),  # RFC 1918 /12
  ipaddress.IPv4Network('192.0.0.0/24'),
  ipaddress.IPv4Network('192.0.2.0/24'),
  ipaddress.IPv4Network(((192 << 24) | (168 << 16), 16)),  # RFC 1918 /16
  ipaddress.IPv4Network('198.18.0.0/15'),
  ipaddress.IPv4Network('198.51.100.0/24'),
  ipaddress.IPv4Network('203.0.113.0/24'),
  ipaddress.IPv4Network('224.0.0.0/4'),
  ipaddress.IPv4Network('240.0.0.0/4'),
)
_IPV6_GUA_NET = ipaddress.IPv6Network('2000::/3')
_IPV6_NON_PUBLIC_NETS = (
  ipaddress.IPv6Network('::/128'),
  ipaddress.IPv6Network('::1/128'),
  ipaddress.IPv6Network('::ffff:0:0/96'),
  ipaddress.IPv6Network('64:ff9b::/96'),
  ipaddress.IPv6Network('64:ff9b:1::/48'),
  ipaddress.IPv6Network('100::/64'),
  ipaddress.IPv6Network('2001::/23'),
  ipaddress.IPv6Network('2001:db8::/32'),
  ipaddress.IPv6Network('2002::/16'),
  ipaddress.IPv6Network('3fff::/20'),  # RFC 9637 documentation
  ipaddress.IPv6Network('5f00::/16'),  # RFC 9602 SRv6 SIDs
  ipaddress.IPv6Network('fc00::/7'),
  ipaddress.IPv6Network('fe80::/10'),
  ipaddress.IPv6Network('ff00::/8'),
)
_SDP_C_LINE_RE = re.compile(r'^c=IN (IP4|IP6) \S+\Z')


def _parse_ip_no_zone(addr):
  if not isinstance(addr, str) or not addr or '%' in addr or len(addr) > 64:
    return None
  try:
    return ipaddress.ip_address(addr)
  except ValueError:
    return None


def _is_ip_or_scoped(addr):
  if not isinstance(addr, str) or not addr:
    return False
  base = addr.split('%', 1)[0]
  try:
    ipaddress.ip_address(base)
    return True
  except ValueError:
    return False


def is_public_unicast_ip(addr):
  """Return True only for globally routable unicast IPv4/IPv6 addresses (RFC 6890/9637/9602)."""
  ip = addr if isinstance(addr, (ipaddress.IPv4Address, ipaddress.IPv6Address)) else _parse_ip_no_zone(addr)
  if ip is None:
    return False
  if isinstance(ip, ipaddress.IPv6Address):
    if ip.ipv4_mapped is not None or ip not in _IPV6_GUA_NET:
      return False
    return not any(ip in net for net in _IPV6_NON_PUBLIC_NETS)
  return not any(ip in net for net in _IPV4_NON_PUBLIC_NETS)


def sanitize_outgoing_sdp(sdp):
  """Scrub private/non-public host IPs, srflx raddr/rport, and c= before signaling.

  Never rewrites srflx addresses, invents candidates, or removes relay/unknown/malformed lines.
  """
  if not isinstance(sdp, str) or not sdp:
    return sdp
  norm = sdp.replace('\r\n', '\n')
  if '\r' in norm:
    return sdp
  had_trailing = norm.endswith('\n')
  lines = norm.split('\n')
  if had_trailing and lines and lines[-1] == '':
    lines.pop()
  out = []
  for ln in lines:
    cm = _SDP_C_LINE_RE.match(ln)
    if cm:
      out.append('c=IN IP4 0.0.0.0' if cm.group(1) == 'IP4' else 'c=IN IP6 ::')
      continue
    if ln.startswith('a=candidate:'):
      val = ln[len('a=candidate:'):]
      if any(ch in val for ch in ('\t', '\v', '\f')):
        out.append(ln)
        continue
      parts = val.split(' ')
      if len(parts) < 8 or any(not p for p in parts) or parts[6].lower() != 'typ':
        out.append(ln)
        continue
      addr = parts[4]
      ctype = parts[7].lower()
      if ctype == 'host':
        if _UUID4_LOCAL_RE.fullmatch(addr) or is_public_unicast_ip(addr):
          out.append(ln)
        elif _is_ip_or_scoped(addr):
          continue
        else:
          out.append(ln)
        continue
      if ctype == 'srflx':
        if (len(parts) - 8) % 2 == 0:
          unspec = '::' if ':' in addr else '0.0.0.0'
          for i in range(8, len(parts), 2):
            ek = parts[i].lower()
            if ek == 'raddr':
              parts[i + 1] = unspec
            elif ek == 'rport':
              parts[i + 1] = '0'
          out.append('a=candidate:' + ' '.join(parts))
        else:
          out.append(ln)
        continue
      out.append(ln)
      continue
    out.append(ln)
  return '\r\n'.join(out) + ('\r\n' if had_trailing else '')


# --- URL & token safety ------------------------------------------------------

def _is_loopback_host(host):
  if not host:
    return False
  low = host.strip('[]').lower()
  if low == 'localhost':
    return True
  try:
    ip = ipaddress.ip_address(low)
    return ip.is_loopback or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None and ip.ipv4_mapped.is_loopback)
  except ValueError:
    return False


def validate_server_url(raw_url):
  if not isinstance(raw_url, str) or not raw_url.strip():
    raise SenderError('server URL is required')
  url = raw_url.strip().rstrip('/')
  u = urlsplit(url)
  scheme = (u.scheme or '').lower()
  if scheme not in ('https', 'http') or not u.hostname:
    raise SenderError('server URL must be https://host[:port]')
  if u.username is not None or u.password is not None or u.query or u.fragment:
    raise SenderError('server URL must not contain credentials, query, or fragment')
  if scheme == 'http' and not _is_loopback_host(u.hostname):
    raise SenderError('non-loopback server URL must use https://')
  return url


def reject_cli_secrets(argv):
  for arg in argv:
    low = arg.lower()
    head = low.split('=', 1)[0]
    if head in _FORBIDDEN_CLI_FLAGS:
      raise SenderError(f'refusing credential-bearing CLI flag {head}; use --token-file, LYRA_WIDGET_BOT_TOKEN, or --token-stdin')
    if 'lywb_' in arg:
      raise SenderError('refusing raw lywb_ token in CLI arguments; use --token-file, LYRA_WIDGET_BOT_TOKEN, or --token-stdin')


def load_token(*, token_file=None, token_stdin=False, env=None):
  env = os.environ if env is None else env
  sources = int(bool(token_file)) + int(bool(token_stdin)) + int(bool(env.get('LYRA_WIDGET_BOT_TOKEN')))
  if token_file and token_stdin:
    raise SenderError('choose only one of --token-file or --token-stdin')
  if token_file:
    p = Path(token_file)
    fd = os.open(str(p), os.O_RDONLY | getattr(os, 'O_BINARY', 0))
    try:
      st = os.fstat(fd)
      if not stat.S_ISREG(st.st_mode):
        raise SenderError('token file must be a regular file')
      if os.name != 'nt' and (st.st_mode & 0o077) != 0:
        raise SenderError('token file must have mode 0600 (not group/world accessible)')
      raw = os.read(fd, 512).decode('utf-8').strip()
    finally:
      os.close(fd)
  elif token_stdin:
    raw = sys.stdin.read(512).strip()
  else:
    raw = (env.get('LYRA_WIDGET_BOT_TOKEN') or '').strip()
  if not raw:
    raise SenderError('missing widget bot token (provide --token-file, LYRA_WIDGET_BOT_TOKEN, or --token-stdin)')
  if not raw.startswith('lywb_') or len(raw) < 40 or any(ch.isspace() for ch in raw):
    raise SenderError('invalid widget bot token format')
  _ = sources
  return raw


# --- pinned single-FD file guard ---------------------------------------------

def _stat_sig(st):
  return (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev)


def _open_pinned_readonly_fd(path):
  if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    import msvcrt

    generic_read = 0x80000000
    file_share_read = 0x00000001
    open_existing = 3
    file_attribute_normal = 0x00000080
    invalid_handle = ctypes.c_void_p(-1).value
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.argtypes = [
      wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateFileW(
      str(path), generic_read, file_share_read, None, open_existing, file_attribute_normal, None,
    )
    if handle is None or handle == invalid_handle:
      raise ctypes.WinError(ctypes.get_last_error())
    try:
      return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
      kernel32.CloseHandle(handle)
      raise
  return os.open(str(path), os.O_RDONLY | getattr(os, 'O_BINARY', 0))


class FileGuard:
  """Pins one opened audio file FD, validates MP4 structure, and detects mid-transfer mutations."""

  def __init__(self, path, *, chunk_size=CHUNK_SIZE):
    self.path = Path(path)
    self.chunk_size = int(chunk_size)
    if self.chunk_size <= 0:
      raise SenderError('chunk_size must be positive')
    self._fd = _open_pinned_readonly_fd(self.path)
    try:
      st = os.fstat(self._fd)
      if not stat.S_ISREG(st.st_mode):
        raise SenderError('target audio path must be a regular file')
      self.st_sig = _stat_sig(st)
      chunk_hashes = []
      with os.fdopen(os.dup(self._fd), 'rb') as fh:
        self.meta = validate_mp4(fh, max_bytes=MAX_AUDIO_BYTES)
        fh.seek(0)
        h = hashlib.sha256()
        total = 0
        while True:
          buf = fh.read(self.chunk_size)
          if not buf:
            break
          chunk_hashes.append(hashlib.sha256(buf).digest())
          h.update(buf)
          total += len(buf)
      if total != st.st_size:
        raise FileModifiedError('audio file size changed during initial hash')
      self._chunk_hashes = chunk_hashes
      self.sha256 = h.hexdigest()
      self.size = total
      self._check_unchanged()
    except BaseException:
      self.close()
      raise

  def _check_unchanged(self):
    st_fd = os.fstat(self._fd)
    if _stat_sig(st_fd) != self.st_sig:
      raise FileModifiedError('audio file was modified during transfer')
    try:
      st_path = os.stat(self.path)
    except OSError as exc:
      raise FileModifiedError('audio file was removed or became inaccessible during transfer') from exc
    if _stat_sig(st_path) != self.st_sig:
      raise FileModifiedError('audio file was replaced or modified during transfer')

  def _read_at(self, offset, want):
    out = bytearray()
    while len(out) < want:
      if hasattr(os, 'pread'):
        part = os.pread(self._fd, want - len(out), offset + len(out))
      else:
        part = self._seek_read(offset + len(out), want - len(out))
      if not part:
        break
      out.extend(part)
    return bytes(out)

  def _seek_read(self, offset, want):
    out = bytearray()
    while len(out) < want:
      os.lseek(self._fd, offset + len(out), os.SEEK_SET)
      part = os.read(self._fd, want - len(out))
      if not part:
        break
      out.extend(part)
    return bytes(out)

  def iter_chunks(self, chunk_size=None):
    csize = self.chunk_size if chunk_size is None else int(chunk_size)
    if csize <= 0:
      raise SenderError('chunk_size must be positive')
    h = hashlib.sha256()
    offset = 0
    while offset < self.size:
      self._check_unchanged()
      want = min(csize, self.size - offset)
      if csize == self.chunk_size and offset % self.chunk_size == 0:
        chunk = self._read_at(offset, want)
        if len(chunk) != want:
          raise FileModifiedError('audio file truncated during transfer')
        self._check_unchanged()
        if hashlib.sha256(chunk).digest() != self._chunk_hashes[offset // self.chunk_size]:
          raise FileModifiedError('audio chunk SHA-256 mismatch during transfer')
      else:
        first_blk = offset // self.chunk_size
        last_blk = (offset + want - 1) // self.chunk_size
        parts = []
        for blk in range(first_blk, last_blk + 1):
          blk_off = blk * self.chunk_size
          blk_want = min(self.chunk_size, self.size - blk_off)
          blk_data = self._read_at(blk_off, blk_want)
          if len(blk_data) != blk_want:
            raise FileModifiedError('audio file truncated during transfer')
          self._check_unchanged()
          if hashlib.sha256(blk_data).digest() != self._chunk_hashes[blk]:
            raise FileModifiedError('audio chunk SHA-256 mismatch during transfer')
          s0 = max(offset, blk_off) - blk_off
          s1 = min(offset + want, blk_off + blk_want) - blk_off
          parts.append(blk_data[s0:s1])
        chunk = b''.join(parts)
      h.update(chunk)
      yield offset, chunk
      offset += len(chunk)
    self._check_unchanged()
    if h.hexdigest() != self.sha256:
      raise FileModifiedError('audio file SHA-256 changed during transfer')

  def close(self):
    fd, self._fd = self._fd, None
    if fd is not None:
      try:
        os.close(fd)
      except OSError:
        pass


# --- minimal loopback-only CDP WebSocket client ------------------------------

CHROME_CANDIDATES = (
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
  shutil.which('google-chrome') or '',
  shutil.which('chromium') or '',
  shutil.which('chromium-browser') or '',
  shutil.which('microsoft-edge') or '',
)


def find_browser(explicit=None):
  cands = [explicit] if explicit else []
  cands.append(os.environ.get('LYRA_CHROME'))
  cands.extend(CHROME_CANDIDATES)
  if os.name == 'nt':
    for root in (os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)'), os.environ.get('LocalAppData')):
      if root:
        cands.append(os.path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe'))
        cands.append(os.path.join(root, 'Microsoft', 'Edge', 'Application', 'msedge.exe'))
  for c in cands:
    if c and os.path.isfile(c) and os.access(c, os.X_OK):
      return c
  raise SenderError('Chrome, Chromium, or Edge executable not found; pass --chrome')


class _LoopbackWS:
  """Minimal RFC 6455 client restricted strictly to 127.0.0.1."""

  def __init__(self, port, path, timeout=15.0):
    self._write_lock = threading.Lock()
    self._sock = socket.create_connection(('127.0.0.1', int(port)), timeout=timeout)
    self._sock.settimeout(timeout)
    self._stream = self._sock.makefile('rb', buffering=0)
    try:
      key = base64.b64encode(os.urandom(16))
      req = (
        f'GET {path} HTTP/1.1\r\n'
        f'Host: 127.0.0.1:{int(port)}\r\n'
        'Upgrade: websocket\r\n'
        'Connection: Upgrade\r\n'
        f'Sec-WebSocket-Key: {key.decode("ascii")}\r\n'
        'Sec-WebSocket-Version: 13\r\n\r\n'
      ).encode('ascii')
      self._sock.sendall(req)
      status = self._stream.readline(4096).strip().split()
      headers = {}
      while True:
        line = self._stream.readline(4096)
        if not line:
          raise SenderError('CDP WebSocket handshake closed')
        if line in (b'\r\n', b'\n'):
          break
        name, _, val = line.partition(b':')
        headers[name.lower()] = val.strip()
      accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
      if status[:2] != [b'HTTP/1.1', b'101'] or headers.get(b'sec-websocket-accept') != accept:
        raise SenderError('CDP WebSocket upgrade failed')
      self._sock.settimeout(None)
    except BaseException:
      self.close()
      raise

  def _send_frame(self, opcode, data):
    size = len(data)
    if size < 126:
      hdr = bytes((0x80 | opcode, 0x80 | size))
    elif size <= 0xFFFF:
      hdr = struct.pack('!BBH', 0x80 | opcode, 0x80 | 126, size)
    else:
      hdr = struct.pack('!BBQ', 0x80 | opcode, 0x80 | 127, size)
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    with self._write_lock:
      self._sock.sendall(hdr + mask + masked)

  def send_text(self, text):
    self._send_frame(0x1, text.encode('utf-8'))

  def _read(self, n):
    out = bytearray()
    while len(out) < n:
      chunk = self._stream.read(n - len(out))
      if not chunk:
        raise EOFError('CDP WebSocket closed')
      out.extend(chunk)
    return bytes(out)

  def messages(self):
    frags = None
    while True:
      b1, b2 = self._read(2)
      final, opcode = bool(b1 & 0x80), b1 & 0x0F
      size = b2 & 0x7F
      if size == 126:
        size = struct.unpack('!H', self._read(2))[0]
      elif size == 127:
        size = struct.unpack('!Q', self._read(8))[0]
      data = self._read(size)
      if opcode == 0x8:
        return
      if opcode == 0x9:
        self._send_frame(0xA, data)
      elif opcode == 0xA:
        continue
      elif opcode in (0x1, 0x2) and frags is None:
        if final:
          yield data
        else:
          frags = bytearray(data)
      elif opcode == 0x0 and frags is not None:
        frags.extend(data)
        if final:
          yield bytes(frags)
          frags = None

  def close(self):
    try:
      self._sock.shutdown(socket.SHUT_RDWR)
    except OSError:
      pass
    try:
      self._stream.close()
    except OSError:
      pass
    try:
      self._sock.close()
    except OSError:
      pass


_POSIX_BROWSER_ENV_ALLOW = frozenset((
  'PATH', 'HOME', 'TMPDIR', 'TMP', 'TEMP', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE',
  'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'DISPLAY', 'WAYLAND_DISPLAY',
  'DBUS_SESSION_BUS_ADDRESS', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'TZ',
))
_WIN_BROWSER_ENV_ALLOW = frozenset((
  'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'PATH', 'TEMP', 'TMP', 'LOCALAPPDATA', 'APPDATA',
  'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'COMMONPROGRAMFILES',
  'SYSTEMDRIVE', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'OS',
))


def _remove_profile_dir(path, *, timeout=5.0):
  if not path or not os.path.exists(path):
    return

  def _onerror(func, p, exc_info):
    if isinstance(exc_info[1], PermissionError):
      os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
      func(p)
      return
    raise exc_info[1]

  deadline = time.monotonic() + timeout
  last_err = None
  while True:
    try:
      shutil.rmtree(path, onerror=_onerror)
    except OSError as exc:
      last_err = exc
    if not os.path.exists(path):
      return
    if time.monotonic() >= deadline:
      raise SenderError(f'failed to remove ephemeral browser profile: {last_err}')
    time.sleep(0.1)


class CDPSession:
  """Isolated ephemeral headless Chrome/Edge process bound strictly to loopback CDP WS."""

  @staticmethod
  def build_browser_args(binary, profile):
    return [
      binary,
      '--headless=new',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-gpu',
      '--disable-extensions',
      '--disable-background-networking',
      '--disable-sync',
      '--mute-audio',
      '--remote-debugging-port=0',
      '--remote-debugging-address=127.0.0.1',
      f'--user-data-dir={profile}',
      'about:blank',
    ]

  @staticmethod
  def build_browser_env(env=None, *, is_windows=None):
    src = os.environ if env is None else env
    win = (os.name == 'nt') if is_windows is None else bool(is_windows)
    allow = _WIN_BROWSER_ENV_ALLOW if win else _POSIX_BROWSER_ENV_ALLOW
    out = {}
    for k, v in src.items():
      ku = k.upper()
      if ku.startswith('LYRA_'):
        continue
      if (ku if win else k) in allow:
        out[k] = v
    return out

  def __init__(self, browser_path=None):
    self.binary = find_browser(browser_path)
    self.proc = None
    self._ws = None
    self._id = 0
    self._lock = threading.Lock()
    self._pending = {}
    self._session_id = None
    self.profile = tempfile.mkdtemp(prefix='lyra-audio-cdp-')
    try:
      if os.name != 'nt':
        os.chmod(self.profile, 0o700)
      args = self.build_browser_args(self.binary, self.profile)
      popen_kwargs = dict(
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=self.build_browser_env(),
      )
      if os.name == 'nt':
        popen_kwargs['creationflags'] = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
      else:
        popen_kwargs['start_new_session'] = True
      self.proc = subprocess.Popen(args, **popen_kwargs)
      port, ws_path = self._wait_port_file(15.0)
      self._ws = _LoopbackWS(port, ws_path, timeout=15.0)
      self._reader = threading.Thread(target=self._read_loop, daemon=True)
      self._reader.start()
      targets = self.send('Target.getTargets')['targetInfos']
      page = next((t for t in targets if t.get('type') == 'page'), None)
      if page is None:
        tid = self.send('Target.createTarget', {'url': 'about:blank'})['targetId']
      else:
        tid = page['targetId']
      self._session_id = self.send('Target.attachToTarget', {'targetId': tid, 'flatten': True})['sessionId']
      self.send('Runtime.enable', session=True)
    except BaseException:
      self.close()
      raise

  def _wait_port_file(self, timeout):
    deadline = time.monotonic() + timeout
    port_file = Path(self.profile) / 'DevToolsActivePort'
    while time.monotonic() < deadline:
      if self.proc.poll() is not None:
        raise SenderError(f'Browser exited early (exit {self.proc.returncode})')
      try:
        lines = port_file.read_text(encoding='ascii').splitlines()
        if len(lines) >= 2:
          port = int(lines[0])
          ws_path = lines[1].strip()
          if 0 < port < 65536 and ws_path.startswith('/devtools/browser/'):
            return port, ws_path
      except (OSError, ValueError):
        pass
      time.sleep(0.05)
    raise SenderError('Browser did not publish DevToolsActivePort within 15 s')

  def _read_loop(self):
    try:
      for raw in self._ws.messages():
        msg = json.loads(raw.decode('utf-8'))
        mid = msg.get('id')
        if mid is not None:
          with self._lock:
            slot = self._pending.get(mid)
          if slot:
            slot['msg'] = msg
            slot['ev'].set()
    except Exception:  # noqa: BLE001
      with self._lock:
        for slot in self._pending.values():
          slot['msg'] = {'error': {'message': 'CDP connection closed'}}
          slot['ev'].set()

  def send(self, method, params=None, *, session=False, timeout=25.0):
    with self._lock:
      self._id += 1
      cid = self._id
      slot = {'ev': threading.Event(), 'msg': None}
      self._pending[cid] = slot
    req = {'id': cid, 'method': method}
    if params is not None:
      req['params'] = params
    if session and self._session_id:
      req['sessionId'] = self._session_id
    self._ws.send_text(json.dumps(req))
    if not slot['ev'].wait(timeout=timeout):
      with self._lock:
        self._pending.pop(cid, None)
      raise SenderError(f'CDP command timed out: {method}')
    with self._lock:
      self._pending.pop(cid, None)
    msg = slot['msg']
    if 'error' in msg:
      raise SenderError(f"CDP error in {method}: {msg['error'].get('message', 'unknown')}")
    return msg.get('result', {})

  def eval_js(self, expr, *, timeout=25.0):
    res = self.send(
      'Runtime.evaluate',
      {'expression': expr, 'awaitPromise': True, 'returnByValue': True},
      session=True,
      timeout=timeout,
    )
    if 'exceptionDetails' in res:
      exc = res['exceptionDetails']
      desc = (exc.get('exception') or {}).get('description') or exc.get('text') or 'JS error'
      raise SenderError(f'WebRTC worker JS error: {desc}')
    return res.get('result', {}).get('value')

  def __enter__(self):
    return self

  def __exit__(self, _exc_type, _exc, _tb):
    self.close()
    return False

  def close(self):
    sent_browser_close = False
    if self._ws is not None:
      try:
        self.send('Browser.close', timeout=2.0)
        sent_browser_close = True
      except Exception:  # noqa: BLE001
        pass
      self._ws.close()
      self._ws = None
    proc, self.proc = self.proc, None
    if proc is not None:
      if sent_browser_close and proc.poll() is None:
        try:
          proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
          pass
      if os.name == 'nt':
        if proc.poll() is None:
          try:
            subprocess.run(
              ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              timeout=5, check=False,
            )
          except Exception:  # noqa: BLE001
            pass
          if proc.poll() is None:
            try:
              proc.kill()
            except OSError:
              pass
        try:
          proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
          pass
      else:
        if proc.poll() is None:
          try:
            os.killpg(proc.pid, signal.SIGTERM)
          except OSError:
            try:
              proc.terminate()
            except OSError:
              pass
          try:
            proc.wait(timeout=3.0)
          except subprocess.TimeoutExpired:
            pass
        try:
          os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
          pass
        try:
          proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
          pass
    if self.profile is not None:
      _remove_profile_dir(self.profile, timeout=5.0)
      self.profile = None


_SENDER_BOOTSTRAP_JS = r"""
(() => {
  if (window.__lyraSender) return 'ok';
  const HIGH_WATER = 1048576;
  const LOW_WATER = 262144;
  const PROTOCOL = 'lyra-audio-v1';
  const ALLOWED_PAIR = new Set(['host', 'srflx', 'prflx']);
  const ALLOWED_LOCAL_RELAY = new Set(['host', 'srflx']);
  const IPV4_RE = /^(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])$/;

  function canonicalIp(addr) {
    if (typeof addr !== 'string' || !addr) return null;
    const trimmed = addr.trim();
    if (!trimmed || trimmed.length > 64 || trimmed.includes('%')) return null;
    if (IPV4_RE.test(trimmed)) {
      return trimmed.split('.').map((p) => String(Number(p))).join('.');
    }
    if (!trimmed.includes(':')) return null;
    const halves = trimmed.split('::');
    if (halves.length > 2) return null;
    const parseSide = (side, allowV4Tail) => {
      if (!side) return [];
      const toks = side.split(':');
      const out = [];
      for (let i = 0; i < toks.length; i++) {
        const t = toks[i];
        if (!t) return null;
        if (t.includes('.')) {
          if (!allowV4Tail || i !== toks.length - 1 || !IPV4_RE.test(t)) return null;
          const o = t.split('.').map(Number);
          out.push((o[0] << 8) | o[1], (o[2] << 8) | o[3]);
        } else {
          if (!/^[0-9a-fA-F]{1,4}$/.test(t)) return null;
          out.push(parseInt(t, 16));
        }
      }
      return out;
    };
    const left = parseSide(halves[0], halves.length === 1);
    const right = halves.length === 2 ? parseSide(halves[1], true) : [];
    if (!left || !right) return null;
    let h;
    if (halves.length === 1) {
      if (left.length !== 8) return null;
      h = left;
    } else {
      const zeros = 8 - (left.length + right.length);
      if (zeros < 1) return null;
      h = left.concat(new Array(zeros).fill(0), right);
    }
    if (h[0] === 0 && h[1] === 0 && h[2] === 0 && h[3] === 0 && h[4] === 0 && h[5] === 0xffff) {
      return null; // Reject IPv4-mapped IPv6 addresses.
    }
    let bestStart = -1, bestLen = 0, curStart = -1, curLen = 0;
    for (let i = 0; i < 8; i++) {
      if (h[i] === 0) {
        if (curStart < 0) { curStart = i; curLen = 1; } else curLen++;
        if (curLen > bestLen) { bestStart = curStart; bestLen = curLen; }
      } else { curStart = -1; curLen = 0; }
    }
    if (bestLen < 2) bestStart = -1;
    const parts = [];
    for (let j = 0; j < 8; j++) {
      if (j === bestStart) {
        parts.push('');
        if (j === 0) parts.push('');
        j += bestLen - 1;
        if (j === 7) parts.push('');
      } else {
        parts.push(h[j].toString(16));
      }
    }
    return parts.join(':');
  }

  function isPairAllowed(info, mode, allowedRelaySet) {
    if (!info) return false;
    if (mode === 'relay_fallback') {
      return (
        ALLOWED_LOCAL_RELAY.has(info.localType) &&
        info.remoteType === 'relay' &&
        !!info.remoteAddress &&
        !!allowedRelaySet &&
        allowedRelaySet.has(info.remoteAddress)
      );
    }
    return ALLOWED_PAIR.has(info.localType) && ALLOWED_PAIR.has(info.remoteType);
  }

  function extractFp(sdp) {
    const m = /^a=fingerprint:sha-256\s+([0-9a-fA-F:]+)\s*$/m.exec(sdp || '');
    return m ? ('sha-256 ' + m[1].toLowerCase()) : null;
  }

  function hasRelayCandidate(sdp) {
    return /^a=candidate:.*\btyp\s+relay\b/im.test(sdp || '');
  }

  function waitIceComplete(pc, timeoutMs) {
    if (pc.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      const t = setTimeout(finish, timeoutMs);
      function cleanup() {
        clearTimeout(t);
        pc.removeEventListener('icegatheringstatechange', onState);
        pc.removeEventListener('icecandidate', onCand);
      }
      function finish() {
        if (done) return;
        done = true;
        cleanup();
        resolve();
      }
      function onState() {
        if (pc.iceGatheringState === 'complete') finish();
      }
      function onCand(ev) {
        if (!ev || !ev.candidate) finish();
      }
      pc.addEventListener('icegatheringstatechange', onState);
      pc.addEventListener('icecandidate', onCand);
    });
  }

  function b64ToBytes(b64) {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function selectedPair(pc, mode, allowedRelaySet) {
    const stats = await pc.getStats();
    const transports = [];
    const selectedPairs = [];
    const nominatedPairs = [];
    stats.forEach((s) => {
      if (!s) return;
      if (s.type === 'transport' && s.selectedCandidatePairId) transports.push(s);
      else if (s.type === 'candidate-pair') {
        if (s.selected === true) selectedPairs.push(s);
        if (s.nominated === true && s.state === 'succeeded') nominatedPairs.push(s);
      }
    });
    const inspectPair = (pair) => {
      if (!pair) return { missing: true };
      const loc = stats.get(pair.localCandidateId);
      const rem = stats.get(pair.remoteCandidateId);
      if (!loc || !rem) return { missing: true };
      const info = {
        localType: loc.candidateType || null,
        remoteType: rem.candidateType || null,
      };
      const locAddr = canonicalIp(loc.address || loc.ip || '');
      const remAddr = canonicalIp(rem.address || rem.ip || '');
      if (locAddr) info.localAddress = locAddr;
      if (remAddr) info.remoteAddress = remAddr;
      return {
        missing: false,
        allowed: isPairAllowed(info, mode || 'direct', allowedRelaySet),
        info,
      };
    };
    const evalTier = (pairs, pickBest) => {
      let missing = false;
      let firstOk = null;
      let bestBytes = -1;
      let bestTs = -1;
      for (const p of pairs) {
        const res = inspectPair(p);
        if (res.missing) { missing = true; continue; }
        if (!res.allowed) return res.info;
        if (pickBest) {
          const bytes = (Number(p.bytesReceived) || 0) + (Number(p.bytesSent) || 0);
          const ts = Number(p.lastPacketReceivedTimestamp) || 0;
          if (!firstOk || bytes > bestBytes || (bytes === bestBytes && ts > bestTs)) {
            firstOk = res.info;
            bestBytes = bytes;
            bestTs = ts;
          }
        } else if (!firstOk) {
          firstOk = res.info;
        }
      }
      return missing ? null : firstOk;
    };
    if (transports.length) return evalTier(transports.map((t) => stats.get(t.selectedCandidatePairId)), false);
    if (selectedPairs.length) return evalTier(selectedPairs, false);
    if (nominatedPairs.length) return evalTier(nominatedPairs, true);
    return null;
  }

  const sessions = new Map();

  window.__lyraSender = {
    async acceptOffer(sid, offerSdp, expectedFp, iceServers, mode, allowedRelayIps) {
      const sessMode = mode === 'relay_fallback' ? 'relay_fallback' : 'direct';
      let allowedRelaySet = null;
      if (sessMode === 'relay_fallback') {
        allowedRelaySet = new Set();
        for (const rawIp of (allowedRelayIps || [])) {
          const c = canonicalIp(rawIp);
          if (c) allowedRelaySet.add(c);
        }
        if (allowedRelaySet.size === 0) {
          throw new Error('relay fallback requires pinned relay IPs');
        }
      }
      const offerFp = extractFp(offerSdp);
      if (!offerFp || offerFp !== String(expectedFp || '').toLowerCase()) {
        throw new Error('offer DTLS fingerprint mismatch');
      }
      const pc = new RTCPeerConnection({ iceServers: iceServers || [] });
      const st = {
        pc, dc: null, msgs: [], dcOpen: false, closed: false, pairError: null,
        iceConnected: false, mode: sessMode, allowedRelaySet,
        pairHooked: false, pairVerified: false, pairGen: 0, verifiedGen: -1,
        lastPair: null, pairCheckPromise: null, openWaiters: [], bpWaiters: [],
      };
      sessions.set(sid, st);

      const failSession = (reason) => {
        if (!st.pairError) st.pairError = reason;
        st.pairVerified = false;
        st.closed = true;
        const err = new Error(st.pairError);
        try { if (st.dc) st.dc.close(); } catch (_) {}
        try { pc.close(); } catch (_) {}
        while (st.openWaiters.length) st.openWaiters.shift().reject(err);
        while (st.bpWaiters.length) st.bpWaiters.shift().reject(err);
      };

      const startPairCheck = (retries = 1, delayMs = 50) => {
        const gen = ++st.pairGen;
        st.pairVerified = false;
        const p = (async () => {
          for (let i = 0; i < Math.max(1, retries); i++) {
            if (st.closed || st.pairError) return null;
            let pair = null;
            try {
              pair = await selectedPair(pc, st.mode, st.allowedRelaySet);
            } catch (_) {
              pair = null;
            }
            if (st.closed || st.pairError) return null;
            if (pair !== null) {
              if (!isPairAllowed(pair, st.mode, st.allowedRelaySet)) {
                failSession(st.mode === 'relay_fallback'
                  ? 'disallowed relay candidate pair detected'
                  : 'disallowed or relay candidate pair detected');
                return null;
              }
              if (gen === st.pairGen) {
                st.lastPair = pair;
                st.verifiedGen = gen;
                st.pairVerified = true;
                return pair;
              }
              return null;
            }
            if (i + 1 < retries && delayMs > 0) {
              await new Promise((r) => setTimeout(r, delayMs));
            }
          }
          return null;
        })();
        st.pairCheckPromise = p;
        return p;
      };

      const ensurePairVerified = async (timeoutMs = 5000, forceRefresh = false) => {
        if (forceRefresh) startPairCheck(1, 0);
        const deadline = Date.now() + Math.max(1, timeoutMs);
        while (Date.now() < deadline) {
          if (st.pairError) throw new Error(st.pairError);
          if (st.closed || !st.dc || st.dc.readyState !== 'open') throw new Error('datachannel not open');
          if (st.pairVerified && st.verifiedGen === st.pairGen && st.lastPair) return st.lastPair;
          if (st.pairCheckPromise) {
            const p = st.pairCheckPromise;
            await p;
            if (st.pairCheckPromise === p) st.pairCheckPromise = null;
            if (st.pairError) throw new Error(st.pairError);
            if (st.pairVerified && st.verifiedGen === st.pairGen && st.lastPair) return st.lastPair;
            if (Date.now() < deadline) {
              await new Promise((r) => setTimeout(r, Math.min(50, Math.max(1, deadline - Date.now()))));
              if (!st.pairCheckPromise && !st.pairVerified && !st.closed && !st.pairError) {
                startPairCheck(1, 0);
              }
            }
          } else {
            const p = startPairCheck(1, 0);
            await p;
            if (st.pairCheckPromise === p) st.pairCheckPromise = null;
            if (st.pairError) throw new Error(st.pairError);
            if (st.pairVerified && st.verifiedGen === st.pairGen && st.lastPair) return st.lastPair;
            if (Date.now() < deadline) {
              await new Promise((r) => setTimeout(r, Math.min(50, Math.max(1, deadline - Date.now()))));
            }
          }
        }
        failSession('unverified or missing ICE selected candidate pair');
        throw new Error(st.pairError);
      };

      st.ensurePairVerified = ensurePairVerified;
      st.startPairCheck = startPairCheck;

      const hookPairChange = () => {
        if (st.pairHooked) return;
        const ice = pc.sctp && pc.sctp.transport && pc.sctp.transport.iceTransport;
        if (ice && typeof ice.addEventListener === 'function') {
          st.pairHooked = true;
          ice.addEventListener('selectedcandidatepairchange', () => {
            if (!st.closed && !st.pairError) startPairCheck(10, 50);
          });
        }
      };

      pc.addEventListener('iceconnectionstatechange', () => {
        hookPairChange();
        if (pc.iceConnectionState === 'connected' || pc.iceConnectionState === 'completed') {
          st.iceConnected = true;
        }
        if (pc.iceConnectionState === 'failed') {
          if (!st.closed && !st.dcOpen) {
            st.pairVerified = false;
            st.closed = true;
            const dtlsState = pc.sctp && pc.sctp.transport && pc.sctp.transport.state;
            const reason = (st.iceConnected || dtlsState === 'failed') ? 'dtls handshake failed' : 'ice connection failed';
            const err = new Error(st.pairError || reason);
            while (st.openWaiters.length) st.openWaiters.shift().reject(err);
            while (st.bpWaiters.length) st.bpWaiters.shift().reject(err);
          }
          return;
        }
        if (!st.closed && !st.pairError && pc.iceConnectionState !== 'closed') {
          startPairCheck(10, 50);
        }
      });
      pc.addEventListener('connectionstatechange', () => {
        hookPairChange();
        if (pc.connectionState === 'failed' || pc.connectionState === 'closed') {
          st.pairVerified = false;
          st.closed = true;
          const dtlsState = pc.sctp && pc.sctp.transport && pc.sctp.transport.state;
          let fallbackMsg = 'datachannel closed';
          if (pc.connectionState === 'failed') {
            if (st.iceConnected || dtlsState === 'failed') fallbackMsg = 'dtls handshake failed';
            else if (pc.iceConnectionState === 'failed') fallbackMsg = 'ice connection failed';
          }
          const err = new Error(st.pairError || fallbackMsg);
          while (st.openWaiters.length) st.openWaiters.shift().reject(err);
          while (st.bpWaiters.length) st.bpWaiters.shift().reject(err);
          return;
        }
        if (!st.closed && !st.pairError) startPairCheck(10, 50);
      });
      pc.ondatachannel = (ev) => {
        const dc = ev.channel;
        if (st.dc !== null) {
          try { dc.close(); } catch (_) {}
          failSession('duplicate datachannel rejected');
          return;
        }
        if (dc.label !== PROTOCOL || dc.ordered !== true || dc.maxRetransmits != null || dc.maxPacketLifeTime != null) {
          try { dc.close(); } catch (_) {}
          failSession('datachannel must be single reliable ordered lyra-audio-v1');
          return;
        }
        dc.binaryType = 'arraybuffer';
        dc.bufferedAmountLowThreshold = LOW_WATER;
        st.dc = dc;
        hookPairChange();
        dc.onmessage = (m) => {
          if (typeof m.data === 'string') st.msgs.push(m.data);
        };
        const markOpen = () => {
          st.dcOpen = true;
          hookPairChange();
          startPairCheck(10, 50);
          while (st.openWaiters.length) st.openWaiters.shift().resolve(true);
        };
        dc.onopen = markOpen;
        dc.onclose = () => {
          st.closed = true;
          st.pairVerified = false;
          const err = new Error(st.pairError || 'datachannel closed');
          while (st.openWaiters.length) st.openWaiters.shift().reject(err);
          while (st.bpWaiters.length) st.bpWaiters.shift().reject(err);
        };
        dc.onerror = () => {
          st.closed = true;
          st.pairVerified = false;
          const err = new Error(st.pairError || 'datachannel error');
          while (st.openWaiters.length) st.openWaiters.shift().reject(err);
          while (st.bpWaiters.length) st.bpWaiters.shift().reject(err);
        };
        if (dc.readyState === 'open') markOpen();
      };

      await pc.setRemoteDescription({ type: 'offer', sdp: offerSdp });
      const answer = await pc.createAnswer();
      await pc.setLocalDescription(answer);
      await waitIceComplete(pc, 8000);
      const localSdp = pc.localDescription.sdp;
      if (hasRelayCandidate(localSdp)) {
        try { pc.close(); } catch (_) {}
        sessions.delete(sid);
        throw new Error('local answer contained forbidden relay candidate');
      }
      return localSdp;
    },

    async waitOpen(sid, timeoutMs) {
      const st = sessions.get(sid);
      if (!st) throw new Error('unknown session');
      if (st.pairError) throw new Error(st.pairError);
      if (st.dcOpen) return true;
      if (st.closed) throw new Error('datachannel closed');
      return new Promise((resolve, reject) => {
        const entry = {
          resolve: (v) => { clearTimeout(t); resolve(v); },
          reject: (e) => { clearTimeout(t); reject(e); },
        };
        const t = setTimeout(() => {
          const idx = st.openWaiters.indexOf(entry);
          if (idx >= 0) st.openWaiters.splice(idx, 1);
          reject(new Error('datachannel open timeout'));
        }, timeoutMs);
        st.openWaiters.push(entry);
      });
    },

    pollMessages(sid) {
      const st = sessions.get(sid);
      if (!st) return { closed: true, msgs: [], pairError: 'missing session' };
      const msgs = st.msgs.splice(0, st.msgs.length);
      return {
        closed: st.closed, msgs, pairError: st.pairError,
        pairVerified: st.pairVerified, buffered: st.dc ? st.dc.bufferedAmount : 0,
      };
    },

    sendControl(sid, obj) {
      const st = sessions.get(sid);
      if (!st || !st.dc || st.dc.readyState !== 'open') throw new Error('datachannel not open');
      st.dc.send(JSON.stringify(obj));
    },

    async sendBinary(sid, b64, timeoutMs) {
      const st = sessions.get(sid);
      if (!st || !st.dc || st.dc.readyState !== 'open') throw new Error('datachannel not open');
      const gateMs = Math.min(timeoutMs || 5000, 5000);
      await st.ensurePairVerified(gateMs, false);
      const dc = st.dc;
      let waitedBackpressure = false;
      if (dc.bufferedAmount >= HIGH_WATER) {
        waitedBackpressure = true;
        await new Promise((resolve, reject) => {
          const entry = {
            resolve: () => { cleanup(); resolve(); },
            reject: (e) => { cleanup(); reject(e); },
          };
          const cleanup = () => {
            clearTimeout(t);
            dc.removeEventListener('bufferedamountlow', entry.resolve);
            const idx = st.bpWaiters.indexOf(entry);
            if (idx >= 0) st.bpWaiters.splice(idx, 1);
          };
          const t = setTimeout(() => { cleanup(); reject(new Error('backpressure stall timeout')); }, timeoutMs);
          st.bpWaiters.push(entry);
          dc.addEventListener('bufferedamountlow', entry.resolve);
        });
      }
      await st.ensurePairVerified(gateMs, waitedBackpressure);
      if (st.pairError || st.closed || !st.pairVerified || st.verifiedGen !== st.pairGen || dc.readyState !== 'open') {
        throw new Error(st.pairError || 'unverified ICE pair');
      }
      dc.send(b64ToBytes(b64));
      return dc.bufferedAmount;
    },

    async verifyPair(sid, timeoutMs) {
      const st = sessions.get(sid);
      if (!st) throw new Error('unknown session');
      return st.ensurePairVerified(timeoutMs || 5000, true);
    },

    async getPair(sid) {
      const st = sessions.get(sid);
      if (!st) return null;
      return selectedPair(st.pc, st.mode, st.allowedRelaySet);
    },

    close(sid) {
      const st = sessions.get(sid);
      if (!st) return;
      st.closed = true;
      st.pairVerified = false;
      const err = new Error(st.pairError || 'session closed');
      while (st.openWaiters.length) st.openWaiters.shift().reject(err);
      while (st.bpWaiters.length) st.bpWaiters.shift().reject(err);
      try { if (st.dc) st.dc.close(); } catch (_) {}
      try { st.pc.close(); } catch (_) {}
      sessions.delete(sid);
    },
  };
  return 'ok';
})();
"""


# --- Stage 1 HTTP client -----------------------------------------------------

class LyraAudioClient:
  def __init__(self, server_url, token):
    self.base = validate_server_url(server_url)
    self._token = token

  def call(self, method, path, body=None, timeout=35.0, extra_headers=None):
    url = self.base + path
    data = None if body is None else json.dumps(body).encode('utf-8')
    headers = {'Authorization': f'Bearer {self._token}'}
    if extra_headers:
      headers.update(extra_headers)
    if data is not None:
      headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
      with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return resp.status, json.loads(raw.decode('utf-8')) if raw else {}
    except urllib.error.HTTPError as exc:
      raw = exc.read()
      try:
        payload = json.loads(raw.decode('utf-8')) if raw else {}
      except ValueError:
        payload = {'error': f'http_{exc.code}'}
      return exc.code, payload


def _classify_bot_cancel_reason(exc):
  # Viewer-supplied abort text must NEVER be misclassified as ice_failed / dtls_failed.
  if isinstance(exc, ViewerAbortError):
    return 'cancelled', 'viewer_cancelled'
  msg = str(exc or '').lower()
  if 'stopped' in msg:
    return 'cancelled', 'viewer_cancelled'
  if 'dtls handshake failed' in msg or 'fingerprint' in msg:
    return 'failed', 'dtls_failed'
  if 'ice connection failed' in msg:
    return 'failed', 'ice_failed'
  if 'datachannel open timeout' in msg or 'superseded by fallback' in msg:
    return 'timeout', 'ice_timeout'
  if 'stall timeout' in msg:
    return 'timeout', 'stall_timeout'
  if 'setup timeout' in msg:
    return 'timeout', 'setup_timeout'
  if 'relay' in msg and ('pair' in msg or 'candidate' in msg):
    return 'failed', 'relay_or_unknown_pair'
  if 'pair' in msg:
    return 'failed', 'pair_non_direct'
  if 'protocol' in msg or 'ack' in msg or 'control' in msg or 'malformed' in msg:
    return 'failed', 'protocol_error'
  return 'failed', 'transfer_aborted'


# --- sender orchestrator -----------------------------------------------------

class LyraAudioSender:
  def __init__(self, *, server_url, widget_id, file_path, token, title=None, browser_path=None,
               revoke_on_exit=False, allow_relay_ips=None, allow_loopback_relay=False):
    self.widget_id = int(widget_id)
    if self.widget_id <= 0:
      raise SenderError('widget ID must be positive')
    self.client = LyraAudioClient(server_url, token)
    if allow_loopback_relay and not _is_loopback_host(urlsplit(self.client.base).hostname):
      raise SenderError('loopback relay IPs are only permitted against loopback servers')
    self.allow_loopback_relay = bool(allow_loopback_relay)
    self.allow_relay_ips = parse_allowed_relay_ips(allow_relay_ips, allow_loopback=self.allow_loopback_relay)
    self.fallback_claim_grace_sec = FALLBACK_CLAIM_GRACE_SEC
    self.file_guard = FileGuard(file_path)
    self.title = title or self.file_guard.path.name
    self.revoke_on_exit = bool(revoke_on_exit)
    self.browser_path = browser_path
    self.cdp = None
    self.asset = None
    self.asset_id = None
    self._stop = threading.Event()

  def stop(self):
    self._stop.set()

  def register_asset(self):
    spec = {
      'sha256': self.file_guard.sha256,
      'size': self.file_guard.size,
      'mime': self.file_guard.meta['mime'],
      'codec': self.file_guard.meta['codec'],
      'duration_ms': self.file_guard.meta['duration_ms'],
      'title': self.title[:120],
    }
    st, res = self.client.call('POST', f'/api/v1/messages/{self.widget_id}/widget/audio/assets', spec)
    if st not in (200, 201):
      raise SenderError(f'asset registration failed ({st}): {res.get("error", "error")}')
    self.asset = res['asset']
    self.asset_id = int(self.asset['id'])
    return self.asset

  def _ensure_cdp(self):
    if self.cdp is None:
      self.cdp = CDPSession(self.browser_path)
      self.cdp.eval_js(_SENDER_BOOTSTRAP_JS)
    return self.cdp

  def _signal(self, sid, payload):
    self.client.call('POST', f'/api/v1/messages/{self.widget_id}/widget/audio/sessions/{sid}/signal', payload)

  def _handle_control(self, msg, window, tid, *, chunk_count=None):
    if not isinstance(msg, dict):
      raise SenderError('invalid control message')
    if type(msg.get('v')) is not int or msg.get('v') != PROTOCOL_VERSION:
      raise SenderError('unsupported protocol version')
    if msg.get('transfer_id') != tid:
      raise SenderError('transfer_id mismatch')
    mtype = msg.get('type')
    if mtype == 'ACK':
      ack_bytes = msg.get('ack_bytes')
      ack_seq = msg.get('ack_seq')
      if type(ack_bytes) is not int or type(ack_seq) is not int or ack_seq < 0:
        raise SenderError('invalid ACK fields')
      if chunk_count is not None and ack_seq >= chunk_count:
        raise SenderError('invalid ACK fields')
      window.apply_ack(ack_bytes, ack_seq=ack_seq)
    elif mtype in ('CANCEL', 'ERROR'):
      safe_reason = _sanitize_log_text(msg.get('reason') or mtype, limit=80) or mtype
      raise ViewerAbortError(f'receiver aborted transfer: {safe_reason}')
    return mtype

  def serve_session(self, sess):
    sid = sess['session_id']
    tid = sess['transfer_id']
    asset_id = int(sess['asset_id'])
    if asset_id != self.asset_id:
      self._signal(sid, {'type': 'reject', 'reason': 'unknown_asset'})
      return {'outcome': 'rejected', 'reason': 'unknown_asset', 'bytes': 0}

    mode = sess.get('mode') or 'direct'
    if mode not in ALLOWED_MODES:
      self._signal(sid, {'type': 'reject', 'reason': 'source_rejected'})
      return {'outcome': 'rejected', 'reason': 'source_rejected', 'bytes': 0}

    # Sender stays strictly direct (host/srflx) and NEVER accepts TURN credentials in any mode.
    ice_servers = validate_ice_servers_no_turn(sess.get('ice_servers'))
    effective_relay_ips = ()
    if mode == 'relay_fallback':
      if not self.allow_relay_ips:
        self._signal(sid, {'type': 'reject', 'reason': 'relay_not_configured'})
        return {'outcome': 'rejected', 'reason': 'relay_not_configured', 'bytes': 0}
      try:
        server_relay_ips = parse_allowed_relay_ips(
          sess.get('allowed_relay_ips'), allow_loopback=self.allow_loopback_relay,
        )
      except SenderError:
        server_relay_ips = ()
      effective_relay_ips = tuple(ip for ip in server_relay_ips if ip in self.allow_relay_ips)
      if not effective_relay_ips:
        self._signal(sid, {'type': 'reject', 'reason': 'relay_ip_disallowed'})
        return {'outcome': 'rejected', 'reason': 'relay_ip_disallowed', 'bytes': 0}
      port_min = sess.get('relay_port_min', 61000)
      port_max = sess.get('relay_port_max', 61031)
      ok_offer, offer_reason = validate_relay_offer_sdp(
        sess.get('offer_sdp'),
        allowed_relay_ips=effective_relay_ips,
        port_min=port_min,
        port_max=port_max,
      )
      if not ok_offer:
        rej = offer_reason or 'relay_ip_disallowed'
        self._signal(sid, {'type': 'reject', 'reason': rej})
        return {'outcome': 'rejected', 'reason': rej, 'bytes': 0}

    chunk_count = (self.file_guard.size + CHUNK_SIZE - 1) // CHUNK_SIZE
    cdp = self._ensure_cdp()
    server_already_closed = False
    try:
      answer_sdp = cdp.eval_js(
        f'window.__lyraSender.acceptOffer({json.dumps(sid)}, {json.dumps(sess["offer_sdp"])}, '
        f'{json.dumps(sess["viewer_dtls_fingerprint"])}, {json.dumps(ice_servers)}, '
        f'{json.dumps(mode)}, {json.dumps(list(effective_relay_ips))})',
        timeout=SETUP_TIMEOUT_SEC + 5.0,
      )
      answer_sdp = sanitize_outgoing_sdp(answer_sdp)
      st, res = self.client.call(
        'POST', f'/api/v1/messages/{self.widget_id}/widget/audio/sessions/{sid}/signal',
        {'type': 'answer', 'sdp': answer_sdp},
      )
      if st != 200:
        raise SenderError(f'failed to post answer ({st}): {res.get("error", "error")}')

      # Setup handshake: wait DC open in short slices so a server-side cancel / fallback unblocks promptly.
      open_deadline = time.monotonic() + SETUP_TIMEOUT_SEC
      while True:
        if self._stop.is_set():
          raise SenderError('sender stopped')
        rem_open = open_deadline - time.monotonic()
        if rem_open <= 0:
          raise SenderError('datachannel open timeout')
        slice_sec = min(WAIT_OPEN_SLICE_SEC, rem_open)
        try:
          cdp.eval_js(
            f'window.__lyraSender.waitOpen({json.dumps(sid)}, {max(50, int(slice_sec * 1000))})',
            timeout=slice_sec + 5.0,
          )
          break
        except SenderError as open_exc:
          if 'datachannel open timeout' not in str(open_exc).lower():
            raise
          if time.monotonic() >= open_deadline:
            raise
          # Check whether viewer cancelled or superseded this direct session with relay fallback.
          try:
            st_sig, sig_info = self.client.call(
              'GET', f'/api/v1/messages/{self.widget_id}/widget/audio/sessions/{sid}/signal?wait=0',
              timeout=5.0,
            )
          except Exception:  # noqa: BLE001
            st_sig, sig_info = 0, {}
          if st_sig == 404:
            server_already_closed = True
            raise SenderError('direct session expired on server') from None
          if st_sig == 200 and isinstance(sig_info, dict):
            if mode == 'direct' and sig_info.get('superseded_by_fallback'):
              server_already_closed = True
              raise SenderError('direct session superseded by fallback') from None
            if sig_info.get('status') in ('cancelled', 'rejected', 'expired'):
              server_already_closed = True
              raise SenderError('direct session cancelled on server') from None
      setup_deadline = time.monotonic() + SETUP_TIMEOUT_SEC
      got_ready = False
      got_accept = False
      window = UnackedWindow(UNACKED_CAP_BYTES)
      while time.monotonic() < setup_deadline and not got_accept:
        if self._stop.is_set():
          raise SenderError('sender stopped')
        polled = cdp.eval_js(f'window.__lyraSender.pollMessages({json.dumps(sid)})')
        if polled.get('pairError'):
          raise SenderError(polled['pairError'])
        if polled.get('closed'):
          raise SenderError('datachannel closed during setup')
        for raw in polled.get('msgs', []):
          msg = _parse_control_json(raw)
          mtype = self._handle_control(msg, window, tid, chunk_count=chunk_count)
          if mtype == 'READY':
            if got_ready:
              raise SenderError('unexpected duplicate READY')
            if type(msg.get('asset_id')) is not int or msg.get('asset_id') != self.asset_id:
              raise SenderError('asset_id mismatch on READY')
            got_ready = True
            manifest = {
              'type': 'MANIFEST',
              'v': PROTOCOL_VERSION,
              'transfer_id': tid,
              'asset_id': self.asset_id,
              'sha256': self.file_guard.sha256,
              'size': self.file_guard.size,
              'mime': self.file_guard.meta['mime'],
              'codec': self.file_guard.meta['codec'],
              'chunk_size': CHUNK_SIZE,
              'chunk_count': chunk_count,
            }
            cdp.eval_js(f'window.__lyraSender.sendControl({json.dumps(sid)}, {json.dumps(manifest)})')
          elif mtype == 'ACCEPT':
            if not got_ready:
              raise SenderError('unexpected ACCEPT before READY')
            if got_accept:
              raise SenderError('unexpected duplicate ACCEPT')
            if type(msg.get('asset_id')) is not int or msg.get('asset_id') != self.asset_id:
              raise SenderError('asset_id mismatch on ACCEPT')
            got_accept = True
          else:
            raise SenderError(f'unexpected control message during setup: {mtype}')
        if not got_accept:
          time.sleep(0.02)
      if not got_accept:
        raise SenderError('setup timeout waiting for READY/ACCEPT')

      # Enforce selected candidate pair BEFORE streaming a single audio byte.
      pair = cdp.eval_js(f'window.__lyraSender.verifyPair({json.dumps(sid)}, 5000)')
      validate_selected_pair(pair, mode=mode, allowed_relay_ips=effective_relay_ips)

      # Drain any control/close/pairError arriving during verifyPair before sending frame 0.
      if self._stop.is_set():
        raise SenderError('sender stopped')
      polled = cdp.eval_js(f'window.__lyraSender.pollMessages({json.dumps(sid)})')
      if polled.get('pairError'):
        raise SenderError(polled['pairError'])
      for raw in polled.get('msgs', []):
        msg = _parse_control_json(raw)
        mtype = self._handle_control(msg, window, tid, chunk_count=chunk_count)
        raise SenderError(f'unexpected control message before transfer: {mtype}')
      if polled.get('closed'):
        raise SenderError('datachannel closed before transfer')

      seq = 0
      last_progress = time.monotonic()
      last_pair_check = time.monotonic()
      for offset, chunk in self.file_guard.iter_chunks(CHUNK_SIZE):
        frame = pack_data_frame(seq, offset, chunk)
        seq += 1
        while not window.can_send(len(chunk)):
          if self._stop.is_set():
            raise SenderError('sender stopped')
          polled = cdp.eval_js(f'window.__lyraSender.pollMessages({json.dumps(sid)})')
          if polled.get('pairError'):
            raise SenderError(polled['pairError'])
          if polled.get('closed'):
            raise SenderError('datachannel closed during transfer')
          progressed = False
          for raw in polled.get('msgs', []):
            before = window.acked
            self._handle_control(_parse_control_json(raw), window, tid, chunk_count=chunk_count)
            if window.acked > before:
              progressed = True
          if progressed:
            last_progress = time.monotonic()
          elif time.monotonic() - last_progress > STALL_TIMEOUT_SEC:
            raise SenderError('transfer stall timeout waiting for ACK')
          time.sleep(0.01)

        b64 = base64.b64encode(frame).decode('ascii')
        cdp.eval_js(
          f'window.__lyraSender.sendBinary({json.dumps(sid)}, {json.dumps(b64)}, {int(STALL_TIMEOUT_SEC * 1000)})',
          timeout=STALL_TIMEOUT_SEC + 5.0,
        )
        window.mark_sent(len(chunk))
        last_progress = time.monotonic()

        # Drain ACKs and periodically re-check selectedCandidatePairId.
        polled = cdp.eval_js(f'window.__lyraSender.pollMessages({json.dumps(sid)})')
        if polled.get('pairError'):
          raise SenderError(polled['pairError'])
        for raw in polled.get('msgs', []):
          self._handle_control(_parse_control_json(raw), window, tid, chunk_count=chunk_count)
        if time.monotonic() - last_pair_check >= 1.0:
          validate_selected_pair(
            cdp.eval_js(f'window.__lyraSender.verifyPair({json.dumps(sid)}, 5000)'),
            mode=mode, allowed_relay_ips=effective_relay_ips,
          )
          last_pair_check = time.monotonic()

      # Final pair check + END -> wait VERIFIED.
      validate_selected_pair(
        cdp.eval_js(f'window.__lyraSender.verifyPair({json.dumps(sid)}, 5000)'),
        mode=mode, allowed_relay_ips=effective_relay_ips,
      )
      end_msg = {
        'type': 'END',
        'v': PROTOCOL_VERSION,
        'transfer_id': tid,
        'sha256': self.file_guard.sha256,
        'size': self.file_guard.size,
        'chunk_count': chunk_count,
      }
      cdp.eval_js(f'window.__lyraSender.sendControl({json.dumps(sid)}, {json.dumps(end_msg)})')

      verified = False
      verify_deadline = time.monotonic() + STALL_TIMEOUT_SEC
      while time.monotonic() < verify_deadline and not verified:
        polled = cdp.eval_js(f'window.__lyraSender.pollMessages({json.dumps(sid)})')
        if polled.get('pairError'):
          raise SenderError(polled['pairError'])
        for raw in polled.get('msgs', []):
          msg = _parse_control_json(raw)
          mtype = self._handle_control(msg, window, tid, chunk_count=chunk_count)
          if mtype == 'VERIFIED':
            if (
              type(msg.get('asset_id')) is not int or msg.get('asset_id') != self.asset_id
              or type(msg.get('size')) is not int or msg.get('size') != self.file_guard.size
              or msg.get('sha256') != self.file_guard.sha256
            ):
              raise SenderError('VERIFIED commitment mismatch')
            if window.acked != self.file_guard.size or window.acked_seq != chunk_count - 1:
              raise SenderError('incomplete cumulative ACK before VERIFIED')
            verified = True
            break
        if not verified:
          if polled.get('closed'):
            raise SenderError('datachannel closed before VERIFIED')
          time.sleep(0.02)
      if not verified:
        raise SenderError('timeout waiting for VERIFIED')

      self._signal(sid, {'type': 'complete', 'outcome': 'verified', 'bytes_transferred': self.file_guard.size})
      return {'outcome': 'verified', 'mode': mode, 'bytes': self.file_guard.size, 'acked': window.acked, 'pair': pair}
    except Exception as exc:
      try:
        err_msg = {'type': 'ERROR', 'v': PROTOCOL_VERSION, 'transfer_id': tid, 'reason': 'transfer_aborted'}
        cdp.eval_js(f'window.__lyraSender.sendControl({json.dumps(sid)}, {json.dumps(err_msg)})')
      except Exception:  # noqa: BLE001
        pass
      if not server_already_closed:
        outcome, cancel_reason = _classify_bot_cancel_reason(exc)
        try:
          self._signal(sid, {'type': 'cancel', 'outcome': outcome, 'reason': cancel_reason})
        except Exception:  # noqa: BLE001
          pass
      raise
    finally:
      try:
        cdp.eval_js(f'window.__lyraSender.close({json.dumps(sid)})')
      except Exception:  # noqa: BLE001
        pass

  def _claim_headers(self):
    if self.allow_relay_ips:
      return {RELAY_CAP_HEADER: RELAY_CAP_TOKEN}
    return None

  def run(self, *, once=False):
    pending_fallback_tid = None
    fallback_deadline = None
    last_direct_exc = None
    try:
      self.register_asset()
      while not self._stop.is_set():
        wait_sec = 25
        if once and fallback_deadline is not None:
          rem = fallback_deadline - time.monotonic()
          if rem <= 0:
            raise last_direct_exc or SenderError('direct session failed and no relay fallback arrived')
          wait_sec = max(1, min(25, int(rem) + (1 if rem > int(rem) else 0)))
        q_parts = [f'wait={wait_sec}']
        if once:
          q_parts.append('limit=1')
          if pending_fallback_tid:
            q_parts.append(f'fallback_of={pending_fallback_tid}')
        claim_path = f'/api/v1/messages/{self.widget_id}/widget/audio/claim?' + '&'.join(q_parts)
        claim_headers = self._claim_headers()
        if claim_headers:
          st, res = self.client.call(
            'POST', claim_path, {}, timeout=wait_sec + 10.0, extra_headers=claim_headers,
          )
        else:
          st, res = self.client.call('POST', claim_path, {}, timeout=wait_sec + 10.0)
        if st == 401:
          raise SenderError('widget bot token expired or revoked')
        if st != 200:
          time.sleep(0.5)
          continue
        sessions = list(res.get('sessions', []))
        if once and pending_fallback_tid is not None:
          # Defense-in-depth: during --once fallback grace, serve ONLY the exact linked fallback session.
          sessions = [
            s for s in sessions
            if (s.get('mode') == 'relay_fallback' and s.get('fallback_of') == pending_fallback_tid)
          ]
        for idx, sess in enumerate(sessions):
          sess_mode = sess.get('mode') or 'direct'
          try:
            outcome = self.serve_session(sess)
          except FileModifiedError:
            raise
          except SenderError as exc:
            print(f'warning: audio session failed ({sess_mode}): {_sanitize_log_text(exc)}', file=sys.stderr)
            if once:
              if sess_mode == 'direct' and self.allow_relay_ips and pending_fallback_tid is None:
                pending_fallback_tid = sess.get('transfer_id') or ''
                fallback_deadline = time.monotonic() + float(self.fallback_claim_grace_sec)
                last_direct_exc = exc
                # If a batch already contained the exact linked fallback, serve ONLY it next; skip unrelated peers.
                linked = [
                  s for s in sessions[idx + 1:]
                  if s.get('mode') == 'relay_fallback' and s.get('fallback_of') == pending_fallback_tid
                ]
                if linked:
                  try:
                    fb_out = self.serve_session(linked[0])
                  except FileModifiedError:
                    raise
                  except SenderError as fb_exc:
                    print(f'warning: audio session failed (relay_fallback): {_sanitize_log_text(fb_exc)}', file=sys.stderr)
                    raise
                  if fb_out.get('outcome') == 'verified':
                    return
                  raise SenderError(
                    f'relay fallback session rejected: {fb_out.get("reason") or fb_out.get("outcome")}'
                  )
                break
              raise
            continue
          if once:
            if pending_fallback_tid is not None:
              if outcome.get('outcome') == 'verified':
                return
              raise SenderError(
                f'relay fallback session rejected: {outcome.get("reason") or outcome.get("outcome")}'
              )
            return
      if once and last_direct_exc is not None:
        raise last_direct_exc
    finally:
      self.close()

  def close(self):
    if self.revoke_on_exit and self.asset_id is not None:
      try:
        self.client.call('DELETE', f'/api/v1/messages/{self.widget_id}/widget/audio/assets/{self.asset_id}')
      except Exception:  # noqa: BLE001
        pass
      self.asset_id = None
    if self.cdp is not None:
      self.cdp.close()
      self.cdp = None
    self.file_guard.close()


def main(argv=None):
  raw_argv = list(sys.argv[1:] if argv is None else argv)
  try:
    reject_cli_secrets(raw_argv)
  except SenderError as exc:
    print(f'error: {exc}', file=sys.stderr)
    return 2
  p = argparse.ArgumentParser(description='Foreground portable WebRTC audio source sender (lyra-audio-v1)')
  p.add_argument('--file', required=True, help='Path to a single local .m4a (AAC-LC) file')
  p.add_argument('--server', required=True, help='Lyra server base URL (https:// required off loopback)')
  p.add_argument('--widget', required=True, type=int, help='Widget message ID')
  p.add_argument('--title', default=None, help='Optional display title (<= 120 chars)')
  p.add_argument('--token-file', default=None, help='Path to mode-0600 file containing lywb_ token')
  p.add_argument('--token-stdin', action='store_true', help='Read lywb_ token from stdin')
  p.add_argument('--chrome', default=None, help='Optional Chrome/Chromium/Edge binary path')
  p.add_argument('--revoke-on-exit', action='store_true', help='DELETE asset registration on exit')
  p.add_argument('--allow-relay-ip', action='append', default=None,
                 help='Pin self-hosted TURN relay IP(s) allowed for fallback (repeatable or CSV; env LYRA_AUDIO_ALLOW_RELAY_IPS)')
  p.add_argument('--allow-loopback-relay', action='store_true',
                 help='Allow loopback relay IPs for local loopback tests only')
  p.add_argument('--once', action='store_true', help='Serve one transfer session and exit')
  args = p.parse_args(raw_argv)
  try:
    token = load_token(token_file=args.token_file, token_stdin=args.token_stdin)
    raw_relay_ips = args.allow_relay_ip if args.allow_relay_ip is not None else os.environ.get('LYRA_AUDIO_ALLOW_RELAY_IPS')
    sender = LyraAudioSender(
      server_url=args.server,
      widget_id=args.widget,
      file_path=args.file,
      token=token,
      title=args.title,
      browser_path=args.chrome,
      revoke_on_exit=args.revoke_on_exit,
      allow_relay_ips=raw_relay_ips,
      allow_loopback_relay=args.allow_loopback_relay,
    )
    sender.run(once=args.once)
  except KeyboardInterrupt:
    return 130
  except SenderError as exc:
    print(f'error: {exc}', file=sys.stderr)
    return 1
  return 0


if __name__ == '__main__':
  raise SystemExit(main())
