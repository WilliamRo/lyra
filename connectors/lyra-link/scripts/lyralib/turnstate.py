"""Private, process-shared CLI limits for one Legatus delivery."""
from contextlib import contextmanager
import hashlib
import json
import time
import uuid

from . import activity, store


READ_LIMIT = 4
REPEAT_SECONDS = 2
STOP = 'Stop using the CLI and end this turn now. Legatus delivers subsequent messages.'


@contextmanager
def _locked(root):
  with activity.file_lock(root / '.legatus-turn.lock', wait=5) as gate:
    if not gate:
      raise RuntimeError('Managed turn state is busy. ' + STOP)
    yield


def _read(root):
  try:
    state = json.loads((root / store.LEGATUS_TURN_FILE).read_bytes())
    if (not isinstance(state, dict) or not state.get('turn_id') or not state.get('handle')
        or not isinstance(state.get('message_ids'), list) or not isinstance(state.get('peer_aliases'), list)
        or any(type(state.get(k)) is not int for k in ('message_id', 'conversation_id', 'reads', 'writes', 'blocks'))):
      raise ValueError()
    return state
  except FileNotFoundError:
    return None
  except (ValueError, OSError):
    raise RuntimeError('Cannot read managed turn state. ' + STOP) from None


def _save(root, state):
  store.atomic_write_bytes(root / store.LEGATUS_TURN_FILE, json.dumps(state).encode(), private_acl=True)


def start(root, handle, anchor, messages):
  sender = anchor.get('sender') or {}
  peers = []
  if anchor.get('conversation_kind') in ('agent_agent', 'owner_agent'):
    if sender.get('id') is not None:
      peers.append(str(sender['id']))
    peer_handle = (sender.get('handle') or '').strip().lower()
    if peer_handle:
      peers.append(peer_handle)
    if sender.get('kind') == 'owner':
      peers.append('owner')
  state = dict(turn_id=uuid.uuid4().hex, handle=handle, message_id=anchor['id'],
               message_ids=[m['id'] for m in messages], conversation_id=anchor['conversation_id'],
               peer_aliases=peers, started_at=time.time(), reads=0, blocks=0, writes=0)
  with _locked(root):
    _save(root, state)
  return state['turn_id']


def clear(root, turn_id=None):
  if not root.is_dir():
    return
  with _locked(root):
    if turn_id is None or (_read(root) or {}).get('turn_id') == turn_id:
      (root / store.LEGATUS_TURN_FILE).unlink(missing_ok=True)


def snapshot(root):
  with _locked(root):
    return _read(root)


def direct_peer(state, to):
  target = str(to).strip().removeprefix('@').lower()
  if target.isascii() and target.isdigit():
    target = str(int(target))
  return bool(target) and target in state['peer_aliases']


class Access:
  """Resolve the destination before accounting. Never hold a file lock during HTTP."""
  def __init__(self, root, state):
    self.root, self.turn_id = root, state['turn_id']
    self.state = state
    self.reserved = False
    self.dispatched = False

  def _current(self):
    state = _read(self.root)
    if state is None or state['turn_id'] != self.turn_id:
      raise RuntimeError('This managed turn has ended. ' + STOP)
    return state

  def account(self, kind, signature=None):
    with _locked(self.root):
      state = self._current()
      now = time.time()
      why = None
      if kind == 'active_reply':
        why = 'Legatus posts the reply for the active delivery.'
      elif kind == 'read':
        digest = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
        # At most READ_LIMIT accepted queries can enter this per-turn map.
        read_times = state.setdefault('read_times', {})
        if 'last_query' in state:  # An active record written before the per-query window.
          read_times[state.pop('last_query')] = state.pop('last_read_at')
        previous = read_times.get(digest)
        remaining = max(0, READ_LIMIT - state['reads'])
        if state['reads'] >= READ_LIMIT or (
            previous is not None and now - previous < REPEAT_SECONDS):
          detail = f'remaining_reads: {remaining}/{READ_LIMIT} remaining'
          if previous is not None and now - previous < REPEAT_SECONDS and state['reads'] < READ_LIMIT:
            detail += f'; repeat query within {REPEAT_SECONDS}s'
          why = f'Active-conversation read limit reached ({detail}).'
        else:
          read_times[digest] = now
          state['reads'] += 1
      elif kind == 'post':
        if state['writes'] or state.get('reserved'):
          why = 'Only one handoff post is allowed in the active conversation.'
        else:
          state['reserved'] = True
          self.reserved = True
      if why:
        state['blocks'] += 1
        state.setdefault('blocked_at', now)
      _save(self.root, state)
      self.state = state
    if why:
      raise RuntimeError(why + ' ' + STOP)

  def dispatch(self):
    if self.reserved:
      with _locked(self.root):
        self._current()
      self.dispatched = True

  def finish(self, *, sent=False, ambiguous=False):
    if not self.reserved:
      return
    with _locked(self.root):
      state = _read(self.root)
      if not state or state['turn_id'] != self.turn_id:
        return
      if sent or ambiguous:
        state['writes'] = 1
      if sent:
        state['side_channel_post_at'] = time.time()
      state.pop('reserved', None)
      _save(self.root, state)


def cli_access(root, handle):
  state = snapshot(root)
  if state is None:
    return None
  if state.get('handle') != handle:
    raise RuntimeError('Managed turn identity mismatch. ' + STOP)
  return Access(root, state)
