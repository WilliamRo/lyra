# =============================================================================
# activity.py: Busy/idle gate fed by supported Claude Code hooks.
#   UserPromptSubmit -> busy; Stop -> idle; Notification(idle_prompt) -> idle.
#   Check-ins also report status.activity: the hook state plus the mtime of the
#   session transcript (a passive stat, no model tokens and no extra calls).
#   turn_lock() keeps turn admission and a model switch mutually exclusive.
# =============================================================================

import contextlib
import json
import os
import time

try:
  import fcntl
except ImportError:  # Windows
  fcntl = None
try:
  import msvcrt
except ImportError:  # POSIX
  msvcrt = None

from . import procwatch, store


STALE_BUSY_SEC = 1200.0
# A prompt waits at most this long for a running model switch, then records its turn anyway.
# It must stay below the UserPromptSubmit hook timeout in SKILL.md (45 s) and above what a
# switch holds the lock for (model_adapter: catalog recheck 5 s + switch hook 25 s + 5 s grace).
TURN_LOCK_WAIT_SEC = 40.0
IDLE_SOURCES = {'Stop': 'stop', 'StopFailure': 'stop_failure', 'Notification': 'idle_prompt'}


def path_for(pid):
  return store.state_root() / 'activity' / f'claude-{int(pid)}.json'


def read(pid):
  return store.read_json(path_for(pid), None) if pid else None


def turn_lock_path(pid):
  return store.state_root() / 'activity' / f'claude-{int(pid)}.turn.lock'


def locking_supported():
  """flock on POSIX, msvcrt byte-range locks on Windows. Without either nothing switches."""
  return fcntl is not None or msvcrt is not None


def _lock_nb(fd):
  if fcntl is not None:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
  else:
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def _unlock(fd):
  if fcntl is not None:
    fcntl.flock(fd, fcntl.LOCK_UN)
  else:
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


class Gate:
  """The outcome of turn_lock: `held` is True (held), False (another holder kept it) or None
  (locking unavailable). `fd` is the locked descriptor; a switch runner inherits it on POSIX."""

  def __init__(self, held, fd=None):
    self.held, self.fd, self.transferred = held, fd, False

  def __bool__(self):
    return self.held is True

  def transfer(self):
    """A runner now shares the locked file description: from here this side only closes its
    descriptor. Unlocking it would release the lock for the runner too (flock is per open file
    description), so the lock ends when the last holder exits."""
    self.transferred = True


@contextlib.contextmanager
def turn_lock(pid, wait=0.0):
  """Exclusive gate between turn admission (UserPromptSubmit) and a model switch for one owner.

  A prompt proceeds whatever the outcome (after at most `wait` seconds); a switch runs only
  while the gate is held. On POSIX the lock follows the open file description, so a switch
  runner that inherited it keeps it until the runner exits, even if the daemon dies.
  """
  with file_lock(turn_lock_path(pid), wait) as gate:
    yield gate


@contextlib.contextmanager
def file_lock(path, wait):
  """Lock a stable file across processes; the OS releases it on exit."""
  fd = None
  if locking_supported():
    try:
      path.parent.mkdir(parents=True, exist_ok=True)
      fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
      fd = None
  if fd is None:
    yield Gate(None)
    return
  held = False
  try:
    deadline = time.monotonic() + max(0.0, wait)
    while True:
      try:
        _lock_nb(fd)
        held = True
        break
      except OSError:
        if time.monotonic() >= deadline:
          break
        time.sleep(0.05)
    gate = Gate(held, fd if held else None)
    yield gate
  finally:
    if held and not gate.transferred:
      try:
        _unlock(fd)
      except OSError:
        pass
    os.close(fd)


def _wait_for_switch(pid, deadline):
  """Wait (until `deadline`) while a switch runner recorded for this owner is still alive. On
  POSIX holding the turn lock already implies none is; this covers Windows, where a runner
  cannot inherit the lock from a daemon that died."""
  from . import model_adapter  # lazy: hooks stay light when nothing is switching
  handle = store.linked_handle_for_pid(pid)
  while handle and model_adapter.switch_running(handle) and time.monotonic() < deadline:
    time.sleep(0.1)


def handle_hook(raw, now=None, pid=None):
  """Hook entry point: never prints, never raises (a stuck hook stalls the session)."""
  try:
    now = time.time() if now is None else now
    try:
      data = json.loads(raw or '{}')
    except ValueError:
      data = {}
    event = str(data.get('hook_event_name') or '')
    pid = pid or procwatch.find_owner()
    if not pid or event not in ('UserPromptSubmit', 'Stop', 'StopFailure', 'Notification'):
      return None
    if event == 'UserPromptSubmit':
      # Admit the turn only once no model switch is running (or the wait ran out): the turn is
      # always recorded before this hook's own timeout.
      deadline = time.monotonic() + TURN_LOCK_WAIT_SEC
      with turn_lock(pid, wait=TURN_LOCK_WAIT_SEC):
        _wait_for_switch(pid, deadline)
        return _record(pid, event, data, now)
    return _record(pid, event, data, now)
  except Exception:  # noqa: BLE001 - fail open
    return None


def _record(pid, event, data, now):
  rec = read(pid) or {'pid': int(pid), 'state': 'unknown', 'cycles': 0}
  prev = rec.get('state')
  if event == 'UserPromptSubmit':
    rec['state'] = 'busy'
    rec['turn_started_at'] = now
    rec.pop('idle_source', None)
  else:
    rec['state'] = 'idle'
    rec['idle_source'] = IDLE_SOURCES[event]
    if prev == 'busy':
      rec['cycles'] = int(rec.get('cycles') or 0) + 1
      rec['last_turn_sec'] = round(now - float(rec.get('turn_started_at') or now), 3)
  if rec['state'] != prev or not rec.get('since'):
    rec['since'] = now
  rec['last_event'] = event
  rec['session_id'] = data.get('session_id') or rec.get('session_id')
  transcript = data.get('transcript_path')
  if isinstance(transcript, str) and transcript.endswith('.jsonl'):
    rec['transcript_path'] = transcript
  rec['updated_at'] = now
  store.write_json(path_for(pid), rec)
  return rec


def last_activity(rec):
  """Newest sign of life: the last hook event or the last write to the session transcript."""
  best = float(rec.get('updated_at') or 0) or None
  path = rec.get('transcript_path')
  if isinstance(path, str) and path.endswith('.jsonl'):
    try:
      mtime = os.stat(path).st_mtime
    except OSError:
      mtime = None
    if mtime and (best is None or mtime > best):
      best = mtime
  return best


def gate(pid, now=None, stale_sec=STALE_BUSY_SEC):
  """Summarize the gate: state busy|idle|unknown, verified after one busy->idle cycle.

  A busy turn is stale only when neither a hook nor the transcript has moved for
  stale_sec, so a long tool-heavy turn keeps its busy state.
  """
  now = time.time() if now is None else now
  rec = read(pid)
  if not rec or not procwatch.is_alive(pid):
    return {'state': 'unknown', 'verified': False, 'stale': False, 'updated_at': None, 'cycles': 0}
  state = rec.get('state', 'unknown')
  updated = float(rec.get('updated_at') or 0)
  stale = state == 'busy' and now - (last_activity(rec) or updated) > stale_sec
  return {
    'state': 'unknown' if stale else state,
    'verified': int(rec.get('cycles') or 0) >= 1,
    'stale': stale,
    'updated_at': updated or None,
    'cycles': int(rec.get('cycles') or 0),
  }


def turn_running(pid, now=None):
  """True unless the gate reads a fresh idle: a busy, stale or unknown turn never gets switched."""
  return gate(pid, now=now)['state'] != 'idle'


def activity_status(pid, now=None):
  """status.activity for a check-in: {state, since, last_activity_at, turn_started_at, idle_source}.

  Built from the hook record and one stat() of the transcript, so reporting it
  costs no model tokens and no extra requests. Unknown values are omitted.
  """
  now = time.time() if now is None else now
  rec = read(pid)
  if not rec or not procwatch.is_alive(pid):
    return {'state': 'unknown'}
  state = gate(pid, now=now)['state']
  out = {'state': state if state in ('busy', 'idle') else 'unknown',
         'since': rec.get('since') or rec.get('updated_at'),
         'last_activity_at': last_activity(rec)}
  if out['state'] == 'busy':
    out['turn_started_at'] = rec.get('turn_started_at')
  elif out['state'] == 'idle':
    out['idle_source'] = rec.get('idle_source')
  return {k: v for k, v in out.items() if v is not None}


def advertise(pid, setting='auto', now=None):
  """Offer jump only with a verified, fresh gate; otherwise queue only."""
  g = gate(pid, now=now)
  if setting == 'queue' or not g['verified'] or g['stale'] or g['state'] == 'unknown':
    return ['queue'], g
  return ['queue', 'jump'], g
