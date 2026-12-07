"""Run the board browser suite in isolated processes. Set LYRA_BROWSER_TESTS=1.

From the repository root: python3 server/tests/run_e2e_parallel.py
Two workers are used by default. Override with LYRA_E2E_WORKERS or --workers.
--timeout bounds each shard in seconds. Use --shard 2/2 to replay the second shard.
Worker logs and method results are retained under --log-dir (default build/e2e-logs). Optional
LYRA_*_SHOTS outputs live under a unique run/worker subdirectory.
"""
import argparse
from collections import Counter
from functools import partial
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


def discover(module=None):
  if module is None:
    import test_board_e2e as module
  def method_ids(suite):
    for child in suite:
      if isinstance(child, unittest.TestSuite):
        yield from method_ids(child)
      else:
        yield child.id()
  return list(method_ids(unittest.defaultTestLoader.loadTestsFromModule(module)))


# Typical four-worker wall times, rounded to five seconds. Only outliers need a weight;
# newly discovered methods use the median. A slower host still gets the same replayable plan.
SLOW_METHOD_SECONDS = {
  'test_visual_qa_screenshots': 140,
  'test_desktop_board_dark': 80,
  'test_desktop_board_light': 75,
  'test_members_drawer_and_picker_layout': 55,
  'test_message_toolbar_clears_text_on_hover_and_keeps_touch_targets': 40,
  'test_task_chat_strip_is_live_scoped_and_keyboard_accessible': 40,
  'test_watchdog_recovers_a_connect_that_never_answers': 40,
  'test_disabled_guest_disclosure_and_actions': 35,
  'test_project_memory_layout_attribution_and_live_updates': 35,
  'test_quota_alert_queue_recovery_and_provider_rail': 35,
  'test_select_dialog_keyboard_geometry_and_native_phone': 35,
  'test_self_avatar_editor_and_shared_chat': 35,
  'test_tooltip_interaction_and_placement': 35,
  'test_project_card_layout_with_long_names_and_many_members': 30,
  'test_project_memory_task_click_across_empty_response': 30,
  'test_task_numbers_fit_below_priority_in_owner_and_guest_project_rows': 30,
  'test_pending_questions_ui_and_notifications': 25,
}


def shards(names, workers):
  names = sorted(names)
  if not names:
    return []
  if workers == 1:
    return [names]
  count = min(workers, len(names))
  groups = [[] for _ in range(count)]
  loads = [0] * count
  floor, remainder = divmod(len(names), count)
  limits = [floor + (i < remainder) for i in range(count)]
  def weight(name):
    return SLOW_METHOD_SECONDS.get(name.rsplit('.', 1)[-1], 7)
  for name in sorted(names, key=lambda n: (-weight(n), n)):
    # Keep method counts within one while spreading long methods across workers.
    i = min((i for i in range(count) if len(groups[i]) < limits[i]),
            key=lambda i: (loads[i], i))
    groups[i].append(name)
    loads[i] += weight(name)
  return groups


class MethodResult(unittest.TextTestResult):
  """Journal one outcome per method, including methods with several failed subtests."""

  def __init__(self, *args, journal, **kwargs):
    super().__init__(*args, **kwargs)
    self.journal = journal
    self.method_error_records = 0

  def startTest(self, test):
    super().startTest(test)
    self.started = time.monotonic()
    self.before = (len(self.errors), len(self.failures), len(self.unexpectedSuccesses), len(self.skipped))

  def stopTest(self, test):
    super().stopTest(test)
    errors, failures, unexpected, skipped = self.before
    self.method_error_records += len(self.errors) - errors
    if len(self.errors) > errors:
      status = 'errors'
    elif len(self.failures) > failures or len(self.unexpectedSuccesses) > unexpected:
      status = 'failed'
    elif len(self.skipped) > skipped:
      status = 'skipped'
    else:
      status = 'passed'
    self.journal.write(json.dumps([test.id(), status, round(time.monotonic() - self.started, 3)]) + '\n')
    self.journal.flush()


def run_worker(folder):
  names = json.loads((folder / 'shard.json').read_text())
  suite = unittest.defaultTestLoader.loadTestsFromNames(names)
  try:
    with (folder / 'results.jsonl').open('w', encoding='utf-8') as journal:
      runner = unittest.TextTestRunner(resultclass=partial(MethodResult, journal=journal),
                                       stream=sys.stdout, verbosity=2)
      result = runner.run(suite)
  finally:
    cdp = sys.modules.get('cdp')
    if cdp is not None and hasattr(cdp, 'close_shared_browsers'):
      cdp.close_shared_browsers()
  code = int(not result.wasSuccessful() or bool(result.skipped))
  # Distinguish a completed suite (including fixture cleanup) from an early exit(0).
  fixture_errors = len(result.errors) - result.method_error_records
  outcomes = {'failures': len(result.failures), 'errors': len(result.errors), 'skipped': len(result.skipped),
              'unexpected_successes': len(result.unexpectedSuccesses), 'fixture_errors': fixture_errors}
  (folder / 'completed.json').write_text(json.dumps({'ran': result.testsRun, 'code': code, 'outcomes': outcomes}))
  return code


def summarize(folder, names, exitcode, timeout=False):
  counts = Counter()
  seen = set()
  problems = []
  outcomes = Counter()
  if timeout:
    problems.append('worker timed out')
  elif exitcode not in (0, 1):
    problems.append(f'worker exited with status {exitcode}')
  try:
    with (folder / 'results.jsonl').open(encoding='utf-8') as records:
      for line in records:
        name, status, _elapsed = json.loads(line)
        if name not in names or name in seen or status not in ('passed', 'failed', 'errors', 'skipped'):
          raise ValueError('unexpected or repeated method result')
        seen.add(name)
        counts[status] += 1
  except (OSError, ValueError, TypeError) as exc:
    problems.append(f'invalid worker results: {exc}')
  try:
    completed = json.loads((folder / 'completed.json').read_text())
    expected = ('failures', 'errors', 'skipped', 'unexpected_successes', 'fixture_errors')
    values = {k: completed['outcomes'][k] for k in expected}
    if any(type(value) is not int or value < 0 for value in values.values()):
      raise ValueError('invalid unittest counts')
    outcomes.update(values)
    if (completed['ran'], completed['code']) != (len(seen), exitcode):
      problems.append('worker completion disagrees with its results or exit status')
  except (OSError, ValueError, TypeError, KeyError):
    problems.append('worker did not finish its suite')
  missing = sorted(set(names) - seen)
  if missing:
    problems.append('missing test results: ' + ', '.join(missing))
  if exitcode == 1 and not (counts['failed'] or counts['errors'] or counts['skipped'] or outcomes['fixture_errors']):
    problems.append('unittest reported an unaccounted error')
  return counts, outcomes, problems


def stop_group(proc):
  # A browser may still be alive after its worker has crashed or its setup failed.
  if os.name == 'posix':
    try:
      os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
      pass
  elif proc.poll() is None:
    # Terminate the worker tree on Windows, where process groups have no killpg.
    subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True)
    if proc.poll() is None:
      proc.kill()
  proc.wait()


def run_parallel(names, workers, timeout, log_dir, selected=None):
  plan = shards(names, workers)
  planned = [name for group in plan for name in group]
  if not planned or len(set(planned)) != len(planned) or sorted(planned) != sorted(names):
    raise ValueError('the plan must cover every discovered method exactly once')
  if selected is not None and selected > len(plan):
    raise ValueError('the selected shard is empty')
  started = time.monotonic()
  jobs = []
  finished = {}
  total = Counter()
  infrastructure_errors = 0
  outcomes = Counter()
  log_dir.mkdir(parents=True, exist_ok=True)
  logs = Path(tempfile.mkdtemp(prefix='run-', dir=log_dir)).resolve()
  print(f'Worker logs: {logs}', flush=True)
  for i, group in enumerate(plan, 1):
    if selected is None or selected == i:
      print(f'Plan {i}/{workers}: ' + ' '.join(group), flush=True)
  with tempfile.TemporaryDirectory(prefix='lyra-e2e-', dir=os.getenv('LYRA_TEST_TMP')) as root:
    try:
      for i, group in enumerate(plan, 1):
        if selected is not None and i != selected:
          continue
        folder = Path(root).resolve() / f'worker-{i:02d}'
        folder.mkdir()
        (folder / 'shard.json').write_text(json.dumps(group))
        env = dict(os.environ, LYRA_E2E_PARALLEL='1', LYRA_TEST_TMP=str(folder),
                   TMPDIR=str(folder), TEMP=str(folder), TMP=str(folder))
        for key, value in os.environ.items():
          if key.startswith('LYRA_') and key.endswith('_SHOTS') and value:
            shots = Path(value).resolve() / folder.parent.name / folder.name
            shots.mkdir(parents=True, exist_ok=True)
            env[key] = str(shots)
        env['LYRA_E2E_WORKERS'] = str(workers)
        with (logs / (folder.name + '.log')).open('w', encoding='utf-8') as log:
          proc = subprocess.Popen([sys.executable, '-B', __file__, '--run-shard', str(folder)], env=env,
                                  stdout=log, stderr=subprocess.STDOUT, start_new_session=os.name == 'posix')
        jobs.append((proc, folder, group, time.monotonic()))
      while len(finished) < len(jobs):
        for i, (proc, folder, group, begin) in enumerate(jobs):
          if i in finished:
            continue
          elapsed = time.monotonic() - begin
          code = proc.poll()
          expired = code is None and elapsed >= timeout
          if code is None and not expired:
            continue
          stop_group(proc)
          finished[i] = (elapsed, proc.returncode, expired)
        if len(finished) < len(jobs):
          time.sleep(0.1)
      for i, (_, folder, group, _) in enumerate(jobs):
        elapsed, code, expired = finished[i]
        counts, raw, problems = summarize(folder, group, code, expired)
        outcomes.update(raw)
        total.update(counts)
        if (folder / 'results.jsonl').exists():
          shutil.copyfile(folder / 'results.jsonl', logs / (folder.name + '.jsonl'))
        print(f'{folder.name}: {sum(counts.values())}/{len(group)} methods, {elapsed:.1f}s')
        if code or problems or counts['passed'] != len(group):
          infrastructure_errors += int(bool(problems))
          print((logs / (folder.name + '.log')).read_text(encoding='utf-8', errors='replace'), end='')
          for problem in problems:
            print(problem)
    finally:
      for i, (proc, _, _, _) in enumerate(jobs):
        if i not in finished:
          stop_group(proc)
  ran = sum(total.values())
  fixture_errors = outcomes['fixture_errors']
  errors = total['errors'] + fixture_errors
  bad = errors or total['failed'] or total['skipped'] or infrastructure_errors
  print(f"Total: ran={ran} passed={total['passed']} failed={total['failed']} "
        f"errors={errors} skipped={total['skipped']} worker_errors={infrastructure_errors} fixture_errors={fixture_errors}")
  print(f'Ran {ran} tests in {time.monotonic() - started:.3f}s\n')
  if bad:
    # A single method can fail several subtests; the closing line matches unittest's raw counts.
    print(f"FAILED (failures={outcomes['failures'] + outcomes['unexpected_successes']}, "
          f"errors={outcomes['errors'] + infrastructure_errors}, skipped={outcomes['skipped']})")
  else:
    print('OK')
  return int(bool(bad))


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('--workers', default=os.environ.get('LYRA_E2E_WORKERS', '2'), type=int, choices=range(1, 7))
  parser.add_argument('--shard', metavar='I/N', help='repeat only worker I from an N-worker plan')
  parser.add_argument('--log-dir', type=Path, default=Path('build/e2e-logs'))
  parser.add_argument('--timeout', default=1200, type=int, help='maximum seconds per worker')
  parser.add_argument('--run-shard', type=Path, help=argparse.SUPPRESS)
  args = parser.parse_args()
  if args.run_shard:
    return run_worker(args.run_shard)
  selected = None
  if args.shard is not None:
    try:
      selected, args.workers = map(int, args.shard.split('/'))
    except ValueError:
      parser.error('--shard requires I/N')
    if not 1 <= selected <= args.workers:
      parser.error('shard index outside the worker plan')
  if args.timeout <= 0 or not 1 <= args.workers <= 6:
    parser.error('workers must be 1–6 and timeout must be positive')
  if os.getenv('LYRA_BROWSER_TESTS') != '1':
    print('Board browser gate requires LYRA_BROWSER_TESTS=1.', file=sys.stderr)
    return 2
  if os.name != 'posix':
    # The runner relies on POSIX process-group cleanup when a worker crashes or times out.
    print('Parallel browser runner requires POSIX process groups. With LYRA_BROWSER_TESTS=1, run serially:\n'
          'python -B -m unittest server/tests/test_cdp_pool.py server/tests/test_js_modules.py '
          'server/tests/test_board_e2e.py', file=sys.stderr)
    return 2
  names = discover()
  from cdp import find_chrome
  if not find_chrome():
    print('Board browser gate unavailable: install Chrome or Chromium, or set LYRA_CHROME.', file=sys.stderr)
    return 2

  def interrupt(signum, frame):
    raise KeyboardInterrupt
  signal.signal(signal.SIGTERM, interrupt)
  return run_parallel(names, args.workers, args.timeout, args.log_dir, selected)


if __name__ == '__main__':
  sys.exit(main())
