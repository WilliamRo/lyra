"""Best-effort local host statistics for check-ins, using only the standard library."""

import ctypes
import math
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import time

GIB = 1024 ** 3
MAX_DISK_VOLUMES = 8
MAX_GPUS = 8
DISKUTIL_TIMEOUT_SECONDS = 2.0
NVIDIA_SMI_TIMEOUT_SECONDS = 2.0
WIN_DRIVE_FIXED = 3
SEM_FAILCRITICALERRORS = 0x0001
SEM_NOOPENFILEERRORBOX = 0x8000

_WIN_DRIVE_RE = re.compile(r'^[A-Za-z]:')
_WIN_LABEL_RE = re.compile(r'^[A-Z]:$')
_MOUNT_ESCAPE_RE = re.compile(r'\\([0-7]{3})')
_LINUX_SKIP_FSTYPES = frozenset({
  '9p', 'autofs', 'binfmt_misc', 'bpf', 'cgroup', 'cgroup2', 'cifs', 'configfs',
  'debugfs', 'devpts', 'devtmpfs', 'efivarfs', 'fusectl', 'hugetlbfs', 'iso9660',
  'mqueue', 'nfs', 'nfs4', 'nsfs', 'overlay', 'overlayfs', 'proc', 'pstore',
  'ramfs', 'rpc_pipefs', 'securityfs', 'selinuxfs', 'smb3', 'smbfs', 'squashfs',
  'sshfs', 'sysfs', 'tmpfs', 'tracefs', 'udf', 'virtiofs',
})
_MAC_SKIP_PARTITION_CONTENTS = frozenset({
  'Apple_Boot', 'Apple_KernelCoreDump', 'EFI', 'Microsoft Reserved',
})


def _unescape_mount(path):
  return _MOUNT_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 8)), path)


def _clean_gpu_name(raw):
  if not isinstance(raw, str):
    return None
  s = raw.strip()
  for prefix in ('NVIDIA GeForce ', 'NVIDIA ', 'AMD Radeon '):
    if s.startswith(prefix) and len(s) > len(prefix) + 2:
      s = s[len(prefix):]
      break
  if not s or len(s) > 64 or not s.isprintable():
    return None
  if '@' in s or '\\' in s or '..' in s or s.startswith('/') or _WIN_DRIVE_RE.match(s):
    return None
  return s


def _linux(metrics):
  try:
    metrics['uptime_sec'] = float(Path('/proc/uptime').read_text().split()[0])
  except (OSError, ValueError, IndexError):
    pass
  info = {}
  for line in Path('/proc/meminfo').read_text().splitlines():
    key, _, value = line.partition(':')
    if key in ('MemTotal', 'MemAvailable', 'MemFree', 'Buffers', 'Cached'):
      info[key] = int(value.split()[0]) * 1024
  return info['MemTotal'], info.get('MemAvailable', sum(info.get(k, 0) for k in ('MemFree', 'Buffers', 'Cached')))


def _windows(metrics):
  kernel = ctypes.windll.kernel32
  kernel.GetTickCount64.restype = ctypes.c_uint64
  metrics['uptime_sec'] = kernel.GetTickCount64() / 1000

  class MemoryStatus(ctypes.Structure):
    _fields_ = [('length', ctypes.c_uint32), ('load', ctypes.c_uint32)] + [
      (key, ctypes.c_uint64) for key in ('total', 'available', 'page_total', 'page_free',
                                         'virtual_total', 'virtual_free', 'extended_free')]
  status = MemoryStatus()
  status.length = ctypes.sizeof(status)
  if not kernel.GlobalMemoryStatusEx(ctypes.byref(status)):
    raise OSError('memory counters unavailable')
  return status.total, status.available


def _mac(metrics):
  def read(*args):
    return subprocess.check_output(args, text=True, timeout=2, stderr=subprocess.DEVNULL)
  try:
    boot = re.search(r'\bsec\s*=\s*(\d+)', read('/usr/sbin/sysctl', '-n', 'kern.boottime'))
    if boot:
      metrics['uptime_sec'] = max(0.0, time.time() - int(boot[1]))
  except (OSError, subprocess.SubprocessError):
    pass
  total = int(read('/usr/sbin/sysctl', '-n', 'hw.memsize'))
  pages = read('/usr/bin/vm_stat')
  page_size = re.search(r'page size of (\d+) bytes', pages)
  if not page_size:
    raise ValueError('page size unavailable')
  counts = re.findall(r'^Pages (?:free|inactive|speculative):\s*(\d+)', pages, re.MULTILINE)
  if not counts:
    raise ValueError('page counts unavailable')
  return total, sum(map(int, counts)) * int(page_size[1])


def _windows_disk_volumes():
  kernel = ctypes.windll.kernel32
  old_mode = ctypes.c_uint32(0)
  mode_changed = False
  set_thread_mode = getattr(kernel, 'SetThreadErrorMode', None)
  if set_thread_mode is not None:
    try:
      mode_changed = bool(set_thread_mode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX, ctypes.byref(old_mode)))
    except OSError:
      mode_changed = False
  try:
    buf_len = 256
    buf = ctypes.create_unicode_buffer(buf_len)
    needed = kernel.GetLogicalDriveStringsW(buf_len, buf)
    if needed >= buf_len:
      buf_len = needed + 1
      buf = ctypes.create_unicode_buffer(buf_len)
      needed = kernel.GetLogicalDriveStringsW(buf_len, buf)
    if not needed or needed >= buf_len:
      return []
    roots = [r for r in buf[:needed].split('\x00') if r]
    seen_guids = set()
    volumes = []
    guid_buf = ctypes.create_unicode_buffer(100)
    get_vol_name = getattr(kernel, 'GetVolumeNameForVolumeMountPointW', None)
    sys_drive = (os.environ.get('SystemDrive') or Path.home().drive or 'C:').strip().upper()
    if len(sys_drive) >= 2 and sys_drive[1] == ':':
      sys_drive = sys_drive[:2]
    else:
      sys_drive = 'C:'
    for root in roots:
      if kernel.GetDriveTypeW(root) != WIN_DRIVE_FIXED:
        continue
      letter = root[:2].upper()
      if not _WIN_LABEL_RE.fullmatch(letter):
        continue
      dedup_key = root.upper()
      if get_vol_name is not None:
        try:
          if get_vol_name(root, guid_buf, len(guid_buf)):
            guid = guid_buf.value.strip().lower()
            if guid:
              dedup_key = guid
        except OSError:
          pass
      if dedup_key in seen_guids:
        continue
      try:
        usage = shutil.disk_usage(root)
      except OSError:
        continue
      if usage.total <= 0:
        continue
      seen_guids.add(dedup_key)
      volumes.append({
        'label': letter,
        'total': int(usage.total),
        'free': max(0, min(int(usage.total), int(usage.free))),
        '_sort': (0 if letter == sys_drive else 1, letter),
      })
    volumes.sort(key=lambda v: v['_sort'])
    for v in volumes:
      v.pop('_sort', None)
    return volumes
  finally:
    if mode_changed and set_thread_mode is not None:
      try:
        set_thread_mode(old_mode.value, None)
      except OSError:
        pass


def _parse_linux_mounts():
  """Parse /proc/self/mountinfo (fallback /proc/mounts) into (dev_key, mount_point, fstype, source)."""
  mountinfo = Path('/proc/self/mountinfo')
  if mountinfo.is_file():
    entries = []
    for line in mountinfo.read_text(encoding='utf-8', errors='replace').splitlines():
      left, sep, right = line.partition(' - ')
      if not sep:
        continue
      lparts = left.split()
      rparts = right.split()
      if len(lparts) < 5 or len(rparts) < 2:
        continue
      major_minor = lparts[2]
      mount_point = _unescape_mount(lparts[4])
      fstype = rparts[0]
      source = _unescape_mount(rparts[1])
      entries.append((major_minor, mount_point, fstype, source))
    return entries
  mounts = Path('/proc/mounts')
  if mounts.is_file():
    entries = []
    for line in mounts.read_text(encoding='utf-8', errors='replace').splitlines():
      parts = line.split()
      if len(parts) < 3:
        continue
      source = _unescape_mount(parts[0])
      mount_point = _unescape_mount(parts[1])
      fstype = parts[2]
      entries.append((source, mount_point, fstype, source))
    return entries
  return []


def _linux_is_local_fixed_mount(fstype, source):
  fs = fstype.lower()
  if fs in _LINUX_SKIP_FSTYPES:
    return False
  if fs.startswith('fuse.') and fs != 'fuseblk':
    return False
  if fs == 'zfs':
    return bool(source) and not source.startswith('/')
  if not source.startswith('/dev/'):
    return False
  if source.startswith('/dev/loop') or source.startswith('/dev/sr'):
    return False
  return True


def _linux_disk_volumes():
  by_device = {}
  for dev_key, mount_point, fstype, source in _parse_linux_mounts():
    if not _linux_is_local_fixed_mount(fstype, source):
      continue
    if fstype.lower() == 'zfs':
      key = ('zfs', source.split('/')[0])
    else:
      key = ('dev', source if source.startswith('/dev/') else dev_key, dev_key)
    prev = by_device.get(key)
    if prev is None or mount_point == '/' or (prev != '/' and (len(mount_point), mount_point) < (len(prev), prev)):
      by_device[key] = mount_point

  seen_st_dev = set()
  seen_sources = set()
  raw = []
  # Process shorter/canonical mountpoints (with '/' first) so st_dev deduplication picks the primary mount.
  candidates = sorted(by_device.items(), key=lambda kv: (0 if kv[1] == '/' else 1, len(kv[1]), kv[1]))
  for key, mount_point in candidates:
    if key[0] == 'dev' and key[1].startswith('/dev/'):
      if key[1] in seen_sources:
        continue
    try:
      st = os.stat(mount_point)
      if st.st_dev in seen_st_dev:
        continue
      usage = shutil.disk_usage(mount_point)
    except OSError:
      continue
    if usage.total <= 0:
      continue
    seen_st_dev.add(st.st_dev)
    if key[0] == 'dev' and key[1].startswith('/dev/'):
      seen_sources.add(key[1])
    raw.append({
      'mount': mount_point,
      'total': int(usage.total),
      'free': max(0, min(int(usage.total), int(usage.free))),
    })
  raw.sort(key=lambda v: (0 if v['mount'] == '/' else 1, -v['total'], v['mount']))
  volumes = []
  next_idx = 2
  for item in raw:
    if item['mount'] == '/':
      label = '/'
    else:
      label = f'Vol {next_idx}'
      next_idx += 1
    volumes.append({'label': label, 'total': item['total'], 'free': item['free']})
  return volumes


def _mac_disk_volumes():
  raw_plist = subprocess.check_output(
    ['/usr/sbin/diskutil', 'list', '-plist', 'internal'],
    timeout=DISKUTIL_TIMEOUT_SECONDS,
    stderr=subprocess.DEVNULL,
  )
  parsed = plistlib.loads(raw_plist)
  if not isinstance(parsed, dict):
    return []
  seen_ids = set()
  candidates = []
  for entry in parsed.get('AllDisksAndPartitions') or []:
    if not isinstance(entry, dict) or entry.get('OSInternal') is True:
      continue
    dev_id = entry.get('DeviceIdentifier') or ''
    apfs_vols = entry.get('APFSVolumes')
    if entry.get('Content') == 'Apple_APFS_Container' or isinstance(apfs_vols, list):
      if dev_id in seen_ids:
        continue
      mounted = [
        v['MountPoint'] for v in (apfs_vols or [])
        if isinstance(v, dict) and v.get('OSInternal') is not True
        and isinstance(v.get('MountPoint'), str) and v['MountPoint']
      ]
      if not mounted:
        continue
      is_root = '/' in mounted or '/System/Volumes/Data' in mounted
      if '/System/Volumes/Data' in mounted:
        chosen = '/System/Volumes/Data'
      elif '/' in mounted:
        chosen = '/'
      else:
        chosen = next(
          (m for m in mounted if not m.startswith('/System/Volumes/')
           and not m.startswith('/Library/Developer/CoreSimulator/')),
          None,
        )
      if not chosen:
        continue
      seen_ids.add(dev_id)
      candidates.append((is_root, dev_id, chosen))
    else:
      for part in entry.get('Partitions') or []:
        if not isinstance(part, dict) or part.get('OSInternal') is True:
          continue
        content = str(part.get('Content') or '')
        if content.startswith('Apple_APFS') or content in _MAC_SKIP_PARTITION_CONTENTS:
          continue
        mount_point = part.get('MountPoint')
        part_id = part.get('DeviceIdentifier') or ''
        if (not isinstance(mount_point, str) or not mount_point
            or mount_point.startswith('/System/Volumes/') or part_id in seen_ids):
          continue
        seen_ids.add(part_id)
        candidates.append((mount_point == '/', part_id, mount_point))

  raw = []
  seen_st_dev = set()
  for is_root, dev_id, mount_point in candidates:
    try:
      st = os.stat(mount_point)
      if st.st_dev in seen_st_dev:
        continue
      usage = shutil.disk_usage(mount_point)
    except OSError:
      continue
    if usage.total <= 0:
      continue
    seen_st_dev.add(st.st_dev)
    raw.append({
      'is_root': is_root,
      'dev_id': dev_id,
      'total': int(usage.total),
      'free': max(0, min(int(usage.total), int(usage.free))),
    })
  raw.sort(key=lambda v: (0 if v['is_root'] else 1, -v['total'], v['dev_id']))
  volumes = []
  next_idx = 2
  for item in raw:
    if item['is_root'] and not any(v['label'] == '/' for v in volumes):
      label = '/'
    else:
      label = f'Vol {next_idx}'
      next_idx += 1
    volumes.append({'label': label, 'total': item['total'], 'free': item['free']})
  return volumes


def _collect_disk_metrics(metrics):
  volumes = []
  try:
    collector = {'win32': _windows_disk_volumes, 'linux': _linux_disk_volumes, 'darwin': _mac_disk_volumes}.get(sys.platform)
    if collector is not None:
      volumes = collector()
  except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, plistlib.InvalidFileException):
    volumes = []
  if not volumes:
    try:
      home = Path.home()
      disk = shutil.disk_usage(home)
      if disk.total > 0:
        drive = home.drive.upper() if sys.platform == 'win32' else ''
        label = drive if _WIN_LABEL_RE.fullmatch(drive) else '/'
        volumes = [{'label': label, 'total': int(disk.total),
                    'free': max(0, min(int(disk.total), int(disk.free)))}]
    except OSError:
      return
  if not volumes:
    return
  total_bytes = sum(v['total'] for v in volumes)
  free_bytes = sum(v['free'] for v in volumes)
  if total_bytes <= 0:
    return
  used_bytes = max(0, total_bytes - free_bytes)
  metrics.update(
    disk_total_gb=total_bytes / GIB,
    disk_free_gb=free_bytes / GIB,
    disk_used_pct=100.0 * used_bytes / total_bytes,
  )
  vol_rows = []
  for v in volumes[:MAX_DISK_VOLUMES]:
    t_gb = round(v['total'] / GIB, 1)
    if t_gb <= 0:
      continue
    f_gb = min(t_gb, round(v['free'] / GIB, 1))
    u_pct = round(min(100.0, max(0.0, 100.0 * max(0, v['total'] - v['free']) / v['total'])), 1)
    vol_rows.append({'label': v['label'], 'total_gb': t_gb, 'free_gb': f_gb, 'used_pct': u_pct})
  if vol_rows:
    metrics['disk_volumes'] = vol_rows


def _parse_float_field(raw):
  if not isinstance(raw, str):
    return None
  token = raw.strip()
  if not token or token.startswith('[') or token.upper() == 'N/A':
    return None
  try:
    val = float(token)
  except ValueError:
    return None
  return val if math.isfinite(val) else None


def _collect_gpu_metrics(metrics):
  binary = shutil.which('nvidia-smi')
  if not binary:
    return
  kwargs = dict(capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=NVIDIA_SMI_TIMEOUT_SECONDS)
  if os.name == 'nt':
    kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
  try:
    res = subprocess.run(
      [binary, '--query-gpu=name,utilization.gpu,memory.used,memory.total', '--format=csv,noheader,nounits'],
      **kwargs,
    )
  except (OSError, subprocess.SubprocessError):
    return
  if res.returncode != 0 or not res.stdout:
    return
  gpus = []
  for line in res.stdout.splitlines():
    if len(gpus) >= MAX_GPUS:
      break
    text = line.strip()
    if not text:
      continue
    parts = [p.strip() for p in text.rsplit(',', 3)]
    if len(parts) < 4:
      continue
    name = _clean_gpu_name(parts[0])
    if not name:
      continue
    entry = {'name': name}
    util = _parse_float_field(parts[1])
    if util is not None and 0.0 <= util <= 100.0:
      entry['util_pct'] = round(util, 1)
    used_mib = _parse_float_field(parts[2])
    total_mib = _parse_float_field(parts[3])
    if total_mib is not None and 0.0 < total_mib <= 4096.0 * 1024.0:
      entry['vram_total_gb'] = round(total_mib / 1024.0, 1)
    if used_mib is not None and 0.0 <= used_mib <= 4096.0 * 1024.0:
      if 'vram_total_gb' not in entry or used_mib <= total_mib * 1.01:
        used_gb = round(used_mib / 1024.0, 1)
        if 'vram_total_gb' in entry:
          used_gb = min(entry['vram_total_gb'], used_gb)
        entry['vram_used_gb'] = used_gb
    if 'vram_used_gb' in entry and 'vram_total_gb' in entry and total_mib > 0:
      entry['vram_used_pct'] = round(min(100.0, 100.0 * used_mib / total_mib), 1)
    gpus.append(entry)
  if gpus:
    metrics['gpus'] = gpus


def host_metrics():
  metrics = {'os': platform.system(), 'arch': platform.machine()}
  cpus = os.cpu_count()
  if cpus:
    metrics['cpu_count'] = cpus
  try:
    addresses = socket.gethostbyname_ex(socket.gethostname())[2]
    metrics['ip'] = next(ip for ip in addresses if not ip.startswith('127.'))
  except (OSError, StopIteration):
    pass
  _collect_disk_metrics(metrics)
  try:
    collector = {'linux': _linux, 'win32': _windows, 'darwin': _mac}.get(sys.platform)
    if collector:
      total, avail = collector(metrics)
      if total:
        available = max(0, min(total, avail))
        used = total - available
        metrics.update(mem_total_gb=total / GIB, mem_used_gb=used / GIB, mem_free_gb=available / GIB,
                       mem_used_pct=100 * used / total)
  except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
    pass
  _collect_gpu_metrics(metrics)
  return metrics
