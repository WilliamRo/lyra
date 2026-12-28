"""Publish an approved release from the operator's main checkout. Python 3.11+."""

import argparse
import ast
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import re
import shlex
import ssl
import subprocess
import sys
import time
import tomllib
import uuid
import zlib
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from contextlib import chdir, contextmanager
from contextvars import ContextVar
from datetime import date

import release_target as target

SHA = re.compile(r'[0-9a-f]{40}')
TRAIN = re.compile(r'train/[A-Za-z0-9][A-Za-z0-9._/-]*')
TAG = re.compile(r'live-(\d{4})(\d{2})(\d{2})-\d+(?:-\d+)*')
BAD = ('f74a52a', 'b184269')
GIT_TRACE = ContextVar('release_git_trace', default=None)
PACKAGE = 'server/lyra_server/'
ROOT_STATIC_ALIASES = ('apple-touch-icon.png', 'manifest.webmanifest')
TIER0_SAFE_PREFIXES = (
  'server/tests/',
  'docs/',
  'connectors/',
  'scripts/',
  '.github/',
)
TIER0_SAFE_FILES = frozenset({
  'README.md',
  'UI_DESIGN_V2.md',
  'LICENSE',
  '.gitignore',
})
# No Git credentials are sent to the target. This bootstrap reads the trusted worker
# from this checkout; stdin thereafter carries one JSON request per line.
BOOT = (
  "import base64,sys,zlib;"
  "exec(compile(zlib.decompress(base64.b64decode(sys.stdin.buffer.readline().strip(),validate=True)),'<release-worker>','exec'))"
)


def encode_worker(source_bytes):
  return base64.b64encode(zlib.compress(source_bytes, level=9))


def build_archive(tip):
  return run_git('archive', '--format=tar.gz', tip, '--', 'server', ':!server/tests', ':!server/tools')


class Refused(ValueError):
  pass


def run_git(*args, data=None):
  trace = GIT_TRACE.get()
  if trace is not None:
    trace.append(['git', '--no-replace-objects', *args])
  proc = subprocess.run(
    ['git', '--no-replace-objects', *args],
    input=data,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
  )
  if proc.returncode:
    raise Refused(f'git {args[0]} failed (exit {proc.returncode})')
  return proc.stdout


def rev(name):
  return run_git('rev-parse', '--verify', name).decode().strip()


def _task_ids(args):
  raw = getattr(args, 'task', None)
  if raw is None:
    return []
  items = [raw] if type(raw) is int else list(raw)
  out = []
  seen = set()
  for item in items:
    if type(item) is not int or item <= 0:
      raise Refused('--task must be a positive integer')
    if item not in seen:
      seen.add(item)
      out.append(item)
  return out


def validate_args(args):
  _task_ids(args)
  if args.action == 'rollback':
    if args.ref or args.commit or args.tree or args.tag or args.tier0_static:
      raise Refused('rollback takes only --config, --task, --dry-run and --json')
    return
  if not TRAIN.fullmatch(args.ref or ''):
    raise Refused('--ref must name a train/* branch')
  run_git('check-ref-format', 'refs/heads/' + args.ref)
  if not all(SHA.fullmatch(value or '') for value in (args.commit, args.tree)):
    raise Refused('--commit and --tree require full lowercase 40-hex object IDs')
  m = TAG.fullmatch(args.tag or '')
  if not m:
    raise Refused('invalid live release tag')
  date(*(int(x) for x in m.groups()))


def load_config(filename, root):
  if not filename:
    raise Refused('supply --config or LYRA_DEPLOY_CONFIG')
  path = Path(filename).resolve(strict=True)
  if path.is_relative_to(root.resolve(strict=True)):
    raise Refused('deployment configuration belongs outside the checkout')
  with path.open('rb') as f:
    cfg = tomllib.load(f)
  if set(cfg) - {'remote', 'target_mode', 'ssh_target', 'forbidden_commits', 'target', 'ca_bundle', 'timeline'}:
    raise Refused('unknown top-level deployment config key')
  remote = cfg.get('remote', 'origin')
  if not isinstance(remote, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', remote):
    raise Refused('use a configured Git remote name')
  mode = cfg.get('target_mode')
  if mode not in ('local', 'ssh'):
    raise Refused('target_mode must be local or ssh')
  if mode == 'ssh' and not re.fullmatch(r'(?:[\w.-]+@)?[\w][\w.:-]*', cfg.get('ssh_target', '')):
    raise Refused('invalid ssh_target')
  bad = cfg.get('forbidden_commits', [])
  if not isinstance(bad, list) or not all(isinstance(x, str) and re.fullmatch('[0-9a-f]{7,40}', x) for x in bad):
    raise Refused('invalid forbidden_commits')
  if not isinstance(cfg.get('target'), dict):
    raise Refused('missing [target] settings')
  if 'ca_bundle' in cfg:
    ca = Path(cfg['ca_bundle'])
    if not ca.is_absolute() or not ca.is_file():
      raise Refused('controller ca_bundle must be an existing absolute file on the controller')
  if 'timeline' in cfg:
    tl = cfg['timeline']
    if not isinstance(tl, dict) or set(tl) - {'api_url', 'token_file', 'token_env', 'handle', 'state_dir', 'visibility'}:
      raise Refused('invalid [timeline] configuration')
    if 'api_url' in tl:
      target.url(tl['api_url'], False)
    if 'visibility' in tl and tl['visibility'] not in ('shared', 'internal'):
      raise Refused('timeline visibility must be shared or internal')
    if 'token_env' in tl and (not isinstance(tl['token_env'], str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', tl['token_env'])):
      raise Refused('invalid timeline token_env')
    if 'handle' in tl and (not isinstance(tl['handle'], str) or not tl['handle'].strip()):
      raise Refused('invalid timeline handle')
    for path_key in ('token_file', 'state_dir'):
      if path_key in tl:
        val = tl[path_key]
        if not isinstance(val, str) or not Path(val).is_absolute():
          raise Refused(f'timeline {path_key} must be an existing absolute path')
  return cfg


def checkout():
  root = Path(os.fsdecode(run_git('rev-parse', '--show-toplevel').strip())).resolve()
  if run_git('symbolic-ref', '--short', 'HEAD').strip() != b'main':
    raise Refused('run the release tool from a main checkout')
  if run_git('rev-parse', '--is-shallow-repository').strip() != b'false':
    raise Refused('complete history is required for the ancestry check')
  grafts = Path(os.fsdecode(run_git('rev-parse', '--git-path', 'info/grafts').strip()))
  if grafts.exists() and grafts.stat().st_size:
    raise Refused('history grafts prevent ancestry verification')
  tool_commit = rev('HEAD')
  for mod in (__file__, target.__file__):
    path = Path(mod).resolve()
    if path.parent != root / 'deploy' or path.read_text(encoding='utf-8') != run_git(
      'show', tool_commit + ':deploy/' + path.name
    ).decode().replace('\r\n', '\n'):
      raise Refused('run the checked-in release tool from main')
  return root, tool_commit


def tree_files(commit):
  records = run_git('ls-tree', '-rz', commit, '--', PACKAGE).split(b'\0')
  names, objects = [], []
  for record in filter(None, records):
    header, name = record.split(b'\t', 1)
    mode, kind, oid = header.split()
    if mode not in (b'100644', b'100755') or kind != b'blob':
      raise Refused('installed package contains a non-regular entry')
    names.append(name.decode().removeprefix(PACKAGE))
    objects.append(oid)
  contents = run_git('cat-file', '--batch', data=b''.join(oid + b'\n' for oid in objects))
  hashes = {}
  pos = 0
  for name, oid in zip(names, objects):
    end = contents.index(b'\n', pos)
    actual, kind, length = contents[pos:end].split()
    if actual != oid or kind != b'blob':
      raise Refused('unexpected Git object in package')
    pos = end + 1
    hashes[name] = hashlib.sha256(contents[pos : pos + int(length)]).hexdigest()
    pos += int(length) + 1
  if 'static/index.html' not in hashes:
    raise Refused('release lacks static/index.html')
  return hashes


def describe(commit):
  code = ast.parse(run_git('show', commit + ':' + PACKAGE + 'db.py'))
  for node in code.body:
    if (
      isinstance(node, ast.Assign)
      and any(isinstance(t, ast.Name) and t.id == 'SCHEMA_VERSION' for t in node.targets)
      and isinstance(node.value, ast.Constant)
      and type(node.value.value) is int
    ):
      return {
        'commit': commit,
        'tree': rev(commit + '^{tree}'),
        'schema': node.value.value,
        'files': tree_files(commit),
      }
  raise Refused('cannot determine package schema')


def tier0_path_eligible(path):
  if path.startswith(PACKAGE + 'static/'):
    return not path.lower().endswith('.py')
  return path.startswith(TIER0_SAFE_PREFIXES) or path in TIER0_SAFE_FILES


def classify(base, tip):
  """Both modes on each raw entry matter, including the source of a delete or rename."""
  fields = run_git('diff', '--no-renames', '--raw', '-z', base, tip, '--').split(b'\0')
  changes = []
  for header, raw_path in zip(fields[0:-1:2], fields[1::2]):
    old, new, _, _, _ = header.removeprefix(b':').split()
    path = os.fsdecode(raw_path)
    eligible = tier0_path_eligible(path)
    regular = {old, new} <= {b'000000', b'100644', b'100755'}
    changes.append((path, eligible and regular))
  return changes


def verify_tier0_live(live_commit, live_tree, base, tip):
  if not (
    isinstance(live_commit, str)
    and SHA.fullmatch(live_commit)
    and isinstance(live_tree, str)
    and SHA.fullmatch(live_tree)
  ):
    raise target.Failure(
      'Tier 0 needs an installed manifest matching remote main or a verified non-runtime ancestor; use a full release'
    )
  try:
    if rev(live_commit + '^{commit}') != live_commit or rev(live_commit + '^{tree}') != live_tree:
      raise Refused('live manifest commit/tree mismatch')
    run_git('merge-base', '--is-ancestor', live_commit, base)
  except Refused as exc:
    raise target.Failure(
      'Tier 0 needs an installed manifest matching remote main or a verified non-runtime ancestor; use a full release'
    ) from exc
  live_changes = classify(live_commit, tip)
  if any(not ok for _, ok in live_changes):
    raise Refused('Tier 0 includes a non-static path or non-regular entry between live and candidate')
  return describe(live_commit)


def release_refs(remote, tag):
  name = 'refs/tags/' + tag
  out = run_git('ls-remote', remote, 'refs/heads/main', name, name + '^{}').decode().splitlines()
  refs = {ref: oid for oid, ref in (line.split('\t') for line in out)}
  if 'refs/heads/main' not in refs:
    raise Refused('remote main could not be confirmed')
  return refs['refs/heads/main'], refs.get(name), refs.get(name + '^{}', refs.get(name))


@contextmanager
def fetched(remote, train=None):
  prefix = 'refs/lyra-release/' + uuid.uuid4().hex
  try:
    run_git(
      'fetch',
      '--no-tags',
      '--no-write-fetch-head',
      '--refmap=',
      remote,
      'refs/heads/main:' + prefix + '/base',
      *(['refs/heads/' + train + ':' + prefix + '/tip'] if train else []),
    )
    base = rev(prefix + '/base')
    yield base, rev(prefix + '/tip') if train else base
  finally:
    run_git('update-ref', '-d', prefix + '/base')
    if train:
      run_git('update-ref', '-d', prefix + '/tip')


def verify(cfg, args, base, tip):
  if tip != args.commit or rev(tip + '^{tree}') != args.tree:
    raise Refused('fetched commit or tree differs from the approved pin')
  run_git('merge-base', '--is-ancestor', base, tip)
  blocked = tuple(BAD) + tuple(cfg.get('forbidden_commits', []))
  if any(oid.startswith(blocked) for oid in run_git('rev-list', tip).decode().splitlines()):
    raise Refused('forbidden ancestor in candidate')
  remote = cfg.get('remote', 'origin')
  current, tag_object, tag_commit = release_refs(remote, args.tag)
  if current != base:
    raise Refused('remote main changed during preflight')
  if tag_commit and tag_commit != tip:
    raise Refused('release tag already points at another commit')
  # For an existing annotated tag, retain its original tag object.
  if tag_object and tag_object != tip:
    run_git('fetch', '--no-tags', '--no-write-fetch-head', '--refmap=', remote, 'refs/tags/' + args.tag)
  tag_ref = 'refs/tags/' + args.tag
  push = [
    '--atomic',
    '--force-with-lease=refs/heads/main:' + base,
    '--force-with-lease=' + tag_ref + ':' + (tag_object or ''),
    remote,
    tip + ':refs/heads/main',
    (tag_object or tip) + ':' + tag_ref,
  ]
  run_git('push', '--dry-run', *push)
  changes = classify(base, tip)
  if args.tier0_static and any(not ok for _, ok in changes):
    raise Refused('Tier 0 includes a non-static path or non-regular entry')
  return push, changes


def transport(cfg):
  python = cfg['target']['target_python']
  if not isinstance(python, str) or not python or python.startswith('-'):
    raise Refused('invalid target interpreter')
  worker = [python, '-I', '-u', '-c', BOOT]
  if cfg['target_mode'] == 'local':
    return worker
  return [
    'ssh',
    '-T',
    '-C',
    '-o',
    'BatchMode=yes',
    '-o',
    'ServerAliveInterval=10',
    '-o',
    'ServerAliveCountMax=3',
    '--',
    cfg['ssh_target'],
    shlex.join(worker),
  ]


class Assets(HTMLParser):
  def __init__(self):
    super().__init__()
    self.refs = set()
    self.base_href = None

  def handle_starttag(self, tag, attrs):
    attrs = dict(attrs)
    media = tag in ('img', 'source', 'video', 'audio')
    resource_link = tag == 'link' and bool(
      set((attrs.get('rel') or '').lower().split()) & {'stylesheet', 'icon', 'preload', 'manifest', 'apple-touch-icon'}
    )
    for key, ref in attrs.items():
      if tag == 'base':
        if key == 'href' and ref is not None and self.base_href is None:
          self.base_href = ref
      elif ((media and key == 'srcset') or (resource_link and key == 'imagesrcset')) and ref:
        # A comma inside a URL (notably a data URL) is part of that URL.
        rest = ref.strip()
        while rest:
          rest = rest.lstrip(' ,\t\r\n\f')
          if not rest:
            break
          parts = rest.split(None, 1)
          candidate = parts[0]
          self.refs.add(candidate.rstrip(','))
          rest = parts[1] if len(parts) == 2 else ''
          if not candidate.endswith(','):
            rest = rest.partition(',')[2]
      elif (
        (key == 'src' and (tag == 'script' or media)) or (key == 'href' and resource_link)
      ) and ref is not None:
        self.refs.add(ref)


PUBLIC_RETRY_ATTEMPTS = 3
PUBLIC_RETRY_BASE_DELAY = 0.25


def is_transient_network_error(exc):
  if isinstance(exc, ssl.SSLCertVerificationError):
    return False
  return isinstance(
    exc,
    (
      TimeoutError,
      ssl.SSLError,
      ConnectionError,
      http.client.RemoteDisconnected,
      http.client.IncompleteRead,
      http.client.BadStatusLine,
    ),
  )


class PublicChecks(target.Endpoint):
  retry_attempts = PUBLIC_RETRY_ATTEMPTS
  retry_base_delay = PUBLIC_RETRY_BASE_DELAY

  def _with_retry(self, operation):
    attempts = max(1, int(self.retry_attempts))
    for attempt in range(attempts):
      try:
        return operation()
      except Exception as exc:
        if not is_transient_network_error(exc) or attempt + 1 >= attempts:
          raise
        time.sleep(self.retry_base_delay * (2**attempt) * random.uniform(0.5, 1.5))

  def verify(self, static):
    with self._lock:
      self._etags.clear()
    self.health()
    index_url = self.base_url + '/'
    index = self._with_retry(lambda: self.get(index_url))
    target.need(
      hashlib.sha256(index).hexdigest() == static['index.html'], 'served index differs from approved tree'
    )
    parser = Assets()
    parser.feed(index.decode())
    parser.close()
    static_url = urljoin(index_url, 'static/')
    origin = urlsplit(index_url)
    static_path = urlsplit(static_url).path
    # Only the install assets have aliases at the site root or the configured board root.
    aliases = {prefix + name: name for prefix in ('/', origin.path) for name in ROOT_STATIC_ALIASES}
    document_base = urljoin(index_url, parser.base_href or '')
    requests = {(static_url + quote(name, safe='/'), digest) for name, digest in static.items()}
    for ref in parser.refs:
      address = urldefrag(urljoin(document_base, ref)).url
      asset = urlsplit(address)
      if asset.scheme != origin.scheme or asset.hostname != origin.hostname:
        continue
      if (443 if asset.port is None else asset.port) != (443 if origin.port is None else origin.port):
        continue
      target.need(asset.username is None and asset.password is None, 'invalid static asset URL')
      path = aliases.get(asset.path)
      if asset.path in (origin.path, ''):
        path = 'index.html'
      else:
        for prefix in (static_path, '/static/'):
          if asset.path.startswith(prefix):
            path = unquote(asset.path[len(prefix) :], errors='strict')
            break
      target.need(path in static, 'index references an untracked static asset')
      requests.add((address, static[path]))

    def check(item):
      ref, digest = item
      body = self._with_retry(lambda: self.get(ref))
      target.need(
        hashlib.sha256(body).hexdigest() == digest,
        'HTTP static parity failed for ' + urlsplit(ref).path,
      )

    with ThreadPoolExecutor(max_workers=min(8, max(1, len(requests)))) as pool:
      list(pool.map(check, sorted(requests)))
    with self._lock:
      etags = dict(self._etags)
    if etags:
      preferred = static_url + 'app.css'
      probe_url = preferred if preferred in etags else next(iter(sorted(etags)))
      self._with_retry(lambda: self.check_not_modified(probe_url, etags[probe_url]))
    return len(static)


class Worker:
  def __init__(self, cfg):
    self.proc = subprocess.Popen(transport(cfg), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
      self.proc.stdin.write(encode_worker(Path(target.__file__).read_bytes()) + b'\n')
      self.proc.stdin.flush()
      self.call('open', cfg=cfg['target'])
    except BaseException:
      self.close()
      raise

  def call(self, action, **kw):
    self.proc.stdin.write(json.dumps({'action': action, **kw}).encode() + b'\n')
    self.proc.stdin.flush()
    line = self.proc.stdout.readline()
    if not line:
      raise Refused('target disconnected; inspect its manifest and pending release')
    response = json.loads(line)
    if 'error' in response:
      raise Refused(response['error'])
    return response['result']

  def close(self):
    try:
      self.proc.stdin.close()
    finally:
      self.proc.wait()
      self.proc.stdout.close()


def execute(args):
  trace = [] if args.dry_run else None
  session = GIT_TRACE.set(trace)
  try:
    # Config paths are relative to the caller, but Git pathspecs belong at the checkout root.
    root, tool = checkout()
    cfg = load_config(args.config, root)
    with chdir(root):
      receipt = release_from_main(args, cfg, tool)
    if trace is not None:
      receipt['controller_commands'] = trace
      receipt['transport_argv'] = transport(cfg)
    return receipt
  finally:
    GIT_TRACE.reset(session)


def compare_live_to_main(live, main):
  if not isinstance(live, str) or not SHA.fullmatch(live):
    return 'The live snapshot has no verified Git commit.'
  if main == live:
    return f'Live and remote main agree at {main}.'
  try:
    ancestor = run_git('merge-base', live, main).decode().strip()
  except Refused:
    return f'Live {live} differs from remote main {main}. Their ancestry could not be verified.'
  if ancestor == live:
    return f'Remote main {main} is ahead of live {live}; publish a reviewed revert train.'
  return f'Live {live} differs from remote main {main}.'


def rollback_notice(remote, restored):
  try:
    with fetched(remote) as (main, _):
      relation = compare_live_to_main(restored, main)
  except (Refused, OSError, subprocess.SubprocessError):
    relation = 'The relationship to remote main could not be verified.'
  return 'Rollback did not change Git refs. ' + relation


def reconcile_published(worker, public, remote, pin, dry):
  tip, tree, tag = pin['commit'], pin['tree'], pin['tag']
  if not all(isinstance(s, str) and pattern.fullmatch(s) for s, pattern in ((tip, SHA), (tree, SHA), (tag, TAG))):
    raise Refused('invalid pins in pending release')
  main, _, tagged = release_refs(remote, tag)
  if main != tip and tagged is None:
    return None
  if (main, tagged) != (tip, tip):
    raise Refused('pending release disagrees with remote main or tag; inspect before recovery')
  with fetched(remote) as (confirmed, _):
    if confirmed != tip or rev(tip + '^{tree}') != tree:
      raise Refused('published tree differs from pending release')
    candidate = describe(tip)
  result = worker.call('reconcile', candidate=candidate, tag=tag, dry=dry)
  public.verify(target.static_hashes(candidate))
  main, _, tagged = release_refs(remote, tag)
  if (main, tagged) != (tip, tip):
    raise Refused('published refs changed during reconciliation; pending release retained')
  if not dry:
    worker.call('commit', commit=tip, tree=tree)
  return result


def finish_rollback(worker, public, remote, *, dry=False, abort=False):
  result = worker.call('abort') if abort else worker.call('rollback', dry=dry)
  if not dry:
    public.verify(result.pop('public_files'))
    if result.pop('commit_required'):
      worker.call('commit', commit=result['commit'], tree=result['tree'])
    result['notice'] = rollback_notice(remote, result['commit'])
  return result


def abort_cutover(worker, public, remote, cause):
  try:
    result = finish_rollback(worker, public, remote, abort=True)
  except Exception as error:
    raise target.Failure(f'{cause}; rollback incomplete: {error}; inspect the pending record') from error
  raise target.Failure(f"{cause}; previous package restored and verified. {result['notice']}")


def _release_event_payload(tag, commit, *, tier0=False, rolled_back=False, tree=None):
  if rolled_back:
    return {
      'kind': 'milestone',
      'stage': 'release',
      'verdict': 'rolled_back',
      'summary': f'Rolled back live service to {commit[:8]}',
      'artifact_refs': {'commit': commit},
      'idempotency_key': f"rollback:{commit[:12]}:{(tree or '')[:12]}",
    }
  suffix = ', Tier 0 static' if tier0 else ''
  return {
    'kind': 'milestone',
    'stage': 'release',
    'verdict': 'shipped',
    'summary': f'Released {tag} ({commit[:8]}{suffix})',
    'artifact_refs': {'tag': tag, 'commit': commit},
    'idempotency_key': f'release:{tag}',
  }


def resolve_timeline_auth(cfg):
  tl = cfg.get('timeline') or {}
  visibility = tl.get('visibility') or 'shared'
  api_url = tl.get('api_url')
  token = None
  env_name = tl.get('token_env') or 'LYRA_RELEASE_TOKEN'
  env_val = (os.environ.get(env_name) or '').strip()
  if env_val:
    token = env_val
  if not token:
    tfile = tl.get('token_file') or os.environ.get('LYRA_RELEASE_TOKEN_FILE')
    if tfile:
      raw = Path(tfile).read_text(encoding='utf-8').strip()
      if raw.startswith('{'):
        token = str((json.loads(raw) or {}).get('token') or '').strip() or None
      else:
        token = raw or None
  if not token:
    state_dir = tl.get('state_dir') or os.environ.get('LYRA_LINK_STATE_DIR')
    handle = tl.get('handle') or os.environ.get('LYRA_RELEASE_HANDLE')
    if state_dir:
      root = Path(state_dir).expanduser()
      candidates = [root / handle / 'credentials.json', root / 'credentials.json'] if handle else [root / 'credentials.json']
      for cred_path in candidates:
        if cred_path.is_file():
          creds = json.loads(cred_path.read_text(encoding='utf-8')) or {}
          tok = str(creds.get('token') or '').strip()
          if tok:
            token = tok
            if not api_url:
              cfg_path = cred_path.with_name('config.json')
              if cfg_path.is_file():
                s_cfg = json.loads(cfg_path.read_text(encoding='utf-8')) or {}
                api_url = s_cfg.get('server_url') or creds.get('server_url')
            break
  return (api_url or cfg['target']['base_url']).rstrip('/'), token, visibility


def _post_timeline_http(api_url, ca, tid, token, body):
  u = urlsplit(target.url(api_url, False))
  port = u.port or (443 if u.scheme == 'https' else 80)
  prefix = u.path.rstrip('/')
  path = f'{prefix}/api/v1/tasks/{int(tid)}/history'
  raw = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
  conn_cls = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
  kwargs = {'timeout': 10}
  if u.scheme == 'https':
    kwargs['context'] = ssl.create_default_context(cafile=ca)
  conn = conn_cls(u.hostname, port, **kwargs)
  try:
    conn.request('POST', path, body=raw, headers={
      'Authorization': f'Bearer {token}',
      'Content-Type': 'application/json',
      'Content-Length': str(len(raw)),
    })
    resp = conn.getresponse()
    resp_body = resp.read()
    parsed = json.loads(resp_body.decode('utf-8')) if resp_body else {}
    if not 200 <= resp.status < 300:
      err = parsed.get('error') or f'http_{resp.status}'
      return {'task_id': tid, 'status': 'error', 'http_status': resp.status, 'error': err}
    return {
      'task_id': tid,
      'status': 'recorded',
      'entry_id': (parsed.get('entry') or {}).get('id'),
      'idempotent': bool(parsed.get('idempotent', False)),
    }
  finally:
    conn.close()


def post_timeline_events(cfg, ca, task_ids, payload, *, dry_run=False):
  if not task_ids:
    return {}
  tl = cfg.get('timeline') or {}
  visibility = tl.get('visibility') or 'shared'
  body = {**payload, 'visibility': visibility}
  if dry_run:
    return {'timeline_plan': [{'task_id': tid, **body} for tid in task_ids]}
  try:
    api_url, token, visibility = resolve_timeline_auth(cfg)
    body['visibility'] = visibility
  except (OSError, ValueError) as exc:
    return {'timeline_events': [{'task_id': tid, 'status': 'error', 'error': type(exc).__name__} for tid in task_ids]}
  if not token:
    return {'timeline_events': [
      {'task_id': tid, 'status': 'skipped', 'reason': 'no_credentials', 'idempotency_key': body['idempotency_key']}
      for tid in task_ids
    ]}
  events = []
  for tid in task_ids:
    try:
      events.append(_post_timeline_http(api_url, ca, tid, token, body))
    except (OSError, ValueError, http.client.HTTPException) as exc:
      events.append({'task_id': tid, 'status': 'error', 'error': type(exc).__name__})
  return {'timeline_events': events}


def release_from_main(args, cfg, tool):
  start = time.monotonic()
  task_ids = _task_ids(args)
  validate_args(args)
  settings = cfg['target']
  ca = cfg.get('ca_bundle', settings.get('ca_bundle') if cfg['target_mode'] == 'local' else None)
  public = PublicChecks(target.url(settings['base_url'], True), int(settings.get('health_timeout', 45)), ca)
  worker = Worker(cfg)
  remote = cfg.get('remote', 'origin')
  timeline_meta = {}
  try:
    if args.action == 'rollback':
      pin = worker.call('pending_deploy')
      result = reconcile_published(worker, public, remote, pin, args.dry_run) if pin else None
      if result is not None:
        ev_payload = _release_event_payload(pin['tag'], pin['commit'])
        timeline_meta = post_timeline_events(cfg, ca, task_ids, ev_payload, dry_run=args.dry_run)
      else:
        result = finish_rollback(worker, public, remote, dry=args.dry_run)
        ev_payload = _release_event_payload(None, result['commit'], rolled_back=True, tree=result.get('tree'))
        timeline_meta = post_timeline_events(cfg, ca, task_ids, ev_payload, dry_run=args.dry_run)
    else:
      with fetched(remote, args.ref) as (base, tip):
        push, changes = verify(cfg, args, base, tip)
        previous, candidate = describe(base), describe(tip)
        plan = worker.call(
          'plan',
          previous=previous,
          candidate=candidate,
          tier0=args.tier0_static,
          tag=args.tag,
          changed=bool(changes),
          dry=args.dry_run,
        )
        if plan['state'] == 'check-live':
          live = verify_tier0_live(plan['commit'], plan['tree'], base, tip)
          plan = worker.call(
            'plan',
            previous=live,
            candidate=candidate,
            tier0=args.tier0_static,
            tag=args.tag,
            changed=bool(changes),
            dry=args.dry_run,
          )
          if plan['state'] == 'check-live':
            raise target.Failure('Tier 0 live baseline did not match verified manifest')
        if plan['state'] == 'different-live':
          live = plan['commit']
          raise target.Failure(
            f'empty diff: live manifest {live} differs from remote main {base}. '
            + compare_live_to_main(live, base)
          )
        if plan['state'] == 'recover':
          pin = plan['pin']
          same_release = (pin['commit'], pin['tree'], pin['tag']) == (tip, args.tree, args.tag)
          reconciliation = reconcile_published(worker, public, remote, pin, args.dry_run)
          if reconciliation is not None:
            if not same_release:
              earlier = f"{pin['tag']} ({pin['commit']})"
              requested = f'{args.ref} ({tip}, {args.tag})'
              if args.dry_run:
                raise Refused(
                  f'dry run verified pending {earlier}; reconcile it before rerunning the dry run for {requested}'
                )
              raise Refused(f'reconciled {earlier}; {requested} was not deployed; rerun the same command')
            ev_payload = _release_event_payload(pin['tag'], pin['commit'])
            timeline_meta = post_timeline_events(cfg, ca, task_ids, ev_payload, dry_run=args.dry_run)
            return dict(reconciliation, **timeline_meta, tool_commit=tool,
                        elapsed_seconds=round(time.monotonic() - start, 2))
          if not same_release:
            raise Refused('unfinished cutover; inspect pending record and use rollback')
          recovery = finish_rollback(worker, public, remote, dry=args.dry_run)
          if not args.dry_run:
            raise Refused(
              f"interrupted cutover rolled back and verified; {recovery['notice']} Rerun the pinned release."
            )
          return dict(
            recovery, state='recovery-plan', tool_commit=tool, elapsed_seconds=round(time.monotonic() - start, 2)
          )
        dry_files = plan.pop('public_files')
        result = dict(plan)
        if args.dry_run:
          public.verify(dry_files)
        elif plan['state'] == 'empty':
          public.verify(target.static_hashes(candidate))
        if not args.dry_run and plan['state'] != 'empty':
          archive = build_archive(tip) if plan['state'] == 'install' else b''
          result = worker.call(
            'deploy', archive=base64.b64encode(archive).decode(), digest=hashlib.sha256(archive).hexdigest()
          )
          if 'local_error' in result:
            abort_cutover(worker, public, remote, result['local_error'])
          try:
            public.verify(target.static_hashes(candidate))
          except Exception as error:
            if plan['state'] == 'install':
              abort_cutover(worker, public, remote, error)
            raise
          if plan['state'] == 'install':
            worker.call('commit', commit=tip, tree=args.tree)
          result['state'] = 'verified'
          try:
            run_git('push', *push)
            main, _, tagged = release_refs(remote, args.tag)
            if (main, tagged) != (tip, tip):
              raise Refused('published refs could not be confirmed')
          except Refused as e:
            raise Refused(
              'live is ahead of main or publication is unconfirmed; rerun the same pinned command'
            ) from e
          ev_payload = _release_event_payload(args.tag, tip, tier0=args.tier0_static)
          timeline_meta = post_timeline_events(cfg, ca, task_ids, ev_payload, dry_run=False)
        if args.dry_run:
          result['git_push_argv'] = ['git', '--no-replace-objects', 'push', *push]
          ev_payload = _release_event_payload(args.tag, tip, tier0=args.tier0_static)
          timeline_meta = post_timeline_events(cfg, ca, task_ids, ev_payload, dry_run=True)
    return dict(result, **timeline_meta, tool_commit=tool, elapsed_seconds=round(time.monotonic() - start, 2))
  finally:
    public.close()
    worker.close()


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('action', nargs='?', choices=['deploy', 'rollback'], default='deploy')
  parser.add_argument('--config', default=os.environ.get('LYRA_DEPLOY_CONFIG'))
  parser.add_argument('--ref')
  parser.add_argument('--commit', '--expected-commit', dest='commit')
  parser.add_argument('--tree', '--expected-tree', dest='tree')
  parser.add_argument('--tag')
  parser.add_argument('--task', action='append', type=int, default=None,
                      help='record release/rollback timeline event on Lyra task ID (repeatable)')
  parser.add_argument('--tier0-static', action='store_true')
  parser.add_argument('--dry-run', action='store_true')
  parser.add_argument('--json', action='store_true')
  try:
    args = parser.parse_args(argv)
    receipt = execute(args)
    print(json.dumps(receipt, indent=None if args.json else 2))
    return 0
  except (ValueError, OSError, KeyError, subprocess.SubprocessError) as e:
    print(str(e), file=sys.stderr)
    return 1


if __name__ == '__main__':
  sys.exit(main())
