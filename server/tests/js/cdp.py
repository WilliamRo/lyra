# =============================================================================
# cdp.py: Minimal Chrome DevTools Protocol client over a POSIX pipe or a
# loopback WebSocket on Windows (stdlib only). Used to emulate exact phone
# viewports (390x844, touch, DPR 2), evaluate scripts and capture screenshots.
#
# By default each worker reuses one headless Chrome process and isolates every
# Chrome() instance inside its own ephemeral CDP BrowserContext (clean cookies,
# localStorage, sessionStorage, cache, permissions, downloads and emulation),
# disposing the context on close(). Set LYRA_CHROME_REUSE=0 to launch one
# dedicated Chrome process per Chrome() instance instead.
# =============================================================================

import atexit
import base64
try:
  import fcntl
except ImportError:  # Windows uses a loopback WebSocket instead.
  fcntl = None
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import weakref

CHROME_CANDIDATES = [
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
  shutil.which('google-chrome') or '', shutil.which('chromium') or '', shutil.which('chromium-browser') or '',
]
if os.name == 'nt':
  CHROME_CANDIDATES += [os.path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe')
                        for name in ('ProgramFiles', 'ProgramFiles(x86)', 'LocalAppData')
                        if (root := os.environ.get(name))]

CHROME_REQUIRED = 'LYRA_BROWSER_TESTS=1 requires Chrome or Chromium. Install it or set LYRA_CHROME to its executable.'

# Browser-domain commands that accept browserContextId so state never leaks across contexts.
_CONTEXT_SCOPED_METHODS = frozenset({
  'Browser.grantPermissions',
  'Browser.resetPermissions',
  'Browser.setPermission',
  'Browser.setDownloadBehavior',
})

# Recycle the shared browser when idle after this many contexts to bound long-run RSS.
_DEFAULT_MAX_CONTEXTS = 40

_POOL_LOCK = threading.Lock()
_SHARED_BROWSERS = {}


def find_chrome(candidates=None):
  if candidates is None:
    candidates = CHROME_CANDIDATES
  for c in (os.environ.get('LYRA_CHROME'), *candidates):
    if c and os.path.isfile(c) and os.access(c, os.X_OK):
      return c
  return None


def _reuse_enabled(reuse):
  if reuse is not None:
    return bool(reuse)
  return os.environ.get('LYRA_CHROME_REUSE', '1') != '0'


def _max_contexts():
  raw = os.environ.get('LYRA_CHROME_MAX_CONTEXTS')
  if raw is None or not raw.strip():
    return _DEFAULT_MAX_CONTEXTS
  try:
    return max(0, int(raw))
  except ValueError:
    return _DEFAULT_MAX_CONTEXTS


class CDPError(RuntimeError):
  pass


def remove_profile(profile):
  if os.name == 'nt':
    # Chrome's children can briefly retain file handles after the browser exits.
    for _ in range(20):
      try:
        shutil.rmtree(profile)
        return
      except FileNotFoundError:
        if not os.path.exists(profile):
          return
      except PermissionError:
        pass
      time.sleep(0.1)
  shutil.rmtree(profile, ignore_errors=True)


class _SpawnedProcess:
  """Minimal Popen-compatible wrapper for a PID launched via os.posix_spawnp."""

  def __init__(self, pid, cmd):
    self.pid = pid
    self.returncode = None
    self._cmd = cmd
    self._lock = threading.Lock()

  def _reap_locked(self):
    if self.returncode is not None:
      return self.returncode
    try:
      wpid, status = os.waitpid(self.pid, os.WNOHANG)
    except ChildProcessError:
      self.returncode = 0
      return self.returncode
    if wpid:
      self.returncode = os.waitstatus_to_exitcode(status)
    return self.returncode

  def poll(self):
    with self._lock:
      return self._reap_locked()

  def wait(self, timeout=None):
    deadline = None if timeout is None else time.monotonic() + timeout
    delay = 0.005
    while True:
      rc = self.poll()
      if rc is not None:
        return rc
      if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
          raise subprocess.TimeoutExpired(self._cmd, timeout)
        time.sleep(min(delay, remaining))
      else:
        time.sleep(delay)
      delay = min(delay * 2, 0.05)

  def _signal(self, sig):
    with self._lock:
      if self._reap_locked() is not None:
        return
      try:
        os.kill(self.pid, sig)
      except ProcessLookupError:
        pass

  def terminate(self):
    self._signal(signal.SIGTERM)

  def kill(self):
    self._signal(signal.SIGKILL)


class _PipeTransport:
  def __init__(self, args):
    to_chrome_r, self._w = os.pipe()
    self._r, from_chrome_w = os.pipe()
    # Chrome reads commands from fd 3 and writes replies to fd 4. Move the child ends >= 10
    # first so posix_spawnp dup2 file_actions for 3 and 4 can never clobber each other,
    # without invoking /bin/sh (dash rejects multi-digit fd redirections >= 10).
    dup_flag = getattr(fcntl, 'F_DUPFD_CLOEXEC', fcntl.F_DUPFD)
    cr = fcntl.fcntl(to_chrome_r, dup_flag, 10)
    cw = fcntl.fcntl(from_chrome_w, dup_flag, 10)
    os.close(to_chrome_r)
    os.close(from_chrome_w)
    try:
      actions = [
        (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
        (os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0),
        (os.POSIX_SPAWN_OPEN, 2, os.devnull, os.O_WRONLY, 0),
        (os.POSIX_SPAWN_DUP2, cr, 3),
        (os.POSIX_SPAWN_DUP2, cw, 4),
        (os.POSIX_SPAWN_CLOSE, cr),
        (os.POSIX_SPAWN_CLOSE, cw),
      ]
      pid = os.posix_spawnp(args[0], args, os.environ, file_actions=actions)
      self.proc = _SpawnedProcess(pid, args)
    except OSError:
      os.close(self._r)
      os.close(self._w)
      raise
    finally:
      os.close(cr)
      os.close(cw)

  def send(self, raw):
    os.write(self._w, raw + b'\0')

  def messages(self):
    buf = b''
    while True:
      chunk = os.read(self._r, 1 << 16)
      if not chunk:
        return
      buf += chunk
      while b'\0' in buf:
        raw, buf = buf.split(b'\0', 1)
        yield raw

  def close(self):
    for fd in (self._w, self._r):
      try:
        os.close(fd)
      except OSError:
        pass


class _WebSocketTransport:
  """The browser-level DevTools socket, opened on IPv4 loopback only."""

  def __init__(self, port, path, timeout):
    self._socket = socket.create_connection(('127.0.0.1', port), timeout=timeout)
    self._stream = self._socket.makefile('rb')
    self._write_lock = threading.Lock()
    try:
      key = base64.b64encode(os.urandom(16))
      self._socket.sendall((f'GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n'
                            'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                            'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: ').encode('ascii') + key + b'\r\n\r\n')
      status = self._stream.readline(8192).split()
      headers = {}
      while (line := self._stream.readline(8192)) != b'\r\n':
        name, sep, value = line.partition(b':')
        if not sep or not line.endswith(b'\r\n'):
          raise CDPError('invalid Chrome DevTools WebSocket response')
        headers[name.lower()] = value.strip()
      challenge = key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
      accept = base64.b64encode(hashlib.sha1(challenge).digest())
      connection = headers.get(b'connection', b'').lower().split(b',')
      if (status[:2] != [b'HTTP/1.1', b'101'] or headers.get(b'upgrade', b'').lower() != b'websocket'
          or b'upgrade' not in (token.strip() for token in connection)
          or headers.get(b'sec-websocket-accept') != accept):
        raise CDPError('Chrome DevTools WebSocket upgrade failed')
      self._socket.settimeout(None)
    except BaseException:
      self.close()
      raise

  def _send_frame(self, opcode, data):
    size = len(data)
    if size < 126:
      header = bytes((0x80 | opcode, 0x80 | size))
    elif size <= 0xffff:
      header = struct.pack('!BBH', 0x80 | opcode, 0x80 | 126, size)
    else:
      header = struct.pack('!BBQ', 0x80 | opcode, 0x80 | 127, size)
    mask = os.urandom(4)
    data = bytes(value ^ mask[i & 3] for i, value in enumerate(data))
    with self._write_lock:
      self._socket.sendall(header + mask + data)

  def send(self, raw):
    self._send_frame(0x1, raw)

  def _read(self, size):
    data = self._stream.read(size)
    if len(data) != size:
      raise EOFError('Chrome DevTools socket closed')
    return data

  def messages(self):
    fragments = None
    while True:
      first, second = self._read(2)
      final, opcode = bool(first & 0x80), first & 0x0f
      size = second & 0x7f
      if first & 0x70 or second & 0x80 or (opcode >= 8 and (not final or size > 125)):
        raise CDPError('invalid Chrome DevTools WebSocket frame')
      if size == 126:
        size, = struct.unpack('!H', self._read(2))
      elif size == 127:
        size, = struct.unpack('!Q', self._read(8))
        if size > sys.maxsize:
          raise CDPError('invalid Chrome DevTools WebSocket frame length')
      data = self._read(size)
      if opcode == 0x8:
        return
      if opcode == 0x9:
        self._send_frame(0xA, data)
      elif opcode == 0xA:
        continue
      elif opcode in (0x1, 0x2) and fragments is None:
        if final:
          yield data
        else:
          fragments = bytearray(data)
      elif opcode == 0x0 and fragments is not None:
        fragments.extend(data)
        if final:
          yield bytes(fragments)
          fragments = None
      else:
        raise CDPError('unexpected Chrome DevTools WebSocket frame')

  def close(self):
    try:
      self._socket.shutdown(socket.SHUT_RDWR)
    except OSError:
      pass
    self._stream.close()
    self._socket.close()


def _connect_windows_chrome(proc, profile):
  deadline = time.monotonic() + 15
  port_file = Path(profile) / 'DevToolsActivePort'
  while (remaining := deadline - time.monotonic()) > 0:
    if proc.poll() is not None:
      raise CDPError(f'Chrome exited before DevTools started (exit {proc.returncode})')
    try:
      port, path, *_ = port_file.read_text(encoding='ascii').splitlines()
      port = int(port)
    except (OSError, ValueError):
      pass  # Chrome can create the file before both lines are readable.
    else:
      if 0 < port < 65536 and path.startswith('/devtools/browser/') and not any(c.isspace() for c in path):
        return _WebSocketTransport(port, path, remaining)
    time.sleep(min(0.05, remaining))
  raise CDPError('Chrome did not publish DevToolsActivePort within 15 seconds')


def _wait_for_exit(proc, terminate=False):
  if terminate and proc.poll() is None:
    proc.terminate()
  try:
    proc.wait(timeout=10)
  except subprocess.TimeoutExpired:
    proc.kill()
    proc.wait()


class _BrowserProcess:
  """One headless Chrome process and its browser-level CDP connection."""

  def __init__(self, binary, tmp_dir=None, scrollbars=False, ignore_cert_errors=False):
    self.binary = binary
    self.tmp_dir = tmp_dir or None
    self.profile = tempfile.mkdtemp(prefix='lyra-cdp-', dir=self.tmp_dir)
    self._windows = os.name == 'nt'
    args = [binary, '--headless=new', '--no-first-run', '--no-default-browser-check',
            '--disable-gpu', '--disable-extensions', '--disable-background-networking', '--disable-sync',
            '--hide-scrollbars', '--mute-audio', '--force-color-profile=srgb',
            # Model a mouse-only desktop even on touchscreen hosts. Otherwise Windows can
            # advertise ten touch points alongside a fine pointer and preload touch modules.
            # mobile=True overrides this profile with five touch points and a coarse pointer.
            # Note: Emulation.setTouchEmulationEnabled(enabled=False) reverts Blink to host OS
            # WebPreferences until the next navigation/reload or fresh target, so tests needing
            # (hover: hover) and (pointer: fine) must navigate/reload or open a new desktop target.
            '--blink-settings=primaryPointerType=4,availablePointerTypes=4,primaryHoverType=2,availableHoverTypes=2,maxTouchPoints=0',
            f'--user-data-dir={self.profile}', 'about:blank']
    if ignore_cert_errors:
      args.insert(1, '--ignore-certificate-errors')
    if scrollbars:            # a browser that draws scrollbars, for tests that measure them (the others hide them)
      args.remove('--hide-scrollbars')
    try:
      if self._windows:
        args[2:2] = ['--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1']
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        try:
          self._transport = _connect_windows_chrome(self.proc, self.profile)
        except BaseException:
          _wait_for_exit(self.proc, terminate=True)
          raise
      else:
        args.insert(2, '--remote-debugging-pipe')
        if sys.platform == 'darwin' and os.getenv('LYRA_E2E_PARALLEL'):
          # Concurrent installed-Chrome instances can lose their updater's temporary bundle
          # during launch. Chrome for Testing also omits this update-only clone.
          # https://chromium.googlesource.com/chromium/src/+/HEAD/chrome/browser/mac/code_sign_clone_manager.mm
          args.insert(1, '--disable-features=MacAppCodeSignClone')
        self._transport = _PipeTransport(args)
        self.proc = self._transport.proc
    except BaseException:
      remove_profile(self.profile)
      raise
    self._id = 0
    self._lock = threading.Lock()
    self._pending = {}
    self._session_owners = {}
    self._default_owner = None
    self._active_contexts = weakref.WeakSet()
    self._total_contexts = 0
    self._unhealthy = False
    self._closed = False
    self._reader = threading.Thread(target=self._read_loop, daemon=True)
    self._reader.start()

  def is_alive(self):
    return (not self._closed) and (not self._unhealthy) and (self.proc.poll() is None) and self._reader.is_alive()

  def mark_unhealthy(self):
    self._unhealthy = True

  def register_session(self, session_id, owner):
    with self._lock:
      self._session_owners[session_id] = owner

  def unregister_sessions(self, session_ids):
    with self._lock:
      for sid in session_ids:
        self._session_owners.pop(sid, None)

  def _read_loop(self):
    try:
      for raw in self._transport.messages():
        msg = json.loads(raw)
        if 'id' in msg:
          with self._lock:
            slot = self._pending.get(msg['id'])
          if slot:
            slot['msg'] = msg
            slot['ev'].set()
        else:
          sid = msg.get('sessionId')
          with self._lock:
            owner = self._session_owners.get(sid) if sid else self._default_owner
            if owner is None and self._default_owner is not None:
              owner = self._default_owner
          if owner is not None:
            owner._on_event(msg)
    except (OSError, EOFError, CDPError):
      pass
    finally:
      with self._lock:
        self._unhealthy = True
        pending = list(self._pending.values())
      for slot in pending:
        slot['ev'].set()

  def send(self, method, params=None, session_id=None, timeout=30):
    with self._lock:
      if self._closed or self._unhealthy:
        raise CDPError(f'{method}: browser closed')
      self._id += 1
      mid = self._id
      slot = {'ev': threading.Event(), 'msg': None}
      self._pending[mid] = slot
      msg = {'id': mid, 'method': method, 'params': params or {}}
      if session_id:
        msg['sessionId'] = session_id
      try:
        self._transport.send(json.dumps(msg).encode())
      except OSError:
        self._pending.pop(mid, None)
        self._unhealthy = True
        raise CDPError(f'{method}: browser closed')
    done = slot['ev'].wait(timeout)
    with self._lock:
      self._pending.pop(mid, None)
    if not done:
      raise CDPError(f'{method} timed out')
    got = slot['msg']
    if got is None:
      self._unhealthy = True
      raise CDPError(f'{method}: browser closed')
    if 'error' in got:
      raise CDPError(f"{method}: {got['error'].get('message')}")
    return got.get('result', {})

  def send_batch(self, commands, session_id=None, timeout=30):
    """Send multiple CDP commands back-to-back before awaiting their replies."""
    if not commands:
      return []
    slots = []
    with self._lock:
      if self._closed or self._unhealthy:
        raise CDPError(f'{commands[0][0]}: browser closed')
      frames = []
      for method, params in commands:
        self._id += 1
        mid = self._id
        slot = {'method': method, 'ev': threading.Event(), 'msg': None}
        self._pending[mid] = slot
        slots.append((mid, slot))
        msg = {'id': mid, 'method': method, 'params': params or {}}
        if session_id:
          msg['sessionId'] = session_id
        frames.append(json.dumps(msg).encode())
      try:
        for frame in frames:
          self._transport.send(frame)
      except OSError:
        for mid, _ in slots:
          self._pending.pop(mid, None)
        self._unhealthy = True
        raise CDPError(f'{commands[0][0]}: browser closed')
    results = []
    try:
      deadline = time.monotonic() + timeout
      for _mid, slot in slots:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not slot['ev'].wait(remaining):
          raise CDPError(f"{slot['method']} timed out")
        got = slot['msg']
        if got is None:
          self._unhealthy = True
          raise CDPError(f"{slot['method']}: browser closed")
        if 'error' in got:
          raise CDPError(f"{slot['method']}: {got['error'].get('message')}")
        results.append(got.get('result', {}))
      return results
    finally:
      with self._lock:
        for mid, _ in slots:
          self._pending.pop(mid, None)

  def close(self):
    with self._lock:
      if self._closed:
        return
      already_dead = self._unhealthy or self.proc.poll() is not None
    if not already_dead:
      try:
        self.send('Browser.close', session_id=None, timeout=5)
      except (CDPError, OSError):
        pass
    with self._lock:
      self._closed = True
      self._unhealthy = True
      pending = list(self._pending.values())
      self._pending.clear()
      self._session_owners.clear()
    for slot in pending:
      slot['ev'].set()
    _wait_for_exit(self.proc, terminate=self._windows)
    self._transport.close()
    if self._reader.is_alive() and threading.current_thread() is not self._reader:
      self._reader.join(timeout=1)
    remove_profile(self.profile)


def _acquire_shared_browser(binary, owner):
  tmp_dir = os.environ.get('LYRA_TEST_TMP') or ''
  key = (binary, tmp_dir)
  max_ctx = _max_contexts()
  stale = None
  with _POOL_LOCK:
    browser = _SHARED_BROWSERS.get(key)
    if browser is not None:
      should_recycle = max_ctx > 0 and browser._total_contexts >= max_ctx and not browser._active_contexts
      if not browser.is_alive() or should_recycle:
        stale = _SHARED_BROWSERS.pop(key, None)
        browser = None
    if browser is None:
      browser = _BrowserProcess(binary, tmp_dir=tmp_dir or None)
      _SHARED_BROWSERS[key] = browser
    browser._active_contexts.add(owner)
    browser._total_contexts += 1
  if stale is not None:
    stale.close()
  return browser


def _release_shared_browser(browser, owner):
  stale = None
  key = (browser.binary, browser.tmp_dir or '')
  with _POOL_LOCK:
    browser._active_contexts.discard(owner)
    if not browser.is_alive() and not browser._active_contexts:
      if _SHARED_BROWSERS.get(key) is browser:
        stale = _SHARED_BROWSERS.pop(key)
      else:
        stale = browser
  if stale is not None:
    stale.close()


def close_shared_browsers():
  """Shut down all pooled headless Chrome processes held by this worker."""
  with _POOL_LOCK:
    browsers = list(_SHARED_BROWSERS.values())
    _SHARED_BROWSERS.clear()
  for browser in browsers:
    browser.close()


atexit.register(close_shared_browsers)


class Chrome:
  """One isolated browser context (backing one or more tabs) on a headless Chrome."""

  def __init__(self, binary=None, reuse=None, scrollbars=False, ignore_cert_errors=False):
    binary = binary or find_chrome()
    if not binary:
      raise CDPError('Chrome not found')
    if os.name != 'nt' and fcntl is None:
      raise CDPError('the DevTools pipe transport needs POSIX fcntl')
    self.session = None
    self.events = []
    self._navigations = {}
    self._sessions = set()
    self._targets = []
    self._closed = False
    self.browser_context_id = None
    self._browser = None
    self._pooled = _reuse_enabled(reuse) and not scrollbars and not ignore_cert_errors     # the shared browsers hide scrollbars

    if self._pooled:
      for attempt in range(2):
        browser = _acquire_shared_browser(binary, self)
        self._browser = browser
        try:
          self.browser_context_id = browser.send('Target.createBrowserContext', {}, session_id=None, timeout=15)['browserContextId']
          break
        except (CDPError, OSError, KeyError):
          browser.mark_unhealthy()
          _release_shared_browser(browser, self)
          self._browser = None
          if attempt == 1:
            raise
    else:
      self._browser = _BrowserProcess(binary, tmp_dir=os.environ.get('LYRA_TEST_TMP') or None,
                                      scrollbars=scrollbars, ignore_cert_errors=ignore_cert_errors)
      self._browser._default_owner = self

  @property
  def proc(self):
    return self._browser.proc if self._browser else None

  @property
  def profile(self):
    return self._browser.profile if self._browser else None

  def _on_event(self, msg):
    self.events.append(msg)

  # --- transport -------------------------------------------------------------

  def send(self, method, params=None, session=True, timeout=30):
    if self._closed or self._browser is None:
      raise CDPError(f'{method}: browser closed')
    p = dict(params) if params else {}
    use_session = session
    if self.browser_context_id and method in _CONTEXT_SCOPED_METHODS:
      p.setdefault('browserContextId', self.browser_context_id)
      use_session = False
    sid = self.session if use_session else None
    return self._browser.send(method, p, session_id=sid, timeout=timeout)

  # --- page helpers ----------------------------------------------------------

  def open_page(self, width, height, mobile=False, dpr=1):
    try:
      params = {'url': 'about:blank'}
      if self.browser_context_id:
        params['browserContextId'] = self.browser_context_id
      target = self.send('Target.createTarget', params, session=False)['targetId']
      self._targets.append(target)
      sid = self.send('Target.attachToTarget', {'targetId': target, 'flatten': True}, session=False)['sessionId']
      self._sessions.add(sid)
      self._browser.register_session(sid, self)
      self.session = sid
      for m in ('Page.enable', 'Runtime.enable', 'Log.enable'):
        self.send(m)
      self.send('Page.setLifecycleEventsEnabled', {'enabled': True})
      self.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': dpr,
                                                       'mobile': mobile})
      if mobile:
        self.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
      self.send('Emulation.setFocusEmulationEnabled', {'enabled': True})
    except BaseException:
      self.close()
      raise
    return self

  def grant(self, origin, permissions):
    self.send('Browser.grantPermissions', {'origin': origin, 'permissions': permissions}, session=False)

  def navigate(self, url, timeout=20):
    sid = self.session
    event_start = len(self.events)
    result = self.send('Page.navigate', {'url': url})
    self._navigations[sid] = {'requestedUrl': url, 'result': result}
    if result.get('errorText'):
      raise CDPError('page navigation failed' + self._navigation_diagnostics())
    loader = result.get('loaderId')
    if not loader:  # Same-document navigation has no new load event.
      return
    # An earlier document can finish while Chrome waits for the next response.
    # Wait for the main frame and the loader this navigation created.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      for e in self.events[event_start:]:
        if e.get('method') == 'Page.lifecycleEvent' and e.get('sessionId') == sid:
          params = e['params']
          if params['name'] == 'load' and params['frameId'] == result['frameId'] and params['loaderId'] == loader:
            return
      time.sleep(0.05)
    raise CDPError('page load timed out' + self._navigation_diagnostics())

  def _navigation_diagnostics(self):
    navigation = self._navigations.get(self.session)
    if navigation is None:
      return ''
    detail = dict(navigation)
    try:
      frame = self.send('Page.getFrameTree', timeout=2)['frameTree']['frame']
      detail['frame'] = {k: frame.get(k) for k in ('url', 'loaderId', 'unreachableUrl') if k in frame}
    except (CDPError, KeyError) as exc:
      detail['frameError'] = str(exc)
    try:
      result = self.send('Runtime.evaluate', {'returnByValue': True, 'expression': """({
        readyState: document.readyState,
        status: performance.getEntriesByType('navigation')[0]?.responseStatus ?? null,
        failedResources: performance.getEntriesByType('resource').filter(e => e.responseStatus >= 400)
          .slice(0, 10).map(e => ({path: new URL(e.name).pathname, status: e.responseStatus})),
      })"""}, timeout=2)
      detail['document'] = result.get('result', {}).get('value')
    except CDPError as exc:
      detail['documentError'] = str(exc)
    return '\nNavigation: ' + json.dumps(detail, ensure_ascii=False)

  def eval(self, expr, timeout=30):
    r = self.send('Runtime.evaluate', {'expression': expr, 'awaitPromise': True, 'returnByValue': True,
                                       'userGesture': True}, timeout=timeout)
    if 'exceptionDetails' in r:
      d = r['exceptionDetails']
      raise CDPError('eval failed: ' + str((d.get('exception') or {}).get('description') or d.get('text'))
                     + self._navigation_diagnostics())
    return r.get('result', {}).get('value')

  @staticmethod
  def _context_lost(exc):
    msg = str(exc).split('\n', 1)[0]
    return 'Execution context was destroyed' in msg or 'Cannot find context' in msg

  def _navigating(self, event_start):
    # A reload can replace the context between the failed predicate and this probe.
    try:
      if self.eval('document.readyState') != 'complete':
        return True
    except CDPError as exc:
      if self._context_lost(exc):
        return True
      raise
    return any(e.get('sessionId') == self.session and e.get('method') in (
      'Page.frameNavigated', 'Page.frameStartedLoading', 'Page.loadEventFired', 'Runtime.executionContextsCleared',
      'Runtime.executionContextDestroyed') for e in self.events[event_start:])

  def wait_for(self, expr, timeout=60, interval=0.1, diagnose=None):
    """Poll a JS predicate. On timeout, sample an optional JS expression or zero-argument callable."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      start = len(self.events)
      try:
        v = self.eval(expr)
      except CDPError as exc:
        if not self._context_lost(exc) and not (
            str(exc).startswith('eval failed: ReferenceError:') and self._navigating(start)):
          raise
      else:
        if v:
          return v
      time.sleep(min(interval, max(0, deadline - time.monotonic())))
    detail = ''
    if diagnose is not None:
      try:
        observed = diagnose() if callable(diagnose) else self.eval(diagnose, timeout=2)
        detail = '\nObserved: ' + repr(observed)[:1500]
      except Exception as exc:  # The original timeout still matters if the page went away.
        detail = '\nDiagnostic failed: ' + str(exc)[:500]
    raise CDPError('timed out waiting for ' + expr + detail + self._navigation_diagnostics())

  def click_in_place(self, selector):
    """Click the visible center without scrolling. Refuse to click through an overlay."""
    def point(at=None):
      hit = self.eval("""(() => {
        const el = document.querySelector(%s);
        if (!el) return {missing:true};
        const r = el.getBoundingClientRect();
        const left = Math.max(r.left, 0), top = Math.max(r.top, 0);
        const right = Math.min(r.right, innerWidth), bottom = Math.min(r.bottom, innerHeight);
        const [x,y] = %s || [(left + right) / 2, (top + bottom) / 2];
        const target = document.elementFromPoint(x, y);
        return {x, y, ok:right > left && bottom > top && el.contains(target),
                hit:target && target.tagName + '#' + target.id, scrollTop:el.parentElement?.scrollTop};
      })()""" % (json.dumps(selector), json.dumps(at)))
      if not hit.get('ok'):
        raise CDPError(f'cannot click {selector} in place: {hit}')
      return hit['x'], hit['y']

    x, y = point()
    self.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    point((x, y))  # Hover can replace the toolbar or move its controls.
    for kind in ('mousePressed', 'mouseReleased'):
      self.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def wait_scroll_settled(self, selector, frames=3, timeout=5):
    """Return scrollTop after consecutive frames at the same position on the same element."""
    if frames < 2:
      raise ValueError('need at least two frames')
    result = self.eval("""new Promise(resolve => {
      let previous, top, count = 0, frame;
      const timer = setTimeout(() => { cancelAnimationFrame(frame); resolve(null); }, %s);
      function sample() {
        const el = document.querySelector(%s);
        const now = el?.scrollTop;
        count = !el ? 0 : el === previous && now === top ? count + 1 : 1;
        previous = el;
        top = now;
        if (count >= %s) { clearTimeout(timer); resolve(top); }
        else frame = requestAnimationFrame(sample);
      }
      frame = requestAnimationFrame(sample);
    })""" % (int(timeout * 1000), json.dumps(selector), int(frames)), timeout=timeout + 1)
    if result is None:
      raise CDPError(f'scroll did not settle for {selector}' + self._navigation_diagnostics())
    return result

  def wait_dialog_ready(self, dialog_sel, control_sel, timeout=8):
    """Wait for open, then for an actionable control inside that dialog, sharing one deadline."""
    deadline = time.monotonic() + timeout
    dialog = f'document.querySelector({json.dumps(dialog_sel)})'
    self.wait_for(dialog + '?.open', timeout=timeout)
    state = """(() => {
      const d = %s, c = d?.querySelector(%s);
      return {open:!!d?.open, present:!!c, visible:!!c?.getClientRects().length,
              blocked:!!c?.closest(':disabled, [aria-disabled="true"], [inert], [aria-busy="true"]')};
    })()""" % (dialog, json.dumps(control_sel))
    self.wait_for(f'((s) => s.open && s.visible && !s.blocked)({state})',
                  timeout=max(0, deadline - time.monotonic()), diagnose=state)

  def answer(self, button, timeout=8):
    """Press this button of the question or error notice on show (alert-dialog.js). Returns the words above it."""
    found = ("[...document.querySelectorAll('dialog.alert-dialog[open] button')].find((b) => b.textContent === %s)"
             % json.dumps(button))
    self.wait_for('!!' + found, timeout=timeout)
    return self.eval("""(() => {
      const b = %s, words = [...b.closest('dialog').querySelectorAll('h2, p')].map((n) => n.textContent).join(' ');
      b.click();
      return words;
    })()""" % found)

  def tap(self, x, y):
    if os.name == 'nt' or sys.platform.startswith('linux'):
      # Headless Chrome on Windows and Linux (--headless=new) can emit touch/pointer events
      # without the subsequent click for synthesizeTapGesture. Pipeline touchStart+touchEnd
      # back-to-back so IPC latency under load never stretches a tap into a long press.
      if self._closed or self._browser is None:
        raise CDPError('Input.dispatchTouchEvent: browser closed')
      self._browser.send_batch([
        ('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]}),
        ('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []}),
      ], session_id=self.session)
      return
    # Chromium dispatches both ends immediately at duration 0. A positive duration
    # waits for another compositor tick, which can turn a short tap into a long press under load.
    self.send('Input.synthesizeTapGesture', {'x': x, 'y': y, 'duration': 0, 'gestureSourceType': 'touch'})

  def screenshot(self, path):
    data = self.send('Page.captureScreenshot', {'format': 'png', 'captureBeyondViewport': False})['data']
    with open(path, 'wb') as f:
      f.write(base64.b64decode(data))
    return path

  def console_problems(self):
    """Errors and CSP violations reported by the page (Log + Runtime domains)."""
    out = []
    for e in self.events:
      m, p = e.get('method'), e.get('params', {})
      if m == 'Log.entryAdded' and p.get('entry', {}).get('level') == 'error':
        entry = p['entry']
        out.append(entry.get('text', '') + (f" [{entry['url']}]" if entry.get('url') else ''))
      elif m == 'Runtime.exceptionThrown':
        d = p.get('exceptionDetails', {})
        out.append('exception: ' + str((d.get('exception') or {}).get('description') or d.get('text')))
      elif m == 'Runtime.consoleAPICalled' and p.get('type') == 'error':
        out.append('console.error: ' + ' '.join(str(a.get('value', a.get('description', ''))) for a in p.get('args', [])))
    return out

  def close(self):
    if self._closed:
      return
    self._closed = True
    browser = self._browser
    sessions = list(self._sessions)
    context_id = self.browser_context_id
    self.session = None
    self.browser_context_id = None
    self._sessions.clear()
    self._targets.clear()
    self._navigations.clear()
    if browser is None:
      return
    browser.unregister_sessions(sessions)
    if self._pooled:
      if context_id and browser.is_alive():
        try:
          browser.send('Target.disposeBrowserContext', {'browserContextId': context_id}, session_id=None, timeout=10)
        except (CDPError, OSError):
          browser.mark_unhealthy()
      _release_shared_browser(browser, self)
    else:
      browser.close()
