#!/usr/bin/env python3
"""Launcher run inside the sandbox: hide the runner's secrets, give up every privilege, then run the command.

It runs as the first process of a fresh user, network, pid and mount namespace (see sandbox.py), where the service
user is mapped to root. That root owns the namespace, so before it executes anything from the branch under test it:

  1. makes each --ro path read-only (the pinned install). This comes first: a plain bind mount made after a hide would
     show what the hide covers;
  2. hides each --hide path: a folder gets an empty read-only tmpfs mounted over it, a file gets /dev/null bound over
     it. Nothing underneath can be reached again: the test has no capability to unmount, and a mount it could copy in
     a child namespace of its own stays locked there;
  3. brings loopback up, sets resource limits, and stops child user namespaces being created (best effort; the probe
     in sandbox_probe.py checks the result);
  4. drops every capability, forbids gaining any (no_new_privs, no-root secure bits), then runs the command as a
     child so PID 1 can reap orphaned descendants while the command is still running.

The command therefore runs as an unprivileged owner of the files it may touch and cannot mount, unmount or chown.
Anything that fails before the exec ends the launcher with status 125 and the command never runs.

Usage: sandbox_exec.py [--net-up] [--hide PATH]... [--ro PATH]... [--no-nested-userns] [--lockdown]
                       [--cpu SEC] [--nproc N] [--fsize BYTES] [--nofile N] -- COMMAND [ARG...]
(trusted, stdlib only)
"""
import ctypes
import fcntl
import os
import resource
import signal
import socket
import struct
import sys

SIOCGIFFLAGS, SIOCSIFFLAGS, IFF_UP = 0x8913, 0x8914, 0x1

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_REMOUNT, MS_BIND = 32, 4096
MS_NOATIME, MS_NODIRATIME, MS_RELATIME = 1024, 2048, 1 << 21
PR_CAPBSET_DROP, PR_SET_SECUREBITS, PR_SET_NO_NEW_PRIVS, PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL = 24, 28, 38, 47, 4
# SECBIT_NOROOT | SECBIT_NOROOT_LOCKED | SECBIT_NO_CAP_AMBIENT_RAISE | SECBIT_NO_CAP_AMBIENT_RAISE_LOCKED:
# after the exec, uid 0 gets no capabilities from being root, and nothing can change that.
SECUREBITS = 1 | 2 | 64 | 128
EINVAL = 22
# statvfs f_flag bits (Linux values) and the mount flags that must be passed again to remount that mount read-only.
STATVFS_TO_MS = ((2, MS_NOSUID), (4, MS_NODEV), (8, MS_NOEXEC), (1024, MS_NOATIME), (2048, MS_NODIRATIME),
                 (4096, MS_RELATIME))


class SandboxError(RuntimeError):
  pass


class Kernel:
  """The Linux calls the launcher makes. Tests replace this class with a recorder."""

  def __init__(self):
    self.libc = ctypes.CDLL(None, use_errno=True)
    self.libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
    self.libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]

  @staticmethod
  def _b(value):
    return None if value is None else os.fsencode(value)

  def mount(self, source, target, fstype, flags, data=None):
    if self.libc.mount(self._b(source), self._b(target), self._b(fstype), flags, self._b(data)) != 0:
      err = ctypes.get_errno()
      raise OSError(err, os.strerror(err), target)

  def prctl(self, option, arg2=0, arg3=0, arg4=0, arg5=0, ignore=()):
    if self.libc.prctl(option, arg2, arg3, arg4, arg5) != 0:
      err = ctypes.get_errno()
      if err not in ignore:
        raise OSError(err, os.strerror(err), f'prctl {option}')

  def mount_flags(self, path):
    flags = os.statvfs(path).f_flag
    return sum(ms for st, ms in STATVFS_TO_MS if flags & st)

  def clear_capabilities(self):
    # Linux capability ABI v3: (version, self), then two sets of (effective, permitted, inheritable) words.
    header = (ctypes.c_uint32 * 2)(0x20080522, 0)
    data = (ctypes.c_uint32 * 6)()
    if not hasattr(self.libc, 'capset'):
      raise SandboxError('capset unavailable')
    if self.libc.capset(header, data) != 0:
      err = ctypes.get_errno()
      raise OSError(err, os.strerror(err), 'capset')

  def cap_last(self):
    try:
      with open('/proc/sys/kernel/cap_last_cap', encoding='ascii') as handle:
        return int(handle.read())
    except (OSError, ValueError):
      return 63


def loopback_up():
  sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  try:
    flags = struct.unpack('16sH', fcntl.ioctl(sock, SIOCGIFFLAGS, struct.pack('16sH', b'lo', 0)))[1]
    fcntl.ioctl(sock, SIOCSIFFLAGS, struct.pack('16sH', b'lo', flags | IFF_UP))
  finally:
    sock.close()


def hide(kernel, path):
  """Make `path` unreadable and unwritable for everything started from here on. A missing path has nothing to hide."""
  path = os.path.realpath(path)
  if os.path.isdir(path):
    kernel.mount('tmpfs', path, 'tmpfs', MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC, 'size=16k,mode=0555')
  elif os.path.lexists(path):
    kernel.mount(os.devnull, path, None, MS_BIND, None)


def read_only(kernel, path):
  path = os.path.realpath(path)
  if not os.path.isdir(path):
    return
  kernel.mount(path, path, None, MS_BIND, None)
  kernel.mount(None, path, None, MS_REMOUNT | MS_BIND | MS_RDONLY | kernel.mount_flags(path), None)


def block_nested_userns(write=None):
  """Writing 0 to this namespace's own limit stops any process in it creating another user namespace."""
  try:
    if write is None:
      with open('/proc/sys/user/max_user_namespaces', 'w', encoding='ascii') as handle:
        handle.write('0')
    else:
      write()
    return True
  except OSError as exc:
    print(f'sandbox_exec: warning: cannot limit nested user namespaces ({exc}); relying on locked mounts', file=sys.stderr)
    return False


def drop_privileges(kernel):
  kernel.prctl(PR_SET_SECUREBITS, SECUREBITS)
  for cap in range(kernel.cap_last() + 1):
    kernel.prctl(PR_CAPBSET_DROP, cap, ignore=(EINVAL,))           # EINVAL: a capability this kernel does not have
  kernel.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL)
  kernel.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
  kernel.clear_capabilities()  # Dropping the bounding set alone takes effect on exec. PID 1 stays here.


def set_limits(limits):
  for flag, res in (('--cpu', resource.RLIMIT_CPU), ('--nproc', resource.RLIMIT_NPROC),
                    ('--fsize', resource.RLIMIT_FSIZE), ('--nofile', resource.RLIMIT_NOFILE)):
    if flag in limits:
      hard = resource.getrlimit(res)[1]
      value = limits[flag] if hard == resource.RLIM_INFINITY else min(limits[flag], hard)   # never above the host's own cap
      resource.setrlimit(res, (value, value))


def parse(argv):
  opts = {'net_up': False, 'hide': [], 'ro': [], 'nested': False, 'lockdown': False, 'limits': {}}
  i = 0
  while i < len(argv) and argv[i] != '--':
    flag = argv[i]
    if flag == '--net-up':
      opts['net_up'] = True
    elif flag == '--no-nested-userns':
      opts['nested'] = True
    elif flag == '--lockdown':
      opts['lockdown'] = True
    elif flag in ('--hide', '--ro') and i + 1 < len(argv):
      opts[flag[2:]].append(argv[i + 1])
      i += 1
    elif flag in ('--cpu', '--nproc', '--fsize', '--nofile') and i + 1 < len(argv):
      opts['limits'][flag] = int(argv[i + 1])
      i += 1
    else:
      raise SandboxError(f'unknown argument {flag}')
    i += 1
  if not argv[i + 1:]:
    raise SandboxError('no command')
  return opts, argv[i + 1:]


def fork_and_reap():
  """Return None in the command child and its shell exit status in the namespace init."""
  child = None

  def forward(signum, frame):
    if child:
      try:
        os.kill(child, signum)
      except ProcessLookupError:  # The child exited as we forwarded the signal.
        pass

  # Neither process should handle a signal until it knows which side of the fork it is on.
  signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
  previous = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
  try:
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    for sig in signals:
      signal.signal(sig, forward)
    child = os.fork()
    if child == 0:
      for sig in signals:
        signal.signal(sig, signal.SIG_DFL)
  finally:
    signal.pthread_sigmask(signal.SIG_SETMASK, previous)
  if child == 0:
    return None

  # Once the command exits, drain zombies without waiting for live stragglers. Linux terminates the
  # remaining namespace processes when PID 1 exits.
  result = None
  while True:
    try:
      pid, status = os.waitpid(-1, 0 if result is None else os.WNOHANG)
    except InterruptedError:
      continue
    except ChildProcessError:
      return 125 if result is None else result
    if pid == 0:
      return result
    if pid == child:
      child = None
      code = os.waitstatus_to_exitcode(status)
      result = 128 - code if code < 0 else code


def main(argv, kernel=None, execvp=os.execvp):
  try:
    opts, cmd = parse(argv)
  except (SandboxError, ValueError) as exc:
    print(f'sandbox_exec: {exc}', file=sys.stderr)
    return 125
  try:
    if opts['hide'] or opts['ro'] or opts['lockdown']:
      kernel = kernel or Kernel()
    for path in opts['ro']:                         # while this process is still root of the namespace; read-only first,
      read_only(kernel, path)                       # because a bind mount made after a hide would show what it covers
    for path in opts['hide']:
      hide(kernel, path)
    if opts['net_up']:
      loopback_up()
    set_limits(opts['limits'])
    if opts['nested']:
      block_nested_userns()
    if opts['lockdown']:
      drop_privileges(kernel)
    # The pinned startup probe checks that unshare made this process PID 1. Keep that check intact.
    probe = os.path.join(os.path.dirname(__file__), 'sandbox_probe.py')
    is_probe = len(cmd) == 3 and cmd[:2] == [sys.executable, probe]
    if os.getpid() == 1 and not is_probe:
      result = fork_and_reap()
      if result is not None:
        return result
    execvp(cmd[0], cmd)
  except (OSError, ValueError, SandboxError) as exc:
    print(f'sandbox_exec: cannot prepare the sandbox: {exc}', file=sys.stderr)
    return 125
  return 125


if __name__ == '__main__':
  sys.exit(main(sys.argv[1:]))
