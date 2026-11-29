# =============================================================================
# model_adapter.py: Agent-reported model catalog and turn-end model switching.
#   Zero hardcoded models: the catalog comes from a configured command or file
#   (config.json keys catalog_cmd / catalog_file) and a configured hook
#   (switch_cmd) performs the switch. Without them the agent reports
#   {"hot_switch": false, "models": [], "source": "unavailable"}.
#   Busy-turn invariant: a directive is never applied while a turn runs, and a
#   turn is never admitted while a switch runs (activity.turn_lock).
#   At most once: a request id whose switch started is never switched again.
# =============================================================================

import contextlib
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import time
import unicodedata

from . import store
from .client import LyraError


CATALOG_TIMEOUT_SEC = 20
SWITCH_TIMEOUT_SEC = 60
APPLYING_ACK_TIMEOUT_SEC = 5        # held under the turn lock, so kept short
REDISCOVER_SEC = 600
LEDGER_KEEP = 50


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


def discover_catalog(cfg):
  """The agent's catalog from catalog_cmd (stdout JSON) or catalog_file, else unavailable().

  A catalog only offers hot switching when a switch_cmd is configured to perform it.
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
                             timeout=CATALOG_TIMEOUT_SEC)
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
    if not _argv(cfg.get('switch_cmd')):
      catalog['hot_switch'] = False
    return catalog
  return unavailable()


def apply_config(cfg, desired_model, desired_effort, request_id=None):
  """Run the configured switch hook (shell=False) with LYRA_DESIRED_MODEL, LYRA_DESIRED_EFFORT,
  LYRA_HANDLE and LYRA_REQUEST_ID (so a hook can be idempotent per request). A JSON object on
  its stdout may report the model/effort actually applied."""
  argv = _argv(cfg.get('switch_cmd'))
  if not argv:
    return {'ok': False, 'error': 'no switch_cmd is configured', 'model': None, 'effort': None}
  env = {**os.environ, 'LYRA_DESIRED_MODEL': desired_model or '', 'LYRA_DESIRED_EFFORT': desired_effort or '',
         'LYRA_HANDLE': cfg.get('handle') or '', 'LYRA_REQUEST_ID': request_id or ''}
  try:
    out = subprocess.run(argv, shell=False, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                         timeout=SWITCH_TIMEOUT_SEC)
  except (OSError, subprocess.SubprocessError) as e:
    return {'ok': False, 'error': f'switch hook did not run: {e}'[:240], 'model': None, 'effort': None}
  stdout, stderr = _decode(out.stdout), _decode(out.stderr)
  if out.returncode != 0:
    detail = stderr.strip() or stdout.strip() or f'exit status {out.returncode}'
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
  """Daemon-side model control: which catalog to report and how far each directive has gone."""

  def __init__(self, handle, cfg, discover=discover_catalog, apply=apply_config, clock=time.time, log=None,
               is_busy=None, turn_lock=None):
    """`is_busy()` reads the live turn state; `turn_lock()` returns activity.turn_lock for the
    owner. Without them (tests, other runtimes) the switch relies on the check-in's busy flag."""
    self.cfg = {**cfg, 'handle': handle}
    self.handle = handle
    self._discover, self._apply, self._clock = discover, apply, clock
    self._log = log or (lambda msg: None)
    self._is_busy = is_busy or (lambda: False)
    self._turn_lock = turn_lock or (lambda: contextlib.nullcontext(None))
    self.pending = self._discover(self.cfg)         # reported with the first check-in
    self.sent = None
    self.discovered_at = clock()
    self.refresh_seen = None
    self.waiting = set()                             # request ids acked pending_turn_end
    self.ledger = store.read_json(ledger_path(handle)) or {}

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
    """The server refused the catalog (422): report the safe unavailable catalog instead."""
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

  def _remember(self, rid, record):
    self.ledger[rid] = {**record, 'at': self._clock()}
    if len(self.ledger) > LEDGER_KEEP:
      for old in sorted(self.ledger, key=lambda k: self.ledger[k].get('at', 0))[:len(self.ledger) - LEDGER_KEEP]:
        self.ledger.pop(old, None)
    store.write_json(ledger_path(self.handle), self.ledger)

  def _finish(self, client, rid, record):
    self._remember(rid, record)
    self.waiting.discard(rid)
    self._log(f"model config {rid}: {record['status']} {record.get('error') or ''}".strip())
    self._ack(client, rid, record['status'], error=record.get('error'), model=record.get('model'),
              effort=record.get('effort'))

  def _settle_interrupted(self, client, rid, req, reported):
    """A switch for `rid` started but its result was never recorded (crash or restart). It is never
    run again: if the session now reports the desired model and effort it counts as applied,
    otherwise it fails as interrupted."""
    model, effort = req.get('desired_model'), req.get('desired_effort')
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
    self._finish(client, rid, record)

  def handle_request(self, client, req, busy, reported=None):
    rid = req.get('request_id')
    if not rid:
      return
    done = self.ledger.get(rid)
    if done:
      if done['status'] in ('applied', 'failed'):
        # Recorded here, but the server has not heard: resend the result only.
        self._ack(client, rid, done['status'], error=done.get('error'), model=done.get('model'),
                  effort=done.get('effort'))
      elif done['status'] == 'applying':
        self._settle_interrupted(client, rid, req, reported)
      return
    if busy is not False:
      # Busy-turn invariant: never switch during a turn (or when the turn state is unknown).
      if busy is True and req.get('status') == 'queued' and rid not in self.waiting:
        if self._ack(client, rid, 'pending_turn_end'):
          self.waiting.add(rid)
      return
    model, effort = req.get('desired_model'), req.get('desired_effort')
    # The current catalog, read before taking the turn lock (a catalog command may be slow).
    catalog = self._discover(self.cfg)
    self.discovered_at = self._clock()
    if _content(catalog) != _content(self.sent):
      self.pending = catalog
    with self._turn_lock() as held:
      if held is False:
        return                                  # a prompt is being admitted: next check-in
      if self._is_busy():
        return                                  # a turn started after the idle sample
      try:
        client.model_config_ack(rid, 'applying', timeout=APPLYING_ACK_TIMEOUT_SEC)
      except LyraError as e:
        if e.status == 409:
          self._remember(rid, {'status': 'dropped', 'reason': e.code})
        self._log(f'model config ack applying for {rid} not accepted: {e}')
        return
      problem = withdrawn(catalog, model, effort)
      if problem:
        record = {'status': 'failed', 'error': problem, 'model': None, 'effort': None}
      else:
        # Recorded before the side effect, so a crash during it is settled, never replayed.
        self._remember(rid, {'status': 'applying', 'model': model, 'effort': effort})
        result = self._apply(self.cfg, model, effort, request_id=rid)
        record = {'status': 'applied' if result.get('ok') else 'failed', 'error': result.get('error'),
                  'model': result.get('model'), 'effort': result.get('effort')}
        self._remember(rid, record)
    self._finish(client, rid, record)
