# =============================================================================
# cli.py: lyra-server serve | check-config | init-admin | reset-password |
#         backup | restore | charter-migrate
# =============================================================================

import argparse
import errno
import getpass
import json
import logging
import os
import signal
import sys
import threading

from . import __version__, backup as backup_mod, config, datalock
from .db import SCHEMA_VERSION


def _password(args):
  if args.password_stdin:
    pw = sys.stdin.readline().rstrip('\n')
  else:
    pw = getpass.getpass('Password: ')
    if getpass.getpass('Repeat: ') != pw:
      raise SystemExit('passwords do not match')
  return pw


def _settings(args):
  s = config.load(config_path=getattr(args, 'config', None))
  return config.validate(s)


def _print(obj):
  print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_check(args):
  s = _settings(args)
  _print({'ok': True, 'version': __version__, **config.describe(s)})
  return 0


def cmd_serve(args):
  from .core import Lyra
  from .web import LyraHTTPServer
  logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                      format='%(asctime)s %(levelname)s %(name)s %(message)s')
  s = _settings(args)
  code = datalock.code()                 # of what was just loaded, not of what an update puts there later
  lock = datalock.take(s.data_path)      # before the database opens: a second server must not migrate it
  app = Lyra(s)
  if not app.admin_exists():
    print('warning: no administrator yet; run `lyra-server init-admin`', file=sys.stderr)
  try:
    httpd = LyraHTTPServer(app)
  except OSError as exc:
    app.db.close()
    raise RuntimeError(f'port {s.port} on {s.bind} is already in use' if exc.errno == errno.EADDRINUSE else
                       f'cannot listen on {s.bind}:{s.port}: {exc.strerror or exc}') from None
  # *.localhost also resolves to ::1, and browsers try that first. Listening there too means no other program can answer
  # for lyra.localhost while the board runs.
  twin = None
  if args.localhost and s.bind == '127.0.0.1':
    try:
      twin = LyraHTTPServer(app, '::1')
    except OSError:
      pass                               # no IPv6, or taken: the holder record says so, and links use 127.0.0.1
  datalock.describe(lock, pid=os.getpid(), port=s.port, local=s.this_computer_only(), localhost=twin is not None,
                    version=__version__, schema=SCHEMA_VERSION, code=code)
  app.start()
  stop = threading.Event()

  def _term(*_a):
    if not stop.is_set():
      stop.set()
      for one in filter(None, (httpd, twin)):
        threading.Thread(target=one.shutdown, daemon=True).start()
  signal.signal(signal.SIGTERM, _term)
  signal.signal(signal.SIGINT, _term)
  where = f'{s.scheme}://{s.bind}:{s.port}'
  print(f'lyra-server {__version__} listening on {where} (data {s.data_path})', flush=True)
  if twin:
    threading.Thread(target=twin.serve_forever, kwargs={'poll_interval': 0.5}, daemon=True).start()
  try:
    httpd.serve_forever(poll_interval=0.5)
  finally:
    app.stop()
    httpd.server_close()
    if twin:
      twin.server_close()
    app.db.close()
    lock.close()
  return 0


def cmd_init_admin(args):
  from .core import Lyra
  s = _settings(args)
  app = Lyra(s)
  try:
    out = app.init_admin(args.username, _password(args), display_name=args.display_name)
    if not args.no_starter_skills:
      app.seed_starter_skills()
    _print({'created': out, 'data_dir': str(s.data_path)})
  finally:
    app.db.close()
  return 0


def cmd_seed_skills(args):
  from .core import Lyra
  app = Lyra(_settings(args))
  try:
    _print(app.seed_starter_skills())
  finally:
    app.db.close()
  return 0


def cmd_reset_password(args):
  from .core import Lyra
  s = _settings(args)
  app = Lyra(s)
  _print(app.reset_password(args.username, _password(args)))
  return 0


def cmd_signin_link(args):
  from .core import Lyra
  s = _settings(args)
  who = datalock.holder(s.data_path) or {}
  if who.get('local') is False:
    raise RuntimeError('the running board has a public address or a proxy, so sign-in links are off; sign in with the password')
  if who.get('schema', SCHEMA_VERSION) != SCHEMA_VERSION:       # opening the database would upgrade it under the running server
    raise RuntimeError('the running board is another version of Lyra; restart it first')
  app = Lyra(s)
  try:
    out = app.new_signin_link(args.conversation, setup=args.setup)
  finally:
    app.db.close()
  _print({'url': f"{s.scheme}://127.0.0.1:{s.port}/start#{out['token']}", 'expires_in': out['expires_in']})
  return 0


def cmd_backup(args):
  s = _settings(args)
  _print(backup_mod.backup(s.db_path, out=args.out, keep=s.backup_keep, release_keep=s.backup_release_keep))
  return 0


def cmd_restore(args):
  s = _settings(args)
  _print(backup_mod.restore(args.source, s.db_path, force=args.force, memory_id_floor=args.memory_id_floor,
                            allow_missing=args.allow_missing_files))
  return 0


def cmd_charter_migrate(args):
  import sqlite3
  from contextlib import closing
  from .memory import preview_charter_migration
  s = _settings(args)
  if not args.dry_run:
    print('charter migration runs automatically on server startup; pass --dry-run to preview', file=sys.stderr)
    return 2
  if not s.db_path.exists():
    raise FileNotFoundError(f'no database at {s.db_path}')
  # Open read-only without instantiating Database() so a dry run never modifies or locks the live DB.
  uri = s.db_path.resolve().as_uri() + '?mode=ro'
  with closing(sqlite3.connect(uri, uri=True)) as conn:
    conn.row_factory = sqlite3.Row
    _print(preview_charter_migration(conn))
  return 0


def build_parser():
  p = argparse.ArgumentParser(prog='lyra-server', description='Lyra self-hosted server')
  p.add_argument('--version', action='version', version=__version__)
  sub = p.add_subparsers(dest='cmd', required=True)

  def add(name, fn, help_):
    sp = sub.add_parser(name, help=help_)
    sp.add_argument('--config', help='TOML settings file (else LYRA_CONFIG)')
    sp.set_defaults(fn=fn)
    return sp

  sp = add('serve', cmd_serve, 'run the server')
  sp.add_argument('-v', '--verbose', action='store_true')
  sp.add_argument('--localhost', action='store_true', help='with a 127.0.0.1 bind, listen on ::1 too, for http://lyra.localhost')
  add('check-config', cmd_check, 'validate settings and print a summary')
  for name, fn, help_ in (('init-admin', cmd_init_admin, 'create the administrator'),
                          ('reset-password', cmd_reset_password, 'set a new admin password')):
    sp = add(name, fn, help_)
    sp.add_argument('--username', required=True)
    sp.add_argument('--password-stdin', action='store_true')
    if name == 'init-admin':
      sp.add_argument('--display-name')
      sp.add_argument('--no-starter-skills', action='store_true', help='skip the default organization skills')
  sp = add('sign-in-link', cmd_signin_link, 'print a one-time link that signs the Owner in on this computer')
  sp.add_argument('--conversation', type=int, help='chat to show first')
  sp.add_argument('--setup', action='store_true', help=argparse.SUPPRESS)      # scripts/quickstart.py, for itself
  add('seed-skills', cmd_seed_skills, 'install missing starter organization skills')
  sp = add('backup', cmd_backup, 'online backup with rotation')
  sp.add_argument('--out', help='explicit target file; outside the backups folder it gets its own complete set of files')
  sp = add('restore', cmd_restore, 'restore a backup into the data directory')
  sp.add_argument('source')
  sp.add_argument('--force', action='store_true', help='move an existing database aside')
  sp.add_argument('--memory-id-floor', type=int, metavar='N',
                  help='reserve all memory citation IDs through N, including deleted notes; use a trusted upper bound')
  sp.add_argument('--allow-missing-files', action='store_true',
                  help='restore the database even if the copies of some attachments are gone; the result lists them')
  sp = add('charter-migrate', cmd_charter_migrate, 'preview converting legacy role_policies texts into charter entries')
  sp.add_argument('--dry-run', action='store_true', help='inspect legacy role_policies read-only and print split plan')
  return p


def main(argv=None):
  args = build_parser().parse_args(argv)
  try:
    return args.fn(args)
  except config.ConfigError as exc:
    print(f'config error: {exc}', file=sys.stderr)
    return 2
  except Exception as exc:  # noqa: BLE001
    from .events import ApiError
    if isinstance(exc, (ApiError, FileExistsError, FileNotFoundError, RuntimeError)):
      print(f'error: {exc}', file=sys.stderr)
      return 1
    raise


if __name__ == '__main__':
  raise SystemExit(main())
