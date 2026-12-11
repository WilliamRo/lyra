"""The service: poll the remote, queue the newest commit of each changed branch, run one at a time, report, recover.

State lives in one JSON file so a restart (or a power cut) loses nothing it needs: which tips were already handled, the
run in flight, and any report that could not be delivered yet.
"""

import fcntl
import json
import os
import signal
import threading
import time
from collections import OrderedDict
from pathlib import Path

from .gitcache import GitError
from .sandbox import remove_tree

UNREPORTED_LIMIT = 20
UNREPORTED_MAX_AGE = 24 * 3600


class Job:
  def __init__(self, branch, sha):
    self.branch, self.sha = branch, sha
    self.cancel = threading.Event()
    self.reason = ''
    self.commit = sha                          # the commit actually fetched, which can be newer than the polled one


class State:
  """The persisted part, written atomically after every change."""

  def __init__(self, path):
    self.path = Path(path)
    self.data = {'seen': {}, 'active': None, 'unreported': [], 'seeded': False}
    try:
      loaded = json.loads(self.path.read_text(encoding='utf-8'))
      if isinstance(loaded, dict):
        self.data.update({k: loaded[k] for k in self.data if k in loaded})
    except (OSError, ValueError):
      pass

  def save(self):
    tmp = self.path.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as handle:
      json.dump(self.data, handle)
      handle.flush()
      os.fsync(handle.fileno())
    os.replace(tmp, self.path)

  def __getitem__(self, key):
    return self.data[key]

  def __setitem__(self, key, value):
    self.data[key] = value


class Service:
  def __init__(self, cfg, git, reporter, executor, state_dir, log=print, clock=time.time):
    self.cfg, self.git, self.reporter, self.executor = cfg, git, reporter, executor
    self.state_dir, self.log, self.clock = Path(state_dir), log, clock
    self.state = State(self.state_dir / 'state.json')
    self.queue = OrderedDict()                 # branch -> sha, oldest change first
    self.active = None                         # the Job being run
    self.lock = threading.Lock()
    self.tries = {}                            # (branch, sha) -> failed starts
    self.wake = threading.Event()
    self.stop = threading.Event()
    self._flock = None

  # --- reporting ----------------------------------------------------------------------------------------------

  def send(self, payload, attempts=3):
    """(status, body); (None, {}) when the server could not be reached. Never raises."""
    delay = 1.0
    for i in range(attempts):
      try:
        status, body = self.reporter.post(payload)
      except (OSError, ValueError) as exc:
        self.log(f'report failed: {type(exc).__name__}')
        status, body = None, {}
      if status is not None and status < 500 and status != 429:
        return status, body
      if i + 1 < attempts:
        self.stop.wait(delay)
        delay *= 3
    return None, {}

  def remember_unreported(self, payload):
    items = [p for p in self.state['unreported'] if p.get('run_id') != payload.get('run_id')]
    items.append({'at': self.clock(), **payload})
    self.state['unreported'] = items[-UNREPORTED_LIMIT:]
    self.state.save()

  def flush_unreported(self):
    keep = []
    for item in self.state['unreported']:
      if self.clock() - item.get('at', 0) > UNREPORTED_MAX_AGE:
        continue
      payload = {k: v for k, v in item.items() if k != 'at'}
      status, _ = self.send(payload, attempts=1)
      if status is None:
        keep.append(item)
      elif status >= 400 and status not in (404, 409, 401, 403, 422):
        keep.append(item)
    if keep != self.state['unreported']:
      self.state['unreported'] = keep
      self.state.save()

  # --- the run hooks --------------------------------------------------------------------------------------------

  class Hooks:
    def __init__(self, service, job):
      self.s, self.job, self.run_id = service, job, None

    def created(self, pins, run_dir):
      s = self.s
      status, body = s.send({**pins.payload(), 'state': 'queued', 'checks': []})
      if status != 201:
        raise GitError(f'cannot register the run with Lyra (status {status})')
      self.run_id = body['run']['id']
      self.job.commit = pins.commit
      s.state['active'] = {'branch': pins.branch, 'commit': pins.commit, 'run_id': self.run_id,
                           'started_at': s.clock(), 'run_dir': str(run_dir)}
      s.state.save()
      return self.run_id

    def update(self, state, checks, numbers):
      s, job = self.s, self.job
      checks = list(checks)
      if state == 'cancelled':
        checks.append({'name': 'superseded', 'state': 'skipped', 'excerpt': job.reason or 'cancelled'})
      payload = {'run_id': self.run_id, 'state': state, 'checks': checks, **numbers}
      status, _ = s.send(payload, attempts=3 if state not in ('running',) else 1)
      if status is None and state in ('passed', 'failed', 'error', 'cancelled'):
        s.remember_unreported(payload)

  # --- recovery --------------------------------------------------------------------------------------------------

  def startup(self):
    """Take the single-instance lock, then undo whatever a crash or power cut left behind."""
    self.state_dir.mkdir(parents=True, exist_ok=True)
    self._flock = open(self.state_dir / 'service.lock', 'w')
    try:
      fcntl.flock(self._flock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
      raise SystemExit('another fast-ci service already uses this state directory')
    self.git.prepare()
    if getattr(self.git, 'seed_note', ''):
      self.log(self.git.seed_note)
    remove_tree(Path(self.cfg['work_dir']) / 'runs')                    # orphaned checkouts and temp folders
    active = self.state['active']
    if active:
      self.log(f"closing the run left open by the last stop ({active.get('branch')})")
      if active.get('run_id') is not None:
        status, _ = self.send({'run_id': active['run_id'], 'state': 'error', 'checks': [
          {'name': 'runner', 'state': 'error', 'excerpt': 'interrupted by a host or service restart'}]})
        if status is None:
          self.remember_unreported({'run_id': active['run_id'], 'state': 'error', 'checks': [
            {'name': 'runner', 'state': 'error', 'excerpt': 'interrupted by a host or service restart'}]})
      self.state['active'] = None                                       # its tip stays unseen, so it runs again
      self.state.save()
    self.flush_unreported()

  # --- polling ---------------------------------------------------------------------------------------------------

  def poll(self):
    """One look at the remote. Queues the newest commit of every changed branch and supersedes a stale run."""
    tips = self.git.ls_remote()
    with self.lock:
      if not self.state['seeded']:
        self.state['seeded'] = True
        if self.cfg['seed_on_first_start']:
          self.state['seen'] = dict(tips)
          self.state.save()
          self.log(f'first start: recorded {len(tips)} branch tips, only later pushes will run')
          return tips
        self.state.save()
      seen = self.state['seen']
      for branch in [b for b in self.queue if b not in tips]:
        del self.queue[branch]
      for branch, sha in tips.items():
        if seen.get(branch) == sha or (self.active and self.active.branch == branch and self.active.sha == sha):
          continue
        if self.queue.get(branch) != sha:
          self.queue.pop(branch, None)
          self.queue[branch] = sha
      while len(self.queue) > self.cfg['max_queue']:
        self.queue.popitem(last=False)
      act = self.active
      if act and not act.cancel.is_set():
        new = tips.get(act.branch)
        if new is None:
          act.reason, _ = f'the branch {act.branch} was deleted', act.cancel.set()
        elif new != act.sha:
          act.reason, _ = f'superseded by {new[:7]}', act.cancel.set()
    if self.queue:
      self.wake.set()
    return tips

  # --- the worker ------------------------------------------------------------------------------------------------

  def next_job(self):
    with self.lock:
      if not self.queue:
        return None
      branch, sha = self.queue.popitem(last=False)
      return Job(branch, sha)

  def process_next(self):
    """Run the oldest queued branch's newest commit. False when nothing was waiting."""
    job = self.next_job()
    if job is None:
      return False
    with self.lock:
      self.active = job
    hooks = Service.Hooks(self, job)
    retry = False
    try:
      state, checks, run_id = self.executor.execute(job, job.cancel, hooks)
      self.log(f'{job.branch} {job.sha[:7]}: {state}')
    except GitError as exc:
      tries = self.tries[(job.branch, job.sha)] = self.tries.get((job.branch, job.sha), 0) + 1
      retry = tries < 3
      self.log(f'{job.branch} {job.sha[:7]}: could not start ({exc})' + ('; will retry' if retry else '; giving up on this commit'))
    finally:
      with self.lock:
        self.active = None
        self.state['active'] = None
        if retry:
          self.queue.setdefault(job.branch, job.sha)
        else:
          self.state['seen'][job.branch] = job.commit
          self.tries.pop((job.branch, job.sha), None)
        self.state.save()
    return True

  def close(self):
    if self._flock is not None:
      self._flock.close()
      self._flock = None

  def run_forever(self):
    self.startup()
    worker = threading.Thread(target=self._work, daemon=True)
    worker.start()
    signal.signal(signal.SIGTERM, lambda *_: self.stop.set())
    while not self.stop.is_set():
      try:
        self.poll()
        self.flush_unreported()
      except Exception as exc:                         # noqa: BLE001 - a failed look at the remote never ends the service
        self.log(f'poll failed: {type(exc).__name__}: {exc}')
      self.stop.wait(self.cfg['poll_interval_sec'])
    with self.lock:
      if self.active:
        self.active.reason = 'the service is stopping'
        self.active.cancel.set()
    worker.join(timeout=30)

  def _work(self):
    while not self.stop.is_set():
      try:
        if not self.process_next():
          self.wake.wait(2)
          self.wake.clear()
      except Exception as exc:                         # noqa: BLE001 - one bad run must not stop the worker for good
        self.log(f'worker error, carrying on: {type(exc).__name__}: {exc}')
        self.stop.wait(5)
