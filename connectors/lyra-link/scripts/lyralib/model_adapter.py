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
import subprocess
import sys
import tempfile
import time
import unicodedata

from . import activity, procwatch, store
from .client import LyraError


CATALOG_TIMEOUT_SEC = 20
# Under the turn lock a prompt waits for these (activity.TURN_LOCK_WAIT_SEC = 40 s, the
# UserPromptSubmit hook timeout in SKILL.md is 45 s): catalog recheck + hook + runner grace.
CATALOG_RECHECK_SEC = 5
SWITCH_TIMEOUT_SEC = 25
RUNNER_GRACE_SEC = 5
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


def apply_config(cfg, desired_model, desired_effort, request_id=None, gate=None, on_spawn=None, work_dir=None):
  """Run the configured switch hook through switch_runner.py and return {ok, error, model, effort}.

  The hook runs with shell=False and gets LYRA_DESIRED_MODEL, LYRA_DESIRED_EFFORT, LYRA_HANDLE
  and LYRA_REQUEST_ID (so it can be idempotent per request); its output is decoded as UTF-8
  with replacement. The runner is started in its own session/process group and, on POSIX,
  inherits the held turn lock (`gate.fd`). `on_spawn(runner_pid, result_path)` lets the caller
  record the claim before waiting. With `work_dir` the result file is left for the caller.
  """
  argv = _argv(cfg.get('switch_cmd'))
  if not argv:
    return {'ok': False, 'error': 'no switch_cmd is configured', 'model': None, 'effort': None}
  env = {'LYRA_DESIRED_MODEL': desired_model or '', 'LYRA_DESIRED_EFFORT': desired_effort or '',
         'LYRA_HANDLE': cfg.get('handle') or '', 'LYRA_REQUEST_ID': request_id or ''}
  work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix='lyra-switch-'))
  work.mkdir(parents=True, exist_ok=True)
  name = re.sub(r'[^A-Za-z0-9_-]', '_', request_id or '') or secrets.token_hex(6)
  spec_path, result_path = work / f'{name}.spec.json', work / f'{name}.result.json'
  result_path.unlink(missing_ok=True)
  store.atomic_write(spec_path, json.dumps({'argv': argv, 'env': env, 'timeout': SWITCH_TIMEOUT_SEC,
                                            'result_path': str(result_path)}))
  if os.name == 'posix':
    extra = {'start_new_session': True,
             'pass_fds': (gate.fd,) if gate is not None and gate.fd is not None else ()}
  else:
    extra = {'creationflags': getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)}
  try:
    proc = subprocess.Popen([sys.executable, '-B', str(RUNNER), str(spec_path)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)
  except OSError as e:
    return {'ok': False, 'error': f'switch runner did not start: {e}'[:240], 'model': None, 'effort': None}
  if on_spawn:
    on_spawn(proc.pid, str(result_path))
  try:
    proc.wait(timeout=SWITCH_TIMEOUT_SEC + RUNNER_GRACE_SEC)
  except subprocess.TimeoutExpired:
    proc.kill()
    proc.wait()
  result = store.read_json(result_path)
  spec_path.unlink(missing_ok=True)
  if not work_dir:
    shutil.rmtree(work, ignore_errors=True)
  if not isinstance(result, dict):
    return {'ok': False, 'error': 'switch runner left no result', 'model': None, 'effort': None}
  return result_record(result, desired_model, desired_effort)


def runner_alive(claim, now=None):
  """True while a recorded switch runner may still take effect: alive and within its time limit."""
  now = time.time() if now is None else now
  pid = claim.get('runner_pid') if isinstance(claim, dict) else None
  started = claim.get('started_at') if isinstance(claim, dict) else None
  limit = SWITCH_TIMEOUT_SEC + RUNNER_GRACE_SEC + 5
  return bool(pid) and isinstance(started, (int, float)) and now - started < limit and procwatch.is_alive(pid)


def switch_running(handle, now=None):
  """True while any request of this handle has a live switch runner (used by turn admission)."""
  ledger = (store.read_json(ledger_path(handle)) or {}) if handle else {}
  return any(rec.get('status') == 'applying' and runner_alive(rec, now) for rec in ledger.values()
             if isinstance(rec, dict))


def withdrawn(catalog, model, effort):
  """Why the current catalog no longer allows this switch, or None when it still does."""
  if not isinstance(catalog, dict) or catalog.get('hot_switch') is not True:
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


class ModelControl:
  """Daemon-side model control: which catalog to report and how far each directive has gone.

  The ledger (model_control.json) is the only state shared between controllers of a handle:
  it is re-read for every decision and claimed under the turn lock, so two controllers (or a
  restarted daemon) never run the same request twice.
  """

  def __init__(self, handle, cfg, discover=discover_catalog, apply=apply_config, clock=time.time, log=None,
               is_busy=None, turn_lock=None):
    """`is_busy()` reads the live turn state; `turn_lock()` returns activity.turn_lock for the
    owner. Without them (tests, other runtimes) the switch relies on the check-in's busy flag."""
    self.cfg = {**cfg, 'handle': handle}
    self.handle = handle
    self._discover, self._apply, self._clock = discover, apply, clock
    self._log = log or (lambda msg: None)
    self._is_busy = is_busy or (lambda: False)
    self._turn_lock = turn_lock or (lambda: contextlib.nullcontext(activity.Gate(True)))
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

  def after_checkin(self, client, response, busy, sent_catalog, reported=None):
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
    if isinstance(control.get('request'), dict):
      self.handle_request(client, control['request'], busy, reported)

  # --- ledger --------------------------------------------------------------

  def ledger(self):
    return store.read_json(ledger_path(self.handle)) or {}

  def _remember(self, rid, record):
    """Read-modify-write one entry of the on-disk ledger (callers that claim hold the turn lock)."""
    ledger = self.ledger()
    ledger[rid] = {**record, 'at': self._clock()}
    if len(ledger) > LEDGER_KEEP:
      for old in sorted(ledger, key=lambda k: ledger[k].get('at', 0))[:len(ledger) - LEDGER_KEEP]:
        ledger.pop(old, None)
    store.write_json(ledger_path(self.handle), ledger)

  @staticmethod
  def _drop_result(claim):
    path = claim.get('result_path') if isinstance(claim, dict) else None
    if path:
      Path(path).unlink(missing_ok=True)

  # --- directives ----------------------------------------------------------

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

  def _recover(self, client, rid, req, reported):
    """A claim left at applying by an earlier controller. It is never run again. Under the turn
    lock (on POSIX a surviving runner still holds it), a live runner is waited for; afterwards its
    result file settles the request exactly. With no result, the session's reported model and
    effort decide: applied when they match, otherwise failed as interrupted."""
    with self._turn_lock() as gate:
      if not gate:
        return
      claim = self.ledger().get(rid) or {}
      if claim.get('status') != 'applying' or runner_alive(claim, self._clock()):
        return
      model, effort = req.get('desired_model'), req.get('desired_effort')
      result = store.read_json(claim['result_path']) if claim.get('result_path') else None
      if isinstance(result, dict):
        out = result_record(result, model, effort)
        record = {'status': 'applied' if out['ok'] else 'failed', 'error': out['error'], 'model': out['model'],
                  'effort': out['effort']}
      else:
        names = {model}
        for catalog in (self.sent, self.pending):
          entry = next((m for m in (catalog or {}).get('models') or [] if m.get('id') == model), None)
          if entry:
            names.add(entry.get('label'))
        reported = reported if isinstance(reported, dict) else {}
        if reported.get('model') in names and (effort is None or reported.get('effort') == effort):
          record = {'status': 'applied', 'error': None, 'model': model, 'effort': effort}
        else:
          record = {'status': 'failed', 'model': None, 'effort': None,
                    'error': 'interrupted: the connector stopped during the switch; it was not repeated'}
      self._remember(rid, record)
      self._drop_result(claim)
    self._finish(client, rid, record)

  def handle_request(self, client, req, busy, reported=None):
    rid = req.get('request_id')
    if not rid:
      return
    done = self.ledger().get(rid)
    if done:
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
      if self.ledger().get(rid):
        return                                  # another controller claimed it meanwhile
      if self._is_busy():
        return                                  # a turn started meanwhile: retry at the next idle
      # ii. The catalog as it is now, right before the side effect.
      catalog = self._discover(self.cfg, timeout=CATALOG_RECHECK_SEC)
      self.discovered_at = self._clock()
      if _content(catalog) != _content(self.sent):
        self.pending = catalog
      problem = withdrawn(catalog, model, effort)
      if problem:
        record = {'status': 'failed', 'error': problem, 'model': None, 'effort': None}
        self._remember(rid, record)
      else:
        # iii. Claimed before the side effect, so a crash during it is settled, never replayed.
        claim = {'status': 'applying', 'model': model, 'effort': effort, 'started_at': self._clock(),
                 'owner_pid': os.getpid()}
        self._remember(rid, claim)
        def spawned(runner_pid, result_path):
          claim.update(runner_pid=runner_pid, result_path=result_path)
          self._remember(rid, claim)
        result = self._apply(self.cfg, model, effort, request_id=rid, gate=gate, on_spawn=spawned,
                             work_dir=str(store.hdir(self.handle) / 'switch'))
        record = {'status': 'applied' if result.get('ok') else 'failed', 'error': result.get('error'),
                  'model': result.get('model'), 'effort': result.get('effort')}
        self._remember(rid, record)
        self._drop_result(claim)
    self._finish(client, rid, record)
