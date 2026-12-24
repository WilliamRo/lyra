#!/usr/bin/env python3
"""Measure the server and Legatus tests and write ../durations.json, which the runner uses to fill its shards evenly.

Run it from a checkout on a computer with free CPUs, never as the service: it runs the tests without the sandbox.

Usage: measure_tests.py        (about ten minutes: every test runs twice, because a busy computer only ever adds to its time)
"""
import json
import os
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'tools'))

from fast_ci import checks  # noqa: E402

# Suite: its folder, where unittest runs, what comes before a test's id there, processes, and how many seconds the build host
# needs for one CPU second of this computer (fits the shard times reported by 16 runs; ten Legatus processes share four CPUs).
SUITES = {'server': ('server/tests', '.', 'server.tests.', 4, 1.8),
          'legatus': ('connectors/legatus/scripts', 'connectors/legatus/scripts', '', 10, 4)}


def cpu():
  return sum(u.ru_utime + u.ru_stime for u in map(resource.getrusage, (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))


class Clock(unittest.TextTestResult):
  took = {}

  def startTest(self, test):
    super().startTest(test)
    self.began = time.monotonic(), cpu()

  def stopTest(self, test):
    super().stopTest(test)
    self.took[test.id()] = (time.monotonic() - self.began[0], cpu() - self.began[1])


def child(out, targets):
  """Run the targets in this process and save (seconds, CPU seconds) of every test."""
  sys.path.insert(0, '.')
  result = unittest.TextTestRunner(resultclass=Clock).run(unittest.defaultTestLoader.loadTestsFromNames(targets))
  Path(out).write_text(json.dumps(Clock.took), encoding='utf-8')
  return 0 if result.wasSuccessful() else 1


def measure(suite):
  """{test id: (seconds, CPU seconds)} of one suite, each process with an empty home folder."""
  start, cwd, prefix, processes, _ = SUITES[suite]
  tmp = Path(tempfile.mkdtemp(prefix='fcm', dir='/tmp'))                     # short: tests bind Unix sockets below it
  try:
    env = {'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1', 'CI': '1', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': os.devnull, 'PYTHONPATH': os.pathsep.join((str(REPO / 'server'), str(REPO / start)))}

    def begin(i, cwd, *argv):
      home, scratch = tmp / f'h{i}', tmp / f't{i}'
      home.mkdir()
      scratch.mkdir()
      with open(tmp / f'{i}.log', 'w', encoding='utf-8') as log:
        return subprocess.Popen([sys.executable, *map(str, argv)], cwd=REPO / cwd, env={**env, 'HOME': str(home), 'TMPDIR': str(scratch)},
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log)

    if begin('ids', start, REPO / 'tools/fast_ci/helpers/list_tests.py', '.', 'test_*.py', tmp / 'ids.json').wait():
      sys.exit((tmp / 'ids.log').read_text(encoding='utf-8'))
    ids, took = json.loads((tmp / 'ids.json').read_text(encoding='utf-8'))['ids'], {}
    groups = checks.balanced_shards(ids, processes, checks.load_durations().get(suite, {}))
    running = [begin(i, cwd, Path(__file__).resolve(), '--child', tmp / f'{i}.json', *[prefix + t for t in group])
               for i, group in enumerate(groups)]
    for i, proc in enumerate(running):
      code, text = proc.wait(), (tmp / f'{i}.log').read_text(encoding='utf-8', errors='replace')
      print(f'{suite}, process {i}: {checks.tests_ran(text)} tests', *(['failed:', *checks.failing_ids(text)] if code else ()), file=sys.stderr)
      took.update(json.loads((tmp / f'{i}.json').read_text(encoding='utf-8')))
    return {test[len(prefix):]: times for test, times in took.items()}
  finally:
    shutil.rmtree(tmp, ignore_errors=True)


def on_the_build_host(rounds, slower):
  """{test id: seconds}: waiting takes as long everywhere, computing takes longer there."""
  best = {test: [min(times[test][i] for times in rounds if test in times) for i in (0, 1)] for times in rounds for test in times}
  return {test: max(0, wall - busy) + slower * busy for test, (wall, busy) in best.items()}


def condense(seconds):
  """A short table that gives every test about its own time. checks.expected_seconds reads it. Under 2 seconds nothing is noted."""
  classes, modules = {}, {}
  for test in seconds:
    classes.setdefault(test.rpartition('.')[0], []).append(test)
    modules.setdefault(test.partition('.')[0], []).append(test)
  usual = [s for test, s in seconds.items() if not test.partition('.')[0].endswith('_e2e')]
  table = {'*': round(statistics.fmean(usual), 2)} if usual else {}
  for groups in (modules, classes, {test: [test] for test in seconds}):       # from the general to the particular
    for key, tests in sorted(groups.items()):
      typical = statistics.median(seconds[t] for t in tests)
      if abs(typical - checks.expected_seconds(tests[0], table)) * len(tests) >= 2:
        table[key] = max(.01, round(typical, 2))
  return table


def main():
  table = {suite: condense(on_the_build_host([measure(suite) for _ in range(2)], SUITES[suite][-1])) for suite in SUITES}
  checks.DURATIONS.write_text(json.dumps(table, indent=1, sort_keys=True) + '\n', encoding='utf-8')


if __name__ == '__main__':
  sys.exit(child(sys.argv[2], sys.argv[3:]) if sys.argv[1:2] == ['--child'] else main())
