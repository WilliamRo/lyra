"""Release behavior against a disposable Git remote and a simulated service."""

import base64
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
import zlib
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

DEPLOY = Path(__file__).resolve().parents[2] / 'deploy'
sys.path.insert(0, str(DEPLOY))
try:
  import release
  import release_target as target
finally:
  sys.path.remove(str(DEPLOY))


class PublicInstallAssetTests(unittest.TestCase):
  def verify(self, markup, assets, responses, base='https://example.invalid'):
    files = {'index.html': markup.encode(), **assets}
    hashes = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}
    urls = {base + '/healthz': b'{"ok":true}', base + '/': files['index.html']}
    urls.update({base + '/static/' + name: body for name, body in files.items()})
    urls.update(responses)
    with (
      release.PublicChecks(base, 5, None) as checker,
      patch.object(checker, 'get', side_effect=urls.__getitem__) as get,
    ):
      self.assertEqual(checker.verify(hashes), len(files))
      self.assertEqual({call.args[0] for call in get.call_args_list}, set(urls))

  def test_root_install_links_verify_both_aliases_independently_of_static_files(self):
    markup = (
      '<link rel="manifest" href="/manifest.webmanifest">'
      '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
    )
    assets = {'manifest.webmanifest': b'{"name":"Lyra"}', 'apple-touch-icon.png': b'icon bytes'}
    responses = {'https://example.invalid/' + name: body for name, body in assets.items()}
    self.verify(markup, assets, responses)
    for url in responses:
      with self.subTest(url=url):
        with self.assertRaises(target.Failure) as exc:
          self.verify(markup, assets, {**responses, url: b'stale'})
        self.assertEqual(str(exc.exception), 'HTTP static parity failed for ' + urlsplit(url).path)

  def test_install_links_resolve_at_site_root_and_under_configured_prefix(self):
    self.verify(
      '<link rel="manifest" href="manifest.webmanifest"><link rel="apple-touch-icon" href="/apple-touch-icon.png">'
      '<link rel="apple-touch-icon" href="static/apple-touch-icon.png?v=42#icon">',
      {'manifest.webmanifest': b'{}', 'apple-touch-icon.png': b'icon'},
      {
        'https://example.invalid/board/manifest.webmanifest': b'{}',
        'https://example.invalid/apple-touch-icon.png': b'icon',
        'https://example.invalid/board/static/apple-touch-icon.png?v=42': b'icon',
      },
      base='https://example.invalid/board',
    )

  def test_root_install_links_require_an_explicit_alias_and_a_tracked_file(self):
    for rel, path, files in (
      ('manifest', '/manifest.webmanifest', {}),
      ('apple-touch-icon', '/apple-touch-icon.png', {}),
      ('manifest', '/evil.json', {}),
      ('manifest', '/evil.json', {'evil.json': b'{}'}),
      ('apple-touch-icon', '/other/apple-touch-icon.png', {'apple-touch-icon.png': b'icon'}),
    ):
      with self.subTest(path=path, files=files):
        with self.assertRaisesRegex(target.Failure, 'index references an untracked static asset'):
          self.verify(f'<link rel="{rel}" href="{path}">', files, {})


class ReleaseTests(unittest.TestCase):
  def setUp(self):
    scratch = tempfile.TemporaryDirectory()
    self.addCleanup(scratch.cleanup)
    self.root = Path(scratch.name)
    self.repo = self.root / 'operator clone'
    self.repo.mkdir()
    cwd = Path.cwd()
    os.chdir(self.repo)
    self.addCleanup(os.chdir, cwd)
    self.git('init', '-q', '-b', 'main')
    for k, v in {
      'user.name': 'QA',
      'user.email': 'qa@example.invalid',
      'core.autocrlf': 'false',
      'commit.gpgSign': 'false',
    }.items():
      self.git('config', k, v)
    shutil.copytree(DEPLOY, self.repo / 'deploy', ignore=shutil.ignore_patterns('__pycache__'))
    self.src = self.repo / 'server/lyra_server'
    (self.src / 'static').mkdir(parents=True)
    (self.src / 'db.py').write_text('SCHEMA_VERSION = 20\n')
    (self.src / 'static/index.html').write_text('<script src="/static/app.js?v=2"></script>')
    (self.src / 'static/app.js').write_text('old')
    self.git('add', '.')
    self.git('commit', '-qm', 'baseline')
    self.base = self.git('rev-parse', 'HEAD')
    self.remote = self.root / 'remote.git'
    self.git('init', '--bare', '-q', '-b', 'main', str(self.remote))
    self.git('remote', 'add', 'origin', str(self.remote))
    self.git('push', '-q', 'origin', 'main')
    self.hostdir = self.root / 'target with spaces'
    self.hostdir.mkdir()
    self.data = self.hostdir / 'data'
    (self.data / 'avatars').mkdir(parents=True)
    self.db = self.data / 'lyra.sqlite'
    with closing(sqlite3.connect(self.db)) as db:
      db.executescript("""
        CREATE TABLE meta(key TEXT, value TEXT);
        INSERT INTO meta VALUES ('schema_version','20');
        CREATE TABLE attachments(id INTEGER PRIMARY KEY,size_bytes INTEGER,sha256 TEXT);
        CREATE TABLE principals(avatar TEXT);
        CREATE TABLE projects(avatar TEXT);
      """)
      db.commit()
    self.site = self.hostdir / 'site'
    shutil.copytree(self.src, self.site / 'lyra_server')
    (self.site / 'lyra_server-1.dist-info').mkdir()
    self.config_path = self.root / 'external.toml'
    self.cfg = {k: str(self.hostdir / k) for k in target.PATHS}
    self.cfg.update(
      target_python=sys.executable,
      data_dir=str(self.data),
      restart_command=['restart-example'],
      pid_command=['pid-example'],
      local_url='http://192.0.2.10',
      base_url='https://example.invalid',
      health_timeout=1,
      env_check=['EXPECTED_KEY'],
      env_keys_command=['check-keys-example'],
    )
    self.manifest = Path(self.cfg['manifest_path'])
    self.pending = self.manifest.with_name(self.manifest.name + '.pending')
    self.active = Path(self.cfg['previous_dir']) / 'active.json'
    Path(self.cfg['server_cli']).write_text('previous entrypoint')
    self.config_path.write_text(
      'target_mode="local"\n[target]\n' + ''.join(f'{k} = {json.dumps(v)}\n' for k, v in self.cfg.items())
    )
    self.events = []
    self.invocations = []
    self.rpc = []
    self.pid = 20
    self.fault = ''
    self.race = False
    self.args = SimpleNamespace(
      action='deploy',
      config=str(self.config_path),
      ref='train/example',
      commit=None,
      tree=None,
      tag='live-20261203-1',
      tier0_static=False,
      dry_run=False,
    )
    self.addCleanup(patch.stopall)
    patch.object(release, '__file__', str(self.repo / 'deploy/release.py')).start()
    patch.object(target, '__file__', str(self.repo / 'deploy/release_target.py')).start()

  def git(self, *args):
    return subprocess.check_output(['git', *args], stderr=subprocess.PIPE).decode().strip()

  def train(self, files=None):
    self.git('checkout', '-q', '-B', self.args.ref, 'main')
    for path, body in (files if files is not None else {'server/lyra_server/static/app.js': 'new'}).items():
      p = self.repo / path
      if body is None:
        p.unlink()
      else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    self.git('add', '-A')
    self.git('commit', '-qm', 'candidate', '--allow-empty')
    self.args.commit = self.git('rev-parse', 'HEAD')
    self.args.tree = self.git('rev-parse', 'HEAD^{tree}')
    self.git('push', '-fq', 'origin', 'HEAD:refs/heads/' + self.args.ref)
    self.git('checkout', '-q', 'main')

  def refs(self):
    return self.git('ls-remote', '--refs', 'origin', 'refs/heads/main', 'refs/tags/*')

  def next_train(self):
    self.git('merge', '-q', '--ff-only', self.args.commit)
    self.args.ref = 'train/second'
    self.args.tag = 'live-20261203-2'
    self.train({'server/lyra_server/static/app.js': 'second'})

  def rollback(self):
    return release.execute(
      SimpleNamespace(
        **{
          **vars(self.args),
          'action': 'rollback',
          'ref': None,
          'tree': None,
          'commit': None,
          'tag': None,
          'tier0_static': False,
        }
      )
    )

  def fail_once(self, stage):
    if self.fault == stage:
      self.fault = ''
      raise target.Failure('injected ' + stage)

  def fake_command(self, args, *, input_bytes=None, stdin_file=None):
    args = list(map(str, args))
    self.invocations.append(args[:])
    if args[:2] == ['elevate-example', '-n']:
      args = args[2:]
    if args[:2] == ['installer-example', '-n']:
      args = args[2:]
    if args[:2] == ['service-example', '-n']:
      args = args[2:]
    if target.DB_PROBE in args:
      return subprocess.check_output([sys.executable, *args[1:]], stdin=stdin_file)
    if target.COPY_IMAGES in args:
      return subprocess.check_output([sys.executable, *args[1:]], input=input_bytes)
    if len(args) > 2 and (Path(args[2]).name == 'restore_package.py' or args[2:4] == ['-c', target.RESTORE_FILES]):
      return subprocess.check_output(args)

    def val(k):
      return Path(self.cfg[k])

    if args[0] == str(val('server_cli')):
      if args[1] == 'check-config':
        self.fail_once('check-config')
        return json.dumps({'ok': True, 'db': str(self.db)}).encode()
      self.assertEqual(args[1], 'backup')
      self.events.append('backup')
      self.fail_once('backup')
      backup = Path(args[-1])
      backup.parent.mkdir(parents=True, exist_ok=True)
      with closing(sqlite3.connect(self.db)) as src, closing(sqlite3.connect(backup)) as dest:
        src.backup(dest)
        dest.executescript(
          'CREATE TABLE backup_image_bytes(id INTEGER PRIMARY KEY,content BLOB);'
          'CREATE TABLE backup_avatar_bytes(name TEXT PRIMARY KEY,content BLOB);'
        )
      if hasattr(self, 'widget_zip'):
        with zipfile.ZipFile(str(backup) + '.widgets.zip', 'w') as archive:
          archive.writestr(*self.widget_zip)
      return b''
    if target.SITE in args:
      return os.fsencode(self.site)
    if args[0] == 'pid-example':
      return str(self.pid).encode()
    if args[0] == 'check-keys-example':
      self.assertEqual(args[1:], ['EXPECTED_KEY'])
      self.assertEqual(int(input_bytes), self.pid)
      self.fail_once('env')
      return b''
    if args[0] == 'restart-example':
      self.events.append('restart')
      if self.fault in ('schema-drift', 'migrated-but-failed', 'broken-foreign-key'):
        with closing(sqlite3.connect(self.db)) as db:
          if self.fault != 'broken-foreign-key':
            db.execute("UPDATE meta SET value='21' WHERE key='schema_version'")
          else:
            db.executescript(
              'CREATE TABLE p(id INTEGER PRIMARY KEY); CREATE TABLE c(i REFERENCES p(id));INSERT INTO c VALUES(1);'
            )
          db.commit()
        self.fail_once('migrated-but-failed')
        self.fault = ''
      if self.fault == 'stopped':
        self.pid = 0
        self.fail_once('stopped')
      self.fail_once('restart')
      self.pid += 1
      return b''
    if 'wheel' in args:
      self.events.append('wheel')
      self.fail_once('wheel')
      (Path(args[-2]) / 'lyra_server-1-py3-none-any.whl').write_bytes(b'w')
      return b''
    if 'install' in args:
      self.events.append('install')
      pkg = self.site / 'lyra_server'
      shutil.rmtree(pkg)
      shutil.copytree(Path(args[-2]).parent / 'server/lyra_server', pkg)
      self.fail_once('install')
      if self.fault == 'disk':
        self.fault = ''
        (pkg / 'db.py').write_text('unexpected')
      return b''
    if target.MIGRATE in args:
      self.events.append('migration')
      self.fail_once('migration')
      with closing(sqlite3.connect(args[-1])) as db:
        db.execute("UPDATE meta SET value='21' WHERE key='schema_version'")
        db.commit()
      return b''
    self.assertIn('os.chmod', ' '.join(args))
    self.fail_once('permissions')
    if target.BACKUP_MODE in args:
      return subprocess.check_output([sys.executable, *args[1:]])
    return b''

  def fake_get(self, url):
    path = urlsplit(url).path
    if path == '/healthz':
      return b'{"ok":true}'
    if path == '/':
      path = '/static/index.html'
    if path == '/static/app.js' and self.fault == 'parity':
      self.fault = ''
      return b'wrong'
    return (self.site / 'lyra_server' / path.lstrip('/')).read_bytes()

  def simulate(self):
    case = self

    class Local:
      def __init__(self, cfg):
        self.host = target.Host(cfg['target'])
        self.guard = target.target_lock(self.host.lock_path)
        self.guard.__enter__()

        def local_get(address):
          case.assertEqual(address, case.cfg['local_url'] + '/healthz')
          return case.fake_get(address)

        self.host.get = local_get

      def call(self, action, **kw):
        case.rpc.append(action)
        result = getattr(self.host, action)(**kw)
        if action == 'deploy' and case.race:
          case.race = False
          case.git('push', '-q', 'origin', case.base + ':refs/tags/' + case.args.tag)
        return result

      def close(self):
        self.guard.__exit__(None, None, None)

    patch.object(release, 'Worker', Local).start()
    patch.object(target, 'command', self.fake_command).start()

    def public_get(client, address):
      case.assertEqual(urlsplit(address).netloc, urlsplit(case.cfg['base_url']).netloc)
      return case.fake_get(address)

    patch.object(release.PublicChecks, 'get', public_get).start()

  def test_full_dry_run_deploy_retry_and_rollback(self):
    self.train()
    self.simulate()
    before = self.refs()
    self.args.dry_run = True
    plan = release.execute(self.args)
    self.assertTrue(plan['dry_run'])
    self.assertIn('--atomic', plan['git_push_argv'])
    self.assertEqual((self.events, self.refs()), ([], before))
    self.assertFalse(Path(self.cfg['manifest_path']).exists())
    self.args.dry_run = False
    receipt = release.execute(self.args)
    self.assertTrue(Path(receipt['backup']).is_file())
    self.assertEqual(receipt['static_files'], 2)
    self.assertEqual(receipt['tool_commit'], self.base)
    self.assertEqual(self.events, ['backup', 'wheel', 'install', 'restart'])
    self.assertEqual(self.refs().count(self.args.commit), 2)
    release.execute(self.args)
    self.assertEqual(self.events, ['backup', 'wheel', 'install', 'restart'])
    refs = self.refs()
    self.args.tag = 'live-20261203-2'
    self.assertEqual(release.execute(self.args)['state'], 'empty')
    self.assertEqual(self.refs(), refs)
    rollback = SimpleNamespace(
      **{**vars(self.args), 'action': 'rollback', 'ref': None, 'tree': None, 'commit': None, 'tag': None}
    )
    receipt = release.execute(rollback)
    self.assertEqual(receipt['commit'], self.base)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'old')
    self.assertEqual(self.refs(), refs)

  def test_pin_ancestry_forbidden_commit_and_early_tag_conflict(self):
    self.train()
    self.simulate()
    tip = self.args.commit
    self.args.tree = '0' * 40
    with self.assertRaisesRegex(release.Refused, 'approved pin'):
      release.execute(self.args)
    self.args.tree = self.git('rev-parse', tip + '^{tree}')
    self.git('checkout', '-q', self.args.ref)
    self.git('commit', '--allow-empty', '-qm', 'same tree different tip')
    self.git('push', '-q', 'origin', 'HEAD:refs/heads/' + self.args.ref)
    self.git('checkout', '-q', 'main')
    with self.assertRaisesRegex(release.Refused, 'approved pin'):
      release.execute(self.args)
    self.args.commit = self.git('rev-parse', self.args.ref)
    with patch.object(release, 'BAD', (tip[:10],)):
      with self.assertRaisesRegex(release.Refused, 'forbidden'):
        release.execute(self.args)
    self.git('push', '-q', 'origin', self.base + ':refs/tags/' + self.args.tag)
    with self.assertRaisesRegex(release.Refused, 'another commit'):
      release.execute(self.args)
    self.git('push', '-q', 'origin', ':refs/tags/' + self.args.tag)
    self.git('commit', '--allow-empty', '-qm', 'diverged main')
    self.git('push', '-q', 'origin', 'main')
    with self.assertRaisesRegex(release.Refused, 'merge-base'):
      release.execute(self.args)
    self.assertEqual(self.events, [])

  def test_atomic_conflict_after_cutover_retry_without_install(self):
    self.train()
    self.simulate()
    self.race = True
    with self.assertRaisesRegex(release.Refused, 'publication is unconfirmed'):
      release.execute(self.args)
    self.assertEqual(self.refs().count(self.base), 2)
    self.assertEqual(self.events.count('restart'), 1)
    self.git('push', '-q', 'origin', ':refs/tags/' + self.args.tag)
    receipt = release.execute(self.args)
    self.assertEqual(receipt['commit'], self.args.commit)
    self.assertEqual(self.refs().count(self.args.commit), 2)
    self.assertEqual(self.events.count('restart'), 1)

  def test_dry_plan_matches_commands_and_limits_elevation(self):
    self.train()
    images = self.data / 'avatars'
    (images / 'fixture.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture')
    with self.config_path.open('a') as f:
      f.write('privilege_prefix = ["elevate-example", "-n"]\n')
      f.write('service_prefix = ["service-example", "-n"]\n')
      f.write('install_prefix = ["installer-example", "-n"]\n')
      f.write('[target.overlays]\n"static/avatars" = ' + json.dumps(str(images)) + '\n')
    self.simulate()
    previous_value = os.environ.get('EXPECTED_KEY')
    if previous_value is None:
      self.addCleanup(os.environ.pop, 'EXPECTED_KEY', None)
    else:
      self.addCleanup(os.environ.__setitem__, 'EXPECTED_KEY', previous_value)
    os.environ['EXPECTED_KEY'] = 'fixture-value-should-stay-private'
    with patch.object(target.time, 'time_ns', return_value=1000):
      self.args.dry_run = True
      plan = release.execute(self.args)
      self.assertEqual(plan['worker_user'], target.effective_user())
      self.assertNotIn(os.environ['EXPECTED_KEY'], json.dumps(plan))
      self.invocations.clear()
      self.args.dry_run = False
      receipt = release.execute(self.args)
      self.assertEqual(self.invocations, plan['commands'])
      self.assertNotIn(os.environ['EXPECTED_KEY'], json.dumps(receipt))
      self.assertNotIn(os.environ['EXPECTED_KEY'], Path(self.cfg['manifest_path']).read_text())
      elevated = [args[2] for args in self.invocations if args[:2] == ['elevate-example', '-n']]
      self.assertEqual(
        elevated, [sys.executable, 'pid-example', 'restart-example', 'pid-example', 'check-keys-example']
      )
      installs = [args for args in self.invocations if args[0] == 'installer-example']
      self.assertEqual(len(installs), 2)
      self.assertIn('pip', installs[0])
      self.assertIn(target.COPY_IMAGES, installs[1])
      service_calls = [args for args in self.invocations if args[0] == 'service-example']
      self.assertEqual(len(service_calls), 8)
      for args in self.invocations:
        if 'check-config' in args or 'backup' in args or target.DB_PROBE in args:
          self.assertEqual(args[:2], ['service-example', '-n'])
      self.assertEqual(
        [args[args.index(target.DB_PROBE) + 1] for args in service_calls if target.DB_PROBE in args],
        ['schema', 'newest', 'check', 'check', 'check'],
      )
      self.args.dry_run = True
      restore_plan = self.rollback()
      restores = [args for args in restore_plan['commands'] if args[0] == 'installer-example']
      self.assertEqual(len(restores), 2)
      self.assertIn(target.RESTORE_FILES, restores[0])
      self.assertIn(target.COPY_IMAGES, restores[1])

  def test_health_failure_and_damaged_live_candidate_do_not_publish(self):
    self.train()
    self.simulate()
    before = self.refs()
    healthy = target.Host.health

    def fail_new_once(host):
      self.fail_once('health')
      return healthy(host)

    with patch.object(target.Host, 'health', fail_new_once):
      self.fault = 'health'
      with self.assertRaisesRegex(target.Failure, 'health'):
        release.execute(self.args)
    self.assertEqual(self.refs(), before)
    self.race = True
    with self.assertRaises(release.Refused):
      release.execute(self.args)
    self.git('push', '-q', 'origin', ':refs/tags/' + self.args.tag)
    restarts = self.events.count('restart')
    (self.site / 'lyra_server/db.py').write_text('drift')
    with self.assertRaisesRegex(target.Failure, 'installed package'):
      release.execute(self.args)
    self.assertEqual(self.events.count('restart'), restarts)
    self.assertEqual(self.refs(), before)

  def test_invalid_inputs_require_external_config_and_main_checkout(self):
    self.train()
    for key, value in (
      ('ref', 'not-a-train'),
      ('ref', 'train/a..b'),
      ('commit', '123abcd'),
      ('tree', 'f' * 41),
      ('tag', 'live-20261301-5'),
      ('tag', 'live-20261203-other'),
    ):
      with self.subTest(key=key):
        args = SimpleNamespace(**{**vars(self.args), key: value})
        with self.assertRaises(ValueError):
          release.validate_args(args)
    local = self.repo / 'example.toml'
    shutil.copyfile(self.config_path, local)
    with self.assertRaisesRegex(release.Refused, 'outside'):
      release.load_config(local, self.repo)
    self.git('checkout', '-q', self.args.ref)
    with self.assertRaisesRegex(release.Refused, 'main checkout'):
      release.checkout()

  def test_eligible_test_python_missing_stale_manifest_and_first_tier0(self):
    self.train({'server/tests/test_new.py': 'pass'})
    self.simulate()
    self.args.tier0_static = True
    for manifest in (None, dict(release.describe(self.base), commit='f' * 40)):
      if manifest:
        target.atomic_json(Path(self.cfg['manifest_path']), manifest)
      with self.assertRaisesRegex(target.Failure, 'manifest matching'):
        release.execute(self.args)
    self.assertEqual(self.events, [])
    target.atomic_json(Path(self.cfg['manifest_path']), release.describe(self.base))
    receipt = release.execute(self.args)
    self.assertTrue(receipt['tier0_skip'])
    self.assertNotIn('backup', self.events)
    self.assertIn('age_seconds', receipt['rollback_backup'])

  def test_tier0_empty_rename_python_schema_and_nonregular(self):
    self.train({})
    self.simulate()
    self.args.tier0_static = True
    refs = self.refs()
    with self.assertRaisesRegex(target.Failure, 'empty diff without a verified manifest'):
      release.execute(self.args)
    self.assertEqual(self.refs(), refs)
    for path in (
      'server/lyra_server/static/new.py',
      'server/lyra_server/new.py',
      'server/pyproject.toml',
      'deploy/thing',
      'server/lyra_server/schema.sql',
    ):
      with self.subTest(path=path):
        self.train({path: 'test'})
        with self.assertRaisesRegex(release.Refused, 'non-static'):
          release.execute(self.args)
    self.train({'deploy/app.js': 'old', 'server/lyra_server/static/app.js': None})
    with self.assertRaisesRegex(release.Refused, 'non-static'):
      release.execute(self.args)
    for mode in ('120000', '160000'):
      self.git('checkout', '-q', self.args.ref)
      self.git('reset', '--hard', '-q', self.base)
      oid = self.base if mode == '160000' else self.git('rev-parse', 'HEAD:server/lyra_server/static/app.js')
      self.git('update-index', '--add', '--cacheinfo', mode, oid, 'server/tests/entry')
      self.git('commit', '-qm', 'nonregular')
      tip = self.git('rev-parse', 'HEAD')
      self.assertEqual(release.classify(self.base, tip), [('server/tests/entry', False)])
      self.git('checkout', '-q', '-f', 'main')
    self.assertEqual(self.events, [])

  def test_failures_leave_both_refs_unchanged(self):
    self.train()
    self.simulate()
    before = self.refs()
    for fault in (
      'check-config',
      'backup',
      'permissions',
      'wheel',
      'install',
      'disk',
      'restart',
      'stopped',
      'env',
      'parity',
    ):
      with self.subTest(fault=fault):
        self.fault = fault
        with self.assertRaises(target.Failure):
          release.execute(self.args)
        self.assertEqual(self.refs(), before)
        self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'old')
        self.assertFalse(Path(self.cfg['manifest_path'] + '.pending').exists())

  def test_schema_bump_rehearsal_and_operator_recovery(self):
    self.train({'server/lyra_server/db.py': 'SCHEMA_VERSION = 21\n'})
    self.simulate()
    before = self.refs()
    self.fault = 'migration'
    with self.assertRaisesRegex(target.Failure, 'migration'):
      release.execute(self.args)
    self.assertNotIn('install', self.events)
    self.fault = 'restart'
    with self.assertRaisesRegex(target.Failure, 'previous package restored and verified'):
      release.execute(self.args)
    self.assertFalse(self.pending.exists())
    self.fault = 'migrated-but-failed'
    with self.assertRaisesRegex(target.Failure, 'Operator restore'):
      release.execute(self.args)
    self.assertTrue(Path(self.cfg['manifest_path'] + '.pending').exists())
    host = target.Host(self.cfg)
    with self.assertRaisesRegex(target.Failure, 'Operator restore'):
      host.rollback(False)
    with closing(sqlite3.connect(self.db)) as db:
      self.assertEqual(db.execute('SELECT value FROM meta').fetchone()[0], '21')
      db.execute("UPDATE meta SET value='20'")
      db.commit()
    self.assertEqual(self.rollback()['commit'], self.base)
    self.assertFalse(self.pending.exists())
    self.assertEqual(self.refs(), before)

  # --- Task #489: what a release leaves behind ---

  def attempt(self, number, tag='live-20261101-1'):
    path = Path(self.cfg['releases_dir']) / f'{tag}-{self.base}-{number}'
    (path / 'server').mkdir(parents=True)
    (path / 'server/file').write_text('staged')
    return path.name

  def old_snapshot(self, number, age, complete=True):
    path = self.active.parent / f'tmp{number:08d}'
    (path / 'lyra_server').mkdir(parents=True)
    if complete:
      (path / 'manifest.json').write_text('{}')
      os.utime(path / 'manifest.json', (age, age))
    return path.name

  def names(self, key):
    return {p.name for p in Path(self.cfg[key]).iterdir()}

  def warnings(self, action):
    with patch('sys.stderr', new_callable=io.StringIO) as err:
      result = action()
    return result, err.getvalue().splitlines()

  def test_migration_rehearsal_copy_never_outlives_the_rehearsal(self):
    self.train({'server/lyra_server/db.py': 'SCHEMA_VERSION = 21\n'})
    self.simulate()
    releases = Path(self.cfg['releases_dir'])
    seen = []

    def watch(args, **kw):
      out = self.fake_command(args, **kw)
      args = list(map(str, args))
      folder = next(iter(releases.glob('*/migration')), None)
      if target.MIGRATE in args:
        for suffix in ('-wal', '-shm'):
          Path(args[-1] + suffix).write_bytes(b'left open')
      elif target.DB_PROBE in args and 'check.sqlite' in args[-2]:
        seen.append(('check', sorted(p.name for p in folder.iterdir())))
        if self.fault == 'files gone':
          Path(args[-2]).unlink()
        elif self.fault == 'folder gone':
          shutil.rmtree(folder)
        self.fail_once('check')
      elif 'wheel' in args:
        seen.append(('wheel', folder))
      return out

    copies = ['check.sqlite', 'check.sqlite-shm', 'check.sqlite-wal']
    with patch.object(target, 'command', watch):
      # 1. A dry run only lists the rehearsal. It makes no copy.
      self.args.dry_run = True
      plan = release.execute(self.args)
      self.assertTrue(any(target.MIGRATE in cmd for cmd in plan['commands']))
      self.assertFalse(releases.exists())
      self.args.dry_run = False
      # 2. A failed rehearsal reports its own error, even if the copy can't be removed. Backup and source stay.
      for stage in ('migration', 'check'):
        self.fault = stage
        with self.assertRaisesRegex(target.Failure, 'injected ' + stage):
          release.execute(self.args)
        self.assertEqual(list(releases.glob('*/migration')), [])
      self.fault = 'migration'
      with patch.object(target.shutil, 'rmtree', side_effect=PermissionError('locked')):
        with patch('sys.stderr', new_callable=io.StringIO) as err:
          with self.assertRaisesRegex(target.Failure, 'injected migration'):
            release.execute(self.args)
      self.assertRegex(err.getvalue(), r'^Warning: could not remove .*migration\n$')
      shutil.rmtree(next(iter(releases.glob('*/migration'))))
      self.assertEqual(len(list(releases.glob('*/server/lyra_server/db.py'))), 3)
      self.assertEqual(len(list((self.data / 'backups').glob('*.sqlite'))), 3)
      # 3. In a live release it is gone before the build starts, also when part of it had gone by itself.
      for fault in ('files gone', 'folder gone'):
        seen.clear()
        self.fault = fault
        with patch.object(target.Host, 'snapshot', side_effect=target.Failure('stop before the cutover')):
          with self.assertRaisesRegex(target.Failure, 'stop before'):
            release.execute(self.args)
        self.assertEqual(seen, [('check', copies), ('wheel', None)])
      seen.clear()
      self.fault = 'schema-drift'                              # the restarted service migrates the live database
      receipt, warned = self.warnings(lambda: release.execute(self.args))
      self.assertEqual((receipt['state'], warned, seen), ('verified', [], [('check', copies), ('wheel', None)]))
    self.assertEqual(target.read_json(self.manifest)['schema'], 21)
    self.assertEqual(list(releases.glob('*/migration')), [])

  def test_committed_release_keeps_the_newest_attempts_and_snapshots(self):
    self.train()
    self.simulate()
    releases, previous = Path(self.cfg['releases_dir']), self.active.parent
    outside = self.root / 'outside'
    outside.mkdir()
    (outside / 'keep').write_text('not a release')
    # By the number in the name, not by text order or file times: 9 is older than 10.
    attempts = [self.attempt(n, tag) for n, tag in
                ((8, 'live-20261109-9'), (9, 'live-20261101-1'), (10, 'live-20261101-1'), (11, 'a-b'), (12, 'live-1'), (13, 'live-1'), (14, 'live-1'))]
    os.utime(releases / attempts[0])
    snapshots = [self.old_snapshot(n, age) for n, age in ((1, 700), (2, 100), (3, 600), (4, 200), (5, 500), (6, 300), (7, 400))]
    broken = self.old_snapshot(8, 0, complete=False)
    strangers = {}
    for folder, link, file in ((releases, f'live-1-{self.base}-1', f'live-1-{self.base}-2'), (previous, 'tmp0000000x', 'tmp0000000y')):
      (folder / 'notes').mkdir()
      (folder / 'notes/file').write_text('mine')
      (folder / file).write_text('a file')
      strangers[folder] = {'notes', file}
      if os.name == 'posix':
        (folder / link).symlink_to(outside, target_is_directory=True)
        strangers[folder].add(link)
    receipt, warned = self.warnings(lambda: release.execute(self.args))
    self.assertEqual((receipt['state'], warned), ('verified', []))
    live = {n for n in self.names('releases_dir') if n.startswith(self.args.tag)}
    self.assertEqual(len(live), 1)
    self.assertEqual(self.names('releases_dir'), live | set(attempts[3:]) | strangers[releases])
    active = target.read_json(self.active)['snapshot']
    self.assertEqual(self.names('previous_dir'),
                     {'active.json', active} | {snapshots[n] for n in (0, 2, 4, 6)} | strangers[previous])
    self.assertNotIn(broken, self.names('previous_dir'))
    self.assertEqual([p.name for p in outside.iterdir()], ['keep'])
    self.assertTrue(all((folder / 'notes/file').is_file() for folder in strangers))
    # Rollback still works, and its commit cleans up as well.
    self.attempt(3)
    self.assertEqual(self.rollback()['commit'], self.base)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'old')
    self.assertEqual(self.names('releases_dir'), live | set(attempts[3:]) | strangers[releases])
    self.assertEqual(target.read_json(self.active)['snapshot'], active)

  def test_active_snapshot_outlives_newer_ones_of_failed_releases(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    first, manifest = target.read_json(self.active)['snapshot'], target.read_json(self.manifest)
    os.utime(self.active.parent / first / 'manifest.json', (1, 1))
    newer = [self.old_snapshot(n, 100 + n) for n in range(6)]
    self.next_train()
    self.fault = 'restart'
    with self.assertRaisesRegex(target.Failure, 'previous package restored and verified'):
      release.execute(self.args)
    self.assertEqual((target.read_json(self.active)['snapshot'], target.read_json(self.manifest)), (first, manifest))
    left = self.names('previous_dir')
    self.assertEqual((len(left), left & set(newer)), (7, set(newer[2:])))            # active.json, 5 newest, the active one
    self.assertEqual(self.rollback()['commit'], self.base)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'old')

  def test_retention_reads_pending_records_and_stops_at_an_unreadable_one(self):
    snapshots = [self.old_snapshot(n, 100 + n) for n in range(9)]
    host = target.Host(self.cfg)
    target.atomic_json(self.active, {'snapshot': snapshots[0]})
    pending = {'snapshot': snapshots[1], 'previous_active': {'snapshot': snapshots[2]}}
    target.atomic_json(self.pending, pending)
    self.active.write_text('{"snapshot": ')
    self.attempt(1)
    old = [self.attempt(n) for n in range(2, 7)]
    _, warned = self.warnings(host.prune)
    self.assertEqual(warned, ['Warning: prune_snapshots stopped: JSONDecodeError'])
    self.assertEqual(self.names('previous_dir'), {'active.json', *snapshots})
    self.assertEqual(self.names('releases_dir'), set(old))                            # the other folder is still cleaned
    target.atomic_json(self.active, {'snapshot': snapshots[0]})
    self.assertEqual(self.warnings(host.prune)[1], [])
    self.assertEqual(self.names('previous_dir'), {'active.json', *snapshots[:3], *snapshots[4:]})
    self.pending.unlink()
    host.work = Path(self.cfg['releases_dir']) / self.attempt(1)
    host.prune()
    self.assertEqual(self.names('previous_dir'), {'active.json', snapshots[0], *snapshots[4:]})
    self.assertEqual(self.names('releases_dir'), {host.work.name, *old})              # the attempt of this very release

  def test_failed_cleanup_never_fails_a_committed_release(self):
    self.train()
    self.simulate()
    old = [self.attempt(n) for n in range(1, 8)]
    snapshots = [self.old_snapshot(n, 100 + n) for n in range(7)]
    sync = target.sync_directory

    def fail_after_unlink(directory):
      if directory == self.pending.parent and self.manifest.exists() and not self.pending.exists():
        raise OSError('pending directory sync failed')
      sync(directory)

    # 1. Until the cleared pending record is on disk, the release is not committed and nothing is deleted.
    with patch.object(target, 'sync_directory', side_effect=fail_after_unlink):
      with self.assertRaisesRegex(OSError, 'sync failed'):
        release.execute(self.args)
    self.assertTrue(set(old) <= self.names('releases_dir') and set(snapshots) <= self.names('previous_dir'))
    self.assertEqual(release.execute(self.args)['state'], 'verified')
    # 2. Every way the cleanup can fail: the release is published, its records are right, and the operator is told.
    faults = (
      ('rmtree', patch.object(target.shutil, 'rmtree', side_effect=PermissionError('locked')), 'Warning: could not remove '),
      ('scandir', patch.object(target, 'own_folders', side_effect=OSError('unreadable')), 'Warning: prune_'),
      ('no console', patch.object(target, 'own_folders', side_effect=OSError('unreadable')), None),
    )
    for n, (name, fault, message) in enumerate(faults, 2):
      with self.subTest(fault=name):
        self.git('merge', '-q', '--ff-only', self.args.commit)
        self.args.ref, self.args.tag = f'train/{n}', f'live-20261203-{n}'
        self.train({'server/lyra_server/static/app.js': f'release {n}'})
        commit = target.Host.commit

        def failing(host, **kw):
          with fault:
            if message is None:
              with patch('builtins.print', side_effect=BrokenPipeError):
                return commit(host, **kw)
            return commit(host, **kw)

        with patch.object(target.Host, 'commit', failing):
          receipt, warned = self.warnings(lambda: release.execute(self.args))
        self.assertEqual(receipt['state'], 'verified')
        self.assertTrue(all(line.startswith(message) for line in warned) if message else not warned, warned)
        self.assertEqual(bool(warned), message is not None)
        self.assertEqual(target.read_json(self.manifest)['commit'], self.args.commit)
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.refs().count(self.args.commit), 2)
        self.assertTrue(set(old) <= self.names('releases_dir'))
    # 3. The next commit catches up.
    self.rollback()
    self.assertEqual(len(self.names('releases_dir')), 5)
    self.assertEqual(len(self.names('previous_dir')), 6)

  def assert_database_blocks_recovery(self, fault):
    self.train()
    self.simulate()
    refs = self.refs()
    self.fault = fault
    with self.assertRaisesRegex(target.Failure, 'Operator restore'):
      release.execute(self.args)
    pending = target.read_json(self.pending)
    self.assertEqual(pending['operation'], 'deploy')
    self.assertTrue(Path(pending['backup']).is_file())
    self.assertTrue((self.active.parent / pending['snapshot'] / 'manifest.json').is_file())
    with self.assertRaisesRegex(target.Failure, 'Operator restore'):
      self.rollback()
    self.assertEqual(self.events.count('restart'), 1)
    self.assertFalse(any(target.RESTORE_FILES in cmd for cmd in self.invocations))
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'new')
    self.assertEqual(target.read_json(self.pending), pending)
    self.assertEqual(self.refs(), refs)

  def test_automatic_rollback_refuses_actual_database_schema_change(self):
    self.assert_database_blocks_recovery('schema-drift')

  def test_automatic_rollback_refuses_database_integrity_failure(self):
    self.assert_database_blocks_recovery('broken-foreign-key')

  def test_explicit_rollback_records_refusal_and_resumes_after_database_recovery(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    with closing(sqlite3.connect(self.db)) as db:
      db.execute("UPDATE meta SET value='21'")
      db.commit()
    with self.assertRaisesRegex(target.Failure, 'Operator restore'):
      self.rollback()
    record = target.read_json(self.pending)
    self.assertEqual((record['from_commit'], record['to_commit']), (self.args.commit, self.base))
    self.assertEqual(self.events.count('restart'), 1)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'new')
    with closing(sqlite3.connect(self.db)) as db:
      db.execute("UPDATE meta SET value='20'")
      db.commit()
    self.assertEqual(self.rollback()['commit'], self.base)
    self.assertFalse(self.pending.exists())

  def test_explicit_rollback_retry_uses_durable_intent(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    refs = self.refs()
    original = target.read_json(self.manifest)
    self.fault = 'restart'
    with self.assertRaisesRegex(target.Failure, 'restart'):
      self.rollback()
    record = target.read_json(self.pending)
    self.assertEqual(record['operation'], 'rollback')
    self.assertEqual((record['from_commit'], record['to_commit']), (self.args.commit, self.base))
    self.assertEqual(record['snapshot'], target.read_json(self.active)['snapshot'])
    self.assertEqual(record['backup'], original['backup'])
    self.assertEqual(target.read_json(self.manifest), original)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'old')
    with self.assertRaisesRegex(target.Failure, 'unfinished'):
      release.execute(self.args)
    with patch.object(target, 'atomic_json', wraps=target.atomic_json) as writes:
      self.assertEqual(self.rollback()['commit'], self.base)
    self.assertFalse(any(call.args[0] == self.pending for call in writes.call_args_list))
    self.assertEqual(target.read_json(self.manifest)['commit'], self.base)
    self.assertFalse(self.pending.exists())
    self.assertEqual(self.refs(), refs)

  def test_staging_snapshot_does_not_replace_active_recovery_point(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    manifest, active = target.read_json(self.manifest), target.read_json(self.active)
    self.next_train()
    write = target.atomic_json

    def fail_pending(path, data):
      if path == self.pending:
        raise OSError('pending write failed')
      return write(path, data)

    with patch.object(target, 'atomic_json', side_effect=fail_pending), self.assertRaisesRegex(OSError, 'pending'):
      release.execute(self.args)
    self.assertEqual(target.read_json(self.manifest), manifest)
    self.assertEqual(target.read_json(self.active), active)
    self.assertFalse(self.pending.exists())
    self.assertEqual(self.events.count('install'), 1)
    self.assertEqual(self.rollback()['commit'], self.base)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'old')

  def test_interrupted_metadata_publication_recovers_staged_snapshot(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    manifest, active = target.read_json(self.manifest), target.read_json(self.active)
    refs = self.refs()
    self.next_train()
    write = target.atomic_json

    def fail_active(path, data):
      if path == self.active:
        raise OSError('active write failed')
      return write(path, data)

    with patch.object(target, 'atomic_json', side_effect=fail_active), self.assertRaisesRegex(OSError, 'active'):
      release.execute(self.args)
    pending = target.read_json(self.pending)
    self.assertNotEqual(pending['snapshot'], active['snapshot'])
    self.assertEqual(target.read_json(self.active), active)
    self.assertEqual(self.rollback()['commit'], manifest['commit'])
    self.assertEqual(target.read_json(self.manifest), manifest)
    self.assertEqual(target.read_json(self.active), active)
    self.assertFalse(self.pending.exists())
    self.assertEqual(self.refs(), refs)

  def test_failed_tier0_keeps_full_manifest_and_verifiable_retry(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    first = SimpleNamespace(**vars(self.args))
    manifest, active = target.read_json(self.manifest), target.read_json(self.active)
    self.next_train()
    self.args.tier0_static = True
    self.fault = 'restart'
    with self.assertRaisesRegex(target.Failure, 'previous package restored and verified'):
      release.execute(self.args)
    self.assertEqual(target.read_json(self.manifest), manifest)
    self.assertEqual(target.read_json(self.active), active)
    events = self.events.copy()
    result = release.execute(first)
    self.assertEqual((result['state'], result['backup']), ('verified', manifest['backup']))
    self.assertEqual(self.events, events)

  def test_resolved_versioned_asset_failure_prevents_publication(self):
    self.train(
      {
        'server/lyra_server/static/index.html': '<base href="./assets/"><script src="../static/app.js?v=next#local"></script>'
        '<script src="https://other.invalid/static/app.js?v=external"></script>'
      }
    )
    self.simulate()
    refs = self.refs()
    requests = []
    get = self.fake_get

    def cached(address):
      requests.append(address)
      if address == self.cfg['base_url'] + '/static/app.js?v=next':
        return b'stale cached response'
      return get(address)

    with (
      patch.object(self, 'fake_get', side_effect=cached),
      self.assertRaisesRegex(target.Failure, 'HTTP static parity'),
    ):
      release.execute(self.args)
    self.assertIn(self.cfg['base_url'] + '/static/app.js?v=next', requests)
    self.assertFalse(any('other.invalid' in u for u in requests))
    self.assertEqual(self.refs(), refs)

  def test_untracked_same_origin_index_reference_prevents_publication(self):
    self.simulate()
    refs = self.refs()
    for markup in ('<script src="./missing.js?v=3"></script>', '<img srcset="/static/missing.webp?v=1 2x">'):
      with self.subTest(markup=markup):
        self.train({'server/lyra_server/static/index.html': markup})
        with self.assertRaisesRegex(target.Failure, 'index references an untracked'):
          release.execute(self.args)
        self.assertEqual(self.refs(), refs)
        self.assertFalse(self.pending.exists())

  def test_navigation_is_ignored_and_only_resource_links_are_checked(self):
    self.train(
      {
        'server/lyra_server/static/index.html': '<a href="/guest">Guest</a><link rel="canonical" href="/about">'
        '<link rel="preload" href="/static/app.js?resource">'
      }
    )
    self.simulate()
    with patch.object(self, 'fake_get', wraps=self.fake_get) as requests:
      release.execute(self.args)
    urls = {call.args[0] for call in requests.call_args_list}
    self.assertIn(self.cfg['base_url'] + '/static/app.js?resource', urls)
    self.assertFalse(any(urlsplit(address).path in ('/guest', '/about') for address in urls))
    parser = release.Assets()
    parser.feed(
      '<link rel="alternate stylesheet" href="sheet"><link rel="ICON" href="icon">'
      '<link rel="manifest" href="manifest"><script src="script"></script>'
      '<video src="video"></video><audio src="audio"></audio>'
      '<img src="image" srcset="small 1x, large 2x"><source src="source">'
    )
    self.assertEqual(parser.refs, set('sheet icon manifest script video audio image small large source'.split()))

  def test_public_failure_keeps_cutover_pending_until_restored_bytes_are_verified(self):
    self.train()
    self.simulate()
    before = self.refs()
    fetched = self.fake_get
    verified = []

    def stale(address):
      value = fetched(address)
      if address == self.cfg['base_url'] + '/static/app.js?v=2':
        self.assertFalse(self.manifest.exists())
        self.assertFalse(self.active.exists())
        operation = target.read_json(self.pending)['operation']
        with self.assertRaisesRegex(target.Failure, 'locked'), target.target_lock(Path(self.cfg['lock_path'])):
          self.fail('controller released the lock before public verification')
        verified.append((operation, value))
        if operation == 'deploy':
          return b'stale public response'
      return value

    with (
      patch.object(release, 'run_git', wraps=release.run_git) as git,
      patch.object(self, 'fake_get', side_effect=stale),
      self.assertRaisesRegex(target.Failure, 'HTTP static parity'),
    ):
      release.execute(self.args)
    self.assertFalse(any(c.args[0] == 'push' and '--dry-run' not in c.args for c in git.call_args_list))
    self.assertEqual(verified, [('deploy', b'new'), ('rollback', b'old')])
    self.assertEqual(self.rpc, ['plan', 'deploy', 'abort', 'commit'])
    self.assertEqual(self.events.count('restart'), 2)
    self.assertEqual(target.read_json(self.manifest)['commit'], self.base)
    self.assertFalse(self.pending.exists())
    self.assertEqual(self.refs(), before)

  def test_controller_crash_before_commit_recovers_without_publishing(self):
    self.train()
    self.simulate()
    before = self.refs()
    verify = release.PublicChecks.verify

    def disconnect(client, hashes):
      verify(client, hashes)
      raise SystemExit('controller lost before commit')

    with (
      patch.object(release, 'run_git', wraps=release.run_git) as git,
      patch.object(release.PublicChecks, 'verify', disconnect),
      self.assertRaises(SystemExit),
    ):
      release.execute(self.args)
    self.assertEqual(self.rpc, ['plan', 'deploy'])
    self.assertFalse(any(c.args[0] == 'push' and '--dry-run' not in c.args for c in git.call_args_list))
    pending = target.read_json(self.pending)
    self.assertEqual((pending['operation'], pending['commit']), ('deploy', self.args.commit))
    self.assertFalse(self.manifest.exists())
    self.assertFalse(self.active.exists())
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_bytes(), b'new')
    self.assertEqual(self.refs(), before)
    self.args.dry_run = True
    self.assertEqual(release.execute(self.args)['state'], 'recovery-plan')
    self.assertEqual(target.read_json(self.pending), pending)
    self.args.dry_run = False
    with (
      patch.object(release, 'run_git', wraps=release.run_git) as git,
      self.assertRaisesRegex(release.Refused, 'interrupted cutover rolled back and verified'),
    ):
      release.execute(self.args)
    self.assertFalse(any(c.args[0] == 'push' and '--dry-run' not in c.args for c in git.call_args_list))

    self.assertFalse(self.pending.exists())
    self.assertEqual(target.read_json(self.manifest)['commit'], self.base)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_bytes(), b'old')
    self.assertEqual(self.refs(), before)

  def test_failed_pending_directory_sync_blocks_publication_and_retry(self):
    self.train()
    self.simulate()
    before = self.refs()
    sync = target.sync_directory

    def fail_after_unlink(directory):
      if directory == self.pending.parent and self.manifest.exists() and not self.pending.exists():
        raise OSError('pending directory sync failed')
      sync(directory)

    with patch.object(target, 'sync_directory', side_effect=fail_after_unlink):
      for _ in range(2):
        with self.assertRaisesRegex(OSError, 'pending directory sync failed'):
          release.execute(self.args)
        self.assertEqual(self.refs(), before)
    self.assertEqual(release.execute(self.args)['commit'], self.args.commit)
    self.assertEqual(self.events.count('install'), 1)
    self.assertEqual(self.refs().count(self.args.commit), 2)

  def test_rollback_syncs_removed_active_pointer_before_clearing_pending(self):
    host = target.Host(self.cfg)
    self.active.parent.mkdir()
    intent = {'operation': 'rollback'}
    manifest = {'commit': self.base, 'tree': self.git('rev-parse', 'HEAD^{tree}')}
    target.atomic_json(self.active, {'snapshot': 'superseded'})
    target.atomic_json(self.pending, intent)
    host.awaiting = (intent, manifest, None)
    sync = target.sync_directory
    observed = []

    def record(directory):
      observed.append((directory, self.active.exists(), self.pending.exists()))
      sync(directory)

    with patch.object(target, 'sync_directory', side_effect=record):
      self.assertTrue(host.commit(**manifest))
    self.assertEqual(observed[-2:], [(self.active.parent, False, True), (self.pending.parent, False, False)])

  def test_rollback_retry_requires_directory_sync_without_another_restart(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    refs = self.refs()
    sync = target.sync_directory
    sync_attempts = 0
    fail = True

    def sync_after_unlink(directory):
      nonlocal sync_attempts
      if directory == self.pending.parent and not self.pending.exists():
        sync_attempts += 1
        if fail:
          raise OSError('rollback directory sync failed')
      sync(directory)

    with patch.object(target, 'sync_directory', side_effect=sync_after_unlink):
      for attempt in (1, 2):
        with self.assertRaisesRegex(OSError, 'rollback directory sync failed'):
          self.rollback()
        self.assertEqual(sync_attempts, attempt)
        self.assertFalse(self.pending.exists())
        self.assertEqual(target.read_json(self.manifest)['commit'], self.base)
        self.assertEqual(self.events.count('restart'), 2)
        self.assertEqual(self.refs(), refs)
      fail = False
      receipt = self.rollback()
    self.assertEqual((receipt['state'], receipt['commit']), ('rolled-back', self.base))
    self.assertEqual(sync_attempts, 3)
    self.assertEqual(self.events.count('restart'), 2)
    self.assertEqual(self.refs(), refs)

  def test_reappearing_published_record_reconciles_without_restarting_or_pushing(self):
    self.train()
    self.simulate()
    with patch.object(target, 'atomic_json', wraps=target.atomic_json) as writes:
      release.execute(self.args)
    pending = next(c.args[1] for c in writes.call_args_list if c.args[0] == self.pending)
    installed = target.read_json(self.manifest)
    active = target.read_json(self.active)
    refs = self.refs()
    events = self.events.copy()
    target.atomic_json(self.pending, pending)
    self.args.dry_run = True
    self.assertEqual(release.execute(self.args)['state'], 'reconciliation-plan')
    self.assertEqual(target.read_json(self.pending), pending)
    self.args.dry_run = False
    tag = 'refs/tags/' + self.args.tag
    self.git('push', '-q', 'origin', ':' + tag)
    with self.assertRaisesRegex(release.Refused, 'disagrees with remote main or tag'):
      self.rollback()
    self.assertEqual(target.read_json(self.pending), pending)
    self.git('push', '-q', 'origin', self.args.commit + ':' + tag)
    script = self.site / 'lyra_server/static/app.js'
    live_bytes = script.read_bytes()
    script.write_bytes(b'drift')
    with self.assertRaisesRegex(target.Failure, 'installed package differs'):
      release.execute(self.args)
    script.write_bytes(live_bytes)
    self.fault = 'parity'
    with self.assertRaisesRegex(target.Failure, 'HTTP static parity'):
      release.execute(self.args)
    self.assertEqual(target.read_json(self.pending), pending)
    for action in (lambda: release.execute(self.args), self.rollback):
      target.atomic_json(self.pending, pending)
      with patch.object(release, 'run_git', wraps=release.run_git) as git:
        self.assertEqual(action()['state'], 'reconciled')
      self.assertFalse(any(c.args[0] == 'push' and '--dry-run' not in c.args for c in git.call_args_list))
      self.assertFalse(self.pending.exists())
      self.assertEqual(target.read_json(self.manifest), installed)
      self.assertEqual(target.read_json(self.active), active)
      self.assertEqual(script.read_bytes(), live_bytes)
      self.assertEqual(self.events, events)
      self.assertEqual(self.refs(), refs)

    self.next_train()
    target.atomic_json(self.pending, pending)
    argv = [
      '--config',
      str(self.config_path),
      '--ref',
      self.args.ref,
      '--commit',
      self.args.commit,
      '--tree',
      self.args.tree,
      '--tag',
      self.args.tag,
      '--json',
    ]
    earlier = f"{pending['tag']} ({installed['commit']})"
    requested = f'{self.args.ref} ({self.args.commit}, {self.args.tag})'
    for flags, expected in (
      (
        ['--dry-run'],
        f'dry run verified pending {earlier}; reconcile it before rerunning the dry run for {requested}',
      ),
      ([], f'reconciled {earlier}; {requested} was not deployed; rerun the same command'),
    ):
      with (
        patch('sys.stderr', new_callable=io.StringIO) as err,
        patch('sys.stdout', new_callable=io.StringIO) as out,
      ):
        self.assertNotEqual(release.main(argv + flags), 0)
      self.assertEqual(err.getvalue().splitlines(), [expected])
      self.assertEqual(out.getvalue(), '')
      self.assertEqual(target.read_json(self.pending), pending if flags else None)
      self.assertEqual(self.events, events)
      self.assertEqual(self.refs(), refs)
    with patch('sys.stdout', new_callable=io.StringIO) as out:
      self.assertEqual(release.main(argv), 0)
    self.assertEqual(json.loads(out.getvalue())['commit'], self.args.commit)

  def test_restored_public_failure_keeps_rollback_pending(self):
    self.train()
    self.simulate()
    before = self.refs()
    fetched = self.fake_get

    def stale(address):
      return b'public cache' if address == self.cfg['base_url'] + '/static/app.js?v=2' else fetched(address)

    with (
      patch.object(self, 'fake_get', side_effect=stale),
      self.assertRaisesRegex(target.Failure, 'rollback incomplete'),
    ):
      release.execute(self.args)
    self.assertEqual(target.read_json(self.pending)['operation'], 'rollback')
    self.assertFalse(self.manifest.exists())
    self.assertEqual(self.refs(), before)
    receipt = self.rollback()
    self.assertEqual(receipt['commit'], self.base)
    self.assertIn('Live and remote main agree at ' + self.base, receipt['notice'])
    self.assertNotIn('revert', receipt['notice'])
    self.assertFalse(self.pending.exists())
    self.assertEqual(self.refs(), before)

  def test_published_pin_after_rollback_requires_revert_train(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    refs = self.refs()
    receipt = self.rollback()
    self.assertEqual(receipt['commit'], self.base)
    self.assertIn(f'Remote main {self.args.commit} is ahead of live {self.base}', receipt['notice'])
    self.assertIn('reviewed revert train', receipt['notice'])
    self.assertNotIn('revert', release.compare_live_to_main(self.args.commit, self.base))
    events = self.events.copy()
    with self.assertRaisesRegex(
      target.Failure, f'{self.base} differs from remote main {self.args.commit}.*revert train'
    ):
      release.execute(self.args)
    self.assertEqual(self.events, events)
    self.assertEqual(self.refs(), refs)

  def test_empty_diff_checks_installed_bytes_before_reporting_empty(self):
    self.train()
    self.simulate()
    release.execute(self.args)
    refs = self.refs()
    self.args.tag = 'live-20261203-2'
    (self.site / 'lyra_server/static/app.js').write_text('drift')
    for dry in (True, False):
      self.args.dry_run = dry
      with self.assertRaisesRegex(target.Failure, 'installed package differs'):
        release.execute(self.args)
    self.assertEqual(self.refs(), refs)
    self.assertEqual(self.events.count('restart'), 1)

  def test_rollback_reapplies_current_validated_overlay(self):
    images = self.data / 'avatars'
    (images / 'first.png').write_bytes(b'\x89PNG\r\n\x1a\nfirst')
    with self.config_path.open('a') as f:
      f.write('\n[target.overlays]\n"static/avatars" = ' + json.dumps(str(images)) + '\n')
    installed = self.site / 'lyra_server/static/avatars'
    shutil.copytree(images, installed)
    self.train()
    self.simulate()
    release.execute(self.args)
    snapshot = self.active.parent / target.read_json(self.active)['snapshot']
    self.assertFalse((snapshot / 'lyra_server/static/avatars').exists())
    (images / 'second.png').write_bytes(b'\x89PNG\r\n\x1a\nsecond')
    self.next_train()
    self.fault = 'restart'
    with self.assertRaisesRegex(target.Failure, 'previous package restored and verified'):
      release.execute(self.args)
    self.assertEqual(target.package_hashes(installed), target.package_hashes(images))
    (images / 'first.png').unlink()
    self.assertEqual(self.rollback()['commit'], self.base)
    self.assertEqual(target.package_hashes(installed), target.package_hashes(images))
    self.assertFalse(self.pending.exists())

  def widget_fixture(self):
    raw = b'<p>release fixture</p>'
    data = gzip.compress(raw, mtime=0)
    sha = hashlib.sha256(raw).hexdigest()
    name = f'widgets/{sha[:2]}/{sha}.html.gz'
    with closing(sqlite3.connect(self.db)) as db:
      db.execute('CREATE TABLE widget_bundles(sha256 TEXT PRIMARY KEY, storage_path TEXT, raw_bytes INT, gz_bytes INT)')
      db.execute('INSERT INTO widget_bundles VALUES(?,?,?,?)', (sha, name, len(raw), len(data)))
      db.commit()
    return name, data

  def test_widget_archive_release_probe(self):
    name, data = self.widget_fixture()
    sidecar = Path(str(self.db) + '.widgets.zip')
    host = target.Host(self.cfg)

    def check():
      return host.probe('check', self.db, 20, self.data / 'avatars')

    with closing(sqlite3.connect(self.db)) as db:
      db.executescript(
        'CREATE TABLE backup_image_bytes(id INTEGER PRIMARY KEY,content BLOB);'
        'CREATE TABLE backup_avatar_bytes(name TEXT PRIMARY KEY,content BLOB);'
      )
      # The live and migration probes check the DB alone. A backup must also include the exact archive.
      self.assertTrue(host.probe('check', self.db, 20)['integrity'])
      with self.assertRaisesRegex(target.Failure, 'missing widget archive'):
        check()
      other = gzip.compress(b'<p>release fixturz</p>', mtime=0)
      for entries in ([], [('../' + name, data)], [(name, data), ('extra', data)],
                      [(name, data[:-1])], [(name, other)], [(name, b'x' * len(data))]):
        with zipfile.ZipFile(sidecar, 'w') as archive:
          for entry in entries:
            archive.writestr(*entry)
        with self.assertRaises(target.Failure):
          check()
      with zipfile.ZipFile(sidecar, 'w') as archive:
        archive.writestr(name, data)
      self.assertEqual(check()['widget_archive'], str(sidecar))
      self.assertEqual(host.probe('newest', self.data)['widget_archive'], str(sidecar))
      for field, value in (('raw_bytes', 262145), ('gz_bytes', 131073), ('storage_path', '../other')):
        db.execute(f'UPDATE widget_bundles SET {field}=?', (value,))
        db.commit()
        with self.assertRaises(target.Failure):
          check()
        db.execute('UPDATE widget_bundles SET raw_bytes=?, gz_bytes=?, storage_path=?',
                   (len(gzip.decompress(data)), len(data), name))
        db.commit()

  def test_widget_archive_after_one_of_two_shared_cards_swaps(self):
    old, data = self.widget_fixture()
    raw = b'<p>release fixture v2</p>'
    packed = gzip.compress(raw, mtime=0)
    sha = hashlib.sha256(raw).hexdigest()
    new = f'widgets/{sha[:2]}/{sha}.html.gz'
    with closing(sqlite3.connect(self.db)) as db:
      db.executescript(
        'CREATE TABLE backup_image_bytes(id INTEGER PRIMARY KEY,content BLOB);'
        'CREATE TABLE backup_avatar_bytes(name TEXT PRIMARY KEY,content BLOB);'
        'CREATE TABLE widget_states(message_id INTEGER PRIMARY KEY,bundle_sha256 TEXT REFERENCES widget_bundles);'
        'INSERT INTO widget_states SELECT 1,sha256 FROM widget_bundles;'
        'INSERT INTO widget_states SELECT 2,sha256 FROM widget_bundles;'
      )
      db.execute('INSERT INTO widget_bundles VALUES(?,?,?,?)', (sha, new, len(raw), len(packed)))
      db.execute('UPDATE widget_states SET bundle_sha256=? WHERE message_id=2', (sha,))
      db.commit()
    host = target.Host(self.cfg)
    sidecar = Path(str(self.db) + '.widgets.zip')
    for omitted in (old, new, None):
      with zipfile.ZipFile(sidecar, 'w') as archive:
        for name, content in ((old, data), (new, packed)):
          if name != omitted:
            archive.writestr(name, content)
      if omitted:
        with self.assertRaisesRegex(target.Failure, 'widget archive members mismatch'):
          host.probe('check', self.db, 20, self.data / 'avatars')
      else:
        result = host.probe('check', self.db, 20, self.data / 'avatars')
        self.assertEqual(result['widget_archive'], str(sidecar))

  def test_widget_archive_permissions_receipt_and_recovery(self):
    self.widget_zip = self.widget_fixture()
    self.train()
    self.simulate()
    receipt = release.execute(self.args)
    sidecar = receipt['backup'] + '.widgets.zip'
    self.assertEqual(receipt['widget_archive'], sidecar)
    for file in (receipt['backup'], sidecar):
      self.assertTrue(Path(file).is_file())
      if os.name == 'posix':
        self.assertEqual(Path(file).stat().st_mode & 0o777, 0o640)
    manifest = target.read_json(self.manifest)
    self.assertEqual(manifest['widget_archive'], sidecar)
    self.assertEqual(release.execute(self.args)['widget_archive'], sidecar)
    host = target.Host(self.cfg)
    self.assertIn(sidecar, host.recovery_message('error', self.root, manifest, manifest))
    manifest.pop('widget_archive')
    self.assertIn(sidecar, host.recovery_message('error', self.root, manifest, manifest))
    self.assertEqual(host.rollback(True)['widget_archive'], sidecar)

  def test_backup_checks_exact_avatars_and_attachments(self):
    avatar = self.data / 'avatars' / 'one.png'
    avatar.write_bytes(b'image')
    with closing(sqlite3.connect(self.db)) as db:
      db.executescript(
        'CREATE TABLE backup_image_bytes(id INTEGER PRIMARY KEY, content BLOB);'
        'CREATE TABLE backup_avatar_bytes(name TEXT PRIMARY KEY,content BLOB);'
      )
      db.commit()
      host = target.Host(self.cfg)

      def check():
        return host.probe('check', self.db, 20, avatar.parent)

      self.assertEqual(check(), dict(schema=20, integrity=True, foreign_keys=True, attachments=0, avatars=0))
      db.execute('INSERT INTO principals VALUES (?)', (json.dumps({'image': '/api/v1/avatars/one.png'}),))
      db.commit()
      with self.assertRaisesRegex(target.Failure, 'missing referenced'):
        check()
      for data in (b'im', b'other'):
        db.execute('INSERT OR REPLACE INTO backup_avatar_bytes VALUES (?,?)', ('one.png', data))
        db.commit()
        with self.assertRaisesRegex(target.Failure, 'avatar backup'):
          check()
      db.execute('UPDATE backup_avatar_bytes SET content=?', (avatar.read_bytes(),))
      db.execute("INSERT INTO backup_avatar_bytes VALUES ('extra.png',?)", (b'extra',))
      db.commit()
      with self.assertRaisesRegex(target.Failure, 'avatar backup'):
        check()
      db.execute("DELETE FROM backup_avatar_bytes WHERE name='extra.png'")
      db.execute('INSERT INTO attachments VALUES (1,3,?)', (hashlib.sha256(b'abc').hexdigest(),))
      db.commit()
      with self.assertRaisesRegex(target.Failure, 'truncated attachment'):
        check()
      db.execute('INSERT INTO backup_image_bytes VALUES (1,?)', (b'bad',))
      db.commit()
      with self.assertRaisesRegex(target.Failure, 'checksum'):
        check()
      db.execute('UPDATE backup_image_bytes SET content=?', (b'abc',))
      db.commit()
      check()

  def test_real_worker_lock_and_ssh_argv(self):
    cfg = {'target_mode': 'local', 'target': self.cfg}
    worker = release.Worker(cfg)
    try:
      with self.assertRaisesRegex(release.Refused, 'locked by worker PID'):
        release.Worker(cfg)
    finally:
      worker.close()
    release.Worker(cfg).close()
    cfg.update(target_mode='ssh', ssh_target='192.0.2.10')
    cfg['target']['target_python'] = "/example/build one's own/python"
    args = release.transport(cfg)
    sep = args.index('--')
    self.assertEqual(shlex.split(args[-1]), [cfg['target']['target_python'], '-I', '-u', '-c', release.BOOT])
    self.assertIn('-C', args[:sep])
    for opt in ('BatchMode=yes', 'ServerAliveInterval=10', 'ServerAliveCountMax=3'):
      self.assertIn(opt, args[:sep])
    self.assertEqual(args[sep + 1], cfg['ssh_target'])
    for field in ('service_prefix', 'install_prefix', 'privilege_prefix'):
      for value in (['sudo', '-u', 'example'], 'sudo -n'):
        with self.subTest(field=field, value=value), self.assertRaises(target.Failure):
          target.Host(dict(self.cfg, target_python=sys.executable, **{field: value}))

  def test_dry_run_names_each_unwritable_release_path(self):
    blocker = self.hostdir / 'regular-file'
    blocker.write_text('fixture')
    for name in ('lock_path', 'manifest_path', 'releases_dir', 'previous_dir'):
      with self.subTest(name=name), self.assertRaisesRegex(target.Failure, name):
        target.Host(dict(self.cfg, **{name: str(blocker / 'unwritable')}))

  def test_public_ca_is_loaded_on_controller_and_local_ca_on_worker(self):
    self.train()
    self.simulate()
    cfg = {
      'target_mode': 'ssh',
      'target': dict(self.cfg, ca_bundle='target-only-ca'),
      'ca_bundle': 'controller-only-ca',
    }
    self.args.dry_run = True
    context = target.ssl.create_default_context()
    with patch.object(target.ssl, 'create_default_context', return_value=context) as create:
      release.release_from_main(self.args, cfg, self.base)
    self.assertEqual([c.kwargs['cafile'] for c in create.call_args_list], ['controller-only-ca', 'target-only-ca'])
    del cfg['ca_bundle']
    with patch.object(target.ssl, 'create_default_context', return_value=context) as create:
      release.release_from_main(self.args, cfg, self.base)
    self.assertEqual([c.kwargs['cafile'] for c in create.call_args_list], [None, 'target-only-ca'])

  def test_overlay_collision_image_only_and_transfer_integrity(self):
    d = self.hostdir / 'images'
    d.mkdir()
    files = {'static/avatars/tracked.png': '0' * 64}
    with self.assertRaisesRegex(target.Failure, 'collides'):
      target.validate_overlays({'static/avatars': str(d)}, files)
    for name in ('code.js', 'style.css', 'index.html', 'fake.jpg'):
      (d / name).write_bytes(b'not an image')
      with self.assertRaisesRegex(target.Failure, 'image'):
        target.verify_images(d)
      (d / name).unlink()
    (d / 'one.png').write_bytes(b'\x89PNG\r\n\x1a\nimage')
    target.validate_overlays({'static/avatars': str(d)}, {})
    with self.assertRaisesRegex(target.Failure, 'archive hash mismatch'):
      target.unpack(b'data', '0' * 64, d)

  def advance_main(self, files, message='main advance'):
    for path, body in files.items():
      p = self.repo / path
      if body is None:
        p.unlink()
      else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    self.git('add', '-A')
    self.git('commit', '-qm', message)
    self.git('push', '-q', 'origin', 'main')
    return self.git('rev-parse', 'HEAD')

  def test_tier0_allows_non_server_commits_between_live_and_candidate(self):
    # Task #158: docs/, connectors/, scripts/, README.md, .gitignore landing on main between
    # live server manifest and a static-only candidate train must still allow --tier0-static.
    self.train({'server/lyra_server/static/app.js': 'v1'})
    self.simulate()
    first = release.execute(self.args)
    self.assertEqual(first['commit'], self.args.commit)
    live_commit = self.args.commit
    self.git('merge', '-q', '--ff-only', live_commit)

    # Land non-server commits on main while live server stays at live_commit.
    self.advance_main(
      {
        'docs/PHILOSOPHY.md': '# Philosophy\n',
        'connectors/legatus/scripts/legatus.py': '# connector\n',
        'scripts/check.py': '# script\n',
        'README.md': '# Lyra\n',
        '.gitignore': '*.pyc\n',
      },
      message='non-server docs and connector updates',
    )
    self.args.ref = 'train/tier0-after-docs'
    self.args.tag = 'live-20261205-2'
    self.args.tier0_static = True
    self.train({'server/lyra_server/static/app.js': 'v2', 'server/tests/test_ui.py': 'pass\n'})

    # Dry run validates against live_commit without mutating target or refs.
    before_events = self.events.copy()
    before_refs = self.refs()
    self.args.dry_run = True
    plan = release.execute(self.args)
    self.assertEqual(plan['state'], 'install')
    self.assertEqual((self.events, self.refs()), (before_events, before_refs))

    # Real --tier0-static deploy skips DB backup and aligns live manifest atomically with main.
    self.args.dry_run = False
    receipt = release.execute(self.args)
    self.assertTrue(receipt['tier0_skip'])
    self.assertEqual(self.events.count('backup'), 1)  # only the initial full deploy backed up
    self.assertEqual(receipt['commit'], self.args.commit)
    self.assertEqual(target.read_json(self.manifest)['commit'], self.args.commit)
    self.assertEqual(target.read_json(self.manifest)['tree'], self.args.tree)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'v2')
    self.assertEqual(self.refs().count(self.args.commit), 2)

    # Rollback still cleanly restores live_commit (v1).
    rolled = self.rollback()
    self.assertEqual(rolled['commit'], live_commit)
    self.assertEqual((self.site / 'lyra_server/static/app.js').read_text(), 'v1')

  def test_tier0_refuses_runtime_or_packaging_changes_between_live_and_main(self):
    # Task #158: fail-closed when an intermediate commit between live manifest and main
    # touched server runtime Python, schema.sql, server/pyproject.toml, or deploy/.
    self.train({'server/lyra_server/static/app.js': 'v1'})
    self.simulate()
    release.execute(self.args)
    live_commit = self.args.commit
    self.git('merge', '-q', '--ff-only', live_commit)

    for idx, bad_path in enumerate(
      (
        'server/lyra_server/web.py',
        'server/pyproject.toml',
        'server/lyra_server/schema.sql',
        'deploy/extra.py',
      ),
      start=2,
    ):
      with self.subTest(bad_path=bad_path):
        self.git('reset', '--hard', '-q', live_commit)
        self.git('push', '-fq', 'origin', 'HEAD:refs/heads/main')
        self.advance_main({bad_path: f'# change {idx}\n'}, message=f'intermediate {bad_path}')
        self.args.ref = f'train/static-after-bad-{idx}'
        self.args.tag = f'live-20261205-{idx}'
        self.args.tier0_static = True
        self.train({'server/lyra_server/static/app.js': f'v{idx}'})
        before_events = self.events.copy()
        before_refs = self.refs()
        with self.assertRaisesRegex(release.Refused, 'between live and candidate'):
          release.execute(self.args)
        self.assertEqual(self.events, before_events)
        self.assertEqual(self.refs(), before_refs)

  def test_public_checks_keepalive_reuse_hash_mismatch_and_etag_304(self):
    # Task #158: verify real HTTP/1.1 keep-alive connection pooling, hash mismatch detection,
    # stale keep-alive retry, redirect refusal, and conditional 304 ETag verification.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    files = {f'asset_{i:02d}.js': f'console.log({i});\n'.encode() for i in range(24)}
    files['app.css'] = b'body { color: #222; }\n'
    index_body = (
      b'<link rel="stylesheet" href="/static/app.css?v=1">'
      b'<script src="/static/asset_00.js?v=1"></script>'
    )
    files['index.html'] = index_body
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    etags = {name: f'"{hashlib.md5(data).hexdigest()}"' for name, data in files.items()}

    state = {'requests': 0, 'not_modified': 0, 'corrupt': None, 'break_304': False, 'redirect': False}
    state_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
      protocol_version = 'HTTP/1.1'

      def log_message(self, *_args):
        pass

      def do_GET(self):
        with state_lock:
          state['requests'] += 1
          corrupt = state['corrupt']
          break_304 = state['break_304']
          redirect = state['redirect']
        path = urlsplit(self.path).path
        if redirect:
          self.send_response(302)
          self.send_header('Location', '/other')
          self.send_header('Content-Length', '0')
          self.end_headers()
          return
        if path == '/healthz':
          body = b'{"ok":true}'
          self.send_response(200)
          self.send_header('Content-Type', 'application/json')
          self.send_header('Content-Length', str(len(body)))
          self.end_headers()
          self.wfile.write(body)
          return
        name = 'index.html' if path == '/' else path.removeprefix('/static/')
        if name not in files:
          self.send_response(404)
          self.send_header('Content-Length', '0')
          self.end_headers()
          return
        if not break_304 and self.headers.get('If-None-Match') == etags[name]:
          with state_lock:
            state['not_modified'] += 1
          self.send_response(304)
          self.send_header('ETag', etags[name])
          self.send_header('Content-Length', '0')
          self.end_headers()
          return
        body = b'tampered' if name == corrupt else files[name]
        self.send_response(200)
        self.send_header('ETag', etags[name])
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    class CountingServer(ThreadingHTTPServer):
      daemon_threads = True

      def __init__(self, addr, handler_cls):
        self.accepted_connections = 0
        super().__init__(addr, handler_cls)

      def get_request(self):
        conn, addr = super().get_request()
        self.accepted_connections += 1
        return conn, addr

    httpd = CountingServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(httpd.server_close)
    self.addCleanup(httpd.shutdown)
    base = f'http://127.0.0.1:{httpd.server_address[1]}'

    with release.PublicChecks(base, 5, None) as checker:
      count = checker.verify(hashes)
      self.assertEqual(count, len(files))
      # 26 static files + 2 versioned refs + /healthz + / + 304 probe = 31 requests over <= 8 TCP connections.
      self.assertGreaterEqual(state['requests'], len(files) + 3)
      self.assertLessEqual(httpd.accepted_connections, 8)
      self.assertGreaterEqual(state['not_modified'], 1)

      # Pooled keep-alive sockets closed mid-idle (e.g. across restart) recover via a fresh retry.
      for conn in list(checker._connections):
        if conn.sock is not None:
          conn.sock.close()
      self.assertEqual(checker.verify(hashes), len(files))

      # Hash mismatch must fail closed.
      state['corrupt'] = 'asset_12.js'
      with self.assertRaisesRegex(target.Failure, 'HTTP static parity failed'):
        checker.verify(hashes)
      state['corrupt'] = None

      # Broken conditional 304 ETag check must fail closed.
      state['break_304'] = True
      with self.assertRaisesRegex(target.Failure, 'HTTP 304 ETag check failed'):
        checker.verify(hashes)
      state['break_304'] = False

      # Redirects must never be followed.
      state['redirect'] = True
      with self.assertRaisesRegex(target.Failure, 'HTTP check did not return 200'):
        checker.get(base + '/static/app.css')

  def test_timeline_task_hook_deploy_tier0_dry_run_rollback_and_resilience(self):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    self.train()
    self.simulate()
    recorded = []
    stub_state = {'fail': False}

    class TimelineHandler(BaseHTTPRequestHandler):
      def log_message(self, *_args):
        pass

      def do_POST(self):
        length = int(self.headers.get('Content-Length') or '0')
        body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
        recorded.append({
          'path': self.path,
          'auth': self.headers.get('Authorization'),
          'body': body,
        })
        if stub_state['fail']:
          raw = json.dumps({'error': 'server_boom'}).encode('utf-8')
          self.send_response(500)
        else:
          raw = json.dumps({'entry': {'id': len(recorded) + 400}, 'idempotent': False}).encode('utf-8')
          self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    srv = ThreadingHTTPServer(('127.0.0.1', 0), TimelineHandler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    self.addCleanup(srv.server_close)
    self.addCleanup(srv.shutdown)
    api_url = f'http://127.0.0.1:{srv.server_address[1]}'

    # Configure [timeline] in external config and supply secret token via env
    self.config_path.write_text(
      'target_mode="local"\n'
      '[timeline]\n'
      f'api_url = {json.dumps(api_url)}\n'
      'visibility = "shared"\n'
      '[target]\n' + ''.join(f'{k} = {json.dumps(v)}\n' for k, v in self.cfg.items())
    )

    # Invalid --task values are refused cleanly
    for bad_task in ([0], [-5], ['abc']):
      bad_args = SimpleNamespace(**{**vars(self.args), 'task': bad_task})
      with self.assertRaisesRegex(release.Refused, '--task must be a positive integer'):
        release.validate_args(bad_args)

    # 1. Dry-run with --task returns timeline_plan and makes zero HTTP POST calls
    self.args.task = [183]
    self.args.dry_run = True
    with patch.dict(os.environ, {'LYRA_RELEASE_TOKEN': 'secret-release-tok'}, clear=False):
      dry = release.execute(self.args)
    self.assertEqual(recorded, [])
    self.assertEqual(len(dry['timeline_plan']), 1)
    self.assertEqual(dry['timeline_plan'][0]['task_id'], 183)
    self.assertEqual(dry['timeline_plan'][0]['stage'], 'release')
    self.assertEqual(dry['timeline_plan'][0]['verdict'], 'shipped')
    self.assertEqual(dry['timeline_plan'][0]['idempotency_key'], f'release:{self.args.tag}')

    # 2. Live full deploy with --task posts release event and records status
    self.args.dry_run = False
    with patch.dict(os.environ, {'LYRA_RELEASE_TOKEN': 'secret-release-tok'}, clear=False):
      receipt = release.execute(self.args)
    self.assertEqual(receipt['state'], 'verified')
    self.assertEqual(receipt['timeline_events'], [{
      'task_id': 183, 'status': 'recorded', 'entry_id': 401, 'idempotent': False,
    }])
    self.assertEqual(recorded[-1]['path'], '/api/v1/tasks/183/history')
    self.assertEqual(recorded[-1]['auth'], 'Bearer secret-release-tok')
    self.assertEqual(recorded[-1]['body']['stage'], 'release')
    self.assertEqual(recorded[-1]['body']['verdict'], 'shipped')
    self.assertEqual(recorded[-1]['body']['artifact_refs'], {'tag': self.args.tag, 'commit': self.args.commit})
    self.assertEqual(recorded[-1]['body']['idempotency_key'], f'release:{self.args.tag}')

    # 3. Tier 0 static deploy with --task includes Tier 0 static summary
    self.next_train()
    self.args.tier0_static = True
    with patch.dict(os.environ, {'LYRA_RELEASE_TOKEN': 'secret-release-tok'}, clear=False):
      t0_receipt = release.execute(self.args)
    self.assertTrue(t0_receipt['tier0_skip'])
    self.assertIn('Tier 0 static', recorded[-1]['body']['summary'])
    self.assertEqual(recorded[-1]['body']['idempotency_key'], f'release:{self.args.tag}')

    # 4. Missing credentials skips cleanly without failing deploy
    skip_meta = release.post_timeline_events({'target': {'base_url': api_url}}, None, [183],
                                             {'summary': 'x', 'idempotency_key': 'release:test'}, dry_run=False)
    self.assertEqual(skip_meta, {'timeline_events': [{
      'task_id': 183, 'status': 'skipped', 'reason': 'no_credentials', 'idempotency_key': 'release:test',
    }]})

    # 5. Live HTTP 500 from timeline endpoint is non-fatal and never exposes token
    stub_state['fail'] = True
    self.next_train()
    self.args.tier0_static = False
    self.args.tag = 'live-20261203-3'
    self.train({'server/lyra_server/static/app.js': 'third'})
    with patch.dict(os.environ, {'LYRA_RELEASE_TOKEN': 'secret-release-tok'}, clear=False):
      dep3 = release.execute(self.args)
    self.assertEqual(dep3['state'], 'verified')
    self.assertEqual(dep3['timeline_events'], [{
      'task_id': 183, 'status': 'error', 'http_status': 500, 'error': 'server_boom',
    }])
    self.assertNotIn('secret-release-tok', json.dumps(dep3))

    # 6. Live rollback with --task records rolled_back with deterministic idempotency_key
    stub_state['fail'] = False
    with patch.dict(os.environ, {'LYRA_RELEASE_TOKEN': 'secret-release-tok'}, clear=False):
      rb = self.rollback()
    self.assertEqual(rb['state'], 'rolled-back')
    self.assertEqual(rb['timeline_events'][0]['status'], 'recorded')
    self.assertEqual(recorded[-1]['body']['stage'], 'release')
    self.assertEqual(recorded[-1]['body']['verdict'], 'rolled_back')
    self.assertTrue(recorded[-1]['body']['idempotency_key'].startswith('rollback:'))

  def test_compressed_worker_bootstrap_round_trip_and_size(self):
    raw = Path(target.__file__).read_bytes()
    encoded = release.encode_worker(raw)
    self.assertNotIn(b'\n', encoded)
    self.assertNotIn(b'\r', encoded)
    self.assertEqual(zlib.decompress(base64.b64decode(encoded, validate=True)), raw)
    self.assertLess(len(encoded), len(raw.hex()) // 3)
    worker = release.Worker({'target_mode': 'local', 'target': self.cfg})
    try:
      self.assertIsNone(worker.call('pending_deploy'))
    finally:
      worker.close()

  def test_compressed_archive_round_trip_exclusions_and_fail_closed_unpack(self):
    self.train({
      'server/pyproject.toml': '[project]\nname = "lyra-server"\nversion = "1.0.0"\n',
      'server/lyra_server/static/app.js': 'compressed-static-' + ('x' * 4096),
      'server/tests/ignored_test.py': 'ignored-' + ('y' * 4096),
      'server/tools/ignored_tool.py': 'ignored-' + ('z' * 4096),
    })
    archive = release.build_archive(self.args.commit)
    raw_tar = release.run_git('archive', '--format=tar', self.args.commit, 'server')
    self.assertTrue(archive.startswith(b'\x1f\x8b'))
    self.assertLess(len(archive), len(raw_tar))
    dest = self.root / 'unpacked'
    dest.mkdir()
    target.unpack(archive, hashlib.sha256(archive).hexdigest(), dest)
    self.assertEqual(
      target.package_hashes(dest / 'server/lyra_server'),
      release.tree_files(self.args.commit),
    )
    self.assertTrue((dest / 'server/pyproject.toml').is_file())
    self.assertFalse((dest / 'server/tests').exists())
    self.assertFalse((dest / 'server/tools').exists())

    # Reject digest mismatch, uncompressed raw tar, truncated gzip, and corrupted gzip trailer.
    with self.assertRaisesRegex(target.Failure, 'transferred archive hash mismatch'):
      target.unpack(archive, '0' * 64, self.root / 'bad-digest')
    with self.assertRaisesRegex(target.Failure, 'invalid release archive'):
      target.unpack(raw_tar, hashlib.sha256(raw_tar).hexdigest(), self.root / 'raw-tar')
    truncated = archive[:-10]
    with self.assertRaisesRegex(target.Failure, 'invalid release archive'):
      target.unpack(truncated, hashlib.sha256(truncated).hexdigest(), self.root / 'truncated')
    bad_trailer = archive[:-4] + bytes([archive[-4] ^ 0xFF]) + archive[-3:]
    with self.assertRaisesRegex(target.Failure, 'invalid release archive'):
      target.unpack(bad_trailer, hashlib.sha256(bad_trailer).hexdigest(), self.root / 'bad-trailer')

    # Reject paths outside server/ and symlink members even with a matching SHA-256.
    def make_tgz(add_member):
      buf = io.BytesIO()
      with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        add_member(tf)
      return buf.getvalue()

    def add_outside(tf):
      info = tarfile.TarInfo('other/file.txt')
      payload = b'bad'
      info.size = len(payload)
      tf.addfile(info, io.BytesIO(payload))

    def add_symlink(tf):
      info = tarfile.TarInfo('server/lyra_server/link')
      info.type = tarfile.SYMTYPE
      info.linkname = '/etc/passwd'
      tf.addfile(info)

    for label, builder in (('outside', add_outside), ('symlink', add_symlink)):
      bad_tgz = make_tgz(builder)
      with self.subTest(member=label), self.assertRaisesRegex(target.Failure, 'unsafe release archive member'):
        target.unpack(bad_tgz, hashlib.sha256(bad_tgz).hexdigest(), self.root / f'bad-{label}')

    # Reject archives exceeding MAX_UNPACK_BYTES.
    with patch.object(target, 'MAX_UNPACK_BYTES', 512):
      with self.assertRaisesRegex(target.Failure, 'release archive exceeds size limit'):
        target.unpack(archive, hashlib.sha256(archive).hexdigest(), self.root / 'too-large')

  def test_public_checks_retries_transient_tls_and_network_errors_fail_closed(self):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    files = {
      'app.css': b'body { color: #111; }\n',
      'app.js': b'console.log("ok");\n',
      'index.html': b'<link rel="stylesheet" href="/static/app.css"><script src="/static/app.js"></script>',
    }
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    etags = {name: f'"{hashlib.md5(data).hexdigest()}"' for name, data in files.items()}
    server_mode = {'tamper': None, 'status500': None}

    class Handler(BaseHTTPRequestHandler):
      protocol_version = 'HTTP/1.1'

      def log_message(self, *_args):
        pass

      def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/healthz':
          body = b'{"ok":true}'
          self.send_response(200)
          self.send_header('Content-Type', 'application/json')
          self.send_header('Content-Length', str(len(body)))
          self.end_headers()
          self.wfile.write(body)
          return
        name = 'index.html' if path == '/' else path.removeprefix('/static/')
        if name not in files:
          self.send_response(404)
          self.send_header('Content-Length', '0')
          self.end_headers()
          return
        if name == server_mode['status500']:
          self.send_response(500)
          self.send_header('Content-Length', '0')
          self.end_headers()
          return
        if self.headers.get('If-None-Match') == etags[name]:
          self.send_response(304)
          self.send_header('ETag', etags[name])
          self.send_header('Content-Length', '0')
          self.end_headers()
          return
        body = b'tampered' if name == server_mode['tamper'] else files[name]
        self.send_response(200)
        self.send_header('ETag', etags[name])
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    import threading
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    self.addCleanup(httpd.server_close)
    self.addCleanup(httpd.shutdown)
    base = f'http://127.0.0.1:{httpd.server_address[1]}'

    orig_request = target.Endpoint.request
    with release.PublicChecks(base, 5, None) as checker:
      plans = {}
      calls = {}
      req_lock = threading.Lock()

      def scripted_request(client, address, headers=None):
        key = (urlsplit(address).path, bool(headers and 'If-None-Match' in headers))
        with req_lock:
          calls[key] = calls.get(key, 0) + 1
          queue = plans.get(key)
          outcome = queue.pop(0) if queue else None
        if outcome is not None:
          raise outcome
        return orig_request(client, address, headers=headers)

      with (
        patch.object(release.PublicChecks, 'request', scripted_request),
        patch.object(release.time, 'sleep') as sleep_mock,
      ):
        # Transient TLS/timeout errors recover up to attempt 3 across index, static asset, and 304 probe.
        plans[('/', False)] = [ssl.SSLError('handshake timed out'), TimeoutError('socket timed out')]
        plans[('/static/app.js', False)] = [
          release.http.client.RemoteDisconnected('closed'),
          ConnectionResetError('reset by peer'),
        ]
        plans[('/static/app.css', True)] = [ssl.SSLError('unexpected eof'), TimeoutError('timed out')]
        self.assertEqual(checker.verify(hashes), len(files))
        self.assertEqual(calls[('/', False)], 3)
        self.assertEqual(calls[('/static/app.js', False)], 3)
        self.assertEqual(calls[('/static/app.css', True)], 3)
        self.assertEqual(sleep_mock.call_count, 6)
        self.assertTrue(all(0 < c.args[0] <= 2.0 for c in sleep_mock.call_args_list))

        # Exhausting all 3 attempts raises the final transient error.
        calls.clear()
        sleep_mock.reset_mock()
        plans.clear()
        plans[('/static/app.js', False)] = [
          ssl.SSLError('handshake 1'),
          ssl.SSLError('handshake 2'),
          ssl.SSLError('handshake 3'),
        ]
        with self.assertRaisesRegex(ssl.SSLError, 'handshake 3'):
          checker.verify(hashes)
        self.assertEqual(calls[('/static/app.js', False)], 3)
        self.assertEqual(sleep_mock.call_count, 2)

        # Certificate verification failure never retries.
        calls.clear()
        sleep_mock.reset_mock()
        plans.clear()
        plans[('/static/app.js', False)] = [ssl.SSLCertVerificationError('cert mismatch')]
        with self.assertRaises(ssl.SSLCertVerificationError):
          checker.verify(hashes)
        self.assertEqual(calls[('/static/app.js', False)], 1)
        self.assertEqual(sleep_mock.call_count, 0)

        # Content hash mismatch and non-200 status never retry.
        calls.clear()
        sleep_mock.reset_mock()
        plans.clear()
        server_mode['tamper'] = 'app.js'
        with self.assertRaisesRegex(target.Failure, 'HTTP static parity failed'):
          checker.verify(hashes)
        server_mode['tamper'] = None
        self.assertEqual(calls[('/static/app.js', False)], 1)
        self.assertEqual(sleep_mock.call_count, 0)

        calls.clear()
        sleep_mock.reset_mock()
        server_mode['status500'] = 'app.js'
        with self.assertRaisesRegex(target.Failure, 'HTTP check did not return 200'):
          checker.verify(hashes)
        server_mode['status500'] = None
        self.assertEqual(calls[('/static/app.js', False)], 1)
        self.assertEqual(sleep_mock.call_count, 0)
