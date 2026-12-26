"""Meter one dsh 0.2.2-rc.5 ACP dispatch from its appended v4 Zstandard frames."""
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time

from .usage_outbox import BATCH, clean_row


AGENT = 'deepseek-harness-acp'
_ID = re.compile(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}')
_MODEL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}')
_MAX_COMPRESSED = 32 << 20
_MAX_DECODED = 64 << 20
_FLUSH_DELAYS = (0, .04, .12, .24, .4)
_ERRORS = (ValueError, OSError, RuntimeError, OverflowError, subprocess.SubprocessError)


def _project(cwd):
  # dsh-session-persistence-jsonl encodes JS UTF-16 code units, then truncates.
  raw = re.sub(r'[/\\:]+', '-', cwd).encode('utf-16-le')
  units = (chr(int.from_bytes(raw[i:i+2], 'little')) for i in range(0, len(raw), 2))
  text = ''.join(c if re.fullmatch(r'[A-Za-z0-9._-]', c) else '~%04X' % ord(c) for c in units)
  return '--' + (text.lstrip('-') or 'root')[:251] + '--'


def _read_output(pipe):
  # A short pipe read need not be EOF, including at a 64 KiB boundary.
  raw = io.BytesIO()
  while True:
    chunk = pipe.read(min(65536, _MAX_DECODED + 1 - raw.tell()))
    if not chunk:
      return raw.getvalue()
    raw.write(chunk)
    if raw.tell() > _MAX_DECODED:
      raise ValueError('oversized dsh log')


def _same_append(previous, current, offset):
  return ((previous[0] is None or current[:2] == previous[:2])
          and previous[2] <= current[2] <= offset + _MAX_COMPRESSED)


def _decode(stream):
  # Each fsynced append is a separate frame. Never pass a session path, the
  # provider environment, or a whole history to the decoder.
  binary = next((p for p in ('/usr/bin/zstd', '/opt/homebrew/bin/zstd', '/usr/local/bin/zstd')
                 if Path(p).is_file()), None)
  if not binary:
    raise OSError('zstd unavailable')
  with subprocess.Popen([binary, '-qdc', '-M32MB'], stdin=stream, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, env={},
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
    timer = threading.Timer(3, proc.kill)
    timer.start()
    try:
      raw = _read_output(proc.stdout)
      if proc.wait(timeout=1) or not raw.endswith(b'\n'):
        raise ValueError('incomplete dsh log')
      return raw
    finally:
      timer.cancel()
      if proc.poll() is None:
        proc.kill()


def _usage(data):
  sample = data.get('usage')
  if sample is None and isinstance(data.get('stream'), list):
    for record in reversed(data['stream']):
      if not isinstance(record, dict) or record.get('type') != 'chunk':
        continue
      chunk = record.get('chunk')
      if isinstance(chunk, dict) and chunk.get('type') == 'usage':
        sample = chunk.get('usage')
        break
  if not isinstance(sample, dict):
    return None
  keys = ('inputTokens', 'outputTokens', 'cacheReadTokens', 'cacheWriteTokens', 'reasoningTokens', 'totalTokens')
  if any(type(sample[k]) is not int or not 0 <= sample[k] <= 2**53-1 for k in keys if k in sample):
    return None
  inp, out, read, write, reasoning, total = (sample.get(k) for k in keys)
  if inp is None or out is None or (reasoning or 0) > out:
    return None
  known = inp + out + (read or 0) + (write or 0)
  if read is None or write is None:
    if total is None or total < known:
      return None
  elif total is not None and total != known:
    return None
  return dict(input_tokens=inp, output_tokens=out - (reasoning or 0), cache_read_tokens=read,
              cache_write_tokens=write, thinking_tokens=reasoning)


def _route(value):
  if isinstance(value, str) and value.startswith('['):
    pair = json.loads(value)
    value = pair[1] if isinstance(pair, list) and len(pair) == 2 else None
  return value if isinstance(value, str) and _MODEL.fullmatch(value) else None


def _turn(events, model):
  """Mirror deriveTurnTokenUsage's attempt boundaries. One missing sample invalidates the turn."""
  turn = step = None
  state = 'before'
  rows = []
  seq = None
  for event in events:
    if not isinstance(event, dict) or type(event.get('seq')) is not int or event['seq'] < 0:
      return None
    if seq is not None and event['seq'] != seq + 1:
      return None
    seq = event['seq']
    kind, data = event.get('type'), event.get('data')
    if kind not in ('turn/start', 'step/start', 'assistant/attempt', 'assistant/message',
                    'llm/retry', 'llm/retry-started', 'step/end', 'turn/end'):
      continue
    if not isinstance(data, dict) or type(data.get('turn')) is not int:
      return None
    if kind == 'turn/start' and state == 'before':
      turn, state = data['turn'], 'idle'
      continue
    if turn != data['turn']:
      return None
    if kind == 'turn/end' and state == 'idle':
      state = 'done'
      continue
    if type(data.get('step')) is not int:
      return None
    if kind == 'step/start' and state == 'idle':
      step, state = data['step'], 'open'
    elif step != data['step']:
      return None
    elif kind in ('assistant/attempt', 'assistant/message') and state == 'open':
      usage = _usage(data)
      if kind == 'assistant/message':
        source = (data.get('message') or {}).get('source') or {}
        route = _route(source.get('model')) if source.get('provider') else None
        state = 'message'
      else:
        # Interrupted attempts have no message.source. The ACP selection is
        # the only explicit route available for the request.
        route = _route(model)
        state = 'attempt'
      if not usage or not route or len(rows) >= BATCH:
        return None
      row = clean_row(dict(usage, model=route))
      if row:
        rows.append(row)
      elif any(usage.values()):
        return None
    elif kind == 'llm/retry' and state == 'attempt':
      state = 'retry'
    elif kind == 'llm/retry-started' and state == 'retry':
      state = 'open'
    elif kind == 'step/end' and state in ('message', 'attempt', 'retry'):
      state = 'idle'
    else:
      return None
  if state != 'done':
    return None
  return rows


class DshUsage:
  """One single-use watermark per dispatch. Never read prior turns for a resumed session."""
  def __init__(self, session_id, cwd, env, *, resumed, failed=False):
    self.state = 'failed' if failed else 'pending'
    self.last_missing = False
    self._watermark = None
    self._last_dispatch = None
    self.path = None
    self.session_id = session_id
    self.cwd = str(cwd)
    self.resumed = resumed
    if not _ID.fullmatch(session_id):
      return
    try:
      env = env if env is not None else os.environ
      root = Path(env.get('DSH_HOME') or Path(env.get('HOME') or Path.home()) / '.dsh').expanduser()
      if root.is_absolute():
        self.path = root.resolve() / 'sessions' / _project(self.cwd) / session_id / 'session.v4.jsonl.zstd'
    except _ERRORS:
      pass

  @property
  def supported(self):
    return self.state == 'measured'

  def _stat(self):
    if self.path is None or self.path.resolve() != self.path:
      raise ValueError('redirected session')
    info = self.path.lstat()
    if not stat.S_ISREG(info.st_mode):
      raise ValueError('expected session file')
    return info.st_dev, info.st_ino, info.st_size

  def start(self):
    self._watermark = None
    try:
      snapshot = self._stat()
      # Two dispatches at the same byte cannot distinguish a wholly late
      # previous turn from a new one. Require a fresh boundary to re-arm.
      if snapshot[2] and snapshot != self._last_dispatch:
        self._watermark = snapshot
    except FileNotFoundError:
      if not self.resumed:
        self._watermark = (None, None, 0)
    except _ERRORS:
      pass
    self.last_missing = self._watermark is None
    if self.last_missing:
      self.state = 'failed'
    return self._watermark

  def finish(self, before, model=None):
    if before is None or before is not self._watermark:
      return []
    self._watermark = None
    self._last_dispatch = before
    self.resumed = True
    # The ACP reply can beat the writer's last append. Keep the dispatch
    # offset fixed and pin the first observed file even on session/new.
    offset = before[2]
    observed = before
    deadline = time.monotonic() + 1
    for delay in _FLUSH_DELAYS:
      if delay:
        if time.monotonic() + delay > deadline:
          break
        time.sleep(delay)
      try:
        after = self._stat()
        if not _same_append(observed, after, offset):
          break
        observed = after
        if after[2] == offset:
          continue
        with self.path.open('rb', buffering=0) as stream:
          info = os.fstat(stream.fileno())
          observed = (info.st_dev, info.st_ino, info.st_size)
          if not stat.S_ISREG(info.st_mode) or not _same_append(after, observed, offset):
            break
          if observed != after:
            # Same file grew between lstat and open. Revalidate the new size.
            continue
          stream.seek(offset)
          raw = _decode(stream)
        observed = self._stat()
        if not _same_append(after, observed, offset):
          break
        if observed != after:
          continue
        events = (json.loads(line) for line in io.BytesIO(raw) if line.strip())
        if not offset:
          header = next(events, None)
          if (not isinstance(header, dict) or header.get('type') != 'session' or header.get('version') != 4
              or header.get('id') != self.session_id or header.get('cwd') != self.cwd or header.get('isSeeded')):
            break
        rows = _turn(events, model)
        if rows is not None:
          # A complete turn with no calls preserves even a previous failure.
          if rows:
            self.state = 'measured'
          return rows
      except (TypeError, AttributeError) + _ERRORS:
        continue
    self.state = 'failed'
    self.last_missing = True
    return []
