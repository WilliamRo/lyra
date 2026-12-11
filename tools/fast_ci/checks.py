"""The check matrix. Every check returns a state, a short scrubbed excerpt and optionally a number for the run summary.

Order: the quick checks that run on every push, then the suites that the changed paths ask for. Code from the branch
under test only ever runs inside the sandbox; the scripts that audit it are the pinned install's own.
"""

import gzip
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

HELPERS = Path(__file__).resolve().parent / 'helpers'
STRAY_NAMES = ('.orig', '.rej', '.pyc', '.DS_Store')
MAX_FILE_BYTES = 2 * 1024 * 1024
FAIL_LINE = re.compile(r'^(FAIL|ERROR): (\S+) \(([\w.]+)\)', re.M)
RAN_LINE = re.compile(r'^Ran (\d+) tests? in', re.M)


class Outcome:
  def __init__(self, state, excerpt='', **extra):
    self.state, self.excerpt, self.extra = state, excerpt, extra


class Skip(Exception):
  """The check does not apply to this branch; it is left out of the report."""


def route(paths):
  """Which suites a set of changed paths asks for. Docs and top-level files ask for none."""
  suites = set()
  for p in paths:
    if p.startswith('scripts/'):
      suites.add('scripts')
    elif p.startswith('connectors/legatus/'):
      suites.add('legatus')
    elif p.startswith('connectors/lyra-link/'):
      suites.add('lyra_link')
    elif p.startswith('tools/fast_ci/'):
      suites.add('tools')
    elif p.startswith(('server/lyra_server/static/', 'server/tests/js/')):
      suites.add('static')
    elif p.startswith(('server/', 'deploy/')):
      suites.add('server')
  return suites


def failure_excerpt(output):
  """The part of a test run's output worth showing: from the first FAIL or ERROR, else the last lines."""
  m = re.search(r'^(?:FAIL|ERROR): ', output, re.M)
  if m:
    return output[m.start():]
  lines = output.strip().splitlines()
  return '\n'.join(lines[-25:])


def failing_ids(output):
  return sorted({m.group(3) for m in FAIL_LINE.finditer(output)})


def tests_ran(output):
  return sum(int(n) for n in RAN_LINE.findall(output))


def shard(items, n, weight=None):
  """Split items over n groups, heaviest first into the lightest group (weight), or round robin without one."""
  n = max(1, min(n, len(items))) if items else 1
  groups = [[] for _ in range(n)]
  if weight is None:
    for i, item in enumerate(items):
      groups[i % n].append(item)
    return [g for g in groups if g]
  loads = [0] * n
  for item in sorted(items, key=weight, reverse=True):
    k = loads.index(min(loads))
    groups[k].append(item)
    loads[k] += weight(item)
  return [g for g in groups if g]


class Checks:
  """One run's checks. `ctx` carries the pins, the sandbox, the cache repository and the scrubber."""

  def __init__(self, ctx):
    self.c = ctx
    self.bridge = None

  # --- plumbing -----------------------------------------------------------------------------------------------

  def step(self, argv, cwd=None, env=None, suite=None):
    c = self.c
    return c.sandbox.run(argv, cwd or c.wt, c.timeout(suite), c.cancel, env)

  def py(self, *args):
    return [self.c.python, '-B', *args]

  def verdict(self, res, ok_excerpt='', name='step'):
    """Map one command's result to an Outcome."""
    c = self.c
    if res.cancelled:
      return Outcome('skipped', 'cancelled')
    if res.timed_out:
      return Outcome('error', f'timed out after {int(res.seconds)}s\n' + c.scrub(failure_excerpt(res.output)))
    if res.ok:
      return Outcome('passed', ok_excerpt)
    return Outcome('failed', c.scrub(failure_excerpt(res.output)))

  def release_bridge(self):
    if self.bridge is None:
      c = self.c
      res = c.sandbox.run([c.python, str(HELPERS / 'release_bridge.py'), str(c.install), c.base, c.commit], c.wt,
                          c.timeout(), c.cancel)
      try:
        self.bridge = json.loads(res.output) if res.ok else None
      except ValueError:
        self.bridge = None
      if self.bridge is None:
        self.bridge = {'error': c.scrub(failure_excerpt(res.output))}
    return self.bridge

  # --- quick checks, every push -------------------------------------------------------------------------------

  def diff_check(self):
    c = self.c
    proc = c.git.git('diff', '--check', c.base, c.commit, '--', check=False)
    if proc.returncode == 0:
      return Outcome('passed')
    return Outcome('failed', c.scrub((proc.stdout + proc.stderr).strip()))

  def behind_main(self):
    c = self.c
    if c.branch == 'main':
      raise Skip()
    behind = c.git.git('rev-list', '--count', f'{c.commit}..{c.main_sha}', check=False).stdout.strip() or '0'
    return Outcome('passed', 'contains the current main' if behind == '0' else f'{behind} commits behind main (information only)')

  def forbidden_ancestors(self):
    b = self.release_bridge()
    if 'error' in b:
      return Outcome('error', b['error'])
    if b['forbidden']:
      return Outcome('failed', 'contains forbidden commit(s): ' + ', '.join(b['forbidden']))
    return Outcome('passed')

  def static_stamps(self):
    c = self.c
    static = c.wt / 'server' / 'lyra_server' / 'static'
    if not static.is_dir():
      raise Skip()
    res = self.step(self.py(str(c.install / 'scripts' / 'stamp_static_versions.py'), '--check', '--static-dir', str(static)))
    return self.verdict(res)

  def cold_gzip(self):
    c = self.c
    static = c.wt / 'server' / 'lyra_server' / 'static'
    index = static / 'index.html'
    if not index.is_file() or index.is_symlink():
      raise Skip()
    root = static.resolve()
    total, seen = 0, set()
    for ref in re.findall(r'(?:href|src)="(/static/[^"]+)"', index.read_text(encoding='utf-8', errors='replace')):
      rel = urlsplit(ref).path[len('/static/'):]
      path = static / rel
      if rel in seen:
        continue
      seen.add(rel)
      real = Path(os.path.realpath(path))
      if path.is_symlink() or root not in real.parents or not real.is_file():
        return Outcome('failed', f'a cold asset is missing or not a plain file: {rel}')
      total += len(gzip.compress(real.read_bytes(), compresslevel=6))
    budget = c.cfg['cold_gzip_budget']
    state = 'passed' if total <= budget else 'failed'
    return Outcome(state, f'{total} of {budget} bytes ({budget - total:+d} headroom)', cold_gzip_bytes=total)

  def public_audit(self):
    c = self.c
    res = self.step(self.py(str(c.install / 'scripts' / 'public_audit.py'), '--root', str(c.wt), '--git-ref', 'HEAD',
                            '--check-history', '--json'))
    if res.cancelled or res.timed_out:
      return self.verdict(res)
    try:
      data = json.loads(res.output[res.output.index('{'):])
      findings = data['findings']
    except (ValueError, KeyError):
      return Outcome('error', c.scrub(failure_excerpt(res.output)))
    if not findings:
      return Outcome('passed', f'0 findings across {data.get("scanned_files", "?")} files', audit_findings=0)
    lines = [f"{f.get('path')}:{f.get('line')} [{f.get('rule')}]" for f in findings[:8]]
    return Outcome('failed', c.scrub('\n'.join(lines)), audit_findings=len(findings))

  def stray_files(self):
    c = self.c
    added = [p for s, p in c.changed if s == 'A']
    if not added:
      raise Skip()
    sizes = {}
    for line in c.git.git('ls-tree', '-r', '-l', '-z', c.commit).stdout.split('\0'):
      meta, _, path = line.partition('\t')
      parts = meta.split()
      if len(parts) == 4 and parts[3].isdigit():
        sizes[path] = int(parts[3])
    problems = []
    for p in added:
      name = os.path.basename(p)
      size = sizes.get(p)
      if name.endswith(STRAY_NAMES):
        problems.append(f'{p}: a leftover file')
      elif size == 0 and name != '__init__.py':
        problems.append(f'{p}: an empty file')
      elif size is not None and size > MAX_FILE_BYTES:
        problems.append(f'{p}: {size // 1024} KiB, over the 2 MiB limit')
    return Outcome('failed', c.scrub('\n'.join(problems[:10]))) if problems else Outcome('passed')

  def static_hygiene(self):
    c = self.c
    if not (c.wt / 'server' / 'tests' / 'test_js_modules.py').is_file():
      raise Skip()
    res = self.step(self.py('-m', 'unittest', 'server.tests.test_js_modules.StaticHygieneTests'),
                    env={'PYTHONPATH': str(c.wt / 'server')})
    return self.verdict(res)

  def tier0(self):
    b = self.release_bridge()
    if 'error' in b:
      return Outcome('error', b['error'])
    if b['tier0_eligible']:
      return Outcome('passed', f'Tier 0 eligible ({b["changed"]} changed paths)', tier0_eligible=True)
    return Outcome('passed', 'not Tier 0 (information only): ' + ', '.join(b['ineligible'][:5]), tier0_eligible=False)

  # --- suites, by changed path ---------------------------------------------------------------------------------

  def scripts_suite(self):
    res = self.step(self.py('-m', 'unittest', 'discover', '-s', 'scripts', '-p', 'test_*.py'), suite='scripts')
    return self.verdict(res, f'{tests_ran(res.output)} tests')

  def tools_suite(self):
    res = self.step(self.py('-m', 'unittest', 'discover', '-s', 'tools/fast_ci', '-p', 'test_*.py', '-t', 'tools'), suite='tools')
    return self.verdict(res, f'{tests_ran(res.output)} tests')

  def lyra_link_suite(self):
    res = self.step(self.py('-m', 'unittest', 'discover', '-s', 'connectors/lyra-link/scripts', '-p', 'test_*.py'), suite='lyra_link')
    return self.verdict(res, f'{tests_ran(res.output)} tests')

  def js_suite(self):
    c = self.c
    res = self.step(self.py('-m', 'unittest', 'server.tests.test_js_modules'), env={'PYTHONPATH': str(c.wt / 'server')}, suite='static')
    return self.verdict(res, f'{tests_ran(res.output)} tests')

  def legatus_syntax(self):
    c = self.c
    res = self.step([c.python, str(HELPERS / 'py39_parse.py'), 'connectors/legatus'])
    return self.verdict(res, (res.output.strip().splitlines() or [''])[-1])

  def list_test_ids(self, start, pattern, name):
    """Test ids under `start`, discovered inside the sandbox (importing the tests runs branch code). (data, outcome)."""
    c = self.c
    ids_file = c.sandbox.tmp / f'{name}-test-ids.json'
    listing = c.sandbox.run([c.python, str(HELPERS / 'list_tests.py'), '.', pattern, str(ids_file)], start, c.timeout(),
                            c.cancel, {'PYTHONPATH': str(c.wt / 'server')})
    if not listing.ok:
      return None, self.verdict(listing)
    try:
      data = json.loads(ids_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
      return None, Outcome('error', c.scrub(failure_excerpt(listing.output)))
    if data['broken']:
      return None, Outcome('failed', c.scrub('cannot load: ' + ', '.join(data['broken'][:5])))
    return data['ids'], None

  def server_suite(self):
    """The non-browser server tests, split by test class so each class keeps its own server and its order."""
    c = self.c
    tests = c.wt / 'server' / 'tests'
    ids, problem = self.list_test_ids(tests, 'test_*.py', 'server')
    if problem:
      return problem
    counts = {}
    for i in ids:
      counts[i.rsplit('.', 1)[0]] = counts.get(i.rsplit('.', 1)[0], 0) + 1
    # Browser classes skip without LYRA_BROWSER_TESTS, so they cost almost nothing whatever their size.
    weight = lambda cls: 1 if cls.split('.')[0].endswith('_e2e') or '_e2e' in cls.split('.')[0] else counts[cls]
    groups = shard(sorted(counts), c.cfg['shards']['server'], weight=weight)
    env = {'PYTHONPATH': str(c.wt / 'server')}
    argvs = [self.py('-m', 'unittest', *[f'server.tests.{cls}' for cls in g]) for g in groups]
    envs = {i: {**c.sandbox_shard_env(i), **env} for i in range(len(argvs))}
    results = c.sandbox.run_many(argvs, c.wt, c.timeout('server'), c.cancel, envs)
    outcome = self.combine(results, f'in {len(argvs)} shards')
    return self.retry_flaky(results, outcome, c.wt, prefix='server.tests.', env=env) if outcome.state == 'failed' else outcome

  def legatus_suite(self):
    c = self.c
    scripts = c.wt / 'connectors' / 'legatus' / 'scripts'
    ids, problem = self.list_test_ids(scripts, 'test_*.py', 'legatus')
    if problem:
      return problem
    groups = shard(ids, c.cfg['shards']['legatus'])         # by test: one class holds most of the time
    argvs = [self.py('-m', 'unittest', *g) for g in groups]
    envs = {i: c.sandbox_shard_env(i) for i in range(len(argvs))}
    results = c.sandbox.run_many(argvs, scripts, c.timeout('legatus'), c.cancel, envs)
    outcome = self.combine(results, f'in {len(argvs)} shards')
    return self.retry_flaky(results, outcome, scripts) if outcome.state == 'failed' else outcome

  def combine(self, results, note):
    c = self.c
    if any(r.cancelled for r in results):
      return Outcome('skipped', 'cancelled')
    if any(r.timed_out for r in results):
      worst = next(r for r in results if r.timed_out)
      return Outcome('error', f'timed out after {int(worst.seconds)}s\n' + c.scrub(failure_excerpt(worst.output)))
    failed = [r for r in results if not r.ok]
    if not failed:
      return Outcome('passed', f'{sum(tests_ran(r.output) for r in results)} tests {note}')
    return Outcome('failed', c.scrub(failure_excerpt(failed[0].output)))

  def retry_flaky(self, results, outcome, cwd, prefix='', env=None):
    """A shard that failed only on tests the configuration calls flaky gets those tests once more."""
    c = self.c
    ids = sorted({i for r in results if not r.ok for i in failing_ids(r.output)})
    known = set(c.cfg['known_flaky'])
    if not ids or not set(ids) <= known or any((not r.ok and not failing_ids(r.output)) for r in results):
      return outcome
    again = c.sandbox.run(self.py('-m', 'unittest', *[prefix + i for i in ids]), cwd, c.timeout(), c.cancel, env)
    if again.ok:
      return Outcome('flaky', 'passed on a second try: ' + ', '.join(ids))
    return outcome

  def plan(self):
    """[(name, callable)] for this run."""
    c = self.c
    # Order matters: nothing from the branch runs until `static hygiene`, so the release bridge (first used by
    # `forbidden ancestors`) reads the checkout while only the runner has touched it.
    quick = [('diff check', self.diff_check), ('behind main', self.behind_main),
             ('forbidden ancestors', self.forbidden_ancestors), ('static stamps', self.static_stamps),
             ('cold gzip', self.cold_gzip), ('public audit', self.public_audit), ('stray files', self.stray_files),
             ('static hygiene', self.static_hygiene), ('tier 0 eligibility', self.tier0)]
    suites = route([p for _, p in c.changed]) if len(c.changed) < 3000 else {'scripts', 'server', 'static', 'legatus', 'lyra_link', 'tools'}
    table = [('scripts', 'scripts suite', self.scripts_suite), ('server', 'server suite', self.server_suite),
             ('static', 'static js suite', self.js_suite), ('legatus', 'legatus syntax', self.legatus_syntax),
             ('legatus', 'legatus suite', self.legatus_suite), ('lyra_link', 'lyra-link suite', self.lyra_link_suite),
             ('tools', 'fast ci suite', self.tools_suite)]
    return quick + [(name, fn) for key, name, fn in table if key in suites]
