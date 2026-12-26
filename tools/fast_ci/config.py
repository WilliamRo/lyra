"""Runner configuration: one JSON file, validated up front so a bad setting stops the service at start."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

DEFAULTS = {
  'poll_interval_sec': 20,
  'step_timeout_sec': 120,
  'run_timeout_sec': 600,
  'branch_patterns': ['main', 'tasks/*', 'train/*'],
  'network_isolation': 'required',        # required | off (off runs tests with no isolation at all; see allow_unsandboxed)
  'allow_unsandboxed': False,             # must be true to use "off": tests then see every file the service can
  'work_dir': '',                         # checkouts of runs; the sandbox sees it. Empty means <state_dir>-work
  'hidden_paths': [],                     # more folders and files tests must never see (the runner adds its own secrets)
  'path': '/usr/local/bin:/usr/bin:/bin',
  'python': '',                           # the interpreter that runs test steps; empty means the runner's own
  'cold_gzip_budget': 358400,
  'shards': {},                           # filled from the CPU count: server about half the cores, legatus all of them
  'suite_timeout_sec': {'server': 240, 'legatus': 240},
  'known_flaky': [],                      # test ids retried once when they are the only failures of a shard
  'seed_on_first_start': True,            # a first start records today's branch tips instead of running them all
  'max_queue': 50,
  'passed_cache_limit': 64,               # passed suites kept per (tree, main) for reuse, least recently used out first; 0 = off
  'fetch_timeout_sec': 600,               # one git fetch from the remote; a cold first fetch of a large history is slow
  'ls_remote_timeout_sec': 120,
  'seed_cache_from_install': True,        # fill a brand new cache from the pinned install's history, when it is a full clone
  'git_credential_file': '',
  'scratch_dir': '',                      # where each run's throwaway HOME and TMPDIR go; empty means the system temp dir
  'cpu_seconds': 900,
  'max_processes': 2048,
  'max_file_bytes': 1 << 30,
}
ALWAYS_HIDDEN = ('/run',)                   # sockets of system services (D-Bus, systemd, Docker) live here
REQUIRED = ('server_url', 'reporter_token_file', 'git_url', 'install_dir', 'state_dir')


class ConfigError(ValueError):
  pass


def inside(path, folder):
  """True when `path` is `folder` or lies under it (a plain path comparison; nothing is resolved)."""
  if not path or not folder:
    return False
  path, folder = os.path.normpath(path), os.path.normpath(folder)
  return path == folder or path.startswith(folder.rstrip('/') + '/')


def _url(name, value, allow_plain_loopback=True):
  parts = urlsplit(value) if isinstance(value, str) else None
  if parts is None or parts.scheme not in ('https', 'http', 'file') or (parts.scheme != 'file' and not parts.hostname):
    raise ConfigError(f'{name} must be an https URL')
  loopback = parts.hostname in ('127.0.0.1', 'localhost', '::1')
  if parts.scheme == 'http' and not (allow_plain_loopback and loopback):
    raise ConfigError(f'{name} must use https (plain http is only accepted for a loopback address)')
  return value.rstrip('/')


def validate(raw):
  cfg = {**DEFAULTS, **raw}
  missing = [k for k in REQUIRED if not cfg.get(k)]
  if missing:
    raise ConfigError('missing settings: ' + ', '.join(missing))
  cfg['server_url'] = _url('server_url', cfg['server_url'])
  # The Git remote may also be a local path or file: URL (a mirror on the same host, or a test repository).
  if not str(cfg['git_url']).startswith(('/', 'file:')):
    cfg['git_url'] = _url('git_url', cfg['git_url'], allow_plain_loopback=False)
  for key, low, high in (('poll_interval_sec', 5, 3600), ('step_timeout_sec', 10, 3600), ('run_timeout_sec', 30, 7200),
                         ('cold_gzip_budget', 1, 10 ** 9), ('max_queue', 1, 1000), ('passed_cache_limit', 0, 1000),
                         ('fetch_timeout_sec', 30, 7200), ('ls_remote_timeout_sec', 10, 600)):
    if type(cfg[key]) is not int or not low <= cfg[key] <= high:
      raise ConfigError(f'{key} must be an integer from {low} to {high}')
  if cfg['step_timeout_sec'] > cfg['run_timeout_sec']:
    raise ConfigError('step_timeout_sec cannot exceed run_timeout_sec')
  if type(cfg['seed_cache_from_install']) is not bool:
    raise ConfigError('seed_cache_from_install must be true or false')
  if cfg['network_isolation'] not in ('required', 'off'):
    raise ConfigError('network_isolation must be "required" or "off"')
  if cfg['network_isolation'] == 'off' and cfg['allow_unsandboxed'] is not True:
    raise ConfigError('network_isolation "off" runs tests with no isolation: they can read the reporter token, the Git credential '
                      'and the state folder. Use it only on a throwaway development host and set "allow_unsandboxed": true')
  pats = cfg['branch_patterns']
  if not isinstance(pats, list) or not pats or not all(isinstance(p, str) and p for p in pats):
    raise ConfigError('branch_patterns must be a non-empty list of names or prefix/* patterns')
  for p in pats:
    if p not in ('main',) and not (p.endswith('/*') and '*' not in p[:-1]):
      raise ConfigError(f'branch pattern {p!r} must be "main" or "<prefix>/*"')
  shards = cfg['shards']
  if not isinstance(shards, dict) or not all(type(v) is int and 1 <= v <= 32 for v in shards.values()):
    raise ConfigError('shards must map a suite to a count from 1 to 32')
  cpus = os.cpu_count() or 4
  cfg['shards'] = {'server': min(6, max(2, cpus // 2)), 'legatus': min(12, max(4, cpus)), **shards}
  if 'suite_timeout_sec' not in raw:                  # the default must never exceed a shorter run limit
    cfg['suite_timeout_sec'] = {k: min(v, cfg['run_timeout_sec']) for k, v in DEFAULTS['suite_timeout_sec'].items()}
  limits = cfg['suite_timeout_sec']
  if not isinstance(limits, dict) or not all(
      k in ('server', 'legatus', 'static', 'scripts', 'lyra_link', 'tools') and type(v) is int and 10 <= v <= cfg['run_timeout_sec']
      for k, v in limits.items()):
    raise ConfigError('suite_timeout_sec maps a suite name to a limit from 10 s up to run_timeout_sec')
  if not isinstance(cfg['known_flaky'], list) or not all(isinstance(t, str) for t in cfg['known_flaky']):
    raise ConfigError('known_flaky must be a list of test ids')
  for key in ('reporter_token_file', 'install_dir', 'state_dir'):
    if not os.path.isabs(cfg[key]):
      raise ConfigError(f'{key} must be an absolute path')
  cfg['work_dir'] = cfg['work_dir'] or cfg['state_dir'].rstrip('/') + '-work'
  hidden = cfg['hidden_paths']
  if not isinstance(hidden, list) or not all(isinstance(h, str) and os.path.isabs(h) and h != '/' for h in hidden):
    raise ConfigError('hidden_paths must be a list of absolute paths other than /')
  if not os.path.isabs(cfg['work_dir']):
    raise ConfigError('work_dir must be an absolute path')
  secret_paths = [cfg['state_dir'], cfg['reporter_token_file'], cfg['git_credential_file'], *hidden, *ALWAYS_HIDDEN]
  visible = {'work_dir': cfg['work_dir'], 'install_dir': cfg['install_dir'], 'scratch_dir': cfg['scratch_dir']}
  for name, path in visible.items():
    for secret in filter(None, secret_paths):
      if inside(path, secret) or inside(secret, path):
        raise ConfigError(f'{name} ({path}) and {secret} overlap: tests see {name} and must never see {secret}')
  if cfg['scratch_dir'] and (not os.path.isabs(cfg['scratch_dir']) or len(cfg['scratch_dir']) > 40):
    raise ConfigError('scratch_dir must be a short absolute path (socket paths under it are length limited)')
  return cfg


def load(path):
  try:
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
  except (OSError, ValueError) as exc:
    raise ConfigError(f'cannot read {path}: {exc}') from None
  if not isinstance(raw, dict):
    raise ConfigError('the configuration must be a JSON object')
  cfg = validate(raw)
  cfg['_config_path'] = os.path.realpath(path)         # a secret too: the sandbox hides it from tests
  return cfg
