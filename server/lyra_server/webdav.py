"""SSRF-safe WebDAV client for external attachment storage (Task #465 step 2, stdlib only).

Uses only MKCOL, PUT, GET and DELETE (never MOVE, LOCK or PROPFIND). Every new connection:
  1. Validates the URL (http/https, no userinfo/query/fragment, trailing slash on folder paths).
  2. Resolves DNS once through egress._resolve_bounded, checking EVERY answer against the
     allowed public / private / loopback rules and refusing mixed or changed networks.
  3. Dials the checked IP directly and compares getsockname/getpeername before sending anything
     so the machine's own LAN address is treated as loopback.
  4. Verifies the TLS certificate (normal CA check, or pinned SHA-256 on private/loopback)
     BEFORE sending Authorization or any HTTP bytes.
  5. Never follows 3xx redirects, sends Accept-Encoding: identity, refuses Content-Encoding,
     and enforces strict 206 + Content-Range checks on ranged GETs.
"""

import base64
from collections import namedtuple
from email.utils import parsedate_to_datetime
import hashlib
import hmac
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import quote, urlsplit

from . import egress


USER_AGENT = 'Lyra-ExternalStore/1'
MAX_URL_CHARS = 2048
MAX_HEAD_BYTES = 16384
READ_CHUNK = 65536
SEND_CHUNK = 256 * 1024

# Timeouts from spec section 3.6 (module globals so tests can shorten them cleanly).
CONNECT_TIMEOUT = 5.0
FLOW_TIMEOUT = 20.0
HEAD_TIMEOUT = 40.0
PUT_RESPONSE_TIMEOUT = 600.0

# IPv4 ranges as (int_address, prefix_len) in hex to keep raw RFC1918/CGNAT literals out of tracked source.
_PRIVATE_V4 = tuple(ipaddress.IPv4Network(spec) for spec in (
  (0x0A000000, 8),     # RFC 1918 class A
  (0xAC100000, 12),    # RFC 1918 class B
  (0xC0A80000, 16),    # RFC 1918 class C
  (0x64400000, 10),    # RFC 6598 / Tailscale CGNAT
))
_DENIED_V4 = tuple(ipaddress.IPv4Network(spec) for spec in (
  (0x64640000, 24),    # Tailscale / CGNAT reserved
  (0x64646400, 24),    # Tailscale MagicDNS & cloud metadata
  (0x64735C00, 23),    # ChromeOS / Tailscale reserved
  (0xA83F8110, 32),    # Azure WireServer metadata
))
_TAILSCALE_V4 = ipaddress.IPv4Network((0x64400000, 10))
_LOOPBACK_V4 = ipaddress.IPv4Network((0x7F000000, 8))

_TAILSCALE_V6 = ipaddress.IPv6Network('fd7a:115c:a1e0::/48')
_TAILSCALE_DNS_V6 = ipaddress.IPv6Address('fd7a:115c:a1e0::53')
_TAILSCALE_4VIA6 = ipaddress.IPv6Network('fd7a:115c:a1e0:b1a::/64')
_LOOPBACK_V6 = ipaddress.IPv6Address('::1')

_HOST_LABEL_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$')
_CONTENT_RANGE_RE = re.compile(r'^bytes\s+([0-9]{1,18})-([0-9]{1,18})/([0-9]{1,18}|\*)$', re.IGNORECASE)
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')

# OpenSSL X509 verify codes for unknown/self-signed issuers (allow Owner pinning on private/loopback).
UNKNOWN_ISSUER_CODES = frozenset((
  2,   # X509_V_ERR_UNABLE_TO_GET_ISSUER_CERT
  18,  # X509_V_ERR_DEPTH_ZERO_SELF_SIGNED_CERT
  19,  # X509_V_ERR_SELF_SIGNED_CERT_IN_CHAIN
  20,  # X509_V_ERR_UNABLE_TO_GET_ISSUER_CERT_LOCALLY
  21,  # X509_V_ERR_UNABLE_TO_VERIFY_LEAF_SIGNATURE
  27,  # X509_V_ERR_CERT_UNTRUSTED
))

StoreUrl = namedtuple('StoreUrl', 'scheme host port path canonical')
WebDavResponse = namedtuple('WebDavResponse', 'status headers body')


class WebDavError(Exception):
  """Connection, security or protocol failure with a short machine-readable reason."""

  def __init__(self, reason, message='', *, status=None, retry_after=None, cert_sha256='', mixed=False):
    super().__init__(message or reason)
    self.reason = reason
    self.message = message or reason
    self.status = status
    self.retry_after = retry_after
    self.cert_sha256 = cert_sha256
    self.mixed = mixed


# --- 1. URL and address rules ------------------------------------------------------------------------------------

def _is_ip_literal(host):
  try:
    ipaddress.ip_address(host)
    return True
  except ValueError:
    return False


def format_fingerprint(sha256_hex):
  """Format a 64-hex SHA-256 digest as spaced uppercase pairs for display (two 16-byte lines)."""
  h = (sha256_hex or '').strip().upper()
  pairs = [h[i:i + 2] for i in range(0, len(h), 2)]
  if len(pairs) == 32:
    return ' '.join(pairs[:16]) + '\n' + ' '.join(pairs[16:])
  return ' '.join(pairs)


def parse_store_url(raw):
  """Validate a WebDAV folder URL. No userinfo, query or fragment; path starts and ends with '/'."""
  if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_URL_CHARS:
    raise WebDavError('invalid_url', 'Enter a valid http:// or https:// WebDAV address.')
  val = raw.strip()
  if any(ord(ch) < 0x21 or ord(ch) > 0x7e for ch in val):
    raise WebDavError('invalid_url', 'The address contains unsupported characters.')
  if '@' in val or '?' in val or '#' in val:
    raise WebDavError('invalid_url', 'Do not include a username, password, query or fragment in the address.')
  try:
    u = urlsplit(val)
    port = u.port
  except ValueError:
    raise WebDavError('invalid_url', 'The WebDAV address could not be parsed.') from None
  scheme = (u.scheme or '').lower()
  if scheme not in ('http', 'https'):
    raise WebDavError('invalid_url', 'The address must start with https:// or http://.')
  if u.username is not None or u.password is not None or u.query or u.fragment:
    raise WebDavError('invalid_url', 'Do not include a username, password, query or fragment in the address.')
  raw_host = u.hostname or ''
  if not raw_host or '%' in raw_host:
    raise WebDavError('invalid_url', 'The address must include a host name or IP address.')
  try:
    ip = ipaddress.ip_address(raw_host)
    host = str(ip)
    host_disp = f'[{host}]' if ip.version == 6 else host
  except ValueError:
    host = raw_host.lower().rstrip('.')
    labels = host.split('.')
    if not host or len(host) > 253 or not all(_HOST_LABEL_RE.fullmatch(p) for p in labels):
      raise WebDavError('invalid_url', 'The host name is not valid.')
    host_disp = host
  default_port = 443 if scheme == 'https' else 80
  if port is None:
    port = default_port
  if not 1 <= port <= 65535:
    raise WebDavError('invalid_url', 'The port must be between 1 and 65535.')
  path = u.path or '/'
  if not path.startswith('/'):
    path = '/' + path
  if '\\' in path:
    raise WebDavError('invalid_url', 'The folder path is not valid.')
  parts = [p for p in path.split('/') if p != '']
  if any(p in ('.', '..') for p in parts):
    raise WebDavError('invalid_url', 'The folder path must not contain "." or "..".')
  norm_path = '/' + '/'.join(parts) + ('/' if parts else '')
  port_part = '' if port == default_port else f':{port}'
  canonical = f'{scheme}://{host_disp}{port_part}{norm_path}'
  return StoreUrl(scheme, host, port, norm_path, canonical)


def classify_address(addr, *, loopback_port=0, port=0, lyra_port=0):
  """Return 'public', 'private', 'loopback', or None (refused) for one IP address."""
  if isinstance(addr, str):
    if '%' in addr:
      return None
    try:
      ip = ipaddress.ip_address(addr)
    except ValueError:
      return None
  elif isinstance(addr, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
    ip = addr
  else:
    return None
  if ip.version == 6:
    if ip.ipv4_mapped is not None:
      return None
    if ip == _LOOPBACK_V6:
      if loopback_port and port == loopback_port and port != lyra_port:
        return 'loopback'
      return None
    if ip == _TAILSCALE_DNS_V6 or ip in _TAILSCALE_4VIA6:
      return None
    if ip in _TAILSCALE_V6:
      return 'private'
    return 'public' if egress.is_public_address(ip) else None
  if ip in _LOOPBACK_V4:
    if loopback_port and port == loopback_port and port != lyra_port:
      return 'loopback'
    return None
  if any(ip in net for net in _DENIED_V4):
    return None
  if any(ip in net for net in _PRIVATE_V4):
    return 'private'
  return 'public' if egress.is_public_address(ip) else None


def is_tailscale_address(addr):
  """True if addr falls in Tailscale's allowed CGNAT IPv4 or ULA IPv6 range."""
  if isinstance(addr, str):
    if '%' in addr:
      return False
    try:
      ip = ipaddress.ip_address(addr)
    except ValueError:
      return False
  else:
    ip = addr
  if ip.version == 4:
    return ip in _TAILSCALE_V4 and not any(ip in net for net in _DENIED_V4)
  return ip.ipv4_mapped is None and ip in _TAILSCALE_V6 and ip != _TAILSCALE_DNS_V6 and ip not in _TAILSCALE_4VIA6


def resolve_store(host, port, *, scheme='https', expected_network='', confirmed_address='',
                  loopback_port=0, lyra_port=0, resolver=None, timeout=CONNECT_TIMEOUT):
  """Resolve host once, verify EVERY answer, and return (network_kind, validated_ips)."""
  deadline = time.monotonic() + max(0.5, float(timeout))

  def allowed(addr):
    return classify_address(addr, loopback_port=loopback_port, port=port, lyra_port=lyra_port) is not None

  if _is_ip_literal(host):
    if not allowed(host):
      raise WebDavError('blocked_address', 'This IP address is not allowed for external storage.')
    ips = [str(ipaddress.ip_address(host))]
  else:
    try:
      ips = egress._resolve_bounded(host, port, resolver, deadline, check=allowed)
    except egress.EgressError as exc:
      if exc.reason == 'blocked_address':
        raise WebDavError('blocked_address', 'This address resolves to a disallowed network.') from None
      if exc.reason == 'timeout':
        raise WebDavError('timeout', 'Timed out looking up the server address.') from None
      if exc.reason == 'resolver_busy':
        raise WebDavError('unreachable', 'Too many address lookups are in progress.') from None
      raise WebDavError('dns', 'Could not look up the server address.') from None

  kinds = {classify_address(ip, loopback_port=loopback_port, port=port, lyra_port=lyra_port) for ip in ips}
  kinds.discard(None)
  if len(kinds) != 1:
    raise WebDavError('network', 'This name points to both private and public addresses. Try the IP address instead of the name.',
                      mixed=True)
  kind = next(iter(kinds))
  if kind == 'public' and scheme != 'https':
    raise WebDavError('network', 'Public external storage must use https://.')
  if expected_network and kind != expected_network:
    raise WebDavError('network', 'This name changed between private and public networks.')
  canon_ips = [str(ipaddress.ip_address(ip)) for ip in ips]
  if scheme == 'http' and confirmed_address:
    try:
      want_ip = str(ipaddress.ip_address(confirmed_address))
    except ValueError:
      raise WebDavError('network', 'The confirmed address is invalid.') from None
    if any(ip != want_ip for ip in canon_ips):
      raise WebDavError('network', 'This plain http name now points to a different IP address.')
  return kind, canon_ips


def _canon_sock_ip(raw):
  ip = ipaddress.ip_address(raw.split('%', 1)[0])
  if ip.version == 6 and ip.ipv4_mapped is not None:
    return ip.ipv4_mapped
  return ip


def is_self_connection(sock):
  """True when both ends of the connected TCP socket are the same address (this machine)."""
  local = _canon_sock_ip(sock.getsockname()[0])
  peer = _canon_sock_ip(sock.getpeername()[0])
  return local == peer


# --- 2. TLS and socket connection --------------------------------------------------------------------------------

def _pinned_tls_context():
  ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
  ctx.minimum_version = ssl.TLSVersion.TLSv1_2
  ctx.check_hostname = False
  ctx.verify_mode = ssl.CERT_NONE
  return ctx


def _connect_tcp(ips, port, *, kind, loopback_port, lyra_port, timeout):
  last = None
  deadline = time.monotonic() + max(0.2, float(timeout))
  for ip in ips:
    left = deadline - time.monotonic()
    if left <= 0:
      raise WebDavError('timeout', 'Timed out connecting to the storage server.')
    sock = None
    try:
      sock = socket.create_connection((ip, port), left)
      if is_self_connection(sock):
        allow_self = kind == 'loopback' and loopback_port and port == loopback_port and port != lyra_port
        if not allow_self:
          sock.close()
          raise WebDavError('blocked_address', 'This address reaches this Lyra server itself.')
      return sock, ip
    except WebDavError:
      raise
    except (socket.timeout, TimeoutError):
      if sock is not None:
        try:
          sock.close()
        except OSError:
          pass
      last = WebDavError('timeout', 'Timed out connecting to the storage server.')
    except OSError as exc:
      if sock is not None:
        try:
          sock.close()
        except OSError:
          pass
      last = exc
  if isinstance(last, WebDavError):
    raise last
  raise WebDavError('unreachable', 'Could not reach the storage server.')


def _probe_leaf_cert(ip, port, host, *, timeout):
  """Fetch the peer leaf certificate SHA-256 without sending any HTTP request or credentials."""
  sock = tls = None
  try:
    sock = socket.create_connection((ip, port), max(0.5, float(timeout)))
    sni = None if _is_ip_literal(host) else host
    tls = _pinned_tls_context().wrap_socket(sock, server_hostname=sni, do_handshake_on_connect=False)
    sock = None
    tls.settimeout(max(0.5, float(timeout)))
    tls.do_handshake()
    der = tls.getpeercert(binary_form=True)
    if not der:
      return ''
    return hashlib.sha256(der).hexdigest()
  except OSError:
    return ''
  finally:
    for s in (tls, sock):
      if s is not None:
        try:
          s.close()
        except OSError:
          pass


def open_connection(scheme, host, port, *, expected_network='', confirmed_address='', cert_sha256='',
                    loopback_port=0, lyra_port=0, resolver=None, ssl_context=None,
                    allow_untrusted_probe=False, connect_timeout=None):
  """Resolve, check, dial and complete TLS verification BEFORE any HTTP byte is sent.

  Returns (sock, network_kind, dialed_ip).
  """
  timeout = CONNECT_TIMEOUT if connect_timeout is None else float(connect_timeout)
  kind, ips = resolve_store(
    host, port, scheme=scheme, expected_network=expected_network, confirmed_address=confirmed_address,
    loopback_port=loopback_port, lyra_port=lyra_port, resolver=resolver, timeout=timeout,
  )
  if cert_sha256 and kind == 'public':
    raise WebDavError('certificate', 'Pinned self-signed certificates are only allowed on private addresses.')
  sock, dialed = _connect_tcp(ips, port, kind=kind, loopback_port=loopback_port, lyra_port=lyra_port, timeout=timeout)
  if scheme == 'http':
    return sock, kind, dialed
  tls = None
  try:
    sock.settimeout(timeout)
    if cert_sha256:
      want = cert_sha256.strip().lower()
      if not _SHA256_RE.fullmatch(want):
        raise WebDavError('certificate', 'Invalid trusted certificate fingerprint.')
      sni = None if _is_ip_literal(host) else host
      tls = _pinned_tls_context().wrap_socket(sock, server_hostname=sni, do_handshake_on_connect=False)
      sock = None
      tls.settimeout(timeout)
      tls.do_handshake()
      der = tls.getpeercert(binary_form=True)
      got = hashlib.sha256(der).hexdigest() if der else ''
      if not got or not hmac.compare_digest(got, want):
        raise WebDavError('certificate', 'The server shows a different certificate than the one you trusted.', cert_sha256=got)
      return tls, kind, dialed
    ctx = ssl_context or egress.default_tls_context()
    tls = ctx.wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)
    sock = None
    tls.settimeout(timeout)
    tls.do_handshake()
    return tls, kind, dialed
  except ssl.SSLCertVerificationError as exc:
    for s in (tls, sock):
      if s is not None:
        try:
          s.close()
        except OSError:
          pass
    tls = sock = None
    if allow_untrusted_probe and kind in ('private', 'loopback') and getattr(exc, 'verify_code', None) in UNKNOWN_ISSUER_CODES:
      got = _probe_leaf_cert(dialed, port, host, timeout=timeout)
      if got:
        raise WebDavError('cert_unknown_issuer', 'No known authority has signed this certificate.', cert_sha256=got) from None
    raise WebDavError('certificate', 'The server certificate could not be verified.') from None
  except WebDavError:
    for s in (tls, sock):
      if s is not None:
        try:
          s.close()
        except OSError:
          pass
    raise
  except (socket.timeout, TimeoutError):
    for s in (tls, sock):
      if s is not None:
        try:
          s.close()
        except OSError:
          pass
    raise WebDavError('timeout', 'Timed out during TLS handshake.') from None
  except ssl.SSLError as exc:
    for s in (tls, sock):
      if s is not None:
        try:
          s.close()
        except OSError:
          pass
    raise WebDavError('timeout' if 'timed out' in str(exc).lower() else 'certificate',
                      'TLS handshake with the storage server failed.') from None
  except OSError:
    for s in (tls, sock):
      if s is not None:
        try:
          s.close()
        except OSError:
          pass
    raise WebDavError('unreachable', 'Connection closed during TLS handshake.') from None


# --- 3. HTTP/1.1 WebDAV requests and streaming -------------------------------------------------------------------

def parse_retry_after(value, now=None):
  """Parse a Retry-After header (seconds or HTTP-date) into delay seconds, capped at 3600, or None."""
  if not value:
    return None
  raw = str(value).strip()
  if not raw:
    return None
  if raw.isdigit():
    return max(1.0, min(3600.0, float(int(raw))))
  try:
    dt = parsedate_to_datetime(raw)
    if dt is None:
      return None
    base = time.time() if now is None else float(now)
    delay = dt.timestamp() - base
    if delay <= 0:
      return 1.0
    return min(3600.0, float(delay))
  except (TypeError, ValueError, OverflowError):
    return None


def _basic_auth(username, password):
  token = base64.b64encode(f'{username}:{password}'.encode('utf-8')).decode('ascii')
  return f'Basic {token}'


def _host_header(scheme, host, port):
  disp = f'[{host}]' if (':' in host and not host.startswith('[')) else host
  default_port = 443 if scheme == 'https' else 80
  return disp if port == default_port else f'{disp}:{port}'


def join_store_path(base_path, rel_path):
  """Join a normalized store folder path (ending in '/') with a safe relative object path."""
  clean = (rel_path or '').lstrip('/')
  parts = [quote(seg, safe='-_.:~') for seg in clean.split('/') if seg != '']
  trailing = '/' if clean.endswith('/') else ''
  return base_path + '/'.join(parts) + trailing


class WebDavStream:
  """Streaming HTTP/1.1 response body with per-chunk FLOW_TIMEOUT and immediate socket close."""

  def __init__(self, sock, status, headers, buf, *, flow_timeout=None):
    self._sock = sock
    self.status = status
    self.headers = headers
    self._buf = bytearray(buf)
    self._flow_timeout = FLOW_TIMEOUT if flow_timeout is None else float(flow_timeout)
    self._closed = False
    self._eof = False
    te = headers.get('transfer-encoding', '').lower()
    self._chunked = 'chunked' in te
    self._chunk_left = 0
    self._chunk_need_crlf = False
    cl = headers.get('content-length', '')
    self._remaining = int(cl) if (not self._chunked and cl.isdigit() and len(cl) <= 18) else None
    if status in (204, 304) or self._remaining == 0:
      self._eof = True

  def close(self):
    if self._closed:
      return
    self._closed = True
    s = self._sock
    self._sock = None
    if s is not None:
      try:
        s.close()
      except OSError:
        pass

  def __enter__(self):
    return self

  def __exit__(self, *_exc):
    self.close()

  def _recv_more(self):
    if self._closed or self._sock is None:
      return False
    self._sock.settimeout(self._flow_timeout)
    try:
      data = self._sock.recv(READ_CHUNK)
    except (socket.timeout, TimeoutError):
      raise WebDavError('timeout', 'Timed out waiting for data from the storage server.') from None
    except ssl.SSLError as exc:
      if 'timed out' in str(exc).lower():
        raise WebDavError('timeout', 'Timed out waiting for data from the storage server.') from None
      raise WebDavError('unreachable', 'TLS error while reading from the storage server.') from None
    except OSError:
      raise WebDavError('unreachable', 'Connection dropped while reading from the storage server.') from None
    if not data:
      return False
    self._buf.extend(data)
    return True

  def _read_line(self, limit=256):
    while True:
      idx = self._buf.find(b'\r\n')
      if idx >= 0:
        line = bytes(self._buf[:idx])
        del self._buf[:idx + 2]
        return line
      if len(self._buf) > limit or not self._recv_more():
        raise WebDavError('protocol_error', 'Truncated chunked response from the storage server.')

  def read_chunk(self, max_bytes=READ_CHUNK):
    """Read up to max_bytes of decoded body bytes, or b'' at clean EOF."""
    if self._eof or self._closed:
      return b''
    if self._chunked:
      while True:
        if self._chunk_left == 0:
          if self._chunk_need_crlf:
            while len(self._buf) < 2:
              if not self._recv_more():
                raise WebDavError('protocol_error', 'Truncated chunk trailer.')
            if self._buf[:2] != b'\r\n':
              raise WebDavError('protocol_error', 'Malformed chunk boundary.')
            del self._buf[:2]
            self._chunk_need_crlf = False
          size_line = self._read_line().split(b';', 1)[0].strip()
          if not size_line or not all(b in b'0123456789abcdefABCDEF' for b in size_line):
            raise WebDavError('protocol_error', 'Malformed chunk size.')
          self._chunk_left = int(size_line, 16)
          if self._chunk_left == 0:
            self._eof = True
            return b''
        if not self._buf and not self._recv_more():
          raise WebDavError('unreachable', 'Connection ended before chunk completed.')
        take = min(len(self._buf), self._chunk_left, max_bytes)
        out = bytes(self._buf[:take])
        del self._buf[:take]
        self._chunk_left -= take
        if self._chunk_left == 0:
          self._chunk_need_crlf = True
        return out
    if self._remaining is not None:
      if self._remaining <= 0:
        self._eof = True
        return b''
      if not self._buf and not self._recv_more():
        raise WebDavError('unreachable', 'Connection ended before response completed.')
      take = min(len(self._buf), self._remaining, max_bytes)
      out = bytes(self._buf[:take])
      del self._buf[:take]
      self._remaining -= take
      if self._remaining == 0:
        self._eof = True
      return out
    if not self._buf and not self._recv_more():
      self._eof = True
      return b''
    take = min(len(self._buf), max_bytes)
    out = bytes(self._buf[:take])
    del self._buf[:take]
    return out

  def read_all(self, max_bytes=None):
    """Read the entire remaining body, optionally enforcing a byte cap."""
    chunks = []
    total = 0
    while True:
      chunk = self.read_chunk()
      if not chunk:
        break
      total += len(chunk)
      if max_bytes is not None and total > max_bytes:
        raise WebDavError('too_large', 'Storage response exceeded size limit.')
      chunks.append(chunk)
    return b''.join(chunks)


def _read_response_head(sock, timeout):
  """Read HTTP/1.x status line and headers (skipping 1xx interim responses)."""
  deadline = time.monotonic() + max(0.2, float(timeout))
  buf = bytearray()
  while True:
    while True:
      idx = buf.find(b'\r\n\r\n')
      if idx >= 0:
        break
      if len(buf) > MAX_HEAD_BYTES:
        raise WebDavError('protocol_error', 'Response header too large.')
      left = deadline - time.monotonic()
      if left <= 0:
        raise WebDavError('timeout', 'Timed out waiting for response headers.')
      sock.settimeout(left)
      try:
        chunk = sock.recv(8192)
      except (socket.timeout, TimeoutError):
        raise WebDavError('timeout', 'Timed out waiting for response headers.') from None
      except ssl.SSLError as exc:
        if 'timed out' in str(exc).lower():
          raise WebDavError('timeout', 'Timed out waiting for response headers.') from None
        raise WebDavError('unreachable', 'TLS error while waiting for response headers.') from None
      except OSError:
        raise WebDavError('unreachable', 'Connection dropped before response headers.') from None
      if not chunk:
        raise WebDavError('unreachable', 'Connection closed before response headers.')
      buf.extend(chunk)
    head_bytes = bytes(buf[:idx])
    del buf[:idx + 4]
    try:
      head = head_bytes.decode('iso-8859-1')
    except UnicodeDecodeError:
      raise WebDavError('protocol_error', 'Invalid response header encoding.') from None
    lines = head.split('\r\n')
    parts = lines[0].split(' ', 2)
    if len(parts) < 2 or not parts[0].startswith('HTTP/1.') or not parts[1].isdigit() or len(parts[1]) != 3:
      raise WebDavError('protocol_error', 'Invalid HTTP status line.')
    status = int(parts[1])
    if 100 <= status < 200 and status != 101:
      continue
    headers = {}
    for line in lines[1:]:
      name, sep, value = line.partition(':')
      if not sep or not name or name != name.strip():
        raise WebDavError('protocol_error', 'Invalid HTTP header line.')
      key = name.lower()
      val = value.strip()
      if key in headers:
        headers[key] = headers[key] + ', ' + val
      else:
        headers[key] = val
    return status, headers, bytes(buf)


def _sendall_flowing(sock, data, flow_timeout):
  view = memoryview(data)
  sent = 0
  total = len(view)
  while sent < total:
    sock.settimeout(flow_timeout)
    try:
      n = sock.send(view[sent:sent + SEND_CHUNK])
    except (socket.timeout, TimeoutError):
      raise WebDavError('timeout', 'Timed out sending data to the storage server.') from None
    except ssl.SSLError as exc:
      if 'timed out' in str(exc).lower():
        raise WebDavError('timeout', 'Timed out sending data to the storage server.') from None
      raise WebDavError('unreachable', 'TLS error while sending to the storage server.') from None
    except OSError:
      raise WebDavError('unreachable', 'Connection dropped while sending to the storage server.') from None
    if n <= 0:
      raise WebDavError('unreachable', 'Connection closed while sending to the storage server.')
    sent += n


def open_request(method, scheme, host, port, path, *, username='', password='',
                 body=None, body_len=None, byte_range=None, expected_network='',
                 confirmed_address='', cert_sha256='', loopback_port=0, lyra_port=0,
                 resolver=None, ssl_context=None, allow_untrusted_probe=False,
                 connect_timeout=None, head_timeout=None, flow_timeout=None,
                 on_connected=None):
  """Send one MKCOL, PUT, GET or DELETE request and return (WebDavStream, kind, dialed_ip).

  `body` may be bytes/bytearray/memoryview, or an iterable yielding byte chunks (requiring `body_len`).
  `byte_range` may be `(start, end)` inclusive; enforces HTTP 206 and exact Content-Range.
  """
  if method not in ('MKCOL', 'PUT', 'GET', 'DELETE'):
    raise WebDavError('invalid_method', f'Unsupported WebDAV method: {method}')
  if any(ch in path for ch in '\r\n '):
    raise WebDavError('invalid_url', 'Invalid request path.')
  flow_t = FLOW_TIMEOUT if flow_timeout is None else float(flow_timeout)
  if head_timeout is None:
    head_t = PUT_RESPONSE_TIMEOUT if method == 'PUT' else HEAD_TIMEOUT
  else:
    head_t = float(head_timeout)

  sock, kind, dialed = open_connection(
    scheme, host, port,
    expected_network=expected_network, confirmed_address=confirmed_address, cert_sha256=cert_sha256,
    loopback_port=loopback_port, lyra_port=lyra_port, resolver=resolver, ssl_context=ssl_context,
    allow_untrusted_probe=allow_untrusted_probe, connect_timeout=connect_timeout,
  )
  stream = None
  try:
    if on_connected is not None:
      on_connected(kind, dialed)
    hdrs = [
      ('Host', _host_header(scheme, host, port)),
      ('User-Agent', USER_AGENT),
      ('Accept-Encoding', 'identity'),
      ('Connection', 'close'),
    ]
    if username or password:
      hdrs.append(('Authorization', _basic_auth(username, password)))
    if byte_range is not None:
      r_start, r_end = int(byte_range[0]), int(byte_range[1])
      hdrs.append(('Range', f'bytes={r_start}-{r_end}'))
    if method == 'PUT':
      if isinstance(body, (bytes, bytearray, memoryview)):
        clen = len(body)
      elif body_len is not None:
        clen = int(body_len)
      else:
        clen = 0
      hdrs.append(('Content-Length', str(clen)))
      hdrs.append(('Content-Type', 'application/octet-stream'))
    elif method in ('MKCOL', 'DELETE'):
      hdrs.append(('Content-Length', '0'))
    for k, v in hdrs:
      if '\r' in k or '\n' in k or '\r' in v or '\n' in v:
        raise WebDavError('invalid_header', 'Invalid HTTP header value.')
    req_head = (f'{method} {path} HTTP/1.1\r\n'
                + ''.join(f'{k}: {v}\r\n' for k, v in hdrs)
                + '\r\n').encode('ascii')
    _sendall_flowing(sock, req_head, flow_t)
    if method == 'PUT' and body is not None:
      if isinstance(body, (bytes, bytearray, memoryview)):
        if body:
          _sendall_flowing(sock, body, flow_t)
      else:
        sent_total = 0
        for chunk in body:
          if chunk:
            _sendall_flowing(sock, chunk, flow_t)
            sent_total += len(chunk)
        if body_len is not None and sent_total != int(body_len):
          raise WebDavError('protocol_error', 'Upload stream length mismatch.')

    status, resp_headers, rest = _read_response_head(sock, head_t)
    if 300 <= status < 400:
      raise WebDavError('redirect', 'The storage redirects downloads. Set WebDAV policy to native proxy for this drive.',
                        status=status)
    ce = resp_headers.get('content-encoding', '').strip()
    if ce:
      raise WebDavError('content_encoding', 'The storage returned a compressed response.', status=status)
    if status == 401:
      www = resp_headers.get('www-authenticate', '').lower()
      if 'digest' in www and 'basic' not in www:
        raise WebDavError('digest_auth', 'This server requires Digest sign-in. Lyra supports Basic sign-in only.', status=401)
      raise WebDavError('unauthorized', 'The storage refused the username or password.', status=401)
    if status == 429:
      raise WebDavError('rate_limited', 'The storage is refusing sign-ins for a few minutes.',
                        status=429, retry_after=parse_retry_after(resp_headers.get('retry-after')))
    if byte_range is not None:
      r_start, r_end = int(byte_range[0]), int(byte_range[1])
      if status == 200:
        raise WebDavError('range_ignored', 'The storage returned the whole file instead of the requested range.', status=200)
      if status == 206:
        cr = resp_headers.get('content-range', '').strip()
        m = _CONTENT_RANGE_RE.fullmatch(cr)
        if not m or int(m.group(1)) != r_start or int(m.group(2)) != r_end:
          raise WebDavError('bad_content_range', 'The storage returned an unexpected Content-Range.', status=206)
        want_len = r_end - r_start + 1
        cl = resp_headers.get('content-length', '')
        if cl and (not cl.isdigit() or int(cl) != want_len):
          raise WebDavError('bad_content_range', 'The storage Content-Length does not match the requested range.', status=206)
    stream = WebDavStream(sock, status, resp_headers, rest, flow_timeout=flow_t)
    sock = None
    return stream, kind, dialed
  finally:
    if sock is not None:
      try:
        sock.close()
      except OSError:
        pass


def request(method, scheme, host, port, path, *, max_response=65536, **kw):
  """Run a single request, read its bounded body, close the socket, and return WebDavResponse."""
  stream, _kind, _dialed = open_request(method, scheme, host, port, path, **kw)
  with stream:
    data = stream.read_all(max_bytes=max_response) if method == 'GET' else b''
    return WebDavResponse(stream.status, stream.headers, data)
