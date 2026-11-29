# =============================================================================
# activity.py: Busy/idle gate fed by supported Claude Code hooks.
#   UserPromptSubmit -> busy; Stop -> idle; Notification(idle_prompt) -> idle.
#   Check-ins also report status.activity: the hook state plus the mtime of the
#   session transcript (a passive stat, no model tokens and no extra calls).
# =============================================================================

import json
import os
import time

from . import procwatch, store


STALE_BUSY_SEC = 1200.0
IDLE_SOURCES = {'Stop': 'stop', 'StopFailure': 'stop_failure', 'Notification': 'idle_prompt'}


def path_for(pid):
  return store.state_root() / 'activity' / f'claude-{int(pid)}.json'


def read(pid):
  return store.read_json(path_for(pid), None) if pid else None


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
  except Exception:  # noqa: BLE001 - fail open
    return None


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
