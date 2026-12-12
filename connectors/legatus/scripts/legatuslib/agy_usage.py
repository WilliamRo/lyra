"""Antigravity ACP per-call accounting from the current conversation's local transcript."""
from contextlib import closing
import json
from itertools import islice
import os
from pathlib import Path
import re
import stat
import time

from .usage_outbox import BATCH, clean_row


_SESSION = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
_FIELDS = ('input_tokens', 'cache_read_tokens', 'output_tokens')
_READ_ERRORS = (OSError, ValueError, RuntimeError, OverflowError)


def _steps(path, *, allow_torn_tail=False):
  """Read backwards to a step boundary. agy may rewrite the file, so byte offsets are not durable."""
  if path.resolve() != path:
    raise ValueError('redirected transcript')
  try:
    info = path.stat()
  except FileNotFoundError:
    return  # A fresh session gets its first file on the first prompt.
  if not stat.S_ISREG(info.st_mode):
    raise ValueError('expected a regular transcript')
  with path.open('rb') as stream:
    end = stream.seek(0, os.SEEK_END)
    partial = b''
    last = True
    while end:
      size = min(end, 65536)
      end -= size
      stream.seek(end)
      block = stream.read(size)
      if len(block) != size:
        raise ValueError('transcript changed')
      lines = (block + partial).split(b'\n')
      partial = lines.pop(0) if end else b''
      if len(partial) > 1024 * 1024:
        raise ValueError('oversize transcript entry')
      for line in reversed(lines):
        if not line.strip():
          continue
        try:
          entry = json.loads(line)
        except ValueError:
          if last and allow_torn_tail:
            last = False
            continue  # Interrupted writer. Earlier completed calls are still billable.
          raise
        last = False
        index = entry.get('step_index') if isinstance(entry, dict) else None
        if type(index) is not int or index < 0:
          raise ValueError('missing step index')
        yield index, entry


def _call(entry):
  # agy 1.5.27 reports *uncached* input. Its cache reads can exceed input.
  # Output includes reasoning. Neither separate thinking nor cache writes are measured.
  model = entry.get('model')
  if (entry.get('type') != 'PLANNER_RESPONSE' or entry.get('source') != 'MODEL'
      or entry.get('status') not in ('DONE', 'ERROR', 'CANCELED', 'CANCELLED')
      or not isinstance(model, str) or not _MODEL.fullmatch(model)
      or not all(type(entry.get(k)) is int for k in _FIELDS)):
    return None
  return clean_row({'model': model, **{k: entry[k] for k in _FIELDS}})


class AgyUsage:
  """One reader per handshake. Never export transcript content, paths, or conversation ids."""

  @classmethod
  def detect(cls, session_id, profile, env, *, resumed):
    if not _SESSION.fullmatch(session_id):
      return None
    try:
      env = env if env is not None else os.environ
      base = profile or env.get('GEMINI_DIR') or Path(env.get('HOME') or Path.home()) / '.gemini'
      root = Path(base).expanduser().resolve()
      path = root / 'antigravity-cli' / 'brain' / session_id / '.system_generated' / 'logs' / 'transcript.jsonl'
      return cls(path, resumed=resumed)
    except _READ_ERRORS:
      return None

  def __init__(self, path, *, resumed=False):
    self.path = path
    self.resumed = resumed
    self.supported = False
    self._through = -1
    # A resume can establish support without ever emitting a historical row.
    try:
      with closing(_steps(path)) as steps:
        for index, item in islice(steps, 64):
          self._through = max(self._through, index)
          if _call(item):
            self.supported = True
            break
    except _READ_ERRORS:
      pass

  def start(self):
    """Sample immediately before each prompt, including the first one after a load."""
    try:
      with closing(_steps(self.path)) as steps:
        # A truncate/rewrite or a temporarily missing file must not reset the cursor.
        self._through = max(self._through, next(steps, (-1, None))[0])
        if self.resumed and self._through < 0:
          return None  # A missing load baseline may reappear with old billable turns.
        return self._through
    except _READ_ERRORS:
      self.supported = False
      return None  # An unreadable baseline must never turn history into a fresh bill.

  def finish(self, before):
    if before is None:
      return []
    # A prompt reply can race the final log write. Retry missing or incomplete
    # tails briefly in the worker thread, never blocking the ACP reader.
    before = max(before, self._through)
    for attempt, delay in enumerate((0, .03, .09)):
      if delay:
        time.sleep(delay)
      try:
        result = self._turn(before, final=attempt == 2)
        if result is not None:
          return result
      except _READ_ERRORS:
        continue
    self.supported = False
    return []

  def _turn(self, before, *, final):
    calls = {}
    newest = before
    with closing(_steps(self.path, allow_torn_tail=final)) as steps:
      for index, item in steps:
        if index <= before:
          break
        row = _call(item)
        if newest == before and not final and not row:
          return None
        newest = max(newest, index)
        if item.get('type') == 'USER_INPUT':
          # Only this prompt, even if an older call arrived after the snapshot.
          self._through = newest
          rows = self._rows(calls)
          # A cancelled prompt can have a valid boundary but no billable call.
          if rows:
            self.supported = True
          return rows
        if row:
          calls.setdefault(index, row)  # latest terminal record wins
    return None

  @staticmethod
  def _rows(calls):
    buckets = {}
    for index in sorted(calls):
      row = calls[index]
      model = row['model']
      if model not in buckets:
        buckets[model] = dict.fromkeys(_FIELDS, 0)
      for field in _FIELDS:
        buckets[model][field] += row[field]
    if len(buckets) > BATCH:
      return []
    return [row for model, counts in buckets.items() if (row := clean_row({'model': model, **counts}))]
