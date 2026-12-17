"""Run one command in its own process tree with a minimal environment, hard limits and, where the host allows it, no
network except loopback. Everything here is for code from the branch under test; the runner's own helpers are trusted.
"""

import json
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from .config import ALWAYS_HIDDEN, inside

HELPERS = Path(__file__).resolve().parent / 'helpers'
CAP = 64 * 1024            # bytes of output kept per command: the tail, which is where a failure is
UNSHARE = ('unshare', '--user', '--map-root-user', '--net', '--pid', '--fork', '--kill-child', '--mount-proc')


class StepResult:
  def __init__(self, argv, rc, output, seconds, timed_out=False, cancelled=False):
    self.argv, self.rc, self.output, self.seconds = argv, rc, output, seconds
    self.timed_out, self.cancelled = timed_out, cancelled

  @property
  def ok(self):
    return self.rc == 0 and not self.timed_out and not self.cancelled


def remove_tree(path):
  """Delete a folder a test has had its hands in: make unreadable folders enterable first, never follow a link."""
  for root, dirs, _ in os.walk(path):
    for name in dirs:
      full = os.path.join(root, name)
      try:
        if stat.S_ISDIR(os.lstat(full).st_mode):
          os.chmod(full, 0o700)
      except OSError:
        pass
  shutil.rmtree(path, ignore_errors=True)


def hidden_paths(cfg):
  """What a test must never see: the runner's state, its secrets and configuration, system sockets, and `hidden_paths`."""
  raw = [cfg['state_dir'], cfg['reporter_token_file'], cfg.get('git_credential_file'), cfg.get('_config_path'),
         os.path.join(cfg['install_dir'], '.git'),               # a clone made with a credential in its URL keeps it here
         *cfg.get('hidden_paths', []), *ALWAYS_HIDDEN]
  real = {os.path.realpath(p) for p in raw if p and os.path.lexists(p)}
  return sorted(p for p in real if not any(p != q and inside(p, q) for q in real))       # a path under another is hidden with it


def isolation_check(cfg):
  """Run the probe inside the real sandbox, exactly as a test would run. (True, summary) or (False, why).

  This is what makes the claims in the runbook true on the host in front of us: the state folder, the secrets and the
  configuration cannot be seen or written, no capability is left, nothing can be mounted or unmounted, and a child user
  namespace shows nothing that is hidden. The service refuses to start when anything differs.
  """
  if not sys.platform.startswith('linux') or shutil.which('unshare') is None:
    return False, 'this host has no Linux unshare; "network_isolation": "off" (development only) is the alternative'
  state, work = Path(cfg['state_dir']), Path(cfg['work_dir'])
  box, canary, run_dir = None, None, None
  try:
    state.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    canary = state / f'.fastci-canary-{secrets.token_hex(6)}'
    canary.write_text('canary', encoding='ascii')                  # must be invisible from inside
    run_dir = Path(tempfile.mkdtemp(prefix='probe-', dir=work))
    box = Sandbox(cfg, run_dir, True)
    spec = {'hidden': [{'path': p, 'kind': 'dir' if os.path.isdir(p) else 'file'} for p in box.hidden],
            'canary': str(canary), 'scratch': str(box.scratch), 'readonly': box.readonly}
    res = box.run([sys.executable, str(HELPERS / 'sandbox_probe.py'), json.dumps(spec)], run_dir, 60, None)
  except (OSError, RuntimeError) as exc:
    return False, f'the sandbox probe could not start: {exc}'
  finally:
    if canary is not None:
      canary.unlink(missing_ok=True)
    if box is not None:
      box.cleanup()
    if run_dir is not None:
      remove_tree(run_dir)
  lines = [ln for ln in res.output.strip().splitlines() if ln.strip()]
  try:
    report = json.loads(lines[-1]) if res.rc == 0 and lines else None
  except ValueError:
    report = None
  if report is None:
    tail = (lines[-1] if lines else 'no output')[:240]
    return False, ('the sandbox probe failed (user namespaces unavailable? see the runbook for the AppArmor setting): '
                   + ('timed out' if res.timed_out else tail))
  if report['problems']:
    return False, '; '.join(report['problems'][:6])
  facts = report['facts']
  warn = [ln for ln in lines[:-1] if 'warning' in ln]
  return True, (f'{len(box.hidden)} paths hidden, no capabilities left, child user namespaces '
                f'{facts.get("nested_user_namespace", "?")}' + (f' ({warn[0][:120]})' if warn else ''))


class _Capture:
  """Keeps the last CAP bytes of a stream, read on a thread so a chatty command can never fill a pipe or memory."""

  def __init__(self, stream):
    self.chunks, self.size, self.dropped = deque(), 0, 0
    self.thread = threading.Thread(target=self._pump, args=(stream,), daemon=True)
    self.thread.start()

  def _pump(self, stream):
    try:
      while True:
        chunk = stream.read1(8192) if hasattr(stream, 'read1') else stream.read(8192)
        if not chunk:
          return
        self.chunks.append(chunk)
        self.size += len(chunk)
        while self.size > CAP and len(self.chunks) > 1:
          self.size -= len(self.chunks.popleft())
          self.dropped += 1
    except (OSError, ValueError):
      return

  def text(self):
    self.thread.join(timeout=2)
    raw = b''.join(self.chunks)[-CAP:]
    head = '[earlier output dropped]\n' if self.dropped else ''
    return head + raw.decode('utf-8', 'replace')


def kill_tree(proc):
  """End a command and everything it started. With the pid namespace that is the whole tree; without it, the group."""
  for sig in (signal.SIGTERM, signal.SIGKILL):
    try:
      os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
      pass
    try:
      proc.wait(timeout=2 if sig == signal.SIGTERM else 5)
      return
    except subprocess.TimeoutExpired:
      continue


class Sandbox:
  def __init__(self, cfg, run_dir, isolate):
    self.cfg, self.run_dir, self.isolate = cfg, Path(run_dir), isolate
    # A short path: tests bind Unix sockets under HOME and TMPDIR, and a socket path is limited to about 100 characters.
    base = cfg.get('scratch_dir') or tempfile.gettempdir()
    self.hidden = hidden_paths(cfg) if isolate else []
    self.readonly = [os.path.realpath(cfg['install_dir'])] if isolate else []
    for visible in (base, str(run_dir), cfg['install_dir']):
      for secret in self.hidden:
        if inside(os.path.realpath(visible), secret):
          raise RuntimeError(f'{visible} lies inside {secret}, which tests must not see; move it or change hidden_paths')
    self.scratch = Path(tempfile.mkdtemp(prefix='fci', dir=base))
    self.home, self.tmp = self.scratch / 'h', self.scratch / 't'
    for d in (self.home, self.tmp):
      d.mkdir(parents=True, exist_ok=True)

  def shard_dirs(self, i):
    home, tmp = self.scratch / f'h{i}', self.scratch / f't{i}'
    for d in (home, tmp):
      d.mkdir(parents=True, exist_ok=True)
    return home, tmp

  def cleanup(self):
    remove_tree(self.scratch)

  def env(self, extra=None):
    env = {'PATH': self.cfg['path'], 'HOME': str(self.home), 'TMPDIR': str(self.tmp), 'LANG': 'C.UTF-8',
           'LC_ALL': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1', 'GIT_TERMINAL_PROMPT': '0',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'CI': '1'}
    env.update(extra or {})
    return env

  def wrap(self, argv):
    limits = ['--cpu', str(self.cfg['cpu_seconds']), '--nproc', str(self.cfg['max_processes']),
              '--fsize', str(self.cfg['max_file_bytes']), '--nofile', '8192']
    policy = []
    if self.isolate:
      for path in self.hidden:
        policy += ['--hide', path]
      for path in self.readonly:
        policy += ['--ro', path]
      policy += ['--net-up', '--no-nested-userns', '--lockdown']
    launcher = [sys.executable, str(HELPERS / 'sandbox_exec.py'), *policy, *limits, '--']
    return [*UNSHARE, *launcher, *argv] if self.isolate else [*launcher, *argv]

  def start(self, argv, cwd, extra_env=None):
    proc = subprocess.Popen(self.wrap(argv), cwd=str(cwd), env=self.env(extra_env), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    return proc, _Capture(proc.stdout)

  def run_many(self, argvs, cwd, timeout, cancel, extra_envs=None):
    """Run commands side by side under one deadline. Returns one StepResult per command, in order."""
    deadline = time.monotonic() + timeout
    running = []
    for i, argv in enumerate(argvs):
      started = time.monotonic()
      proc, cap = self.start(argv, cwd, (extra_envs or {}).get(i))
      running.append((argv, proc, cap, started))
    # Poll every shard, even while the first one is running. Capture completion
    # before teardown so a slow sibling or pipe drain cannot inflate its time.
    finished = {}
    timed_out = cancelled = False
    while True:
      for i, (_, proc, _, _) in enumerate(running):
        if i not in finished and proc.poll() is not None:
          finished[i] = time.monotonic()
      now = time.monotonic()
      if len(finished) == len(running):
        break
      if cancel is not None and cancel.is_set():
        cancelled = True
        break
      if now >= deadline:
        timed_out = True
        break
      time.sleep(min(0.1, deadline - now))
    results = []
    for i, (argv, proc, cap, started) in enumerate(running):
      pending = i not in finished
      seconds = (now if pending else finished[i]) - started
      if pending and proc.poll() is None:
        kill_tree(proc)
      rc = proc.returncode
      text = cap.text()
      proc.stdout.close()
      results.append(StepResult(argv, rc, text, seconds, timed_out and pending, cancelled and pending))
    return results

  def run(self, argv, cwd, timeout, cancel, extra_env=None):
    return self.run_many([argv], cwd, timeout, cancel, {0: extra_env} if extra_env else None)[0]
