# =============================================================================
# switch_runner.py: Runs one model switch hook under a hard time limit and
#   writes its exact result next to the request. Started by
#   model_adapter.apply_config in its own session/process group, so it outlives
#   a killed daemon; on POSIX it keeps the inherited turn lock until the hook is
#   gone, so no new turn starts while a switch can still take effect.
#   The hook starts only after the controller confirms it recorded this runner
#   (confirm_path); it records the hook's pid (hook_pid_path) so a watchdog or
#   recovery can stop the hook's process tree. Standard library only.
# =============================================================================

import json
import os
import signal
import subprocess
import sys
import tempfile
import time


def _kill_tree(proc):
  try:
    if os.name == 'posix':
      os.killpg(proc.pid, signal.SIGKILL)
    else:
      subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
  except OSError:
    pass
  try:
    proc.kill()
  except OSError:
    pass


def wait_confirmed(path, timeout):
  deadline = time.monotonic() + timeout
  while not os.path.exists(path):
    if time.monotonic() >= deadline:
      return False
    time.sleep(0.02)
  return True


def run(spec):
  if not wait_confirmed(spec['confirm_path'], spec.get('confirm_timeout', 5)):
    return {'started': False, 'error': 'the controller never confirmed this switch; the hook was not started'}
  if os.name == 'posix':
    group = {'start_new_session': True}
  else:
    group = {'creationflags': getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)}
  try:
    proc = subprocess.Popen(spec['argv'], env={**os.environ, **spec.get('env', {})}, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group)
  except OSError as e:
    return {'started': False, 'error': f'switch hook did not run: {e}'}
  try:
    write_result(spec['hook_pid_path'], {'pid': proc.pid, 'group': os.name == 'posix'})
  except OSError:
    pass
  timed_out = False
  try:
    out, err = proc.communicate(timeout=spec['timeout'])
  except subprocess.TimeoutExpired:
    timed_out = True
    _kill_tree(proc)
    out, err = proc.communicate()
  return {'started': True, 'timed_out': timed_out, 'returncode': proc.returncode,
          'stdout': (out or b'').decode('utf-8', 'replace')[-8000:],
          'stderr': (err or b'').decode('utf-8', 'replace')[-8000:]}


def write_result(path, value):
  fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or '.', prefix='.tmp-')
  try:
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
      json.dump(value, fh)
    os.replace(tmp, path)
  finally:
    if os.path.exists(tmp):
      os.unlink(tmp)


def main(spec_path):
  with open(spec_path, encoding='utf-8') as fh:
    spec = json.load(fh)
  try:
    result = run(spec)
  except Exception as e:  # noqa: BLE001  always leave a result behind
    result = {'started': False, 'error': f'switch runner failed: {e!r}'}
  write_result(spec['result_path'], result)
  return 0


if __name__ == '__main__':
  sys.exit(main(sys.argv[1]))
