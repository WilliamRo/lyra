"""python -m fast_ci CONFIG.json [run|once|check]  (with PYTHONPATH set to the pinned install's tools directory)."""

import argparse
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import config as config_mod
from .gitcache import GitCache
from .report import Reporter
from .runner import Executor
from .sandbox import isolation_check
from .scrub import Scrubber, credential_secrets
from .service import Service


def build(cfg, say=print):
  token = Path(cfg['reporter_token_file']).read_text(encoding='utf-8').strip()
  if not token:
    raise SystemExit('the reporter token file is empty')
  isolate = cfg['network_isolation'] == 'required'
  if isolate:
    ok, info = isolation_check(cfg)
    if not ok:
      raise SystemExit(f'the sandbox is required but is not safe to use here: {info}')
    say(f'sandbox verified: {info}')
  else:
    say('WARNING: network_isolation is off: tests run with no isolation and can read every file this service can')
  git = GitCache(cfg, cfg['state_dir'])
  secrets = [token, *(credential_secrets(cfg['git_credential_file']) if cfg.get('git_credential_file') else []),
             *(urlsplit(cfg[key]).password for key in ('git_url', 'server_url') if urlsplit(cfg[key]).password)]
  scrubber = Scrubber.for_host(cfg['install_dir'], workdirs=[cfg['state_dir'], cfg['work_dir']], secrets=secrets)
  executor = Executor(cfg, git, scrubber, cfg['install_dir'], cfg['work_dir'], isolate)
  return Service(cfg, git, Reporter(cfg['server_url'], token), executor, cfg['state_dir'],
                 log=lambda msg: print(time.strftime('%H:%M:%S'), msg, flush=True))


def main(argv=None):
  parser = argparse.ArgumentParser(prog='fast_ci')
  parser.add_argument('config')
  parser.add_argument('command', nargs='?', default='run', choices=('run', 'once', 'check'))
  args = parser.parse_args(argv)
  try:
    cfg = config_mod.load(args.config)
  except config_mod.ConfigError as exc:
    raise SystemExit(f'configuration error: {exc}')
  service = build(cfg)
  if args.command == 'check':
    print('configuration, token file, sandbox and the pinned install are usable')
    return 0
  if args.command == 'once':
    service.startup()
    service.poll()
    while service.process_next():
      pass
    return 0
  service.run_forever()
  return 0


if __name__ == '__main__':
  sys.exit(main())
