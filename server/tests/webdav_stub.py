"""Stdlib stand-in WebDAV server for Task #465 step 2 tests.

Supports every fault switch required by spec section 10:
  cut_off, slow_chunk_delay, silent, wrong_byte, status_200_on_range, wrong_content_range,
  redirect_methods, content_encoding, digest_only, force_status, openlist_lockout,
  retry_after, changed cert (TLS), empty_folder (unmounted disk), slow_put_delay.
"""

import base64
import collections
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from urllib.parse import unquote


_RANGE_RE = re.compile(r'^bytes=(\d+)-(\d*)$')


def make_self_signed_cert(directory, *, cn='storage.example', ip_san=None, dns_san=None):
  """Generate a self-signed X.509 cert + key with openssl CLI; return (cert_path, key_path, leaf_sha256_hex)."""
  d = Path(directory)
  d.mkdir(parents=True, exist_ok=True)
  tag = hashlib.sha256(f'{cn}:{ip_san}:{dns_san}:{time.time_ns()}'.encode()).hexdigest()[:8]
  cert_path = d / f'cert-{tag}.pem'
  key_path = d / f'key-{tag}.pem'
  ext_path = d / f'ext-{tag}.cnf'
  sans = []
  if dns_san:
    sans.append(f'DNS:{dns_san}')
  elif cn and not ip_san:
    sans.append(f'DNS:{cn}')
  if ip_san:
    sans.append(f'IP:{ip_san}')
  ext_lines = ['basicConstraints=CA:FALSE', 'keyUsage=digitalSignature,keyEncipherment', 'extendedKeyUsage=serverAuth']
  if sans:
    ext_lines.append('subjectAltName=' + ','.join(sans))
  ext_path.write_text('\n'.join(ext_lines) + '\n', encoding='ascii')
  subprocess.run([
    'openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
    '-keyout', str(key_path), '-out', str(cert_path),
    '-days', '2', '-subj', f'/CN={cn}',
    '-addext', ext_lines[-1] if sans else 'basicConstraints=CA:FALSE',
  ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
  der = ssl.PEM_cert_to_DER_cert(cert_path.read_text(encoding='ascii'))
  return cert_path, key_path, hashlib.sha256(der).hexdigest()


class _DualServer(ThreadingHTTPServer):
  allow_reuse_address = True
  daemon_threads = True

  def get_request(self):
    sock, addr = super().get_request()
    ctx = self.dav.tls_context()
    if ctx is not None:
      try:
        sock = ctx.wrap_socket(sock, server_side=True)
      except OSError:
        sock.close()
        raise
    return sock, addr


class StandInWebDav:
  """In-process WebDAV server with comprehensive fault injection and thread-safe request log."""

  def __init__(self, root_dir, *, username='lyra', password='secret', tls_cert=None, tls_key=None, host='127.0.0.1'):
    self.root = Path(root_dir)
    self.root.mkdir(parents=True, exist_ok=True)
    self.unmounted_root = Path(tempfile.mkdtemp(prefix='lyra-dav-empty-'))
    self.username = username
    self.password = password
    self.lock = threading.RLock()
    self._tls_ctx = None
    if tls_cert and tls_key:
      self.set_cert(tls_cert, tls_key)

    # Fault switches (all thread-safe via self.lock or atomic reads).
    self.digest_only = False
    self.openlist_lockout = False
    self.lockout_limit = 5
    self.lockout_window = 300.0
    self.retry_after = None
    self._bad_auth_times = collections.deque()

    self.redirect_methods = set()        # e.g. {'GET', 'PUT', 'MKCOL', 'DELETE'}
    self.redirect_location = 'http://redirected.example/elsewhere'
    self.content_encoding = ''           # e.g. 'gzip'
    self.status_200_on_range = False
    self.wrong_content_range = False
    self.wrong_byte = None               # None | True | callable(path, call_idx) -> bool
    self.cut_off = None                  # None | int byte count | callable(method, path) -> int | None
    self.slow_chunk_delay = 0.0
    self.slow_put_delay = 0.0
    self.silent = False                  # if True, accept & stall until closed
    self.empty_folder = False            # simulates unmounted disk (serves unmounted_root)
    self.force_status = None             # None | dict[(method, path_substr)] -> int | callable(method, path, headers) -> int|None
    self.extra_headers = {}

    self.requests = []
    self.unmounted_writes = []
    self._get_count = 0

    dav = self

    class Handler(BaseHTTPRequestHandler):
      protocol_version = 'HTTP/1.1'

      def log_message(self, _fmt, *_args):
        pass

      def _record(self, method, path, status, *, has_auth=False, auth_ok=False):
        # Always called before the answer goes out: a test that has its answer looks for the note at once.
        with dav.lock:
          dav.requests.append({
            'method': method,
            'path': path,
            'host': self.headers.get('Host', ''),
            'has_auth': has_auth,
            'auth_ok': auth_ok,
            'range': self.headers.get('Range', ''),
            'status': status,
            'ts': time.monotonic(),
          })

      def _send_simple(self, status, body=b'', headers=None):
        hdrs = {'Content-Length': str(len(body)), 'Connection': 'close'}
        if headers:
          hdrs.update(headers)
        self.send_response(status)
        for k, v in hdrs.items():
          self.send_header(k, v)
        self.end_headers()
        if body:
          self.wfile.write(body)

      def _drain_body(self):
        cl = self.headers.get('Content-Length')
        if cl and cl.isdigit():
          left = int(cl)
          while left > 0:
            chunk = self.rfile.read(min(65536, left))
            if not chunk:
              break
            left -= len(chunk)

      def _check_auth(self, method, path):
        raw = self.headers.get('Authorization', '')
        has_auth = bool(raw)
        now = time.monotonic()
        with dav.lock:
          if dav.openlist_lockout:
            while dav._bad_auth_times and now - dav._bad_auth_times[0] >= dav.lockout_window:
              dav._bad_auth_times.popleft()
            if len(dav._bad_auth_times) >= dav.lockout_limit:
              ra = {'Retry-After': str(dav.retry_after)} if dav.retry_after is not None else {}
              self._drain_body()
              self._record(method, path, 429, has_auth=has_auth, auth_ok=False)
              self._send_simple(429, b'locked', ra)
              return False
          if dav.digest_only:
            self._drain_body()
            self._record(method, path, 401, has_auth=has_auth, auth_ok=False)
            self._send_simple(401, b'digest', {'WWW-Authenticate': 'Digest realm="lyra", nonce="abc"'})
            return False
          expected = 'Basic ' + base64.b64encode(f'{dav.username}:{dav.password}'.encode('utf-8')).decode('ascii')
          ok = (raw == expected)
          if not ok:
            if dav.openlist_lockout:
              dav._bad_auth_times.append(now)
            self._drain_body()
            self._record(method, path, 401, has_auth=has_auth, auth_ok=False)
            self._send_simple(401, b'unauthorized', {'WWW-Authenticate': 'Basic realm="lyra"'})
            return False
        return True

      def _resolve_fs(self, url_path):
        base = dav.unmounted_root if dav.empty_folder else dav.root
        clean = unquote(url_path.split('?', 1)[0]).lstrip('/')
        parts = [p for p in clean.split('/') if p and p not in ('.', '..')]
        return base.joinpath(*parts) if parts else base

      def _precheck(self, method):
        path = self.path
        if dav.silent:
          time.sleep(30.0)
          return None
        if method in dav.redirect_methods:
          self._drain_body()
          self._record(method, path, 302, has_auth=bool(self.headers.get('Authorization')), auth_ok=False)
          self._send_simple(302, b'', {'Location': dav.redirect_location})
          return None
        if not self._check_auth(method, path):
          return None
        forced = None
        fs = dav.force_status
        if callable(fs):
          forced = fs(method, path, self.headers)
        elif isinstance(fs, dict):
          for (m, sub), st in fs.items():
            if (m in ('*', method)) and sub in path:
              forced = st
              break
        if forced is not None:
          self._drain_body()
          hdrs = dict(dav.extra_headers)
          if forced == 429 and dav.retry_after is not None:
            hdrs['Retry-After'] = str(dav.retry_after)
          if forced == 401:
            hdrs.setdefault('WWW-Authenticate', 'Basic realm="lyra"')
          self._record(method, path, forced, has_auth=True, auth_ok=(forced != 401))
          self._send_simple(forced, b'', hdrs)
          return None
        return path

      def do_MKCOL(self):
        path = self._precheck('MKCOL')
        if path is None:
          return
        self._drain_body()
        if dav.empty_folder:
          with dav.lock:
            dav.unmounted_writes.append(('MKCOL', path))
        target = self._resolve_fs(path)
        if target.exists():
          self._record('MKCOL', path, 405, has_auth=True, auth_ok=True)
          self._send_simple(405)
          return
        if not target.parent.exists():
          self._record('MKCOL', path, 409, has_auth=True, auth_ok=True)
          self._send_simple(409)
          return
        target.mkdir(parents=False, exist_ok=True)
        self._record('MKCOL', path, 201, has_auth=True, auth_ok=True)
        self._send_simple(201)

      def do_PUT(self):
        path = self._precheck('PUT')
        if path is None:
          return
        if dav.empty_folder:
          with dav.lock:
            dav.unmounted_writes.append(('PUT', path))
        cl = int(self.headers.get('Content-Length', '0'))
        target = self._resolve_fs(path)
        if not target.parent.exists():
          self._drain_body()
          self._record('PUT', path, 409, has_auth=True, auth_ok=True)
          self._send_simple(409)
          return
        cut = dav.cut_off('PUT', path) if callable(dav.cut_off) else None
        tmp = target.with_name(f'.put-{threading.get_ident()}.tmp')
        left = cl
        written = 0
        try:
          with open(tmp, 'wb') as fh:
            while left > 0:
              chunk = self.rfile.read(min(65536, left))
              if not chunk:
                break
              fh.write(chunk)
              left -= len(chunk)
              written += len(chunk)
              if cut is not None and written >= cut:
                self.close_connection = True
                return
          if dav.slow_put_delay:
            time.sleep(dav.slow_put_delay)
          existed = target.exists()
          os.replace(tmp, target)
          st = 204 if existed else 201
          self._record('PUT', path, st, has_auth=True, auth_ok=True)
          self._send_simple(st)
        finally:
          if tmp.exists():
            tmp.unlink(missing_ok=True)

      def do_DELETE(self):
        path = self._precheck('DELETE')
        if path is None:
          return
        self._drain_body()
        if dav.empty_folder:
          with dav.lock:
            dav.unmounted_writes.append(('DELETE', path))
        target = self._resolve_fs(path)
        if not target.exists():
          self._record('DELETE', path, 404, has_auth=True, auth_ok=True)
          self._send_simple(404)
          return
        if target.is_dir():
          shutil.rmtree(target)
        else:
          target.unlink()
        self._record('DELETE', path, 204, has_auth=True, auth_ok=True)
        self._send_simple(204)

      def do_GET(self):
        path = self._precheck('GET')
        if path is None:
          return
        target = self._resolve_fs(path)
        if not target.is_file():
          self._record('GET', path, 404, has_auth=True, auth_ok=True)
          self._send_simple(404)
          return
        data = target.read_bytes()
        total = len(data)
        rng = self.headers.get('Range', '')
        status = 200
        hdrs = {'Accept-Ranges': 'bytes', 'Connection': 'close'}
        out = data
        if rng and not dav.status_200_on_range:
          m = _RANGE_RE.fullmatch(rng.strip())
          if not m:
            self._record('GET', path, 416, has_auth=True, auth_ok=True)
            self._send_simple(416, b'', {'Content-Range': f'bytes */{total}'})
            return
          start = int(m.group(1))
          end = int(m.group(2)) if m.group(2) else total - 1
          if start >= total or end < start:
            self._record('GET', path, 416, has_auth=True, auth_ok=True)
            self._send_simple(416, b'', {'Content-Range': f'bytes */{total}'})
            return
          end = min(end, total - 1)
          out = data[start:end + 1]
          status = 206
          if dav.wrong_content_range:
            hdrs['Content-Range'] = f'bytes {start + 1}-{end + 1}/{total}'
          else:
            hdrs['Content-Range'] = f'bytes {start}-{end}/{total}'
        with dav.lock:
          dav._get_count += 1
          call_idx = dav._get_count
        flip = dav.wrong_byte(path, call_idx) if callable(dav.wrong_byte) else bool(dav.wrong_byte)
        if flip and out:
          ba = bytearray(out)
          ba[0] ^= 0xFF
          out = bytes(ba)
        if dav.content_encoding:
          hdrs['Content-Encoding'] = dav.content_encoding
        hdrs['Content-Length'] = str(len(out))
        hdrs.update(dav.extra_headers)
        self._record('GET', path, status, has_auth=True, auth_ok=True)
        self.send_response(status)
        for k, v in hdrs.items():
          self.send_header(k, v)
        self.end_headers()
        cut = dav.cut_off('GET', path) if callable(dav.cut_off) else (dav.cut_off if isinstance(dav.cut_off, int) else None)
        sent = 0
        chunk_sz = 16384 if (dav.slow_chunk_delay or cut is not None) else 65536
        try:
          while sent < len(out):
            piece = out[sent:sent + chunk_sz]
            if cut is not None and sent + len(piece) > cut:
              piece = out[sent:cut]
              if piece:
                self.wfile.write(piece)
                self.wfile.flush()
              self.close_connection = True
              break
            self.wfile.write(piece)
            self.wfile.flush()
            sent += len(piece)
            if dav.slow_chunk_delay and sent < len(out):
              time.sleep(dav.slow_chunk_delay)
        except OSError:
          pass

    self._httpd = _DualServer((host, 0), Handler)
    self._httpd.dav = self
    self.host = host
    self.port = self._httpd.server_address[1]
    self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    self._thread.start()

  def set_cert(self, cert_path, key_path):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_path), str(key_path))
    with self.lock:
      self._tls_ctx = ctx

  def tls_context(self):
    with self.lock:
      return self._tls_ctx

  def clear_requests(self):
    with self.lock:
      self.requests.clear()
      self.unmounted_writes.clear()

  def close(self):
    self._httpd.shutdown()
    self._httpd.server_close()
    self._thread.join(timeout=2)
    shutil.rmtree(self.unmounted_root, ignore_errors=True)
