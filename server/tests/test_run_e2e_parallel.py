"""Exercise the parallel gate on disposable test methods without a browser."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import types
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_e2e_parallel as runner


FIXTURE = """
import os
import tempfile
import time
import unittest


class Cases(unittest.TestCase):
  def test_ok(self):
    from pathlib import Path
    tmp = Path(tempfile.gettempdir()).resolve()
    shots = Path(os.environ['LYRA_QA_SHOTS'])
    self.assertEqual(tmp, Path(os.environ['LYRA_TEST_TMP']).resolve())
    self.assertEqual(shots.name, tmp.name)
    shots.joinpath('sample').write_text('sample')

  def test_skip(self):
    self.skipTest('fixture skip')

  def test_fail(self):
    for i in (1, 2):
      with self.subTest(i=i):
        self.fail('intentional assertion')

  def test_error(self):
    raise ValueError('intentional error')

  def test_crash(self):
    os._exit(9)

  def test_stall(self):
    time.sleep(30)


class BrokenFixture(unittest.TestCase):
  def test_assert(self):
    self.fail('method failure')

  @classmethod
  def tearDownClass(cls):
    raise RuntimeError('fixture teardown error')
"""


class ParallelRunnerTests(unittest.TestCase):
  def setUp(self):
    root = tempfile.TemporaryDirectory()
    self.addCleanup(root.cleanup)
    self.root = Path(root.name)
    (self.root / 'parallel_fixture.py').write_text(FIXTURE)
    temp = self.root / 'temp'
    temp.mkdir()
    self.logs = self.root / 'logs'
    self.temp = temp
    env = patch.dict(os.environ, PYTHONPATH=str(self.root), LYRA_TEST_TMP=str(temp),
                     LYRA_QA_SHOTS=str(self.root / 'shots'))
    env.start()
    self.addCleanup(env.stop)

  def run_cases(self, methods, workers=2, timeout=15, selected=None):
    output = io.StringIO()
    names = ['parallel_fixture.Cases.test_' + name for name in methods]
    with contextlib.redirect_stdout(output):
      code = runner.run_parallel(names, workers, timeout, self.logs, selected)
    self.assertEqual(list(self.temp.iterdir()), [])
    return code, output.getvalue()

  def test_deterministic_balanced_discovery_and_replay(self):
    names = runner.discover()
    self.assertEqual({name.split('.')[-2] for name in names}, {'WiredBoardTests', 'QAProxyKeepAliveTests'})
    for workers in (1, 4, 6):
      groups = runner.shards(names, workers)
      self.assertEqual(groups, runner.shards(reversed(names), workers))
      self.assertEqual(sorted(n for group in groups for n in group), sorted(set(names)))
      self.assertLessEqual(max(map(len, groups)) - min(map(len, groups)), 1)
    code, out = self.run_cases(['ok', 'skip'], selected=1)
    self.assertEqual(code, 0)
    self.assertIn('ran=1 passed=1', out)
    self.assertTrue(out.rstrip().endswith('OK'))
    self.assertEqual(len(list(self.logs.glob('*/worker-*.log'))), 1)
    self.assertEqual(len(list((self.root / 'shots').glob('*/worker-01/sample'))), 1)

  def test_module_discovery_includes_future_classes(self):
    class AdditionalBoardTests(unittest.TestCase):
      def test_extra(self):
        pass
    import test_board_e2e as board
    mod = types.ModuleType('board_with_extra')
    mod.WiredBoardTests = board.WiredBoardTests
    mod.QAProxyKeepAliveTests = board.QAProxyKeepAliveTests
    mod.AdditionalBoardTests = AdditionalBoardTests
    self.assertEqual(sorted(runner.discover(mod)), sorted(runner.discover() + [AdditionalBoardTests('test_extra').id()]))

  def test_method_failure_and_fixture_error_are_both_reported(self):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
      code = runner.run_parallel(['parallel_fixture.BrokenFixture.test_assert'], 1, 15, self.logs)
    self.assertEqual(code, 1)
    self.assertIn('ran=1 passed=0 failed=1 errors=1 skipped=0 worker_errors=0 fixture_errors=1', output.getvalue())
    self.assertIn('fixture teardown error', output.getvalue())

  def test_merges_method_outcomes_and_tracebacks(self):
    code, out = self.run_cases(['ok', 'skip', 'fail', 'error'])
    self.assertEqual(code, 1)
    self.assertIn('ran=4 passed=1 failed=1 errors=1 skipped=1 worker_errors=0', out)
    self.assertIn('FAIL: test_fail', out)
    self.assertIn('ERROR: test_error', out)
    self.assertIn('intentional assertion', out)
    self.assertIn('Ran 4 tests in ', out)
    self.assertTrue(out.rstrip().endswith('FAILED (failures=2, errors=1, skipped=1)'))

  def test_skip_alone_fails(self):
    code, out = self.run_cases(['skip'])
    self.assertEqual(code, 1)
    self.assertIn('skipped=1', out)

  def test_crash_and_timeout_are_not_success(self):
    code, out = self.run_cases(['crash', 'stall'], timeout=2)
    self.assertEqual(code, 1)
    self.assertIn('worker exited with status 9', out)
    self.assertIn('worker timed out', out)
    self.assertIn('ran=0 passed=0 failed=0 errors=0 skipped=0 worker_errors=2', out)

  def test_gate_requires_browser_opt_in(self):
    import subprocess
    env = {**os.environ, 'LYRA_BROWSER_TESTS': '0'}
    proc = subprocess.run([sys.executable, runner.__file__], env=env, text=True, capture_output=True)
    self.assertNotEqual(proc.returncode, 0)
    self.assertEqual(proc.stderr.splitlines(), ['Board browser gate requires LYRA_BROWSER_TESTS=1.'])
    self.assertFalse(proc.stdout)

  def test_invalid_journal_is_not_success(self):
    for records in ([], [['x', 'passed', 0], ['x', 'passed', 0]], [['other', 'passed', 0]], [['x', 'typo', 0]]):
      with self.subTest(records=records):
        (self.root / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in records))
        _, _, problems = runner.summarize(self.root, ['x', 'y'], 0)
        self.assertTrue(problems)
    with self.assertRaisesRegex(ValueError, 'exactly once'):
      self.run_cases(['ok', 'ok'])


if __name__ == '__main__':
  unittest.main()
