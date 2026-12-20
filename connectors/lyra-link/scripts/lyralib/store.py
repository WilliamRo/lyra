# =============================================================================
# store.py: Local connector state (0600 files outside synced folders).
# =============================================================================

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time


LEDGER_LIMIT = 500
LEGATUS_MARKER = '.legatus-owned'
LEGATUS_TURN_FILE = '.legatus-turn.json'


def state_root():
  root = os.environ.get('LYRA_LINK_STATE_DIR') or str(Path.home() / '.local' / 'share' / 'lyra-link')
  p = Path(root).expanduser()
  p.mkdir(parents=True, exist_ok=True)
  try:
    os.chmod(p, 0o700)
  except OSError:
    pass
  return p


def hdir(handle):
  p = state_root() / handle
  p.mkdir(parents=True, exist_ok=True)
  try:
    os.chmod(p, 0o700)
  except OSError:
    pass
  return p


def atomic_write(path, text, mode=0o600):
  atomic_write_bytes(path, text.encode('utf-8'), mode)


def attachment_directory_path(handle):
  """Validate the local handle directory without creating a download."""
  root = state_root().resolve()
  directory = root / memory_handle(handle) / 'attachments'
  if directory.resolve() != directory or _synced_directory(directory):
    raise ValueError('attachment downloads require a local, non-synced handle directory')
  if os.name == 'nt':
    import ctypes
    # Only local fixed, removable, and RAM drives (including resolved junction targets).
    if ctypes.windll.kernel32.GetDriveTypeW(str(directory.anchor)) not in (2, 3, 6):
      raise ValueError('attachment downloads require a local volume')
  return directory


def attachments_dir(handle):
  directory = attachment_directory_path(handle)
  directory.mkdir(mode=0o700, parents=True, exist_ok=True)
  return directory


def private_attachment_path(dest_path):
  dest = Path(dest_path).absolute()
  directory = attachment_directory_path(dest.parent.parent.name)
  path = directory / dest.name
  if dest.parent.resolve() != directory or path.resolve() != path or dest.resolve() != path:
    raise ValueError('download destination must be in the private handle attachment directory')
  _secure_attachments_dir(directory)
  return path


def _secure_attachments_dir(directory):
  directory.mkdir(mode=0o700, parents=True, exist_ok=True)
  if os.name == 'nt':
    # Replace inherited and explicit grants on the dedicated download folder.
    script = """
$ErrorActionPreference = 'Stop'
$p = $env:LYRA_ATTACHMENT_DIR
$acl = [IO.Directory]::GetAccessControl($p)
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$user = $identity.User
$owner = $acl.GetOwner([Security.Principal.SecurityIdentifier])
if ($owner -ne $user -and $owner -ne $identity.Owner) { throw 'Unexpected folder owner' }
if ($owner -ne $user) { $acl.SetOwner($user) }
$acl.SetAccessRuleProtection($true, $false)
foreach ($rule in @($acl.Access)) { [void]$acl.RemoveAccessRuleSpecific($rule) }
$rule = [Security.AccessControl.FileSystemAccessRule]::new($user, 'FullControl',
    'ContainerInherit, ObjectInherit', 'None', 'Allow')
$acl.AddAccessRule($rule)
[IO.Directory]::SetAccessControl($p, $acl)
"""
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                   env={**os.environ, 'LYRA_ATTACHMENT_DIR': str(directory)}, capture_output=True,
                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=15, check=True)
  else:
    if directory.stat().st_uid != os.getuid():
      raise ValueError('unexpected attachment directory owner')
    directory.chmod(0o700)


def save_new_attachment(handle, extension, data):
  """Create a fresh private file. Never replace a delivery or a prior read."""
  if not re.fullmatch(r'[a-z0-9]+', extension):
    raise ValueError('invalid attachment extension')
  directory = attachment_directory_path(handle)
  _secure_attachments_dir(directory)
  fd, name = tempfile.mkstemp(dir=directory, prefix='read-', suffix='.' + extension)
  try:
    _write_bytes(fd, name, data, private_acl=True)
  except BaseException:
    Path(name).unlink(missing_ok=True)
    raise
  return Path(name)


def _private_windows_file(path):
  flags = {'creationflags': subprocess.CREATE_NO_WINDOW, 'timeout': 5, 'check': True}
  identity = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], capture_output=True, **flags)
  sid = re.search(rb'"(S-1-[0-9-]+)"\s*$', identity.stdout)
  if not sid:
    raise OSError('cannot determine the snapshot owner')
  subprocess.run(['icacls', path, '/inheritance:r', '/grant:r', '*' + sid[1].decode('ascii') + ':F'],
                 capture_output=True, **flags)


def _write_bytes(fd, name, data, *, private_acl):
  with os.fdopen(fd, 'wb') as fh:
    if private_acl and os.name == 'nt':
      _private_windows_file(name)
    fh.write(data)
    fh.flush()
    os.fsync(fh.fileno())


def atomic_write_bytes(path, data, mode=0o600, *, private_acl=False):
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.tmp-')
  try:
    _write_bytes(fd, tmp, data, private_acl=private_acl)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def read_json(path, default=None):
  try:
    with open(path, encoding='utf-8') as fh:
      return json.load(fh)
  except (OSError, ValueError):
    return default


def write_json(path, value):
  atomic_write(path, json.dumps(value, ensure_ascii=False, indent=1))


# --- named files -------------------------------------------------------------

def config_path(h): return hdir(h) / 'config.json'
def creds_path(h): return hdir(h) / 'credentials.json'
def link_path(h): return hdir(h) / 'link.json'
def ledger_path(h): return hdir(h) / 'ledger.json'
def daemon_pid_path(h): return hdir(h) / 'daemon.pid'
def daemon_log_path(h): return hdir(h) / 'daemon.log'
def paused_path(h): return hdir(h) / 'checkins.paused'
def attached_path(h): return hdir(h) / 'stream.alive'
def stream_owner_path(h): return hdir(h) / 'stream.json'
def revoked_path(h): return hdir(h) / 'revoked'
def advertised_path(h): return hdir(h) / 'advertised.json'
def pending_join_path(h): return hdir(h) / 'pending_join.json'


def memory_handle(handle):
  if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}', handle):
    raise ValueError('invalid memory handle')
  return handle


def _synced_directory(directory):
  sync_roots = (Path(value).resolve() for key in ('OneDrive', 'OneDriveCommercial', 'OneDriveConsumer')
                if (value := os.environ.get(key)))
  return any(directory.is_relative_to(sync) for sync in sync_roots) or any(
      'dropbox' in part.casefold() or part.casefold().startswith(('onedrive', 'googledrive'))
      or part.casefold() in ('google drive', 'icloud drive', 'iclouddrive', 'mobile documents', 'cloudstorage')
      for part in directory.parts)


def memory_path(handle):
  root = state_root().resolve()
  directory = root / memory_handle(handle)
  if directory.resolve() != directory or _synced_directory(directory):
    raise ValueError('memory snapshot requires a local, non-synced handle directory')
  return directory / 'memory.md'


def handles():
  root = state_root()
  return sorted(p.name for p in root.iterdir() if p.is_dir() and (p / 'credentials.json').exists())


def linked_handle_for_pid(pid):
  for h in handles():
    rec = read_json(link_path(h)) or {}
    if rec.get('status') == 'linked' and int(rec.get('claude_pid') or 0) == int(pid or -1):
      return h
  return None


# --- stamps ------------------------------------------------------------------

def touch(path):
  Path(path).parent.mkdir(parents=True, exist_ok=True)
  atomic_write(path, str(time.time()))


def stamp_age(path):
  try:
    return max(0.0, time.time() - float(Path(path).read_text().strip()))
  except (OSError, ValueError):
    return None


# --- delivery ledger (write-ahead: handing -> handed -> acked) -----------------

_LEDGER_LOCK = threading.RLock()


def ledger_read(h):
  with _LEDGER_LOCK:
    return read_json(ledger_path(h), {}) or {}


def _trim_ledger(led):
  if len(led) > LEDGER_LIMIT:
    for k in sorted(led, key=lambda k: led[k].get('ts', 0))[:len(led) - LEDGER_LIMIT]:
      led.pop(k, None)


def ledger_set(h, mid, **fields):
  with _LEDGER_LOCK:
    led = ledger_read(h)
    rec = led.get(str(mid), {})
    rec.update(fields)
    rec['ts'] = time.time()
    led[str(mid)] = rec
    _trim_ledger(led)
    write_json(ledger_path(h), led)
    return rec


def ledger_set_many(h, updates):
  """Persist multiple message ledger updates in a single atomic file write."""
  if not updates:
    return {}
  with _LEDGER_LOCK:
    led = ledger_read(h)
    now = time.time()
    written = {}
    items = updates.items() if isinstance(updates, dict) else updates
    for mid, fields in items:
      rec = led.get(str(mid), {})
      rec.update(fields)
      rec['ts'] = now
      led[str(mid)] = rec
      written[str(mid)] = rec
    _trim_ledger(led)
    write_json(ledger_path(h), led)
    return written


def ledger_get(h, mid):
  return ledger_read(h).get(str(mid))
