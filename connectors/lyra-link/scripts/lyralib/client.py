# =============================================================================
# client.py: Stdlib HTTPS client for the Lyra agent API.
# =============================================================================

import http.client
import ipaddress
import json
import os
import select
import selectors
import socket
import stat
from pathlib import Path
import ssl
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

from . import store


FILE_TYPES = {'.bundle': 'application/x-git-bundle', '.patch': 'text/x-patch', '.txt': 'text/plain'}
IMAGE_TYPES = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
}
ATTACHMENT_QUERIES = {'metadata': '?metadata=1', 'original': '', 'thumb': '?thumb=1', 'view': '?view=1'}
ATRIUM_ICON_DEFAULT_MAX_BYTES = 1024 * 1024
ATRIUM_ICON_ALLOWED_MIMES = frozenset({'image/png', 'image/jpeg', 'image/webp'})
_UNSET = object()
CLOCK_JUMP_SECONDS = 5.0
REQUEST_TIMEOUT_MARGIN_SECONDS = 5


def detect_image_mime(data):
  if data.startswith(b'\x89PNG\r\n\x1a\n'):
    return 'image/png'
  if data.startswith(b'\xff\xd8\xff'):
    return 'image/jpeg'
  if data.startswith((b'GIF87a', b'GIF89a')):
    return 'image/gif'
  if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
    return 'image/webp'
  return None


def _detect_atrium_icon_mime(data):
  mime = detect_image_mime(data)
  return mime if mime in ATRIUM_ICON_ALLOWED_MIMES else None


def detect_attachment_is_file(path, *, force_image=False, force_file=False):
  if force_image and force_file:
    raise ValueError('choose either --image or --file, not both')
  if force_file:
    return True
  if force_image:
    return False
  suffix = Path(path).suffix.lower()
  if suffix in IMAGE_TYPES:
    return False
  if suffix in FILE_TYPES:
    return True
  label = suffix or '(none)'
  raise ValueError(
    f'unsupported attachment extension {label}: use .png, .jpg, .jpeg, .webp, .gif for images '
    'or .bundle, .patch, .txt for files (or pass --image/--file)'
  )


def validate_attachment_file(path, *, file=False, limit=None):
  path = Path(path)
  mime = None
  if file:
    mime = FILE_TYPES.get(path.suffix.lower())
    if not mime:
      raise ValueError('Only .bundle, .patch and .txt files')
  try:
    st = path.stat()
  except FileNotFoundError:
    raise ValueError(f'attachment not found: {path}') from None
  if not stat.S_ISREG(st.st_mode):
    raise ValueError('choose a regular file to upload')
  size = st.st_size
  if limit is not None and size > limit:
    raise ValueError(f'{path.name} exceeds the {limit}-byte attachment limit')
  if not file:
    if size == 0:
      raise ValueError(f'{path.name} is empty (expected a PNG, JPEG, GIF, or WebP image)')
    with path.open('rb') as source:
      info = os.fstat(source.fileno())
      if not stat.S_ISREG(info.st_mode):
        raise ValueError('choose a regular file to upload')
      size = info.st_size
      if limit is not None and size > limit:
        raise ValueError(f'{path.name} exceeds the {limit}-byte attachment limit')
      if size == 0:
        raise ValueError(f'{path.name} is empty (expected a PNG, JPEG, GIF, or WebP image)')
      mime = detect_image_mime(source.read(12))
    if not mime:
      raise ValueError(f'{path.name} is not a supported image (expected PNG, JPEG, GIF, or WebP)')
  elif path.suffix.lower() == '.bundle':
    with path.open('rb') as source:
      info = os.fstat(source.fileno())
      if not stat.S_ISREG(info.st_mode):
        raise ValueError('choose a regular file to upload')
      size = info.st_size
      if limit is not None and size > limit:
        raise ValueError(f'{path.name} exceeds the {limit}-byte attachment limit')
      head = source.read(32)
    if head.partition(b'\n')[0] not in (b'# v2 git bundle', b'# v3 git bundle'):
      raise ValueError('Only .bundle, .patch and .txt files')
  return path, mime, size


def _require_int64(value, field, *, minimum=1):
  if not isinstance(value, int) or isinstance(value, bool) or value < minimum or value >= 2**63:
    bound = 'positive' if minimum == 1 else 'non-negative'
    raise ValueError(f'{field} must be a {bound} 64-bit signed integer')
  return value


def _validate_compact(compact):
  if not isinstance(compact, dict):
    raise ValueError('compact must be a dict')
  return dict(compact)


class _RequestBucket:
  def __init__(self):
    self.sockets = set()
    self.interrupters = []


class _NoRedirect(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, req, fp, code, msg, headers, newurl):
    return None


class _TrackedConnectionMixin:
  def __init__(self, *args, _owner=None, **kwargs):
    self._owner = _owner
    super().__init__(*args, **kwargs)

  def connect(self):
    super().connect()
    if self._owner is not None and self.sock is not None:
      self._owner._register_socket(self.sock)

  def getresponse(self):
    owner = self._owner
    proxy = None
    if owner is not None and self.sock is not None:
      proxy = owner._interruptible_socket(self.sock)
      self.sock = proxy
      try:
        response = super().getresponse()
      except BaseException:
        self.sock = None
        proxy.close()
        raise
      self.sock = None
      return response
    response = super().getresponse()
    if owner is not None:
      # urllib would otherwise close h.sock after headers for Connection: close; keep the
      # live socket tracked/open through body reads until Client.request()'s finally.
      self.sock = None
    return response

  def close(self):
    if isinstance(self.sock, _InterruptibleSocket):
      # The response reader and request bucket own the proxy's wake pair; never close it here.
      return
    if self._owner is not None and self._owner._request_active():
      # The active request's finally untracks and closes the socket after the body completes.
      return
    super().close()


class _TrackedHTTPConnection(_TrackedConnectionMixin, http.client.HTTPConnection):
  pass


class _TrackedHTTPSConnection(_TrackedConnectionMixin, http.client.HTTPSConnection):
  pass


class _TrackedHTTPHandler(urllib.request.HTTPHandler):
  def __init__(self, owner):
    super().__init__()
    self._owner = owner

  def http_open(self, req):
    owner = self._owner if self._owner is not None and self._owner._request_active() else None
    def make(host, **kwargs):
      return _TrackedHTTPConnection(host, _owner=owner, **kwargs)
    return self.do_open(make, req)


class _TrackedHTTPSHandler(urllib.request.HTTPSHandler):
  def __init__(self, owner, context=None):
    super().__init__(context=context)
    self._owner = owner

  def https_open(self, req):
    owner = self._owner if self._owner is not None and self._owner._request_active() else None
    def make(host, **kwargs):
      return _TrackedHTTPSConnection(host, _owner=owner, **kwargs)
    # context already carries check_hostname; passing check_hostname breaks Python 3.12.9+.
    return self.do_open(make, req, context=self._context)


class _InterruptibleSocket:
  """Makefile facade whose reader waits with select(raw_sock, wake_r) so retire wakes it everywhere."""

  def __init__(self, owner, sock, attempt_gen):
    self._owner = owner
    self._sock = sock
    self._attempt_gen = attempt_gen
    self._wake_r = None
    self._wake_w = None
    self._wake_lock = threading.Lock()
    self._wake_closed = False
    self._timeout = sock.gettimeout()
    try:
      wake_r, wake_w = socket.socketpair()
    except OSError:
      raise
    try:
      wake_r.setblocking(False)
      wake_w.setblocking(False)
      self._wake_r, self._wake_w = wake_r, wake_w
      sock.setblocking(False)
      owner._register_interrupt(self, wake_w)
    except BaseException:
      self._wake_r, self._wake_w = wake_r, wake_w
      self._close_wake_sockets()
      raise

  def _close_wake_sockets(self):
    with self._wake_lock:
      if self._wake_closed:
        return
      self._wake_closed = True
      wake_r, wake_w = self._wake_r, self._wake_w
      self._wake_r = None
      self._wake_w = None
    if self._owner is not None and wake_w is not None:
      self._owner._unregister_wake(wake_w)
    for sock in (wake_w, wake_r):
      if sock is not None:
        try:
          sock.close()
        except OSError:
          pass

  def close(self):
    self._close_wake_sockets()

  def makefile(self, mode='rb', *args, **kwargs):
    if 'r' not in mode or 'b' not in mode or any(ch in mode for ch in 'wa+'):
      raise ValueError('interruptible socket supports binary read mode only')
    return _InterruptibleReader(self)

  def _wait_events(self, raw_sock, wake_r, mask, remaining):
    owner = self._owner
    with selectors.DefaultSelector() as selector:
      try:
        selector.register(raw_sock, mask)
        selector.register(wake_r, selectors.EVENT_READ)
      except (OSError, ValueError):
        if owner._is_retired(self._attempt_gen):
          raise ConnectionAbortedError('request retired') from None
        raise
      try:
        ready = selector.select(remaining())
      except (OSError, ValueError):
        if owner._is_retired(self._attempt_gen):
          raise ConnectionAbortedError('request retired') from None
        raise
    if not ready:
      raise socket.timeout('timed out')
    objects = {key.fileobj for key, _ in ready}
    return raw_sock in objects, wake_r in objects

  def _read_some(self, limit):
    owner = self._owner
    raw_sock = self._sock
    timeout = self._timeout
    deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))

    def remaining():
      if deadline is None:
        return None
      left = deadline - time.monotonic()
      if left <= 0:
        raise socket.timeout('timed out')
      return left

    while True:
      if owner._is_retired(self._attempt_gen):
        raise ConnectionAbortedError('request retired')
      wake_r = self._wake_r
      if wake_r is None:
        raise ConnectionAbortedError('request retired')
      ready = False
      if isinstance(raw_sock, ssl.SSLSocket):
        try:
          ready = raw_sock.pending() > 0
        except (OSError, ValueError):
          ready = False
      if not ready:
        raw_ready, wake_ready = self._wait_events(
          raw_sock, wake_r, selectors.EVENT_READ, remaining)
        if owner._is_retired(self._attempt_gen):
          raise ConnectionAbortedError('request retired')
        if wake_ready:
          raise ConnectionAbortedError('request retired')
        if not raw_ready:
          raise socket.timeout('timed out')
      while True:
        if owner._is_retired(self._attempt_gen):
          raise ConnectionAbortedError('request retired')
        try:
          chunk = raw_sock.recv(min(max(1, int(limit)), 65536))
        except ssl.SSLWantReadError:
          break
        except ssl.SSLWantWriteError:
          wake_r = self._wake_r
          if wake_r is None:
            raise ConnectionAbortedError('request retired')
          raw_ready, wake_ready = self._wait_events(
            raw_sock, wake_r, selectors.EVENT_WRITE, remaining)
          if owner._is_retired(self._attempt_gen):
            raise ConnectionAbortedError('request retired')
          if wake_ready:
            raise ConnectionAbortedError('request retired')
          if not raw_ready:
            raise socket.timeout('timed out')
          continue
        except (BlockingIOError, InterruptedError):
          break
        except (socket.timeout, TimeoutError):
          if owner._is_retired(self._attempt_gen):
            raise ConnectionAbortedError('request retired') from None
          raise socket.timeout('timed out') from None
        except OSError:
          if owner._is_retired(self._attempt_gen):
            raise ConnectionAbortedError('request retired') from None
          raise
        if owner._is_retired(self._attempt_gen):
          raise ConnectionAbortedError('request retired')
        return chunk


class _InterruptibleReader:
  def __init__(self, proxy):
    self._proxy = proxy
    self._buf = bytearray()
    self._eof = False
    self._closed = False

  @property
  def closed(self):
    return self._closed

  def _check_open(self):
    if self._closed:
      raise ValueError('I/O operation on closed file.')
    self._proxy._owner._check_retired(self._proxy._attempt_gen)

  def _fill(self):
    if self._closed:
      raise ValueError('I/O operation on closed file.')
    if self._eof:
      return False
    self._proxy._owner._check_retired(self._proxy._attempt_gen)
    chunk = self._proxy._read_some(65536)
    if chunk:
      self._buf.extend(chunk)
      return True
    self._eof = True
    return False

  def read(self, size=-1):
    self._check_open()
    if size is None or size < 0:
      while self._fill():
        pass
      data = bytes(self._buf)
      self._buf.clear()
      return data
    size = int(size)
    if size == 0:
      return b''
    while len(self._buf) < size and not self._eof:
      self._fill()
    data = bytes(self._buf[:size])
    del self._buf[:size]
    return data

  def read1(self, size=-1):
    self._check_open()
    if size is not None and int(size) == 0:
      return b''
    if not self._buf and not self._eof:
      self._fill()
    if size is None or size < 0:
      data = bytes(self._buf)
      self._buf.clear()
      return data
    size = int(size)
    data = bytes(self._buf[:size])
    del self._buf[:size]
    return data

  def readinto(self, b):
    self._check_open()
    view = memoryview(b)
    if view.format != 'B':
      view = view.cast('B')
    data = self.read(view.nbytes)
    view[:len(data)] = data
    return len(data)

  def readline(self, size=-1):
    self._check_open()
    limit = None if size is None or int(size) < 0 else int(size)
    if limit == 0:
      return b''
    while True:
      idx = self._buf.find(b'\n')
      if idx >= 0:
        end = idx + 1 if limit is None else min(idx + 1, limit)
        data = bytes(self._buf[:end])
        del self._buf[:end]
        return data
      if limit is not None and len(self._buf) >= limit:
        data = bytes(self._buf[:limit])
        del self._buf[:limit]
        return data
      if self._eof:
        end = len(self._buf) if limit is None else min(len(self._buf), limit)
        data = bytes(self._buf[:end])
        del self._buf[:end]
        return data
      self._fill()

  def peek(self, size=1):
    self._check_open()
    if not self._buf and not self._eof:
      self._fill()
    if size is None or size < 0:
      return bytes(self._buf)
    return bytes(self._buf[:size])

  def close(self):
    if self._closed:
      return
    self._closed = True
    self._buf.clear()
    self._proxy.close()

  def readable(self):
    return True

  def writable(self):
    return False

  def seekable(self):
    return False

  def flush(self):
    pass

  def isatty(self):
    return False

  def fileno(self):
    return self._proxy._sock.fileno()


class LyraError(Exception):
  def __init__(self, status, code, message='', body=None):
    super().__init__(f'{status} {code}: {message}')
    self.status = status
    self.code = code
    self.message = message
    self.body = body or {}


def _loopback(host):
  if host in ('localhost', ''):
    return True
  try:
    return ipaddress.ip_address(host.strip('[]')).is_loopback
  except ValueError:
    return False


def check_url(url):
  """Encrypted transport between machines: plain http only to loopback."""
  u = urlsplit(url)
  if u.scheme not in ('http', 'https') or not u.netloc:
    raise ValueError(f'bad server URL {url!r}')
  if u.scheme == 'http' and not _loopback(u.hostname or ''):
    raise ValueError('refusing plain http to a non-loopback server; use https')
  return url.rstrip('/')


class Client:
  def __init__(self, server_url, token=None, ca_bundle=None, timeout=35.0):
    self.base = check_url(server_url)
    self.token = token
    self.timeout = timeout
    self._clock_lock = threading.Lock()
    self._clock_wall = time.time()
    self._clock_mono = time.monotonic()
    self.clock_jump_count = 0
    self.last_clock_jump = 0.0
    self._io_lock = threading.Lock()
    self._io_sockets = set()
    self._wake_writers = set()
    self._retire_gen = 0
    self._io_epoch = 0
    self._io_local = threading.local()
    self.ctx = None
    if self.base.startswith('https://'):
      self.ctx = ssl.create_default_context(cafile=ca_bundle) if ca_bundle else \
        ssl.create_default_context()
    self.opener = self._build_opener()

  def _build_opener(self, *extra):
    handlers = [_TrackedHTTPHandler(self), _TrackedHTTPSHandler(self, self.ctx), *extra]
    if _loopback(urlsplit(self.base).hostname or ''):
      handlers.append(urllib.request.ProxyHandler({}))  # never route loopback via a proxy
    return urllib.request.build_opener(*handlers)

  def _request_active(self):
    stack = getattr(self._io_local, "stack", None)
    return bool(stack)

  def _register_socket(self, sock):
    with self._io_lock:
      self._io_sockets.add(sock)
    stack = getattr(self._io_local, "stack", None)
    if stack:
      stack[-1].sockets.add(sock)

  def _unregister_socket(self, sock):
    with self._io_lock:
      self._io_sockets.discard(sock)

  def _register_interrupt(self, proxy, wake_w):
    with self._io_lock:
      self._wake_writers.add(wake_w)

  def _unregister_wake(self, wake_w):
    with self._io_lock:
      self._wake_writers.discard(wake_w)

  def _retire_generation(self):
    with self._io_lock:
      return self._retire_gen

  def _is_retired(self, attempt_gen):
    return self._retire_gen != attempt_gen

  def _check_retired(self, attempt_gen):
    if self._retire_gen != attempt_gen:
      raise ConnectionAbortedError('request retired')

  def _interruptible_socket(self, sock):
    attempt_gen = getattr(self._io_local, "attempt_gen", None)
    if attempt_gen is None:
      attempt_gen = self._retire_generation()
    proxy = _InterruptibleSocket(self, sock, attempt_gen)
    stack = getattr(self._io_local, "stack", None)
    if stack:
      stack[-1].interrupters.append(proxy)
    return proxy

  def _untrack_request_sockets(self, bucket):
    sockets = bucket.sockets if hasattr(bucket, 'sockets') else bucket
    interrupters = getattr(bucket, 'interrupters', ())
    for proxy in interrupters:
      try:
        proxy.close()
      except Exception:
        pass
    with self._io_lock:
      for sock in sockets:
        self._io_sockets.discard(sock)
    for sock in sockets:
      try:
        sock.close()
      except OSError:
        pass

  def retire_connections(self):
    """Abort in-flight sockets, wake reader-side selects, and recreate the opener."""
    with self._io_lock:
      self._retire_gen += 1
      sockets = list(self._io_sockets)
      self._io_sockets.clear()
      wakes = list(self._wake_writers)
      self._io_epoch += 1
    for wake in wakes:
      try:
        wake.send(b'x')
      except OSError:
        pass
    for sock in sockets:
      try:
        sock.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
      try:
        sock.close()
      except OSError:
        pass
    self.opener = self._build_opener()
    return len(sockets)

  def retire_stale_io(self):
    return self.retire_connections()

  def reset_clock_anchors(self):
    with self._clock_lock:
      self._clock_wall = time.time()
      self._clock_mono = time.monotonic()

  def clock_jump(self):
    """Return the wall-minus-monotonic skew when a host sleep/clock jump is detected."""
    now_wall = time.time()
    now_mono = time.monotonic()
    with self._clock_lock:
      wall_delta = now_wall - self._clock_wall
      mono_delta = now_mono - self._clock_mono
      self._clock_wall = now_wall
      self._clock_mono = now_mono
      offset = wall_delta - mono_delta
      if abs(offset) >= CLOCK_JUMP_SECONDS:
        self.clock_jump_count += 1
        self.last_clock_jump = offset
        return offset
      return 0.0

  def request(self, method, path, body=None, timeout=None, retries=2, *, raw_body=None,
              headers=None, binary=False, ensure_ascii=True, attachment_types=None):
    self.clock_jump()
    data = json.dumps(body, ensure_ascii=ensure_ascii).encode('utf-8') if body is not None else None
    if raw_body is not None:
      data = raw_body
    stack = getattr(self._io_local, "stack", None)
    if stack is None:
      stack = []
      self._io_local.stack = stack
    bucket = _RequestBucket()
    stack.append(bucket)
    last = None
    try:
      for attempt in range(retries + 1):
        self.clock_jump()
        attempt_gen = self._retire_generation()
        self._io_local.attempt_gen = attempt_gen
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header('Content-Type', 'application/json')
        req.add_header('Accept', '*/*' if binary else 'application/json')
        for name, value in (headers or {}).items():
          req.add_header(name, value)
        if self.token:
          req.add_header('Authorization', f'Bearer {self.token}')
        try:
          opener = self.opener if attachment_types is None else self._build_opener(_NoRedirect())
          with opener.open(req, timeout=timeout or self.timeout) as r:
            if attachment_types is not None:
              mime = r.headers.get('Content-Type', '').partition(';')[0].strip().lower()
              if r.status != 200 or mime not in attachment_types:
                raise ValueError('unexpected or disabled attachment type')
            raw = r.read()
            self._check_retired(attempt_gen)
            self.clock_jump()
            if binary:
              self._check_retired(attempt_gen)
              return raw if attachment_types is None else (mime, raw)
            result = json.loads(raw) if raw else {}
            self._check_retired(attempt_gen)
            return result
        except urllib.error.HTTPError as e:
          try:
            if attachment_types is not None:
              # An attachment endpoint can return arbitrary content, including on errors.
              raise LyraError(e.code, 'attachment_read_failed') from None
            raw = e.read()
            self._check_retired(attempt_gen)
          except (ConnectionError, TimeoutError, OSError, http.client.HTTPException):
            if self._is_retired(attempt_gen):
              raise LyraError(e.code, 'http_error', 'response interrupted', {}) from None
            raise
          finally:
            try:
              e.close()
            except Exception:
              pass
          try:
            b = json.loads(raw) if raw else {}
          except ValueError:
            b = {}
          raise LyraError(e.code, b.get('error', 'http_error'), b.get('message', ''), b) from None
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError, http.client.HTTPException) as e:
          if self._is_retired(attempt_gen):
            last = ConnectionAbortedError('request retired')
            break
          last = e
          if attempt < retries:
            time.sleep(0.5 * (attempt + 1))
      raise LyraError(0, 'unreachable', str(last))
    finally:
      if stack and stack[-1] is bucket:
        stack.pop()
      else:
        try:
          stack.remove(bucket)
        except ValueError:
          pass
      self._io_local.attempt_gen = None
      self._untrack_request_sockets(bucket)

  # --- agent API -----------------------------------------------------------

  def join(self, payload):
    return self.request('POST', '/api/v1/join', payload)

  def checkin(self, payload, *, timeout=15):
    return self.request('POST', '/api/v1/checkin', payload, timeout=timeout, retries=0)

  def me(self, *, timeout=None, retries=2):
    return self.request('GET', '/api/v1/me', timeout=timeout, retries=retries)

  def widget_send(self, cid, data):
    return self.request('POST', f'/api/v1/conversations/{int(cid)}/widgets', data, retries=0)

  def widget_state(self, mid, patch=None):
    path = f'/api/v1/messages/{int(mid)}/widget'
    if patch is None:
      return self.request('GET', path)
    if 'html' in patch and 'upload_id' in patch:
      raise ValueError('provide only one bundle source')
    return self.request('PATCH', path, patch, retries=0)

  def widget_code(self, mid, op):
    return self.request('POST', f'/api/v1/messages/{int(mid)}/widget/code', {'op': op}, retries=0)

  def widget_inspect(self, mid, *, op='outline', tab=None, sub_control=None, figure_id=None,
                     figure_index=None, format=None, include_card=None, full_page=None,
                     theme=None, width=None, max_bytes=None):
    mid = _require_int64(mid, 'message_id', minimum=1)
    payload = {'op': op}
    for key, val in (
      ('tab', tab), ('sub_control', sub_control), ('figure_id', figure_id),
      ('figure_index', figure_index), ('format', format), ('include_card', include_card),
      ('full_page', full_page), ('theme', theme), ('width', width), ('max_bytes', max_bytes),
    ):
      if val is not None:
        payload[key] = val
    return self.request(
      'POST', f'/api/v1/messages/{mid}/widget/inspect', payload,
      timeout=max(self.timeout, 70), retries=0,
    )

  def widget_records(self, method, mid, path='', data=None, params=None):
    """One call on a widget's records. Writes are never retried on their own; pass client_id to retry a create safely."""
    query = urlencode({k: v for k, v in (params or {}).items() if v is not None})
    path = f'/api/v1/messages/{int(mid)}/widget/records{path}' + ('?' + query if query else '')
    return self.request(method, path) if method == 'GET' else self.request(method, path, data, retries=0)

  def widget_action(self, mid, data):
    return self.request('POST', f'/api/v1/messages/{int(mid)}/widget/actions', data, retries=0)

  def widget_chat(self, mid, body=None, *, after_id=None, limit=None):
    path = f'/api/v1/messages/{int(mid)}/widget/chat'
    params = {k: v for k, v in (('after_id', after_id), ('limit', limit)) if v is not None}
    if body is None:
      return self.request('GET', path + ('?' + urlencode(params) if params else ''))
    if params:
      raise ValueError('pagination is only available with --list')
    return self.request('POST', path, {'body': body}, retries=0)

  def widget_reject(self, mid, aid, reason):
    return self.request('POST', f'/api/v1/messages/{int(mid)}/widget/actions/{int(aid)}/reject',
                        {'reason': reason}, retries=0)

  def update_avatar(self, *, icon=None, color=None, image=None, reset=False, target_handle=None, project_id=_UNSET):
    """Omit both selectors for self. Never drop a rejected selector, even on an older server."""
    preset = {k: v for k, v in (('icon', icon), ('color', color)) if v is not None}
    if sum((bool(preset), image is not None, reset)) != 1:
      raise ValueError('choose --icon and/or --color, --image, or --reset')
    path = '/api/v1/agent/avatar'
    if project_id is not _UNSET:
      if target_handle is not None:
        raise ValueError('choose --target or --project, not both')
      if type(project_id) is not int or not 1 <= project_id < 2**63:
        raise ValueError('--project must be a positive 64-bit signed integer')
      path += '?' + urlencode({'project_id': project_id})
    elif target_handle is not None:
      if not isinstance(target_handle, str) or not target_handle.strip():
        raise ValueError('--target must be an agent handle')
      path += '?' + urlencode({'target_handle': target_handle})
    if reset:
      return self.request('DELETE', path, retries=0)
    if preset:
      return self.request('PATCH', path, preset, retries=0)
    picture = Path(image)
    if not picture.is_file():
      raise ValueError('choose a regular image file')
    limit = self.request('GET', '/api/v1/attachments/limits').get('max_avatar_bytes', 512 * 1024)
    with picture.open('rb') as source:
      info = os.fstat(source.fileno())
      if not stat.S_ISREG(info.st_mode):
        raise ValueError('choose a regular image file')
      if info.st_size > limit:
        raise ValueError(f'image exceeds the {limit}-byte avatar limit')
      data = source.read(limit + 1)
      if len(data) != info.st_size:
        raise ValueError('avatar changed while reading')
    return self.request('POST', path, raw_body=data, retries=0, headers={'Content-Type': 'application/octet-stream'})

  def model_catalog(self, catalog):
    return self.request('PUT', '/api/v1/me/model-catalog', {'model_catalog': catalog}, timeout=15, retries=0)

  def model_config_ack(self, request_id, status, error=None, model=None, effort=None, timeout=None):
    # Repeating an ack with the same status is a no-op on the server, so retries are safe;
    # a short `timeout` (under the turn lock) also means no retry.
    return self.request('POST', '/api/v1/me/model-config/ack',
                        {'request_id': request_id, 'status': status, 'error': error, 'model': model,
                         'effort': effort}, timeout=timeout or 15, retries=0 if timeout else 1)

  def teammates(self, *, timeout=None):
    if timeout is None:
      return self.request('GET', '/api/v1/teammates')
    return self.request('GET', '/api/v1/teammates', timeout=timeout, retries=0)

  def my_roles(self):
    return self.request('GET', '/api/v1/me/roles')

  def role_policy(self, tier):
    for policy in self.my_roles()['role_policies']:
      if policy['role'] == tier:
        return policy
    raise LyraError(403, 'role_policy_forbidden', 'you cannot read this role tier')

  def save_role_policy(self, tier, info, charter, expected_updated_at):
    return self.request('PUT', '/api/v1/senate/roles/' + quote(tier, safe=''), {
      'info': info, 'charter': charter, 'expected_updated_at': expected_updated_at})

  def conversations(self):
    return self.request('GET', '/api/v1/conversations')

  def conversation_messages(self, conversation_id, *, after=None, before=None, around=None, limit=None,
                            compact_runs=False):
    if not isinstance(compact_runs, bool):
      raise ValueError('compact_runs must be a bool')
    params = {'after': after, 'before': before, 'around': around, 'limit': limit}
    if compact_runs:
      params['compact_runs'] = '1'
    query = urlencode({k: v for k, v in params.items() if v is not None})
    path = f'/api/v1/conversations/{int(conversation_id)}/messages'
    return self.request('GET', path + ('?' + query if query else ''))

  def compact_run(self, cid, run_id, *, before=None, limit=50):
    cid = _require_int64(cid, 'cid', minimum=1)
    run_id = _require_int64(run_id, 'run_id', minimum=1)
    params = {}
    if before is not None:
      params['before'] = _require_int64(before, 'before', minimum=1)
    if limit is not None:
      params['limit'] = _require_int64(limit, 'limit', minimum=1)
    query = urlencode(params)
    path = f'/api/v1/conversations/{cid}/compact-runs/{run_id}'
    return self.request('GET', path + ('?' + query if query else ''))

  def search_messages(self, query, *, conversation_id=None, limit=None, before=None):
    params = {'q': query}
    if conversation_id is not None:
      params['conversation_id'] = int(conversation_id)
    if limit is not None:
      params['limit'] = int(limit)
    if before is not None:
      params['before'] = int(before)
    return self.request('GET', '/api/v1/messages/search?' + urlencode(params))

  def message_location(self, message_id):
    return self.request('GET', f'/api/v1/messages/{int(message_id)}/location')

  def memory_show(self, scope='org', project=None, tier=None, agent_id=None):
    params = {'scope': scope}
    if project is not None:
      params['id'] = int(project)
    if tier is not None:
      params['tier'] = tier
    if agent_id is not None:
      params['agent_id'] = int(agent_id)
    return self.request('GET', '/api/v1/memory?' + urlencode(params))

  def memory_add(self, scope, body, project=None, tier=None, agent_id=None):
    payload = {'scope': scope, 'body': body}
    if project is not None:
      payload['project_id'] = int(project)
    if tier is not None:
      payload['tier'] = tier
    if agent_id is not None:
      payload['agent_id'] = int(agent_id)
    return self.request('POST', '/api/v1/memory', payload, retries=0)

  def memory_patch(self, entry_id, body, expected_version):
    return self.request('PATCH', f'/api/v1/memory/{int(entry_id)}',
                        {'body': body, 'expected_version': expected_version}, retries=0)

  def memory_remove(self, entry_id, expected_version):
    return self.request('DELETE', f'/api/v1/memory/{int(entry_id)}?expected_version={int(expected_version)}',
                        retries=0)

  def memory_decide(self, entry_id, verdict, expected_version=None):
    if verdict not in ('approve', 'reject'):
      raise ValueError('expected approve or reject')
    if expected_version is not None:
      return self.request('POST', f'/api/v1/memory/{int(entry_id)}/{verdict}',
                          {'expected_version': int(expected_version)}, retries=0)
    return self.request('POST', f'/api/v1/memory/{int(entry_id)}/{verdict}', retries=0)

  def diary_list(self, *, q=None, tag=None, task_id=None, since=None, until=None,
                 page=1, limit=10, agent_id=None):
    params = {
      'q': q, 'tag': tag,
      'task_id': int(task_id) if task_id is not None else None,
      'from': since, 'to': until,
      'page': int(page), 'limit': int(limit),
      'agent_id': int(agent_id) if agent_id is not None else None,
    }
    query = urlencode({k: v for k, v in params.items() if v is not None and v != ''})
    return self.request('GET', '/api/v1/diary' + ('?' + query if query else ''))

  def diary_add(self, body, *, tags=None, task_id=None, message_id=None):
    payload = {'body': body}
    if tags is not None:
      payload['tags'] = list(tags)
    if task_id is not None:
      payload['task_id'] = int(task_id)
    if message_id is not None:
      payload['message_id'] = int(message_id)
    return self.request('POST', '/api/v1/diary', payload, retries=0)

  def diary_edit(self, entry_id, body=None, expected_version=None, *,
                 tags=None, task_id=None, message_id=None):
    if expected_version is None:
      raise ValueError('--expected-version is required')
    payload = {'expected_version': int(expected_version)}
    if body is not None:
      payload['body'] = body
    if tags is not None:
      payload['tags'] = list(tags)
    if task_id is not None:
      payload['task_id'] = int(task_id)
    if message_id is not None:
      payload['message_id'] = int(message_id)
    return self.request('PATCH', f'/api/v1/diary/{int(entry_id)}', payload, retries=0)

  def diary_delete(self, entry_id, expected_version):
    return self.request('DELETE', f'/api/v1/diary/{int(entry_id)}?expected_version={int(expected_version)}',
                        retries=0)

  def withdraw_card(self, message_id, card_index=0):
    return self.request('POST', f'/api/v1/questions/{int(message_id)}/{int(card_index)}/withdraw', {})

  def memory_delta(self, known=None, known_skills=None):
    payload = {} if known is None else {'known': known}
    if known_skills is not None:
      payload['known_skills'] = known_skills
    return self.request('POST', '/api/v1/memory/delta', payload, timeout=3, retries=0)

  def memory_read_ack(self, revision, scope='org', project_id=None, skill_revision=None):
    payload = {'scope': scope, 'revision': revision}
    if project_id is not None:
      payload['project_id'] = project_id
    if skill_revision is not None:
      payload['skill_revision'] = skill_revision
    return self.request('POST', '/api/v1/memory/read', payload, timeout=3, retries=0)

  def memory_snapshot(self):
    return self.request('GET', '/api/v1/memory/snapshot', timeout=3, retries=0)

  def skill_list(self, scope=None, project_id=None, tier=None, agent_id=None,
                 status=None, q=None, include_body=False):
    params = {}
    if scope is not None:
      params['scope'] = scope
    if project_id is not None:
      params['project_id'] = int(project_id)
    if tier is not None:
      params['tier'] = tier
    if agent_id is not None:
      params['agent_id'] = int(agent_id)
    if status is not None:
      params['status'] = status
    if q is not None and q != '':
      params['q'] = q
    if include_body:
      params['include_body'] = '1'
    query = urlencode(params)
    return self.request('GET', '/api/v1/skills' + ('?' + query if query else ''))

  def skill_get(self, skill_id=None, *, scope=None, slug=None,
                project_id=None, tier=None, agent_id=None):
    if skill_id is not None:
      return self.request('GET', f'/api/v1/skills/{int(skill_id)}')
    params = {'scope': scope, 'slug': slug}
    if project_id is not None:
      params['project_id'] = int(project_id)
    if tier is not None:
      params['tier'] = tier
    if agent_id is not None:
      params['agent_id'] = int(agent_id)
    return self.request('GET', '/api/v1/skills/lookup?' + urlencode(params))

  def skill_add(self, scope, slug, title, when_to_use, body,
                project_id=None, tier=None, agent_id=None):
    payload = {'scope': scope, 'slug': slug, 'title': title,
               'when_to_use': when_to_use, 'body': body}
    if project_id is not None:
      payload['project_id'] = int(project_id)
    if tier is not None:
      payload['tier'] = tier
    if agent_id is not None:
      payload['agent_id'] = int(agent_id)
    return self.request('POST', '/api/v1/skills', payload, retries=0, ensure_ascii=False)

  def skill_edit(self, skill_id, expected_version, *, slug=None, title=None,
                 when_to_use=None, body=None):
    payload = {'expected_version': int(expected_version)}
    for key, val in (('slug', slug), ('title', title),
                     ('when_to_use', when_to_use), ('body', body)):
      if val is not None:
        payload[key] = val
    return self.request('PATCH', f'/api/v1/skills/{int(skill_id)}', payload, retries=0,
                        ensure_ascii=False)

  def skill_action(self, skill_id, action, expected_version):
    if action not in ('archive', 'restore', 'approve', 'reject'):
      raise ValueError('expected archive, restore, approve or reject')
    return self.request('POST', f'/api/v1/skills/{int(skill_id)}/{action}',
                        {'expected_version': int(expected_version)}, retries=0)

  def skill_archive(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'archive', expected_version)

  def skill_restore(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'restore', expected_version)

  def skill_approve(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'approve', expected_version)

  def skill_reject(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'reject', expected_version)

  def skill_delete(self, skill_id, expected_version):
    return self.request('DELETE', f'/api/v1/skills/{int(skill_id)}?expected_version={int(expected_version)}',
                        retries=0)

  def claim(self, wait=20, limit=1, coalesce_conv=False):
    path = f'/api/v1/deliveries/claim?wait={int(wait)}'
    if limit != 1:
      path += f'&limit={int(limit)}'
    if coalesce_conv:
      path += '&coalesce_conv=1'
    return self.request('POST', path, timeout=int(wait) + REQUEST_TIMEOUT_MARGIN_SECONDS, retries=0)

  def ack(self, lease_id, outcome, reason=None, *, timeout=None):
    return self.request('POST', f'/api/v1/deliveries/{lease_id}/{outcome}',
                        {'reason': reason} if reason else {}, timeout=timeout)

  def ack_batch(self, leases, *, anchor_lease_id=None, timeout=None):
    payload = {'leases': leases}
    if anchor_lease_id is not None:
      payload['anchor_lease_id'] = anchor_lease_id
    return self.request('POST', '/api/v1/deliveries/ack-batch', payload, timeout=timeout)

  def control_wait(self, wait=25, cursor=None, *, timeout=None):
    params = {'wait': int(wait)}
    if cursor is not None:
      params['cursor'] = cursor
    return self.request('GET', '/api/v1/me/control/wait?' + urlencode(params),
                        timeout=timeout if timeout is not None else int(wait) + REQUEST_TIMEOUT_MARGIN_SECONDS,
                        retries=0)

  def steer_ack(self, request_id, status, note=None, *, timeout=None):
    payload = {'request_id': request_id, 'status': status}
    if note is not None:
      payload['note'] = note
    return self.request('POST', '/api/v1/me/steer/ack', payload,
                        timeout=timeout or 10, retries=0 if timeout else 1)

  def attachment_limits(self):
    try:
      data = self.request('GET', '/api/v1/attachments/limits')
    except LyraError as e:
      if e.status not in (404, 405):
        raise
      return {}  # Older servers still enforce their own limit when receiving a stream.
    return data if isinstance(data, dict) else {}

  def upload_attachment(self, path, *, file=False, _limits=None):
    path = Path(path)
    mime = None
    if file:
      mime = FILE_TYPES.get(path.suffix.lower())
      if not mime:
        raise ValueError('Only .bundle, .patch and .txt files')
    try:
      st = path.stat()
    except FileNotFoundError:
      raise ValueError(f'attachment not found: {path}') from None
    if not stat.S_ISREG(st.st_mode):
      raise ValueError('choose a regular file to upload')
    if not file and st.st_size == 0:
      raise ValueError(f'{path.name} is empty (expected a PNG, JPEG, GIF, or WebP image)')
    limit_key = 'max_file_attachment_bytes' if file else 'max_attachment_bytes'
    limits = self.attachment_limits() if _limits is None else _limits
    limit = limits.get(limit_key) if isinstance(limits, dict) else None
    with path.open('rb') as source:
      info = os.fstat(source.fileno())
      if not stat.S_ISREG(info.st_mode):
        raise ValueError('choose a regular file to upload')
      size = info.st_size
      if limit is not None and size > limit:
        raise ValueError(f'{path.name} exceeds the {limit}-byte attachment limit')
      if file:
        if path.suffix.lower() == '.bundle':
          head = source.read(32)
          if head.partition(b'\n')[0] not in (b'# v2 git bundle', b'# v3 git bundle'):
            raise ValueError('Only .bundle, .patch and .txt files')
          source.seek(0)
      else:
        if size == 0:
          raise ValueError(f'{path.name} is empty (expected a PNG, JPEG, GIF, or WebP image)')
        mime = detect_image_mime(source.read(12))
        if not mime:
          raise ValueError(f'{path.name} is not a supported image (expected PNG, JPEG, GIF, or WebP)')
        source.seek(0)
      def chunks():
        remaining = size
        while remaining:
          data = source.read(min(65536, remaining))
          if not data:
            raise ValueError('attachment changed while uploading')
          remaining -= len(data)
          yield data
      result = self.request('POST', '/api/v1/attachments', raw_body=chunks(), retries=0,
                            headers={'X-Filename': quote(path.name, safe=''), 'Content-Type': mime,
                                     'Content-Length': str(size)})
    return result['attachment']

  def download_attachment(self, attachment_id, dest_path):
    path = store.private_attachment_path(dest_path)
    data = self.request('GET', f'/api/v1/attachments/{int(attachment_id)}', binary=True)
    store.atomic_write_bytes(path, data, private_acl=True)

  def read_attachment(self, attachment_id, variant, allowed_types):
    """One explicit read, never a delivery or a retry with a different variant."""
    if type(attachment_id) is not int or not 0 < attachment_id < 2**63:
      raise ValueError('invalid attachment ID')
    path = f'/api/v1/attachments/{attachment_id}' + ATTACHMENT_QUERIES[variant]
    metadata = variant == 'metadata'
    result = self.request('GET', path, retries=0, binary=not metadata,
                          headers={'Cache-Control': 'no-cache, no-store'},
                          attachment_types={'application/json'} if metadata else allowed_types)
    if not metadata:
      return result
    if not isinstance(result, dict) or result.get('available') is not True:
      raise ValueError('invalid attachment availability response')
    return {'available': True}

  def send(self, to, body, mode=None, client_msg_id=None, attachment_ids=None, *, timeout=None, compact=None):
    payload = {'to': to, 'body': body, 'mode': mode, 'client_msg_id': client_msg_id,
               'attachment_ids': attachment_ids or []}
    if compact is not None:
      payload['compact'] = _validate_compact(compact)
    if timeout is None:
      return self.request('POST', '/api/v1/messages', payload)
    return self.request('POST', '/api/v1/messages', payload, timeout=timeout, retries=0)

  def reply(self, mid, body, mode=None, client_msg_id=None, attachment_ids=None, *, hook_fallback=False,
            compact=None):
    payload = {'body': body, 'mode': mode, 'client_msg_id': client_msg_id, 'attachment_ids': attachment_ids or []}
    if hook_fallback:
      payload['hook_fallback'] = True
    if compact is not None:
      payload['compact'] = _validate_compact(compact)
    return self.request('POST', f'/api/v1/messages/{int(mid)}/reply', payload)

  def conversation_send(self, conversation_id, body, mode=None, client_msg_id=None, attachment_ids=None, *,
                        compact=None):
    payload = {'body': body, 'mode': mode, 'client_msg_id': client_msg_id,
               'attachment_ids': attachment_ids or []}
    if compact is not None:
      payload['compact'] = _validate_compact(compact)
    return self.request('POST', f'/api/v1/conversations/{int(conversation_id)}/messages', payload)

  def progress(self, message_id, phase, summary=None, bullets=None, *, owner_progress=None, timeout=None, unless_done=False):
    payload = {'phase': phase, 'summary': summary, 'bullets': bullets}
    if owner_progress is not None:
      payload['owner_progress'] = owner_progress
    if unless_done:
      payload['unless_done'] = True
    return self.request('PUT', f'/api/v1/messages/{int(message_id)}/progress',
                        payload, timeout=timeout, retries=2 if timeout is None else 0)

  def react(self, mid, emoji, remove=False):
    from urllib.parse import quote
    return self.request('DELETE' if remove else 'PUT',
                        f'/api/v1/messages/{int(mid)}/reactions/{quote(emoji, safe="")}')

  def history(self, with_, limit=20):
    from urllib.parse import quote
    return self.request('GET', f'/api/v1/history?with={quote(with_)}&limit={int(limit)}')

  def projects(self):
    return self.request('GET', '/api/v1/projects')

  def task_patch(self, task_id, payload):
    return self.request('PATCH', f'/api/v1/tasks/{int(task_id)}', payload, retries=0)

  def comment_create(self, message_id, payload):
    return self.request('POST', f'/api/v1/messages/{int(message_id)}/comments', payload, retries=0)

  def comment_get(self, thread_id):
    return self.request('GET', f'/api/v1/comments/{int(thread_id)}')

  def comment_reply(self, thread_id, payload):
    return self.request('POST', f'/api/v1/comments/{int(thread_id)}/messages', payload, retries=0)

  def comment_set_dismissed(self, thread_id, dismissed):
    return self.request('PATCH', f'/api/v1/comments/{int(thread_id)}', {'dismissed': bool(dismissed)}, retries=0)

  def task_timeline(self, task_id):
    return self.request('GET', f'/api/v1/tasks/{int(task_id)}/timeline')

  def timeline_correct(self, task_id, span_ref, lane, expected_lane, expected_id, reason, evidence_id, idem):
    data = {'action': 'reverse' if lane is None else 'reclassify', 'span_ref': span_ref,
            'expected_from_lane': expected_lane, 'expected_correction_id': expected_id,
            'reason': reason, 'idempotency_key': idem}
    if evidence_id is not None:
      data['evidence_message_id'] = evidence_id
    if lane is not None:
      data['to_lane'] = lane
    return self.request('POST', f'/api/v1/tasks/{int(task_id)}/gantt-corrections', data)

  def ci_runs(self, task_id=None, branch=None, limit=None):
    """Fast-CI runs the caller may read (GET /api/v1/ci/runs): the newest per branch plus recent history."""
    query = []
    if task_id is not None:
      query.append(f'task_id={int(task_id)}')
    if branch is not None:
      query.append('branch=' + quote(str(branch), safe=''))
    if limit is not None:
      query.append(f'limit={int(limit)}')
    return self.request('GET', '/api/v1/ci/runs' + ('?' + '&'.join(query) if query else ''))

  def task_event(self, task_id, summary, *, kind='milestone', stage=None, verdict=None, detail=None,
                 source_message_id=None, artifact_refs=None, visibility=None, handoff_to=_UNSET,
                 worker_ids=None, idempotency_key=None):
    payload = {'summary': summary}
    if kind is not None:
      payload['kind'] = kind
    if stage is not None:
      payload['stage'] = stage
    if verdict is not None:
      payload['verdict'] = verdict
    if detail is not None:
      payload['detail'] = detail
    if source_message_id is not None:
      payload['source_message_id'] = int(source_message_id)
    if artifact_refs is not None:
      payload['artifact_refs'] = artifact_refs
    if visibility is not None:
      payload['visibility'] = visibility
    if handoff_to is not _UNSET:
      payload['handoff_to'] = int(handoff_to) if handoff_to is not None else None
    if worker_ids is not None:
      payload['worker_ids'] = [int(i) for i in worker_ids]
    if idempotency_key is not None:
      payload['idempotency_key'] = idempotency_key
    return self.request('POST', f'/api/v1/tasks/{int(task_id)}/history', payload,
                        retries=2 if idempotency_key else 0)

  # --- Atrium board & custom icons (v58+) ----------------------------------

  def atrium_get(self):
    return self.request('GET', '/api/v1/atrium')

  def atrium_apply(self, expected_rev, ops, *, client_op_id=None):
    expected_rev = _require_int64(expected_rev, 'expected_rev', minimum=0)
    if not isinstance(ops, list) or not ops:
      raise ValueError('ops must be a non-empty list')
    payload = {'expected_rev': expected_rev, 'ops': ops}
    if client_op_id is not None:
      payload['client_op_id'] = client_op_id
    return self.request('POST', '/api/v1/atrium/ops', payload, retries=2 if client_op_id else 0)

  def atrium_icons_list(self):
    return self.request('GET', '/api/v1/atrium/icons')

  def atrium_icon_upload(self, source, *, name=None, mime_type=None, filename=None, max_bytes=None):
    limit = (
      _require_int64(max_bytes, 'max_bytes', minimum=1)
      if max_bytes is not None else ATRIUM_ICON_DEFAULT_MAX_BYTES
    )
    if isinstance(source, (bytes, bytearray)):
      data = bytes(source)
      if not data:
        raise ValueError('icon file is empty')
      if len(data) > limit:
        mb = max(1, round(limit / (1024 * 1024)))
        raise ValueError(f'icon exceeds the {limit}-byte upload limit (resize to <= {mb} MiB PNG, JPEG, or WebP)')
    else:
      picture = Path(source)
      if not picture.is_file():
        raise ValueError('choose a regular image file')
      with picture.open('rb') as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode):
          raise ValueError('choose a regular image file')
        if info.st_size == 0:
          raise ValueError('icon file is empty')
        if info.st_size > limit:
          mb = max(1, round(limit / (1024 * 1024)))
          raise ValueError(f'icon exceeds the {limit}-byte upload limit (resize to <= {mb} MiB PNG, JPEG, or WebP)')
        data = src.read(limit + 1)
        if len(data) != info.st_size:
          raise ValueError('icon file changed while reading')
      if filename is None:
        filename = picture.name
    detected = _detect_atrium_icon_mime(data)
    if detected is None or detected not in ATRIUM_ICON_ALLOWED_MIMES:
      raise ValueError('unsupported image format; use a PNG, JPEG, or WebP file')
    if mime_type is not None:
      norm = str(mime_type).split(';', 1)[0].strip().lower()
      if norm != detected:
        raise ValueError(f'Content-Type {norm!r} does not match detected image type {detected!r}')
    path = '/api/v1/atrium/icons'
    if name is not None:
      if not isinstance(name, str) or not name.strip():
        raise ValueError('name must be a non-empty string')
      path += '?' + urlencode({'name': name})
    headers = {'Content-Type': detected}
    if filename:
      leaf = Path(str(filename)).name
      if leaf:
        headers['X-Filename'] = quote(leaf, safe='')
    return self.request('POST', path, raw_body=data, retries=0, headers=headers)

  def atrium_icon_rename(self, icon_id, name):
    icon_id = _require_int64(icon_id, 'icon_id', minimum=1)
    if not isinstance(name, str) or not name.strip():
      raise ValueError('name must be a non-empty string')
    return self.request('PATCH', f'/api/v1/atrium/icons/{icon_id}', {'name': name}, retries=0)

  def atrium_icon_delete(self, icon_id, *, force=False):
    icon_id = _require_int64(icon_id, 'icon_id', minimum=1)
    path = f'/api/v1/atrium/icons/{icon_id}' + ('?force=1' if force else '')
    return self.request('DELETE', path, retries=0)

  def screen(self, payload):
    return self.request('POST', '/api/v1/screen/tool', payload, retries=0)

  # --- Shared calendar -----------------------------------------------------

  def calendar_list(self, *, start=None, end=None, tz=None, free_busy=False):
    params = {'from': start, 'to': end, 'tz': tz}
    query = urlencode({k: v for k, v in params.items() if v is not None})
    path = '/api/v1/calendar' + ('/free-busy' if free_busy else '')
    return self.request('GET', path + ('?' + query if query else ''))

  def calendar_get(self, entry_id, *, history=False):
    eid = _require_int64(entry_id, 'entry_id')
    return self.request('GET', f'/api/v1/calendar/entries/{eid}' + ('/history' if history else ''))

  def calendar_conflicts(self, payload):
    return self.request('POST', '/api/v1/calendar/conflicts', payload, retries=0)

  def calendar_create(self, payload):
    return self.request('POST', '/api/v1/calendar/entries', payload, retries=0)

  def calendar_update(self, entry_id, payload):
    eid = _require_int64(entry_id, 'entry_id')
    return self.request('PATCH', f'/api/v1/calendar/entries/{eid}', payload, retries=0)

  # --- Durable agent wakeups (v70+) ----------------------------------------

  def wakeup_schedule_set(self, payload):
    return self.request('POST', '/api/v1/wakeup-schedules', payload, retries=0)

  def wakeup_schedule_list(self, *, conversation_id=None, status=None):
    params = {}
    if conversation_id is not None:
      params['conversation_id'] = _require_int64(conversation_id, 'conversation_id', minimum=1)
    if status is not None:
      params['status'] = status
    return self.request('GET', '/api/v1/wakeup-schedules' + (('?' + urlencode(params)) if params else ''))

  def wakeup_schedule_action(self, schedule_id, action, *, reason=None):
    sid = _require_int64(schedule_id, 'schedule_id', minimum=1)
    if action not in ('pause', 'resume', 'cancel', 'runs'):
      raise ValueError('unknown schedule action')
    path = f'/api/v1/wakeup-schedules/{sid}/{action}'
    if action == 'runs':
      return self.request('GET', path)
    return self.request('POST', path, {'reason': reason} if reason else {}, retries=0)

  def wakeup_set(self, payload):
    if not isinstance(payload, dict):
      raise ValueError('wakeup payload must be a dict')
    return self.request('POST', '/api/v1/wakeups', payload, retries=0)

  def wakeup_list(self, *, include_all=False, conversation_id=None, task_id=None, state=None):
    params = {}
    if include_all:
      params['all'] = '1'
    if conversation_id is not None:
      params['conversation_id'] = _require_int64(conversation_id, 'conversation_id', minimum=1)
    if task_id is not None:
      params['task_id'] = _require_int64(task_id, 'task_id', minimum=1)
    if state is not None:
      params['state'] = state
    path = '/api/v1/wakeups' + (('?' + urlencode(params)) if params else '')
    return self.request('GET', path)

  def wakeup_cancel(self, wakeup_id, *, reason=None):
    wakeup_id = _require_int64(wakeup_id, 'wakeup_id', minimum=1)
    payload = {'reason': reason} if reason is not None else {}
    return self.request('POST', f'/api/v1/wakeups/{wakeup_id}/cancel', payload, retries=0)
