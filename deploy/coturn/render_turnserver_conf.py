#!/usr/bin/env python3
"""Render a hardened /etc/turnserver.conf for Lyra's viewer-only 1-leg TURN fallback.

Pure Python 3.9+ stdlib. Derives every denied-peer-ip range deterministically from
the canonical RFC 6890 / RFC 9637 / RFC 9602 / non-2000::/3 address blocks plus the
host's public and primary NIC IPv4 addresses so no private IP or secret ever lives in git.
"""

import argparse
import ipaddress
import os
from pathlib import Path
import re
import secrets
import stat
import sys

try:
  import grp
except ImportError:  # pragma: no cover - Windows
  grp = None

_IPV4_DENIED_NETS = (
  ipaddress.IPv4Network('0.0.0.0/8'),
  ipaddress.IPv4Network((10 << 24, 8)),                 # RFC 1918 /8
  ipaddress.IPv4Network(((100 << 24) | (64 << 16), 10)),  # RFC 6598 CGNAT /10
  ipaddress.IPv4Network('127.0.0.0/8'),
  ipaddress.IPv4Network('169.254.0.0/16'),
  ipaddress.IPv4Network(((172 << 24) | (16 << 16), 12)),  # RFC 1918 /12
  ipaddress.IPv4Network('192.0.0.0/24'),
  ipaddress.IPv4Network('192.0.2.0/24'),
  ipaddress.IPv4Network(((192 << 24) | (168 << 16), 16)),  # RFC 1918 /16
  ipaddress.IPv4Network('198.18.0.0/15'),
  ipaddress.IPv4Network('198.51.100.0/24'),
  ipaddress.IPv4Network('203.0.113.0/24'),
  ipaddress.IPv4Network('224.0.0.0/4'),
  ipaddress.IPv4Network('240.0.0.0/4'),
)

_LISTENING_IPV4_FORBIDDEN_NETS = (
  ipaddress.IPv4Network('0.0.0.0/8'),
  ipaddress.IPv4Network(((100 << 24) | (64 << 16), 10)),  # RFC 6598 overlay/CGNAT
  ipaddress.IPv4Network('127.0.0.0/8'),
  ipaddress.IPv4Network('169.254.0.0/16'),
  ipaddress.IPv4Network('224.0.0.0/4'),
  ipaddress.IPv4Network('240.0.0.0/4'),
)

_IPV6_DENIED_RANGES = (
  '::1',
  '::ffff:0.0.0.0-::ffff:255.255.255.255',
  '::1-1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  '2001::-2001:1ff:ffff:ffff:ffff:ffff:ffff:ffff',
  '2001:db8::-2001:db8:ffff:ffff:ffff:ffff:ffff:ffff',
  '2002::-2002:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  '3fff::-3fff:fff:ffff:ffff:ffff:ffff:ffff:ffff',
  '4000::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  '5f00::-5f00:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  'fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  'fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
  'ff00::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff',
)

_REALM_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z')


def _validate_ipv4(raw, label):
  try:
    ip = ipaddress.IPv4Address(raw.strip())
  except ValueError as exc:
    raise ValueError(f'{label} must be a valid IPv4 address') from exc
  return str(ip)


def _validate_listening_ipv4(raw, label):
  ip = ipaddress.IPv4Address(_validate_ipv4(raw, label))
  if any(ip in net for net in _LISTENING_IPV4_FORBIDDEN_NETS):
    raise ValueError(f'{label} must not be unspecified, loopback, link-local, overlay/CGNAT, or multicast')
  return str(ip)


def _validate_public_ipv4(raw, label):
  ip = ipaddress.IPv4Address(_validate_ipv4(raw, label))
  if any(ip in net for net in _IPV4_DENIED_NETS):
    raise ValueError(f'{label} must be a public unicast IPv4 address')
  return str(ip)


def _validate_path(raw, label):
  val = (raw or '').strip()
  if not val or any(ch in val for ch in ('\r', '\n', '\x00')):
    raise ValueError(f'{label} must be a valid single-line path')
  return val


def _read_secret_file(path_str):
  flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(path_str), flags)
  try:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
      raise ValueError('secret file must be a regular file')
    if os.name == 'posix' and (st.st_mode & 0o077):
      raise ValueError('secret file permissions must be 0600 or stricter')
    with os.fdopen(fd, 'r', encoding='utf-8') as fh:
      fd = -1
      secret = fh.read().rstrip('\r\n')
  finally:
    if fd >= 0:
      os.close(fd)
  if len(secret.encode('utf-8')) < 32:
    raise ValueError('TURN shared secret must be at least 32 bytes')
  if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in secret):
    raise ValueError('TURN shared secret must be a single non-whitespace token')
  return secret


def write_config_atomic(out_path, content, *, group=None):
  """Write rendered turnserver.conf atomically with O_NOFOLLOW, mode 0640, and optional group ownership."""
  dest = Path(out_path)
  try:
    lst = os.lstat(dest)
  except FileNotFoundError:
    lst = None
  if lst is not None and stat.S_ISLNK(lst.st_mode):
    raise ValueError('output path must not be a symlink')
  gid = -1
  if group:
    if grp is None:
      raise ValueError('--group is only supported on POSIX systems')
    try:
      gid = grp.getgrnam(group).gr_gid
    except KeyError as exc:
      raise ValueError(f'unknown group: {group}') from exc
  parent = dest.parent
  tmp_path = parent / f'.{dest.name}.tmp.{os.getpid()}.{secrets.token_hex(6)}'
  flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
  fd = os.open(str(tmp_path), flags, 0o640)
  try:
    if os.name == 'posix':
      os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
      if gid >= 0:
        os.fchown(fd, -1, gid)
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
      fd = -1
      fh.write(content)
      fh.flush()
      os.fsync(fh.fileno())
    os.replace(str(tmp_path), str(dest))
  except Exception:
    if fd >= 0:
      try:
        os.close(fd)
      except OSError:
        pass
    try:
      os.unlink(str(tmp_path))
    except OSError:
      pass
    raise


def render_config(
    *,
    realm,
    listening_ip,
    external_ip,
    cert_path,
    pkey_path,
    secret,
    listening_port=3479,
    tls_listening_port=5349,
    min_port=61000,
    max_port=61031,
    user_quota=2,
    total_quota=4,
    max_bps=500000,
    bps_capacity=2000000,
    max_allocate_lifetime=900,
):
  realm_s = (realm or '').strip()
  if not _REALM_RE.fullmatch(realm_s):
    raise ValueError('realm must be a valid hostname/realm label')
  listen_s = _validate_listening_ipv4(listening_ip, 'listening_ip')
  ext_s = _validate_public_ipv4(external_ip, 'external_ip')
  cert_s = _validate_path(cert_path, 'cert_path')
  pkey_s = _validate_path(pkey_path, 'pkey_path')
  if not isinstance(secret, str) or len(secret.encode('utf-8')) < 32 or any(ch in secret for ch in ('\r', '\n', '\x00')):
    raise ValueError('secret must be a single-line string of at least 32 bytes')
  for pname, pval in (('listening_port', listening_port), ('tls_listening_port', tls_listening_port)):
    if not (1025 <= int(pval) <= 65535):
      raise ValueError(f'{pname} must be an unprivileged port in 1025..65535')
  if not (1025 <= int(min_port) <= int(max_port) <= 65535):
    raise ValueError('relay port range must satisfy 1025 <= min_port <= max_port <= 65535')
  if not (1 <= int(max_allocate_lifetime) <= 900):
    raise ValueError('max_allocate_lifetime must be in 1..900 seconds')

  lines = [
    '# Generated by deploy/coturn/render_turnserver_conf.py (Task #388)',
    f'listening-port={int(listening_port)}',
    f'tls-listening-port={int(tls_listening_port)}',
    f'listening-ip={listen_s}',
    f'relay-ip={listen_s}',
    f'external-ip={ext_s}',
    f'min-port={int(min_port)}',
    f'max-port={int(max_port)}',
    'use-auth-secret',
    f'static-auth-secret={secret}',
    f'realm={realm_s}',
    'stale-nonce=600',
    'fingerprint',
    f'cert={cert_s}',
    f'pkey={pkey_s}',
    'no-tlsv1',
    'no-tlsv1_1',
    'no-tcp',
    'no-dtls',
    'no-cli',
    'no-tcp-relay',
    'no-multicast-peers',
    'no-rfc5780',
    'no-stun-backward-compatibility',
    'no-loopback-peers',
    f'user-quota={int(user_quota)}',
    f'total-quota={int(total_quota)}',
    f'max-bps={int(max_bps)}',
    f'bps-capacity={int(bps_capacity)}',
    f'max-allocate-lifetime={int(max_allocate_lifetime)}',
    'simple-log',
    'no-stdout-log',
    'log-file=/dev/null',
  ]
  for net in _IPV4_DENIED_NETS:
    lines.append(f'denied-peer-ip={net.network_address}-{net.broadcast_address}')
  lines.append(f'denied-peer-ip={ext_s}')
  if listen_s != ext_s:
    lines.append(f'denied-peer-ip={listen_s}')
  for rng in _IPV6_DENIED_RANGES:
    lines.append(f'denied-peer-ip={rng}')
  return '\n'.join(lines) + '\n'


def main(argv=None):
  p = argparse.ArgumentParser(description='Render hardened /etc/turnserver.conf for Lyra TURN fallback')
  p.add_argument('--realm', required=True, help='Fixed TURN realm (e.g., turn.example.invalid)')
  p.add_argument('--listening-ip', required=True, help='Primary egress NIC IPv4 (never overlay/VPN NIC)')
  p.add_argument('--external-ip', required=True, help='Public unicast IPv4 advertised in TURN allocations')
  p.add_argument('--cert', default='/etc/coturn/certs/fullchain.pem', help='TLS certificate chain path')
  p.add_argument('--pkey', default='/etc/coturn/certs/privkey.pem', help='TLS private key path')
  p.add_argument('--secret-file', required=True, help='Path to mode-0600 file containing >=32-byte shared secret')
  p.add_argument('--group', default=None, help='Optional POSIX group owner for output file (e.g., turnserver)')
  p.add_argument('--output', required=True, help='Destination path (e.g., /etc/turnserver.conf); written atomically mode 0640')
  args = p.parse_args(argv)
  try:
    secret = _read_secret_file(args.secret_file)
    rendered = render_config(
      realm=args.realm,
      listening_ip=args.listening_ip,
      external_ip=args.external_ip,
      cert_path=args.cert,
      pkey_path=args.pkey,
      secret=secret,
    )
    write_config_atomic(args.output, rendered, group=args.group)
  except (OSError, ValueError) as exc:
    print(f'error: {exc}', file=sys.stderr)
    return 1
  return 0


if __name__ == '__main__':
  raise SystemExit(main())
