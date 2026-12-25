# =============================================================================
# egress.py: SSRF-safe outbound HTTPS for MCP Events webhooks, and Standard Webhooks signing (stdlib only).
# =============================================================================
#
# The server connects to a URL that a client chose, so every step assumes the URL is hostile:
#   1. parse_callback_url: https only, DNS name only, port 443, no credentials or fragment, ASCII only.
#   2. resolve_public: resolve ONCE, refuse the whole host if any answer is not a public address.
#   3. post_json: connect to that exact IP (TLS SNI and certificate checks still use the host name), never follow a
#      redirect, bound the response body, and keep ONE monotonic deadline across name resolution, connect, TLS, send
#      and every read. There is no cross-thread socket cancellation: each blocking call gets the time that is left.

import base64
import hashlib
import hmac
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections import namedtuple
from urllib.parse import urlsplit

USER_AGENT = 'Lyra-MCP-Events/1'
MAX_URL_CHARS = 2048
ALLOWED_PORTS = (443,)

# IPv4 networks as (address as an integer, prefix length); hex keeps dotted literals out of the source.
_BLOCKED_V4 = (
  (0x00000000, 8),    # this network
  (0x0A000000, 8),    # private, class A
  (0x64400000, 10),   # carrier-grade NAT
  (0x7F000000, 8),    # loopback
  (0xA9FE0000, 16),   # link-local, including the cloud metadata address
  (0xAC100000, 12),   # private, class B
  (0xC0000000, 24),   # IETF protocol assignments
  (0xC0000200, 24),   # documentation
  (0xC0586300, 24),   # 6to4 relay
  (0xC0A80000, 16),   # private, class C
  (0xC6120000, 15),   # benchmarking
  (0xC6336400, 24),   # documentation
  (0xCB007100, 24),   # documentation
  (0xE0000000, 4),    # multicast
  (0xF0000000, 4),    # reserved
  (0xFFFFFFFF, 32),   # broadcast
)
# IPv6: only global unicast space (2000::/3) is ever allowed, minus the special-purpose blocks inside it. Everything
# outside 2000:: (unspecified, loopback, NAT64, discard, unique-local, link-local, site-local, multicast, the deprecated
# IPv4-compatible range) is refused by that rule alone. IPv4-mapped addresses are unwrapped and judged as IPv4.
# The tables below are written out here instead of trusting the runtime's is_global, which differs between Python
# versions (IANA IPv6 address space and special-purpose registries).
_GLOBAL_UNICAST_V6 = ipaddress.ip_network('2000::/3')
_BLOCKED_V6 = tuple(ipaddress.ip_network(n) for n in (
  '2001::/23',          # IETF protocol assignments: Teredo, benchmarking, ORCHID, and friends
  '2001:db8::/32',      # documentation
  '2002::/16',          # 6to4 (embeds IPv4 addresses)
  '2620:4f:8000::/48',  # direct delegation AS112
  '3fff::/20',          # documentation (RFC 9637)
  '5f00::/16',          # segment routing SIDs
))
_BLOCKED = tuple(ipaddress.IPv4Network(spec) for spec in _BLOCKED_V4)

_LABEL_RE = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_TLD_RE = re.compile(r'[a-z][a-z0-9-]*')
_LOCAL_SUFFIXES = ('localhost', 'local', 'localdomain', 'internal', 'intranet', 'lan', 'home', 'corp', 'onion', 'arpa')

ParsedUrl = namedtuple('ParsedUrl', 'host port target canonical')
EgressResult = namedtuple('EgressResult', 'status body truncated')


class EgressError(Exception):
  """A refusal or transport failure with a short machine-readable reason."""

  def __init__(self, reason, detail=''):
    super().__init__(f'{reason}: {detail}' if detail else reason)
    self.reason = reason
    self.detail = detail


# --- 1. URL ------------------------------------------------------------------------------------------------------

def parse_callback_url(url):
  """Validate a callback URL and return its parts; EgressError('invalid_url' | 'scheme' | 'port' | 'host')."""
  if not isinstance(url, str) or not url or len(url) > MAX_URL_CHARS:
    raise EgressError('invalid_url', 'empty or too long')
  if any(ord(ch) < 0x21 or ord(ch) > 0x7e for ch in url):
    raise EgressError('invalid_url', 'only printable ASCII is allowed')
  try:
    u = urlsplit(url)
    port = u.port
  except ValueError:
    raise EgressError('invalid_url', 'unparseable') from None
  if u.scheme.lower() != 'https':
    raise EgressError('scheme', 'callback must use https')
  if '@' in u.netloc or u.username is not None or u.password is not None:
    raise EgressError('invalid_url', 'credentials are not allowed')
  if u.fragment or '#' in url:
    raise EgressError('invalid_url', 'fragments are not allowed')
  host = (u.hostname or '').lower().rstrip('.')
  labels = host.split('.')
  if (not host or len(host) > 253 or len(labels) < 2 or not all(_LABEL_RE.fullmatch(p) for p in labels)
      or not _TLD_RE.fullmatch(labels[-1])):
    raise EgressError('host', 'callback host must be a public DNS name')
  if labels[-1] in _LOCAL_SUFFIXES:
    raise EgressError('host', 'callback host must be a public DNS name')
  if port is None:
    port = 443
  if port not in ALLOWED_PORTS:
    raise EgressError('port', 'callback must use port 443')
  target = (u.path or '/') + (f'?{u.query}' if u.query else '')
  canonical = f'https://{host}{u.path or "/"}' + (f'?{u.query}' if u.query else '')
  return ParsedUrl(host, port, target, canonical)


# --- 2. Address --------------------------------------------------------------------------------------------------

def is_public_address(ip):
  """True only for a publicly routable unicast address."""
  if isinstance(ip, str):
    try:
      ip = ipaddress.ip_address(ip.split('%', 1)[0])
    except ValueError:
      return False
  if ip.version == 6 and ip.ipv4_mapped is not None:
    ip = ip.ipv4_mapped
  if ip.version == 4:
    return not any(ip in net for net in _BLOCKED)
  return ip in _GLOBAL_UNICAST_V6 and not any(ip in net for net in _BLOCKED_V6)


MAX_PINNED_ADDRESSES = 4


def resolve_public(host, port, resolver=None, check=None):
  """Resolve once; every answer must pass `check` (public addresses by default). Returns validated addresses to pin."""
  resolver = resolver or socket.getaddrinfo
  try:
    infos = resolver(host, port, type=socket.SOCK_STREAM)
  except (socket.gaierror, UnicodeError, OSError):
    raise EgressError('dns', 'name did not resolve') from None
  addrs = []
  for info in infos:
    addr = info[4][0]
    if addr not in addrs:
      addrs.append(addr)
  if not addrs:
    raise EgressError('dns', 'name did not resolve')
  allow = is_public_address if check is None else check
  for addr in addrs:
    if not allow(addr):
      raise EgressError('blocked_address', 'callback host resolves to a non-public address')
  return addrs[:MAX_PINNED_ADDRESSES]


# --- 3. Pinned HTTPS exchange --------------------------------------------------------------------------------------

def default_tls_context():
  ctx = ssl.create_default_context()
  ctx.minimum_version = ssl.TLSVersion.TLSv1_2
  if not ctx.cert_store_stats().get('x509_ca'):         # no system store (some bundled Pythons): use certifi if present
    try:
      import certifi
      ctx.load_verify_locations(cafile=certifi.where())
    except (ImportError, OSError):
      pass
  return ctx


MAX_HEAD_BYTES = 16384
READ_CHUNK = 8192


def _left(deadline):
  left = deadline - time.monotonic()
  if left <= 0:
    raise EgressError('timeout')
  return left


MAX_RESOLVER_THREADS = 8
_RESOLVER_SLOTS = threading.BoundedSemaphore(MAX_RESOLVER_THREADS)


def _resolve_bounded(host, port, resolver, deadline, check=None):
  """Name resolution has no timeout of its own, so it runs in a helper thread that the deadline can abandon.

  An abandoned helper keeps running until the resolver returns, so the number of helpers is bounded process-wide:
  a permit is taken before a helper starts and given back only when that helper exits, not when its caller gives up.
  During a long resolver stall further calls fail fast ('resolver_busy') instead of piling up threads.
  """
  if not _RESOLVER_SLOTS.acquire(timeout=min(0.5, _left(deadline))):
    raise EgressError('resolver_busy', 'too many name lookups in flight')
  box = {}

  def run():
    try:
      box['ips'] = resolve_public(host, port, resolver) if check is None else resolve_public(host, port, resolver, check)
    except BaseException as exc:  # noqa: BLE001 - handed back to the caller's thread
      box['err'] = exc
    finally:
      _RESOLVER_SLOTS.release()

  try:
    t = threading.Thread(target=run, name='lyra-egress-resolve', daemon=True)
    t.start()
  except BaseException:
    _RESOLVER_SLOTS.release()
    raise
  t.join(_left(deadline))
  if t.is_alive():
    raise EgressError('timeout', 'name resolution')
  if 'err' in box:
    raise box['err']
  return box['ips']


def _connect(ips, port, deadline, connect_timeout):
  """Dial the validated addresses in order; a dead first address must not hide a working one."""
  last = None
  for ip in ips:
    try:
      return socket.create_connection((ip, port), min(connect_timeout, _left(deadline)))
    except OSError as exc:
      last = exc
  raise last or OSError('no address to connect to')


class _Reader:
  """Buffered reads from the TLS socket; every recv gets only the time left before the deadline."""

  def __init__(self, sock, deadline):
    self.sock, self.deadline, self.buf = sock, deadline, b''

  def _fill(self):
    self.sock.settimeout(_left(self.deadline))
    try:
      data = self.sock.recv(READ_CHUNK)
    except (ConnectionError, ssl.SSLEOFError, ssl.SSLZeroReturnError):
      data = b''
    self.buf += data
    return bool(data)

  def until(self, marker, limit):
    while marker not in self.buf:
      if len(self.buf) > limit or not self._fill():
        raise EgressError('protocol_error', 'response head')
    head, _, self.buf = self.buf.partition(marker)
    if len(head) > limit:
      raise EgressError('protocol_error', 'response head too large')
    return head

  def take(self, n):
    """Up to n bytes (fewer only at end of stream)."""
    while len(self.buf) < n and self._fill():
      pass
    out, self.buf = self.buf[:n], self.buf[n:]
    return out

  def rest(self, limit):
    while len(self.buf) <= limit and self._fill():
      pass
    out, self.buf = self.buf[:limit + 1], b''
    return out


def _read_response(reader, cap):
  """Status and at most cap body bytes: Content-Length, chunked or until close. Redirects are never followed."""
  while True:
    head = reader.until(b'\r\n\r\n', MAX_HEAD_BYTES).decode('iso-8859-1')
    lines = head.split('\r\n')
    parts = lines[0].split(' ', 2)
    if len(parts) < 2 or not parts[0].startswith('HTTP/1.') or not parts[1].isdigit() or len(parts[1]) != 3:
      raise EgressError('protocol_error', 'status line')
    status = int(parts[1])
    if status < 200 and status != 101:
      continue                                              # 1xx interim response: the real one follows
    break
  headers = {}
  for line in lines[1:]:
    name, sep, value = line.partition(':')
    if not sep or not name or name != name.strip():
      raise EgressError('protocol_error', 'header line')
    headers[name.lower()] = value.strip()
  if status in (101, 204, 304):
    return status, b'', False
  if 'chunked' in headers.get('transfer-encoding', '').lower():
    body = b''
    while len(body) <= cap:
      size_line = reader.until(b'\r\n', 128).split(b';', 1)[0].strip()
      try:
        size = int(size_line, 16)
      except ValueError:
        raise EgressError('protocol_error', 'chunk size') from None
      if size == 0:
        break
      while size and len(body) <= cap:
        got = reader.take(min(size, cap + 1 - len(body)))
        if not got:
          raise EgressError('protocol_error', 'truncated chunk')
        body += got
        size -= len(got)
      if size:
        break                                               # cap reached inside a chunk
      reader.take(2)
  elif headers.get('content-length', '').isdigit() and len(headers['content-length']) <= 12:
    body = reader.take(min(int(headers['content-length']), cap + 1))
  else:
    body = reader.rest(cap)
  return status, body[:cap], len(body) > cap


def post_json(url, body, headers, *, connect_timeout=5.0, total_timeout=15.0, max_response=4096, resolver=None,
              ssl_context=None):
  """POST body (bytes) to a validated callback URL. One deadline covers every phase. Returns EgressResult or raises
  EgressError; redirects are returned as ordinary responses, never followed."""
  deadline = time.monotonic() + total_timeout
  parsed = parse_callback_url(url)
  hdrs = {'Host': parsed.host if parsed.port == 443 else f'{parsed.host}:{parsed.port}',
          'Content-Type': 'application/json', 'User-Agent': USER_AGENT, 'Accept': 'application/json',
          'Connection': 'close', 'Content-Length': str(len(body))}
  hdrs.update(headers or {})
  if any(ch in f'{k}{v}' for k, v in hdrs.items() for ch in '\r\n'):
    raise EgressError('invalid_header')
  request = (f'POST {parsed.target} HTTP/1.1\r\n' + ''.join(f'{k}: {v}\r\n' for k, v in hdrs.items())
             + '\r\n').encode('ascii') + body
  sock = tls = None
  try:
    ips = _resolve_bounded(parsed.host, parsed.port, resolver, deadline)
    sock = _connect(ips, parsed.port, deadline, connect_timeout)
    sock.settimeout(_left(deadline))
    tls = (ssl_context or default_tls_context()).wrap_socket(sock, server_hostname=parsed.host,
                                                             do_handshake_on_connect=False)
    sock = None
    tls.settimeout(_left(deadline))
    tls.do_handshake()
    tls.settimeout(_left(deadline))
    tls.sendall(request)
    status, data, truncated = _read_response(_Reader(tls, deadline), max_response)
    return EgressResult(status, data, truncated)
  except EgressError:
    raise
  except (socket.timeout, TimeoutError):
    raise EgressError('timeout') from None
  except ssl.SSLError as exc:
    raise EgressError('timeout' if 'timed out' in str(exc) else 'tls_error', type(exc).__name__) from None
  except (OSError, ValueError) as exc:
    raise EgressError('unreachable', type(exc).__name__) from None
  finally:
    for s in (tls, sock):
      if s is not None:
        try:
          s.close()
        except OSError:
          pass


# --- Standard Webhooks signing -------------------------------------------------------------------------------------

def parse_secret(secret):
  """Decode a whsec_ signing secret; ValueError unless the base64 body is strict and 24-64 bytes."""
  if not isinstance(secret, str) or not secret.startswith('whsec_') or len(secret) > 200:
    raise ValueError('secret must start with whsec_')
  raw = base64.b64decode(secret[len('whsec_'):], validate=True)
  if not 24 <= len(raw) <= 64:
    raise ValueError('secret must decode to 24-64 bytes')
  return raw


def webhook_signature(key, msg_id, timestamp, body):
  mac = hmac.new(key, f'{msg_id}.{timestamp}.'.encode('ascii') + body, hashlib.sha256).digest()
  return 'v1,' + base64.b64encode(mac).decode('ascii')


def webhook_headers(keys, msg_id, timestamp, body, subscription_id):
  """Standard Webhooks headers; several keys give a space-separated list (secret rotation window)."""
  return {
    'webhook-id': msg_id,
    'webhook-timestamp': str(int(timestamp)),
    'webhook-signature': ' '.join(webhook_signature(k, msg_id, int(timestamp), body) for k in keys),
    'X-MCP-Subscription-Id': subscription_id,
  }
