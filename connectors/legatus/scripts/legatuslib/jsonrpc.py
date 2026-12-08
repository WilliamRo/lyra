"""Bidirectional newline-delimited JSON-RPC 2.0 for an ACP child process."""

import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import subprocess

from .config import noninteractive_git_env


MAX_LINE = 8 * 1024 * 1024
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


async def _frames(stream):
  pending = bytearray()
  skipping = False
  emitted = 0
  while True:
    chunk = await stream.read(65536)
    if not chunk:
      if pending:
        _LOG.warning('Dropped unterminated ACP frame')
      return
    pieces = chunk.split(b'\n')
    for index, piece in enumerate(pieces):
      complete = index < len(pieces) - 1
      if not skipping:
        if len(pending) + len(piece) > MAX_LINE:
          _LOG.warning('Dropped oversized ACP frame')
          pending.clear()
          skipping = True
        else:
          pending.extend(piece)
      if complete:
        if not skipping and pending.strip():
          yield bytes(pending)
          emitted += 1
          if emitted % _FRAME_YIELD_EVERY == 0:
            await asyncio.sleep(0)
        pending.clear()
        skipping = False


class RpcError(Exception):
  def __init__(self, code, *, thinking_disabled=False, thread_fault=False, structured_non_thread_fault=False):
    self.code = code
    self.thinking_disabled = bool(thinking_disabled)
    self.thread_fault = bool(thread_fault)
    self.structured_non_thread_fault = bool(structured_non_thread_fault)
    super().__init__('RPC error ' + str(code))


class TransportError(Exception):
  def __init__(self, kind):
    self.kind = kind
    super().__init__(kind)


class Connection:
  def __init__(self, process, log, on_notification, on_request, *, envelope="strict", job=None, observer=None):
    self.observer = observer
    self.envelope = envelope
    self._job = job
    self.process = process
    self.on_notification = on_notification
    self.on_request = on_request
    self._pending = {}
    self._next_id = 1
    self.inbound_seq = 0
    self.last_response_seq = 0
    self._error = None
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
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    child_env = noninteractive_git_env(env, override=env is None)
    try:
      if envelope == 'lite' and os.name == 'nt':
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
      if job is not None:
        job.assign(child._transport.get_extra_info('subprocess'))
        resume_primary_thread(child.pid)
    except BaseException:
      log.close()
      if job is not None:
        job.close()
      if child is not None:
        if child.returncode is None:
          try:
            child.kill()
          except ProcessLookupError:
            pass
        await child.wait()
      raise
    return cls(child, log, on_notification, on_request, envelope=envelope, job=job, observer=observer)

  async def _drain_stderr(self, log):
    try:
      while True:
        data = await self.process.stderr.read(8192)
        if not data:
          break
        log.emit(logging.LogRecord('acp', logging.INFO, '', 0, data.decode('utf-8', 'replace').rstrip(), (), None))
    finally:
      log.close()

  async def _write(self, message):
    if self.observer:
      self.observer("out", message)
    if self._error:
      raise TransportError(self._error)
    frame = json.dumps(message if self.envelope == 'lite' else dict(jsonrpc='2.0', **message), ensure_ascii=False, allow_nan=False)
    try:
      self.process.stdin.write(frame.encode('utf-8') + b'\n')
      await self.process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
      raise TransportError('agent_exited') from None

  async def request(self, method, params, timeout=30):
    ident = self._next_id
    self._next_id += 1
    future = asyncio.get_running_loop().create_future()
    self._pending[ident] = future
    try:
      async def exchange():
        await self._write({'id': ident, 'method': method, 'params': params})
        return await future
      return await asyncio.wait_for(exchange(), timeout)
    finally:
      self._pending.pop(ident, None)
      if not future.done():
        future.cancel()
      elif not future.cancelled():
        future.exception()

  async def notify(self, method, params):
    await self._write({'method': method, 'params': params})

  async def _dispatch(self, msg):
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
      data_info = data.get('codexErrorInfo') if isinstance(data, dict) else None
      if isinstance(data_info, dict):
        data_info = next(iter(data_info), None)
      data_code = data.get('code') if isinstance(data, dict) else None
      data_code_norm = data_code.strip().lower() if isinstance(data_code, str) and data_code.strip() else None
      structured_present = (isinstance(data_info, str) and bool(data_info)) or (data_code_norm is not None)
      structured_thread_fault = (data_info == 'threadNotFound' or data_code_norm == 'thread_not_found')
      if code not in (-32600, -32602):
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
      ))
    else:
      self.last_response_seq = self.inbound_seq
      future.set_result(msg['result'])

  async def _read(self):
    reason = 'agent_exited'
    try:
      async for frame in _frames(self.process.stdout):
        try:
          await self._dispatch(json.loads(frame.decode('utf-8')))
        except (ValueError, RecursionError):
          _LOG.warning('Dropped malformed ACP frame')
    except Exception:
      reason = 'protocol_error'
    finally:
      self._error = reason
      for pending in self._pending.values():
        if not pending.done():
          pending.set_exception(TransportError(reason))
      if self.process.returncode is None:
        try:
          self.process.kill()
        except ProcessLookupError:
          pass

  @property
  def disconnected(self):
    """Reader completion can be watched alongside an in-flight provider turn."""
    return self._reader

  @property
  def closed(self):
    return self._error is not None or self.process.returncode is not None

  def _signal_tree(self, force):
    if self._job is not None:
      self._job.terminate()
    elif self.envelope == 'lite' and os.name != 'nt':
      os.killpg(self.process.pid, signal.SIGKILL if force else signal.SIGTERM)
    elif force:
      self.process.kill()
    else:
      self.process.terminate()

  async def terminate(self, grace=5):
    if self.process.returncode is None:
      try:
        self._signal_tree(False)
      except ProcessLookupError:
        pass
    try:
      await asyncio.wait_for(self.process.wait(), grace)
    except asyncio.TimeoutError:
      try:
        self._signal_tree(True)
      except ProcessLookupError:
        pass
      await self.process.wait()

  async def close(self):
    self.process.stdin.close()
    try:
      await asyncio.wait_for(self.process.wait(), 5 if self.envelope == "lite" else 2)
    except asyncio.TimeoutError:
      await self.terminate()
    if self._job is not None:
      self._job.close()
      self._job = None
    await asyncio.gather(self._reader, self._stderr)
