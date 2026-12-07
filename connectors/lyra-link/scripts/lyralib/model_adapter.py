# =============================================================================
# model_adapter.py: Agent-reported model catalog and turn-end model switching.
#   Zero hardcoded models: the catalog comes from a configured command or file
#   (config.json keys catalog_cmd / catalog_file) and a configured hook
#   (switch_cmd) performs the switch. Without them the agent reports
#   {"hot_switch": false, "models": [], "source": "unavailable"}.
#   Busy-turn invariant: a directive is never applied while a turn runs, and a
#   turn is never admitted while a switch runs (activity.turn_lock).
#   At most once: a request id whose switch started is never switched again; the
#   hook runs in switch_runner.py, which outlives a killed daemon and leaves its
#   exact result on disk.
# =============================================================================

import contextlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata

from . import activity, procwatch, store, switch_runner
from .client import LyraError


CATALOG_TIMEOUT_SEC = 20
# Under the turn lock a prompt waits for these (activity.TURN_LOCK_WAIT_SEC = 40 s, the
# UserPromptSubmit hook timeout in SKILL.md is 45 s): catalog recheck 5 + hook 25 + runner
# grace 3 + watchdog kill 2 = 35 s at most.
CATALOG_RECHECK_SEC = 5
SWITCH_TIMEOUT_SEC = 25
RUNNER_GRACE_SEC = 3
KILL_WAIT_SEC = 2
CONFIRM_SEC = 5                     # an unconfirmed runner gives up (without the hook) after this
APPLYING_ACK_TIMEOUT_SEC = 5
REDISCOVER_SEC = 600
LEDGER_KEEP = 50
RUNNER = Path(__file__).resolve().with_name('switch_runner.py')


def _argv(value):
  """A command as an argv list (never run through a shell)."""
  if isinstance(value, str) and value.strip():
    return shlex.split(value)
  if isinstance(value, list) and value and all(isinstance(a, str) and a for a in value):
    return list(value)
  return None


def _decode(raw):
  """Subprocess output as text; hooks may print any bytes."""
  return raw.decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else (raw or '')


def unavailable():
  return {'hot_switch': False, 'models': [], 'source': 'unavailable', 'updated_at': time.time()}


def _text(value, limit, required=False):
  """A bounded single-line string, None when optional and empty; ValueError when invalid."""
  if value is None or (not required and isinstance(value, str) and not value.strip()):
    if required:
      raise ValueError('missing value')
    return None
  if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
    raise ValueError('bad string')
  value = value.strip()
  if any(unicodedata.category(ch)[0] == 'C' for ch in value):
    raise ValueError('control characters')
  return value


def clean_catalog(raw):
  """The server's catalog rules, checked locally so a bad source never fails a check-in.

  Returns the normalized catalog, or None when it does not fit.
  """
  try:
    if not isinstance(raw, dict) or not isinstance(raw.get('hot_switch', False), bool):
      return None
    updated = raw.get('updated_at')
    if updated is not None and (type(updated) not in (int, float) or not math.isfinite(updated) or updated <= 0):
      return None
    models_in = raw.get('models', [])
    if not isinstance(models_in, list) or len(models_in) > 64:
      return None
    models, seen = [], set()
    for m in models_in:
      if not isinstance(m, dict):
        return None
      mid = _text(m.get('id'), 128, required=True)
      efforts_in = m.get('efforts') if m.get('efforts') is not None else []
      if mid in seen or not isinstance(efforts_in, list) or len(efforts_in) > 16:
        return None
      seen.add(mid)
      efforts = []
      for e in efforts_in:
        e = _text(e, 32, required=True)
        if e in efforts:
          return None
        efforts.append(e)
      default = _text(m.get('default_effort'), 32)
      if default is not None and default not in efforts:
        return None
      models.append({'id': mid, 'label': _text(m.get('label'), 128) or mid, 'efforts': efforts,
                     'default_effort': default, 'description': _text(m.get('description'), 160)})
    return {'hot_switch': raw.get('hot_switch', False), 'source': _text(raw.get('source'), 64),
            'updated_at': float(updated) if updated is not None else time.time(), 'models': models}
  except ValueError:
    return None


def discover_catalog(cfg, timeout=CATALOG_TIMEOUT_SEC):
  """The agent's catalog from catalog_cmd (stdout JSON) or catalog_file, else unavailable().

  A catalog only offers hot switching when a switch_cmd is configured to perform it and the
  platform can lock turn admission against a switch.
  """
  attempts = []
  argv = _argv(cfg.get('catalog_cmd'))
  if argv:
    attempts.append(('catalog_cmd', argv))
  if cfg.get('catalog_file'):
    attempts.append(('catalog_file', cfg['catalog_file']))
  for source, spec in attempts:
    try:
      if source == 'catalog_cmd':
        out = subprocess.run(spec, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
                             timeout=timeout)
        if out.returncode != 0:
          continue
        raw = json.loads(_decode(out.stdout))
      else:
        raw = json.loads(Path(spec).expanduser().read_text(encoding='utf-8'))
    except (OSError, ValueError, subprocess.SubprocessError):
      continue
    catalog = clean_catalog(raw)
    if catalog is None:
      continue
    catalog['source'] = catalog['source'] or source
    if not _argv(cfg.get('switch_cmd')) or not activity.locking_supported():
      catalog['hot_switch'] = False
    return catalog
  return unavailable()


def result_record(result, desired_model, desired_effort):
  """A switch_runner result as {ok, error, model, effort}. A JSON object on the hook's stdout
  may report the model/effort actually applied."""
  if not isinstance(result, dict) or not result.get('started'):
    error = result.get('error') if isinstance(result, dict) else None
    return {'ok': False, 'error': (error or 'switch hook did not run')[-240:], 'model': None, 'effort': None}
  if result.get('timed_out'):
    return {'ok': False, 'error': f'switch hook timed out after {SWITCH_TIMEOUT_SEC} s', 'model': None,
            'effort': None}
  stdout, stderr = result.get('stdout') or '', result.get('stderr') or ''
  if result.get('returncode') != 0:
    detail = stderr.strip() or stdout.strip() or f"exit status {result.get('returncode')}"
    return {'ok': False, 'error': detail[-240:], 'model': None, 'effort': None}
  applied = {'model': desired_model, 'effort': desired_effort}
  try:
    reported = json.loads(stdout) if stdout.strip() else None
  except ValueError:
    reported = None
  if isinstance(reported, dict):
    for key in ('model', 'effort'):
      if isinstance(reported.get(key), str) and reported[key].strip():
        applied[key] = reported[key].strip()
  return {'ok': True, 'error': None, **applied}


def switch_paths(work_dir, request_id):
  """The files of one switch, fixed before the runner starts so a claim can name them."""
  work = Path(work_dir)
  name = re.sub(r'[^A-Za-z0-9_-]', '_', request_id or '') or secrets.token_hex(6)
  return {k: str(work / f'{name}.{k}') for k in ('spec', 'result', 'confirm', 'hook_pid')}


def _claim_limit():
  return CONFIRM_SEC + SWITCH_TIMEOUT_SEC + RUNNER_GRACE_SEC + KILL_WAIT_SEC + 5


def _hook_record(paths_or_claim, now=None, started=None):
  """The recorded hook tree ({pid, pgid} on POSIX, {pid, job} on Windows), unless far too old."""
  path = paths_or_claim.get('hook_pid_path') or paths_or_claim.get('hook_pid')
  rec = store.read_json(path) if path else None
  if not isinstance(rec, dict) or not rec.get('pid'):
    return None
  if started is not None and (now or time.time()) - started >= _claim_limit():
    return None                       # far past any switch: the ids may belong to someone else now
  return rec


def _tree_alive(rec, job_handle=None):
  """True while any process of the hook's tree is left: its process group on POSIX, its job on
  Windows, not just the first pid (which may exit while a worker it started keeps running)."""
  if rec.get('job') and os.name == 'nt':
    return switch_runner.job_active(rec['job'], job_handle)
  if rec.get('pgid') and os.name == 'posix':
    return switch_runner.group_alive(rec['pgid'])
  return procwatch.is_alive(rec['pid'])


def _alive_hook(paths_or_claim, now=None, started=None, job_handle=None):
  """The recorded hook while any process of its tree may still be running, else None."""
  rec = _hook_record(paths_or_claim, now, started)
  return rec if rec is not None and _tree_alive(rec, job_handle) else None


def kill_hook(paths_or_claim, started=None, then=None, job_handle=None, job_name=None):
  """Stop a recorded hook's whole tree (killpg on POSIX, TerminateJobObject on Windows) and wait
  until none of it is left. `then()` runs between the signal and the wait (stopping a still-running
  runner lets the killed hook be reaped). True when nothing of the hook is left running.
  With the job this call holds (Windows), the job is checked even when no record was written."""
  rec = _alive_hook(paths_or_claim, started=started, job_handle=job_handle)
  if rec is None and job_handle is not None and os.name == 'nt' and switch_runner.job_active(job_name, job_handle):
    rec = {'pid': None, 'job': job_name}
  if rec is None:
    if then:
      then()
    return True
  try:
    if rec.get('job') and os.name == 'nt':
      switch_runner.job_terminate(rec['job'], job_handle)
    elif rec.get('pgid') and os.name == 'posix':
      os.killpg(rec['pgid'], signal.SIGKILL)
    elif os.name == 'posix':
      os.killpg(rec['pid'], signal.SIGKILL)
    else:
      subprocess.run(['taskkill', '/F', '/T', '/PID', str(rec['pid'])], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
  except OSError:
    pass
  if then:
    then()
  deadline = time.monotonic() + KILL_WAIT_SEC
  while _tree_alive(rec, job_handle) and time.monotonic() < deadline:
    time.sleep(0.05)
  return not _tree_alive(rec, job_handle)


def _clear(paths, *keys):
  for key in keys:
    if paths.get(key):
      Path(paths[key]).unlink(missing_ok=True)


def apply_config(cfg, desired_model, desired_effort, request_id=None, gate=None, on_spawn=None, work_dir=None):
  """Run the configured switch hook through switch_runner.py and return {ok, error, model, effort}.

  The hook runs with shell=False and gets LYRA_DESIRED_MODEL, LYRA_DESIRED_EFFORT, LYRA_HANDLE
  and LYRA_REQUEST_ID (so it can be idempotent per request); its output is decoded as UTF-8
  with replacement. The runner starts in its own session/process group and, on POSIX, inherits
  the held turn lock (`gate.fd`). It starts the hook only after `on_spawn(runner_pid)` has
  recorded it: if that fails, the runner is stopped before the hook ever runs. A runner that
  stalls past its limit is stopped together with the hook's process tree. With `work_dir` the
  result file is left for the caller (see switch_paths).
  """
  argv = _argv(cfg.get('switch_cmd'))
  if not argv:
    return {'ok': False, 'error': 'no switch_cmd is configured', 'model': None, 'effort': None}
  env = {'LYRA_DESIRED_MODEL': desired_model or '', 'LYRA_DESIRED_EFFORT': desired_effort or '',
         'LYRA_HANDLE': cfg.get('handle') or '', 'LYRA_REQUEST_ID': request_id or ''}
  work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix='lyra-switch-'))
  work.mkdir(parents=True, exist_ok=True)
  paths = switch_paths(work, request_id)
  _clear(paths, 'result', 'confirm', 'hook_pid')
  spec = {'argv': argv, 'env': env, 'timeout': SWITCH_TIMEOUT_SEC, 'result_path': paths['result'],
          'confirm_path': paths['confirm'], 'confirm_timeout': CONFIRM_SEC, 'hook_pid_path': paths['hook_pid']}
  job = None
  if os.name == 'nt':
    # The hook's tree lives in a named job this call holds open until the switch is settled; the
    # runner stays outside it, joins it only after the confirmation, and sets kill-on-close.
    spec['job_name'] = f"Local\\lyra-switch-{Path(paths['spec']).stem}-{secrets.token_hex(4)}"
    try:
      job = switch_runner.Job.create(spec['job_name'])
    except OSError as e:
      return {'ok': False, 'error': f'switch job not created: {e}'[:240], 'model': None, 'effort': None}
  try:
    return _run_switch(spec, paths, job, gate, on_spawn, work, work_dir, desired_model, desired_effort)
  finally:
    if job is not None:
      job.close()


def _run_switch(spec, paths, job, gate, on_spawn, work, work_dir, desired_model, desired_effort):
  store.atomic_write(paths['spec'], json.dumps(spec))
  job_handle = job.handle if job is not None else None
  inherit = os.name == 'posix' and gate is not None and gate.fd is not None
  if os.name == 'posix':
    extra = {'start_new_session': True, 'pass_fds': (gate.fd,) if inherit else ()}
  else:
    extra = {'creationflags': getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)}

  def finish(record):
    _clear(paths, 'spec', 'confirm', 'hook_pid')
    if not work_dir:
      shutil.rmtree(work, ignore_errors=True)
    return record

  try:
    proc = subprocess.Popen([sys.executable, '-B', str(RUNNER), paths['spec']], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)
  except OSError as e:
    return finish({'ok': False, 'error': f'switch runner did not start: {e}'[:240], 'model': None,
                   'effort': None})

  def stop_runner():
    proc.kill()
    proc.wait()

  # i. Handshake: record the runner first, only then let it start the hook.
  try:
    if on_spawn:
      on_spawn(proc.pid)
    store.atomic_write(paths['confirm'], 'confirmed')
  except Exception as e:  # noqa: BLE001  not recorded, so it must not run
    stop_runner()
    return finish({'ok': False, 'error': f'switch not started: {e}'[:240], 'model': None, 'effort': None})
  except BaseException:
    stop_runner()
    raise
  if inherit:
    gate.transfer()                     # the runner holds the lock now; never unlock it from here
  # ii. Watchdog: a runner past its own limit is stopped together with the hook's whole tree.
  try:
    proc.wait(timeout=SWITCH_TIMEOUT_SEC + RUNNER_GRACE_SEC)
    stalled = False
  except subprocess.TimeoutExpired:
    stalled = True
  result = None if stalled else store.read_json(paths['result'])
  if isinstance(result, dict):
    # The runner waited for the whole tree; anything still left is stopped before settling.
    if not kill_hook({'hook_pid': paths['hook_pid']}, job_handle=job_handle, job_name=spec.get('job_name')):
      return {'ok': False, 'interrupted': True, 'unstopped': True, 'model': None, 'effort': None,
              'error': 'the switch hook left processes that could not be stopped'}
    finish(None)
    return result_record(result, desired_model, desired_effort)
  # iii. No result: the runner stalled or died, and its hook may still be running. The hook's pid
  #      record is kept until its whole tree is verified gone; then the caller reconciles what may
  #      already have taken effect (`interrupted`). If it cannot be stopped, nothing is cleared,
  #      so recovery and turn admission keep waiting for it (`unstopped`).
  stopped = kill_hook({'hook_pid': paths['hook_pid']}, then=stop_runner if stalled else None, job_handle=job_handle,
                      job_name=spec.get('job_name'))
  why = 'switch runner stalled' if stalled else 'switch runner exited without a result'
  if not stopped:
    return {'ok': False, 'interrupted': True, 'unstopped': True, 'model': None, 'effort': None,
            'error': f'{why}; its hook is still running'}
  return finish({'ok': False, 'interrupted': True, 'model': None, 'effort': None,
                 'error': f'{why}; it and its hook were stopped'})


def runner_alive(claim, now=None):
  """True while a recorded switch may still take effect: its runner (or, before it was recorded, a
  runner that may still be waiting for confirmation) or its hook is alive, within the time limit."""
  if not isinstance(claim, dict) or not isinstance(claim.get('started_at'), (int, float)):
    return False
  now = time.time() if now is None else now
  age = now - claim['started_at']
  if age >= _claim_limit():
    return False
  if claim.get('result_path') and Path(claim['result_path']).exists():
    return _alive_hook(claim, now, claim['started_at']) is not None
  pid = claim.get('runner_pid')
  if pid and procwatch.is_alive(pid):
    return True
  if not pid and age < CONFIRM_SEC + RUNNER_GRACE_SEC:
    return True
  return _alive_hook(claim, now, claim['started_at']) is not None


def switch_running(handle, now=None):
  """True while any request of this handle has a live switch (used by turn admission)."""
  ledger = (store.read_json(ledger_path(handle)) or {}) if handle else {}
  return any(rec.get('status') == 'applying' and runner_alive(rec, now) for rec in ledger.values()
             if isinstance(rec, dict))


def withdrawn(catalog, model, effort):
  """Why the current catalog no longer allows this switch, or None when it still does."""
  if not isinstance(catalog, dict) or catalog.get('hot_switch') is not True:
    if isinstance(catalog, dict) and catalog.get('source') == 'codex':
      return 'unsupported'
    return 'withdrawn: this session no longer offers hot switching'
  entry = next((m for m in catalog.get('models') or [] if m.get('id') == model), None)
  if entry is None:
    return f'withdrawn: {model} is no longer offered'
  if effort is not None and effort not in (entry.get('efforts') or []):
    return f'withdrawn: {model} no longer offers effort {effort}'
  return None


def _content(catalog):
  return {k: v for k, v in catalog.items() if k != 'updated_at'} if isinstance(catalog, dict) else catalog


def ledger_path(handle):
  return store.hdir(handle) / 'model_control.json'


_ANY_EFFORT = object()


class ModelControl:
  """Daemon-side model control: which catalog to report and how far each directive has gone.

  The ledger (model_control.json) is the only state shared between controllers of a handle:
  it is re-read for every decision and claimed under the turn lock, so two controllers (or a
  restarted daemon) never run the same request twice.
  """

  def __init__(self, handle, cfg, discover=discover_catalog, apply=apply_config, clock=time.time, log=None,
               is_busy=None, turn_lock=None, current_status=None, *, accept_model_labels=True, require_target_id=False):
    """`is_busy()` reads the live turn state; `turn_lock()` returns activity.turn_lock for the
    owner. Without them (tests, other runtimes) the switch relies on the check-in's busy flag.
    `current_status()` reads the session's model and effort now (the statusline snapshot), used
    to reconcile a switch whose outcome is unknown. With `require_target_id`, the adapter
    calls `on_target(raw_id)` before switching and supplies the observed target_id in its
    local check-in status for recovery."""
    self.cfg = {**cfg, 'handle': handle}
    self.handle = handle
    self._discover, self._apply, self._clock = discover, apply, clock
    self._log = log or (lambda msg: None)
    self._is_busy = is_busy or (lambda: False)
    self._turn_lock = turn_lock or (lambda: contextlib.nullcontext(activity.Gate(True)))
    self._current_status = current_status or (lambda: None)
    self._accept_model_labels = accept_model_labels
    self._require_target_id = require_target_id
    self.pending = self._discover(self.cfg)         # reported with the first check-in
    self.sent = None
    self.discovered_at = clock()
    self.refresh_seen = None
    self.waiting = set()                             # request ids acked pending_turn_end

  # --- catalog -------------------------------------------------------------

  def decorate(self, payload):
    """Add model_catalog to a check-in payload when it has to be (re)reported."""
    if self.pending is None and self._clock() - self.discovered_at >= REDISCOVER_SEC:
      fresh = self._discover(self.cfg)
      self.discovered_at = self._clock()
      if _content(fresh) != _content(self.sent):
        self.pending = fresh
    if self.pending is not None:
      payload['model_catalog'] = self.pending
    return payload

  def catalog_rejected(self):
    """The server refused the catalog (413 or 422): report the safe unavailable catalog instead."""
    self.pending = unavailable()

  def after_checkin(self, client, response, busy, sent_catalog, reported=None, *, settle_replaced=False):
    """`reported` is the check-in's status (model, effort) used to settle an interrupted switch."""
    if sent_catalog:
      self.sent, self.pending = self.pending, None
    control = response.get('model_control') if isinstance(response, dict) else None
    if not isinstance(control, dict):
      return
    refresh = control.get('refresh_requested_at')
    if refresh is not None and refresh != self.refresh_seen:
      self.refresh_seen = refresh
      fresh = self._discover(self.cfg)
      self.discovered_at = self._clock()
      try:
        client.model_catalog(fresh)
        self.sent, self.pending = fresh, None
      except LyraError as e:
        self._log(f'model catalog refresh not reported: {e}')
        self.pending = fresh
    request = control.get('request')
    if settle_replaced and busy is False and (reported or {}).get('attached') and 'request' in control:
      rid = request.get('request_id') if isinstance(request, dict) else None
      self._settle_replaced(client, rid, reported)
      if self._others_applying(self.ledger(), rid):
        return
    if isinstance(request, dict):
      self.handle_request(client, request, busy, reported)

  # --- ledger --------------------------------------------------------------

  def ledger(self):
    return store.read_json(ledger_path(self.handle)) or {}

  def _remember(self, rid, record):
    """Read-modify-write one entry of the on-disk ledger (callers that claim hold the turn lock)."""
    ledger = self.ledger()
    ledger[rid] = {**record, 'at': self._clock()}
    if len(ledger) > LEDGER_KEEP:
      finished = [k for k in ledger if ledger[k].get('status') not in ('queued', 'applying') and k != rid]
      for old in sorted(finished, key=lambda k: ledger[k].get('at', 0))[:len(ledger) - LEDGER_KEEP]:
        ledger.pop(old, None)
    store.write_json(ledger_path(self.handle), ledger)

  @staticmethod
  def _drop_result(claim):
    for key in ('result_path', 'confirm_path', 'hook_pid_path'):
      path = claim.get(key) if isinstance(claim, dict) else None
      if path:
        Path(path).unlink(missing_ok=True)

  @staticmethod
  def _others_applying(ledger, rid):
    return [other for other, rec in ledger.items()
            if other != rid and isinstance(rec, dict) and rec.get('status') == 'applying']

  def _settle_earlier(self, client, rid, reported):
    """Switches run one at a time per handle, across request ids and restarts: an earlier claim
    still at applying is settled (or waited for) before any other request may start. True while
    one is still unsettled."""
    for other in self._others_applying(self.ledger(), rid):
      claim = self.ledger().get(other) or {}
      self._recover(client, other, {'desired_model': claim.get('model'), 'desired_effort': claim.get('effort')},
                    reported)
    return bool(self._others_applying(self.ledger(), rid))

  # --- directives ----------------------------------------------------------

  def _settle_replaced(self, client, current_id, reported):
    """Reconcile outstanding local work missing from an authoritative idle check-in."""
    for rid, record in self.ledger().items():
      if rid == current_id:
        continue
      if record['status'] == 'applying':
        self._recover(client, rid, {'desired_model': record.get('model'), 'desired_effort': record.get('effort')},
                      reported, superseded=True)
      elif record['status'] == 'queued':
        self._remember(rid, {'status': 'superseded', 'model': record.get('model'),
                             'observed_model': reported.get('model')})

  def _ack(self, client, rid, status, **fields):
    """True when the server accepted the ack. A 409 means the request was cancelled or
    replaced: it is recorded as dropped so it is never applied."""
    try:
      client.model_config_ack(rid, status, **fields)
      return True
    except LyraError as e:
      if e.status == 409:
        self._remember(rid, {'status': 'dropped', 'reason': e.code})
      self._log(f'model config ack {status} for {rid} not accepted: {e}')
      return False

  def _finish(self, client, rid, record):
    self.waiting.discard(rid)
    self._log(f"model config {rid}: {record['status']} {record.get('error') or ''}".strip())
    self._ack(client, rid, record['status'], error=record.get('error'), model=record.get('model'),
              effort=record.get('effort'))

  def _reconcile(self, model, effort, reported, error, *, target_id=None):
    """The record for a switch whose outcome is unknown: applied when the session now runs the
    desired model (id or label) and effort, else failed with `error`."""
    try:
      now = self._current_status()
    except Exception:  # noqa: BLE001  an unreadable snapshot counts as no evidence
      now = None
    current = now if isinstance(now, dict) and now.get('model') else (reported if isinstance(reported, dict) else {})
    if self._require_target_id:
      # A refreshed catalog may reassign the old logical ID. An older claim
      # with no underlying target cannot establish which model was requested.
      model = current.get('model')
      matches = bool(model and target_id and current.get('attached') and current.get('target_id') == target_id)
    else:
      names = {model}
      if self._accept_model_labels:
        for catalog in (self.sent, self.pending):
          entry = next((m for m in (catalog or {}).get('models') or [] if m.get('id') == model), None)
          if entry:
            names.add(entry.get('label'))
      matches = current.get('model') in names
    if matches and (effort is _ANY_EFFORT or current.get('effort') == effort):
      return {'status': 'applied', 'error': None, 'model': model, 'effort': current.get('effort')}
    return {'status': 'failed', 'model': None, 'effort': None, 'error': error}

  def _recover(self, client, rid, req, reported, *, superseded=False):
    """A claim left at applying by an earlier controller. It is never run again. Under the turn
    lock (on POSIX a surviving runner still holds it), a live runner is waited for; afterwards its
    result file settles the request exactly. With no result, the session's reported model and
    effort decide: applied when they match, otherwise failed as interrupted."""
    with self._turn_lock() as gate:
      if not gate:
        return
      claim = self.ledger().get(rid) or {}
      if claim.get('status') != 'applying':
        return
      runner = claim.get('runner_pid')
      runner_gone = (not procwatch.is_alive(runner)) if runner else (
        self._clock() - (claim.get('started_at') or 0) >= CONFIRM_SEC + RUNNER_GRACE_SEC)
      if runner_gone:
        kill_hook(claim, started=claim.get('started_at'))   # its runner died, so the hook is unwatched
      if runner_alive(claim, self._clock()):
        return
      model, effort = req.get('desired_model'), req.get('desired_effort')
      effort_explicit = bool(req.get('effort_explicit', claim.get('effort_explicit', effort is not None)))
      if 'resolved_effort' in claim:
        expected_effort = claim['resolved_effort']
      elif effort_explicit:
        expected_effort = effort
      else:
        expected_effort = _ANY_EFFORT
      result = store.read_json(claim['result_path']) if claim.get('result_path') else None
      if isinstance(result, dict):
        out = result_record(result, model, effort)
        record = {'status': 'applied' if out['ok'] else 'failed', 'error': out['error'], 'model': out['model'],
                  'effort': out['effort']}
      else:
        record = self._reconcile(model, expected_effort, reported,
                                 'interrupted: the connector stopped during the switch; it was not repeated',
                                 target_id=claim.get('target_id'))
      if superseded:
        record = {'status': 'superseded', 'model': model, 'observed_model': reported.get('model'),
                  'reconciled_status': record['status']}
      self._remember(rid, record)
      self._drop_result(claim)
    if superseded:
      self.waiting.discard(rid)
    else:
      self._finish(client, rid, record)

  def handle_request(self, client, req, busy, reported=None):
    rid = req.get('request_id')
    if not rid:
      return
    done = self.ledger().get(rid)
    if done and done['status'] != 'queued':
      if done['status'] in ('applied', 'failed'):
        # Recorded already (here or by another controller): resend the result only.
        self._ack(client, rid, done['status'], error=done.get('error'), model=done.get('model'),
                  effort=done.get('effort'))
      elif done['status'] == 'applying':
        self._recover(client, rid, req, reported)
      return
    if busy is not False:
      # Busy-turn invariant: never switch during a turn (or when the turn state is unknown).
      if busy is True and req.get('status') == 'queued' and rid not in self.waiting:
        if self._ack(client, rid, 'pending_turn_end'):
          self.waiting.add(rid)
      return
    model, effort = req.get('desired_model'), req.get('desired_effort')
    if self._settle_earlier(client, rid, reported):
      return                                    # an earlier switch is still running here
    # i. The network ack comes first and outside the turn lock, so it never holds back a prompt.
    try:
      client.model_config_ack(rid, 'applying', timeout=APPLYING_ACK_TIMEOUT_SEC)
    except LyraError as e:
      if e.status == 409:
        self._remember(rid, {'status': 'dropped', 'reason': e.code})
      self._log(f'model config ack applying for {rid} not accepted: {e}')
      return
    with self._turn_lock() as gate:
      if not gate:
        return                                  # a prompt is being admitted: next check-in
      ledger = self.ledger()
      if ledger.get(rid, {}).get('status') not in (None, 'queued') or self._others_applying(ledger, rid):
        return                                  # claimed meanwhile, or another switch came first
      if self._is_busy():
        return                                  # a turn started meanwhile: retry at the next idle
      # ii. The catalog as it is now, right before the side effect.
      catalog = self._discover(self.cfg, timeout=CATALOG_RECHECK_SEC)
      self.discovered_at = self._clock()
      if _content(catalog) != _content(self.sent):
        self.pending = catalog
      effort_explicit = bool(req.get('effort_explicit', effort is not None))
      problem = withdrawn(catalog, model, effort if effort_explicit else None)
      if not problem and not effort_explicit and effort is not None:
        entry = next((m for m in (catalog or {}).get('models') or [] if m.get('id') == model), None)
        if entry and effort not in entry.get('efforts', []):
          effort = entry.get('default_effort')
      if problem:
        record = {'status': 'failed', 'error': problem, 'model': None, 'effort': None}
        self._remember(rid, record)
      else:
        # iii. Claimed, with the files the runner will use, before anything starts: a crash at
        #      any point after this is settled from them, never replayed.
        work = store.hdir(self.handle) / 'switch'
        paths = switch_paths(work, rid)
        claim = {'status': 'applying', 'model': model, 'effort': effort, 'effort_explicit': effort_explicit,
                 'started_at': self._clock(), 'owner_pid': os.getpid(), 'result_path': paths['result'],
                 'confirm_path': paths['confirm'], 'hook_pid_path': paths['hook_pid']}
        self._remember(rid, claim)
        def spawned(runner_pid):
          claim['runner_pid'] = runner_pid
          self._remember(rid, claim)           # only once this is on disk may the hook start
        _unset = object()
        def remember_target(target_id, resolved_effort=_unset):
          claim['target_id'] = target_id
          if resolved_effort is not _unset:
            claim['resolved_effort'] = resolved_effort
          self._remember(rid, claim)
        remember_target._accepts_effort = True
        extra = ({'on_target': remember_target, 'effort_explicit': effort_explicit}
                 if self._require_target_id else {})
        result = self._apply(self.cfg, model, effort, request_id=rid, gate=gate, on_spawn=spawned,
                             work_dir=str(work), **extra)
        if result.get('unstopped'):
          # Its hook could not be stopped: the claim and its pid record stay, so turn admission and
          # recovery keep waiting for that hook instead of anything being reported now.
          self._log(f"model config {rid}: {result.get('error')}")
          return
        if result.get('interrupted'):
          # The hook was stopped mid-switch: whatever it already changed decides the outcome.
          if 'resolved_effort' in claim:
            expected_effort = claim['resolved_effort']
          elif effort_explicit:
            expected_effort = effort
          else:
            expected_effort = _ANY_EFFORT
          record = self._reconcile(model, expected_effort, reported, f"interrupted: {result.get('error')}",
                                   target_id=claim.get('target_id'))
        else:
          record = {'status': 'applied' if result.get('ok') else 'failed', 'error': result.get('error'),
                    'model': result.get('model'), 'effort': result.get('effort')}
        self._remember(rid, record)
        self._drop_result(claim)
    self._finish(client, rid, record)
