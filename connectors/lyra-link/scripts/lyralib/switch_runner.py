# =============================================================================
# switch_runner.py: Runs one model switch hook under a hard time limit and
#   writes its exact result next to the request. Started by
#   model_adapter.apply_config in its own session/process group, so it outlives
#   a killed daemon; on POSIX it keeps the inherited turn lock until the hook is
#   gone, so no new turn starts while a switch can still take effect.
#   The hook starts only after the controller confirms it recorded this runner
#   (confirm_path). Its whole process tree is tracked, not just its first pid:
#   the runner starts a gate process (its own process group on POSIX; on
#   Windows assigned to the controller's named Job Object), records it, and
#   only then writes "go" on the gate's stdin. The gate then becomes the hook
#   (exec on POSIX, so pid == pgid; a child inside the job on Windows). If
#   anything fails before "go", the gate's tree is stopped and the hook never
#   runs. The runner waits for the whole group or job to end (within the time
#   limit) before it writes the result. Standard library only.
# =============================================================================

import json
import os
import signal
import subprocess
import sys
import tempfile
import time


# --- process groups (POSIX) ----------------------------------------------------

def group_alive(pgid):
  """True while any process is left in the process group (os.killpg, not the leader's pid)."""
  try:
    os.killpg(pgid, 0)
    return True
  except ProcessLookupError:
    return False
  except PermissionError:
    return True


# --- job objects (Windows) -----------------------------------------------------

if os.name == 'nt':
  import ctypes
  from ctypes import wintypes

  _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
  JOB_OBJECT_ALL_ACCESS = 0x1F001F
  JOB_OBJECT_QUERY = 0x0004
  JOB_OBJECT_TERMINATE = 0x0008
  JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
  JOB_BASIC_ACCOUNTING = 1          # JobObjectBasicAccountingInformation
  JOB_EXTENDED_LIMITS = 9           # JobObjectExtendedLimitInformation
  ERROR_FILE_NOT_FOUND = 2

  class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
      'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
      'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

  class _BasicLimits(ctypes.Structure):  # natural alignment: 64 bytes on x64
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD),
                ('SchedulingClass', wintypes.DWORD)]

  class _ExtendedLimits(ctypes.Structure):  # 144 bytes on x64
    _fields_ = [('BasicLimitInformation', _BasicLimits), ('IoInfo', _IoCounters),
                ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]

  class _Accounting(ctypes.Structure):
    _fields_ = [('TotalUserTime', ctypes.c_int64), ('TotalKernelTime', ctypes.c_int64),
                ('ThisPeriodTotalUserTime', ctypes.c_int64), ('ThisPeriodTotalKernelTime', ctypes.c_int64),
                ('TotalPageFaultCount', wintypes.DWORD), ('TotalProcesses', wintypes.DWORD),
                ('ActiveProcesses', wintypes.DWORD), ('TotalTerminatedProcesses', wintypes.DWORD)]

  _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
  _k32.CreateJobObjectW.restype = wintypes.HANDLE
  _k32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
  _k32.OpenJobObjectW.restype = wintypes.HANDLE
  _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
  _k32.AssignProcessToJobObject.restype = wintypes.BOOL
  _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
  _k32.SetInformationJobObject.restype = wintypes.BOOL
  _k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
  _k32.QueryInformationJobObject.restype = wintypes.BOOL
  _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
  _k32.TerminateJobObject.restype = wintypes.BOOL
  _k32.CloseHandle.argtypes = [wintypes.HANDLE]
  _k32.CloseHandle.restype = wintypes.BOOL


class Job:
  """A named Windows Job Object (one handle)."""

  def __init__(self, handle, name):
    self.handle, self.name = handle, name

  @classmethod
  def create(cls, name):
    handle = _k32.CreateJobObjectW(None, name)
    if not handle:
      raise ctypes.WinError(ctypes.get_last_error())
    return cls(handle, name)

  @classmethod
  def open(cls, name, access=None):
    handle = _k32.OpenJobObjectW(JOB_OBJECT_ALL_ACCESS if access is None else access, False, name)
    if not handle:
      raise ctypes.WinError(ctypes.get_last_error())
    return cls(handle, name)

  def kill_on_close(self):
    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not _k32.SetInformationJobObject(self.handle, JOB_EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)):
      raise ctypes.WinError(ctypes.get_last_error())

  def assign(self, proc):
    if not _k32.AssignProcessToJobObject(self.handle, int(proc._handle)):
      raise ctypes.WinError(ctypes.get_last_error())

  def active(self):
    info = _Accounting()
    if not _k32.QueryInformationJobObject(self.handle, JOB_BASIC_ACCOUNTING, ctypes.byref(info),
                                          ctypes.sizeof(info), None):
      raise ctypes.WinError(ctypes.get_last_error())
    return int(info.ActiveProcesses)

  def terminate(self, code=1):
    _k32.TerminateJobObject(self.handle, code)

  def close(self):
    if self.handle:
      _k32.CloseHandle(self.handle)
      self.handle = None


def job_active(name, handle=None):
  """True while the named job still has processes (a job that no longer exists has none)."""
  if os.name != 'nt' or not name:
    return False
  if handle is not None:
    return Job(handle, name).active() > 0
  raw = _k32.OpenJobObjectW(JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE, False, name)
  if not raw:
    return ctypes.get_last_error() != ERROR_FILE_NOT_FOUND
  job = Job(raw, name)
  try:
    return job.active() > 0
  finally:
    job.close()


def job_terminate(name, handle=None):
  if os.name != 'nt' or not name:
    return
  if handle is not None:
    Job(handle, name).terminate()
    return
  raw = _k32.OpenJobObjectW(JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE, False, name)
  if raw:
    job = Job(raw, name)
    try:
      job.terminate()
    finally:
      job.close()


# --- the switch ------------------------------------------------------------------

def _wait_until(done, deadline):
  while not done():
    if time.monotonic() >= deadline:
      return False
    time.sleep(0.05)
  return True


def wait_confirmed(path, timeout):
  return _wait_until(lambda: os.path.exists(path), time.monotonic() + timeout)


def write_result(path, value):
  fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or '.', prefix='.tmp-')
  try:
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
      json.dump(value, fh)
    os.replace(tmp, path)
  finally:
    if os.path.exists(tmp):
      os.unlink(tmp)


def _start(spec, spec_path, env):
  """Start the gate, register it (job membership on Windows, then the hook record), and only then
  tell it to run the hook. Any failure before that stops the gate's whole tree and re-raises."""
  job = Job.open(spec['job_name']) if os.name == 'nt' else None
  try:
    if job is not None:
      job.kill_on_close()           # if the controller and this runner both die, the tree dies too
      group = {'creationflags': getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)}
    else:
      group = {'start_new_session': True}
    proc = subprocess.Popen([sys.executable, '-B', os.path.abspath(__file__), '--gate', spec_path], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group)
  except BaseException:
    if job is not None:
      job.close()
    raise
  try:
    if job is not None:
      job.assign(proc)
      record = {'pid': proc.pid, 'job': spec['job_name']}
    else:
      record = {'pid': proc.pid, 'pgid': proc.pid, 'group': True}
    write_result(spec['hook_pid_path'], record)
    proc.stdin.write(b'go\n')       # registered: only now may the gate become the hook
    proc.stdin.flush()
    proc.stdin.close()
    proc.stdin = None
  except BaseException:
    if proc.stdin is not None:
      try:
        proc.stdin.close()
      except OSError:
        pass
      proc.stdin = None
    _stop_tree(proc, job)
    proc.wait()
    _wait_until(lambda: not _tree_alive(proc, job), time.monotonic() + 2)
    if job is not None:
      job.close()
    raise
  return proc, job


def _stop_tree(proc, job):
  try:
    if job is not None:
      job.terminate()
    elif os.name == 'posix':
      os.killpg(proc.pid, signal.SIGKILL)
  except OSError:
    pass
  try:
    proc.kill()
  except OSError:
    pass


def _tree_alive(proc, job):
  if job is not None:
    return job.active() > 0
  return group_alive(proc.pid) if os.name == 'posix' else proc.poll() is None


def run(spec, spec_path):
  if not wait_confirmed(spec['confirm_path'], spec.get('confirm_timeout', 5)):
    return {'started': False, 'error': 'the controller never confirmed this switch; the hook was not started'}
  env = {**os.environ, **spec.get('env', {})}
  deadline = time.monotonic() + spec['timeout']
  try:
    proc, job = _start(spec, spec_path, env)
  except OSError as e:
    return {'started': False, 'error': f'switch hook did not run: {e}'}
  try:
    timed_out = False
    try:
      out, err = proc.communicate(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
      timed_out = True
      _stop_tree(proc, job)
      out, err = proc.communicate()
    # Whatever the hook left running (a worker it started) is part of the switch: wait for it
    # within the time limit, or stop it.
    if not timed_out and not _wait_until(lambda: not _tree_alive(proc, job), deadline):
      timed_out = True
      _stop_tree(proc, job)
    _wait_until(lambda: not _tree_alive(proc, job), time.monotonic() + 5)
    return {'started': True, 'timed_out': timed_out, 'returncode': proc.returncode,
            'stdout': (out or b'').decode('utf-8', 'replace')[-8000:],
            'stderr': (err or b'').decode('utf-8', 'replace')[-8000:]}
  finally:
    if job is not None:
      job.close()


def gate(spec_path):
  """The gate process: becomes the hook only after the runner writes "go" on its stdin (an EOF,
  from a runner that died first, or anything else means the hook never runs)."""
  line = sys.stdin.readline().strip()
  if line != 'go':
    return 125
  with open(spec_path, encoding='utf-8') as fh:
    spec = json.load(fh)
  argv = spec['argv']
  try:
    if os.name == 'posix':
      null = os.open(os.devnull, os.O_RDONLY)
      os.dup2(null, 0)
      os.close(null)
      os.execvpe(argv[0], argv, os.environ)   # same pid, so pid == pgid stays true for the hook
    return subprocess.call(argv, stdin=subprocess.DEVNULL)
  except OSError as e:
    sys.stderr.write(f'switch hook did not run: {e}\n')
    return 127


def main(spec_path):
  with open(spec_path, encoding='utf-8') as fh:
    spec = json.load(fh)
  try:
    result = run(spec, spec_path)
  except Exception as e:  # noqa: BLE001  always leave a result behind
    result = {'started': False, 'error': f'switch runner failed: {e!r}'}
  write_result(spec['result_path'], result)
  return 0


if __name__ == '__main__':
  if len(sys.argv) > 1 and sys.argv[1] == '--gate':
    sys.exit(gate(sys.argv[2]))
  sys.exit(main(sys.argv[1]))
