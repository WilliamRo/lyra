# =============================================================================
# stun.py: Opt-in pure-stdlib RFC 5389 UDP STUN Binding responder.
# Zero client-IP logging. No TURN/relay support.
# =============================================================================

import ipaddress
import socket
import struct
import threading

MAGIC_COOKIE = 0x2112A442
BINDING_REQUEST = 0x0001
BINDING_SUCCESS = 0x0101
BINDING_ERROR = 0x0111
ATTR_ERROR_CODE = 0x0009
ATTR_UNKNOWN_ATTRIBUTES = 0x000A
ATTR_XOR_MAPPED_ADDRESS = 0x0020
_UNKNOWN_ATTR_REASON = b'Unknown Attribute'
_MAGIC_BYTES = struct.pack('!I', MAGIC_COOKIE)
_MAX_PACKET = 1280


def _build_unknown_attributes_error(tx_id, unknown_req):
  err_val = struct.pack('!HBB', 0, 4, 20) + _UNKNOWN_ATTR_REASON
  err_pad = b'\x00' * ((-len(err_val)) & 3)
  err_attr = struct.pack('!HH', ATTR_ERROR_CODE, len(err_val)) + err_val + err_pad
  unk_val = b''.join(struct.pack('!H', t) for t in unknown_req)
  unk_pad = b'\x00' * ((-len(unk_val)) & 3)
  unk_attr = struct.pack('!HH', ATTR_UNKNOWN_ATTRIBUTES, len(unk_val)) + unk_val + unk_pad
  body = err_attr + unk_attr
  return struct.pack('!HHI12s', BINDING_ERROR, len(body), MAGIC_COOKIE, tx_id) + body


def build_binding_response(packet, peer_addr):
  """Build an RFC 5389 Binding response (Success or 420 Unknown Attribute), or None if invalid."""
  if not isinstance(packet, (bytes, bytearray, memoryview)) or not 20 <= len(packet) <= _MAX_PACKET:
    return None
  msg_type, msg_len, cookie, tx_id = struct.unpack_from('!HHI12s', packet, 0)
  if msg_type != BINDING_REQUEST or cookie != MAGIC_COOKIE:
    return None
  if msg_len % 4 != 0 or 20 + msg_len != len(packet):
    return None
  if not isinstance(peer_addr, tuple) or len(peer_addr) < 2:
    return None
  try:
    ip = ipaddress.ip_address(peer_addr[0])
    port = int(peer_addr[1])
  except (TypeError, ValueError):
    return None
  if not 0 <= port <= 65535:
    return None
  pos = 20
  end = 20 + msg_len
  unknown_req = []
  while pos < end:
    if pos + 4 > end:
      return None
    attr_type, attr_len = struct.unpack_from('!HH', packet, pos)
    pos += 4
    padded = (attr_len + 3) & ~3
    if pos + attr_len > end or pos + padded > end:
      return None
    if attr_type < 0x8000:
      unknown_req.append(attr_type)
    pos += padded
  if unknown_req:
    return _build_unknown_attributes_error(tx_id, unknown_req)
  if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
    ip = ip.ipv4_mapped
  xport = port ^ (MAGIC_COOKIE >> 16)
  if ip.version == 4:
    family = 0x01
    xaddr = bytes(a ^ b for a, b in zip(ip.packed, _MAGIC_BYTES))
  else:
    family = 0x02
    mask = _MAGIC_BYTES + tx_id
    xaddr = bytes(a ^ b for a, b in zip(ip.packed, mask))
  attr_val = struct.pack('!BBH', 0, family, xport) + xaddr
  attr = struct.pack('!HH', ATTR_XOR_MAPPED_ADDRESS, len(attr_val)) + attr_val
  header = struct.pack('!HHI12s', BINDING_SUCCESS, len(attr), MAGIC_COOKIE, tx_id)
  return header + attr


class StunResponder:
  """Minimal opt-in UDP STUN Binding Request/Response server (RFC 5389)."""

  def __init__(self, bind='0.0.0.0', port=0):
    self.bind = (bind or '0.0.0.0').strip()
    self.port = int(port)
    self._sock = None
    self._thread = None
    self._stop = threading.Event()
    self._lock = threading.Lock()
    self.bound_port = 0

  def _family(self):
    raw = self.bind.strip('[]')
    try:
      ip = ipaddress.ip_address(raw)
      return socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    except ValueError:
      return socket.AF_INET6 if ':' in raw else socket.AF_INET

  def start(self):
    with self._lock:
      if self._thread is not None:
        return self.bound_port
      self._stop.clear()
      family = self._family()
      host = self.bind.strip('[]')
      sock = socket.socket(family, socket.SOCK_DGRAM)
      try:
        sock.bind((host, self.port))
        sock.settimeout(0.2)
      except Exception:
        sock.close()
        raise
      self._sock = sock
      self.bound_port = int(sock.getsockname()[1])
      t = threading.Thread(target=self._serve, args=(sock,), name='lyra-stun', daemon=True)
      self._thread = t
      t.start()
      return self.bound_port

  def _serve(self, sock):
    while not self._stop.is_set():
      try:
        data, peer = sock.recvfrom(2048)
      except socket.timeout:
        continue
      except OSError:
        if self._stop.is_set():
          break
        continue
      resp = build_binding_response(data, peer)
      if resp is not None:
        try:
          sock.sendto(resp, peer)
        except OSError:
          if self._stop.is_set():
            break

  def stop(self, timeout=5.0):
    with self._lock:
      self._stop.set()
      sock, self._sock = self._sock, None
      thread, self._thread = self._thread, None
    if sock is not None:
      try:
        sock.close()
      except OSError:
        pass
    if thread is not None and thread is not threading.current_thread():
      thread.join(timeout=timeout)
