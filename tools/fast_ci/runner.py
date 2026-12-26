"""One run: fetch the branch, check it out in a private directory, run the matrix, report as it goes, clean up."""

import re
import sys
import time
import traceback
from pathlib import Path

from . import checks as checks_mod
from .sandbox import Sandbox, remove_tree


class Pins:
  def __init__(self, branch, commit, tree, base_main_sha):
    self.branch, self.commit, self.tree, self.base_main_sha = branch, commit, tree, base_main_sha

  def payload(self):
    return {'branch': self.branch, 'commit_sha': self.commit, 'tree_sha': self.tree, 'base_main_sha': self.base_main_sha}


class RunContext:
  """What the checks need, in one place."""

  def __init__(self, cfg, git, sandbox, scrubber, install, wt, pins, base, changed, cancel, deadline):
    self.cfg, self.git, self.sandbox, self.scrubber = cfg, git, sandbox, scrubber
    self.install, self.wt, self.base, self.changed = Path(install), Path(wt), base, changed
    self.branch, self.commit, self.main_sha = pins.branch, pins.commit, pins.base_main_sha
    self.cancel, self.deadline = cancel, deadline
    self.python = cfg['python'] or sys.executable

  def remaining(self):
    return self.deadline - time.monotonic()

  def timeout(self, suite=None):
    limit = self.cfg['suite_timeout_sec'].get(suite, self.cfg['step_timeout_sec'])
    return max(1.0, min(limit, self.remaining()))

  def scrub(self, text):
    return self.scrubber.scrub(text, worktree=self.wt)

  def sandbox_shard_env(self, i):
    home, tmp = self.sandbox.shard_dirs(i)
    return {'HOME': str(home), 'TMPDIR': str(tmp)}


def summarize(checks):
  """The run's state from its checks: any failure fails it, else any error is an error, else it passed."""
  states = [c['state'] for c in checks]
  if 'failed' in states:
    return 'failed'
  if 'error' in states:
    return 'error'
  return 'passed'


class Executor:
  """hooks.created(pins) -> run_id; hooks.update(state, checks, numbers); both may be slow, neither raises."""

  def __init__(self, cfg, git, scrubber, install, work_dir, isolate, clock=time.monotonic):
    self.cfg, self.git, self.scrubber = cfg, git, scrubber
    self.install, self.work_dir, self.isolate, self.clock = Path(install), Path(work_dir), isolate, clock

  def run_dir(self, branch, sha):
    slug = re.sub(r'[^A-Za-z0-9]+', '-', branch).strip('-')[:40]
    return self.work_dir / 'runs' / f'{int(time.time())}-{slug}-{sha[:8]}'

  def fetch_pins(self, job):
    commit, main_sha = self.git.fetch(job.branch)
    return Pins(job.branch, commit, self.git.tree(commit), main_sha)

  def execute(self, job, cancel, hooks):
    """Returns (state, checks). Raises GitError before a run exists (nothing was reported)."""
    pins = self.fetch_pins(job)
    run_dir = self.run_dir(job.branch, pins.commit)
    run_dir.mkdir(parents=True, exist_ok=True)
    started = self.clock()
    deadline = started + self.cfg['run_timeout_sec']
    done = []
    state, run_id, sandbox = 'error', None, None
    try:
      run_id = hooks.created(pins, run_dir)
      try:
        hooks.update('running', done, {})
        base = self.git.base_for(job.branch, pins.commit, pins.base_main_sha)
        changed = self.git.changed(base, pins.commit)
        wt = run_dir / 'wt'
        self.git.checkout(wt, job.branch, pins.commit)
        sandbox = Sandbox(self.cfg, run_dir, self.isolate)
        ctx = RunContext(self.cfg, self.git, sandbox, self.scrubber, self.install, wt, pins, base, changed, cancel, deadline)
        checks_obj = checks_mod.Checks(ctx)
        plan = checks_obj.plan()
        has_reusable = any(name in checks_mod.REUSABLE_SUITES for name, _ in plan)
        lookup_cache = getattr(hooks, 'lookup_cache', None)
        cached_suites = lookup_cache(pins) if (has_reusable and callable(lookup_cache)) else None
        reused_sources = {}
        numbers = {}
        for name, fn in plan:
          if cancel.is_set():
            break
          if cached_suites and name in checks_mod.REUSABLE_SUITES and name in cached_suites:
            src = cached_suites[name]
            # Never reuse a server suite that excluded test_js_modules unless static js suite is also verified or active.
            unsafe_server = (name == 'server suite' and 'static' not in checks_obj.suites
                             and src.get('excluded_static') and 'static js suite' not in cached_suites)
            if not unsafe_server:
              note = f"reused from {src['branch']} @ {src['commit'][:7]}"
              if src.get('summary'):
                note += f" ({src['summary']})"
              done.append({'name': name, 'state': 'passed', 'duration_ms': 0, 'excerpt': note})
              reused_sources[name] = src
              hooks.update('running', done, numbers)
              continue
          if ctx.remaining() <= 1:
            done.append({'name': name, 'state': 'error', 'excerpt': 'not run: the run time limit was reached'})
            continue
          t0 = self.clock()
          try:
            out = fn()
          except checks_mod.Skip:
            continue
          except Exception as exc:                                     # a bug in a check is an error of that check
            out = checks_mod.Outcome('error', ctx.scrub(f'{type(exc).__name__}: {exc}\n' + traceback.format_exc()[-800:]))
          done.append({'name': name, 'state': out.state, 'duration_ms': int((self.clock() - t0) * 1000),
                       **({'excerpt': out.excerpt} if out.excerpt else {})})
          numbers.update({k: v for k, v in out.extra.items() if v is not None})
          hooks.update('running', done, numbers)
        state = 'cancelled' if cancel.is_set() else summarize(done)
        hooks.update(state, done, numbers)
        if state == 'passed' and not cancel.is_set():
          record_cache = getattr(hooks, 'record_cache', None)
          if callable(record_cache):
            record_cache(pins, state, done, reused_sources=reused_sources, suites=checks_obj.suites)
      except Exception as exc:                                         # noqa: BLE001 - the run must still be closed
        done.append({'name': 'runner', 'state': 'error',
                     'excerpt': self.scrubber.scrub(f'{type(exc).__name__}: {exc}', worktree=run_dir / 'wt')})
        state = 'error'
        hooks.update(state, done, {})
    finally:
      if sandbox is not None:
        sandbox.cleanup()
      remove_tree(run_dir)
    return state, done, run_id
