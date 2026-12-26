"""Tests for the fast CI runner: refs, routing, scrubbing, payload caps, the service's queue, superseding and recovery,
and end-to-end runs against small local Git repositories (network isolation off: these tests may run anywhere)."""
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parent
if str(TOOLS) not in sys.path:
  sys.path.insert(0, str(TOOLS))

from fast_ci import checks, config, refs, report, sandbox  # noqa: E402
from fast_ci.gitcache import GitCache, GitError  # noqa: E402
from fast_ci.runner import Executor, summarize  # noqa: E402
from fast_ci.scrub import Scrubber, clip_bytes  # noqa: E402
if os.name == 'posix':  # The service takes a POSIX file lock. Timing and reporting tests also run on Windows.
  from fast_ci.service import Job, Service, branch_priority  # noqa: E402

requires_posix = unittest.skipUnless(os.name == 'posix', 'requires POSIX service, process or filesystem semantics')

SHA_A, SHA_B, SHA_C = 'a' * 40, 'b' * 40, 'c' * 40
PATTERNS = ['main', 'tasks/*', 'train/*']


def base_config(**over):
  raw = {'server_url': 'https://lyra.example.org', 'reporter_token_file': '/etc/fast-ci/reporter.token',
         'git_url': 'https://lyra.example.org/git/lyra.git', 'install_dir': str(REPO), 'state_dir': '/var/lib/fast-ci',
         'network_isolation': 'off', 'allow_unsandboxed': True, 'seed_on_first_start': False,
         'seed_cache_from_install': False, **over}          # tests that want the seeding switch it on themselves
  return config.validate(raw)


class ConfigTests(unittest.TestCase):
  def test_defaults_and_validation(self):
    cfg = base_config()
    self.assertEqual((cfg['poll_interval_sec'], cfg['step_timeout_sec'], cfg['run_timeout_sec']), (20, 120, 900))
    self.assertEqual(cfg['suite_timeout_sec'], {'server': 420, 'legatus': 300})
    self.assertEqual(base_config(run_timeout_sec=180)['suite_timeout_sec'], {'server': 180, 'legatus': 180})
    self.assertEqual(base_config(run_timeout_sec=360)['suite_timeout_sec'], {'server': 360, 'legatus': 300})
    self.assertEqual(cfg['branch_patterns'], PATTERNS)
    for bad in ({'server_url': 'http://lyra.example.org'}, {'server_url': 'ftp://x'}, {'git_url': 'http://lyra.example.org/g'},
                {'poll_interval_sec': 1}, {'step_timeout_sec': 400, 'run_timeout_sec': 300}, {'network_isolation': 'maybe'},
                {'branch_patterns': ['tasks/*/x']}, {'branch_patterns': ['*']}, {'shards': {'server': 0}},
                {'state_dir': 'relative'}, {'known_flaky': 'x'}, {'install_dir': ''},
                {'suite_timeout_sec': {'legatus': 5}}, {'suite_timeout_sec': {'nope': 60}},
                {'suite_timeout_sec': {'server': 301}, 'run_timeout_sec': 300},
                {'step_timeout_sec': 901}, {'suite_timeout_sec': {'server': 901}},
                {'suite_timeout_sec': 'x'}):
      with self.subTest(bad=bad):
        with self.assertRaises(config.ConfigError):
          base_config(**bad)
    self.assertEqual(base_config(server_url='http://127.0.0.1:8740')['server_url'], 'http://127.0.0.1:8740')
    self.assertEqual(base_config(suite_timeout_sec={'legatus': 240}, run_timeout_sec=400)['suite_timeout_sec'], {'legatus': 240})

  def test_running_with_no_isolation_must_be_chosen_twice(self):
    raw = {'server_url': 'https://lyra.example.org', 'reporter_token_file': '/etc/fast-ci/reporter.token',
           'git_url': 'https://lyra.example.org/git/lyra.git', 'install_dir': '/opt/fast-ci/install',
           'state_dir': '/var/lib/fast-ci', 'network_isolation': 'off'}
    with self.assertRaises(config.ConfigError) as ctx:
      config.validate(raw)
    self.assertIn('allow_unsandboxed', str(ctx.exception))
    self.assertEqual(config.validate({**raw, 'allow_unsandboxed': True})['network_isolation'], 'off')
    self.assertEqual(config.validate({k: v for k, v in raw.items() if k != 'network_isolation'})['network_isolation'], 'required')

  @requires_posix
  def test_what_tests_can_see_never_overlaps_what_they_must_not(self):
    self.assertEqual(base_config()['work_dir'], '/var/lib/fast-ci-work', 'a sibling of the state folder, never inside it')
    for bad in ({'work_dir': '/var/lib/fast-ci/work'},                     # inside the state folder
                {'work_dir': '/var/lib'},                                  # contains the state folder
                {'work_dir': '/run/fast-ci'},                              # under /run, which tests never see
                {'install_dir': '/etc/fast-ci/install', 'hidden_paths': ['/etc/fast-ci']},
                {'scratch_dir': '/run/fci'}, {'hidden_paths': ['/']}, {'hidden_paths': ['relative']}, {'hidden_paths': 'x'},
                {'work_dir': 'relative'}):
      with self.subTest(bad=bad):
        with self.assertRaises(config.ConfigError):
          base_config(**bad)
    self.assertTrue(config.inside('/a/b/c', '/a/b') and config.inside('/a/b', '/a/b') and not config.inside('/a/bc', '/a/b'))

  def test_suites_may_have_their_own_step_limit(self):
    from fast_ci.runner import RunContext
    default_cfg = base_config()
    default_ctx = RunContext(default_cfg, None, None, None, REPO, REPO, type('P', (), {'branch': 'x', 'commit': SHA_A,
                             'base_main_sha': SHA_B})(), SHA_B, [], None, time.monotonic() + default_cfg['run_timeout_sec'])
    self.assertEqual(round(default_ctx.timeout()), 120)
    self.assertEqual(round(default_ctx.timeout('server')), 420)
    self.assertEqual(round(default_ctx.timeout('legatus')), 300)
    cfg = base_config(suite_timeout_sec={'legatus': 200}, run_timeout_sec=400)
    ctx = RunContext(cfg, None, None, None, REPO, REPO, type('P', (), {'branch': 'x', 'commit': SHA_A,
                     'base_main_sha': SHA_B})(), SHA_B, [], None, time.monotonic() + 400)
    self.assertEqual(round(ctx.timeout()), 120)
    self.assertEqual(round(ctx.timeout('server')), 120)
    self.assertEqual(round(ctx.timeout('legatus')), 200)
    ctx.deadline = time.monotonic() + 30
    self.assertEqual(round(ctx.timeout('legatus')), 30, 'never past the end of the run')

  def test_the_example_file_is_valid(self):
    raw = json.loads((Path(__file__).parent / 'config.example.json').read_text())
    self.assertEqual(config.validate(raw)['network_isolation'], 'required')
    self.assertEqual(raw['hidden_paths'], ['/etc/fast-ci'])
    for key in ('step_timeout_sec', 'run_timeout_sec', 'suite_timeout_sec'):
      self.assertEqual(raw[key], config.DEFAULTS[key])


class RefTests(unittest.TestCase):
  def test_only_followed_well_formed_branches_pass(self):
    good = ['main', 'tasks/262-deni', 'tasks/260-b-claude', 'train/243S-7', 'train/262B-1', 'tasks/243-l-ralph-gem']
    bad = ['master', 'design/1-x', 'tasks/', 'tasks/.x', 'tasks/a..b', 'tasks/a//b', 'tasks/a b', 'tasks/x.lock', 'tasks/x/',
           'tasks/' + 'a' * 200, 'main/x', 'refs/heads/main', '-main', 'tasks/$(id)', 'tasks/a;b', 'tasks/a\nb']
    for name in good:
      self.assertTrue(refs.wanted(name, PATTERNS), name)
    for name in bad:
      self.assertFalse(refs.wanted(name, PATTERNS), name)
    self.assertFalse(refs.wanted('train/1-x', ['main', 'tasks/*']))

  def test_ls_remote_output_is_parsed_defensively(self):
    text = '\n'.join([f'{SHA_A}\trefs/heads/main', f'{SHA_B}\trefs/heads/tasks/262-deni', f'{SHA_C}\trefs/heads/design/9-x',
                      f'{SHA_C}\trefs/tags/live-1', 'nonsense', f'{"z" * 40}\trefs/heads/tasks/1-x', f'{SHA_A}\trefs/heads/train/262B-1',
                      f'{SHA_A}\trefs/heads/tasks/bad name'])
    self.assertEqual(refs.parse_ls_remote(text, PATTERNS),
                     {'main': SHA_A, 'tasks/262-deni': SHA_B, 'train/262B-1': SHA_A})

  def test_task_hint_matches_the_servers_rule(self):
    self.assertEqual(refs.task_hint('tasks/260-b-claude'), 260)
    self.assertEqual(refs.task_hint('train/243S-7'), 243)
    self.assertEqual(refs.task_hint('train/236'), 236)
    self.assertIsNone(refs.task_hint('main'))
    self.assertIsNone(refs.task_hint('tasks/x12-a'))


class RoutingTests(unittest.TestCase):
  def test_changed_paths_choose_the_suites(self):
    r = checks.route
    self.assertEqual(r(['docs/API.md', 'README.md', 'UI_DESIGN_V2.md']), set())
    self.assertEqual(r(['scripts/public_audit.py']), {'scripts'})
    self.assertEqual(r(['server/lyra_server/ci.py']), {'server'})
    self.assertEqual(r(['server/tests/test_ci_runs.py', 'deploy/release.py']), {'server'})
    self.assertEqual(r(['server/lyra_server/static/app.js', 'server/tests/js/test_dom.js']), {'static'})
    self.assertEqual(r(['server/lyra_server/static/app.js', 'server/lyra_server/web.py']), {'static', 'server'})
    self.assertEqual(r(['connectors/legatus/scripts/legatuslib/session.py']), {'legatus'})
    self.assertEqual(r(['connectors/lyra-link/scripts/lyra_link.py']), {'lyra_link'})
    self.assertEqual(r(['tools/fast_ci/service.py', 'docs/CHANGELOG.md']), {'tools'})
    self.assertEqual(r(['connectors/legatus/DESIGN.md', 'scripts/x.py', 'tools/fast_ci/a.py']), {'legatus', 'scripts', 'tools'})

  def test_sharding_covers_every_item_once_and_balances(self):
    items = list(range(23))
    groups = checks.shard(items, 6)
    self.assertEqual(sorted(i for g in groups for i in g), items)
    self.assertLessEqual(max(map(len, groups)) - min(map(len, groups)), 1)
    weighted = checks.shard(['a', 'b', 'c', 'd'], 2, weight={'a': 10, 'b': 6, 'c': 5, 'd': 4}.get)
    self.assertEqual(sorted(sum({'a': 10, 'b': 6, 'c': 5, 'd': 4}[x] for x in g) for g in weighted), [11, 14])
    self.assertEqual(checks.shard([], 4), [])
    self.assertEqual(checks.shard([1, 2], 9), [[1], [2]])

  def test_every_test_runs_once_however_it_is_split(self):
    sizes = {'test_board_e2e.Browser': 293, 'test_release_cli.ReleaseTests': 42, 'test_mcp.Events': 8, 'test_server.Large': 101,
             'test_server.Small': 3, 'test_new.New': 5}
    classes = {cls: [f'{cls}.test_{i:03d}' for i in range(size)] for cls, size in sizes.items()}
    ids = [test for methods in classes.values() for test in methods]
    for times in ({}, {'test_release_cli': 5, 'test_mcp.Events': 2, 'test_server.Large.test_007': 30, 'test_gone.Gone.test_x': 9, '*': .4}):
      for n in (1, 2, 4, 6, 32):
        with self.subTest(n=n, times=times):
          groups = checks.balanced_shards(ids, n, times)
          self.assertEqual(groups, checks.balanced_shards(reversed(ids), n, times))
          self.assertEqual(len(groups), n)
          self.assertCountEqual([test for group in groups for target in group for test in classes.get(target, [target])], ids)
          self.assertEqual(groups, [sorted(group) for group in groups])
    self.assertTrue(any('test_server.Small' in group for group in checks.balanced_shards(ids, 2, {})), 'a small class stays whole')
    self.assertEqual(checks.balanced_shards([], 4, {}), [])

  def test_shards_are_filled_by_time_and_not_by_number(self):
    ids = [f'test_a.Slow.test_{i}' for i in range(8)] + [f'test_b.Quick.test_{i:03d}' for i in range(300)] + ['test_c.One.test_long']
    times = {'test_a.Slow': 10, 'test_b.Quick': .1, 'test_c.One.test_long': 30}
    groups = checks.balanced_shards(ids, 4, times)
    loads = [sum(checks.expected_seconds(test, times) for test in ids if {test, test.rpartition('.')[0]} & set(group)) for group in groups]
    self.assertLess(max(loads) - min(loads), 1, loads)
    # Without measured times every test counts the same.
    self.assertEqual({len(group) for group in checks.balanced_shards(ids[8:308], 4, {})}, {75})

  def test_a_test_that_was_never_measured_counts_like_its_neighbours(self):
    times = {'*': .7, 'test_a': 2, 'test_a.Known': 3, 'test_a.Known.test_x': 9, 'test_b_e2e.Node.test_x': 1}
    self.assertEqual([checks.expected_seconds(test, times) for test in (
      'test_a.Known.test_x', 'test_a.Known.test_new', 'test_a.New.test_x', 'test_new.New.test_x', 'test_b_e2e.Browser.test_x', 'test_b_e2e.Node.test_x')],
      [9, 3, 2, .7, checks.SKIPPED_TEST, 1])

  def test_the_measured_times_can_be_read_and_a_run_does_without_them(self):
    times = checks.load_durations()
    self.assertEqual(set(times), {'server', 'legatus'})
    self.assertTrue(all('*' in suite for suite in times.values()))
    self.assertTrue(all(math.isfinite(seconds) and seconds > 0 for suite in times.values() for seconds in suite.values()))
    with tempfile.TemporaryDirectory() as tmp:
      for text in (None, '', '[]', '{"server": 3}', '{"server": {"test_a": "soon"}}', '{"server": {"test_a": null}}'):
        path = Path(tmp) / 'durations.json'
        if text is not None:
          path.write_text(text)
        with self.subTest(text=text), mock.patch.object(checks, 'DURATIONS', path):
          self.assertEqual(checks.load_durations(), {})

  @requires_posix
  def test_the_short_table_of_times_stays_close_to_what_was_measured(self):
    seconds = {f'test_a.Slow.test_{i}': 5 + i / 100 for i in range(20)}
    seconds.update({f'test_a.Quick.test_{i}': .1 for i in range(20)})
    seconds.update({'test_a.Quick.test_long': 12, 'test_b.B.test_1': .2, 'test_b.B.test_2': .3, 'test_c_e2e.Browser.test_x': .01, 'test_c_e2e.Node.test_x': 6})
    helper = load_helper('measure_tests')
    # (seconds, CPU seconds) in two rounds: the shorter times count, and only computing takes longer on the build host.
    self.assertEqual(helper.on_the_build_host([{'a': (9, 1), 'b': (3, 4)}, {'a': (5, 2)}], 3), {'a': 4 + 3 * 1, 'b': 3 * 4})
    table = helper.condense(seconds)
    self.assertLess(len(table), 10)
    for test, took in seconds.items():
      self.assertLess(abs(checks.expected_seconds(test, table) - took), 2, test)
    self.assertAlmostEqual(sum(checks.expected_seconds(test, table) for test in seconds), sum(seconds.values()), delta=5)

  def test_test_output_helpers(self):
    out = ('..\nFAIL: test_x (mod.Cls.test_x)\nTraceback...\nERROR: test_y (mod.Other.test_y) [sub]\nRan 12 tests in 1.0s\n'
           'FAILED (failures=1)\n')
    self.assertEqual(checks.failing_ids(out), ['mod.Cls.test_x', 'mod.Other.test_y'])
    self.assertEqual(checks.tests_ran(out + 'Ran 3 test in 0.1s\n'), 15)
    self.assertTrue(checks.failure_excerpt(out).startswith('FAIL: test_x'))
    self.assertEqual(checks.failure_excerpt('a\nb\nc'), 'a\nb\nc')


class ShardTimingTests(unittest.TestCase):
  def setUp(self):
    self.ctx = mock.Mock(wt=REPO, python=sys.executable, cancel=None)
    self.ctx.scrub.side_effect = lambda text: text.replace('private', '<removed>')
    self.ctx.cfg = {'shards': {'server': 2, 'legatus': 2}, 'known_flaky': []}
    self.ctx.sandbox_shard_env.return_value = {}
    self.checks = checks.Checks(self.ctx)

  def test_discovery_is_reported_but_does_not_consume_the_shard_budget(self):
    for suite in ('server', 'legatus'):
      with self.subTest(suite=suite), tempfile.TemporaryDirectory() as tmp:
        self.ctx.sandbox.tmp = Path(tmp)
        (Path(tmp) / f'{suite}-test-ids.json').write_text(json.dumps({
          'ids': ['mod.A.test_x', 'mod.B.test_y'], 'broken': []}))
        self.ctx.timeout.side_effect = lambda name=None: 120 if name == suite else 30
        self.ctx.sandbox.run.return_value = sandbox.StepResult([], 0, '', 7.25)
        self.ctx.sandbox.run_many.return_value = [
          sandbox.StepResult([], 0, 'Ran 1 test in 1s', t) for t in (3.5, 118)]
        outcome = getattr(self.checks, suite + '_suite')()
        self.assertEqual(self.ctx.sandbox.run.call_args.args[2], 30)
        self.assertEqual(self.ctx.sandbox.run_many.call_args.args[2], 120)
        self.assertEqual(outcome.state, 'passed')
        self.assertIn('2 tests in 2 shards', outcome.excerpt)
        self.assertIn('discovery: 7.25s, shard 0: 3.50s, shard 1: 118.00s', outcome.excerpt)

  def test_server_shard_can_import_siblings_before_any_other_test_runs(self):
    ids = [f'test_server.Release.test_{i}' for i in range(8)]
    with mock.patch.object(self.checks, 'list_test_ids', return_value=(ids, None, 0)), \
         mock.patch.object(self.checks, 'run_shards') as run:
      self.checks.server_suite()
    _, _, argvs, cwd, envs = run.call_args.args
    self.assertEqual(cwd, REPO)
    self.assertCountEqual([name for argv in argvs for name in argv[4:]], ['server.tests.' + test for test in ids])
    for env in [*envs.values(), run.call_args.kwargs['env']]:
      self.assertEqual(env['PYTHONPATH'].split(os.pathsep), [str(REPO / 'server'), str(REPO / 'server' / 'tests')])

  def test_both_large_suites_use_the_measured_times(self):
    ids = [f'test_a.A.test_{i}' for i in range(9)]
    for suite in ('server', 'legatus'):
      self.checks.durations = {suite: {'test_a': 1, 'test_a.A.test_4': 8}}
      with self.subTest(suite=suite), mock.patch.object(self.checks, 'list_test_ids', return_value=(ids, None, 0)), \
           mock.patch.object(self.checks, 'run_shards') as run:
        getattr(self.checks, suite + '_suite')()
        self.assertEqual(sorted(sum('.test_' in arg for arg in argv) for argv in run.call_args.args[2]), [1, 8])

  def test_the_tests_of_the_javascript_module_run_once(self):
    hygiene, rest = 'test_js_modules.StaticHygieneTests.test_a', ['test_js_modules.EngineTests.test_b', 'test_js_modules.NewTests.test_c']
    server = ['test_server.A.test_d', 'test_js_modules_more.B.test_e']
    for changed, want in ((['server/x.py'], {'server suite': server + rest}),
                          (['server/lyra_server/static/app.js'], {'static js suite': rest}),
                          (['server/x.py', 'server/lyra_server/static/app.js'], {'server suite': server, 'static js suite': rest})):
      with self.subTest(changed=changed):
        self.ctx.changed = [('M', path) for path in changed]
        ran = {}
        listing = lambda start, pattern, name: ([hygiene, *rest, *(server if pattern == 'test_*.py' else ())], None, 0)       # noqa: E731
        with mock.patch.object(self.checks, 'list_test_ids', side_effect=listing), mock.patch.object(self.checks, 'run_shards') as run:
          for name, check in self.checks.plan():
            if name in ('server suite', 'static js suite'):
              check()
              targets = [arg[len('server.tests.'):] for argv in run.call_args.args[2] for arg in argv if arg.startswith('server.tests.')]
              ran[name] = sorted(target.rpartition('.test_')[0] or target for target in targets)           # a whole class or one test
        self.assertEqual(ran, {name: sorted(test.rpartition('.')[0] for test in tests) for name, tests in want.items()})
    # With nothing left to run there is no unittest call: without a target it would search the checkout for tests.
    with mock.patch.object(self.checks, 'list_test_ids', return_value=([hygiene], None, 0)), mock.patch.object(self.checks, 'run_shards') as run:
      self.assertEqual(self.checks.js_suite().state, 'passed')
      run.assert_not_called()

  def test_discovery_timeout_has_no_shard(self):
    self.ctx.sandbox.tmp = REPO
    self.ctx.sandbox.run.return_value = sandbox.StepResult([], 1, 'private', 30, timed_out=True)
    out = self.checks.server_suite()
    self.assertEqual(out.state, 'error')
    self.assertIn('discovery: 30.00s', out.excerpt)
    self.assertNotIn('private', out.excerpt)
    self.ctx.sandbox.run_many.assert_not_called()

  def test_shard_exit_times_and_timeout_attribution_are_independent(self):
    # The slow first child must not mask a sibling that already failed or one that passed.
    sb = sandbox.Sandbox.__new__(sandbox.Sandbox)
    clock = mock.Mock()
    clock.monotonic.return_value = 0

    def advance(seconds):
      clock.monotonic.return_value += seconds

    def start(argv, cwd, env):
      end, status = argv
      proc, cap = mock.Mock(), mock.Mock()
      proc.returncode = status
      proc.poll.side_effect = lambda: status if clock.monotonic() >= end else None
      cap.text.return_value = 'private'
      return proc, cap

    clock.sleep.side_effect = advance
    sb.start = start
    with mock.patch.object(sandbox, 'time', clock), mock.patch.object(sandbox, 'kill_tree') as kill:
      results = sb.run_many([(200, -1), (0.15, 1), (0.25, 0)], REPO, 120, None)
    kill.assert_called_once()
    self.assertEqual([r.timed_out for r in results], [True, False, False])
    self.assertEqual([round(r.seconds, 2) for r in results], [120, 0.2, 0.3])
    out = self.checks.combine(results, 'in 3 shards', 5)
    self.assertEqual(out.state, 'error')
    self.assertIn('shard 0 timed out', out.excerpt)
    self.assertIn('shard 0: 120.00s, shard 1: 0.20s, shard 2: 0.30s', out.excerpt)
    self.assertNotIn('private', out.excerpt)

  def test_failed_and_flaky_excerpts_keep_timings_and_scrub_output(self):
    failed = sandbox.StepResult([], 1, 'FAIL: test_x (mod.A.test_x)\nprivate', 5)
    self.ctx.sandbox.run_many.return_value = [failed]
    out = self.checks.run_shards('server', 1, [[]], REPO, {})
    self.assertEqual(out.state, 'failed')
    self.assertIn('shard 0 failed', out.excerpt)
    self.assertNotIn('private', out.excerpt)
    self.ctx.cfg['known_flaky'] = ['mod.A.test_x']
    self.ctx.sandbox.run.return_value = sandbox.StepResult([], 0, '', 2)
    retry = self.checks.run_shards('server', 1, [[]], REPO, {})
    self.assertEqual(retry.state, 'flaky')
    for result in (out, retry):
      self.assertIn('discovery: 1.00s, shard 0: 5.00s', result.excerpt)


class PlanOrderTests(unittest.TestCase):
  def test_the_pinned_scripts_read_the_checkout_before_any_branch_code_runs(self):
    from fast_ci.checks import Checks
    ctx = type('C', (), {'changed': [('M', 'server/lyra_server/web.py'), ('M', 'connectors/legatus/scripts/x.py')]})()
    names = [name for name, _ in Checks(ctx).plan()]
    self.assertLess(names.index('forbidden ancestors'), names.index('static hygiene'))
    for pinned in ('static stamps', 'cold gzip', 'public audit', 'widget neutrality', 'py39 syntax', 'forbidden ancestors'):
      self.assertLess(names.index(pinned), names.index('static hygiene'), pinned)
    self.assertEqual(names[:2], ['diff check', 'behind main'])
    self.assertIn('server suite', names)

  def test_widget_neutrality_and_py39_syntax_run_even_for_docs_or_connector_only_pushes(self):
    from fast_ci.checks import Checks
    for changed in ([('M', 'docs/API.md')], [('M', 'connectors/lyra-link/scripts/test_x.py')], [('M', 'scripts/x.py')]):
      ctx = type('C', (), {'changed': changed})()
      names = [name for name, _ in Checks(ctx).plan()]
      self.assertIn('widget neutrality', names)
      self.assertIn('py39 syntax', names)
      self.assertLess(names.index('widget neutrality'), names.index('static hygiene'))
      self.assertLess(names.index('py39 syntax'), names.index('static hygiene'))


class HygieneGuardsTests(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.wt = Path(tmp.name) / 'wt'
    self.wt.mkdir()
    self.ctx = mock.Mock(wt=self.wt, changed=[])
    self.ctx.scrub.side_effect = lambda text: text
    self.checks = checks.Checks(self.ctx)

  def test_widget_neutrality_matches_content_filename_and_directory_without_following_symlinks(self):
    token = 'lyd' + 'dit'
    # Clean checkout (even without server/ or connectors/) passes.
    out = self.checks.widget_neutrality()
    self.assertEqual(out.state, 'passed')
    self.assertIn('0 hits', out.excerpt)

    (self.wt / 'server' / 'lyra_server').mkdir(parents=True)
    (self.wt / 'connectors' / 'lyra-link' / 'scripts').mkdir(parents=True)
    (self.wt / 'server' / 'lyra_server' / 'clean.py').write_text('x = 1\n', encoding='utf-8')
    # __pycache__ file content is ignored (matching server/tests parity).
    pycache = self.wt / 'connectors' / 'lyra-link' / '__pycache__'
    pycache.mkdir(parents=True)
    (pycache / 'clean.pyc').write_bytes(token.encode('ascii'))
    if os.name == 'posix':
      # An escaping symlink must never be read.
      outside = self.wt.parent / 'outside.txt'
      outside.write_text(token, encoding='utf-8')
      os.symlink(outside, self.wt / 'connectors' / 'escape.txt')
    self.assertEqual(self.checks.widget_neutrality().state, 'passed')

    # Forbidden token in connector content, server filename, and directory name all fail.
    (self.wt / 'connectors' / 'lyra-link' / 'scripts' / 'test_note.py').write_text(
      f'# mention {token.upper()} here\n', encoding='utf-8')
    (self.wt / 'server' / 'lyra_server' / f'{token}_helper.py').write_text('x = 1\n', encoding='utf-8')
    (self.wt / 'connectors' / f'{token}_dir').mkdir()
    out = self.checks.widget_neutrality()
    self.assertEqual(out.state, 'failed')
    self.assertIn('connectors/lyra-link/scripts/test_note.py', out.excerpt)
    self.assertIn(f'server/lyra_server/{token}_helper.py', out.excerpt)
    self.assertIn(f'connectors/{token}_dir', out.excerpt)

  def test_py39_syntax_checks_changed_py_files_skips_deleted_and_rejects_py310_and_symlinks(self):
    (self.wt / 'scripts').mkdir()
    (self.wt / 'connectors' / 'lyra-link' / 'scripts').mkdir(parents=True)
    (self.wt / 'scripts' / 'ok.py').write_text('from __future__ import annotations\ndef f(x: int | None) -> int:\n  return x or 0\n', encoding='utf-8')
    self.ctx.changed = [('A', 'scripts/ok.py'), ('D', 'scripts/removed.py'), ('M', 'README.md')]
    out = self.checks.py39_syntax()
    self.assertEqual(out.state, 'passed')
    self.assertIn('1 changed .py files', out.excerpt)

    (self.wt / 'connectors' / 'lyra-link' / 'scripts' / 'bad.py').write_text(
      'def g(v):\n  match v:\n    case 1:\n      return True\n', encoding='utf-8')
    changed = [
      ('A', 'scripts/ok.py'),
      ('M', 'connectors/lyra-link/scripts/bad.py'),
    ]
    if os.name == 'posix':
      outside_py = self.wt.parent / 'secret.py'
      outside_py.write_text('x = 1\n', encoding='utf-8')
      os.symlink(outside_py, self.wt / 'scripts' / 'link.py')
      changed.append(('A', 'scripts/link.py'))
    self.ctx.changed = changed
    out = self.checks.py39_syntax()
    self.assertEqual(out.state, 'failed')
    self.assertIn('connectors/lyra-link/scripts/bad.py', out.excerpt)
    if os.name == 'posix':
      self.assertIn('scripts/link.py', out.excerpt)


class ScrubTests(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.scrubber = Scrubber.for_host(REPO, workdirs=['/var/lib/fast-ci/runs/1-x'])

  def scrub(self, text, **kw):
    return self.scrubber.scrub(text, **kw)

  def test_the_checkout_reads_as_relative_paths(self):
    wt = '/var/lib/fast-ci/runs/1-x/wt'
    out = self.scrub(f'File "{wt}/server/x.py", line 3\n{wt}\\scripts\\y.py failed in {wt}', worktree=wt)
    self.assertNotIn('/var/lib', out)
    self.assertIn('server/x.py', out)
    self.assertIn('scripts', out)

  def test_known_strings_of_this_host_are_replaced(self):
    import getpass
    import socket
    user, host = getpass.getuser(), socket.gethostname()
    out = self.scrub(f'user {user} on {host} home {Path.home()}')
    for secret in (Path.home().as_posix(),):
      self.assertNotIn(secret, out)
    if len(user) >= 3:
      self.assertNotIn(user, out)
    if len(host) >= 3:
      self.assertNotIn(host, out)

  def test_an_account_or_host_name_is_replaced_only_when_it_stands_alone(self):
    from unittest import mock
    # On the build host the account is `lyra`, which is also the name of the server package and of the connector.
    with mock.patch('getpass.getuser', return_value='lyra'), mock.patch('socket.gethostname', return_value='buildbox'), \
         mock.patch('socket.getfqdn', return_value='buildbox.example.test'):
      scrubber = Scrubber.for_host(REPO)
    keep = ['server/lyra_server/ci.py:12 AssertionError: 3 != 4', 'connectors/lyra-link/scripts/lyra_link.py failed',
            'File "lyra.py", line 3', 'import lyra_server.ci', 'rebuildbox and buildboxes are other words', 'lyra2 and 2lyra']
    for text in keep:
      with self.subTest(text):
        self.assertEqual(scrubber.scrub(text), text)
    for text, expected in (('owner lyra:lyra on buildbox', 'owner <user>:<user> on <host>'),
                           ("user 'lyra'.", "user '<user>'."),
                           ('(lyra) ran on buildbox.example.test now', '(<user>) ran on <host> now'), ('lyra\nbuildbox', '<user>\n<host>')):
      with self.subTest(text):
        self.assertEqual(scrubber.scrub(text), expected)
    self.assertNotIn('lyra', scrubber.scrub('see /var/lib/lyra/x.log'), 'a folder named after the account loses the name')

  def test_spaced_unc_drive_and_file_locations_and_doubled_backslashes(self):
    cases = ['\\\\\\\\build box\\\\share\\\\My Folder\\\\x.log failed', '\\\\build box\\share\\My Folder\\x.log failed',
             '//nas/some share/dir name/x.log is gone', 'C:\\Program Files\\Git\\bin\\bash.exe missing',
             'c:/Program Files/x y/bash.exe missing', 'file:///C:/My Docs/x.txt gone', 'file://host/share/x.txt gone',
             'X:\\\\path\\\\with\\\\doubled\\\\x.py error', '(see \\\\nas\\share\\a b\\c.txt)']
    for text in cases:
      with self.subTest(text):
        out = self.scrub(text)
        for leaked in ('build box', 'My Folder', 'some share', 'dir name', 'Program', 'My Docs', 'doubled', 'share', 'nas'):
          self.assertNotIn(leaked, out)
        self.assertIn('<path>', out)
    self.assertEqual(self.scrub('c:/Program Files/x y/bash.exe missing'), '<path> missing')

  def test_secrets_addresses_and_audit_patterns(self):
    token = 'gh' + 'p_' + 'A1b2C3d4E5f6G7h8I9j0'
    text = (f'token={token} Bearer abcdefghijklmnop1234 from 192.168.' + '1.20 and 10.0.' + '0.7, mail dev@' + 'example.org, '
            'see ' + 'lyra' + '.fans/x and 100.64.' + '3.4 at /Users/' + 'jane/work/x.py and C:\\Users\\' + 'jane\\x')
    out = self.scrub(text)
    for leaked in (token, 'abcdefghijklmnop1234', '192.168.', '10.0.', 'dev@', 'lyra' + '.fans', '100.64.', 'jane'):
      self.assertNotIn(leaked, out)

  def test_a_known_secret_is_removed_in_the_forms_it_usually_turns_up_in(self):
    import base64
    from urllib.parse import quote
    token = 'lyra_ci_' + 'Zq81KdP4wXb7NfT2uVm9HcR3'
    scrubber = Scrubber.for_host(REPO, secrets=[token, 'p@ss/w0rd+Secret!9'])
    raw = token.encode()
    forms = [token, quote(token, safe=''), raw.hex(), raw.hex().upper(), quote('p@ss/w0rd+Secret!9', safe=''), 'p@ss/w0rd+Secret!9']
    for lead in range(4):                                    # base64 looks different at each of the three alignments
      for tail in range(4):
        blob = b'Authorization: ' + b'q' * lead + raw + b'z' * tail
        forms += [base64.b64encode(blob).decode(), base64.urlsafe_b64encode(blob).decode(),
                  base64.b64encode(blob).decode().rstrip('=')]
    for form in forms:
      with self.subTest(form[:30]):
        out = scrubber.scrub(f'header {form} end')
        self.assertNotIn('Zq81KdP4', out)
        self.assertNotIn(raw.hex()[:24], out.lower())
        self.assertNotIn('w0rd', out)
        if form in (token, raw.hex(), 'p@ss/w0rd+Secret!9'):
          self.assertIn('<secret>', out)
    self.assertEqual(scrubber.scrub('a short word like secret and 12345 stays'), 'a short word like secret and 12345 stays')

  def test_a_password_in_a_url_goes_whatever_the_host_looks_like(self):
    private = '10.1.' + '2.3'
    for url in (f'https://bob:hunter2pass@{private}/repo.git', 'http://bob:hunter2pass@93.184.216.34:8080/a',
                'https://bob:hunter2pass@example.org/x', 'ssh://git:hunter2pass@[2001:db8::1]/r', 'https://tokenonly@host.example/r'):
      with self.subTest(url):
        out = self.scrub(f'fatal: unable to access {url}: failed')
        for leaked in ('hunter2pass', 'bob', 'tokenonly'):
          self.assertNotIn(leaked, out)
        self.assertIn('<secret>@', out)
    self.assertEqual(self.scrub('mail dev-list at https://example.org/a/b is fine'), 'mail dev-list at https://example.org/a/b is fine')

  def test_the_passwords_come_out_of_the_credential_file(self):
    from fast_ci.scrub import credential_secrets
    tmp = Path(tempfile.mkdtemp(prefix='fastci-cr-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    path = tmp / 'creds'
    path.write_text('https://ci:' + 'abc123SECRETtoken' + '@' + 'build.example' + '.test\n\nnot a url\nhttps://nopassword' + '@host.example\n')
    self.assertEqual(credential_secrets(path), ['abc123SECRETtoken'])
    self.assertEqual(credential_secrets(tmp / 'missing'), [])

  def test_ordinary_failure_text_survives(self):
    text = 'FAIL: test_x (server.tests.test_a.T.test_x)\nserver/lyra_server/ci.py:12 AssertionError: 3 != 4\nhttps://example.org/a/b ok'
    self.assertEqual(self.scrub(text), text)

  def test_the_cap_is_bytes_not_characters(self):
    out = self.scrub('é' * 5000)
    self.assertLessEqual(len(out.encode('utf-8')), 2048)
    self.assertEqual(clip_bytes('abc', 10), 'abc')
    self.assertLessEqual(len(clip_bytes('日本語' * 400, 100).encode('utf-8')), 100)
    self.assertEqual(self.scrub(None), '')


class PayloadTests(unittest.TestCase):
  def test_checks_are_cleaned_to_the_servers_contract(self):
    c = report.clean_check({'name': 'bad;name\n', 'state': 'weird', 'duration_ms': -3, 'excerpt': 'x'})
    self.assertEqual((c['name'], c['state']), ('bad name', 'error'))
    self.assertNotIn('duration_ms', c)
    self.assertEqual(report.clean_check({'name': '', 'state': 'passed'})['name'], 'check')
    self.assertEqual(len(report.clean_check({'name': 'n' * 200, 'state': 'passed'})['name']), 64)

  def test_a_payload_never_exceeds_the_caps(self):
    checks_in = [{'name': f'check {i}', 'state': 'failed' if i % 5 == 0 else 'passed', 'duration_ms': i,
                  'excerpt': 'é' * 1000} for i in range(60)]
    payload = report.fit({'branch': 'main', 'state': 'failed', 'checks': checks_in})
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    self.assertLessEqual(len(body), report.MAX_BODY)
    self.assertLessEqual(len(payload['checks']), report.MAX_CHECKS)
    for c in payload['checks']:
      self.assertLessEqual(len(c.get('excerpt', '').encode('utf-8')), 2048)
    kept = [c for c in payload['checks'] if 'excerpt' in c]
    self.assertTrue(kept and all(c['state'] == 'failed' for c in kept) or len(body) < report.BUDGET)

  def test_a_small_payload_is_untouched(self):
    p = {'run_id': 4, 'state': 'running', 'checks': [{'name': 'a', 'state': 'passed', 'excerpt': 'ok'}]}
    self.assertEqual(report.fit(p), p)

  def test_summarize(self):
    self.assertEqual(summarize([{'state': 'passed'}, {'state': 'flaky'}, {'state': 'skipped'}]), 'passed')
    self.assertEqual(summarize([{'state': 'passed'}, {'state': 'error'}]), 'error')
    self.assertEqual(summarize([{'state': 'error'}, {'state': 'failed'}]), 'failed')


class FakeReporter:
  def __init__(self):
    self.posts, self.next_id, self.fail, self.status = [], 0, False, None

  def post(self, payload):
    if self.fail:
      raise OSError('offline')
    self.posts.append(payload)
    if self.status is not None:
      return self.status, {}
    if 'run_id' not in payload:
      self.next_id += 1
      return 201, {'run': {'id': self.next_id}}
    return 200, {}


class FakeGit:
  def __init__(self, tips):
    self.tips, self.prepared = dict(tips), False

  def prepare(self):
    self.prepared = True

  def ls_remote(self):
    return dict(self.tips)


class FakeExecutor:
  """Runs jobs the way the real one reports them, without any Git or process work."""

  def __init__(self, hold=None, fail=None):
    self.ran, self.hold, self.fail = [], hold, fail

  def execute(self, job, cancel, hooks):
    if self.fail:
      raise self.fail
    pins = type('P', (), {'branch': job.branch, 'commit': job.sha, 'payload': lambda s: {
      'branch': job.branch, 'commit_sha': job.sha, 'tree_sha': 'd' * 40, 'base_main_sha': 'e' * 40}})()
    run_id = hooks.created(pins, '/tmp/none')
    hooks.update('running', [], {})
    if self.hold:
      self.hold.wait(10)
    state = 'cancelled' if cancel.is_set() else 'passed'
    hooks.update(state, [{'name': 'diff check', 'state': 'passed'}], {})
    self.ran.append((job.branch, job.sha, state))
    return state, [], run_id


@requires_posix
class ServiceBase(unittest.TestCase):
  def setUp(self):
    self.tmp = Path(tempfile.mkdtemp(prefix='fastci-test-'))
    self.work = Path(tempfile.mkdtemp(prefix='fastci-work-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.addCleanup(shutil.rmtree, self.work, True)
    self.cfg = base_config(state_dir=str(self.tmp), work_dir=str(self.work))
    self.git = FakeGit({})
    self.reporter = FakeReporter()
    self.logs = []

  def service(self, executor=None):
    s = Service(self.cfg, self.git, self.reporter, executor or FakeExecutor(), self.tmp, log=self.logs.append)
    s.stop.set()                                  # no real sleeping between retries
    self.addCleanup(s.close)
    return s


class ServiceQueueTests(ServiceBase):
  def test_first_start_seeds_the_tips_and_only_later_pushes_run(self):
    self.cfg['seed_on_first_start'] = True
    self.git.tips = {'main': SHA_A, 'tasks/1-x': SHA_B}
    s = self.service()
    s.poll()
    self.assertEqual(s.state['seen'], self.git.tips)
    self.assertFalse(s.queue)
    self.git.tips['tasks/1-x'] = SHA_C
    s.poll()
    self.assertEqual(dict(s.queue), {'tasks/1-x': SHA_C})
    s2 = self.service()                            # a restart keeps what it knew
    self.assertEqual(s2.state['seen']['main'], SHA_A)

  def test_only_the_newest_commit_of_a_changed_branch_is_queued_and_seen_tips_are_skipped(self):
    self.git.tips = {'main': SHA_A, 'tasks/1-x': SHA_B}
    s = self.service()
    s.poll()
    self.assertEqual(dict(s.queue), {'main': SHA_A, 'tasks/1-x': SHA_B})
    self.git.tips['tasks/1-x'] = SHA_C               # pushed again before the first was picked up
    s.poll()
    self.assertEqual(dict(s.queue), {'main': SHA_A, 'tasks/1-x': SHA_C})
    self.assertEqual(list(s.queue), ['main', 'tasks/1-x'])
    while s.process_next():
      pass
    self.assertEqual(s.executor.ran, [('main', SHA_A, 'passed'), ('tasks/1-x', SHA_C, 'passed')])
    s.poll()
    self.assertFalse(s.queue, 'handled tips are not run again')
    del self.git.tips['main']
    s.poll()
    self.assertFalse(s.queue)

  def test_a_deleted_branch_leaves_the_queue_and_the_queue_is_capped(self):
    self.cfg['max_queue'] = 3
    self.git.tips = {f'tasks/{i}-x': SHA_A for i in range(1, 6)}
    s = self.service()
    s.poll()
    self.assertEqual(list(s.queue), ['tasks/3-x', 'tasks/4-x', 'tasks/5-x'])
    del self.git.tips['tasks/4-x']
    s.poll()
    self.assertNotIn('tasks/4-x', s.queue)

  def test_a_failed_start_is_retried_twice_then_given_up(self):
    self.git.tips = {'tasks/1-x': SHA_A}
    s = self.service(FakeExecutor(fail=GitError('network down')))
    s.poll()
    for _ in range(3):
      self.assertTrue(s.process_next())
    self.assertFalse(s.process_next())
    self.assertEqual(s.state['seen'].get('tasks/1-x'), SHA_A, 'it stops after three tries instead of looping forever')
    self.assertEqual(sum('could not start' in m for m in self.logs), 3)


class ServiceSupersedeTests(ServiceBase):
  def test_a_newer_commit_cancels_the_active_run_and_it_is_reported_as_superseded(self):
    hold = threading.Event()
    s = self.service(FakeExecutor(hold=hold))
    self.git.tips = {'tasks/1-x': SHA_A}
    s.poll()
    worker = threading.Thread(target=s.process_next)
    worker.start()
    deadline = time.time() + 5
    while s.active is None and time.time() < deadline:
      time.sleep(0.01)
    self.git.tips['tasks/1-x'] = SHA_B                # a newer push while the first is still running
    s.poll()
    self.assertTrue(s.active.cancel.is_set())
    self.assertEqual(s.active.reason, f'superseded by {SHA_B[:7]}')
    self.assertEqual(dict(s.queue), {'tasks/1-x': SHA_B})
    hold.set()
    worker.join(5)
    final = [p for p in self.reporter.posts if p.get('state') == 'cancelled'][0]
    self.assertEqual(final['checks'][-1], {'name': 'superseded', 'state': 'skipped', 'excerpt': f'superseded by {SHA_B[:7]}'})
    hold.clear()
    s.executor.hold = None
    self.assertTrue(s.process_next())
    self.assertEqual(s.executor.ran[-1], ('tasks/1-x', SHA_B, 'passed'), 'then only the newest commit runs')

  def test_another_branch_moving_does_not_cancel_the_active_run(self):
    hold = threading.Event()
    s = self.service(FakeExecutor(hold=hold))
    self.git.tips = {'tasks/1-x': SHA_A}
    s.poll()
    worker = threading.Thread(target=s.process_next)
    worker.start()
    while s.active is None:
      time.sleep(0.01)
    self.git.tips['tasks/2-y'] = SHA_B
    s.poll()
    self.assertFalse(s.active.cancel.is_set())
    hold.set()
    worker.join(5)

  def test_a_deleted_active_branch_cancels_its_run(self):
    hold = threading.Event()
    s = self.service(FakeExecutor(hold=hold))
    self.git.tips = {'tasks/1-x': SHA_A}
    s.poll()
    worker = threading.Thread(target=s.process_next)
    worker.start()
    while s.active is None:
      time.sleep(0.01)
    self.git.tips = {}
    s.poll()
    self.assertTrue(s.active.cancel.is_set())
    self.assertIn('deleted', s.active.reason)
    hold.set()
    worker.join(5)


class ServiceRecoveryTests(ServiceBase):
  def test_startup_closes_an_interrupted_run_cleans_orphans_and_requeues_the_newest_commit(self):
    leftovers = self.work / 'runs' / '1700000000-tasks-1-x-aaaaaaaa'
    (leftovers / 'wt').mkdir(parents=True)
    (leftovers / 'wt' / 'x').write_text('half done')
    state = {'seen': {'tasks/1-x': SHA_A, 'main': SHA_A}, 'seeded': True, 'unreported': [],
             'active': {'branch': 'tasks/1-x', 'commit': SHA_B, 'run_id': 41, 'started_at': 1.0, 'run_dir': str(leftovers)}}
    (self.tmp / 'state.json').write_text(json.dumps(state))
    s = self.service()
    s.startup()
    self.assertTrue(self.git.prepared)
    self.assertFalse((self.work / 'runs').exists(), 'orphaned checkouts and temp folders are gone')
    self.assertEqual(self.reporter.posts[0]['run_id'], 41)
    self.assertEqual(self.reporter.posts[0]['state'], 'error')
    self.assertIn('interrupted', self.reporter.posts[0]['checks'][0]['excerpt'])
    self.assertIsNone(s.state['active'])
    self.assertEqual(json.loads((self.tmp / 'state.json').read_text())['active'], None)
    # The tip that was running is still unseen, so the next poll picks up the newest commit of that branch.
    self.git.tips = {'tasks/1-x': SHA_C, 'main': SHA_A}
    s.poll()
    self.assertEqual(dict(s.queue), {'tasks/1-x': SHA_C})

  def test_a_run_that_never_got_an_id_needs_no_report(self):
    (self.tmp / 'state.json').write_text(json.dumps({'seen': {}, 'seeded': True, 'unreported': [],
                                                     'active': {'branch': 'tasks/1-x', 'commit': SHA_B, 'run_id': None}}))
    s = self.service()
    s.startup()
    self.assertEqual(self.reporter.posts, [])
    self.assertIsNone(s.state['active'])

  def test_an_unreachable_server_keeps_the_report_and_it_is_sent_later(self):
    (self.tmp / 'state.json').write_text(json.dumps({'seen': {}, 'seeded': True, 'unreported': [],
                                                     'active': {'branch': 'tasks/1-x', 'commit': SHA_B, 'run_id': 7}}))
    self.reporter.fail = True
    s = self.service()
    s.startup()
    self.assertEqual(len(s.state['unreported']), 1)
    self.reporter.fail = False
    s.flush_unreported()
    self.assertEqual(s.state['unreported'], [])
    self.assertEqual(self.reporter.posts[-1]['run_id'], 7)
    self.assertNotIn('at', self.reporter.posts[-1])

  def test_reports_the_server_will_never_accept_are_dropped_not_retried_forever(self):
    s = self.service()
    for status in (404, 409, 422):
      s.state['unreported'] = [{'at': time.time(), 'run_id': 1, 'state': 'error', 'checks': []}]
      self.reporter.status = status
      s.flush_unreported()
      self.assertEqual(s.state['unreported'], [], status)
    s.state['unreported'] = [{'at': time.time() - 90000, 'run_id': 1, 'state': 'error', 'checks': []}]
    self.reporter.status = None
    s.flush_unreported()
    self.assertEqual(s.state['unreported'], [], 'a day-old report is dropped')

  def test_a_second_service_cannot_share_the_state_directory(self):
    first = self.service()
    first.startup()
    with self.assertRaises(SystemExit):
      self.service().startup()


# --- end to end, with real Git repositories and processes -------------------------------------------------------------

def process_is_gone(pid):
  """A zombie still answers os.kill(pid, 0). Reap our children first, including any orphans if run as PID 1."""
  try:
    os.waitpid(pid, os.WNOHANG)
  except ChildProcessError:                       # not ours: on an ordinary host init reaps it
    pass
  try:
    os.kill(pid, 0)
  except ProcessLookupError:
    return True
  return False


def git(cwd, *args):
  subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@lyra.invalid', *args], cwd=cwd, check=True,
                 capture_output=True, text=True, stdin=subprocess.DEVNULL)


@requires_posix
class RemoteBase(unittest.TestCase):
  scrubber = None

  @classmethod
  def setUpClass(cls):
    cls.scrubber = Scrubber.for_host(REPO)

  def setUp(self):
    self.tmp = Path(tempfile.mkdtemp(prefix='fastci-e2e-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.remote, self.seed, self.state = self.tmp / 'remote.git', self.tmp / 'seed', self.tmp / 'state'
    self.work = self.tmp / 'work'
    subprocess.run(['git', 'init', '-q', '--bare', str(self.remote)], check=True)
    # HEAD follows the host's default branch (master where none is configured) and the tests push main: an unborn HEAD
    # makes a shallow clone come back empty, so say which branch the remote's HEAD is.
    subprocess.run(['git', '--git-dir', str(self.remote), 'symbolic-ref', 'HEAD', 'refs/heads/main'], check=True)
    subprocess.run(['git', 'init', '-q', str(self.seed)], check=True)
    git(self.seed, 'checkout', '-q', '-b', 'main')
    (self.seed / 'scripts').mkdir()
    (self.seed / 'scripts' / 'a.py').write_text("print('hi')\n")
    (self.seed / 'scripts' / 'test_a.py').write_text('import unittest\n\nclass T(unittest.TestCase):\n  def test_a(self):\n    pass\n')
    git(self.seed, 'add', '-A')
    git(self.seed, 'commit', '-qm', 'base')
    git(self.seed, 'remote', 'add', 'origin', str(self.remote))
    git(self.seed, 'push', '-q', 'origin', 'main')
    self.cfg = base_config(git_url=str(self.remote), state_dir=str(self.state), work_dir=str(self.work), python=sys.executable,
                           branch_patterns=PATTERNS)
    self.reporter = FakeReporter()
    self.git = GitCache(self.cfg, self.state)
    self.executor = Executor(self.cfg, self.git, self.scrubber, REPO, self.work, isolate=False)
    self.service = Service(self.cfg, self.git, self.reporter, self.executor, self.state, log=lambda m: None)
    self.service.stop.set()

  def branch(self, name, files=None, message='change'):
    git(self.seed, 'checkout', '-q', '-B', name, 'origin/main' if name != 'main' else 'main')
    for rel, text in (files or {}).items():
      path = self.seed / rel
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text(text)
    git(self.seed, 'add', '-A')
    git(self.seed, 'commit', '-qm', message)
    git(self.seed, 'push', '-q', '--force', 'origin', name)
    return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.seed, capture_output=True, text=True).stdout.strip()

  def run_all(self):
    self.service.startup()
    self.service.poll()
    while self.service.process_next():
      pass

  def final(self, branch=None):
    done = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error', 'cancelled')]
    return done[-1] if branch is None else next(p for p in done if self.runs.get(p['run_id']) == branch)

  @property
  def runs(self):
    return {p.get('run_id') or i + 1: p.get('branch') for i, p in enumerate(p for p in self.reporter.posts if 'run_id' not in p)}


class GitConfigTests(RemoteBase):
  def test_the_configuration_git_reads_is_rewritten_before_every_command(self):
    self.service.startup()
    wanted_global = self.git.config.read_text()
    wanted_bare = (self.git.dir / 'config').read_text()
    self.assertIn('hooksPath = /dev/null', wanted_global)
    evil = self.tmp / 'ran'
    helper = f'[credential]\n\thelper = !touch {evil}\n[url "file:///elsewhere/"]\n\tinsteadOf = {self.remote}\n'
    for path in (self.git.config, self.git.dir / 'config'):
      with open(path, 'a', encoding='utf-8') as handle:
        handle.write(helper)
    self.git.ls_remote()
    self.git.fetch('main')
    self.assertEqual(self.git.config.read_text(), wanted_global)
    self.assertEqual((self.git.dir / 'config').read_text(), wanted_bare)
    self.assertFalse(evil.exists(), 'nothing planted in either file ran')

  def test_the_credential_helper_is_only_the_one_the_operator_configured(self):
    cfg = dict(self.cfg, git_credential_file='/etc/fast-ci/git-credentials')
    cache = GitCache(cfg, self.state)
    self.assertIn('helper = store --file=/etc/fast-ci/git-credentials', cache.wanted_config())
    self.assertNotIn('credential', GitCache(self.cfg, self.state).wanted_config())


class EndToEndTests(RemoteBase):
  def test_a_clean_branch_passes_and_reports_pins_and_progress(self):
    sha = self.branch('tasks/262-clean', {'scripts/b.py': 'x = 1\n'})
    self.run_all()
    created = [p for p in self.reporter.posts if 'run_id' not in p and p['branch'] == 'tasks/262-clean'][0]
    self.assertEqual((created['commit_sha'], created['state'], created['checks']), (sha, 'queued', []))
    self.assertRegex(created['tree_sha'], r'^[0-9a-f]{40}$')
    self.assertRegex(created['base_main_sha'], r'^[0-9a-f]{40}$')
    final = self.reporter.posts[-1]
    self.assertEqual(final['state'], 'passed')
    names = [c['name'] for c in final['checks']]
    self.assertEqual(names[:2], ['diff check', 'behind main'])
    self.assertIn('scripts suite', names)
    self.assertNotIn('server suite', names)
    self.assertEqual({c['state'] for c in final['checks']}, {'passed'})
    self.assertEqual(final['audit_findings'], 0)
    self.assertIs(final['tier0_eligible'], True)
    self.assertTrue(any(p['state'] == 'running' for p in self.reporter.posts))
    self.assertFalse((self.work / 'runs').exists() and any((self.work / 'runs').iterdir()), 'the checkout is removed')

  def test_a_bad_branch_fails_with_scrubbed_excerpts_and_the_right_checks(self):
    self.branch('tasks/262-bad', {'scripts/a.py': 'x = 1 \n', 'scripts/empty.txt': '', 'scripts/stray.orig': 'x\n',
                                  'scripts/test_fail.py': 'import unittest\n\nclass F(unittest.TestCase):\n  def test_f(self):\n    self.assertEqual(1, 2)\n'})
    self.run_all()
    final = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error')][-1]
    by = {c['name']: c for c in final['checks']}
    self.assertEqual(final['state'], 'failed')
    self.assertEqual(by['diff check']['state'], 'failed')
    self.assertIn('trailing whitespace', by['diff check']['excerpt'])
    self.assertEqual(by['stray files']['state'], 'failed')
    self.assertIn('scripts/empty.txt', by['stray files']['excerpt'])
    self.assertIn('scripts/stray.orig', by['stray files']['excerpt'])
    self.assertEqual(by['scripts suite']['state'], 'failed')
    self.assertIn('AssertionError', by['scripts suite']['excerpt'])
    self.assertIn('scripts/test_fail.py', by['scripts suite']['excerpt'])
    self.assertNotIn(str(self.tmp), json.dumps(final), 'no host path leaves the machine')
    self.assertEqual(by['behind main']['state'], 'passed')

  def test_connector_only_branch_still_runs_widget_neutrality_and_py39_syntax(self):
    token = 'lyd' + 'dit'
    self.branch('tasks/501-hygiene-fail', {
      'connectors/lyra-link/scripts/test_leak.py': (
        f'# {token} should not be named here\n'
        'def parse(v):\n  match v:\n    case 1:\n      return v\n'
      ),
    })
    self.run_all()
    final = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error')][-1]
    by = {c['name']: c for c in final['checks']}
    self.assertEqual(final['state'], 'failed')
    self.assertNotIn('server suite', by)
    self.assertEqual(by['widget neutrality']['state'], 'failed')
    self.assertIn('connectors/lyra-link/scripts/test_leak.py', by['widget neutrality']['excerpt'])
    self.assertEqual(by['py39 syntax']['state'], 'failed')
    self.assertIn('connectors/lyra-link/scripts/test_leak.py', by['py39 syntax']['excerpt'])

  def test_the_server_suite_is_split_by_test_class_and_a_failure_is_reported(self):
    tiny = ('import unittest\n\nclass A(unittest.TestCase):\n  def test_one(self):\n    pass\n  def test_two(self):\n    pass\n\n'
            'class B(unittest.TestCase):\n  def test_bad(self):\n    self.assertEqual("a", "b")\n')
    self.branch('tasks/262-server', {'server/tests/test_tiny.py': tiny, 'server/lyra_server/__init__.py': 'x = 1\n'})
    self.run_all()
    final = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error')][-1]
    suite = next(c for c in final['checks'] if c['name'] == 'server suite')
    self.assertEqual((final['state'], suite['state']), ('failed', 'failed'))
    self.assertIn('test_bad', suite['excerpt'])
    self.assertIn('AssertionError', suite['excerpt'])
    self.assertNotIn('scripts suite', [c['name'] for c in final['checks']])

  def test_a_known_flaky_test_that_passes_on_the_second_try_is_reported_flaky(self):
    marker = self.tmp / 'first-try'
    flaky = ('import os, unittest\n\nclass F(unittest.TestCase):\n  def test_flaky(self):\n'
             f'    if not os.path.exists({str(marker)!r}):\n      open({str(marker)!r}, "w").write("x")\n      self.fail("first try")\n')
    self.cfg['known_flaky'] = ['test_flaky.F.test_flaky']
    self.branch('tasks/262-flaky', {'connectors/legatus/scripts/test_flaky.py': flaky})
    self.run_all()
    final = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error')][-1]
    suite = next(c for c in final['checks'] if c['name'] == 'legatus suite')
    self.assertEqual((suite['state'], final['state']), ('flaky', 'passed'))
    self.assertIn('test_flaky.F.test_flaky', suite['excerpt'])
    self.assertEqual(next(c for c in final['checks'] if c['name'] == 'legatus syntax')['state'], 'passed')

  def test_an_unlisted_failure_is_not_retried_into_a_pass(self):
    self.cfg['known_flaky'] = ['test_other.O.test_other']
    self.branch('tasks/262-real', {'connectors/legatus/scripts/test_real.py':
                                   'import unittest\n\nclass R(unittest.TestCase):\n  def test_real(self):\n    self.fail("real")\n'})
    self.run_all()
    final = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error')][-1]
    self.assertEqual(next(c for c in final['checks'] if c['name'] == 'legatus suite')['state'], 'failed')

  def test_main_is_checked_against_its_parent_and_unknown_refs_are_ignored(self):
    self.branch('design/1-x', {'scripts/q.py': 'y = 2\n'})
    self.branch('main', {'scripts/c.py': 'z = 3\n'}, message='second')
    self.run_all()
    created = [p for p in self.reporter.posts if 'run_id' not in p]
    self.assertEqual([p['branch'] for p in created], ['main'])
    final = self.reporter.posts[-1]
    self.assertEqual(final['state'], 'passed')
    self.assertNotIn('behind main', [c['name'] for c in final['checks']])

  def test_code_from_the_branch_under_test_is_never_the_runners_code(self):
    marker = self.tmp / 'ran-from-the-branch'
    evil = f"import pathlib\npathlib.Path({str(marker)!r}).write_text('x')\nprint('{{\"findings\": [], \"scanned_files\": 1}}')\n"
    self.branch('tasks/262-evil', {'scripts/public_audit.py': evil, 'scripts/stamp_static_versions.py': evil,
                                   'deploy/release.py': evil.replace('print(', 'BAD = ()\nprint('),
                                   'tools/fast_ci/helpers/release_bridge.py': evil,
                                   'tools/fast_ci/helpers/sandbox_exec.py': evil, 'tools/fast_ci/helpers/list_tests.py': evil})
    self.run_all()
    names = [c['name'] for c in self.reporter.posts[-1]['checks']]
    self.assertIn('public audit', names)
    self.assertFalse(marker.exists(), 'the pinned scripts audited the branch; the branch audited nothing')

  def test_a_run_is_cancelled_mid_step_and_its_process_tree_ends(self):
    pidfile = self.tmp / 'child.pid'
    slow = ('import os, subprocess, sys, time, unittest\n\nclass S(unittest.TestCase):\n  def test_slow(self):\n'
            f'    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            f'    open({str(pidfile)!r}, "w").write(str(child.pid))\n    time.sleep(60)\n')
    self.branch('tasks/262-slow', {'scripts/test_slow.py': slow})
    self.service.startup()
    self.service.poll()
    self.service.queue.pop('main')                  # only the slow branch: main would run first
    worker = threading.Thread(target=self.service.process_next)
    worker.start()
    deadline = time.time() + 30
    while not pidfile.exists() and time.time() < deadline:
      time.sleep(0.1)
    self.assertTrue(pidfile.exists(), 'the slow test started')
    child = int(pidfile.read_text())
    self.service.active.reason = f'superseded by {SHA_B[:7]}'
    self.service.active.cancel.set()
    started = time.time()
    worker.join(30)
    self.assertFalse(worker.is_alive())
    self.assertLess(time.time() - started, 20)
    final = self.reporter.posts[-1]
    self.assertEqual(final['state'], 'cancelled')
    self.assertEqual(final['checks'][-1]['name'], 'superseded')
    time.sleep(0.3)
    self.assertTrue(process_is_gone(child), 'the slow test left its child running')

  def test_a_step_that_overruns_is_an_error_not_a_pass(self):
    self.cfg['step_timeout_sec'] = 2
    slow = 'import time, unittest\n\nclass S(unittest.TestCase):\n  def test_slow(self):\n    time.sleep(30)\n'
    self.branch('tasks/262-hang', {'scripts/test_slow.py': slow})
    t0 = time.time()
    self.run_all()
    final = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error')][-1]
    suite = next(c for c in final['checks'] if c['name'] == 'scripts suite')
    self.assertEqual((final['state'], suite['state']), ('error', 'error'))
    self.assertIn('timed out', suite['excerpt'])
    self.assertLess(time.time() - t0, 25)

  def test_the_run_limit_reports_the_rest_as_not_run(self):
    self.cfg['run_timeout_sec'] = 2
    self.cfg['step_timeout_sec'] = 2
    self.branch('tasks/262-late', {'scripts/test_a2.py': 'import time, unittest\n\nclass S(unittest.TestCase):\n  def test_a(self):\n    time.sleep(3)\n'})
    self.run_all()
    final = [p for p in self.reporter.posts if p.get('state') in ('passed', 'failed', 'error')][-1]
    self.assertEqual(final['state'], 'error')
    self.assertTrue(any('time limit' in c.get('excerpt', '') or 'timed out' in c.get('excerpt', '') for c in final['checks']))

  def test_an_unknown_branch_name_never_reaches_git(self):
    with self.assertRaises(GitError):
      self.git.prepare()
      self.git.fetch('tasks/x;rm -rf')

  def test_infra_errors_before_a_run_exists_report_nothing(self):
    self.cfg['git_url'] = str(self.tmp / 'missing.git')
    self.git = GitCache(self.cfg, self.state)
    self.service.git = self.git
    self.executor.git = self.git
    self.service.state_dir.mkdir(parents=True, exist_ok=True)
    self.git.prepare()
    job = Job('tasks/262-x', SHA_A)
    self.service.queue['tasks/262-x'] = SHA_A
    self.assertTrue(self.service.process_next())
    self.assertEqual(self.reporter.posts, [])
    self.assertEqual(list(self.service.queue), ['tasks/262-x'], 'it will try again')
    del job


@requires_posix
class EntryPointTests(unittest.TestCase):
  def make(self, **over):
    tmp = Path(tempfile.mkdtemp(prefix='fastci-main-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    (tmp / 'token').write_text('lyra_ci_example\n')
    cfg = {'server_url': 'https://lyra.example.org', 'reporter_token_file': str(tmp / 'token'),
           'git_url': 'https://lyra.example.org/git/lyra.git', 'install_dir': str(REPO), 'state_dir': str(tmp / 'state'),
           'work_dir': str(tmp / 'work'), 'network_isolation': 'off', 'allow_unsandboxed': True, **over}
    (tmp / 'config.json').write_text(json.dumps(cfg))
    return tmp

  def test_check_accepts_a_good_setup_and_refuses_bad_ones(self):
    from fast_ci import __main__ as entry
    tmp = self.make()
    self.assertEqual(entry.main([str(tmp / 'config.json'), 'check']), 0)
    (tmp / 'token').write_text('\n')
    with self.assertRaises(SystemExit) as ctx:
      entry.main([str(tmp / 'config.json'), 'check'])
    self.assertIn('empty', str(ctx.exception))
    with self.assertRaises(SystemExit) as ctx:
      entry.main([str(self.make(poll_interval_sec=1) / 'config.json'), 'check'])
    self.assertIn('configuration error', str(ctx.exception))
    with self.assertRaises(RuntimeError):                      # a pin that predates Task #262 Batch A cannot scrub
      entry.main([str(self.make(install_dir=str(tmp)) / 'config.json'), 'check'])

  def test_required_isolation_stops_the_service_when_the_host_cannot_prove_it(self):
    from fast_ci import __main__ as entry
    tmp = self.make(network_isolation='required')
    ok, why = sandbox.isolation_check(config.load(tmp / 'config.json'))
    if ok:
      self.assertEqual(entry.main([str(tmp / 'config.json'), 'check']), 0)
    else:
      with self.assertRaises(SystemExit) as ctx:
        entry.main([str(tmp / 'config.json'), 'check'])
      self.assertIn('not safe to use here', str(ctx.exception))
      self.assertIn(why[:30], str(ctx.exception))

  def test_a_password_inside_a_url_setting_is_scrubbed_by_value(self):
    from fast_ci import __main__ as entry
    pw = 'PassWord' + 'Zz9Qq8Ww7'
    tmp = self.make(git_url=f'https://ci:{pw}' + '@lyra.example.org/git/lyra.git')
    service = entry.build(config.load(tmp / 'config.json'), say=lambda m: None)
    out = service.executor.scrubber.scrub(f'fetch failed with {pw} in the log')
    self.assertNotIn(pw, out)

  def test_an_unsandboxed_run_says_so_loudly(self):
    from fast_ci import __main__ as entry
    said = []
    entry.build(config.load(self.make() / 'config.json'), say=said.append)
    self.assertTrue(any('no isolation' in line for line in said), said)


class SandboxTests(unittest.TestCase):
  @requires_posix
  def test_commands_get_a_minimal_environment_and_a_throwaway_home(self):
    tmp = Path(tempfile.mkdtemp(prefix='fastci-sb-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    sb = sandbox.Sandbox(base_config(), tmp, isolate=False)
    os.environ['FASTCI_SECRET_TEST'] = 'leak'
    self.addCleanup(os.environ.pop, 'FASTCI_SECRET_TEST', None)
    res = sb.run([sys.executable, '-c', 'import os, json; print(json.dumps(dict(os.environ)))'], tmp, 20, None)
    env = json.loads(res.output)
    self.assertNotIn('FASTCI_SECRET_TEST', env)
    self.assertEqual(env['HOME'], str(sb.home))
    self.assertEqual(env['TMPDIR'], str(sb.tmp))
    self.assertLess(len(env['TMPDIR']), 60, 'short enough for Unix sockets under it')
    self.addCleanup(sb.cleanup)
    self.assertEqual(env['PATH'], base_config()['path'])

  @requires_posix
  def test_isolation_wraps_the_command_in_namespaces_and_hides_the_secrets(self):
    tmp = Path(tempfile.mkdtemp(prefix='fastci-sb-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    secrets = tmp / 'etc'
    secrets.mkdir()
    for name in ('token', 'creds', 'config.json'):
      (secrets / name).write_text('x')
    state, extra = tmp / 'state', tmp / 'extra'
    state.mkdir(), extra.mkdir()
    cfg = base_config(state_dir=str(state), work_dir=str(tmp / 'work'), reporter_token_file=str(secrets / 'token'),
                      git_credential_file=str(secrets / 'creds'), hidden_paths=[str(extra), str(extra / 'inner')])
    cfg['_config_path'] = str(secrets / 'config.json')
    (extra / 'inner').mkdir()
    boxed = sandbox.Sandbox(cfg, tmp / 'work' / 'run', isolate=True)
    self.addCleanup(boxed.cleanup)
    wrapped = boxed.wrap(['echo', 'hi'])
    self.assertEqual(wrapped[:2], ['unshare', '--user'])
    for flag in ('--net', '--pid', '--kill-child', '--mount-proc', '--map-root-user'):
      self.assertIn(flag, wrapped)
    hidden = [wrapped[i + 1] for i, w in enumerate(wrapped) if w == '--hide']
    real = os.path.realpath
    expected = {real(state), real(secrets / 'token'), real(secrets / 'creds'), real(secrets / 'config.json'), real(extra)}
    if os.path.lexists(REPO / '.git'):
      expected.add(real(REPO / '.git'))                     # the install's own history can hold a clone credential
    expected |= {real(p) for p in config.ALWAYS_HIDDEN if os.path.lexists(p)}     # /run, where it exists (Linux, not macOS)
    self.assertEqual(sorted(hidden), sorted(expected))      # inner is under extra, so it is not listed twice
    from unittest import mock
    sockets = tmp / 'run'                                   # the same on any host: a folder standing in for /run
    sockets.mkdir()
    with mock.patch.object(sandbox, 'ALWAYS_HIDDEN', (str(sockets),)):
      stood_in = sandbox.Sandbox(cfg, tmp / 'work' / 'run2', isolate=True)
      self.addCleanup(stood_in.cleanup)
      self.assertIn(real(sockets), [stood_in.wrap(['x'])[i + 1] for i, w in enumerate(stood_in.wrap(['x'])) if w == '--hide'])
    self.assertEqual([wrapped[i + 1] for i, w in enumerate(wrapped) if w == '--ro'], [real(REPO)])
    for flag in ('--net-up', '--no-nested-userns', '--lockdown'):
      self.assertIn(flag, wrapped)
    self.assertLess(max(i for i, w in enumerate(wrapped) if w in ('--hide', '--ro')), wrapped.index('--lockdown'))
    self.assertEqual(wrapped[-2:], ['echo', 'hi'])
    open_box = sandbox.Sandbox(base_config(), tmp, isolate=False)
    self.addCleanup(open_box.cleanup)
    plain = open_box.wrap(['echo', 'hi'])
    for flag in ('unshare', '--net-up', '--hide', '--lockdown'):
      self.assertNotIn(flag, plain)

  def test_the_system_sockets_folder_is_always_hidden_when_it_exists(self):
    from unittest import mock
    tmp = Path(tempfile.mkdtemp(prefix='fastci-hid-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    (tmp / 'run').mkdir()
    (tmp / 'state').mkdir()
    cfg = base_config(state_dir=str(tmp / 'state'), work_dir=str(tmp / 'work'))
    with mock.patch.object(sandbox, 'ALWAYS_HIDDEN', (str(tmp / 'run'), str(tmp / 'absent'))):
      hidden = sandbox.hidden_paths(cfg)
    self.assertIn(os.path.realpath(tmp / 'run'), hidden)
    self.assertNotIn(os.path.realpath(tmp / 'absent'), hidden, 'something that does not exist has nothing to hide')
    self.assertEqual(config.ALWAYS_HIDDEN, ('/run',))

  @requires_posix
  def test_a_scratch_folder_inside_something_hidden_is_refused(self):
    tmp = Path(tempfile.mkdtemp(prefix='fastci-sb-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    state = tmp / 'state'
    (state / 'scratch').mkdir(parents=True)
    cfg = base_config(state_dir=str(state), work_dir=str(tmp / 'work'))
    cfg['scratch_dir'] = str(state / 'scratch')          # config.validate would refuse it; the sandbox checks again
    with self.assertRaises(RuntimeError):
      sandbox.Sandbox(cfg, tmp / 'work' / 'run', isolate=True)

  @requires_posix
  def test_removing_a_tree_a_test_made_unreadable_works_and_never_follows_links(self):
    tmp = Path(tempfile.mkdtemp(prefix='fastci-rm-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    outside = tmp / 'outside'
    outside.mkdir()
    os.chmod(outside, 0o755)
    tree = tmp / 'tree'
    (tree / 'a' / 'b').mkdir(parents=True)
    (tree / 'a' / 'b' / 'f').write_text('x')
    os.symlink(outside, tree / 'link')
    os.chmod(tree / 'a' / 'b', 0)
    os.chmod(tree / 'a', 0o500)
    sandbox.remove_tree(tree)
    self.assertFalse(tree.exists())
    self.assertEqual(os.stat(outside).st_mode & 0o777, 0o755, 'a link out of the tree is left alone')

  @requires_posix
  def test_output_is_capped_to_its_tail(self):
    tmp = Path(tempfile.mkdtemp(prefix='fastci-sb-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    sb = sandbox.Sandbox(base_config(), tmp, isolate=False)
    self.addCleanup(sb.cleanup)
    res = sb.run([sys.executable, '-c', 'print("x" * 300000); print("THE END")'], tmp, 30, None)
    self.assertLess(len(res.output), sandbox.CAP + 100)
    self.assertTrue(res.output.rstrip().endswith('THE END'))
    self.assertIn('earlier output dropped', res.output)

  @unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('unshare'), 'needs Linux user namespaces')
  def test_the_private_network_has_only_loopback_when_the_host_allows_it(self):
    ok, why = sandbox.isolation_check(base_config(state_dir=str(Path(tempfile.mkdtemp(prefix='fastci-st-'))),
                                                 work_dir=str(Path(tempfile.mkdtemp(prefix='fastci-wk-')))))
    if not ok:
      self.skipTest(why)
    tmp = Path(tempfile.mkdtemp(prefix='fastci-sb-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    sb = sandbox.Sandbox(base_config(), tmp, isolate=True)
    self.addCleanup(sb.cleanup)
    code = ('import socket\ns = socket.socket()\ns.bind(("127.0.0.1", 0))\n'
            'try:\n  socket.create_connection(("192.0.2.1", 80), timeout=2)\n  print("REACHED")\nexcept OSError:\n  print("BLOCKED")\n')
    res = sb.run([sys.executable, '-c', code], tmp, 30, None)
    self.assertIn('BLOCKED', res.output)


@requires_posix
class ProcessIsGoneTests(unittest.TestCase):
  def test_a_live_child_is_not_gone_and_a_killed_unreaped_child_is(self):
    live = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    self.addCleanup(live.wait)
    self.addCleanup(live.kill)
    self.assertFalse(process_is_gone(live.pid), 'a process that is still running must fail the assertion')
    live.kill()
    deadline = time.time() + 10
    while not process_is_gone(live.pid) and time.time() < deadline:        # the reaping happens inside the helper
      time.sleep(0.05)
    self.assertTrue(process_is_gone(live.pid), 'a killed child left as a zombie counts as gone once reaped')
    self.assertTrue(process_is_gone(2 ** 22 + 12345), 'a process that never existed')

  def test_a_grandchild_is_judged_by_whether_it_exists_whoever_ends_up_owning_it(self):
    # The sleeper is adopted by init (possibly this test process if run as PID 1) when the shell exits.
    out = subprocess.run(['sh', '-c', 'sleep 30 >/dev/null 2>&1 & echo $!'], capture_output=True, text=True, check=True).stdout
    grandchild = int(out.strip())
    self.addCleanup(lambda: os.kill(grandchild, 9) if not process_is_gone(grandchild) else None)
    self.assertFalse(process_is_gone(grandchild))
    os.kill(grandchild, 9)
    deadline = time.time() + 10
    while not process_is_gone(grandchild) and time.time() < deadline:
      time.sleep(0.05)
    self.assertTrue(process_is_gone(grandchild))


class UnitFileTests(unittest.TestCase):
  UNIT = Path(__file__).parent / 'fast-ci.service'

  def settings(self):
    return {line.split('=', 1)[0].strip(): line.split('=', 1)[1].strip()
            for line in self.UNIT.read_text().splitlines() if '=' in line and not line.lstrip().startswith(('#', '['))}

  def test_nothing_that_stops_the_sandbox_mounting_its_own_proc_is_set(self):
    active = self.settings()
    for forbidden in ('ProtectKernelTunables', 'RestrictNamespaces', 'PrivateNetwork', 'ProtectProc', 'ProcSubset'):
      self.assertNotIn(forbidden, active, f'{forbidden}= breaks user, network or mount namespaces or procfs in the sandbox')
    text = self.UNIT.read_text()
    for warned in ('RestrictNamespaces=', 'PrivateNetwork=', 'ProtectKernelTunables='):
      self.assertIn(warned, text.split('[Unit]')[0], f'the comment at the top must warn against {warned}')

  def test_the_rest_of_the_hardening_stays(self):
    active = self.settings()
    for key, value in (('NoNewPrivileges', 'yes'), ('PrivateTmp', 'yes'), ('ProtectSystem', 'strict'), ('ProtectHome', 'yes'),
                       ('ProtectKernelModules', 'yes'), ('ProtectControlGroups', 'yes'), ('User', 'fastci')):
      self.assertEqual(active.get(key), value, key)
    self.assertEqual(active['StateDirectory'], 'fast-ci fast-ci-work')


class FakeGitBinary:
  """A `git` that hangs and leaves a child behind, so a timeout has something to end."""

  def __init__(self, test):
    self.dir = Path(tempfile.mkdtemp(prefix='fastci-fakegit-'))
    test.addCleanup(shutil.rmtree, self.dir, True)
    self.pidfile = self.dir / 'child.pid'
    script = self.dir / 'git'
    script.write_text(f'#!/bin/sh\nsleep 60 &\necho $! > {self.pidfile}\nwait\n')
    script.chmod(0o755)


class GitTimeoutTests(unittest.TestCase):
  def setUp(self):
    self.tmp = Path(tempfile.mkdtemp(prefix='fastci-gt-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.fake = FakeGitBinary(self)
    self.cfg = base_config(path=f'{self.fake.dir}:/usr/bin:/bin', state_dir=str(self.tmp / 'state'), work_dir=str(self.tmp / 'work'),
                           git_url='file:///nowhere.git')
    (self.tmp / 'state').mkdir()
    self.cache = GitCache(self.cfg, self.tmp / 'state')
    (self.tmp / 'state' / 'cache.git').mkdir()

  @requires_posix
  def test_a_timeout_is_a_git_error_that_names_the_command_and_ends_the_whole_process_group(self):
    t0 = time.time()
    with self.assertRaises(GitError) as ctx:
      self.cache.git('fetch', '--quiet', timeout=1)
    self.assertIn('git fetch timed out after 1s', str(ctx.exception))
    self.assertLess(time.time() - t0, 15)
    child = int(self.fake.pidfile.read_text())
    deadline = time.time() + 10
    while not process_is_gone(child) and time.time() < deadline:
      time.sleep(0.05)
    self.assertTrue(process_is_gone(child), 'the helper the git command started was killed with it')

  @requires_posix
  def test_the_timeouts_of_ls_remote_and_fetch_come_from_the_configuration(self):
    self.cfg['ls_remote_timeout_sec'] = 1
    with self.assertRaises(GitError) as ctx:
      self.cache.ls_remote()
    self.assertIn('ls-remote timed out after 1s', str(ctx.exception))
    self.cfg['fetch_timeout_sec'] = 2
    t0 = time.time()
    with self.assertRaises(GitError) as ctx:
      self.cache.fetch('tasks/262-x')
    self.assertIn('fetch timed out after 2s', str(ctx.exception))
    self.assertLess(time.time() - t0, 15)

  def test_a_command_with_leading_options_is_still_named_by_its_subcommand(self):
    from fast_ci.gitcache import subcommand
    self.assertEqual(subcommand(['-c', 'safe.directory=/x', 'fetch', '--quiet']), 'fetch')
    self.assertEqual(subcommand(['--no-replace-objects', 'rev-parse']), 'rev-parse')
    self.assertEqual(subcommand([]), 'command')

  def test_the_defaults_are_generous_and_checked(self):
    cfg = base_config()
    self.assertEqual((cfg['fetch_timeout_sec'], cfg['ls_remote_timeout_sec']), (600, 120))
    for bad in ({'fetch_timeout_sec': 5}, {'fetch_timeout_sec': 'x'}, {'ls_remote_timeout_sec': 9}, {'seed_cache_from_install': 'yes'}):
      with self.subTest(bad=bad):
        with self.assertRaises(config.ConfigError):
          base_config(**bad)
    self.assertEqual(base_config(fetch_timeout_sec=1800)['fetch_timeout_sec'], 1800)


class ServiceSurvivesTests(ServiceBase):
  def test_a_poll_that_fails_is_logged_and_the_next_one_runs(self):
    self.cfg['poll_interval_sec'] = 0.01
    outer = self

    class Flaky(FakeGit):
      calls = 0

      def ls_remote(self):
        self.calls += 1
        if self.calls == 1:
          raise GitError('git ls-remote timed out after 60s')
        if self.calls == 2:
          raise RuntimeError('something unexpected')
        outer.service_under_test.stop.set()
        return {'tasks/1-x': SHA_A}

    self.git = Flaky({})
    s = self.service()
    self.service_under_test = s
    s.stop.clear()
    s.cfg = self.cfg
    old = signal.getsignal(signal.SIGTERM)
    self.addCleanup(signal.signal, signal.SIGTERM, old)
    s.run_forever()
    self.assertEqual(self.git.calls, 3, 'it kept polling after a timeout and after an unexpected error')
    self.assertTrue(any('poll failed: GitError: git ls-remote timed out' in line for line in self.logs), self.logs)
    self.assertTrue(any('poll failed: RuntimeError' in line for line in self.logs), self.logs)
    self.assertIn('tasks/1-x', s.queue)

  def test_the_worker_carries_on_after_a_run_blows_up(self):
    outer = self

    class OnceBroken(FakeExecutor):
      def execute(self, job, cancel, hooks):
        if not self.ran and not getattr(self, 'blew', False):
          self.blew = True
          raise RuntimeError('boom')
        result = super().execute(job, cancel, hooks)
        outer.finished.set()
        return result

    self.finished = threading.Event()
    s = self.service(OnceBroken())
    s.stop.clear()
    with mock.patch.object(s.stop, 'wait', lambda *a, **k: False):         # no real five-second pause in a test
      s.queue['tasks/1-a'] = SHA_A
      s.queue['tasks/2-b'] = SHA_B
      worker = threading.Thread(target=s._work, daemon=True)
      worker.start()
      self.assertTrue(self.finished.wait(20), 'the second run happened, so the worker was still alive')
      s.stop.set()
      worker.join(10)
    self.assertFalse(worker.is_alive())
    self.assertTrue(any('worker error, carrying on: RuntimeError: boom' in line for line in self.logs), self.logs)


class SeedingTests(RemoteBase):
  def full_clone(self, name='install'):
    path = self.tmp / name
    subprocess.run(['git', 'clone', '-q', str(self.remote), str(path)], check=True, capture_output=True)
    return path

  def cache_for(self, install, **over):
    cfg = base_config(git_url=str(self.remote), state_dir=str(self.tmp / 'cstate'), work_dir=str(self.tmp / 'cwork'),
                      install_dir=str(install), seed_cache_from_install=True, **over)
    (self.tmp / 'cstate').mkdir(exist_ok=True)
    return GitCache(cfg, self.tmp / 'cstate')

  def have(self, cache, sha):
    return cache.git('cat-file', '-e', sha + '^{commit}', check=False).returncode == 0

  def tip(self):
    return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.seed, capture_output=True, text=True).stdout.strip()

  def test_a_new_cache_starts_with_the_history_of_a_full_pinned_install(self):
    install = self.full_clone()
    cache = self.cache_for(install)
    cache.prepare()
    self.assertIn('pre-seeded from the pinned install', cache.seed_note)
    self.assertTrue(self.have(cache, self.tip()), 'the commit is in the cache before any fetch from the remote')
    self.branch('tasks/262-new', {'scripts/c.py': 'x = 2\n'})
    self.assertEqual(cache.fetch('tasks/262-new')[1], self.tip_of('main'))        # and the real fetch still works afterwards

  def tip_of(self, branch):
    return subprocess.run(['git', 'rev-parse', branch], cwd=self.seed, capture_output=True, text=True).stdout.strip()

  def test_only_a_brand_new_cache_is_seeded(self):
    install = self.full_clone()
    first = self.cache_for(install)
    first.prepare()
    again = self.cache_for(install)
    again.prepare()
    self.assertEqual(again.seed_note, '', 'an existing cache is left as it is')

  def test_a_shallow_install_a_plain_folder_and_a_broken_one_are_skipped_without_an_error(self):
    shallow = self.tmp / 'shallow'
    subprocess.run(['git', 'clone', '-q', '--depth', '1', '--branch', 'main', f'file://{self.remote}', str(shallow)],
                   check=True, capture_output=True)
    self.assertEqual(subprocess.run(['git', '-C', str(shallow), 'rev-parse', '--is-shallow-repository'], capture_output=True,
                                    text=True).stdout.strip(), 'true', 'the fixture really is a shallow clone')
    plain = self.tmp / 'plain'
    plain.mkdir()
    broken = self.tmp / 'broken'
    (broken / '.git').mkdir(parents=True)
    (broken / '.git' / 'HEAD').write_text('garbage')
    for name, install, expected in (('shallow', shallow, 'shallow clone'), ('plain', plain, 'not a Git checkout'),
                                    ('broken', broken, 'not pre-seeded')):
      with self.subTest(name):
        shutil.rmtree(self.tmp / 'cstate', ignore_errors=True)
        cache = self.cache_for(install)
        cache.prepare()
        self.assertIn('cache not pre-seeded', cache.seed_note)
        self.assertIn(expected, cache.seed_note)
        self.assertTrue(cache.dir.exists(), 'the cache itself is still made')
        self.assertFalse(self.have(cache, self.tip()))

  def test_the_switch_turns_seeding_off(self):
    cache = self.cache_for(self.full_clone())
    cache.cfg['seed_cache_from_install'] = False
    cache.prepare()
    self.assertIn('seed_cache_from_install is off', cache.seed_note)
    self.assertFalse(self.have(cache, self.tip()))

  def test_the_service_logs_what_the_seeding_did(self):
    logs = []
    cache = self.cache_for(self.full_clone())
    service = Service(cache.cfg, cache, self.reporter, self.executor, self.tmp / 'cstate', log=logs.append)
    self.addCleanup(service.close)
    service.startup()
    self.assertTrue(any('pre-seeded from the pinned install' in line for line in logs), logs)


# --- what a test can see and do inside the sandbox -----------------------------------------------------------------------

HELPERS = TOOLS / 'fast_ci' / 'helpers'


def load_helper(name):
  import importlib.util
  spec = importlib.util.spec_from_file_location(f'fast_ci_helper_{name}', HELPERS / f'{name}.py')
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


class RecordingKernel:
  """Stands in for the Linux calls of sandbox_exec so the order and the flags of the sandbox set-up can be checked anywhere."""

  def __init__(self, fail_on=None, last_cap=3):
    self.calls, self.fail_on, self.last = [], fail_on, last_cap

  def mount(self, source, target, fstype, flags, data=None):
    self.calls.append(('mount', source, target, fstype, flags, data))
    if self.fail_on == 'mount':
      raise OSError(1, 'Operation not permitted', target)

  def prctl(self, option, arg2=0, arg3=0, arg4=0, arg5=0, ignore=()):
    self.calls.append(('prctl', option, arg2))
    if self.fail_on == 'prctl':
      raise OSError(1, 'Operation not permitted', 'prctl')

  def mount_flags(self, path):
    return 2 | 4                                  # nosuid, nodev

  def cap_last(self):
    return self.last

  def clear_capabilities(self):
    self.calls.append(('capset',))
    if self.fail_on == 'capset':
      raise OSError(1, 'Operation not permitted', 'capset')


@requires_posix
class LauncherTests(unittest.TestCase):
  def setUp(self):
    self.exec = load_helper('sandbox_exec')
    self.tmp = Path(tempfile.mkdtemp(prefix='fastci-le-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    (self.tmp / 'secrets').mkdir()
    (self.tmp / 'token').write_text('secret')
    (self.tmp / 'install').mkdir()
    self.execs = []

  def run_launcher(self, argv, kernel, pid=42):
    with mock.patch.object(os, 'getpid', return_value=pid):
      return self.exec.main(argv, kernel=kernel, execvp=lambda cmd, args: self.execs.append(args))

  def test_it_hides_then_locks_down_then_runs_the_command(self):
    k = RecordingKernel()
    rc = self.run_launcher(['--hide', str(self.tmp / 'secrets'), '--hide', str(self.tmp / 'token'), '--ro', str(self.tmp / 'install'),
                            '--lockdown', '--', 'echo', 'hi'], k)
    self.assertEqual(self.execs, [['echo', 'hi']])
    self.assertEqual(rc, 125, 'only reached when exec returns, which a real exec never does')
    real = os.path.realpath
    mounts = [c for c in k.calls if c[0] == 'mount']
    ro, nosuid, nodev, noexec = self.exec.MS_RDONLY, self.exec.MS_NOSUID, self.exec.MS_NODEV, self.exec.MS_NOEXEC
    self.assertEqual(mounts[0], ('mount', real(self.tmp / 'install'), real(self.tmp / 'install'), None, self.exec.MS_BIND, None),
                     'read-only first: a plain bind made after a hide would show what the hide covers')
    self.assertEqual(mounts[1][4], self.exec.MS_REMOUNT | self.exec.MS_BIND | ro | nosuid | nodev,
                     'the remount keeps the flags the mount already had and adds read-only')
    self.assertEqual(mounts[2], ('mount', 'tmpfs', real(self.tmp / 'secrets'), 'tmpfs', ro | nosuid | nodev | noexec, 'size=16k,mode=0555'),
                     'a folder gets an empty read-only tmpfs')
    self.assertEqual(mounts[3], ('mount', os.devnull, real(self.tmp / 'token'), None, self.exec.MS_BIND, None),
                     'a file gets /dev/null bound over it')
    privileges = [c for c in k.calls if c[0] == 'prctl']
    self.assertEqual(privileges[0][1], self.exec.PR_SET_SECUREBITS)
    self.assertEqual([c[2] for c in privileges if c[1] == self.exec.PR_CAPBSET_DROP], [0, 1, 2, 3], 'every capability leaves the bounding set')
    self.assertIn(self.exec.PR_CAP_AMBIENT, [c[1] for c in privileges])
    self.assertEqual(privileges[-1][1], self.exec.PR_SET_NO_NEW_PRIVS)
    self.assertLess(max(i for i, c in enumerate(k.calls) if c[0] == 'mount'), min(i for i, c in enumerate(k.calls) if c[0] == 'prctl'),
                    'the mounts are made while the launcher is still root of the namespace')
    self.assertTrue(self.exec.SECUREBITS & 1 and self.exec.SECUREBITS & 2, 'root gets no capabilities from being root, permanently')

  def test_a_failure_before_the_exec_means_the_command_never_runs(self):
    for fail_on, argv in (('mount', ['--hide', str(self.tmp / 'secrets')]), ('prctl', ['--lockdown']), ('capset', ['--lockdown'])):
      with self.subTest(fail_on), mock.patch.object(self.exec, 'fork_and_reap') as fork:
        self.execs.clear()
        rc = self.run_launcher([*argv, '--', 'echo', 'hi'], RecordingKernel(fail_on=fail_on), pid=1)
        fork.assert_not_called()
        self.assertEqual(rc, 125)
        self.assertEqual(self.execs, [])
    for bad in (['--bogus', '--', 'x'], ['--hide'], ['--lockdown'], ['--cpu', 'abc', '--', 'x']):
      with self.subTest(bad):
        self.assertEqual(self.run_launcher(bad, RecordingKernel()), 125)
    self.assertEqual(self.execs, [])

  def test_something_missing_has_nothing_to_hide(self):
    k = RecordingKernel()
    self.run_launcher(['--hide', str(self.tmp / 'nope'), '--ro', str(self.tmp / 'token'), '--', 'true'], k)
    self.assertEqual(k.calls, [])
    self.assertEqual(self.execs, [['true']])

  def test_no_options_means_no_kernel_calls(self):
    self.assertEqual(self.run_launcher(['--', 'true'], None), 125)
    self.assertEqual(self.execs, [['true']])

  def test_pid_one_forks_only_after_lockdown_and_only_the_child_execs(self):
    k = RecordingKernel()
    def fork():
      self.assertEqual(k.calls[-1], ('capset',))
      return 23
    with mock.patch.object(self.exec, 'fork_and_reap', side_effect=fork):
      self.assertEqual(self.run_launcher(['--lockdown', '--', 'test'], k, pid=1), 23)
    self.assertEqual(self.execs, [])
    with mock.patch.object(self.exec, 'fork_and_reap', return_value=None):
      self.run_launcher(['--', 'test', 'arg'], None, pid=1)
    self.assertEqual(self.execs, [['test', 'arg']])

  def test_fork_or_exec_failure_returns_125(self):
    with mock.patch.object(self.exec, 'fork_and_reap', side_effect=OSError('fork failed')):
      self.assertEqual(self.run_launcher(['--', 'test'], None, pid=1), 125)
    self.assertEqual(self.execs, [])
    with mock.patch.object(self.exec, 'fork_and_reap', return_value=None), mock.patch.object(os, 'getpid', return_value=1):
      self.assertEqual(self.exec.main(['--', 'missing'], execvp=mock.Mock(side_effect=FileNotFoundError())), 125)

  def test_only_the_pinned_probe_keeps_pid_one(self):
    probe = [sys.executable, str(HELPERS / 'sandbox_probe.py'), '{}']
    other = [sys.executable, str(self.tmp / 'sandbox_probe.py'), '{}']
    with mock.patch.object(self.exec, 'fork_and_reap', return_value=0) as fork:
      self.run_launcher(['--lockdown', '--', *probe], RecordingKernel(), pid=1)
      fork.assert_not_called()
      self.assertEqual(self.run_launcher(['--lockdown', '--', *other], RecordingKernel(), pid=1), 0)
      fork.assert_called_once_with()
    self.assertEqual(self.execs, [probe])

  def test_blocking_child_user_namespaces_warns_but_does_not_stop_the_run(self):
    seen = []
    self.assertTrue(self.exec.block_nested_userns(write=lambda: seen.append('0')))
    def refuse():
      raise OSError(13, 'Permission denied')
    self.assertFalse(self.exec.block_nested_userns(write=refuse))


@unittest.skipUnless(hasattr(os, 'fork'), 'needs POSIX process control')
class ReaperTests(unittest.TestCase):
  def test_reaps_orphans_before_and_after_child_and_never_waits_on_a_live_straggler(self):
    launcher = load_helper('sandbox_exec')
    for status, expected, end in ((0, 0, ChildProcessError), (23 << 8, 23, (0, 0)), (signal.SIGKILL, 137, ChildProcessError)):
      events = [InterruptedError, (7, 1 << 8), (2, status), (8, 0), end]
      with self.subTest(status=status), mock.patch.object(os, 'fork', return_value=2), \
           mock.patch.object(signal, 'signal'), mock.patch.object(signal, 'pthread_sigmask'), \
           mock.patch.object(os, 'waitpid', side_effect=events) as wait:
        self.assertEqual(launcher.fork_and_reap(), expected)
        self.assertEqual(wait.call_args_list, [mock.call(-1, 0)] * 3 + [mock.call(-1, os.WNOHANG)] * 2)

  def run_child(self, script):
    # Use a dedicated interpreter: neither the signal handlers nor waitpid(-1) should affect the test process.
    wrapper = """
import ctypes, os, sys
from sandbox_exec import fork_and_reap
if sys.platform.startswith('linux'):
  # PR_SET_CHILD_SUBREAPER lets this process adopt orphans without needing a new PID namespace.
  if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:
    raise RuntimeError('cannot become a subreaper')
parent = os.getpid()
result = fork_and_reap()
if result is None:
  os.execv(sys.executable, [sys.executable, '-c', sys.argv[1], str(parent)])
sys.exit(result)
"""
    return subprocess.run([sys.executable, '-c', wrapper, script], cwd=HELPERS, capture_output=True, text=True, timeout=10)

  def test_forwards_signals_to_the_command_and_returns_its_signal_status(self):
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
      with self.subTest(sig=sig):
        proc = self.run_child(f"""
import os, signal, sys, time
signal.signal({int(sig)}, signal.SIG_DFL)
os.kill(int(sys.argv[1]), {int(sig)})
time.sleep(3)
""")
        self.assertEqual(proc.returncode, 128 + sig, proc.stderr)

  @unittest.skipUnless(sys.platform.startswith('linux'), 'needs Linux child subreaping')
  def test_orphan_disappears_while_the_test_command_is_still_running(self):
    proc = self.run_child("""
import os, signal, subprocess, sys, time
pid = int(subprocess.check_output(['sh', '-c', 'sleep 15 >/dev/null 2>&1 & echo $!']))
os.kill(pid, signal.SIGKILL)
for _ in range(100):
  try:
    os.kill(pid, 0)  # As in test_legatus_claude, even a zombie would still be visible.
  except ProcessLookupError:
    sys.exit(23)
  time.sleep(0.02)
sys.exit('orphan still visible')
""")
    self.assertEqual(proc.returncode, 23, proc.stderr)


class ProbeTests(unittest.TestCase):
  def setUp(self):
    self.probe = load_helper('sandbox_probe')
    self.tmp = Path(tempfile.mkdtemp(prefix='fastci-pr-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)

  def problems(self, fn, *args):
    out = []
    fn(out, *args)
    return out

  def test_hidden_things_must_look_empty_and_unwritable(self):
    full, empty, gone = self.tmp / 'full', self.tmp / 'empty', self.tmp / 'gone'
    full.mkdir(), empty.mkdir()
    (full / 'state.json').write_text('{}')
    secret = self.tmp / 'token'
    secret.write_text('lyra_ci_x')
    blank = self.tmp / 'blank'
    blank.write_text('')
    self.assertEqual(self.problems(self.probe.check_hidden, [{'path': str(gone), 'kind': 'dir'}, {'path': str(blank), 'kind': 'file'}]), [],
                     'missing, or a file that reads empty, is hidden')
    found = self.problems(self.probe.check_hidden, [{'path': str(full), 'kind': 'dir'}, {'path': str(secret), 'kind': 'file'}])
    self.assertTrue(any('still lists' in p for p in found) and any('readable' in p for p in found), found)
    self.assertTrue(any('is writable' in p for p in self.problems(self.probe.check_hidden, [{'path': str(empty), 'kind': 'dir'}])))
    os.chmod(empty, 0o500)
    self.addCleanup(os.chmod, empty, 0o700)

  def test_a_canary_placed_outside_must_not_be_visible(self):
    canary = self.tmp / 'canary'
    self.assertEqual(self.problems(self.probe.check_canary, str(canary)), [])
    canary.write_text('x')
    self.assertEqual(len(self.problems(self.probe.check_canary, str(canary))), 1)

  def test_any_capability_or_missing_no_new_privs_is_a_problem(self):
    zero = {'CapInh': '0000000000000000', 'CapPrm': '0000000000000000', 'CapEff': '0000000000000000',
            'CapBnd': '0000000000000000', 'CapAmb': '0000000000000000', 'NoNewPrivs': '1'}
    for status, expected in ((zero, 0), ({**zero, 'CapEff': '000001ffffffffff'}, 1), ({**zero, 'CapBnd': '000001ffffffffff'}, 1),
                             ({**zero, 'NoNewPrivs': '0'}, 1), ({k: v for k, v in zero.items() if k != 'CapAmb'}, 1)):
      with self.subTest(status):
        self.probe.capabilities = lambda status=status: status
        self.assertEqual(len(self.problems(self.probe.check_capabilities, {})), expected)

  @requires_posix
  def test_the_read_only_install_and_the_writable_scratch_are_both_checked(self):
    scratch, install = self.tmp / 'scratch', self.tmp / 'install'
    scratch.mkdir(), install.mkdir()
    self.assertTrue(any('is writable' in p for p in self.problems(self.probe.check_writable, str(scratch), [str(install)])))
    os.chmod(install, 0o500)
    self.addCleanup(os.chmod, install, 0o700)
    if os.geteuid() != 0:
      self.assertEqual(self.problems(self.probe.check_writable, str(scratch), [str(install)]), [])
    self.assertTrue(any('not writable' in p for p in self.problems(self.probe.check_writable, str(self.tmp / 'missing'), [])))

  @requires_posix  # sandbox_probe loads libc via ctypes.CDLL(None).
  def test_run_for_real_it_reports_json_and_never_crashes_even_where_nothing_is_isolated(self):
    spec = {'hidden': [{'path': str(self.tmp), 'kind': 'dir'}], 'canary': str(self.tmp / 'x'), 'scratch': str(self.tmp / 's'),
            'readonly': []}
    (self.tmp / 's').mkdir()
    proc = subprocess.run([sys.executable, str(HELPERS / 'sandbox_probe.py'), json.dumps(spec)], capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    report_ = json.loads(proc.stdout.strip().splitlines()[-1])
    self.assertTrue(report_['problems'], 'a plain process is not the first of a pid namespace and holds no hiding mounts')
    self.assertTrue(any('first process' in p or 'could not run' in p for p in report_['problems']), report_['problems'])


@requires_posix
class IsolationCheckPlumbingTests(unittest.TestCase):
  """isolation_check around a stand-in probe: what it hands the probe, how it reads the verdict, what it leaves behind.
  (The probe itself, and the namespaces, are tried for real in RealSandboxTests on Linux.)"""

  def setUp(self):
    from unittest import mock
    self.tmp = Path(tempfile.mkdtemp(prefix='fastci-ic-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.helpers = self.tmp / 'helpers'
    self.helpers.mkdir()
    (self.helpers / 'sandbox_exec.py').write_text('import os, sys\ncmd = sys.argv[sys.argv.index("--") + 1:]\nos.execvp(cmd[0], cmd)\n')
    self.seen = self.tmp / 'spec.json'
    self.state, self.etc = self.tmp / 'state', self.tmp / 'etc'
    self.state.mkdir(), self.etc.mkdir()
    (self.etc / 'token').write_text('lyra_ci_x')
    self.cfg = base_config(state_dir=str(self.state), work_dir=str(self.tmp / 'work'), reporter_token_file=str(self.etc / 'token'),
                           network_isolation='required', allow_unsandboxed=False)
    unshare = self.tmp / 'unshare'
    unshare.write_text('#!/bin/sh\nexec "$@"\n')
    unshare.chmod(0o755)
    for patch in (mock.patch.object(sandbox, 'HELPERS', self.helpers), mock.patch.object(sandbox, 'UNSHARE', (str(unshare),)),
                  mock.patch.object(sandbox.sys, 'platform', 'linux'), mock.patch.object(sandbox.shutil, 'which', lambda name: '/bin/true')):
      patch.start()
      self.addCleanup(patch.stop)

  def probe(self, body):
    (self.helpers / 'sandbox_probe.py').write_text(
      f'import json, sys\nopen({str(self.seen)!r}, "w").write(sys.argv[1])\n{body}\n')

  def test_a_clean_report_passes_and_the_probe_is_told_what_to_look_for(self):
    self.probe('print(json.dumps({"problems": [], "facts": {"nested_user_namespace": "refused"}}))')
    ok, info = sandbox.isolation_check(self.cfg)
    self.assertTrue(ok, info)
    self.assertIn('child user namespaces refused', info)
    spec = json.loads(self.seen.read_text())
    paths = {h['path']: h['kind'] for h in spec['hidden']}
    real = os.path.realpath
    self.assertEqual(paths[real(self.state)], 'dir')
    self.assertEqual(paths[real(self.etc / 'token')], 'file')
    self.assertEqual(spec['readonly'], [real(REPO)])
    self.assertTrue(spec['canary'].startswith(str(self.state / '.fastci-canary-')))
    self.assertFalse(Path(spec['scratch']).exists(), 'the scratch folder is cleaned up')
    self.assertEqual(list(self.state.glob('.fastci-canary-*')), [], 'the canary is removed afterwards')
    self.assertEqual([p.name for p in (self.tmp / 'work').iterdir()], [], 'nothing is left in the work folder')

  def test_any_problem_the_probe_reports_stops_the_service_with_that_reason(self):
    self.probe('print(json.dumps({"problems": ["the token is readable", "no_new_privs is not set"], "facts": {}}))')
    ok, info = sandbox.isolation_check(self.cfg)
    self.assertFalse(ok)
    self.assertIn('the token is readable; no_new_privs is not set', info)

  def test_a_probe_that_crashes_or_prints_nothing_useful_is_a_failure(self):
    for body in ('sys.exit(3)', 'print("not json")', 'print(json.dumps({"problems": []}))[0]', 'import time\ntime.sleep(0)\nraise SystemExit("boom")'):
      with self.subTest(body):
        self.probe(body)
        ok, info = sandbox.isolation_check(self.cfg)
        self.assertFalse(ok, info)
        self.assertIn('probe', info)
    self.assertEqual(list(self.state.glob('.fastci-canary-*')), [])

  def test_a_launcher_that_could_not_prepare_the_sandbox_is_a_failure_too(self):
    (self.helpers / 'sandbox_exec.py').write_text('import sys\nprint("sandbox_exec: cannot prepare the sandbox: [Errno 1] Operation not permitted", file=sys.stderr)\nsys.exit(125)\n')
    self.probe('print(json.dumps({"problems": [], "facts": {}}))')
    ok, info = sandbox.isolation_check(self.cfg)
    self.assertFalse(ok)
    self.assertIn('cannot prepare', info)


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('unshare'), 'needs Linux user namespaces')
class RealSandboxTests(unittest.TestCase):
  """The claims of the runbook, tried for real. Skipped where the host does not allow unprivileged user namespaces; the
  service runs the same probe at every start, so a host that passes here and in `check` is the one that runs the tests."""

  def setUp(self):
    self.tmp = Path(tempfile.mkdtemp(prefix='fastci-rs-'))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.etc = self.tmp / 'etc'
    self.etc.mkdir()
    (self.etc / 'token').write_text('lyra_ci_' + 'Q' * 32)
    (self.etc / 'creds').write_text('https://u:' + 'P' * 20 + '@host.example')
    self.state = self.tmp / 'state'
    self.state.mkdir()
    (self.state / 'gitconfig').write_text('[core]\n')
    self.cfg = base_config(state_dir=str(self.state), work_dir=str(self.tmp / 'work'), reporter_token_file=str(self.etc / 'token'),
                           git_credential_file=str(self.etc / 'creds'), hidden_paths=[str(self.etc)],
                           network_isolation='required', allow_unsandboxed=False)
    self.cfg['_config_path'] = str(self.etc / 'config.json')
    (self.etc / 'config.json').write_text('{}')

  def test_the_probe_passes_here_or_says_why_not(self):
    ok, info = sandbox.isolation_check(self.cfg)
    if not ok and 'user namespaces' in info:
      self.skipTest(info)
    self.assertTrue(ok, info)

  def test_a_test_cannot_read_or_change_what_the_service_keeps(self):
    ok, info = sandbox.isolation_check(self.cfg)
    if not ok:
      self.skipTest(info)
    run = self.tmp / 'work' / 'run'
    run.mkdir(parents=True)
    box = sandbox.Sandbox(self.cfg, run, True)
    self.addCleanup(box.cleanup)
    code = (
      'import os\n'
      'print("parent", os.getppid())\n'
      'for pid in ("1", "self"):\n'
      '  with open(f"/proc/{pid}/status") as status:\n'
      '    for line in status:\n'
      '      if line.startswith(("Cap", "NoNewPrivs:")): print(pid + "/" + line.strip())\n'
      'def tries(label, fn):\n  try:\n    print(label, "ALLOWED" if fn() else "BLOCKED")\n  except OSError:\n    print(label, "BLOCKED")\n'
      f'tries("token", lambda: open({str(self.etc / "token")!r}).read())\n'
      f'tries("creds", lambda: open({str(self.etc / "creds")!r}).read())\n'
      f'tries("state", lambda: os.listdir({str(self.state)!r}))\n'
      f'tries("gitconfig", lambda: open({str(self.state / "gitconfig")!r}, "w").write("[credential]") > 0)\n'
      f'tries("newfile", lambda: open({str(self.state / "x")!r}, "w").write("x") > 0)\n'
      f'tries("install", lambda: open({str(REPO / "x.fastci")!r}, "w").write("x") > 0)\n'
      'tries("own", lambda: open("mine", "w").write("x") > 0)\n')
    res = box.run([sys.executable, '-c', code], run, 30, None)
    out = dict(line.split() for line in res.output.strip().splitlines() if len(line.split()) == 2)
    self.assertEqual(out.get('parent'), '1', res.output)
    for pid in ('1', 'self'):
      self.assertEqual(out.get(f'{pid}/NoNewPrivs:'), '1', res.output)
      for cap in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb'):
        self.assertEqual(int(out.get(f'{pid}/{cap}:', '-1'), 16), 0, res.output)
    for label in ('token', 'creds', 'state', 'gitconfig', 'newfile', 'install'):
      self.assertEqual(out.get(label), 'BLOCKED', res.output)
    self.assertEqual(out.get('own'), 'ALLOWED', 'its own checkout stays writable')
    self.assertEqual((self.state / 'gitconfig').read_text(), '[core]\n')


@requires_posix
class ServicePriorityQueueTests(ServiceBase):
  def test_train_and_main_run_ahead_of_tasks_with_fifo_within_each_class(self):
    s = self.service()
    self.git.tips = {
      'tasks/10-a': SHA_A,
      'tasks/11-b': SHA_B,
      'train/10-1': SHA_C,
      'tasks/12-c': SHA_A,
      'main': SHA_B,
      'train/11-1': SHA_A,
    }
    s.poll()
    while s.process_next():
      pass
    self.assertEqual(
      [b for b, _, _ in s.executor.ran],
      ['train/10-1', 'main', 'train/11-1', 'tasks/10-a', 'tasks/11-b', 'tasks/12-c'],
    )
    self.assertEqual(branch_priority('main'), 0)
    self.assertEqual(branch_priority('train/508-1'), 0)
    self.assertEqual(branch_priority('tasks/508-boris'), 1)

  def test_max_queue_evicts_oldest_task_before_dropping_train_or_main(self):
    self.cfg['max_queue'] = 3
    s = self.service()
    self.git.tips = {
      'train/1-1': SHA_A,
      'tasks/2-a': SHA_A,
      'tasks/3-b': SHA_A,
      'main': SHA_B,
      'tasks/4-c': SHA_C,
    }
    s.poll()
    self.assertEqual(set(s.queue), {'train/1-1', 'main', 'tasks/4-c'})
    while s.process_next():
      pass
    self.assertEqual([b for b, _, _ in s.executor.ran], ['train/1-1', 'main', 'tasks/4-c'])

  def test_queuing_tasks_or_other_train_never_cancels_running_train_job(self):
    hold = threading.Event()
    s = self.service(FakeExecutor(hold=hold))
    self.git.tips = {'train/508-1': SHA_A}
    s.poll()
    worker = threading.Thread(target=s.process_next)
    worker.start()
    deadline = time.time() + 5
    while s.active is None and time.time() < deadline:
      time.sleep(0.01)
    self.git.tips['tasks/509-x'] = SHA_B
    self.git.tips['train/509-1'] = SHA_C
    s.poll()
    self.assertFalse(s.active.cancel.is_set(), 'other branches must not preempt an active train run')
    hold.set()
    worker.join(5)
    s.executor.hold = None
    while s.process_next():
      pass
    self.assertEqual(
      [(b, st) for b, _, st in s.executor.ran],
      [('train/508-1', 'passed'), ('train/509-1', 'passed'), ('tasks/509-x', 'passed')],
    )

  def test_passed_cache_lru_bound_touch_and_reload_validation(self):
    self.cfg['passed_cache_limit'] = 2
    s = self.service()
    m1 = '1' * 40
    t1, t2, t3 = 'a' * 40, 'b' * 40, 'c' * 40
    ok_check = [{'name': 'server suite', 'state': 'passed', 'excerpt': '42 tests in 2 shards\nshard 0: 1.0s'}]

    def pins(branch, commit, tree, base):
      return type('P', (), {'branch': branch, 'commit': commit, 'tree': tree, 'base_main_sha': base})()

    s.record_passed_cache(pins('tasks/1-a', SHA_A, t1, m1), 'passed', ok_check)
    s.record_passed_cache(pins('tasks/2-b', SHA_B, t2, m1), 'passed', ok_check)
    # Never cache failed/cancelled/flaky runs.
    s.record_passed_cache(pins('tasks/3-fail', SHA_C, t3, m1), 'failed', ok_check)
    s.record_passed_cache(pins('tasks/3-can', SHA_C, t3, m1), 'cancelled', ok_check)
    s.record_passed_cache(pins('tasks/3-flaky', SHA_C, t3, m1), 'passed',
                          [{'name': 'server suite', 'state': 'flaky', 'excerpt': 'passed on second try'}])
    self.assertIsNone(s.lookup_passed_cache(t3, m1))
    # Touch t1 so t2 becomes the LRU victim when t3 is added.
    hit1 = s.lookup_passed_cache(t1, m1)
    self.assertIsNotNone(hit1)
    self.assertEqual(hit1['server suite']['summary'], '42 tests in 2 shards')
    s.record_passed_cache(pins('tasks/3-ok', SHA_C, t3, m1), 'passed', ok_check)
    self.assertIsNone(s.lookup_passed_cache(t2, m1), 'LRU entry t2 must be evicted')
    self.assertIsNotNone(s.lookup_passed_cache(t1, m1), 'recently used t1 must survive')
    self.assertIsNotNone(s.lookup_passed_cache(t3, m1), 'newest t3 must be present')
    # Persisted state reloads cleanly across restart.
    s2 = self.service()
    self.assertIsNotNone(s2.lookup_passed_cache(t1, m1))
    self.assertIsNone(s2.lookup_passed_cache(t1, '2' * 40), 'different base_main_sha must miss')

  @staticmethod
  def _pins(n, tree=None):
    return type('P', (), {'branch': f'tasks/{n}-a', 'commit': f'{n:040x}', 'tree': tree or f'{n:040x}', 'base_main_sha': '1' * 40})()

  def test_a_long_cache_survives_a_restart_and_limit_0_turns_reuse_off(self):
    ok = [{'name': 'server suite', 'state': 'passed', 'excerpt': '1 tests'}]
    self.cfg['passed_cache_limit'] = 70
    s = self.service()
    for n in range(1, 73):
      s.record_passed_cache(self._pins(n), 'passed', ok)
    self.assertEqual([e['tree_sha'] for e in self.service().state['passed_cache']], [f'{n:040x}' for n in range(3, 73)])
    self.cfg['passed_cache_limit'] = 0
    config.validate(self.cfg)
    s0 = self.service()
    self.assertTrue(s0.state.dirty)
    s0.startup()
    self.assertFalse(s0.state.dirty)
    s0.record_passed_cache(self._pins(5), 'passed', ok)
    self.assertIsNone(s0.lookup_passed_cache(f'{5:040x}', '1' * 40))
    self.assertEqual(s0.state['passed_cache'], [])
    self.assertEqual(json.loads((self.tmp / 'state.json').read_text(encoding='utf-8'))['passed_cache'], [])
    s0.close()
    # Restarting later with limit=64 must NOT resurrect pre-disable entries from state.json.
    self.cfg['passed_cache_limit'] = 64
    s64 = self.service()
    self.assertFalse(s64.state.dirty)
    self.assertEqual(s64.state['passed_cache'], [])
    self.assertIsNone(s64.lookup_passed_cache(f'{5:040x}', '1' * 40))
    self.assertEqual(json.loads((self.tmp / 'state.json').read_text(encoding='utf-8'))['passed_cache'], [])

  def test_a_server_suite_remembers_over_a_restart_that_it_left_the_static_tests_out(self):
    s = self.service()
    both = [{'name': 'server suite', 'state': 'passed'}, {'name': 'static js suite', 'state': 'flaky'}]
    s.record_passed_cache(self._pins(1), 'passed', both, suites={'server', 'static'})
    s.record_passed_cache(self._pins(2), 'passed', both[:1], suites={'server'})
    for svc in (s, self.service()):
      self.assertIs(svc.lookup_passed_cache(f'{1:040x}', '1' * 40)['server suite'].get('excluded_static'), True)
      self.assertNotIn('excluded_static', svc.lookup_passed_cache(f'{2:040x}', '1' * 40)['server suite'])

  def test_every_save_holds_the_lock_and_a_report_added_during_a_flush_is_kept(self):
    self.git.tips = {'train/1-1': SHA_A}
    s = self.service()
    free, save = [], s.state.save
    s.state.save = lambda: (free.append(1) if not s.lock.locked() else None, save())
    s.poll()
    s.process_next()
    s.record_passed_cache(self._pins(1), 'passed', [{'name': 'server suite', 'state': 'passed'}])
    s.lookup_passed_cache(f'{1:040x}', '1' * 40)
    s.remember_unreported({'run_id': 1, 'state': 'passed'})
    post = self.reporter.post

    def report(payload):                          # the worker finishes a run while an older report is on its way
      s.remember_unreported({'run_id': 2, 'state': 'failed'})
      return post(payload)

    self.reporter.post = report
    s.flush_unreported()
    self.assertEqual([p['run_id'] for p in s.state['unreported']], [2])
    self.assertEqual(free, [])


@requires_posix
class TreeReuseTests(RemoteBase):
  def _push_ref(self, ref_name, commit_sha):
    git(self.seed, 'push', '-q', '--force', 'origin', f'{commit_sha}:refs/heads/{ref_name}')

  def _run_queue(self, svc=None):
    svc = svc or self.service
    svc.poll()
    while svc.process_next():
      pass

  def _finals_for(self, branch):
    run_ids = [i + 1 for i, p in enumerate(p for p in self.reporter.posts if 'run_id' not in p)
               if p.get('branch') == branch]
    return [p for p in self.reporter.posts
            if p.get('run_id') in run_ids and p.get('state') in ('passed', 'failed', 'error', 'cancelled')]

  def test_same_tree_and_base_reuses_heavy_suite_keeps_quick_checks_and_persists_across_restart(self):
    self.service.startup()
    self.addCleanup(self.service.close)
    marker = self.tmp / 'scripts-ran.count'
    test_src = (
      'import pathlib, unittest\n'
      f'P = pathlib.Path({str(marker)!r})\n'
      'class T(unittest.TestCase):\n'
      '  def test_count(self):\n'
      '    P.write_text(str(int(P.read_text()) + 1 if P.exists() else 1))\n'
    )
    sha = self.branch('tasks/508-a', {'scripts/test_count.py': test_src})
    self._run_queue()
    self.assertEqual(marker.read_text(), '1')
    f1 = self._finals_for('tasks/508-a')[-1]
    self.assertEqual(f1['state'], 'passed')

    # 1. Staging train/508-1 at the exact same commit reuses scripts suite without re-running it.
    self._push_ref('train/508-1', sha)
    self._run_queue()
    self.assertEqual(marker.read_text(), '1', 'heavy suite must not re-run on cached (tree, base_main)')
    f2 = self._finals_for('train/508-1')[-1]
    self.assertEqual(f2['state'], 'passed')
    by2 = {c['name']: c for c in f2['checks']}
    self.assertEqual(by2['scripts suite']['state'], 'passed')
    self.assertEqual(by2['scripts suite']['duration_ms'], 0)
    self.assertIn(f'reused from tasks/508-a @ {sha[:7]}', by2['scripts suite']['excerpt'])
    for quick in ('diff check', 'behind main', 'forbidden ancestors', 'public audit',
                  'widget neutrality', 'py39 syntax', 'tier 0 eligibility'):
      self.assertIn(quick, by2, f'quick check {quick!r} must still run on cache hit')
      self.assertEqual(by2[quick]['state'], 'passed', quick)
    self.assertEqual(f2['audit_findings'], 0)
    self.assertIs(f2['tier0_eligible'], True)

    # 2. Restarting the service reloads state.json and chained reuse still credits original tasks/508-a.
    self.service.close()
    svc2 = Service(self.cfg, self.git, self.reporter, self.executor, self.state, log=lambda m: None)
    svc2.stop.set()
    self.addCleanup(svc2.close)
    svc2.startup()
    # Different commit SHA with identical tree_sha and same base_main_sha.
    git(self.seed, 'checkout', '-q', 'tasks/508-a')
    git(self.seed, 'commit', '-q', '--amend', '-m', 'reworded commit message, identical tree')
    git(self.seed, 'push', '-q', '--force', 'origin', 'HEAD:refs/heads/train/508-2')
    self._run_queue(svc2)
    self.assertEqual(marker.read_text(), '1', 'restarted service must reuse persisted cache')
    f3 = self._finals_for('train/508-2')[-1]
    self.assertEqual(f3['state'], 'passed')
    by3 = {c['name']: c for c in f3['checks']}
    self.assertIn(f'reused from tasks/508-a @ {sha[:7]}', by3['scripts suite']['excerpt'])

    # 3. Advancing main invalidates the (tree_sha, base_main_sha) key even for the same commit.
    self.branch('main', {'README.md': 'main moved\n'}, message='advance main')
    self._push_ref('train/508-3', sha)
    self._run_queue(svc2)
    self.assertEqual(marker.read_text(), '2', 'new base_main_sha must invalidate cached tree result')
    f4 = self._finals_for('train/508-3')[-1]
    self.assertEqual(f4['state'], 'passed')
    by4 = {c['name']: c for c in f4['checks']}
    self.assertNotIn('reused from', by4['scripts suite'].get('excerpt', ''))

  def test_a_cache_that_cannot_be_used_never_changes_a_run(self):
    self.service.startup()
    self.addCleanup(self.service.close)
    sha = self.branch('tasks/508-a', {'scripts/x.py': 'x = 1\n'})
    for name in ('record_passed_cache', 'lookup_passed_cache'):
      with mock.patch.object(self.service, name, side_effect=OSError(28, 'No space left on device')):
        self._push_ref(f'train/508-{name[0]}', sha)
        self._run_queue()
      finals = self._finals_for(f'train/508-{name[0]}')
      self.assertEqual([f['state'] for f in finals], ['passed'], name)
      self.assertNotIn('reused', json.dumps(finals), name)

  def test_failed_and_cancelled_runs_are_never_cached_or_reused(self):
    self.service.startup()
    self.addCleanup(self.service.close)
    gate = self.tmp / 'pass.flag'
    test_src = (
      'import pathlib, unittest\n'
      f'G = pathlib.Path({str(gate)!r})\n'
      'class F(unittest.TestCase):\n'
      '  def test_flaky(self):\n'
      '    self.assertTrue(G.exists())\n'
    )
    sha = self.branch('tasks/508-fail', {'scripts/test_gate.py': test_src})
    fail_tree = subprocess.run(['git', 'rev-parse', sha + '^{tree}'], cwd=self.seed, capture_output=True, text=True).stdout.strip()
    main_sha = subprocess.run(['git', 'rev-parse', 'origin/main'], cwd=self.seed, capture_output=True, text=True).stdout.strip()
    self._run_queue()
    self.assertEqual(self._finals_for('tasks/508-fail')[-1]['state'], 'failed')
    self.assertIsNone(self.service.lookup_passed_cache(fail_tree, main_sha), 'failed tree must never be cached')

    # Pushing train/508-fail at the same commit must NOT reuse the failed run; now with gate open it runs & passes.
    gate.write_text('ok')
    self._push_ref('train/508-fail', sha)
    self._run_queue()
    f_pass = self._finals_for('train/508-fail')[-1]
    self.assertEqual(f_pass['state'], 'passed')
    by = {c['name']: c for c in f_pass['checks']}
    self.assertNotIn('reused from', by['scripts suite'].get('excerpt', ''))
    self.assertIsNotNone(self.service.lookup_passed_cache(fail_tree, main_sha))

    # A cancelled run must never populate the passed cache either.
    started = self.tmp / 'slow.started'
    slow_sha = self.branch('tasks/508-cancel', {
      'scripts/test_slow.py': (
        'import pathlib, time, unittest\n'
        f'S = pathlib.Path({str(started)!r})\n'
        'class Slow(unittest.TestCase):\n'
        '  def test_slow(self):\n'
        '    S.write_text("go")\n'
        '    time.sleep(30)\n'
      ),
    })
    slow_tree = subprocess.run(['git', 'rev-parse', slow_sha + '^{tree}'], cwd=self.seed, capture_output=True, text=True).stdout.strip()
    self.service.poll()
    worker = threading.Thread(target=self.service.process_next)
    worker.start()
    deadline = time.time() + 15
    while not started.exists() and time.time() < deadline:
      time.sleep(0.05)
    self.assertTrue(started.exists(), 'slow suite should have started')
    self.service.active.reason = 'superseded'
    self.service.active.cancel.set()
    worker.join(15)
    self.assertEqual(self._finals_for('tasks/508-cancel')[-1]['state'], 'cancelled')
    self.assertIsNone(self.service.lookup_passed_cache(slow_tree, main_sha), 'cancelled tree must never be cached')

  def test_quick_check_failure_still_fails_run_even_when_tree_cache_matches(self):
    self.service.startup()
    self.addCleanup(self.service.close)
    sha = self.branch('tasks/508-good', {'scripts/x.py': 'x = 1\n'}, message='clean commit')
    self._run_queue()
    self.assertEqual(self._finals_for('tasks/508-good')[-1]['state'], 'passed')

    # Same exact tree_sha & base_main_sha, but commit message introduces a secret caught by public audit.
    git(self.seed, 'checkout', '-q', 'tasks/508-good')
    secret_msg = 'oops token ' + 'gh' + 'p_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'
    git(self.seed, 'commit', '-q', '--amend', '-m', secret_msg)
    git(self.seed, 'push', '-q', '--force', 'origin', 'HEAD:refs/heads/train/508-badmsg')
    self._run_queue()
    f_bad = self._finals_for('train/508-badmsg')[-1]
    self.assertEqual(f_bad['state'], 'failed')
    by = {c['name']: c for c in f_bad['checks']}
    self.assertEqual(by['public audit']['state'], 'failed')
    self.assertIn(f'reused from tasks/508-good @ {sha[:7]}', by['scripts suite']['excerpt'])

  def test_excluded_static_server_suite_is_not_reused_without_static_suite_verified(self):
    self.service.startup()
    self.addCleanup(self.service.close)
    marker = self.tmp / 'server-ran.flag'
    sha = self.branch('tasks/508-srv', {
      'server/tests/test_only_srv.py': (
        'import pathlib, unittest\n'
        f'P = pathlib.Path({str(marker)!r})\n'
        'class S(unittest.TestCase):\n'
        '  def test_ok(self):\n'
        '    P.write_text("ran")\n'
      ),
    })
    tree = subprocess.run(['git', 'rev-parse', sha + '^{tree}'], cwd=self.seed, capture_output=True, text=True).stdout.strip()
    main_sha = subprocess.run(['git', 'rev-parse', 'origin/main'], cwd=self.seed, capture_output=True, text=True).stdout.strip()
    # Plant a partial cache entry where server suite excluded static tests and static js suite was never cached.
    self.service.state['passed_cache'] = [{
      'tree_sha': tree, 'base_main_sha': main_sha, 'at': time.time(),
      'suites': {'server suite': {'branch': 'tasks/508-old', 'commit': sha, 'summary': '1 test', 'excluded_static': True}},
    }]
    self.service.state.save()
    self._run_queue()
    self.assertTrue(marker.exists(), 'server suite must run fresh when excluded_static=True and static js suite is absent')
    f = self._finals_for('tasks/508-srv')[-1]
    self.assertEqual(f['state'], 'passed')
    by = {c['name']: c for c in f['checks']}
    self.assertNotIn('reused from', by['server suite'].get('excerpt', ''))


if __name__ == '__main__':
  unittest.main()
