#!/usr/bin/env python3
"""Run inside the sandbox, as a test would be, and report what a test could still see or do (trusted, stdlib only).

Usage: sandbox_probe.py SPEC_JSON
SPEC: {"hidden": [{"path": ..., "kind": "dir"|"file"}], "canary": path, "scratch": dir, "readonly": [dir]}
Prints JSON: {"problems": [str], "facts": {...}}. No problems means the sandbox did what the runbook says.
The service runs this at start and in `check`, and refuses to start when it reports anything.
"""
import ctypes
import json
import os
import socket
import sys
import tempfile

CLONE_NEWNS, CLONE_NEWUSER = 0x00020000, 0x10000000
MS_BIND, MS_REC, MS_PRIVATE = 4096, 16384, 1 << 18


def capabilities():
  out = {}
  with open('/proc/self/status', encoding='ascii') as handle:
    for line in handle:
      key, _, value = line.partition(':')
      if key.startswith('Cap') or key == 'NoNewPrivs':
        out[key] = value.strip()
  return out


def check_identity(problems, facts):
  facts['pid'] = os.getpid()
  if os.getpid() != 1:
    problems.append('the test is not the first process of its own process namespace')
  names = sorted(name for _, name in socket.if_nameindex())
  facts['interfaces'] = names
  if names != ['lo']:
    problems.append(f'network interfaces other than loopback are visible: {names}')


def check_capabilities(problems, facts):
  status = capabilities()
  facts['capabilities'] = {k: v for k, v in status.items() if k != 'NoNewPrivs'}
  for key in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb'):
    if key not in status or int(status[key], 16) != 0:
      problems.append(f'{key} is {status.get(key, "missing")}: the test still holds capabilities')
  if status.get('NoNewPrivs') != '1':
    problems.append('no_new_privs is not set')


def check_hidden(problems, hidden):
  for item in hidden:
    path, kind = item['path'], item['kind']
    if kind == 'dir':
      try:
        names = os.listdir(path)
      except OSError:
        names = []
      if names:
        problems.append(f'{path} still lists {len(names)} entries inside the sandbox')
      try:
        with open(os.path.join(path, '.probe-write'), 'w', encoding='ascii') as handle:
          handle.write('x')
        problems.append(f'{path} is writable inside the sandbox')
      except OSError:
        pass
    else:
      try:
        with open(path, 'rb') as handle:
          if handle.read(1):
            problems.append(f'{path} is readable inside the sandbox')
      except OSError:
        pass


def check_canary(problems, canary):
  if canary and os.path.lexists(canary):
    problems.append('a file placed in the state folder just now is visible inside the sandbox')


def check_writable(problems, scratch, readonly):
  probe = os.path.join(scratch, '.probe-ok')
  try:
    with open(probe, 'w', encoding='ascii') as handle:
      handle.write('x')
    os.unlink(probe)
  except OSError as exc:
    problems.append(f'the throwaway folder is not writable: {exc}')
  for folder in readonly:
    try:
      with open(os.path.join(folder, '.probe-write'), 'w', encoding='ascii') as handle:
        handle.write('x')
      os.unlink(os.path.join(folder, '.probe-write'))
      problems.append(f'{folder} is writable inside the sandbox')
    except OSError:
      pass


def prepare_libc(libc):
  libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
  libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
  libc.unshare.argtypes = [ctypes.c_int]
  return libc


def check_mounts(problems, libc, scratch, hidden):
  """A test must not be able to mount anything or take a hiding mount away."""
  prepare_libc(libc)
  target = os.path.join(scratch, '.probe-mount')
  os.makedirs(target, exist_ok=True)
  if libc.mount(b'tmpfs', os.fsencode(target), b'tmpfs', 0, None) == 0:
    problems.append('a test can mount filesystems')
    libc.umount2(os.fsencode(target), 2)
  for item in hidden:
    if item['kind'] == 'dir' and libc.umount2(os.fsencode(item['path']), 2) == 0:
      problems.append(f'a test can unmount the hiding mount over {item["path"]}')
      break


def check_nested(problems, facts, libc, scratch, canary):
  """A child user namespace must either be refused or still not show what is hidden underneath."""
  prepare_libc(libc)
  # The mount point must be reachable by the unmapped user the child becomes, so not under the 0700 throwaway folder.
  reveal = next((d for d in (tempfile.mkdtemp(prefix='fcr', dir=base) for base in ('/tmp', '/dev/shm') if os.access(base, os.W_OK))), None)
  if reveal is None:
    problems.append('no world-searchable folder to run the child namespace check in')
    return
  os.chmod(reveal, 0o755)
  pid = os.fork()
  if pid == 0:
    try:
      if libc.unshare(CLONE_NEWUSER | CLONE_NEWNS) != 0:
        os._exit(10)                                              # refused
      libc.mount(None, b'/', None, MS_REC | MS_PRIVATE, None)
      if libc.mount(b'/', os.fsencode(reveal), None, MS_BIND, None) != 0:
        os._exit(11)                                              # the plain copy of / is refused
      os._exit(12 if canary and os.path.lexists(reveal + canary) else 13)
    except BaseException:                                         # noqa: BLE001 - any failure is reported below
      os._exit(14)
  code = os.WEXITSTATUS(os.waitpid(pid, 0)[1])
  try:
    os.rmdir(reveal)
  except OSError:
    pass
  facts['nested_user_namespace'] = {10: 'refused', 11: 'refused to copy the root mount', 13: 'copy shows nothing hidden'}.get(code, f'code {code}')
  if code == 12:
    problems.append('a child user namespace can see through the hiding mounts')
  elif code not in (10, 11, 13):
    problems.append(f'the child user namespace check did not finish (code {code})')


def main(argv):
  spec = json.loads(argv[0])
  problems, facts = [], {}
  libc = ctypes.CDLL(None, use_errno=True)
  checks = (('identity', lambda: check_identity(problems, facts)),
            ('capabilities', lambda: check_capabilities(problems, facts)),
            ('hidden paths', lambda: check_hidden(problems, spec['hidden'])),
            ('canary', lambda: check_canary(problems, spec.get('canary'))),
            ('writable', lambda: check_writable(problems, spec['scratch'], spec.get('readonly', []))),
            ('mounts', lambda: check_mounts(problems, libc, spec['scratch'], spec['hidden'])),
            ('nested namespaces', lambda: check_nested(problems, facts, libc, spec['scratch'], spec.get('canary'))))
  for name, run in checks:
    try:
      run()
    except Exception as exc:                                      # noqa: BLE001 - a probe that cannot run is a failure
      problems.append(f'the {name} check could not run: {type(exc).__name__}: {exc}')
  json.dump({'problems': problems, 'facts': facts}, sys.stdout)
  return 0


if __name__ == '__main__':
  sys.exit(main(sys.argv[1:]))
