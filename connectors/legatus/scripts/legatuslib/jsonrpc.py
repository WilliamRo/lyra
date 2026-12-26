"""Bidirectional newline-delimited JSON-RPC 2.0 for an ACP child process."""

import asyncio
from collections import deque
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import subprocess

from .config import noninteractive_git_env
from .verification import (
    MAX_ERROR_TEXT_CHARS,
    VERIFICATION_ERROR_KIND,
    detect_provider_error_verification,
    extract_error_text,
)


MAX_LINE = 8 * 1024 * 1024
FRAME_HEAD_BYTES = 4096
_LOG = logging.getLogger(__name__)


_FRAME_YIELD_EVERY = 16
_THREAD_ID_TOK = (
    r'(?:\'[^\'\s]{1,80}\'|"[^"\s]{1,80}"|`[^`\s]{1,80}`'
    r'|(?=[a-z0-9_-]*\d)[a-z0-9_-]{1,80})'
)
_ROLLOUT_ID_TOK = (
    r'(?:\'[^\'\s]{1,80}\'|"[^"\s]{1,80}"|`[^`\s]{1,80}`'
    r'|[a-z0-9][a-z0-9_-]{0,79})'
)
_WORD_START = r'(?<![./\\-])\b'
_CLAUSE_START = (
    r'(?:(?:^|(?<=[:;(\[\n]))\s*|(?:(?<=[.,!?])|(?<=\s-)|(?<=\bbecause))\s+)'
)
_CLAUSE_END = r'(?=$|\.(?=$|\s|[)\]])|\)(?=$|[.,;:!?](?=$|\s)))'
_COLON_OR_END = r'(?=$|:(?=$|\s)|\.(?=$|\s|[)\]])|\)(?=$|[.,;:!?](?=$|\s)))'
_THREAD_FAULT_RE = re.compile(
    r'(?:'
    + _WORD_START + r'thread_not_found' + _COLON_OR_END
    + r'|' + _WORD_START + r'(?:no\s+rollout\s+found|rollout\s+not\s+found)\s+for\s+thread'
    r'(?:'
    r'[\s_-]?id(?:(?::\s*|\s+)' + _ROLLOUT_ID_TOK + r')?' + _CLAUSE_END
    + r'|(?::\s*|\s+)' + _THREAD_ID_TOK + _CLAUSE_END
    + r'|' + _CLAUSE_END
    + r')'
    + r'|' + _WORD_START + r'(?:unknown|invalid|expired|closed|corrupt(?:ed)?|no\s+such)\s+thread(?:[\s_-]?id)?'
    r'(?:(?::\s*|\s+)' + _THREAD_ID_TOK + r')?' + _CLAUSE_END
    + r'|' + _WORD_START + r'(?:unknown|invalid|missing|expired|closed|corrupt(?:ed)?|no\s+such)\s+thread\s+rollout'
    + _CLAUSE_END
    + r'|' + _CLAUSE_START +
    r'(?:(?:the|this|that)\s+)?'
    r'(?:(?:requested|specified|target|given|supplied|saved|resumed)\s+)?'
    r'(?:'
    r'thread(?:\s+' + _THREAD_ID_TOK + r')?'
    r'\s+(?:(?:is|was|has(?:\s+been)?|already)\s+)?'
    r'(?:(?:not\s+found|does\s+not\s+exist)' + _COLON_OR_END
    + r'|(?:unknown|invalid|missing|expired|closed|corrupt(?:ed)?)' + _CLAUSE_END + r')'
    + r'|thread(?:[\s_-]?id|\s+rollout)'
    r'(?:\s+' + _THREAD_ID_TOK + r')?'
    r'\s+(?:(?:is|was|has(?:\s+been)?|already)\s+)?'
    r'(?:not\s+found|does\s+not\s+exist|unknown|invalid|expired|closed|corrupt(?:ed)?)' + _CLAUSE_END
    + r'|thread\s+rollout'
    r'(?:\s+' + _THREAD_ID_TOK + r')?'
    r'\s+(?:(?:is|was|has(?:\s+been)?|already)\s+)?missing' + _CLAUSE_END
    + r')'
    + r')'
)


# Match only the app-server's top-level response prefix. A request or notification
# can contain arbitrary nested ids, none of which identifies a pending response.
_RESPONSE_HEAD = re.compile(
    rb'^\s*\{\s*(?:"jsonrpc"\s*:\s*"2\.0"\s*,\s*)?"id"\s*:\s*'
    rb'(\d{1,18})\s*,\s*"(result|error)"\s*:'
)


class _ResponseEnvelope:
  """Collect outer JSON fields while discarding nested values, even across reads."""
  _outside = re.compile(rb'["{}\[\]]')
  _inside = re.compile(rb'["\\]')

  def __init__(self):
    self.header = bytearray()
    self.closers = []
    self.quoted = self.escaped = False

  def _keep(self, data, start, end):
    if len(self.header) + end - start > FRAME_HEAD_BYTES:
      self.header = None
    else:
      self.header.extend(data[start:end])

  def feed(self, data):
    if self.header is None or not data:
      return
    pos = int(self.escaped)
    self.escaped = False
    start = 0 if len(self.closers) <= 1 else None
    while pos < len(data):
      token = (self._inside if self.quoted else self._outside).search(data, pos)
      if token is None:
        break
      i, pos = token.start(), token.end()
      ch = data[i]
      if ch == ord('"'):
        self.quoted = not self.quoted
      elif self.quoted:
        self.escaped = pos == len(data)
        pos += 1  # Skip the escaped byte, including when it starts the next chunk.
      elif ch in b'{[':
        if len(self.closers) == 1:
          self._keep(data, start, pos)
          if self.header is None:
            return
          start = None
        if len(self.closers) >= 256:
          self.header = None
          return
        self.closers.append(ord('}') if ch == ord('{') else ord(']'))
      else:
        if not self.closers or self.closers.pop() != ch:
          self.header = None
          return
        if len(self.closers) == 1:
          start = i
    if start is not None:
      self._keep(data, start, len(data))

  def response(self):
    if self.header is None or self.closers or self.quoted:
      return None
    try:
      msg = json.loads(self.header)
    except (ValueError, RecursionError):
      return None
    if (isinstance(msg, dict) and type(msg.get('id')) is int and 'method' not in msg
        and msg.get('jsonrpc', '2.0') == '2.0' and ('result' in msg) != ('error' in msg)):
      return msg['id'], 'result' in msg
    return None


def thread_log_id(thread_id):
  # Only UUIDs are logged verbatim. Other ids may contain provider text.
  if not isinstance(thread_id, str):
    return "unknown"
  if re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", thread_id):
    return thread_id
  return "sha256-" + hashlib.sha256(thread_id.encode("utf-8", "surrogatepass")).hexdigest()[:16]


async def _frames(stream, reject=None):
  pending = bytearray()
  skipped = 0
  dropped_thread = None
  envelope = None
  emitted = 0
  while True:
    chunk = await stream.read(65536)
    if not chunk:
      if pending or skipped:
        _LOG.warning('Dropped unterminated ACP frame')
      return
    pieces = chunk.split(b'\n')
    for index, piece in enumerate(pieces):
      complete = index < len(pieces) - 1
      if skipped:
        skipped += len(piece)
        if envelope is not None:
          envelope.feed(piece)
      elif len(pending) + len(piece) > MAX_LINE:
        skipped = len(pending) + len(piece)
        if reject is not None:
          head = pending[:FRAME_HEAD_BYTES]
          head.extend(piece[:FRAME_HEAD_BYTES - len(head)])
          match = _RESPONSE_HEAD.match(head)
          if match:
            dropped_thread = reject(int(match[1]), match[2] == b'result', skipped)
          else:
            envelope = _ResponseEnvelope()
            envelope.feed(pending)
            envelope.feed(piece)
        pending.clear()
      else:
        pending.extend(piece)
      if complete:
        if skipped:
          if envelope is not None:
            response = envelope.response()
            if response is not None:
              dropped_thread = reject(*response, skipped)
            else:
              _LOG.warning('Oversized frame has no identifiable response id')
            envelope = None
          if dropped_thread:
            _LOG.warning('Dropped oversized Codex resume thread=%s bytes=%d reason=codex_resume_frame_too_large',
                         dropped_thread, skipped)
            dropped_thread = None
          else:
            _LOG.warning('Dropped oversized ACP frame (%d bytes)', skipped)
          skipped = 0
        elif pending and not pending.isspace():
          frame, pending = pending, bytearray()
          yield frame
          del frame
          emitted += 1
          if emitted % _FRAME_YIELD_EVERY == 0:
            await asyncio.sleep(0)
        pending.clear()


class RpcError(Exception):
  def __init__(self, code, *, thinking_disabled=False, thread_fault=False, structured_non_thread_fault=False,
               exclude_turns_unsupported=False, frame_bytes=None,
               verification_required=False, verification_category=None):
    self.code = code
    self.thinking_disabled = bool(thinking_disabled)
    self.thread_fault = bool(thread_fault)
    self.structured_non_thread_fault = bool(structured_non_thread_fault)
    self.exclude_turns_unsupported = exclude_turns_unsupported
    self.frame_bytes = frame_bytes
    self.verification_required = bool(verification_required)
    self.verification_category = verification_category if self.verification_required else None
    if self.verification_required:
      self.kind = VERIFICATION_ERROR_KIND
    super().__init__('RPC error ' + str(code))


class TransportError(Exception):
  def __init__(self, kind, *, verification_category=None):
    self.kind = kind
    self.verification_category = verification_category
    super().__init__(kind)


class ResumeFrameTooLarge(TransportError):
  def __init__(self, request_id, frame_bytes):
    self.request_id = request_id
    self.frame_bytes = frame_bytes  # Lower bound when the line is still arriving.
    super().__init__('codex_resume_frame_too_large')


class Connection:
  def __init__(self, process, log, on_notification, on_request, *, envelope="strict", job=None, observer=None):
    self.observer = observer
    self.envelope = envelope
    self._job = job
    self._pgid = process.pid if (job is None and os.name != "nt") else None
    self.process = process
    self.on_notification = on_notification
    self.on_request = on_request
    self._pending = {}
    self._resuming_threads = {}
    self._next_id = 1
    self.inbound_seq = 0
    self.last_response_seq = 0
    self._error = None
    self._verification_category = None
    self._recent_stderr = deque(maxlen=32)
    self._recent_stderr_chars = 0
    self._reader = asyncio.create_task(self._read())
    self._stderr = asyncio.create_task(self._drain_stderr(log))

  @classmethod
  async def open(cls, argv, cwd, log_path, on_notification, on_request, *, env=None, envelope="strict", observer=None):
    if envelope not in ("strict", "lite"):
      raise ValueError("unknown RPC envelope")
    if isinstance(argv, (str, bytes)) or not argv:
      raise ValueError('expected a nonempty command argument list')
    path = Path(log_path) if log_path is not None else None
    if path is not None:
      path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    def private_opener(name, flags):
      return os.open(name, flags, 0o600)
    class PrivateLog(RotatingFileHandler):
      def _open(self):
        return open(self.baseFilename, self.mode, encoding='utf-8', opener=private_opener)
    log = PrivateLog(path, maxBytes=1024 * 1024, backupCount=2, encoding='utf-8') if path is not None else logging.NullHandler()
    job = child = None
    pgid = None
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    child_env = noninteractive_git_env(env, override=env is None)
    try:
      if os.name == 'nt':
        from lyralib.switch_runner import Job
        from .windows_job import CREATE_SUSPENDED, resume_primary_thread
        job = Job.create(None)
        job.kill_on_close()
        flags |= CREATE_SUSPENDED
      child = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=child_env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024,
        start_new_session=os.name != 'nt',
        creationflags=flags)
      if os.name != 'nt':
        pgid = child.pid
      if job is not None:
        job.assign(child._transport.get_extra_info('subprocess'))
        resume_primary_thread(child.pid)
    except BaseException:
      log.close()
      if job is not None:
        try:
          job.terminate()
        except OSError:
          pass
      if pgid is not None:
        try:
          os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
          pass
      if job is not None:
        try:
          job.close()
        except OSError:
          pass
      if child is not None:
        if child.returncode is None:
          try:
            child.kill()
          except (ProcessLookupError, OSError):
            pass
        try:
          await asyncio.wait_for(child.wait(), 2.0)
        except Exception:
          pass
      raise
    return cls(child, log, on_notification, on_request, envelope=envelope, job=job, observer=observer)

  def clear_recent_stderr(self):
    self._recent_stderr.clear()
    self._recent_stderr_chars = 0

  def recent_stderr_text(self):
    return '\n'.join(self._recent_stderr)

  def _remember_stderr(self, text):
    if not text:
      return
    piece = text[-4096:]
    while self._recent_stderr and (
      self._recent_stderr_chars + len(piece) > MAX_ERROR_TEXT_CHARS
      or len(self._recent_stderr) >= self._recent_stderr.maxlen
    ):
      dropped = self._recent_stderr.popleft()
      self._recent_stderr_chars = max(0, self._recent_stderr_chars - len(dropped))
    self._recent_stderr.append(piece)
    self._recent_stderr_chars += len(piece)

  async def _drain_stderr(self, log):
    try:
      while True:
        data = await self.process.stderr.read(8192)
        if not data:
          break
        decoded = data.decode('utf-8', 'replace').rstrip()
        self._remember_stderr(decoded)
        log.emit(logging.LogRecord('acp', logging.INFO, '', 0, decoded, (), None))
    finally:
      log.close()

  async def _write(self, message):
    if self.observer:
      self.observer("out", message)
    if self._error:
      raise TransportError(self._error, verification_category=self._verification_category)
    frame = json.dumps(message if self.envelope == 'lite' else dict(jsonrpc='2.0', **message), ensure_ascii=False, allow_nan=False)
    try:
      self.process.stdin.write(frame.encode('utf-8') + b'\n')
      await self.process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
      vcat = detect_provider_error_verification(self.recent_stderr_text())
      if vcat:
        raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat) from None
      raise TransportError('agent_exited') from None

  async def request(self, method, params, timeout=30):
    ident = self._next_id
    self._next_id += 1
    future = asyncio.get_running_loop().create_future()
    self._pending[ident] = future
    if self.envelope == 'lite' and method == 'thread/resume':
      self._resuming_threads[ident] = params.get("threadId")
    try:
      async def exchange():
        await self._write({'id': ident, 'method': method, 'params': params})
        return await future
      return await asyncio.wait_for(exchange(), timeout)
    finally:
      self._pending.pop(ident, None)
      self._resuming_threads.pop(ident, None)
      if not future.done():
        future.cancel()
      elif not future.cancelled():
        future.exception()

  async def notify(self, method, params):
    await self._write({'method': method, 'params': params})

  async def _dispatch(self, msg, frame_bytes=None):
    if self.observer and isinstance(msg, dict):
      self.observer("in", msg)
    if not isinstance(msg, dict) or msg.get('jsonrpc', '2.0' if self.envelope == 'lite' else None) != '2.0':
      raise ValueError('invalid JSON-RPC envelope')
    self.inbound_seq += 1
    ident = msg.get('id')
    if 'id' in msg and type(ident) not in (int, str):
      raise ValueError('invalid RPC id')
    if 'method' in msg:
      method = msg['method']
      params = msg.get('params', {})
      if not isinstance(method, str) or not isinstance(params, dict):
        raise ValueError('invalid ACP call')
      if 'id' not in msg:
        self.on_notification(method, params)
        return
      try:
        result = self.on_request(method, params)
        response = {'result': result}
      except RpcError as exc:
        response = {'error': {'code': exc.code, 'message': 'Method not found' if exc.code == -32601 else 'Request rejected'}}
      await self._write(dict(id=ident, **response))
      return
    if 'id' not in msg or ('result' in msg) == ('error' in msg):
      raise ValueError('invalid RPC response')
    future = self._pending.get(ident)
    if future is None or future.done():
      return  # Late response after a timeout or cancellation.
    if 'error' in msg:
      err = msg['error']
      code = err.get('code') if isinstance(err, dict) else -32603
      detail = err.get('message') if isinstance(err, dict) else None
      data = err.get('data') if isinstance(err, dict) else None
      lower = detail.lower() if isinstance(detail, str) else ''
      thinking_disabled = (
        code == -32602 and 'thinking' in lower and 'disabled' in lower
      )
      exclude_turns_unsupported = code in (-32600, -32602) and (
        lower == 'thread/resume.excludeturns requires experimentalapi capability'
        or re.search(r"""\bunknown field ["'`]excludeturns["'`]""", lower) is not None
      )
      data_info = data.get('codexErrorInfo') if isinstance(data, dict) else None
      if isinstance(data_info, dict):
        data_info = next(iter(data_info), None)
      data_code = data.get('code') if isinstance(data, dict) else None
      data_code_norm = data_code.strip().lower() if isinstance(data_code, str) and data_code.strip() else None
      structured_present = (isinstance(data_info, str) and bool(data_info)) or (data_code_norm is not None)
      structured_thread_fault = (data_info == 'threadNotFound' or data_code_norm == 'thread_not_found')
      verification_cat = detect_provider_error_verification(extract_error_text((detail, data)))
      if verification_cat or code not in (-32600, -32602):
        thread_fault = False
        structured_non_thread_fault = False
      elif structured_thread_fault:
        thread_fault = True
        structured_non_thread_fault = False
      elif structured_present:
        thread_fault = False
        structured_non_thread_fault = True
      else:
        thread_fault = bool(_THREAD_FAULT_RE.search(lower))
        structured_non_thread_fault = False
      future.set_exception(RpcError(
        code,
        thinking_disabled=thinking_disabled,
        thread_fault=thread_fault,
        structured_non_thread_fault=structured_non_thread_fault,
        exclude_turns_unsupported=exclude_turns_unsupported, frame_bytes=frame_bytes,
        verification_required=bool(verification_cat),
        verification_category=verification_cat,
      ))
    else:
      self.last_response_seq = self.inbound_seq
      future.set_result(msg['result'])

  def _reject_large(self, ident, success, size):
    future = self._pending.get(ident)
    if future is None or future.done():
      return
    if ident in self._resuming_threads and success:
      future.set_exception(ResumeFrameTooLarge(ident, size))
      return thread_log_id(self._resuming_threads[ident])
    # An oversized error or a reply to a different RPC cannot retire the thread.
    future.set_exception(TransportError('rpc_frame_too_large'))

  async def _read(self):
    reason = 'agent_exited'
    try:
      reject = self._reject_large if self.envelope == 'lite' else None
      async for frame in _frames(self.process.stdout, reject):
        try:
          msg = json.loads(frame.decode('utf-8'))
          await self._dispatch(msg, len(frame))
          del msg
        except (ValueError, RecursionError):
          _LOG.warning('Dropped malformed ACP frame')
        finally:
          del frame
    except TransportError as exc:
      reason = exc.kind
    except Exception:
      reason = 'protocol_error'
    finally:
      if reason == 'agent_exited':
        if not self._stderr.done() and not detect_provider_error_verification(self.recent_stderr_text()):
          try:
            await asyncio.wait_for(asyncio.shield(self._stderr), 0.15)
          except Exception:
            pass
        vcat = detect_provider_error_verification(self.recent_stderr_text())
        if vcat:
          reason = VERIFICATION_ERROR_KIND
          self._verification_category = vcat
      self._error = reason
      for pending in self._pending.values():
        if not pending.done():
          pending.set_exception(TransportError(reason, verification_category=self._verification_category))
      if reason in ('agent_exited', VERIFICATION_ERROR_KIND):
        await self._wait_process_exit(0.5)
      if self.process.returncode is None or self._job is not None or self._pgid is not None:
        try:
          self._signal_tree(True)
        except (ProcessLookupError, OSError):
          pass
        await self._wait_tree(2.0)

  @property
  def disconnected(self):
    """Reader completion can be watched alongside an in-flight provider turn."""
    return self._reader

  @property
  def closed(self):
    return self._error is not None or self.process.returncode is not None

  async def _wait_process_exit(self, timeout):
    """Wait for the leader's returncode without requiring every inherited stdio pipe to close."""
    if self.process.returncode is not None:
      return True
    deadline = asyncio.get_running_loop().time() + max(0.0, float(timeout))
    while self.process.returncode is None:
      remaining = deadline - asyncio.get_running_loop().time()
      if remaining <= 0:
        return False
      await asyncio.sleep(min(0.02, remaining))
    return True

  async def _wait_pgid_empty(self, timeout):
    deadline = asyncio.get_running_loop().time() + max(0.0, float(timeout))
    while self._pgid is not None:
      try:
        os.killpg(self._pgid, 0)
      except ProcessLookupError:
        self._pgid = None
        break
      except OSError:
        break
      if asyncio.get_running_loop().time() >= deadline:
        break
      await asyncio.sleep(0.02)

  async def _wait_job_empty(self, timeout):
    deadline = asyncio.get_running_loop().time() + max(0.0, float(timeout))
    while self._job is not None:
      try:
        active = self._job.active()
      except OSError:
        break
      if active <= 0:
        break
      if asyncio.get_running_loop().time() >= deadline:
        break
      await asyncio.sleep(0.02)

  async def _wait_tree(self, timeout):
    if self._pgid is not None:
      await self._wait_pgid_empty(timeout)
    if self._job is not None:
      await self._wait_job_empty(timeout)

  def _signal_tree(self, force):
    if self._job is not None:
      try:
        self._job.terminate()
      except OSError:
        pass
      return
    if self._pgid is not None:
      try:
        os.killpg(self._pgid, signal.SIGKILL if force else signal.SIGTERM)
      except ProcessLookupError:
        self._pgid = None
      except OSError:
        pass
      return
    if self.process.returncode is None:
      try:
        if force:
          self.process.kill()
        else:
          self.process.terminate()
      except (ProcessLookupError, OSError):
        pass

  async def terminate(self, grace=5):
    if self.process.returncode is None or self._job is not None or self._pgid is not None:
      try:
        self._signal_tree(False)
      except (ProcessLookupError, OSError):
        pass
    exited = await self._wait_process_exit(grace)
    if self._pgid is not None:
      await self._wait_pgid_empty(min(grace, 2.0) if exited else 0.0)
    if not exited or self._pgid is not None or self._job is not None:
      try:
        self._signal_tree(True)
      except (ProcessLookupError, OSError):
        pass
      if not exited:
        await self._wait_process_exit(2.0)
      await self._wait_tree(2.0)
    if self._job is not None:
      try:
        if self._job.active() > 0:
          self._job.terminate()
      except OSError:
        pass
      await self._wait_job_empty(2.0)

  async def close(self):
    if self.process.stdin is not None and not self.process.stdin.is_closing():
      self.process.stdin.close()
    wait_grace = 5.0 if self.envelope == "lite" else 2.0
    if not await self._wait_process_exit(wait_grace):
      await self.terminate(grace=2.0)
    if self._pgid is not None:
      try:
        self._signal_tree(True)
      except (ProcessLookupError, OSError):
        pass
      await self._wait_pgid_empty(2.0)
      self._pgid = None
    if self._job is not None:
      try:
        if self._job.active() > 0:
          self._job.terminate()
      except OSError:
        pass
      await self._wait_job_empty(2.0)
      try:
        self._job.close()
      except OSError:
        pass
      self._job = None
    _, pending = await asyncio.wait((self._reader, self._stderr), timeout=2.0)
    for task in pending:
      task.cancel()
    if pending:
      await asyncio.gather(*pending, return_exceptions=True)
