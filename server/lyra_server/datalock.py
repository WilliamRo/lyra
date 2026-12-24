# =============================================================================
# datalock.py: One server per data folder (Task #462).
#
# `serve` holds an operating-system lock on board.lock for as long as it lives, so two servers can never share one
# database, and a leftover file or a reused process id can't fool anyone. The file says who holds it, and is empty until
# a starting server has said so.
# =============================================================================

import hashlib
import json
import os
from pathlib import Path
import time


NAME = 'board.lock'
_WINDOWS_BYTE = 1 << 20                 # far past the text, which other programs must still be able to read


def _try(fh, shared=False):
  """True when locked, False when somebody else holds it. Raises OSError where the disk has no locks."""
  if os.name == 'nt':
    import msvcrt
    fh.seek(_WINDOWS_BYTE)
    try:
      msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
      return False
    return True
  import fcntl
  try:
    fcntl.flock(fh, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
  except BlockingIOError:
    return False
  return True


def holder(folder):
  """What the running server wrote about itself, or None when no server holds the folder."""
  try:
    with open(folder / NAME, 'rb+' if os.name == 'nt' else 'rb') as fh:
      if _try(fh, shared=True):
        return None
      fh.seek(0)
      raw = fh.read(4096)
  except OSError:
    return None
  try:
    out = json.loads(raw)
  except ValueError:
    out = {}
  return out if isinstance(out, dict) else {}


def take(folder, wait=10):
  """Lock the folder and return the open file; keep it for as long as the server runs.

  A server that was just told to stop frees its port a little before it exits, so wait for it."""
  folder.mkdir(parents=True, exist_ok=True)
  fh = open(folder / NAME, 'ab+')
  try:
    os.chmod(folder / NAME, 0o600)
    end = time.monotonic() + wait
    while not _try(fh):
      if time.monotonic() >= end:
        who = holder(folder) or {}
        raise RuntimeError('another Lyra server%s is already using %s' % (
          ' (process %s, port %s)' % (who['pid'], who['port']) if who.get('pid') and who.get('port') else '', folder))
      time.sleep(.1)
    fh.truncate(0)                      # until `describe`, or the last server's process id would pass for ours
  except RuntimeError:
    fh.close()
    raise
  except OSError as exc:                # a network disk without locks: run as before
    import logging
    logging.getLogger('lyra').warning('cannot lock %s: %s', folder, exc)
  return fh


def code():
  """Changes whenever the installed server does. A running server recorded the one it was started from. Never a reason not to start."""
  root, h = Path(__file__).resolve().parent, hashlib.sha256()
  for p in sorted(root.rglob('*')):
    name = p.relative_to(root).as_posix()
    if '__pycache__' in name or p.name.startswith('.') or not p.is_file():
      continue
    try:
      data = p.read_bytes()
    except OSError:
      data = b''
    h.update(b'%s\0%d\0' % (os.fsencode(name), len(data)) + data)
  return h.hexdigest()[:16]


def describe(fh, **info):
  fh.seek(0)
  fh.truncate()
  fh.write(json.dumps(info).encode('utf-8'))
  fh.flush()
