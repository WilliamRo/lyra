# =============================================================================
# config.py: Portable server settings from environment and optional TOML.
# =============================================================================

from dataclasses import dataclass, field, fields
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import sys
from typing import Optional
from urllib.parse import urlsplit


class ConfigError(ValueError):
  """Raised when settings are unsafe or inconsistent."""


SYNC_DIR_NAMES = (
  'dropbox', 'onedrive', 'google drive', 'googledrive', 'my drive',
  'icloud drive', 'icloud', 'box sync', 'pcloud drive', 'resilio sync',
)
SYNC_MARKERS = ('.dropbox', '.dropbox.cache', '.tmp.drivedownload', '.sync')


def default_data_dir():
  """Platform user data directory; any operator path may override it."""
  home = Path.home()
  if sys.platform == 'darwin':
    return home / 'Library' / 'Application Support' / 'lyra-server'
  if os.name == 'nt':
    base = os.environ.get('LOCALAPPDATA') or str(home / 'AppData' / 'Local')
    return Path(base) / 'lyra-server'
  base = os.environ.get('XDG_DATA_HOME') or str(home / '.local' / 'share')
  return Path(base) / 'lyra-server'


def synced_folder_reason(path):
  """Return why path looks like a file-sync folder, or None (best effort)."""
  p = Path(path).expanduser()
  try:
    real = p.resolve()
  except OSError:
    real = p.absolute()
  home = Path.home().resolve()
  for root in (home / 'Library' / 'CloudStorage', home / 'Library' / 'Mobile Documents'):
    try:
      real.relative_to(root)
      return f'inside {root}'
    except ValueError:
      pass
  for part in real.parts:
    low = part.lower()
    if low in SYNC_DIR_NAMES or low.startswith(('dropbox', 'onedrive')):
      return f'path component {part!r} looks like a sync folder'
  probe = real
  while True:
    for marker in SYNC_MARKERS:
      m = probe / marker
      if m.exists():
        # ~/.dropbox is the Dropbox app config dir in $HOME, not a synced folder.
        if marker == '.dropbox' and probe == home and m.is_dir():
          continue
        return f'sync marker {marker} found in {probe}'
    if probe.parent == probe:
      break
    probe = probe.parent
  return None


def is_loopback(host):
  if host in ('localhost', ''):
    return True
  try:
    ip = ipaddress.ip_address(host)
    if ip.is_loopback:
      return True
    return isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None and ip.ipv4_mapped.is_loopback
  except ValueError:
    return False


def _bool(v):
  return str(v).strip().lower() in ('1', 'true', 'yes', 'on')


_TRUSTED_HOST_RE = re.compile(
  r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\Z'
)
TRUSTED_ORIGIN_CAP = 64


def normalize_trusted_origin(raw, *, strict_header=False):
  """Validate and normalize https://host[:port]; reject HTTP, wildcards, null, paths, userinfo."""
  if not isinstance(raw, str):
    raise ValueError('trusted origin must be a string')
  if strict_header and raw != raw.strip():
    raise ValueError('trusted origin must not have leading or trailing whitespace')
  val = raw if strict_header else raw.strip()
  if not val or len(val) > 269 or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in val):
    raise ValueError('trusted origin is empty or contains invalid characters')
  if any(ch in val for ch in ('*', '?', '#', '@')):
    raise ValueError('trusted origin must be a concrete origin without wildcards, queries, fragments or userinfo')
  if '://' not in val:
    raise ValueError('trusted origin must use https://host[:port]')
  u = urlsplit(val)
  if u.scheme.lower() != 'https' or not u.netloc or u.netloc.endswith(':'):
    raise ValueError('trusted origin must use https://host[:port]')
  if u.username is not None or u.password is not None or u.path != '' or u.query != '' or u.fragment != '':
    raise ValueError('trusted origin must not include userinfo, path, query or fragment')
  try:
    port = u.port
    host = (u.hostname or '').lower()
  except ValueError as exc:
    raise ValueError('trusted origin has an invalid port or host') from exc
  if not host or host == 'null' or host.endswith('.') or len(host) > 253:
    raise ValueError('trusted origin has an invalid host')
  if port is not None and not 1 <= port <= 65535:
    raise ValueError('trusted origin port out of range')
  try:
    ip = ipaddress.ip_address(host)
    host_part = f'[{ip}]' if ip.version == 6 else str(ip)
  except ValueError:
    if not _TRUSTED_HOST_RE.fullmatch(host):
      raise ValueError('trusted origin host must be a valid DNS name or IP address')
    host_part = host
  if port == 443 and strict_header:
    raise ValueError('Origin header must not include explicit default port :443')
  canonical = f'https://{host_part}' if port in (None, 443) else f'https://{host_part}:{port}'
  if strict_header and val != canonical:
    raise ValueError('non-canonical Origin header')
  return canonical


def parse_trusted_origins_csv(raw):
  """Parse a comma-separated list of HTTPS origins into a deduplicated sorted list."""
  out = []
  seen = set()
  for part in str(raw or '').split(','):
    item = part.strip()
    if not item:
      continue
    origin = normalize_trusted_origin(item)
    if origin not in seen:
      seen.add(origin)
      out.append(origin)
    if len(out) > TRUSTED_ORIGIN_CAP:
      raise ValueError(f'at most {TRUSTED_ORIGIN_CAP} trusted origins are supported')
  return sorted(out)


STUN_URL_CAP = 8


def _validate_host_token(raw, *, allow_empty=False, label='host'):
  val = str(raw or '').strip()
  if not val:
    if allow_empty:
      return ''
    raise ValueError(f'{label} must not be empty')
  if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in val):
    raise ValueError(f'{label} contains invalid characters')
  if any(ch in val for ch in ('@', '/', '?', '#', ';', '%', '*')):
    raise ValueError(f'{label} must be a bare IP address or hostname')
  bare = val[1:-1] if (val.startswith('[') and val.endswith(']')) else val
  try:
    ip = ipaddress.ip_address(bare)
    return f'[{ip}]' if ip.version == 6 else str(ip)
  except ValueError:
    low = bare.lower()
    if not _TRUSTED_HOST_RE.fullmatch(low) or len(low) > 253 or low == 'null':
      raise ValueError(f'{label} must be a valid DNS hostname or IP address')
    return low


def parse_p2p_stun_urls(raw):
  """Validate CSV STUN-only URLs (max 8); reject TURN/TURNS, credentials, userinfo, paths, queries, fragments."""
  out = []
  seen = set()
  for part in str(raw or '').split(','):
    item = part.strip()
    if not item:
      continue
    if len(item) > 275 or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in item):
      raise ValueError('invalid STUN URL characters or length')
    low = item.lower()
    if 'username' in low or 'credential' in low:
      raise ValueError('STUN URL must not include credentials')
    if any(ch in item for ch in ('@', '/', '?', '#', ';', '*')):
      raise ValueError('STUN URL must use stun:host[:port] or stuns:host[:port] with no path, query, fragment or userinfo')
    scheme, sep, rest = item.partition(':')
    scheme = scheme.lower()
    if not sep or scheme not in ('stun', 'stuns') or not rest:
      raise ValueError('only stun: and stuns: URLs are permitted (TURN/TURNS is forbidden)')
    if rest.startswith('['):
      end = rest.find(']')
      if end <= 1:
        raise ValueError('invalid IPv6 literal in STUN URL')
      host_raw = rest[1:end]
      tail = rest[end + 1:]
      if '%' in host_raw:
        raise ValueError('IPv6 zone IDs are not permitted in STUN URL')
      try:
        ip = ipaddress.ip_address(host_raw)
        if ip.version != 6:
          raise ValueError('invalid IPv6 literal in STUN URL')
      except ValueError:
        raise ValueError('invalid IPv6 literal in STUN URL') from None
      host_norm = f'[{ip}]'
      if tail:
        if not tail.startswith(':') or not tail[1:].isdecimal():
          raise ValueError('invalid port in STUN URL')
        port = int(tail[1:])
        if not 1 <= port <= 65535:
          raise ValueError('STUN URL port out of range')
        norm = f'{scheme}:{host_norm}:{port}'
      else:
        norm = f'{scheme}:{host_norm}'
    else:
      if rest.count(':') > 1:
        raise ValueError('IPv6 STUN hosts must be bracketed')
      host_raw, csep, port_raw = rest.partition(':')
      if not host_raw:
        raise ValueError('missing host in STUN URL')
      try:
        ip = ipaddress.ip_address(host_raw)
        if ip.version != 4:
          raise ValueError('IPv6 STUN hosts must be bracketed')
        host_norm = str(ip)
      except ValueError:
        low_host = host_raw.lower()
        if not _TRUSTED_HOST_RE.fullmatch(low_host) or len(low_host) > 253 or low_host == 'null':
          raise ValueError('invalid host in STUN URL')
        host_norm = low_host
      if csep:
        if not port_raw.isdecimal():
          raise ValueError('invalid port in STUN URL')
        port = int(port_raw)
        if not 1 <= port <= 65535:
          raise ValueError('STUN URL port out of range')
        norm = f'{scheme}:{host_norm}:{port}'
      else:
        norm = f'{scheme}:{host_norm}'
    if norm not in seen:
      seen.add(norm)
      out.append(norm)
    if len(out) > STUN_URL_CAP:
      raise ValueError(f'at most {STUN_URL_CAP} STUN URLs are supported')
  return out


@dataclass
class Settings:
  bind: str = '127.0.0.1'
  port: int = 8740
  public_url: str = ''
  data_dir: str = ''
  tls_cert: str = ''
  tls_key: str = ''
  trust_proxy_headers: bool = False
  cookie_secure: str = 'auto'
  hsts_max_age: int = 31536000
  allow_plaintext_bind: bool = False
  checkin_interval_sec: int = 15
  checkin_ttl_sec: int = 45
  checkin_busy_grace_sec: int = 90
  # Task #329 N6: an idle agent reads offline only this long after its check-in TTL lapses; -1 means one
  # check-in interval, 0 none. Clearing its work state waits for twice the TTL.
  checkin_offline_grace_sec: int = -1
  progress_stale_sec: int = 300
  stall_sec: int = 600
  progress_ttl_sec: int = 1800
  wip_soft_active_tasks: int = 2
  wip_soft_waiting: int = 3
  quota_spill_pct: float = 85.0
  quota_hard_pct: float = 95.0
  storage_quota_gb: float = 10.0
  message_ttl_sec: int = 86400
  lease_sec: int = 30
  max_attempts: int = 5
  invite_ttl_sec: int = 86400
  invite_retry_window_sec: int = 600
  remember_me_days: int = 30
  guest_shell_remember_days: int = 90
  guest_trusted_origins: str = ''
  org_name: str = ''
  guest_max_sse_per_principal: int = 2
  guest_max_sse_total: int = 64
  guest_last_used_flush_sec: int = 300
  session_idle_hours: int = 12
  max_body_bytes: int = 65536
  # /checkin and /me/model-catalog may carry a full model catalog (64 models with long
  # localized text is several hundred KB once JSON-escaped); other routes keep max_body_bytes.
  max_catalog_body_bytes: int = 1024 * 1024
  max_attachment_bytes: int = 10 * 1024 * 1024
  max_file_attachment_bytes: int = 2 * 1024 * 1024
  max_avatar_bytes: int = 512 * 1024
  max_attachments_per_message: int = 8
  orphan_attachment_ttl_sec: int = 86400
  recent_conversation_days: int = 14
  max_message_chars: int = 16000
  question_legacy_cutoff_id: Optional[int] = None
  # Task #329 N1: events older than this are pruned in bounded batches (at least 1 day), and finished progress rows
  # lose their summary and bullets after progress_payload_retention_sec (the rows themselves stay).
  event_retention_days: int = 2
  progress_payload_retention_sec: int = 86400
  # Agent messages per conversation per hour, in agent DMs and in project and task chats alike: the brake on
  # runaway agent loops. 120 is the owner's choice (William, #1094); LYRA_AGENT_RATE_PER_HOUR overrides it.
  agent_rate_per_hour: int = 120
  consumer_stale_sec: int = 60
  # Task #264: accept API usage rows (POST /api/v1/usage/turns) and advertise features.usage_ledger at check-in.
  # LYRA_BILLING_INGEST=0 switches ingest off without a code rollback; connectors keep their rows and retry later.
  billing_ingest: bool = True
  # Project and task chats: stop after this many consecutive agent messages until the owner posts.
  # 0 (the default, the owner's choice) turns the stop off; agent_rate_per_hour still caps each chat.
  group_loop_max_hops: int = 0
  servers_file: str = ''
  backup_keep: int = 14
  login_max_failures: int = 5
  login_window_sec: int = 900
  mcp_access_token_ttl_sec: int = 3600
  mcp_refresh_token_ttl_sec: int = 30 * 86400
  mcp_auth_code_ttl_sec: int = 60
  mcp_pending_auth_ttl_sec: int = 600
  mcp_refresh_grace_sec: int = 60
  mcp_client_unconsented_ttl_sec: int = 86400
  mcp_max_waiters_per_seat: int = 1
  mcp_max_waiters_total: int = 32
  mcp_dcr_max_per_ip: int = 20
  mcp_dcr_window_sec: int = 3600
  mcp_pending_max_per_ip: int = 30
  mcp_pending_window_sec: int = 600
  mcp_token_max_failures: int = 20
  mcp_token_window_sec: int = 900
  # MCP Events (Task #251): webhook subscriptions for lyra.dm.received. The signing-secret key lives in a 0600 file
  # beside the database unless LYRA_MCP_EVENTS_KEY (64+ hex characters) is set.
  mcp_events_key: str = ''
  # Multi-org federation (Task #310): encryption key for saved_guest_orgs sealed credentials. Lives in a 0600 file
  # beside the database unless LYRA_FEDERATION_KEY (64+ hex characters) is set.
  federation_key: str = ''
  mcp_events_default_ttl_sec: int = 86400
  mcp_events_min_ttl_sec: int = 300
  mcp_events_max_ttl_sec: int = 7 * 86400
  mcp_events_max_per_seat: int = 25
  mcp_events_max_total: int = 500
  mcp_events_max_attempts: int = 5
  mcp_events_workers: int = 2
  mcp_events_pending_cap: int = 200
  mcp_events_event_ttl_sec: int = 86400
  mcp_events_max_failed_events: int = 5
  mcp_events_verify_cache_sec: int = 600
  mcp_events_subscribe_max_per_window: int = 30
  mcp_events_coalesce_sec: float = 2.0
  watchdog_tick_sec: int = 60               # Task #260: how often the stall watchdog looks, when any task has it on
  # Task #255: opt-in. Off (the default) a webhook carries ids only. On, it also carries the sender, the message text
  # cut to mcp_events_body_max_bytes (kept within 256..16384) and attachment metadata, for chats the seat belongs to.
  mcp_events_include_body: bool = False
  mcp_events_body_max_bytes: int = 4096
  # Task #253: attachments over MCP. Sizes are decoded bytes; the request body cap must hold the base64 of an upload.
  mcp_upload_max_bytes: int = 2 * 1024 * 1024
  mcp_inline_attachment_bytes: int = 3 * 1024 * 1024
  mcp_max_body_bytes: int = 3 * 1024 * 1024 + 65536
  mcp_upload_max_per_window: int = 20
  # Task #373: STUN-only WebRTC direct-path config and optional local RFC 5389 UDP STUN responder (0 disables).
  p2p_stun_urls: str = ''
  p2p_stun_bind: str = ''
  p2p_stun_port: int = 0
  p2p_stun_public_host: str = ''
  extra: dict = field(default_factory=dict)

  # --- derived -------------------------------------------------------------

  @property
  def data_path(self):
    return Path(self.data_dir).expanduser() if self.data_dir else default_data_dir()

  @property
  def db_path(self):
    return self.data_path / 'lyra.sqlite'

  @property
  def attachments_path(self):
    return self.data_path / 'attachments'

  @property
  def thumbs_path(self):
    return self.data_path / 'thumbs'

  @property
  def avatars_path(self):
    return self.data_path / 'avatars'

  @property
  def tls(self):
    return bool(self.tls_cert and self.tls_key)

  @property
  def scheme(self):
    return 'https' if self.tls else 'http'

  def allowed_origins(self):
    if self.public_url:
      u = urlsplit(self.public_url)
      return {f'{u.scheme}://{u.netloc}'.lower()}
    out = set()
    for host in ('127.0.0.1', 'localhost', '[::1]'):
      out.add(f'{self.scheme}://{host}:{self.port}')
    return out

  def secure_cookies(self):
    if self.cookie_secure != 'auto':
      return _bool(self.cookie_secure)
    if self.tls or self.public_url.lower().startswith('https://'):
      return True
    return False

  def p2p_ice_servers(self, *, stun_port=None):
    """Return STUN-only RTCIceServer entries; never emits TURN, username, or credential."""
    urls = list(parse_p2p_stun_urls(self.p2p_stun_urls)) if self.p2p_stun_urls else []
    port = self.p2p_stun_port if stun_port is None else int(stun_port)
    if port > 0:
      host = ''
      if self.p2p_stun_public_host:
        host = _validate_host_token(self.p2p_stun_public_host, allow_empty=True, label='p2p_stun_public_host')
      elif self.public_url:
        u = urlsplit(self.public_url)
        if u.hostname:
          host = _validate_host_token(u.hostname, allow_empty=True, label='public_url')
      elif self.p2p_stun_bind:
        bare = self.p2p_stun_bind.strip().strip('[]')
        try:
          ip = ipaddress.ip_address(bare)
          if not ip.is_unspecified:
            host = f'[{ip}]' if ip.version == 6 else str(ip)
        except ValueError:
          host = _validate_host_token(bare, allow_empty=True, label='p2p_stun_bind')
      if host:
        local_url = f'stun:{host}:{port}'
        if local_url not in urls and len(urls) < STUN_URL_CAP:
          urls.append(local_url)
    return [{'urls': [u]} for u in urls]


_INT_FIELDS = {f.name for f in fields(Settings) if f.type in (int, 'int')}
_FLOAT_FIELDS = {f.name for f in fields(Settings) if f.type in (float, 'float')}
_BOOL_FIELDS = {f.name for f in fields(Settings) if f.type in (bool, 'bool')}


def _coerce(name, value):
  if name == 'question_legacy_cutoff_id':
    if isinstance(value, bool) or not str(value).isdecimal():
      raise ConfigError('LYRA_QUESTION_LEGACY_CUTOFF_ID must be a nonnegative integer')
    return int(value)
  if name in _INT_FIELDS:
    return int(value)
  if name in _FLOAT_FIELDS:
    return float(value)
  if name in _BOOL_FIELDS:
    return value if isinstance(value, bool) else _bool(value)
  return str(value)


def load(env=None, config_path=None):
  """TOML file (LYRA_CONFIG or config_path) first, then LYRA_* env overrides."""
  env = os.environ if env is None else env
  s = Settings()
  names = {f.name for f in fields(Settings) if f.name != 'extra'}
  path = config_path or env.get('LYRA_CONFIG')
  if path:
    try:
      import tomllib
    except ModuleNotFoundError:
      raise ConfigError('TOML configuration requires Python 3.11+. Use LYRA_* environment settings on earlier versions.') from None
    with open(path, 'rb') as fh:
      data = tomllib.load(fh)
    for k, v in data.items():
      if k in names:
        setattr(s, k, _coerce(k, v))
      else:
        s.extra[k] = v
  for k in names:
    key = f'LYRA_{k.upper()}'
    if key in env and env[key] != '':
      setattr(s, k, _coerce(k, env[key]))
  return s


def validate(s):
  """Refuse unsafe placements and transports before anything binds."""
  problems = []
  reason = synced_folder_reason(s.data_path)
  if reason:
    problems.append(f'LYRA_DATA_DIR {s.data_path} is in a synced folder ({reason}); '
                    'keep the live database on a local volume')
  if bool(s.tls_cert) != bool(s.tls_key):
    problems.append('set both LYRA_TLS_CERT and LYRA_TLS_KEY, or neither')
  if not is_loopback(s.bind):
    if not s.tls and not s.allow_plaintext_bind:
      problems.append(f'refusing plaintext bind on non-loopback {s.bind}; configure '
                      'LYRA_TLS_CERT/LYRA_TLS_KEY or bind 127.0.0.1 behind a TLS proxy')
    if not s.public_url:
      problems.append('LYRA_PUBLIC_URL is required when binding off loopback')
  if s.public_url:
    u = urlsplit(s.public_url)
    if u.scheme not in ('http', 'https') or not u.netloc:
      problems.append('LYRA_PUBLIC_URL must look like https://host[:port]')
    elif u.scheme == 'http' and not is_loopback(u.hostname or ''):
      problems.append('LYRA_PUBLIC_URL must use https off loopback')
  if s.hsts_max_age < 0:
    problems.append('LYRA_HSTS_MAX_AGE must be a nonnegative integer')
  if s.checkin_ttl_sec <= s.checkin_interval_sec:
    problems.append('LYRA_CHECKIN_TTL_SEC must exceed LYRA_CHECKIN_INTERVAL_SEC')
  if s.checkin_busy_grace_sec < s.checkin_ttl_sec:
    problems.append('LYRA_CHECKIN_BUSY_GRACE_SEC must be at least LYRA_CHECKIN_TTL_SEC')
  if s.event_retention_days < 1:
    problems.append('LYRA_EVENT_RETENTION_DAYS must be at least 1')
  if s.progress_payload_retention_sec < 0:
    problems.append('LYRA_PROGRESS_PAYLOAD_RETENTION_SEC must be nonnegative')
  if s.checkin_offline_grace_sec < -1:
    problems.append('LYRA_CHECKIN_OFFLINE_GRACE_SEC must be -1 (one check-in interval) or nonnegative')
  if s.recent_conversation_days < 1:
    problems.append('LYRA_RECENT_CONVERSATION_DAYS must be at least 1')
  cutoff = s.question_legacy_cutoff_id
  if cutoff is not None and (type(cutoff) is not int or not 0 <= cutoff <= 2**53 - 1):
    problems.append('LYRA_QUESTION_LEGACY_CUTOFF_ID must be a nonnegative safe integer')
  if min(s.wip_soft_active_tasks, s.wip_soft_waiting) < 0:
    problems.append('WIP thresholds must be nonnegative')
  if not 0 <= s.quota_spill_pct <= s.quota_hard_pct <= 100:
    problems.append('quota thresholds must satisfy 0 <= spill <= hard <= 100')
  if min(
      s.mcp_access_token_ttl_sec, s.mcp_refresh_token_ttl_sec, s.mcp_auth_code_ttl_sec,
      s.mcp_pending_auth_ttl_sec, s.mcp_refresh_grace_sec, s.mcp_client_unconsented_ttl_sec,
      s.mcp_max_waiters_per_seat, s.mcp_max_waiters_total,
      s.mcp_dcr_max_per_ip, s.mcp_dcr_window_sec,
      s.mcp_pending_max_per_ip, s.mcp_pending_window_sec,
      s.mcp_token_max_failures, s.mcp_token_window_sec,
  ) <= 0:
    problems.append('MCP/OAuth TTLs and caps must be positive')
  if s.mcp_auth_code_ttl_sec > 60:
    problems.append('LYRA_MCP_AUTH_CODE_TTL_SEC must not exceed 60')
  if not 1 <= s.guest_shell_remember_days <= 90:
    problems.append('LYRA_GUEST_SHELL_REMEMBER_DAYS must be between 1 and 90')
  if min(s.guest_max_sse_per_principal, s.guest_max_sse_total, s.guest_last_used_flush_sec) <= 0:
    problems.append('guest SSE caps and flush intervals must be positive')
  if s.guest_trusted_origins:
    try:
      parse_trusted_origins_csv(s.guest_trusted_origins)
    except ValueError as exc:
      problems.append(f'LYRA_GUEST_TRUSTED_ORIGINS: {exc}')
  if s.p2p_stun_urls:
    try:
      parse_p2p_stun_urls(s.p2p_stun_urls)
    except ValueError as exc:
      problems.append(f'LYRA_P2P_STUN_URLS: {exc}')
  if not 0 <= s.p2p_stun_port <= 65535:
    problems.append('LYRA_P2P_STUN_PORT must be between 0 and 65535')
  if s.p2p_stun_bind:
    try:
      _validate_host_token(s.p2p_stun_bind, label='LYRA_P2P_STUN_BIND')
    except ValueError as exc:
      problems.append(str(exc))
  if s.p2p_stun_public_host:
    try:
      _validate_host_token(s.p2p_stun_public_host, label='LYRA_P2P_STUN_PUBLIC_HOST')
    except ValueError as exc:
      problems.append(str(exc))
  if not hasattr(hashlib, 'scrypt'):
    problems.append(
      "Python's hashlib lacks scrypt (common with Apple's LibreSSL /usr/bin/python3 on macOS); "
      'recreate .venv with an OpenSSL-backed Python 3.11+ (e.g., Homebrew python3.11+ or python.org installer)'
    )
  if problems:
    raise ConfigError('; '.join(problems))
  return s


def describe(s):
  """Non-secret summary for check-config and startup logs."""
  return {
    'bind': s.bind, 'port': s.port, 'tls': s.tls,
    'public_url': s.public_url or None,
    'data_dir': str(s.data_path), 'db': str(s.db_path),
    'allowed_origins': sorted(s.allowed_origins()),
    'secure_cookies': s.secure_cookies(),
    'trust_proxy_headers': s.trust_proxy_headers,
    'hsts_max_age': s.hsts_max_age,
    'checkin_interval_sec': s.checkin_interval_sec,
    'checkin_ttl_sec': s.checkin_ttl_sec,
    'checkin_busy_grace_sec': s.checkin_busy_grace_sec,
    'message_ttl_sec': s.message_ttl_sec,
    'invite_ttl_sec': s.invite_ttl_sec,
    'remember_me_days': s.remember_me_days,
    'guest_shell_remember_days': s.guest_shell_remember_days,
    'recent_conversation_days': s.recent_conversation_days,
  }
