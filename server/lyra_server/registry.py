# =============================================================================
# registry.py: One-time invites, credentials, check-ins, presence, usage pools.
# =============================================================================

from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import unicodedata

from . import security
from .guest_redact import mask_credentials
from .attachments import image_type
from .billing import (API_ACCOUNT_RE, API_KEY_PREFIX, PROVIDER_NAMES, clean_billing_mode, clean_connector_release,
                      is_api_pool_row, legatus_release_target)
from .compaction import CompactionMixin, valid_percentage
from .db import dumps, loads
from .events import ApiError
from .host_config import ingest_host_config
from .progress import (
  clean_bullet_full_text, clean_bullet_summary, enforce_packet_full_text_budget,
)

log = logging.getLogger(__name__)


HANDLE_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
ACCOUNT_KEY_RE = re.compile(r'[0-9a-f]{32}')
LOCAL_POOL_KEY_RE = re.compile(r'local:[a-z0-9][a-z0-9._-]{0,62}')
LOCAL_POOL_SLUG_RE = re.compile(r'[a-z0-9][a-z0-9._-]{0,62}')
LOCAL_STATUS_VALUES = ('ready', 'sleeping', 'loading', 'offline', 'unknown')
LOCAL_TPS_SOURCES = ('measured', 'configured', 'unavailable')
WIN_DRIVE_RE = re.compile(r'^[A-Za-z]:')
ACCOUNT_TEXT_MAX_LEN = 64
ACCOUNT_TEXT_FORBIDDEN = ('@', '/', '\\')
ROSTER_ORDER_KEY = 'roster_order'
BUSY_GRACE_META_PREFIX = 'presence_busy_at:'
ROSTER_ORDER_MAX_ITEMS = 500
ROSTER_ORDER_MAX_PROVIDERS = 100
ROSTER_ORDER_SAFE_INT_MAX = (1 << 53) - 1
ROSTER_ORDER_KEYS = frozenset({'version', 'agents', 'hosts', 'providers', 'pools'})
PROVIDER_DEFAULT_LABELS = {
  'anthropic': 'Claude',
  'openai': 'ChatGPT',
  'google': 'Google AI',
  'qwen': 'Qwen',
}


def _is_valid_utf8(value):
  try:
    value.encode('utf-8')
    return True
  except UnicodeEncodeError:
    return False


def _clean_account_text(value):
  if not isinstance(value, str):
    return None
  text = value.strip()
  if not text or len(text) > ACCOUNT_TEXT_MAX_LEN or not _is_valid_utf8(text):
    return None
  if any(ch in ACCOUNT_TEXT_FORBIDDEN or unicodedata.category(ch) == 'Cc' for ch in text):
    return None
  return text


def _clean_local_text(value, limit=80):
  if not isinstance(value, str):
    return None
  text = value.strip()
  if not text or len(text) > limit or not _is_valid_utf8(text):
    return None
  if '@' in text or '\\' in text or '..' in text or text.startswith('/') or WIN_DRIVE_RE.match(text):
    return None
  if any(unicodedata.category(ch) == 'Cc' for ch in text):
    return None
  return text


def _clean_local_key(value):
  if not isinstance(value, str) or not _is_valid_utf8(value):
    return None
  text = value.strip().lower()
  if LOCAL_POOL_KEY_RE.fullmatch(text):
    return text
  if LOCAL_POOL_SLUG_RE.fullmatch(text):
    return 'local:' + text
  return None


def clean_local_info(raw):
  """Sanitize bounded runtime/hardware telemetry for a self-hosted local pool."""
  if not isinstance(raw, dict):
    return {}
  info = {}
  for key, limit in (('model', 80), ('quant', 40), ('engine', 64), ('gpu', 64)):
    text = _clean_local_text(raw.get(key), limit)
    if text:
      info[key] = text
  status = raw.get('runtime_status')
  if isinstance(status, str) and status.strip().lower() in LOCAL_STATUS_VALUES:
    info['runtime_status'] = status.strip().lower()
  tps_source = raw.get('tps_source')
  if isinstance(tps_source, str) and tps_source.strip().lower() in LOCAL_TPS_SOURCES:
    info['tps_source'] = tps_source.strip().lower()
  for key, lo, hi, allow_zero in (
    ('vram_used_gb', 0.0, 4096.0, True),
    ('vram_total_gb', 0.0, 4096.0, False),
    ('decode_tps', 0.0, 1_000_000.0, True),
    ('prefill_tps', 0.0, 10_000_000.0, True),
  ):
    val = raw.get(key)
    if type(val) in (int, float) and math.isfinite(val):
      fval = float(val)
      if (fval >= lo if allow_zero else fval > lo) and fval <= hi:
        info[key] = round(fval, 1)
  for key, lo, hi in (
    ('context_tokens', 1, 100_000_000),
    ('slots_busy', 0, 4096),
    ('slots_total', 1, 4096),
  ):
    val = raw.get(key)
    if type(val) is int and lo <= val <= hi:
      info[key] = val
  if 'slots_busy' in info and 'slots_total' in info and info['slots_busy'] > info['slots_total']:
    info['slots_busy'] = info['slots_total']
  return info


def is_local_pool_row(row):
  if not row:
    return False
  keys = row.keys()
  ak = row['account_key'] if 'account_key' in keys else None
  if isinstance(ak, str) and ak.startswith('local:'):
    return True
  raw = loads(row['usage'], None) if 'usage' in keys else None
  return isinstance(raw, dict) and raw.get('_kind') == 'local'


def pool_kind_of(row):
  """'local', 'api' or 'cloud' for a pools row (it needs account_key, and usage for older local pools), else None."""
  if not row:
    return None
  return 'local' if is_local_pool_row(row) else 'api' if is_api_pool_row(row) else 'cloud'


def extract_local_info(usage_text):
  raw = loads(usage_text, None)
  if isinstance(raw, dict) and raw.get('_kind') == 'local':
    return clean_local_info(raw.get('_local'))
  return None
POOL_PROVIDER_ORDER = ('anthropic', 'openai', 'google', 'moonshot', 'xai', 'qwen')
RESERVED_HANDLES = {'owner', 'admin', 'lyra', 'system'}
LEGACY_ROLE_TIERS = ('member', 'senator', 'consul', 'owner')
RETIRED_ROLE_TIERS = ('member', 'consul', 'owner')
ROLE_TIERS = ('senator',)
# Charter consolidation left the original order of role inheritance intact.
ROLE_ORDER = LEGACY_ROLE_TIERS
MAX_CONSULS = 2                    # Task #36: Co-Consuls, like the Republic's two
POLICY_TEXT_LIMIT = 32768
BADGE_DEFAULTS = {'consul': 'crown', 'senator': 'portico'}
BADGE_GLYPHS = ('crown', 'portico', 'star', 'shield')
BADGE_COLORS = ('face', 'ink', 'rim')


def is_senator(actor):
  return bool(actor and actor['status'] == 'admitted' and actor['role'] in ('senator', 'consul'))


def can_read_all(actor, is_admin):
  return is_admin or is_senator(actor)


MODES = ('queue', 'jump', 'steer')
STATUS_KEYS = ('model', 'effort', 'context_pct', 'busy', 'attached', 'version', 'gate', 'activity',
               'auto_compact_pct', 'auto_compact_paused', 'claim_paused')
ACTIVITY_STATES = ('busy', 'idle', 'waiting_input', 'unknown')
# Effective statuses that mean the agent is still in a turn.
WORKING_STATUSES = ('working', 'stale', 'stalled', 'needs_input')
# A message is handed over a moment before the turn it starts: look back this far from the turn start.
HANDOFF_SLACK_SEC = 120
IDLE_SOURCES = ('stop', 'stop_failure', 'idle_prompt')
# Offline agents silent past the cutoff that still hold work state to clear (Task #329 N6).
DEFERRED_CLEAR_SQL = (
  "SELECT p.principal_id FROM presence p WHERE p.online=0 AND COALESCE(p.connector, '') != 'mcp' "
  'AND (p.last_checkin_at IS NULL OR p.last_checkin_at < ?) AND ('
  'EXISTS (SELECT 1 FROM meta m WHERE m.key = ? || p.principal_id) '
  'OR EXISTS (SELECT 1 FROM owner_work_detail w WHERE w.principal_id = p.principal_id) '
  "OR EXISTS (SELECT 1 FROM agent_steer s WHERE s.principal_id = p.principal_id AND s.status = 'running'))"
)
def progress_left_over(phase, updated_at, busy, act_state, act_since, now, stale_sec):
  """True for active progress left over from an earlier turn.

  The agent explicitly reports idle (busy false or activity idle) and the progress
  is older than that idle transition or older than stale_sec. input_required is
  never left over: it marks a question the agent is waiting on. Presence and
  message views share this rule so they never disagree.
  """
  if not phase or phase == 'input_required' or updated_at is None:
    return False
  if busy is not False and act_state != 'idle':
    return False
  if act_state == 'idle' and isinstance(act_since, (int, float)) and updated_at < act_since:
    return True
  return now - updated_at > stale_sec


# Avatar images are same-origin paths only: packaged or operator files under /static/avatars/,
# or files in <data_dir>/avatars/ served by GET /api/v1/avatars/<file> (uploads are named
# <sha256_16>.<ext>). One safe leaf name, no "..", so no traversal, schemes or data: URLs.
AVATAR_FILE_RE = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}')
AVATAR_HASHED_RE = re.compile(r'[0-9a-f]{16}\.(?:png|jpg|webp)')
AVATAR_IMAGE_RE = re.compile(r'^/(?:static|api/v1)/avatars/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}$')
AVATAR_TYPES = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}


def _clip(value, limit):
  if value is None:
    return None
  return str(value).strip()[:limit] or None


def clean_mcp_runtime(label):
  if label is None:
    return None
  if not isinstance(label, str) or len(label) > 64 or any(unicodedata.category(ch) == 'Cc' for ch in label):
    raise ApiError(422, 'bad_runtime', 'use up to 64 characters without control characters')
  return label.strip() or None


def clean_avatar(value):
  if value is None:
    return None
  def safe_icon(icon):
    return (isinstance(icon, str) and bool(icon.strip()) and all(
      ch in '-_ \u200d' or unicodedata.category(ch)[0] in 'LNMS' and ch not in '<>=$'
      for ch in icon))
  if isinstance(value, dict):
    if (not value or set(value) - {'icon', 'color', 'image'} or
        ('icon' in value and not safe_icon(value['icon'])) or
        ('image' in value and (not isinstance(value['image'], str) or '..' in value['image']
                               or not AVATAR_IMAGE_RE.fullmatch(value['image']))) or
        ('color' in value and (not isinstance(value['color'], str) or not re.fullmatch(
          r'(?:#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}|[A-Za-z][A-Za-z0-9-]{0,31})',
          value['color'])))):
      raise ApiError(422, 'bad_avatar', 'expected a safe icon, color, or image path')
  elif not safe_icon(value):
    raise ApiError(422, 'bad_avatar', 'invalid avatar preset')
  encoded = dumps(value)
  if len(encoded.encode('utf-8')) > 128:
    raise ApiError(422, 'bad_avatar', 'avatar exceeds 128 bytes')
  return encoded


DISK_VOLUME_LABEL_RE = re.compile(r'^(?:[A-Z]:|/|Vol \d{1,2})$')
GPU_NAME_DRIVE_RE = re.compile(r'^[A-Za-z]:')
MAX_DISK_VOLUMES = 8
MAX_HOST_GPUS = 8


def _clean_gpu_name(value):
  if not isinstance(value, str):
    return None
  text = value.strip()
  if not text or len(text) > 64 or not text.isprintable():
    return None
  if '@' in text or '\\' in text or '..' in text or text.startswith('/') or GPU_NAME_DRIVE_RE.match(text):
    return None
  return text


def clean_host_metrics(data):
  if not isinstance(data, dict):
    return {}
  metrics = {}
  for key in ('os', 'arch', 'ip'):
    value = data.get(key)
    if isinstance(value, str) and value.strip():
      metrics[key] = value.strip()[:128]
  cpu = data.get('cpu_count')
  if type(cpu) is int and cpu >= 1:
    metrics['cpu_count'] = min(cpu, 65536)
  for key in ('mem_total_gb', 'mem_used_gb', 'mem_free_gb', 'mem_used_pct', 'disk_total_gb',
              'disk_free_gb', 'disk_used_pct', 'uptime_sec'):
    value = data.get(key)
    if type(value) in (float, int) and 0 <= value <= 1e20 and math.isfinite(value):
      metrics[key] = min(100.0, float(value)) if key.endswith('_pct') else float(value)
  raw_vols = data.get('disk_volumes')
  if isinstance(raw_vols, list):
    volumes = []
    for item in raw_vols:
      if len(volumes) >= MAX_DISK_VOLUMES:
        break
      if not isinstance(item, dict):
        continue
      lbl = item.get('label')
      if not isinstance(lbl, str):
        continue
      label = lbl.strip()
      if not DISK_VOLUME_LABEL_RE.fullmatch(label):
        continue
      total = item.get('total_gb')
      free = item.get('free_gb')
      if (type(total) not in (int, float) or not math.isfinite(total) or not (0.0 < total <= 1e7)
          or type(free) not in (int, float) or not math.isfinite(free) or free < 0.0 or free > total * 1.01):
        continue
      total_gb = round(float(total), 1)
      if total_gb <= 0.0:
        continue
      free_gb = min(total_gb, round(float(free), 1))
      pct = item.get('used_pct')
      if type(pct) in (int, float) and math.isfinite(pct) and 0.0 <= pct <= 100.0:
        used_pct = round(float(pct), 1)
      else:
        used_pct = round(min(100.0, max(0.0, 100.0 * (total_gb - free_gb) / total_gb)), 1)
      volumes.append({'label': label, 'total_gb': total_gb, 'free_gb': free_gb, 'used_pct': used_pct})
    if volumes:
      metrics['disk_volumes'] = volumes
  raw_gpus = data.get('gpus')
  if isinstance(raw_gpus, list):
    gpus = []
    for item in raw_gpus:
      if len(gpus) >= MAX_HOST_GPUS:
        break
      if not isinstance(item, dict):
        continue
      name = _clean_gpu_name(item.get('name'))
      if not name:
        continue
      gpu = {'name': name}
      util = item.get('util_pct')
      if type(util) in (int, float) and math.isfinite(util) and 0.0 <= util <= 100.0:
        gpu['util_pct'] = round(float(util), 1)
      vram_total = item.get('vram_total_gb')
      if type(vram_total) in (int, float) and math.isfinite(vram_total) and 0.0 < vram_total <= 4096.0:
        gpu['vram_total_gb'] = round(float(vram_total), 1)
      vram_used = item.get('vram_used_gb')
      if type(vram_used) in (int, float) and math.isfinite(vram_used) and 0.0 <= vram_used <= 4096.0:
        if 'vram_total_gb' not in gpu or vram_used <= float(vram_total) * 1.01:
          used_gb = round(float(vram_used), 1)
          if 'vram_total_gb' in gpu:
            used_gb = min(gpu['vram_total_gb'], used_gb)
          gpu['vram_used_gb'] = used_gb
      vram_pct = item.get('vram_used_pct')
      if type(vram_pct) in (int, float) and math.isfinite(vram_pct) and 0.0 <= vram_pct <= 100.0:
        gpu['vram_used_pct'] = round(float(vram_pct), 1)
      elif 'vram_used_gb' in gpu and 'vram_total_gb' in gpu:
        gpu['vram_used_pct'] = round(min(100.0, 100.0 * gpu['vram_used_gb'] / gpu['vram_total_gb']), 1)
      gpus.append(gpu)
    if gpus:
      metrics['gpus'] = gpus
  return metrics


def _metrics_summary(metrics):
  gpus = metrics.get('gpus') if isinstance(metrics.get('gpus'), list) else []
  vols = metrics.get('disk_volumes') if isinstance(metrics.get('disk_volumes'), list) else []
  vram_total = sum(g['vram_total_gb'] for g in gpus
                   if type(g.get('vram_total_gb')) in (int, float) and type(g.get('vram_used_gb')) in (int, float))
  vram_used = sum(g['vram_used_gb'] for g in gpus
                  if type(g.get('vram_total_gb')) in (int, float) and type(g.get('vram_used_gb')) in (int, float))
  if vram_total > 0:
    vram_bucket = int(min(100.0, 100.0 * vram_used / vram_total) // 10)
  else:
    pcts = [g['vram_used_pct'] for g in gpus if type(g.get('vram_used_pct')) in (int, float)]
    vram_bucket = int(max(pcts) // 10) if pcts else -1
  utils = [g['util_pct'] for g in gpus if type(g.get('util_pct')) in (int, float)]
  util_bucket = int(max(utils) // 25) if utils else -1
  return (bool(metrics), metrics.get('os'), metrics.get('arch'), metrics.get('ip'), metrics.get('cpu_count'),
          *(int(metrics.get(key, -10) // 10) for key in ('mem_used_pct', 'disk_used_pct')),
          len(vols), len(gpus), vram_bucket, util_bucket)


def _pool_provider_rank(provider):
  p = (provider or '').lower()
  try:
    return (POOL_PROVIDER_ORDER.index(p), p)
  except ValueError:
    return (len(POOL_PROVIDER_ORDER), p)


MCP_SEAT_CAPABILITIES = {'images': True, 'files': True}   # Remote MCP seats can read attachments through read_attachment


def clean_capabilities(caps):
  result = {key: isinstance(caps, dict) and caps.get(key) is True for key in ('images', 'files')}
  for opt in ('compact', 'steer', 'hook_repair', 'system_sender', 'usage_ledger', 'usage_pending', 'host_config_v1', 'large_files'):
    if isinstance(caps, dict) and caps.get(opt) is True:
      result[opt] = True
  for bkey in ('guest_turns', 'guest_widget_actions', 'widget_bot_wakes_v1'):
    if isinstance(caps, dict) and type(caps.get(bkey)) is bool:
      result[bkey] = caps[bkey]
  if isinstance(caps, dict) and isinstance(caps.get('guest_tool_mode'), str):
    mode = caps['guest_tool_mode'].strip()
    if 1 <= len(mode) <= 32 and re.fullmatch(r'[A-Za-z0-9_.-]+', mode):
      result['guest_tool_mode'] = mode
  return result


def clean_modes(modes):
  out = [m for m in MODES if m in (modes or [])]
  return out if 'queue' in out else ['queue'] + [m for m in out if m != 'queue']


POOL_USAGE_TTL = 600
MAX_USAGE_METRICS = 12


def pool_usage_stale(reporter_online, reported_at, now):
  return not reporter_online or not reported_at or now - reported_at > POOL_USAGE_TTL


_FRACTION_RE = re.compile(r'\.(\d+)')
_DAY_WINDOW_RE = re.compile(r'daily|24\s*h', re.I)
_WEEK_WINDOW_RE = re.compile(r'week|7\s*-?\s*d(?:ay)?s?\b', re.I)
_SHORT_WINDOW_RE = re.compile(r'(^|[^0-9])5\s*-?\s*h(?:ou)?r?s?\b|\bfive[\s-]*hours?\b|\bsession\b', re.I)


def reset_time(value):
  """Epoch seconds from a report's resets_at (epoch or ISO 8601), like resetAt() on the board, else None."""
  if value is None or isinstance(value, bool):
    return None
  try:
    at = float(value)
  except OverflowError:
    return None
  except (TypeError, ValueError):
    # Python 3.9 reads only 3 or 6 fractional digits.
    text = _FRACTION_RE.sub(lambda m: '.' + m[1][:6].ljust(6, '0'), str(value).strip().replace('Z', '+00:00'), count=1)
    try:
      at = datetime.fromisoformat(text)
    except ValueError:
      return None
    at = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
  return at if math.isfinite(at) and at > 0 else None


def window_seconds(m):
  """Task #264: a quota window's length in seconds, from the connector's window_sec (one minute to 40 days) or a
  known name (5-hour or session, daily, weekly, monthly), else None. The board paces the bar against it."""
  w = m.get('window_sec', m.get('win'))  # clean_usage also reads back normalized, stored windows
  if type(w) is int and 60 <= w <= 40 * 86400:
    return w
  name = str(m.get('name') or '')
  if _SHORT_WINDOW_RE.search(name):
    return 18000
  if _DAY_WINDOW_RE.search(name):
    return 86400
  if _WEEK_WINDOW_RE.search(name):
    return 604800
  if re.search(r'month', name, re.I):
    return 2592000
  return None


def clean_usage(usage):
  """Provider-neutral metrics: [{name, group, used_pct, remaining_pct, resets_at, unit, note, win}]."""
  if not isinstance(usage, dict):
    return None
  metrics = []
  for m in (usage.get('metrics') or [])[:MAX_USAGE_METRICS]:
    if not isinstance(m, dict) or not m.get('name'):
      continue
    item = {'name': _clip(m.get('name'), 40)}
    group = _clip(m.get('group'), 32)
    if group:
      item['group'] = group
    for k in ('used_pct', 'remaining_pct'):
      v = m.get(k)
      if isinstance(v, (int, float)):
        item[k] = max(0.0, min(100.0, float(v)))
    for k in ('resets_at', 'unit', 'note'):
      if m.get(k) is not None:
        item[k] = _clip(m.get(k), 64)
    win = window_seconds(m)
    if win:
      item['win'] = win
    metrics.append(item)
  return {'metrics': metrics} if metrics else None


def merge_usage_windows(previous, reported_at, usage, now):
  """Keep live siblings of a partial report, in board order. Only the server writes _reported_at."""
  rows = usage['metrics']
  if not reported_at or not 0 <= now - reported_at < POOL_USAGE_TTL or len(rows) >= MAX_USAGE_METRICS:
    return usage

  def key(m):
    return m.get('group'), m['name']

  incoming = {key(m): m for m in rows}
  if len(incoming) != len(rows):  # ambiguous snapshot
    return usage
  groups = {m.get('group') for m in rows if m.get('win')}
  kept = {}
  for old in previous.get('metrics', ()):
    if key(old) in incoming or old.get('group') not in groups or not old.get('win'):
      continue
    # A later heartbeat can renew the pool timestamp, never the absent window's.
    seen = old.get('_reported_at', reported_at)
    reset = reset_time(old.get('resets_at'))
    if 0 <= now - seen < POOL_USAGE_TTL and reset is not None and reset > now:
      kept[key(old)] = dict(old, _reported_at=seen)
      if len(kept) + len(rows) == MAX_USAGE_METRICS:
        break
  if not kept:
    return usage
  # Keep the original slots during a partial refresh so neither group order nor SSE churns.
  order = dict.fromkeys(key(m) for m in previous['metrics'])
  order.update(incoming)
  order.update(kept)
  return {'metrics': [m for m in order.values() if m is not None]}


def native_usage_receipt(previous, data, connector, now):
  """Track measurement time independently of the board's last accepted write."""
  receipt = previous.get('_native')
  stamp, age = data.get('native_sample_at'), data.get('native_sample_age_seconds')
  if (connector == 'legatus' and type(stamp) in (int, float) and 0 < stamp < 1e12
      and type(age) in (int, float) and 0 <= age < 600):
    measured = now - age
    if receipt and receipt.get('source_at') == stamp:
      measured = min(measured, receipt['sampled_at'])
    return {'source_at': stamp, 'sampled_at': measured, 'accepted_at': now}
  return receipt


def recovery_coverage(c, key, now):
  record = c.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
  if not record:
    return {}
  old_pool, moved_at = loads(record['value'])
  row = c.execute('SELECT usage FROM pools WHERE id=?', (old_pool,)).fetchone()
  receipt = (loads(row['usage'], {}) or {}).get('_native', {}) if row else {}
  # Reporter changes clear pool.usage. Sidecar writes preserve, but never renew, this evidence.
  left = max(0, receipt['sampled_at'] + 600 - now) if receipt else 0
  covered = left > 0 and receipt['accepted_at'] >= moved_at
  return {'quota_recovery': {'pool_id': old_pool, 'covered': covered, 'fresh_seconds_left': left if covered else 0}}


WAKE_KINDS = ('none', 'claim_wait', 'tmux', 'desktop_thread', 'command', 'webhook')
SERVER_KINDS = ('server', 'pc', 'bastion', 'proxy')
SERVER_STATUSES = ('active', 'offline', 'maintenance', 'retired')


# --- model catalog and desired model (schema v7) -----------------------------
# Nothing here names a provider's models or efforts: agents report their own catalog and the
# server only bounds, normalizes and checks requests against it.

MODEL_CONFIG_ACTIVE = ('queued', 'pending_turn_end', 'applying')
MODEL_CONFIG_RANK = {'queued': 0, 'pending_turn_end': 1, 'applying': 2, 'applied': 3, 'failed': 3, 'cancelled': 3}
MODEL_ACK_STATUSES = ('pending_turn_end', 'applying', 'applied', 'failed')
MODEL_CONFIG_FIELDS = ('request_id', 'desired_model', 'desired_effort', 'apply_when', 'status', 'error',
                       'requested_by_principal_id', 'requested_at', 'updated_at', 'acked_at',
                       'applied_model', 'applied_effort', 'catalog_refresh_requested_at',
                       'confirmed_model', 'confirmed_effort')


def _catalog_text(value, field, limit, required=False):
  if value is None or (not required and isinstance(value, str) and not value.strip()):
    if required:
      raise ApiError(422, 'bad_model_catalog', f'{field} is required')
    return None
  if not isinstance(value, str) or not value.strip():
    raise ApiError(422, 'bad_model_catalog', f'{field} must be a non-empty string')
  value = value.strip()
  if len(value) > limit:
    raise ApiError(422, 'bad_model_catalog', f'{field} exceeds {limit} characters')
  if any(unicodedata.category(ch)[0] == 'C' for ch in value):
    raise ApiError(422, 'bad_model_catalog', f'{field} contains control characters')
  return value


def clean_model_catalog(value, now):
  """An agent-reported catalog, bounded and normalized, or 422 bad_model_catalog.

  {"hot_switch": bool, "source": str | null, "updated_at": float,
   "models": [{"id", "label", "efforts": [str], "default_effort", "description"}]}
  """
  if not isinstance(value, dict):
    raise ApiError(422, 'bad_model_catalog', 'model_catalog must be an object or null')
  hot = value.get('hot_switch', False)
  if not isinstance(hot, bool):
    raise ApiError(422, 'bad_model_catalog', 'hot_switch must be true or false')
  source = _catalog_text(value.get('source'), 'source', 64)
  updated = value.get('updated_at')
  if updated is None:
    updated = now
  elif type(updated) not in (int, float) or not math.isfinite(updated) or updated <= 0:
    raise ApiError(422, 'bad_model_catalog', 'updated_at must be epoch seconds')
  raw_models = value.get('models', [])
  if not isinstance(raw_models, list):
    raise ApiError(422, 'bad_model_catalog', 'models must be a list')
  if len(raw_models) > 64:
    raise ApiError(422, 'bad_model_catalog', 'at most 64 models')
  models, seen = [], set()
  for m in raw_models:
    if not isinstance(m, dict):
      raise ApiError(422, 'bad_model_catalog', 'each model must be an object')
    mid = _catalog_text(m.get('id'), 'model id', 128, required=True)
    if mid in seen:
      raise ApiError(422, 'bad_model_catalog', f'duplicate model id {mid}')
    seen.add(mid)
    raw_efforts = m.get('efforts') if m.get('efforts') is not None else []
    if not isinstance(raw_efforts, list):
      raise ApiError(422, 'bad_model_catalog', f'efforts of {mid} must be a list')
    if len(raw_efforts) > 16:
      raise ApiError(422, 'bad_model_catalog', f'at most 16 efforts for {mid}')
    efforts = []
    for e in raw_efforts:
      e = _catalog_text(e, 'effort', 32, required=True)
      if e in efforts:
        raise ApiError(422, 'bad_model_catalog', f'duplicate effort {e} for {mid}')
      efforts.append(e)
    default = _catalog_text(m.get('default_effort'), 'default_effort', 32)
    if default is not None and default not in efforts:
      raise ApiError(422, 'bad_model_catalog', f'default_effort of {mid} must be one of its efforts')
    models.append({'id': mid, 'label': _catalog_text(m.get('label'), 'model label', 128) or mid,
                   'efforts': efforts, 'default_effort': default,
                   'description': _catalog_text(m.get('description'), 'description', 160)})
  return {'hot_switch': hot, 'source': source, 'updated_at': float(updated), 'models': models}


def _catalog_content(text):
  """A stored catalog without its timestamp, to tell real changes from re-reports."""
  cat = loads(text)
  return {k: v for k, v in cat.items() if k != 'updated_at'} if isinstance(cat, dict) else cat


def _find_model(catalog, ident):
  models = (catalog.get('models') or []) if isinstance(catalog, dict) else []
  if not ident:
    return None
  return (next((m for m in models if m.get('id') == ident), None) or
          next((m for m in models if m.get('label') == ident), None))


def _default_roster_order():
  return {'version': 1, 'agents': [], 'hosts': [], 'providers': [], 'pools': {}}


def _validate_roster_int_list(raw_list, field_name):
  if not isinstance(raw_list, list):
    raise ApiError(422, 'bad_roster_order', f'{field_name} must be a list')
  if len(raw_list) > ROSTER_ORDER_MAX_ITEMS:
    raise ApiError(422, 'bad_roster_order', f'{field_name} exceeds {ROSTER_ORDER_MAX_ITEMS} items')
  out, seen = [], set()
  for item in raw_list:
    if type(item) is not int or item <= 0 or item > ROSTER_ORDER_SAFE_INT_MAX:
      raise ApiError(422, 'bad_roster_order', f'{field_name} must contain positive safe integers')
    if item not in seen:
      seen.add(item)
      out.append(item)
  return out


def _validate_roster_str_key(item, field_name, *, max_len, lower=False, forbidden=()):
  if not isinstance(item, str) or not _is_valid_utf8(item):
    raise ApiError(422, 'bad_roster_order', f'{field_name} entries must be valid strings')
  text = item.strip()
  if lower:
    text = text.lower()
  if (not text or len(text) > max_len or text in forbidden or
      any(ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch) == 'Cc' for ch in text)):
    raise ApiError(422, 'bad_roster_order', f'invalid entry in {field_name}')
  return text


def _validate_roster_str_list(raw_list, field_name, *, max_len, lower=False, forbidden=()):
  if not isinstance(raw_list, list):
    raise ApiError(422, 'bad_roster_order', f'{field_name} must be a list')
  if len(raw_list) > ROSTER_ORDER_MAX_ITEMS:
    raise ApiError(422, 'bad_roster_order', f'{field_name} exceeds {ROSTER_ORDER_MAX_ITEMS} items')
  out, seen = [], set()
  for item in raw_list:
    text = _validate_roster_str_key(item, field_name, max_len=max_len, lower=lower, forbidden=forbidden)
    if text not in seen:
      seen.add(text)
      out.append(text)
  return out


def _validate_roster_order(raw):
  if not isinstance(raw, dict):
    raise ApiError(422, 'bad_roster_order', 'roster order payload must be an object')
  unknown = set(raw.keys()) - ROSTER_ORDER_KEYS
  if unknown:
    raise ApiError(422, 'bad_roster_order', f'unsupported keys: {sorted(unknown)[0]}')
  version = raw.get('version', 1)
  if type(version) is not int or version != 1:
    raise ApiError(422, 'bad_roster_order', 'version must be 1')
  agents = _validate_roster_int_list(raw.get('agents', []), 'agents')
  hosts = _validate_roster_str_list(raw.get('hosts', []), 'hosts', max_len=128, forbidden=('__unknown__',))
  providers = _validate_roster_str_list(raw.get('providers', []), 'providers', max_len=64, lower=True)
  raw_pools = raw.get('pools', {})
  if not isinstance(raw_pools, dict):
    raise ApiError(422, 'bad_roster_order', 'pools must be an object')
  if len(raw_pools) > ROSTER_ORDER_MAX_PROVIDERS:
    raise ApiError(422, 'bad_roster_order', f'pools exceeds {ROSTER_ORDER_MAX_PROVIDERS} providers')
  pools, seen_providers = {}, set()
  for k, v in raw_pools.items():
    pk = _validate_roster_str_key(k, 'pools key', max_len=64, lower=True, forbidden=('__proto__', 'constructor', 'prototype'))
    if pk in seen_providers:
      raise ApiError(422, 'bad_roster_order', f'duplicate pools provider {pk}')
    seen_providers.add(pk)
    cleaned = _validate_roster_int_list(v, f'pools.{pk}')
    if cleaned:
      pools[pk] = cleaned
  return {'version': 1, 'agents': agents, 'hosts': hosts, 'providers': providers, 'pools': pools}


class RegistryMixin(CompactionMixin):

  def _init_registry(self):
    self._avatar_upload_rl = security.LoginThrottle(10, 3600, self.now)
    self._claim_lock = threading.Lock()
    self._active_claimers = {}
    self._last_claim_at = {}
    self._last_busy_at = {}
    self._load_busy_grace()
    self._control_lock = threading.Lock()
    self._control_waiters = {}

  def _notify_control_waiters(self, pid=None):
    with self._control_lock:
      if pid is None:
        waiters = list(self._control_waiters.values())
        self._control_waiters.clear()
      else:
        ev = self._control_waiters.get(pid)
        waiters = [ev] if ev is not None else []
    for ev in waiters:
      ev.set()

  @staticmethod
  def _clear_owner_work_detail(c, pid):
    c.execute('DELETE FROM owner_work_detail WHERE principal_id=?', (pid,))

  @staticmethod
  def _close_running_steer(c, pid, now, *, message_id=None, conversation_id=None, comment_thread_id=None, up_to_id=None):
    if message_id is not None:
      c.execute(
        "UPDATE agent_steer SET status='applied', updated_at=? WHERE principal_id=? AND message_id=? "
        "AND status IN ('running', 'interrupting', 'queued', 'fallback_queued')",
        (now, pid, message_id),
      )
      return
    if conversation_id is not None:
      bound = ' AND s.message_id<=?' if up_to_id is not None else ''
      cap_args = (int(up_to_id),) if up_to_id is not None else ()
      rows = c.execute(
        f"SELECT s.id FROM agent_steer s JOIN messages m ON m.id=s.message_id "
        f"WHERE s.principal_id=? AND s.conversation_id=? AND m.comment_thread_id IS ? AND s.status='running'{bound}",
        (pid, conversation_id, comment_thread_id, *cap_args),
      ).fetchall()
      for r in rows:
        c.execute("UPDATE agent_steer SET status='applied', updated_at=? WHERE id=?", (now, r['id']))
      return
    c.execute(
      "UPDATE agent_steer SET status='applied', updated_at=? WHERE principal_id=? AND status='running'",
      (now, pid),
    )

  def _expire_open_steers_for_msg(self, c, mid, now, *, status='expired', reason=None, recipient_id=None):
    if recipient_id is not None:
      cur = c.execute(
        "UPDATE agent_steer SET status=?, updated_at=?, note=? "
        "WHERE message_id=? AND principal_id=? AND status IN ('queued', 'interrupting', 'fallback_queued', 'running')",
        (status, now, _clip(reason, 240), mid, recipient_id),
      )
    else:
      cur = c.execute(
        "UPDATE agent_steer SET status=?, updated_at=?, note=? "
        "WHERE message_id=? AND status IN ('queued', 'interrupting', 'fallback_queued', 'running')",
        (status, now, _clip(reason, 240), mid),
      )
    return cur.rowcount

  @staticmethod
  def steer_control(c, pid):
    """Latest active interrupt-tier steer control signal for an agent (IDs/status only, never body)."""
    row = c.execute(
      """SELECT s.request_id, s.message_id, s.conversation_id, s.priority, s.sender_tier, s.status, s.requested_at
         FROM agent_steer s
         JOIN messages m ON m.id = s.message_id
         WHERE s.principal_id=? AND s.status IN ('queued', 'interrupting')
           AND (m.state='waiting' OR EXISTS (
             SELECT 1 FROM message_deliveries md
             WHERE md.message_id=m.id AND md.recipient_id=s.principal_id AND md.state='waiting'
           ))
         ORDER BY s.priority DESC, s.requested_at ASC, s.id ASC LIMIT 1""",
      (pid,),
    ).fetchone()
    return {'request': dict(row) if row is not None else None}

  def steer_control_view(self, pid):
    with self.db.lock:
      return self.steer_control(self.db.conn, pid)

  def _ack_steer(self, c, pid, ack, now):
    if not isinstance(ack, dict):
      raise ApiError(422, 'bad_steer_ack', 'expected a steer acknowledgement object')
    rid = ack.get('request_id')
    st = ack.get('status')
    if not isinstance(rid, str) or not rid.strip():
      raise ApiError(422, 'bad_steer_ack', 'request_id is required')
    if st not in ('interrupting', 'fallback_queued', 'applied', 'cancelled'):
      raise ApiError(422, 'bad_steer_ack', 'status must be interrupting, fallback_queued, applied, or cancelled')
    rid = rid.strip()
    note = _clip(ack.get('note'), 240) if isinstance(ack.get('note'), str) else None
    row = c.execute('SELECT * FROM agent_steer WHERE principal_id=? AND request_id=?', (pid, rid)).fetchone()
    if row is None:
      raise ApiError(404, 'no_steer_request', 'unknown steer request')
    cur = row['status']
    if cur == st:
      out = dict(row)
      out['did_interrupt'] = bool(out['did_interrupt'])
      return out
    terminal = ('applied', 'expired', 'cancelled')
    if cur in terminal:
      raise ApiError(409, 'invalid_transition', f'a {cur} steer request cannot move to {st}', current_status=cur)
    if cur == 'running' and st in ('interrupting', 'fallback_queued'):
      raise ApiError(409, 'invalid_transition', f'a {cur} steer request cannot move to {st}', current_status=cur)
    c.execute(
      "UPDATE agent_steer SET status=?, "
      "did_interrupt=CASE WHEN ?='fallback_queued' THEN 0 ELSE did_interrupt END, "
      "acked_at=COALESCE(acked_at, ?), updated_at=?, note=COALESCE(?, note) "
      "WHERE id=?",
      (st, st, now, now, note, row['id']),
    )
    self.events.append(c, 'principal', id=pid, action='steer_updated', request_id=rid, status=st)
    out = dict(c.execute('SELECT * FROM agent_steer WHERE id=?', (row['id'],)).fetchone())
    out['did_interrupt'] = bool(out['did_interrupt'])
    return out

  def ack_steer(self, principal, data):
    now = self.now()
    with self.db.tx() as c:
      row = self._ack_steer(c, principal['id'], data, now)
      ctrl = self.steer_control(c, principal['id'])
    self.events.notify()
    self._notify_control_waiters(principal['id'])
    return {'ok': True, 'steer': row, 'steer_control': ctrl}

  def wait_control(self, agent, *, wait=25.0, cursor=None):
    """Single-waiter-per-agent long-poll for break-in steer signals (does not consume a claim slot)."""
    pid = agent['id']
    ev = threading.Event()
    with self._control_lock:
      prev = self._control_waiters.get(pid)
      self._control_waiters[pid] = ev
    if prev is not None and prev is not ev:
      prev.set()
    deadline = time.monotonic() + max(0.0, min(float(wait), 55.0))
    stop_ev = getattr(self, '_stop', None)
    try:
      while True:
        if stop_ev is not None and stop_ev.is_set():
          return {'steer': None, 'cursor': cursor}
        with self.db.lock:
          p = self.db.conn.execute("SELECT id, status FROM principals WHERE id=? AND status='admitted'", (pid,)).fetchone()
          if not p:
            raise ApiError(401, 'revoked', 'credential is no longer valid')
          ctrl = self.steer_control(self.db.conn, pid)
        req = ctrl['request']
        token = f"{req['request_id']}:{req['status']}" if req else 'none'
        if req is not None and (cursor is None or token != cursor):
          return {'steer': req, 'cursor': token}
        if cursor is not None and cursor != 'none' and req is None:
          return {'steer': None, 'cursor': 'none'}
        with self._control_lock:
          superseded = self._control_waiters.get(pid) is not ev
        if superseded:
          return {'steer': req, 'cursor': token, 'superseded': True}
        left = deadline - time.monotonic()
        if left <= 0:
          return {'steer': req, 'cursor': token}
        ev.wait(min(left, 5.0))
        ev.clear()
    finally:
      with self._control_lock:
        if self._control_waiters.get(pid) is ev:
          del self._control_waiters[pid]

  def note_claim_enter(self, pid):
    now = self.now()
    with self._claim_lock:
      self._active_claimers[pid] = self._active_claimers.get(pid, 0) + 1
      self._last_claim_at[pid] = now

  def note_claim_touch(self, pid):
    now = self.now()
    with self._claim_lock:
      self._last_claim_at[pid] = now

  def note_claim_exit(self, pid):
    now = self.now()
    with self._claim_lock:
      self._active_claimers[pid] = max(0, self._active_claimers.get(pid, 0) - 1)
      self._last_claim_at[pid] = now

  def is_consumer_active(self, pid, now):
    with self._claim_lock:
      if self._active_claimers.get(pid, 0) > 0:
        return True
      last = self._last_claim_at.get(pid)
    if last is None:                  # Task #329 N7: a restart is not a consumer that stopped claiming
      last = getattr(self, '_started_at', None)
    return last is not None and (now - last) <= self.settings.consumer_stale_sec

  def _last_claim_ts(self, pid):
    with self._claim_lock:
      return self._last_claim_at.get(pid)

  def _load_busy_grace(self):
    loaded = {}
    with self.db.lock:
      rows = self.db.conn.execute(
        'SELECT key, value FROM meta WHERE key LIKE ?', (f'{BUSY_GRACE_META_PREFIX}%',)
      ).fetchall()
    for r in rows:
      suffix = r['key'][len(BUSY_GRACE_META_PREFIX):]
      if not suffix.isdigit():
        continue
      try:
        ts = float(r['value'])
      except (TypeError, ValueError):
        continue
      if math.isfinite(ts):
        loaded[int(suffix)] = ts
    with self._claim_lock:
      self._last_busy_at = loaded

  def note_busy(self, pid, now=None, c=None):
    """Persist recent working activity or working-to-idle transition for inter-turn consumer grace."""
    ts = float(self.now() if now is None else now)
    with self._claim_lock:
      prev = self._last_busy_at.get(pid)
      ts = max(prev, ts) if prev is not None else ts
    key = f'{BUSY_GRACE_META_PREFIX}{int(pid)}'
    val = repr(ts)
    if c is not None:
      c.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', (key, val))
    else:
      with self.db.tx() as tx:
        tx.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', (key, val))
    with self._claim_lock:
      prev = self._last_busy_at.get(pid)
      self._last_busy_at[pid] = max(prev, ts) if prev is not None else ts

  def _clear_busy(self, pid, c=None):
    key = f'{BUSY_GRACE_META_PREFIX}{int(pid)}'
    if c is not None:
      c.execute('DELETE FROM meta WHERE key=?', (key,))
    else:
      with self.db.tx() as tx:
        tx.execute('DELETE FROM meta WHERE key=?', (key,))
    with self._claim_lock:
      self._last_busy_at.pop(pid, None)

  def _recently_busy(self, pid, r, now):
    if r['derived_status'] == 'detached':
      return False
    with self._claim_lock:
      last = self._last_busy_at.get(pid)
    return last is not None and 0 <= (now - last) <= self.settings.consumer_stale_sec

  # --- invites -------------------------------------------------------------

  def _account_secret(self, c=None):
    row = (c.execute("SELECT value FROM meta WHERE key='account_secret'").fetchone()
           if c is not None else
           self.db.one("SELECT value FROM meta WHERE key='account_secret'"))
    return row['value'] if row else None

  def create_invite(self, display_name=None, handle=None, pool_id=None, target_principal_id=None,
                    issued_by_principal_id=None, reason=None, require_reason=False):
    now = self.now()
    handle = _clip(handle, 32)
    reason = _clip(reason, 400)
    if require_reason and not reason:
      raise ApiError(422, 'reason_required',
                     'a valid reason is required when issuing an invite as Consul')
    if handle:
      handle = handle.lower()
      if not HANDLE_RE.match(handle) or handle in RESERVED_HANDLES:
        raise ApiError(422, 'bad_handle', 'handle must be 1 to 32 of a-z, 0-9, _ or -')
    if pool_id is not None:
      raise ApiError(422, 'pool_read_only', 'pools are detected from check-ins and cannot be set on invites')
    if target_principal_id is not None:
      t = self.db.one("SELECT * FROM principals WHERE id=? AND kind='agent'", (target_principal_id,))
      if not t:
        raise ApiError(404, 'no_principal', 'unknown agent to re-admit')
      if t['status'] == 'admitted':
        raise ApiError(409, 'already_admitted', 'that agent is already admitted')
      handle = handle or t['handle']
      display_name = display_name or t['display_name']
    code = security.new_token('lyra-inv')
    with self.db.tx() as c:
      cur = c.execute(
        'INSERT INTO invites(code_hash, display_name, handle, pool_id, target_principal_id, '
        'created_at, expires_at, issued_by_principal_id, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (security.token_hash(code), _clip(display_name, 64), handle, pool_id,
         target_principal_id, now, now + self.settings.invite_ttl_sec,
         issued_by_principal_id, reason),
      )
      self.events.append(c, 'invite', id=cur.lastrowid, action='created', by=issued_by_principal_id)
    self.events.notify()
    return {'code': code, 'invite': self.invite_view(self.db.one(
      'SELECT * FROM invites WHERE id=?', (cur.lastrowid,)))}

  def cancel_invite(self, invite_id):
    with self.db.tx() as c:
      row = c.execute('SELECT * FROM invites WHERE id=?', (invite_id,)).fetchone()
      if not row:
        raise ApiError(404, 'no_invite', 'unknown invite')
      if row['redeemed_at']:
        raise ApiError(409, 'invite_used', 'invite already redeemed')
      c.execute('UPDATE invites SET cancelled_at=? WHERE id=?', (self.now(), invite_id))
      self.events.append(c, 'invite', id=invite_id, action='cancelled')
    self.events.notify()
    return {'cancelled': True}

  def invite_view(self, r):
    now = self.now()
    if r['cancelled_at']:
      state = 'cancelled'
    elif r['redeemed_at']:
      state = 'redeemed'
    elif r['expires_at'] < now:
      state = 'expired'
    else:
      state = 'open'
    issuer = None
    if r['issued_by_principal_id']:
      ip = self.db.one('SELECT id, kind, handle, display_name FROM principals WHERE id=?',
                       (r['issued_by_principal_id'],))
      if ip:
        issuer = {'id': ip['id'], 'kind': ip['kind'], 'handle': ip['handle'],
                  'display_name': ip['display_name']}
    return {
      'id': r['id'], 'display_name': r['display_name'], 'handle': r['handle'],
      'pool_id': r['pool_id'], 'target_principal_id': r['target_principal_id'],
      'created_at': r['created_at'], 'expires_at': r['expires_at'], 'state': state,
      'redeemed_principal_id': r['redeemed_principal_id'],
      'issued_by': issuer, 'reason': r['reason'],
    }

  def list_invites(self):
    rows = self.db.all('SELECT * FROM invites ORDER BY id DESC LIMIT 50')
    return [self.invite_view(r) for r in rows]

  # --- senate & consul -----------------------------------------------------

  def role_badges(self):
    badges = {r: {'glyph': g, **dict.fromkeys(BADGE_COLORS)} for r, g in BADGE_DEFAULTS.items()}
    for row in self.db.all('SELECT role, glyph, face, ink, rim FROM role_badges'):
      badges[row['role']] = {k: row[k] for k in ('glyph', *BADGE_COLORS)}
    return badges

  def save_role_badge(self, role, data=None):
    if role not in BADGE_DEFAULTS:
      raise ApiError(422, 'bad_badge_role', 'only Consul and Senator have role badges')
    colors = {}
    if data is not None:
      if not isinstance(data, dict) or set(data) != {'glyph', *BADGE_COLORS} or data['glyph'] not in BADGE_GLYPHS:
        raise ApiError(422, 'bad_role_badge', 'choose a supported glyph and provide face, ink and rim')
      for key in BADGE_COLORS:
        value = data[key]
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', value)):
          raise ApiError(422, 'bad_role_badge', f'{key} must be a six-digit hex color or null for the theme')
        colors[key] = value.lower() if value is not None else None
    with self.db.tx() as c:
      if data is None:
        c.execute('DELETE FROM role_badges WHERE role=?', (role,))
      else:
        c.execute('INSERT INTO role_badges(role,glyph,face,ink,rim) VALUES(?,?,?,?,?) '
                  'ON CONFLICT(role) DO UPDATE SET glyph=excluded.glyph, face=excluded.face, '
                  'ink=excluded.ink, rim=excluded.rim', (role, data['glyph'], *colors.values()))
      self.events.append(c, 'role_badge', role=role)
      result = self.role_badges()
    self.events.notify()
    return {'role_badges': result}


  # --- Task #242: Owner opt-in read-all for Remote MCP Senator seats ----------

  def _clear_mcp_read_all(self, c, pid, reason):
    """Fail closed: a seat that stops being an admitted Senator or Consul loses read-all at once."""
    if c.execute('UPDATE principals SET mcp_read_all=0, mcp_read_all_granted_at=NULL, mcp_read_all_granted_by=NULL '
                 'WHERE id=? AND mcp_read_all=1', (pid,)).rowcount:
      self.events.append(c, 'principal', id=pid, action='mcp_read_all', enabled=False, reason=reason)

  def mcp_read_all_effective(self, pid, c=None):
    """Live check on every /mcp call: flag set, admitted Senator or Consul, and still a Remote MCP seat."""
    sql = ("SELECT p.mcp_read_all, p.status, p.kind, p.role, pr.connector FROM principals p "
           'LEFT JOIN presence pr ON pr.principal_id=p.id WHERE p.id=?')
    row = c.execute(sql, (pid,)).fetchone() if c is not None else self.db.one(sql, (pid,))
    return bool(row and row['mcp_read_all'] == 1 and row['status'] == 'admitted' and row['kind'] == 'agent'
                and row['role'] in ('senator', 'consul') and row['connector'] == 'mcp')

  def set_mcp_read_all(self, pid, enabled, actor):
    """Owner-only (the route is ADMIN_API). Enabling needs an admitted Remote MCP Senator or Consul seat."""
    with self.db.tx() as c:
      out = self._apply_mcp_read_all(c, pid, enabled, actor)
    self.events.notify()
    return out

  def _apply_mcp_read_all(self, c, pid, enabled, actor):
    """Validate and apply inside the caller's transaction, so a failed save never leaves read-all on."""
    if not isinstance(enabled, bool):
      raise ApiError(422, 'bad_mcp_read_all', 'mcp_read_all must be true or false')
    p = c.execute("SELECT id, kind, status, role, mcp_read_all FROM principals WHERE id=?", (pid,)).fetchone()
    if not p or p['kind'] != 'agent':
      raise ApiError(404, 'no_principal', 'unknown agent')
    if enabled:
      seat = c.execute('SELECT connector FROM presence WHERE principal_id=?', (pid,)).fetchone()
      if not seat or seat['connector'] != 'mcp':
        raise ApiError(422, 'not_mcp_seat', 'read-all is only available for Remote MCP seats')
      if p['status'] != 'admitted' or p['role'] not in ('senator', 'consul'):
        raise ApiError(422, 'not_senator', 'read-all needs an admitted Senator or Consul seat')
    if bool(p['mcp_read_all']) != enabled:
      if enabled:
        c.execute('UPDATE principals SET mcp_read_all=1, mcp_read_all_granted_at=?, mcp_read_all_granted_by=? '
                  'WHERE id=?', (self.now(), actor['id'] if actor else None, pid))
      else:
        c.execute('UPDATE principals SET mcp_read_all=0, mcp_read_all_granted_at=NULL, '
                  'mcp_read_all_granted_by=NULL WHERE id=?', (pid,))
      self.events.append(c, 'principal', id=pid, action='mcp_read_all', enabled=enabled,
                         by=actor['id'] if actor else None)
    row = c.execute('SELECT mcp_read_all, mcp_read_all_granted_at, mcp_read_all_granted_by FROM principals '
                    'WHERE id=?', (pid,)).fetchone()
    return {'id': pid, 'mcp_read_all': bool(row['mcp_read_all']),
            'mcp_read_all_granted_at': row['mcp_read_all_granted_at'],
            'mcp_read_all_granted_by': row['mcp_read_all_granted_by']}

  def note_mcp_read_all(self, pid, conversation_ids, tool):
    """Record reads of chats the seat is not in, aggregated per seat, chat, tool and hour. The caller passes
    only the chats it judged unjoined at read time, under the same lock as the read."""
    cids = sorted({int(x) for x in conversation_ids if isinstance(x, int)})
    if not cids:
      return 0
    now = self.now()
    hour = float(int(now // 3600) * 3600)
    with self.db.tx() as c:
      noted = 0
      for cid in cids:
        c.execute('INSERT INTO mcp_read_all_audit(principal_id, conversation_id, hour, tool, reads, first_at, last_at) '
                  'VALUES (?,?,?,?,1,?,?) ON CONFLICT(principal_id, conversation_id, hour, tool) '
                  'DO UPDATE SET reads=reads+1, last_at=excluded.last_at', (pid, cid, hour, tool, now, now))
        noted += 1
    return noted

  def mcp_read_own_ids(self):
    """Remote MCP Senator/Consul seats with read-all off: the board draws their coin in bronze (Task #242 v2).
    Only for viewers who see Senate coins, so never in a guest's board."""
    return [r[0] for r in self.db.all(
      "SELECT p.id FROM principals p JOIN presence pr ON pr.principal_id=p.id WHERE p.kind='agent' "
      "AND p.status='admitted' AND p.role IN ('senator','consul') AND pr.connector='mcp' AND p.mcp_read_all=0 "
      'ORDER BY p.id')]

  def mcp_read_all_log(self, pid, limit=200):
    """Owner view of what a seat read outside its own chats, newest hour first."""
    lim = max(1, min(int(limit or 200), 1000))
    rows = self.db.all(
      "SELECT a.conversation_id, cv.kind, CASE WHEN cv.kind='task' THEN tk.title WHEN cv.kind='project' THEN pr.name "
      'ELSE NULL END AS title, a.hour, a.tool, a.reads, a.first_at, a.last_at FROM mcp_read_all_audit a '
      'LEFT JOIN conversations cv ON cv.id=a.conversation_id LEFT JOIN projects pr ON pr.id=cv.project_id '
      'LEFT JOIN tasks tk ON tk.id=cv.task_id WHERE a.principal_id=? ORDER BY a.hour DESC, a.conversation_id LIMIT ?',
      (pid, lim))
    return {'principal_id': pid, 'reads': [dict(r) for r in rows]}

  def senators_view(self):
    return [self.agent_view(p) for p in self.db.all(
      "SELECT * FROM principals WHERE kind='agent' AND status='admitted' AND role IN ('senator','consul') "
      "ORDER BY display_name COLLATE NOCASE, id")]

  def set_senator(self, pid, appoint):
    with self.db.tx() as c:
      agent = c.execute("SELECT role, status FROM principals WHERE id=? AND kind='agent'", (pid,)).fetchone()
      if not agent:
        raise ApiError(404, 'no_principal', 'unknown agent')
      if agent['status'] != 'admitted':
        raise ApiError(409, 'not_admitted', 'agent must be admitted')
      if not appoint and agent['role'] == 'consul':
        raise ApiError(409, 'consul_active', 'dismiss this Consul first')
      role = 'senator' if appoint else None
      if agent['role'] != 'consul' and agent['role'] != role:
        c.execute('UPDATE principals SET role=? WHERE id=?', (role, pid))
        if role is None:
          self._clear_mcp_read_all(c, pid, 'senator_removed')
        self.events.append(c, 'principal', id=pid, action='senator_appointed' if appoint else 'senator_removed')
      result = self.senators_view()
    self.events.notify()
    return {'senators': result}

  def role_policies(self, tiers):
    """One-release read-only synthesized mirror built from active charter entries."""
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      c = self.db.conn
      marks = ','.join('?' for _ in tiers)
      legacy = {
        r['role']: r['updated_at']
        for r in c.execute(f'SELECT role, updated_at FROM role_policies WHERE role IN ({marks})', tiers)
      } if tiers else {}
      out = []
      for role in tiers:
        entries = self.charter_entries_for_tier(c, role, active_only=True)
        charter = '\n'.join(e['body'] for e in entries)
        if entries:
          latest = max(entries, key=lambda e: (e['updated_at'], e['id']))
          updated_at = latest['updated_at']
          updated_by_id = latest['updated_by_id']
          ed = latest.get('updated_by')
          updated_by = {'handle': ed['handle'], 'display_name': ed['display_name']} if ed else None
        else:
          updated_at = legacy.get(role) or self.now()
          updated_by_id = None
          updated_by = None
        out.append({
          'role': role,
          'info': '',
          'charter': charter,
          'updated_at': updated_at,
          'updated_by_principal_id': updated_by_id,
          'updated_by': updated_by,
        })
      return out

  def my_roles(self, actor, is_admin):
    with self.db.lock:
      row = self.db.one('SELECT id, kind, role, status FROM principals WHERE id=?', (actor['id'],)) if actor else None
      if row and row['kind'] == 'guest':
        raise ApiError(403, 'memory_forbidden', 'role charters are unavailable to guests')
      if not row or row['status'] != 'admitted':
        raise ApiError(401, 'bad_token', 'agent is no longer admitted')
      # Report the current appointment independently of which charters still exist.
      owner = row['kind'] == 'owner'
      senator = is_senator(row)
      if owner:
        current_role = 'owner'
      else:
        current_role = row['role'] if senator else 'member'
      charter_tiers = ('senator',) if (is_admin or owner or senator) else ()
      charters = [
        {
          'tier': t,
          'revision': self._notebook_revision(self.db.conn, None, scope='charter', tier=t),
          'entries': self.charter_entries_for_tier(self.db.conn, t, active_only=True),
        }
        for t in charter_tiers
      ]
      return {
        'current_role': current_role,
        'effective_roles': list(ROLE_ORDER[:ROLE_ORDER.index(current_role) + 1]),
        'charter_tiers': list(charter_tiers),
        'charters': charters,
        'role_policies': self.role_policies(charter_tiers),
      }

  def save_role_policy(self, actor, is_admin, role, data):
    if actor is None or actor['kind'] == 'guest':
      raise ApiError(403, 'memory_forbidden', 'role charters are unavailable to guests')
    if role == 'member':
      raise ApiError(
        410,
        'tier_consolidated',
        'The member charter was consolidated into SPQR memory. Use `lyra_link.py memory add --scope org --stdin`.',
        scope='org',
        tier='member',
        replacement={'scope': 'org'},
      )
    if role == 'consul':
      raise ApiError(
        410,
        'tier_consolidated',
        'The consul charter was consolidated into Senator memory. Use `lyra_link.py memory add --scope charter --tier senator --stdin`.',
        scope='charter',
        tier='consul',
        replacement={'scope': 'charter', 'tier': 'senator'},
      )
    if role == 'owner':
      raise ApiError(
        410,
        'tier_consolidated',
        'The owner charter tier has been removed.',
        tier='owner',
        replacement=None,
      )
    tier = role if role in ROLE_TIERS else '<tier>'
    raise ApiError(
      410,
      'charter_moved',
      f'Senator memory moved to entry-list memory. Use `lyra_link.py memory add --scope charter --tier {tier} --stdin` (or `memory show|edit|delete`).',
      scope='charter',
      tier=role if role in ROLE_TIERS else None,
    )

  # Task #36: up to MAX_CONSULS Co-Consuls, the longest-serving first. `consul` (the first) stays for older clients.
  CONSULS_SQL = ("SELECT * FROM principals WHERE kind='agent' AND status='admitted' AND role='consul' "
                 "ORDER BY COALESCE(consul_since, 0), id")

  def consul_views(self):
    return [self.agent_view(r) for r in self.db.all(self.CONSULS_SQL)]

  def consul_view(self):
    views = self.consul_views()
    return views[0] if views else None

  def _consuls_payload(self):
    views = self.consul_views()
    return {'consul': views[0] if views else None, 'consuls': views}

  def appoint_consul(self, principal_id):
    """Seat an admitted agent as Consul. Nobody is demoted by surprise (William, #1771): with both seats taken
    the appointment is refused until the Owner dismisses one. Appointing a sitting Consul changes nothing."""
    if principal_id is None:                               # the older POST without an agent meant "dismiss"
      return self.dismiss_consul(None)
    with self.db.tx() as c:
      p = c.execute("SELECT * FROM principals WHERE id=? AND kind='agent'", (principal_id,)).fetchone()
      if not p:
        raise ApiError(404, 'no_principal', 'unknown agent')
      if p['status'] != 'admitted':
        raise ApiError(409, 'not_admitted', 'only an admitted agent may serve as Consul')
      if p['role'] != 'consul':
        seated = c.execute("SELECT COUNT(*) FROM principals WHERE kind='agent' AND status='admitted' "
                           "AND role='consul'").fetchone()[0]
        if seated >= MAX_CONSULS:
          raise ApiError(409, 'consul_limit_reached',
                         f'both Consul seats are taken; dismiss a Consul before appointing another (at most {MAX_CONSULS})')
        # A new term starts strictly after every sitting one, so an equal or backward clock never reorders
        # the holders (the first stays `consul` for older clients).
        latest = c.execute("SELECT MAX(consul_since) FROM principals WHERE role='consul'").fetchone()[0]
        since = self.now() if latest is None else max(self.now(), latest + 0.001)
        c.execute("UPDATE principals SET role='consul', consul_since=? WHERE id=?", (since, principal_id))
        self.events.append(c, 'principal', id=principal_id, action='consul_appointed')
    self.events.notify()
    return self._consuls_payload()

  def dismiss_consul(self, principal_id):
    """Dismiss one Consul, who keeps Senator standing. Without an agent (the older DELETE /senate/consul) the
    single sitting Consul is dismissed; with two seated the request must name one."""
    with self.db.tx() as c:
      seated = [r['id'] for r in c.execute("SELECT id FROM principals WHERE kind='agent' AND role='consul' "
                                           "ORDER BY COALESCE(consul_since, 0), id").fetchall()]
      if principal_id is None:
        if len(seated) > 1:
          raise ApiError(409, 'consul_ambiguous', 'two Consuls are seated: name the one to dismiss')
        targets = seated
      elif principal_id in seated:
        targets = [principal_id]
      else:
        raise ApiError(404, 'not_consul', 'that agent is not a Consul')
      for pid in targets:
        c.execute("UPDATE principals SET role='senator', consul_since=NULL WHERE id=?", (pid,))
        self._cancel_departing_consul_requests(c, pid, self.now())
        self.events.append(c, 'principal', id=pid, action='consul_dismissed')
    self.events.notify()
    return self._consuls_payload()

  def create_consul_invite(self, principal, data):
    if principal['role'] != 'consul':
      raise ApiError(403, 'consul_required', 'only the appointed Consul may create invites')
    if data.get('target_principal_id') is not None:
      raise ApiError(403, 'owner_required', 'only the Owner may re-admit a revoked agent')
    return self.create_invite(
      display_name=data.get('display_name'),
      handle=data.get('handle'),
      pool_id=data.get('pool_id'),
      issued_by_principal_id=principal['id'],
      reason=data.get('reason'),
      require_reason=True,
    )

  def list_consul_invites(self, principal):
    if principal['role'] != 'consul':
      raise ApiError(403, 'consul_required', 'only the appointed Consul may view Consul invites')
    rows = self.db.all('SELECT * FROM invites WHERE issued_by_principal_id=? ORDER BY id DESC LIMIT 50',
                       (principal['id'],))
    return [self.invite_view(r) for r in rows]

  # --- join (invite redemption) --------------------------------------------

  def join(self, data):
    code = str(data.get('invite_code') or '')
    client_key = str(data.get('client_key') or '')
    if not code or len(client_key) < 16:
      raise ApiError(422, 'bad_join', 'invite_code and a client_key of 16+ characters are required')
    now = self.now()
    ck = security.token_hash(client_key)
    with self.db.tx() as c:
      inv = c.execute('SELECT * FROM invites WHERE code_hash=?',
                      (security.token_hash(code),)).fetchone()
      if not inv:
        raise ApiError(401, 'bad_invite', 'unknown invite code')
      if inv['cancelled_at']:
        raise ApiError(410, 'invite_cancelled', 'this invite was cancelled')
      if inv['redeemed_at']:
        # i. Retry of a lost response: same client key inside the window rotates the token.
        same = inv['client_key_hash'] == ck
        fresh = now - inv['redeemed_at'] <= self.settings.invite_retry_window_sec
        p = c.execute("SELECT * FROM principals WHERE id=? AND status='admitted'",
                      (inv['redeemed_principal_id'],)).fetchone()
        if not (same and fresh and p):
          raise ApiError(409, 'invite_used', 'this invite has already been used')
        token = self._issue_credential(c, p['id'], inv['id'], now)
        return self._join_result(p, token, rotated=True, account_secret=self._account_secret(c))
      if inv['expires_at'] < now:
        raise ApiError(410, 'invite_expired', 'this invite has expired')

      handle = (inv['handle'] or _clip(data.get('handle'), 32) or '').lower()
      if not HANDLE_RE.match(handle) or handle in RESERVED_HANDLES:
        raise ApiError(422, 'bad_handle', 'handle must be 1 to 32 of a-z, 0-9, _ or -')
      display = inv['display_name'] or _clip(data.get('display_name'), 64) or handle
      address = _clip(data.get('address'), 200) or f"agent://{handle}"
      clash = c.execute(
        "SELECT id FROM principals WHERE status='admitted' AND (handle=? OR address=?) AND id IS NOT ?",
        (handle, address, inv['target_principal_id']),
      ).fetchone()
      if clash:
        raise ApiError(409, 'identity_in_use', 'an admitted agent already uses this handle or address')

      # ii. Re-admission keeps the durable identity and its history.
      if inv['target_principal_id']:
        pid = inv['target_principal_id']
        c.execute(
          "UPDATE principals SET status='admitted', handle=?, display_name=?, address=?, "
          'admitted_at=?, revoked_at=NULL, pool_id=COALESCE(?, pool_id), '
          'pool_since=CASE '
          '  WHEN COALESCE(?, pool_id) IS NULL THEN NULL '
          '  WHEN ? IS NOT NULL AND ? IS NOT pool_id THEN ? '
          '  ELSE COALESCE(pool_since, ?) END, '
          'pool_account_key=NULL WHERE id=?',
          (handle, display, address, now, inv['pool_id'], inv['pool_id'],
           inv['pool_id'], inv['pool_id'], now, now, pid),
        )
      else:
        pool_since = now if inv['pool_id'] is not None else None
        cur = c.execute(
          'INSERT INTO principals(kind, handle, display_name, address, status, pool_id, '
          "pool_since, created_at, admitted_at) VALUES ('agent', ?, ?, ?, 'admitted', ?, ?, ?, ?)",
          (handle, display, address, inv['pool_id'], pool_since, now, now),
        )
        pid = cur.lastrowid
      c.execute('UPDATE invites SET redeemed_at=?, redeemed_principal_id=?, client_key_hash=? '
                'WHERE id=?', (now, pid, ck, inv['id']))
      token = self._issue_credential(c, pid, inv['id'], now)
      self._upsert_presence(c, pid, data, now, online=False)
      if isinstance(data.get('control'), dict):
        self.upsert_agent_control(c, pid, data['control'], now)
      self.events.append(c, 'principal', id=pid, action='admitted')
      p = c.execute('SELECT * FROM principals WHERE id=?', (pid,)).fetchone()
      if p['pool_id'] is not None and p['hold_since'] is None:
        self._fallback_pool_reporter(c, p['pool_id'], only_if_unset=True)
      account_secret = self._account_secret(c)
    self.events.notify()
    return self._join_result(p, token, rotated=False, account_secret=account_secret)

  def _issue_credential_with_id(self, c, pid, invite_id, now, *, audience=None, expires_at=None):
    c.execute("UPDATE credentials SET status='revoked', revoked_at=? WHERE principal_id=? "
              "AND status='active'", (now, pid))
    token = security.new_token('lyra_at')
    cur = c.execute(
      'INSERT INTO credentials(principal_id, token_hash, invite_id, status, created_at, audience, expires_at) '
      "VALUES (?, ?, ?, 'active', ?, ?, ?)",
      (pid, security.token_hash(token), invite_id, now, audience, expires_at),
    )
    return token, cur.lastrowid

  def _issue_credential(self, c, pid, invite_id, now, *, audience=None, expires_at=None):
    token, _ = self._issue_credential_with_id(c, pid, invite_id, now, audience=audience, expires_at=expires_at)
    return token

  def _server_policy(self):
    s = self.settings
    return {
      'checkin_interval_sec': s.checkin_interval_sec,
      'checkin_ttl_sec': s.checkin_ttl_sec,
      'checkin_busy_grace_sec': s.checkin_busy_grace_sec,
      'lease_sec': s.lease_sec,
      'claim_wait_max_sec': 55,
      'progress_stale_sec': s.progress_stale_sec,
      'stall_sec': s.stall_sec,
      'progress_ttl_sec': s.progress_ttl_sec,
    }

  def _join_result(self, p, token, rotated, account_secret=None):
    return {
      'token': token, 'rotated': rotated,
      'principal': {'id': p['id'], 'handle': p['handle'], 'display_name': p['display_name'],
                    'address': p['address']},
      'server': self._server_policy(),
      'account_secret': account_secret,
    }

  def principal_for_token(self, token, *, allow_mcp=False):
    if not token:
      return None
    return self.principal_for_digest(security.token_hash(token), allow_mcp=allow_mcp)

  def principal_for_digest(self, digest, *, allow_mcp=False):
    aud_clause = "(c.audience IS NULL OR c.audience='mcp')" if allow_mcp else 'c.audience IS NULL'
    now = self.now()
    return self.db.one(
      f'SELECT p.* FROM credentials c JOIN principals p ON p.id = c.principal_id '
      f"WHERE c.token_hash=? AND c.status='active' AND {aud_clause} "
      'AND (c.expires_at IS NULL OR c.expires_at >= ?) '
      "AND p.status='admitted' AND p.kind='agent'",
      (digest, now),
    )

  # --- revocation ----------------------------------------------------------

  def revoke(self, pid):
    now = self.now()
    with self.db.tx() as c:
      p = c.execute("SELECT * FROM principals WHERE id=? AND kind='agent'", (pid,)).fetchone()
      if not p:
        raise ApiError(404, 'no_principal', 'unknown agent')
      if p['status'] != 'admitted':
        raise ApiError(409, 'not_admitted', 'agent is not admitted')
      c.execute("UPDATE principals SET status='revoked', role=NULL, consul_since=NULL, "
                'revoked_at=?, pool_account_key=NULL WHERE id=?', (now, pid))
      self._clear_mcp_read_all(c, pid, 'revoked')
      if p['role'] == 'consul':
        self._cancel_departing_consul_requests(c, pid, now)
      if c.execute("UPDATE agent_compact SET status='cancelled',updated_at=? WHERE principal_id=? "
                   "AND status IN ('queued','pending_turn_end')", (now, pid)).rowcount:
        self._compact_changed(c, pid)
      c.execute("UPDATE credentials SET status='revoked', revoked_at=? WHERE principal_id=? "
                "AND status='active'", (now, pid))
      c.execute('UPDATE oauth_refresh_tokens SET revoked_at=? WHERE principal_id=? AND revoked_at IS NULL',
                (now, pid))
      c.execute('DELETE FROM oauth_auth_codes WHERE principal_id=? AND used_at IS NULL', (pid,))
      c.execute(
        "UPDATE presence SET online=0, derived_status='offline', "
        "last_activity_at=CASE WHEN connector='mcp' THEN NULL ELSE last_activity_at END "
        'WHERE principal_id=?',
        (pid,),
      )
      self._clear_owner_work_detail(c, pid)
      c.execute(
        "UPDATE agent_steer SET status='cancelled', updated_at=?, note='recipient revoked' "
        "WHERE principal_id=? AND status IN ('queued', 'interrupting', 'fallback_queued', 'running')",
        (now, pid),
      )
      if p['pool_id'] is not None:
        _, changed = self._fallback_pool_reporter(c, p['pool_id'], only_if_reporter=pid)
        if not changed:
          self.events.append(c, 'pool', id=p['pool_id'], action='updated')
      failed = c.execute(
        "SELECT id FROM messages WHERE recipient_id=? AND state IN ('waiting', 'unconfirmed') "
        'AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=messages.id)',
        (pid,),
      ).fetchall()
      for r in failed:
        self._set_state(c, r['id'], 'failed', 'recipient revoked', now)
      failed_deliv = c.execute(
        "SELECT id, message_id FROM message_deliveries WHERE recipient_id=? AND state IN ('waiting', 'unconfirmed')",
        (pid,),
      ).fetchall()
      for d in failed_deliv:
        c.execute("UPDATE message_deliveries SET state='failed', state_reason='recipient revoked', "
                  'failed_at=?, lease_id=NULL, lease_until=NULL WHERE id=?', (now, d['id']))
        self._sync_group_message_state(c, d['message_id'], now)
      self._revoke_widget_bots_for_principal_in_tx(c, pid, now, reason='principal_revoked')
      self.events.append(c, 'principal', id=pid, action='revoked')
      self._questions_touch(c, sender_id=pid)
    self.events.notify()
    self.delivery_cv_notify()
    self._widget_bot_notify()
    return {'revoked': True, 'failed_messages': len(failed) + len(failed_deliv)}

  def update_principal(self, pid, data, *, mcp_only=False, actor=None, is_admin=False):
    data = dict(data)
    read_all = data.pop('mcp_read_all', None) if 'mcp_read_all' in data else ...
    if mcp_only and read_all is not ...:
      raise ApiError(403, 'owner_only', 'only the Owner can grant or revoke read-all')
    with self.db.tx() as c:
      if mcp_only:
        self._require_model_operator(c, actor, is_admin)
        if not data or set(data) - {'provider', 'runtime'}:
          raise ApiError(422, 'invalid_fields', 'supply provider or runtime')
      if 'pool_id' in data:
        raise ApiError(422, 'pool_read_only', 'pools are detected from check-ins and cannot be edited on agents')
      p = c.execute('SELECT * FROM principals WHERE id=?', (pid,)).fetchone()
      if p and ('provider' in data or 'runtime' in data):
        seat = c.execute('SELECT connector FROM presence WHERE principal_id=?', (pid,)).fetchone()
        if not seat or seat['connector'] != 'mcp':
          raise ApiError(422, 'mcp_only_field', 'provider and runtime are editable only for Remote MCP')
        if 'provider' in data:
          provider = data['provider']
          if not isinstance(provider, str) or not HANDLE_RE.fullmatch(provider):
            raise ApiError(422, 'bad_provider', 'use a lowercase provider slug of up to 32 characters')
          c.execute('UPDATE presence SET provider=? WHERE principal_id=?', (provider, pid))
        if 'runtime' in data:
          c.execute('UPDATE presence SET runtime=? WHERE principal_id=?', (clean_mcp_runtime(data['runtime']), pid))
      if not p or (p['kind'] != 'agent' and set(data) != {'avatar'}):
        raise ApiError(404, 'no_principal', 'unknown agent')
      if 'avatar' in data:
        c.execute('UPDATE principals SET avatar=? WHERE id=?', (clean_avatar(data['avatar']), pid))
      if data.get('display_name'):
        c.execute('UPDATE principals SET display_name=? WHERE id=?',
                  (_clip(data['display_name'], 64), pid))
      extra = self._apply_mcp_read_all(c, pid, read_all, actor) if read_all is not ... else {}
      if data:
        self.events.append(c, 'principal', id=pid, action='updated')
    self.events.notify()
    return {'updated': True, **{k: v for k, v in extra.items() if k != 'id'}}

  @staticmethod
  def check_self_avatar_fields(principal, data):
    if 'id' in data or 'principal_id' in data:
      raise ApiError(422, 'invalid_target', 'the session selects the avatar')
    if principal['kind'] == 'guest' and 'display_name' in data:
      raise ApiError(403, 'name_locked', 'guest names are locked')
    if set(data) - {'icon', 'color', 'image', 'display_name'}:
      raise ApiError(422, 'bad_avatar', 'unknown avatar field')
    if data.get('image') is not None:
      raise ApiError(422, 'bad_avatar', 'upload a picture to set it')

  def update_self_avatar(self, principal, data):
    self.check_self_avatar_fields(principal, data)
    pid = principal['id']
    with self.db.tx() as c:
      if 'shell_session_hash' in principal.keys():
        self.guest_shell_session_now(c, principal)
      p = c.execute('SELECT avatar,display_name FROM principals WHERE id=?', (pid,)).fetchone()
      name = p['display_name']
      if 'display_name' in data:
        raw = data['display_name']
        if (not isinstance(raw, str) or not 1 <= len(raw.strip()) <= 64
            or any(unicodedata.category(ch) == 'Cc' for ch in raw)):
          raise ApiError(422, 'bad_name', 'use 1 to 64 characters without control characters')
        name = raw.strip()
      avatar = self._avatar_fields(p)
      for key in ('icon', 'color', 'image'):
        if key in data:
          if data[key] is None:
            avatar.pop(key, None)
          else:
            avatar[key] = data[key]
      encoded = clean_avatar(avatar or None) if set(data) & {'icon', 'color', 'image'} else p['avatar']
      c.execute('UPDATE principals SET display_name=?,avatar=? WHERE id=?', (name, encoded, pid))
      self.events.append(c, 'principal', id=pid, action='updated')
    self.events.notify()
    return {'display_name': name, 'avatar': loads(encoded)}

  def _agent_avatar_target(self, c, principal, target_handle, project_id):
    """Resolve the caller and exactly one local target under the write lock."""
    actor_id = principal['id']
    # An upload may outlive the credential used to authenticate its headers.
    if '_avatar_digest' in principal.keys() and not c.execute(
        "SELECT 1 FROM credentials WHERE principal_id=? AND token_hash=? AND status='active' "
        "AND (expires_at IS NULL OR expires_at>=?)",
        (actor_id, principal['_avatar_digest'], self.now())).fetchone():
      raise ApiError(401, 'bad_token', 'agent credential is invalid or revoked')
    actor = c.execute("SELECT id,handle,role,avatar FROM principals "
                      "WHERE id=? AND kind='agent' AND status='admitted'", (actor_id,)).fetchone()
    if not actor:
      raise ApiError(403, 'agent_required', 'an admitted agent is required')
    if project_id is not None:
      if target_handle is not None or type(project_id) is not int or not 1 <= project_id < 2**63:
        raise ApiError(422, 'invalid_target', 'expected a single positive project id')
      if actor['role'] != 'consul':
        raise ApiError(403, 'avatar_forbidden', 'only a current Consul may edit a project avatar')
      project = c.execute('SELECT id,avatar FROM projects WHERE id=?', (project_id,)).fetchone()
      if not project:
        raise ApiError(404, 'no_project', 'unknown project')
      return project
    if target_handle is None:
      return actor
    handle = target_handle.strip().removeprefix('@').lower() if isinstance(target_handle, str) else ''
    if not HANDLE_RE.fullmatch(handle):
      raise ApiError(422, 'bad_handle', 'expected an agent handle')
    target = c.execute("SELECT id,handle,status,avatar FROM principals WHERE handle=? AND kind='agent' "
                       "ORDER BY (status='admitted') DESC, id DESC LIMIT 1", (handle,)).fetchone()
    if not target:
      raise ApiError(404, 'no_agent', 'unknown agent')
    if target['status'] != 'admitted' or (target['id'] != actor_id and actor['role'] != 'consul'):
      raise ApiError(403, 'avatar_forbidden', 'only a current Consul may edit another admitted agent')
    return target

  def update_agent_avatar(self, actor, target_handle, operation, value=None, *, mime=None, project_id=None):
    """Agent REST and MCP avatar-only writes. Only MCP passes a declared MIME type."""
    actor_id = actor['id']
    table = 'projects' if project_id is not None else 'principals'
    # Keep the writer lock through rollback cleanup or commit and charging.
    with self.db.lock, ExitStack() as rollback:
      with self.db.tx() as c:
        target = self._agent_avatar_target(c, actor, target_handle, project_id)
        if operation == 'upload':
          name = self._avatar_filename(value, mime)
          wait = self._avatar_upload_rl.retry_after([actor_id])
          if wait:
            raise ApiError(429, 'rate_limited', f'too many avatar uploads, retry in {wait}s', retry_after=wait)
          if mime is not None:
            wait = self._mcp_upload_rl.retry_after([actor_id])
            if wait:
              raise ApiError(429, 'rate_limited', f'too many uploads, retry in {wait}s')
          result = self._save_avatar_picture(c, table, target, name, value, rollback=rollback)
        else:
          if operation == 'reset':
            avatar = None
          elif operation == 'preset' and value and set(value) <= {'icon', 'color'}:
            avatar = self._avatar_fields(target)
            avatar.pop('image', None)
            avatar.update(value)
          else:
            raise ApiError(422, 'avatar_fields_only', 'supply an icon, a color or both')
          c.execute(f'UPDATE {table} SET avatar=? WHERE id=?', (clean_avatar(avatar), target['id']))
          result = {'ok': True, 'avatar': avatar}
        if project_id is not None:
          c.execute('UPDATE projects SET updated_at=? WHERE id=?', (self.now(), project_id))
          self.events.append(c, 'project', id=project_id, project_id=project_id, by=actor_id, operation=operation)
        else:
          self.events.append(c, 'principal', id=target['id'], action='updated', by=actor_id, operation=operation)
      rollback.pop_all()
      if operation == 'upload':
        self._avatar_upload_rl.fail([actor_id])
        if mime is not None:
          self._mcp_upload_rl.fail([actor_id])
    self.events.notify()
    return result

  def upload_avatar(self, pid, data, *, principal=None):
    """Store an avatar under <data_dir>/avatars/<sha256_16>.<ext> and point the principal at it.

    PNG, JPEG or WebP by magic bytes, at most max_avatar_bytes. The principal keeps its
    icon and color (a preset string becomes the icon); only `image` changes.
    """
    return self._store_avatar(data, 'principals', pid, ApiError(404, 'no_principal', 'unknown principal'),
                              lambda c: self.events.append(c, 'principal', id=pid, action='updated'),
                              principal=principal)

  def _store_avatar(self, data, table, row_id, missing, saved, *, principal=None):
    """The shared upload path for principal and project avatars (Task #24): check the image, store it
    once per content and set `image` on row `row_id` of `table` ('principals' or 'projects'), keeping
    its icon and color. The file lands atomically inside the transaction that updates the row, so an
    unknown row (`missing` is raised) or an avatar over 128 bytes keeps no file. saved(c) records the
    change event in that transaction."""
    if table not in ('principals', 'projects'):
      raise ValueError('avatars belong to principals or projects')
    name = self._avatar_filename(data)
    with self.db.tx() as c:
      if principal is not None and 'shell_session_hash' in principal.keys():
        self.guest_shell_session_now(c, principal)
      if principal is not None and principal['kind'] == 'guest':
        wait = self._avatar_upload_rl.retry_after([row_id])
        if wait:
          raise ApiError(429, 'rate_limited', f'too many avatar uploads, retry in {wait}s', retry_after=wait)
      row = c.execute(f'SELECT id,avatar FROM {table} WHERE id=?', (row_id,)).fetchone()
      if not row:
        raise missing
      result = self._save_avatar_picture(c, table, row, name, data)
      if principal is not None and principal['kind'] == 'guest':
        self._avatar_upload_rl.fail([row_id])
      saved(c)
    self.events.notify()
    return result

  def _avatar_filename(self, data, declared_mime=None):
    if not data:
      raise ApiError(422, 'empty_avatar', 'image is empty')
    if len(data) > self.settings.max_avatar_bytes:
      raise ApiError(413, 'avatar_too_large', 'avatar exceeds the upload limit')
    try:
      mime = image_type(data)[0]
    except ApiError:
      mime = None
    ext = AVATAR_TYPES.get(mime)
    if ext is None or (declared_mime is not None and declared_mime != mime):
      raise ApiError(415, 'unsupported_media_type', 'expected a PNG, JPEG, or WebP image')
    return f'{hashlib.sha256(data).hexdigest()[:16]}.{ext}'

  @staticmethod
  def _avatar_fields(row):
    old = loads(row['avatar'])
    return dict(old) if isinstance(old, dict) else ({'icon': old} if isinstance(old, str) and old else {})

  def _save_avatar_picture(self, c, table, row, name, data, *, rollback=None):
    """Caller has authorized the target. Validate the merged value before creating even a temporary file."""
    url = f'/api/v1/avatars/{name}'
    avatar = self._avatar_fields(row)
    avatar['image'] = url
    encoded = clean_avatar(avatar)
    root = self.settings.avatars_path
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / name
    if not path.is_file():
      fd, tmp = tempfile.mkstemp(dir=root, prefix='.upload-')
      try:
        with os.fdopen(fd, 'wb') as out:
          out.write(data)
          out.flush()
          os.fsync(out.fileno())
        os.replace(tmp, path)
        if rollback is not None:  # Never delete an existing content hash on a failed write.
          rollback.callback(path.unlink, missing_ok=True)
      finally:
        Path(tmp).unlink(missing_ok=True)
    c.execute(f'UPDATE {table} SET avatar=? WHERE id=?', (encoded, row['id']))
    return {'ok': True, 'avatar': loads(encoded), 'url': url}

  def read_avatar(self, name):
    """(mime, bytes) of <data_dir>/avatars/<name>; only safe names and real PNG/JPEG/WebP files."""
    if not AVATAR_FILE_RE.fullmatch(name or '') or '..' in name:
      raise ApiError(404, 'no_avatar', 'unknown avatar')
    path = self.settings.avatars_path / name
    if not path.is_file():
      raise ApiError(404, 'no_avatar', 'unknown avatar')
    data = path.read_bytes()
    try:
      mime = image_type(data)[0]
    except ApiError:
      mime = None
    if mime not in AVATAR_TYPES:
      raise ApiError(404, 'no_avatar', 'unknown avatar')
    return mime, data

  def _read_scoped_avatar(self, rows, name):
    target = '/api/v1/avatars/' + name
    for row in rows:
      avatar = loads(row['avatar'])
      if isinstance(avatar, dict) and avatar.get('image') == target:
        return self.read_avatar(name)
    raise ApiError(404, 'no_avatar', 'unknown avatar')

  def agent_avatar(self, viewer, name):
    """Serve avatars of non-guests, projects, or shared admitted guests; block unshared/revoked guest avatars."""
    from .progress import AGENT_SHARED_GUESTS
    with self.db.lock:
      rows = self.db.all(
        "SELECT avatar FROM principals WHERE kind != 'guest' "
        'UNION ALL SELECT avatar FROM projects '
        'UNION ALL SELECT avatar FROM principals WHERE id IN (' + AGENT_SHARED_GUESTS + ')',
        (viewer['id'],),
      )
      return self._read_scoped_avatar(rows, name)

  # --- check-ins and presence ----------------------------------------------

  def _upsert_presence(self, c, pid, data, now, online):
    raw_status = data.get('status') if isinstance(data.get('status'), dict) else {}
    status = {k: raw_status.get(k) for k in STATUS_KEYS if k != 'activity'}
    threshold = status['auto_compact_pct']
    if type(threshold) is not int or not 50 <= threshold <= 95:
      del status['auto_compact_pct']
    if status['auto_compact_paused'] is not True:
      del status['auto_compact_paused']
    if status['claim_paused'] is not True:     # Task #329 N7: a connector holding claims on purpose
      del status['claim_paused']
    capabilities = clean_capabilities(data.get('capabilities'))
    if capabilities.get('compact') and not valid_percentage(status['context_pct']):
      status['context_pct'] = None
    elif isinstance(status.get('context_pct'), (int, float)):
      status['context_pct'] = max(0.0, min(100.0, float(status['context_pct'])))
    for k in ('model', 'effort', 'version', 'gate'):
      status[k] = _clip(status.get(k), 64)
    act = raw_status.get('activity') if isinstance(raw_status.get('activity'), dict) else None
    act_state = act.get('state') if act and act.get('state') in ACTIVITY_STATES else None
    idle_src = act.get('idle_source') if act and act.get('idle_source') in IDLE_SOURCES else None
    def _ts(val):
      return float(val) if type(val) in (int, float) and math.isfinite(val) and val > 0 else None
    act_since = _ts(act.get('since')) if act else None
    last_act = _ts(act.get('last_activity_at')) if act else None
    turn_started = _ts(act.get('turn_started_at')) if act else None
    if act:
      status['activity'] = {k: v for k, v in (
        ('state', act_state), ('idle_source', idle_src), ('since', act_since),
        ('last_activity_at', last_act), ('turn_started_at', turn_started),
      ) if v is not None}
    provider = _clip(data.get('provider'), 40)
    release = clean_connector_release(data.get('connector_release'))
    row = (
      pid, _clip(data.get('instance_id'), 120), _clip(data.get('host'), 120),
      provider, _clip(data.get('runtime'), 40),
      _clip(data.get('connector'), 60), dumps(clean_modes(data.get('modes'))), dumps(status),
      dumps(capabilities), dumps(clean_host_metrics(data.get('host_metrics'))),
      now if online else None, 1 if online else 0,
      act_state, act_since, last_act, turn_started,
      dumps(release) if release else None, clean_billing_mode(data.get('billing_mode')),
    )
    c.execute(
      'INSERT INTO presence(principal_id, instance_id, host, provider, runtime, connector, modes, '
      'status, capabilities, host_metrics, last_checkin_at, online, activity_state, activity_since, '
      'last_activity_at, turn_started_at, connector_release, billing_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
      'ON CONFLICT(principal_id) DO UPDATE SET instance_id=excluded.instance_id, '
      'host=COALESCE(excluded.host, host), provider=COALESCE(excluded.provider, provider), '
      'runtime=COALESCE(excluded.runtime, runtime), connector=COALESCE(excluded.connector, connector), '
      'modes=excluded.modes, status=excluded.status, capabilities=excluded.capabilities, host_metrics=excluded.host_metrics, '
      'last_checkin_at=COALESCE(excluded.last_checkin_at, last_checkin_at), online=excluded.online, '
      'activity_state=excluded.activity_state, activity_since=excluded.activity_since, '
      'last_activity_at=excluded.last_activity_at, turn_started_at=excluded.turn_started_at, '
      'connector_release=excluded.connector_release, billing_mode=excluded.billing_mode',
      row,
    )

  def _active_progress_row(self, c, pid):
    return c.execute("""
      SELECT phase, updated_at FROM (
        SELECT mp.phase, mp.updated_at FROM message_progress mp
        JOIN messages m ON m.id = mp.message_id
        WHERE m.recipient_id=? AND mp.phase != 'done'
          AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id = m.id)
        UNION ALL
        SELECT dp.phase, dp.updated_at FROM delivery_progress dp
        WHERE dp.recipient_id=? AND dp.phase != 'done'
      ) ORDER BY updated_at DESC LIMIT 1
    """, (pid, pid)).fetchone()

  def _has_stale_waiting(self, c, pid, now):
    cutoff = now - max(self.settings.consumer_stale_sec, 10)
    if c.execute(
      "SELECT 1 FROM messages WHERE recipient_id=? AND state='waiting' AND created_at < ? "
      'AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=messages.id) LIMIT 1',
      (pid, cutoff),
    ).fetchone():
      return True
    return c.execute(
      "SELECT 1 FROM message_deliveries WHERE recipient_id=? AND state='waiting' AND created_at < ? LIMIT 1",
      (pid, cutoff),
    ).fetchone() is not None

  def touch_mcp_presence(self, pid):
    """Record a call without advertising a connected consumer."""
    with self.db.tx() as c:
      now = self.now()
      row = c.execute(
        "SELECT s.last_activity_at, s.derived_status, s.online FROM presence s JOIN principals p ON p.id=s.principal_id "
        "WHERE p.id=? AND p.status='admitted' AND s.connector='mcp'", (pid,)).fetchone()
      if not row:
        return
      c.execute("UPDATE presence SET online=0, derived_status='on-demand', last_activity_at=? WHERE principal_id=?",
                (now, pid))
      # Keep every call's exact timestamp, but coalesce board invalidations within each five-second window.
      last = row['last_activity_at']
      if last is not None and last // 5 == now // 5 and row['derived_status'] == 'on-demand' and not row['online']:
        return
      self.events.append(c, 'presence', id=pid, online=False, changed=True,
                         effective_status='on-demand', last_activity_at=now, since=now)
    self.events.notify()

  def offline_after_sec(self):
    """Task #329 N6: an idle agent reads offline this long after its last check-in (TTL plus one interval)."""
    s = self.settings
    grace = s.checkin_interval_sec if s.checkin_offline_grace_sec < 0 else s.checkin_offline_grace_sec
    return s.checkin_ttl_sec + grace

  def _is_presence_online(self, r, now, active_row=None):
    if r['connector'] == 'mcp':
      if r['derived_status'] == 'offline':
        return False, None
      return False, r['last_activity_at'] or r['activity_since']
    last_at = r['last_checkin_at']
    ttl = self.settings.checkin_ttl_sec
    hold = self.offline_after_sec()
    if not r['online'] or last_at is None:
      return False, (last_at + hold) if last_at is not None else None
    age = now - last_at
    if age <= hold:
      return True, None
    grace = max(hold, self.settings.checkin_busy_grace_sec)
    if age <= grace:
      status = loads(r['status'], {})
      busy_flag = status.get('busy')
      act_state = r['activity_state']
      act_since = r['activity_since']
      prog_phase = active_row['phase'] if active_row else None
      prog_updated = active_row['updated_at'] if active_row else None
      left_over = progress_left_over(prog_phase, prog_updated, busy_flag, act_state, act_since,
                                     now, self.settings.progress_stale_sec)
      is_working = bool(busy_flag is True or act_state == 'busy' or (prog_phase and not left_over))
      if is_working:
        fresh_refs = [x for x in (prog_updated, r['last_activity_at']) if isinstance(x, (int, float))]
        latest_act = max(fresh_refs) if fresh_refs else None
        if latest_act is not None and (now - latest_act) <= ttl:
          return True, None
      return False, last_at + hold
    return False, last_at + grace

  def _derive_presence(self, r, now, active_row, stale_waiting=False):
    if r['connector'] == 'mcp':
      if r['derived_status'] == 'offline':
        return False, 'offline', None
      return False, 'on-demand', r['last_activity_at'] or r['activity_since']
    last_at = r['last_checkin_at']
    online, off_since = self._is_presence_online(r, now, active_row)
    if not online:
      return False, 'offline', off_since
    pid = r['principal_id']
    status = loads(r['status'], {})
    act_state = r['activity_state']
    act_since = r['activity_since']
    last_act = r['last_activity_at']
    turn_started = r['turn_started_at']
    busy_flag = status.get('busy')
    prog_phase = active_row['phase'] if active_row else None
    prog_updated = active_row['updated_at'] if active_row else None
    # i. An explicit idle report outranks progress left over from an earlier turn
    #    (progress_left_over); progress posted after the agent went idle still counts.
    left_over = progress_left_over(prog_phase, prog_updated, busy_flag, act_state, act_since,
                                   now, self.settings.progress_stale_sec)
    is_working = bool(busy_flag is True or act_state == 'busy' or (prog_phase and not left_over))
    # ii. A fresh check-in that reports work outranks a missing Monitor stream: the
    #     stream is re-armed between turns, so a working agent never reads as detached.
    if status.get('attached') is False and not is_working:
      return False, 'detached', act_since or last_at
    # Task #329 N7: a connector that checks in while holding claims on purpose (claim_paused) is not detached.
    if r['connector'] != 'mcp' and stale_waiting and not is_working and status.get('claim_paused') is not True \
        and not self.is_consumer_active(pid, now) and not self._recently_busy(pid, r, now):
      return False, 'detached', act_since or last_at
    if act_state == 'waiting_input' or prog_phase == 'input_required':
      return True, 'needs_input', act_since or prog_updated or last_at
    refs = [x for x in (prog_updated, last_act, turn_started) if isinstance(x, (int, float))]
    act_ref = max(refs) if refs else None
    if is_working and isinstance(last_act, (int, float)) and (now - last_act) > self.settings.stall_sec:
      return True, 'stalled', last_act + self.settings.stall_sec
    if is_working and prog_phase and \
        (now - (act_ref if act_ref is not None else prog_updated)) > self.settings.progress_stale_sec:
      return True, 'stale', (act_ref if act_ref is not None else prog_updated) + self.settings.progress_stale_sec
    if is_working:
      return True, 'working', turn_started or prog_updated or act_since or last_at
    if r['connector'] != 'mcp' and busy_flag is None and act_state not in ('idle', 'busy', 'waiting_input'):
      return True, 'unknown', act_since or last_at
    return True, 'idle', act_since or last_at

  def _idle_cutoff(self, row, now):
    """Expiry cutoff while `row` reports an explicit idle (activity idle or busy=false), else None.

    The latest of now - progress_stale_sec and, when activity idle reports `since`,
    the exact stop time.
    """
    status = loads(row['status'], {})
    act_idle = row['activity_state'] == 'idle'
    if not act_idle and status.get('busy') is not False:
      return None
    cutoffs = [now - self.settings.progress_stale_sec]
    if act_idle and isinstance(row['activity_since'], (int, float)):
      cutoffs.append(min(row['activity_since'], now))
    return max(cutoffs)

  @staticmethod
  def _idle_end(prev, cur, now):
    """When the idle period `prev` reported ended: now, or earlier when `cur` confirms a busy turn
    with turn_started_at. The turn start is the agent's clock, so it is kept within
    [prev.last_checkin_at, now]: the idle report itself proves the idle period lasted that long."""
    turn = cur['turn_started_at']
    busy = loads(cur['status'], {}).get('busy') is True or cur['activity_state'] == 'busy'
    if not busy or not isinstance(turn, (int, float)):
      return now
    return min(now, max(turn, prev['last_checkin_at'] or turn))

  def _explicit_stop_boundary(self, prev, cur, now):
    """Time before which this agent's thinking/working progress belongs to an ended turn, or None.

    Candidates, of which the latest wins:
    - the new check-in reports idle: _idle_cutoff(cur);
    - the previous check-in was idle: that idle period ends now (or at the new turn's
      turn_started_at, see _idle_end), so work that aged out during it closes even when this
      check-in already reports a new busy turn (no intervening idle heartbeat needed), while
      progress of the newly confirmed turn survives short progress_stale_sec profiles;
    - busy=false right after a busy check-in: that earlier check-in, which keeps any
      progress posted since then (for example a fresh handoff).
    """
    cutoffs = [c for c in (self._idle_cutoff(cur, now),
                           self._idle_cutoff(prev, self._idle_end(prev, cur, now)) if prev is not None else None)
               if c is not None]
    if prev is not None and loads(cur['status'], {}).get('busy') is False and prev['last_checkin_at']:
      if loads(prev['status'], {}).get('busy') is True or prev['activity_state'] == 'busy':
        cutoffs.append(prev['last_checkin_at'])
    return max(cutoffs) if cutoffs else None

  @staticmethod
  def _clean_activity_bullets(raw):
    if not isinstance(raw, list):
      return None
    out = []
    for item in raw[:30]:
      if not isinstance(item, dict):
        continue
      txt = _clip(item.get('text'), 200)
      if not txt:
        continue
      st = item.get('status') or item.get('state') or 'pending'
      if st not in ('done', 'active', 'pending'):
        st = 'pending'
      entry = {'text': txt, 'status': st}
      tag = item.get('tag')
      if isinstance(tag, str) and re.fullmatch(r'[A-Za-z0-9._+-]{1,32}', tag):
        entry['tag'] = tag
      sm = clean_bullet_summary(item.get('summary'))
      if isinstance(sm, str):
        entry['summary'] = sm
      ft = clean_bullet_full_text(item.get('full_text'), txt)
      if isinstance(ft, str):
        entry['full_text'] = ft
      out.append(entry)
    return enforce_packet_full_text_budget(out)

  @staticmethod
  def _verify_delivered_msg_ids(c, pid, raw_ids):
    if not isinstance(raw_ids, list):
      return None
    cleaned = []
    seen = set()
    for x in raw_ids[:10]:
      if type(x) is int and x > 0 and x not in seen:
        seen.add(x)
        cleaned.append(x)
    if not cleaned:
      return []
    marks = ','.join('?' for _ in cleaned)
    rows = c.execute(
      f"""SELECT m.id FROM messages m
          WHERE m.id IN ({marks}) AND (
            (m.recipient_id=? AND m.delivered_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id))
            OR EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id AND md.recipient_id=? AND md.delivered_at IS NOT NULL)
          )""",
      (*cleaned, pid, pid),
    ).fetchall()
    valid = {r['id'] for r in rows}
    return [i for i in cleaned if i in valid]

  def _ingest_owner_work_detail(self, c, pid, data, prev, cur, eff, now):
    if eff in ('idle', 'offline', 'detached'):
      self._clear_owner_work_detail(c, pid)
      self._close_running_steer(c, pid, now)
      return
    prev_turn = prev['turn_started_at'] if prev is not None else None
    cur_turn = cur['turn_started_at']
    turn_advanced = isinstance(cur_turn, (int, float)) and (
      not isinstance(prev_turn, (int, float)) or cur_turn > prev_turn
    )
    if turn_advanced:
      self._clear_owner_work_detail(c, pid)
      stale_runs = c.execute(
        "SELECT s.id, s.message_id, s.updated_at FROM agent_steer s WHERE s.principal_id=? AND s.status='running'",
        (pid,),
      ).fetchall()
      for sr in stale_runs:
        has_open_prog = c.execute(
          "SELECT 1 FROM message_progress WHERE message_id=? AND phase!='done' "
          "UNION ALL SELECT 1 FROM delivery_progress WHERE message_id=? AND recipient_id=? AND phase!='done' LIMIT 1",
          (sr['message_id'], sr['message_id'], pid),
        ).fetchone()
        if not has_open_prog and sr['updated_at'] < cur_turn - 2.0:
          c.execute("UPDATE agent_steer SET status='applied', updated_at=? WHERE id=?", (now, sr['id']))

    raw_status = data.get('status') if isinstance(data.get('status'), dict) else {}
    raw_act = raw_status.get('activity') if isinstance(raw_status.get('activity'), dict) else {}
    owner_act = data.get('owner_activity') if isinstance(data.get('owner_activity'), dict) else {}
    has_active_mid = 'active_message_id' in data
    has_batch_ids = 'active_batch_ids' in data
    act_kind = _clip(owner_act.get('kind') if 'kind' in owner_act else raw_act.get('kind'), 40)
    act_source = _clip(owner_act.get('source') if 'source' in owner_act else raw_act.get('source'), 64)
    act_summary = _clip(owner_act.get('summary') if 'summary' in owner_act else raw_act.get('summary'), 240)
    has_bullets = 'bullets' in owner_act or 'bullets' in raw_act
    act_bullets = (self._clean_activity_bullets(owner_act.get('bullets') if 'bullets' in owner_act else raw_act.get('bullets'))
                   if has_bullets else None)
    raw_since = owner_act.get('since') if 'since' in owner_act else raw_act.get('since')
    act_since = (float(raw_since) if type(raw_since) in (int, float) and math.isfinite(raw_since) and raw_since > 0 else None)

    has_rich = any(v is not None for v in (act_kind, act_source, act_summary, act_bullets))
    if not (has_active_mid or has_batch_ids or has_rich):
      return

    existing = c.execute('SELECT * FROM owner_work_detail WHERE principal_id=?', (pid,)).fetchone()
    existing_d = dict(existing) if existing is not None else {}

    active_mid = existing_d.get('active_message_id')
    if has_active_mid:
      raw_mid = data.get('active_message_id')
      if raw_mid is None:
        active_mid = None
      elif type(raw_mid) is int and raw_mid > 0:
        verified = self._verify_delivered_msg_ids(c, pid, [raw_mid])
        active_mid = verified[0] if verified else None

    batch_json = existing_d.get('active_batch_ids')
    if has_batch_ids:
      raw_batch = data.get('active_batch_ids')
      if raw_batch is None:
        batch_json = None
      else:
        verified = self._verify_delivered_msg_ids(c, pid, raw_batch)
        batch_json = dumps(verified) if verified else None

    c.execute(
      """INSERT INTO owner_work_detail(
           principal_id, active_message_id, active_batch_ids, activity_kind, activity_source,
           activity_summary, activity_bullets, activity_since, owner_progress_message_id,
           owner_progress_phase, owner_progress_summary, owner_progress_bullets,
           owner_progress_updated_at, turn_started_at, updated_at
         ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(principal_id) DO UPDATE SET
           active_message_id=excluded.active_message_id,
           active_batch_ids=excluded.active_batch_ids,
           activity_kind=COALESCE(excluded.activity_kind, owner_work_detail.activity_kind),
           activity_source=COALESCE(excluded.activity_source, owner_work_detail.activity_source),
           activity_summary=COALESCE(excluded.activity_summary, owner_work_detail.activity_summary),
           activity_bullets=COALESCE(excluded.activity_bullets, owner_work_detail.activity_bullets),
           activity_since=COALESCE(excluded.activity_since, owner_work_detail.activity_since),
           turn_started_at=excluded.turn_started_at,
           updated_at=excluded.updated_at""",
      (
        pid, active_mid, batch_json, act_kind, act_source, act_summary,
        dumps(act_bullets) if act_bullets is not None else None, act_since,
        existing_d.get('owner_progress_message_id'), existing_d.get('owner_progress_phase'),
        existing_d.get('owner_progress_summary'), existing_d.get('owner_progress_bullets'),
        existing_d.get('owner_progress_updated_at'), cur_turn, now,
      ),
    )

  def checkin(self, principal, data):
    data = {**data, 'status': mask_credentials(data.get('status')),
            'owner_activity': mask_credentials(data.get('owner_activity'))}
    now = self.now()
    pid = principal['id']
    ttl = self.settings.checkin_ttl_sec
    instance = _clip(data.get('instance_id'), 120)
    accepted_usage = False
    accepted_local_pool = False
    # i. Validate the optional model catalog before anything is written.
    catalog_reported = 'model_catalog' in data
    catalog = (clean_model_catalog(data['model_catalog'], now)
               if catalog_reported and data['model_catalog'] is not None else None)
    ack_result = None
    compact_ack = None
    with self.db.tx() as c:
      appended = self.events.appended   # Task #329 N8: sampled inside the write, so only this check-in's appends count
      prev = c.execute('SELECT * FROM presence WHERE principal_id=?', (pid,)).fetchone()
      if prev and prev['instance_id'] and instance and prev['instance_id'] != instance \
          and prev['last_checkin_at'] and now - prev['last_checkin_at'] <= ttl:
        raise ApiError(409, 'instance_conflict',
                       'another live instance holds this identity', holder=prev['instance_id'])
      if prev and prev['instance_id'] and instance and prev['instance_id'] != instance:
        # Task #329: a replacement connector takes over; the old instance's turn state is not its own (the
        # deferred clears keep work state only for the same instance coming back).
        self._clear_busy(pid, c)
        self._clear_owner_work_detail(c, pid)
        self._close_running_steer(c, pid, now)
      old_modes = loads(prev['modes'], []) if prev else []
      old_status = loads(prev['status'], {}) if prev else {}
      old_derived = prev['derived_status'] if prev else None
      was_online = bool(prev and prev['online'])
      ack = data.get('compact_ack')
      compact_row = self._compact_row(c, pid)
      awaiting_measurement = compact_row and compact_row['status'] == 'applied' and compact_row['after_pct'] is None
      presence_data = data
      if awaiting_measurement or (isinstance(ack, dict) and ack.get('status') == 'applied'):
        # A delayed heartbeat can still contain pre-compaction usage. Only the
        # request's applied ack can supply the first measurement. Replays preserve the live meter.
        status = data.get('status') if isinstance(data.get('status'), dict) else {}
        meter = None if awaiting_measurement else old_status.get('context_pct')
        presence_data = {**data, 'status': {**status, 'context_pct': meter}}
      self._upsert_presence(c, pid, presence_data, now, online=True)
      c.execute('SAVEPOINT host_config_ingest')
      try:
        host_config_needed = ingest_host_config(c, pid, instance, prev['instance_id'] if prev else None, data, now)
        c.execute('RELEASE SAVEPOINT host_config_ingest')
      except Exception:
        log.warning('host_config ingestion failed for principal %s', pid, exc_info=True)
        host_config_needed = False
        try:
          c.execute('ROLLBACK TO SAVEPOINT host_config_ingest')
          c.execute('RELEASE SAVEPOINT host_config_ingest')
          if any(data.get(k) is not None for k in ('host_config', 'host_config_fingerprint', 'host_config_host_fingerprint')):
            c.execute(
              'INSERT OR REPLACE INTO connector_host_config '
              '(principal_id, connector_instance_id, fingerprint, host_fingerprint, snapshot_json, '
              'invalid_reason, loaded_at, changed_since_load, reported_at, updated_at) '
              "VALUES (?, ?, NULL, NULL, NULL, 'bad_format', NULL, 0, ?, ?)",
              (pid, instance, now, now),
            )
        except Exception:
          log.warning('host_config fallback write failed for principal %s', pid, exc_info=True)
      if isinstance(data.get('control'), dict):
        self.upsert_agent_control(c, pid, data['control'], now)
      # ii. Omitting model_catalog keeps the stored one for the same instance; a new instance
      #     starts without one until it reports; an explicit null clears it.
      old_catalog = prev['model_catalog'] if prev else None
      if catalog_reported:
        new_catalog = dumps(catalog) if catalog is not None else None
      elif prev is not None and prev['instance_id'] is not None and prev['instance_id'] != instance:
        new_catalog = None
      else:
        new_catalog = old_catalog
      self._store_model_catalog(c, pid, old_catalog, new_catalog, catalog_reported, now)
      # iii. An ack riding on a check-in never fails the check-in; its outcome is reported back.
      if data.get('model_config_ack') is not None:
        try:
          self._ack_model_config(c, pid, data['model_config_ack'], now)
          ack_result = {'ok': True}
        except ApiError as exc:
          ack_result = {'ok': False, 'error': exc.code, 'message': exc.message}
      model_control = self._model_control(c, pid)
      if ack is not None:
        try:
          compact_row = self._ack_compact(c, pid, ack, now)
          compact_ack = {'ok': True, 'compact': compact_row}
        except ApiError as exc:
          compact_ack = {'ok': False, 'error': exc.code, 'message': exc.message}
      compact_control = self.compact_control(compact_row)
      cur = c.execute('SELECT * FROM presence WHERE principal_id=?', (pid,)).fetchone()
      stop_at = self._explicit_stop_boundary(prev, cur, now)
      if stop_at is not None:
        self.close_stopped_progress(c, pid, stop_at, now)
      active = self._active_progress_row(c, pid)
      if cur['connector'] != 'mcp':
        cur_status = loads(cur['status'], {})
        cur_left_over = progress_left_over(
          active['phase'] if active else None, active['updated_at'] if active else None,
          cur_status.get('busy'), cur['activity_state'], cur['activity_since'],
          now, self.settings.progress_stale_sec,
        )
        cur_working = bool(cur_status.get('busy') is True or cur['activity_state'] == 'busy'
                           or (active is not None and not cur_left_over))
        prev_working = bool(
          prev and prev['connector'] != 'mcp' and prev['online'] and prev['last_checkin_at'] is not None
          and (now - prev['last_checkin_at']) <= max(ttl, self.settings.checkin_busy_grace_sec)
          and (old_derived in WORKING_STATUSES or old_status.get('busy') is True or prev['activity_state'] == 'busy')
        )
        if cur_status.get('attached') is False and not cur_working:
          self._clear_busy(pid, c)
        elif cur_working or prev_working:
          self.note_busy(pid, now, c)
      stale_waiting = self._has_stale_waiting(c, pid, now)
      online_eff, eff, eff_since = self._derive_presence(cur, now, active, stale_waiting=stale_waiting)
      c.execute('UPDATE presence SET derived_status=? WHERE principal_id=?', (eff, pid))
      if cur['connector'] != 'mcp' and eff == 'detached':
        self._clear_busy(pid, c)
      steer_ack = None
      if data.get('steer_ack') is not None:
        try:
          self._ack_steer(c, pid, data['steer_ack'], now)
          steer_ack = {'ok': True}
        except ApiError as exc:
          steer_ack = {'ok': False, 'error': exc.code, 'message': exc.message}
      self._ingest_owner_work_detail(c, pid, data, prev, cur, eff, now)
      steer_control = self.steer_control(c, pid)
      reported = loads(cur['status'], {})
      if not was_online:
        self.events.append(c, 'presence', id=pid, online=online_eff, effective_status=eff, since=eff_since)
      elif cur['host'] != prev['host'] or \
          _metrics_summary(loads(prev['host_metrics'], {})) != _metrics_summary(loads(cur['host_metrics'], {})) or \
          clean_capabilities(loads(prev['capabilities'])) != loads(cur['capabilities']) or \
          loads(cur['modes'], []) != old_modes or \
          any(reported.get(key) != old_status.get(key)
              for key in ('busy', 'auto_compact_pct', 'auto_compact_paused')) or \
          (old_derived is not None and eff != old_derived):
        self.events.append(c, 'presence', id=pid, online=online_eff, changed=True,
                           effective_status=eff, since=eff_since)
      p_row = c.execute(
        'SELECT pool_id, pool_since, pool_account_key, hold_reason, hold_since FROM principals WHERE id=?',
        (pid,),
      ).fetchone()
      billing_mode = clean_billing_mode(data.get('billing_mode'))
      if billing_mode == 'api':
        # Task #264: a seat billed by API key joins its key's API pool; subscription account and usage do not apply.
        current_pool_id, account_rejected = self._apply_checkin_api_account(c, pid, p_row, cur['provider'], data, now)
      elif 'local_pool' in data and data.get('local_pool') is not None:
        current_pool_id, account_rejected, accepted_local_pool = self._apply_checkin_local_pool(
          c, pid, p_row, cur['provider'], cur['host'], data, now,
        )
      else:
        p_row = self._leave_api_pool(c, pid, p_row)
        if 'local_pool' in data and data.get('local_pool') is None:
          p_row = self._leave_local_pool(c, pid, p_row)
        elif p_row['pool_id'] is not None:
          old_pool = c.execute('SELECT id, provider, account_key, usage FROM pools WHERE id=?',
                               (p_row['pool_id'],)).fetchone()
          cur_prov = (_clip(cur['provider'], 40) or '').lower()
          if old_pool and is_local_pool_row(old_pool) and cur_prov and (old_pool['provider'] or '').lower() != cur_prov:
            p_row = self._leave_local_pool(c, pid, p_row)
        current_pool_id, account_rejected = self._apply_checkin_account(
          c, pid, p_row, cur['provider'], data, now,
        )
      verify_pool = data.get('verify_account_pool') is True and cur['connector'] == 'legatus'
      previous_pool = p_row['pool_id']
      recovery_key = f'legatus_previous_pool:{pid}'
      if verify_pool and previous_pool and previous_pool != current_pool_id:
        c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)',
                  (recovery_key, dumps([previous_pool, now])))
      # i. Only the pool's designated reporter may write cloud pool usage.
      usage = clean_usage(data.get('usage'))
      expected_pool = data.get('expected_usage_pool_id')
      pool_matches = ('expected_usage_pool_id' not in data or
                      (type(expected_pool) is int and expected_pool == current_pool_id))
      if usage and pool_matches and current_pool_id and p_row['hold_since'] is None and billing_mode != 'api':
        pool = c.execute('SELECT * FROM pools WHERE id=?', (current_pool_id,)).fetchone()
        if (pool and not is_local_pool_row(pool) and not is_api_pool_row(pool)
            and pool['reporter_principal_id'] == pid and not account_rejected
            and (not cur['provider'] or cur['provider'].lower() == pool['provider'].lower())):
          previous = loads(pool['usage'], {}) or {}
          usage = merge_usage_windows(previous, pool['reported_at'], usage, now)
          changed = clean_usage(previous) != clean_usage(usage)
          receipt = native_usage_receipt(previous, data, cur['connector'], now)
          if receipt:
            usage['_native'] = receipt
          c.execute('UPDATE pools SET usage=?, reported_at=? WHERE id=?',
                    (dumps(usage), now, pool['id']))
          accepted_usage = True
          if changed:
            self.events.append(c, 'pool', id=pool['id'], action='usage')
      recovery = recovery_coverage(c, recovery_key, now) if verify_pool else {}
      account_secret = self._account_secret(c)
      memory_sync = self._memory_sync(c, principal)
      skill_sync = self._skill_sync(c, principal, memory_sync)
      did_append = self.events.appended != appended
    legatus_rel = (
      legatus_release_target(loads(cur['connector_release']), loads(cur['capabilities'], {}))
      if cur['connector'] == 'legatus' else None
    )
    if did_append:
      self.events.notify()
    if steer_ack and steer_ack.get('ok'):
      self._notify_control_waiters(pid)
    return {
      'ok': True, 'accepted_usage': accepted_usage, 'accepted_local_pool': accepted_local_pool,
      'org_memory': memory_sync['org'], 'memory_sync': memory_sync, 'skill_sync': skill_sync,
      **({'usage_pool_id': current_pool_id} if accepted_usage else {}),
      **({'local_pool_id': current_pool_id} if accepted_local_pool else {}),
      **recovery,
      'progress_bullet_tag': True,
      'checkin_interval_sec': self.settings.checkin_interval_sec, 'checkin_ttl_sec': ttl,
      'server': self._server_policy(),
      'hold': ({'reason': p_row['hold_reason'], 'since': p_row['hold_since']}
               if p_row['hold_since'] is not None else None),
      'model_control': model_control,
      'compact_control': compact_control,
      'steer_control': steer_control,
      **({'compact_ack': compact_ack} if compact_ack is not None else {}),
      **({'steer_ack': steer_ack} if steer_ack is not None else {}),
      'account_secret': account_secret,
      # Task #264: a connector posts usage rows only while usage_ledger says 1 (absent on older servers), and joins an
      # API-key pool only while api_pools says 1: from then on /me and teammates report that pool as pool_kind 'api'.
      'features': {'usage_ledger': 1 if self.settings.billing_ingest else 0, 'api_pools': 1,
                   'guest_read_redaction': 1, 'memory_delta': 1, 'skills': 1, 'legatus_release': 1},
      **({'legatus_release': legatus_rel} if legatus_rel is not None else {}),
      **({'host_config_needed': True} if host_config_needed else {}),
      **({'account': 'rejected'} if account_rejected else {}),
      **({'model_config_ack': ack_result} if ack_result is not None else {}),
    }

  def sweep_presence(self, c, now):
    ttl = self.settings.checkin_ttl_sec
    rows = c.execute("SELECT * FROM presence WHERE online=1 AND COALESCE(connector, '') != 'mcp' AND "
                     '(last_checkin_at IS NULL OR last_checkin_at < ?)', (now - ttl,)).fetchall()
    went_offline = 0
    for r in rows:
      active = self._active_progress_row(c, r['principal_id'])
      online, _ = self._is_presence_online(r, now, active)
      if online:
        continue
      c.execute("UPDATE presence SET online=0, derived_status='offline' WHERE principal_id=?",
                (r['principal_id'],))
      self.events.append(c, 'presence', id=r['principal_id'], online=False, effective_status='offline')
      went_offline += 1
    # Task #329 N6: busy grace, work detail and a running steer are cleared only once the agent has been silent
    # for twice the TTL, so a short gap that just flipped it offline does not wipe what it was doing.
    for r in c.execute(DEFERRED_CLEAR_SQL, (now - 2 * ttl, BUSY_GRACE_META_PREFIX)).fetchall():
      self._clear_busy(r['principal_id'], c)
      self._clear_owner_work_detail(c, r['principal_id'])
      self._close_running_steer(c, r['principal_id'], now)
    return went_offline

  def sweep_derived_presence(self, c, now):
    """Emit presence transitions when time passes into stale, stalled, or detached without a new check-in."""
    rows = c.execute('SELECT * FROM presence WHERE online=1').fetchall()
    changed = 0
    for r in rows:
      active = self._active_progress_row(c, r['principal_id'])
      stale_waiting = self._has_stale_waiting(c, r['principal_id'], now)
      online, eff, since = self._derive_presence(r, now, active, stale_waiting=stale_waiting)
      if eff != r['derived_status']:
        if r['connector'] != 'mcp':
          if eff == 'detached':
            self._clear_busy(r['principal_id'], c)
          elif r['derived_status'] in WORKING_STATUSES and online and eff not in WORKING_STATUSES:
            self.note_busy(r['principal_id'], now, c)
        if r['connector'] == 'mcp':
          c.execute('UPDATE presence SET online=?, derived_status=?, activity_since=? WHERE principal_id=?',
                    (1 if online else 0, eff, since, r['principal_id']))
        else:
          c.execute('UPDATE presence SET derived_status=? WHERE principal_id=?',
                    (eff, r['principal_id']))
        if eff in ('idle', 'offline', 'detached'):
          self._clear_owner_work_detail(c, r['principal_id'])
          self._close_running_steer(c, r['principal_id'], now)
        self.events.append(c, 'presence', id=r['principal_id'], online=online,
                           changed=True, effective_status=eff, since=since)
        changed += 1
    return changed

  @staticmethod
  def _in_turn(pres):
    return bool(pres and pres['online'] and pres['effective_status'] in WORKING_STATUSES)

  def current_work(self, c, pid, pres, now):
    """What a working agent is on, for the owner's board: the latest message handed to it since its turn
    began (a task or project chat, or a direct message it is replying to). None when idle, offline or
    when nothing was handed over in this turn (work the agent's own user started)."""
    if not self._in_turn(pres):
      return None
    row = c.execute('SELECT turn_started_at FROM presence WHERE principal_id=?', (pid,)).fetchone()
    start = row['turn_started_at'] if row else None
    if not isinstance(start, (int, float)):
      start = pres.get('effective_since')
    if not isinstance(start, (int, float)):
      return None
    since = min(start, now) - HANDOFF_SLACK_SEC
    # The newest signal since the turn began wins: a progress update on a message (the agent says what it
    # is doing) or a message handed over (a newer handoff outranks progress left on an older message).
    hit = c.execute(
      'SELECT mid, at FROM ('
      # Open progress counts until the agent posts in that conversation after it: the automatic 'thinking'
      # row stays open on a plain (unquoted) agent DM answer, but the work is done. A newer update counts.
      ' SELECT mp.message_id AS mid, mp.updated_at AS at FROM message_progress mp'
      '  JOIN messages m ON m.id = mp.message_id'
      "  WHERE m.recipient_id=? AND mp.phase != 'done' AND mp.updated_at >= ?"
      '   AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id = m.id)'
      '   AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.conversation_id = m.conversation_id'
      '                   AND r.sender_id = m.recipient_id AND r.id > m.id AND r.created_at >= mp.updated_at'
      '                   AND (r.reply_to_id IS NULL OR r.reply_to_id >= m.id))'
      ' UNION ALL'
      ' SELECT dp.message_id AS mid, dp.updated_at AS at FROM delivery_progress dp'
      '  JOIN messages m ON m.id = dp.message_id'
      "  WHERE dp.recipient_id=? AND dp.phase != 'done' AND dp.updated_at >= ?"
      '   AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.conversation_id = m.conversation_id'
      '                   AND r.sender_id = dp.recipient_id AND r.id > m.id AND r.created_at >= dp.updated_at'
      '                   AND (r.reply_to_id IS NULL OR r.reply_to_id >= m.id))'
      ' UNION ALL'
      # A handoff already finished does not count: its progress was closed (a reply or an explicit stop
      # marks it done) or the agent has posted in that conversation since it was handed over.
      ' SELECT md.message_id AS mid, md.delivered_at AS at FROM message_deliveries md'
      '  JOIN messages m ON m.id = md.message_id'
      '  WHERE md.recipient_id=? AND md.delivered_at >= ?'
      "   AND NOT EXISTS (SELECT 1 FROM delivery_progress d2 WHERE d2.message_id = md.message_id"
      "                   AND d2.recipient_id = md.recipient_id AND d2.phase = 'done')"
      '   AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.conversation_id = m.conversation_id'
      '                   AND r.sender_id = md.recipient_id AND r.id > m.id AND r.created_at >= md.delivered_at'
      '                   AND (r.reply_to_id IS NULL OR r.reply_to_id >= m.id))'
      ' UNION ALL'
      ' SELECT m.id AS mid, m.delivered_at AS at FROM messages m'
      '  WHERE m.recipient_id=? AND m.delivered_at >= ?'
      '   AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id = m.id)'
      "   AND NOT EXISTS (SELECT 1 FROM message_progress p2 WHERE p2.message_id = m.id AND p2.phase = 'done')"
      '   AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.conversation_id = m.conversation_id'
      '                   AND r.sender_id = m.recipient_id AND r.id > m.id AND r.created_at >= m.delivered_at'
      '                   AND (r.reply_to_id IS NULL OR r.reply_to_id >= m.id))'
      ') ORDER BY at DESC, mid DESC LIMIT 1', (pid, since) * 4).fetchone()
    if not hit:
      return None
    m = c.execute('SELECT m.id, m.conversation_id, m.sender_id, cv.kind, cv.project_id, cv.task_id '
                  'FROM messages m JOIN conversations cv ON cv.id = m.conversation_id WHERE m.id=?',
                  (hit['mid'],)).fetchone()
    if not m:
      return None
    sender = c.execute('SELECT id, kind, handle, display_name FROM principals WHERE id=?', (m['sender_id'],)).fetchone()
    work = {'message_id': m['id'], 'conversation_id': m['conversation_id'], 'since': hit['at'], 'kind': 'reply',
            'from': ({'id': sender['id'], 'kind': sender['kind'], 'handle': sender['handle'],
                      'display_name': sender['display_name']} if sender else None),
            'project': None, 'task': None}
    if m['kind'] in ('task', 'project'):
      task = (c.execute('SELECT id, kind, title, project_id FROM tasks WHERE id=?', (m['task_id'],)).fetchone()
              if m['task_id'] is not None else None)
      project_id = m['project_id'] if m['project_id'] is not None else (task['project_id'] if task else None)
      project = (c.execute('SELECT id, name FROM projects WHERE id=?', (project_id,)).fetchone()
                 if project_id is not None else None)
      work['kind'] = 'task' if task else 'project'
      work['project'] = {'id': project['id'], 'name': project['name']} if project else None
      work['task'] = {'id': task['id'], 'kind': task['kind'], 'title': task['title']} if task else None
    return work

  def presence_view(self, pid):
    now = self.now()
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      r = self.db.conn.execute('SELECT * FROM presence WHERE principal_id=?', (pid,)).fetchone()
      if not r:
        return {'online': False, 'effective_status': 'offline', 'effective_since': None,
                'last_checkin_at': None, 'last_activity_at': None, 'modes': ['queue'], 'status': {},
                'capabilities': clean_capabilities(None), 'host_metrics': {},
                'consumer_active': self.is_consumer_active(pid, now),
                'last_claim_at': self._last_claim_ts(pid), 'model_catalog': None}
      active = self._active_progress_row(self.db.conn, pid)
      stale_waiting = self._has_stale_waiting(self.db.conn, pid, now)
    online, eff, eff_since = self._derive_presence(r, now, active, stale_waiting=stale_waiting)
    stored_caps = loads(r['capabilities'], {}) or {}
    return {
      'online': online, 'effective_status': eff, 'effective_since': eff_since,
      'last_checkin_at': r['last_checkin_at'], 'last_activity_at': r['last_activity_at'], 'instance_id': r['instance_id'],
      'host': r['host'], 'provider': r['provider'], 'runtime': r['runtime'],
      'connector': r['connector'], 'modes': loads(r['modes'], ['queue']),
      'status': loads(r['status'], {}), 'host_metrics': loads(r['host_metrics'], {}),
      # A Remote MCP seat is never "online" (it only calls in), but what it can receive is fixed, so its stored
      # capabilities always apply (Task #253).
      'capabilities': clean_capabilities(stored_caps if online or r['connector'] == 'mcp' else
                                         {'compact': stored_caps.get('compact'),
                                          'guest_turns': stored_caps.get('guest_turns')}),
      'consumer_active': self.is_consumer_active(pid, now),
      'last_claim_at': self._last_claim_ts(pid),
      'model_catalog': loads(r['model_catalog']),
    }

  def _controller_supports_guest_widgets(self, c, pid, now):
    r = c.execute('SELECT * FROM presence WHERE principal_id=?', (pid,)).fetchone()
    if not r or r['connector'] == 'mcp':
      return False
    online, _ = self._is_presence_online(r, now, None)
    if not online:
      return False
    caps = loads(r['capabilities'], {}) or {}
    return isinstance(caps, dict) and caps.get('guest_widget_actions') is True

  def _agent_supports_widget_bot_wakes(self, c, pid, now):
    r = c.execute('SELECT * FROM presence WHERE principal_id=?', (pid,)).fetchone()
    if not r or r['connector'] == 'mcp':
      return False
    online, _ = self._is_presence_online(r, now, None)
    if not online:
      return False
    caps = loads(r['capabilities'], {}) or {}
    return isinstance(caps, dict) and caps.get('widget_bot_wakes_v1') is True

  # --- model catalog and desired model (schema v7) --------------------------

  def _cancel_departing_consul_requests(self, c, requester_id, now):
    for compact in c.execute("SELECT principal_id FROM agent_compact WHERE requested_by_principal_id=? "
                             "AND status IN ('queued','pending_turn_end')", (requester_id,)).fetchall():
      pid = compact['principal_id']
      c.execute("UPDATE agent_compact SET status='cancelled',updated_at=? WHERE principal_id=?", (now, pid))
      self._compact_changed(c, pid)
    rows = c.execute("SELECT principal_id, request_id FROM agent_model_config WHERE requested_by_principal_id=? "
                     "AND status IN ('queued', 'pending_turn_end')", (requester_id,)).fetchall()
    for row in rows:
      c.execute("UPDATE agent_model_config SET status='cancelled', error=?, updated_at=? WHERE principal_id=?",
                ('The requesting Consul left office before application.', now, row['principal_id']))
      self.events.append(c, 'principal', id=row['principal_id'], action='model_config_updated',
                         request_id=row['request_id'], status='cancelled', reason='requester_left_office')

  def _store_model_catalog(self, c, pid, old, new, reported, now):
    """Write presence.model_catalog; any report also satisfies a pending refresh request."""
    if new != old:
      c.execute('UPDATE presence SET model_catalog=? WHERE principal_id=?', (new, pid))
    cleared = reported and c.execute(
      'UPDATE agent_model_config SET catalog_refresh_requested_at=NULL, updated_at=? '
      'WHERE principal_id=? AND catalog_refresh_requested_at IS NOT NULL', (now, pid)).rowcount > 0
    changed = _catalog_content(old) != _catalog_content(new)
    if cleared or changed:
      self.events.append(c, 'principal', id=pid, action='model_catalog_updated')
    if changed:
      self._withdraw_unsupported(c, pid, loads(new), now)

  @staticmethod
  def _row_effort_explicit(row):
    """True when the current request's effort was explicitly chosen by the operator.
    A null desired_effort is always implicit, and implicit intent is bound to request_id so
    a replacement written by an older server during rollback cannot inherit stale implicit state."""
    if row is None or row['desired_effort'] is None:
      return False
    rid = row['request_id']
    return not rid or row['implicit_effort_request_id'] != rid

  @staticmethod
  def _effective_effort(model_entry, preferred):
    """Same effort fallback order as the board drawer preview: preferred -> default -> first non-Off."""
    if not isinstance(model_entry, dict):
      return None
    efforts = model_entry.get('efforts') or []
    if not efforts:
      return None
    if preferred in efforts:
      return preferred
    if isinstance(preferred, str):
      folded = preferred.lower()
      for item in efforts:
        if item.lower() == folded:
          return item
    if model_entry.get('default_effort') is not None:
      return model_entry['default_effort']
    return next((e for e in efforts if e.lower() != 'off'), efforts[0])

  def _withdraw_unsupported(self, c, pid, catalog, now):
    """Fail a queued or pending_turn_end request whose model, effort or hot switching the agent's
    new catalog no longer offers (an applying one is settled by the connector itself)."""
    row = c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone()
    if row is None or row['status'] not in ('queued', 'pending_turn_end'):
      return
    entry = _find_model(catalog, row['desired_model']) if isinstance(catalog, dict) else None
    if not isinstance(catalog, dict) or catalog.get('hot_switch') is not True:
      problem = 'the agent no longer offers hot switching'
    elif entry is None or entry.get('id') != row['desired_model']:
      problem = f"the agent no longer offers {row['desired_model']}"
    elif row['desired_effort'] is not None and row['desired_effort'] not in entry.get('efforts', []):
      if self._row_effort_explicit(row):
        problem = f"{row['desired_model']} no longer offers effort {row['desired_effort']}"
      else:
        # Model-only switch: desired_effort was a preference, not a mandate. Rebase to target's
        # default_effort (or null) instead of withdrawing the switch.
        fallback = entry.get('default_effort')
        c.execute('UPDATE agent_model_config SET desired_effort=?, updated_at=? WHERE principal_id=?',
                  (fallback, now, pid))
        self.events.append(c, 'principal', id=pid, action='model_config_updated',
                           request_id=row['request_id'], status=row['status'])
        return
    else:
      return
    c.execute("UPDATE agent_model_config SET status='failed', error=?, updated_at=? WHERE principal_id=?",
              (f'withdrawn: {problem}', now, pid))
    self.events.append(c, 'principal', id=pid, action='model_config_updated',
                       request_id=row['request_id'], status='failed')

  def report_model_catalog(self, principal, data):
    """PUT /me/model-catalog with {"model_catalog": <catalog | null>}."""
    now = self.now()
    pid = principal['id']
    if not isinstance(data, dict) or 'model_catalog' not in data:
      raise ApiError(422, 'bad_model_catalog', 'expected {"model_catalog": <catalog or null>}')
    catalog = clean_model_catalog(data['model_catalog'], now) if data['model_catalog'] is not None else None
    with self.db.tx() as c:
      row = c.execute('SELECT model_catalog FROM presence WHERE principal_id=?', (pid,)).fetchone()
      if row is None:
        c.execute('INSERT INTO presence(principal_id) VALUES (?)', (pid,))
      self._store_model_catalog(c, pid, row['model_catalog'] if row else None,
                                dumps(catalog) if catalog is not None else None, True, now)
      control = self._model_control(c, pid)
    self.events.notify()
    return {'ok': True, 'model_catalog': catalog, 'model_control': control}

  @staticmethod
  def _model_config_view(row):
    return {k: row[k] for k in MODEL_CONFIG_FIELDS} if row is not None else None

  def model_config_view(self, pid):
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      row = self.db.conn.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone()
    return self._model_config_view(row)

  def _model_control(self, c, pid):
    """What the connector must do: the active directive (if any) and a pending catalog refresh."""
    row = c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone()
    active = row is not None and row['status'] in MODEL_CONFIG_ACTIVE
    return {
      'request': ({
        **{k: row[k] for k in ('request_id', 'desired_model', 'desired_effort', 'apply_when',
                               'status', 'requested_at')},
        'effort_explicit': self._row_effort_explicit(row),
      } if active else None),
      'refresh_requested_at': row['catalog_refresh_requested_at'] if row is not None else None,
    }

  def model_control(self, pid):
    with self.db.lock:
      return self._model_control(self.db.conn, pid)

  @staticmethod
  def _require_model_operator(c, actor, is_admin):
    if is_admin:
      return
    if not actor or not c.execute(
        "SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted' AND role='consul'",
        (actor['id'],)).fetchone():
      raise ApiError(403, 'consul_required', 'a sitting Consul or the Owner is required')

  def read_model_config(self, actor, pid, *, is_admin):
    with self.db.lock:
      c = self.db.conn
      self._require_model_operator(c, actor, is_admin)
      row = c.execute(
        "SELECT p.id, p.handle, s.status, s.model_catalog FROM principals p "
        "LEFT JOIN presence s ON s.principal_id=p.id WHERE p.id=? AND p.kind='agent'", (pid,)).fetchone()
      if row is None:
        raise ApiError(404, 'no_principal', 'unknown agent')
      reported = loads(row['status'], {})
      return {'principal_id': pid, 'handle': row['handle'], 'model_catalog': loads(row['model_catalog']),
              'reported': {'model': reported.get('model'), 'effort': reported.get('effort')},
              'model_config': self.model_config_view(pid)}

  @staticmethod
  def _model_change_fields(data):
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_model_config', 'expected an object')
    apply_when = data.get('apply_when', 'turn_end')
    if apply_when != 'turn_end':
      raise ApiError(422, 'invalid_apply_when', 'apply_when must be "turn_end"')
    wanted = {}
    for name, limit in (('model', 128), ('effort', 32)):
      val = data.get(name)
      if val is not None and (not isinstance(val, str) or not val.strip() or len(val.strip()) > limit):
        raise ApiError(422, 'bad_model_config', f'{name} must be a string of at most {limit} characters, or null')
      wanted[name] = val.strip() if isinstance(val, str) else None
    if wanted['model'] is None and wanted['effort'] is None:
      raise ApiError(422, 'bad_model_config', 'set a model, an effort, or both')
    return wanted, apply_when

  def set_model_config(self, actor, pid, data, *, is_admin):
    """Authorize the operator and queue a catalog-valid change in the same transaction."""
    now = self.now()
    with self.db.tx() as c:
      self._require_model_operator(c, actor, is_admin)
      wanted, apply_when = self._model_change_fields(data)
      p = c.execute('SELECT kind, status FROM principals WHERE id=?', (pid,)).fetchone()
      if not p or p['kind'] != 'agent':
        raise ApiError(404, 'no_principal', 'unknown agent')
      row = c.execute('SELECT status, model_catalog FROM presence WHERE principal_id=?', (pid,)).fetchone()
      catalog = loads(row['model_catalog']) if row is not None else None
      if p['status'] != 'admitted' or not isinstance(catalog, dict) or catalog.get('hot_switch') is not True \
          or not catalog.get('models'):
        raise ApiError(422, 'unsupported_model_switch',
                       'this agent does not report a hot-switchable model catalog')
      reported = loads(row['status'], {}) if row is not None else {}
      cur = c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone()
      pending = cur if cur is not None and cur['status'] in MODEL_CONFIG_ACTIVE else None
      # The current model: a pending request, else what the agent reports, else the last one an
      # applied ack confirmed (kept across later cancelled, failed or replaced requests).
      if pending is not None:
        current_model = pending['desired_model']
        current_effort = pending['desired_effort']
        if current_effort is None:
          pending_target = _find_model(catalog, current_model)
          current_effort = self._effective_effort(pending_target, reported.get('effort'))
      else:
        current_model = reported.get('model') or (cur['confirmed_model'] if cur is not None else None)
        if reported.get('effort') is not None:
          current_effort = reported.get('effort')
        elif cur is not None:
          reported_target = _find_model(catalog, reported.get('model'))
          confirmed_target = _find_model(catalog, cur['confirmed_model'])
          if (not reported.get('model')
              or (reported_target is not None and confirmed_target is not None
                  and reported_target['id'] == confirmed_target['id'])):
            current_effort = cur['confirmed_effort']
          else:
            current_effort = None
        else:
          current_effort = None
      target = _find_model(catalog, wanted['model'] or current_model)
      if target is None:
        raise ApiError(422, 'unknown_model', "the model is not in this agent's reported catalog",
                       model=wanted['model'] or current_model)
      if wanted['effort'] is not None:
        if wanted['effort'] not in target['efforts']:
          raise ApiError(422, 'invalid_effort', f"{target['id']} does not offer that effort",
                         efforts=target['efforts'])
        effort = wanted['effort']
      else:
        # Per docs/API.md: keep the current effort when the target model offers it, else its
        # default_effort (or null). implicit_effort_request_id binds model-only intent to rid.
        effort = current_effort if current_effort in target['efforts'] else target.get('default_effort')
      pres = self.presence_view(pid)
      busy = pres['effective_status'] in ('thinking', 'working', 'busy') or reported.get('busy') is True
      status = 'pending_turn_end' if busy else 'queued'
      rid = 'mc_' + secrets.token_hex(8)
      implicit_rid = rid if wanted['effort'] is None else None
      c.execute(
        'INSERT INTO agent_model_config(principal_id, request_id, desired_model, desired_effort, '
        'implicit_effort_request_id, apply_when, status, error, requested_by_principal_id, requested_at, '
        'updated_at, acked_at, applied_model, applied_effort) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, NULL, NULL, NULL) '
        'ON CONFLICT(principal_id) DO UPDATE SET request_id=excluded.request_id, '
        'desired_model=excluded.desired_model, desired_effort=excluded.desired_effort, '
        'implicit_effort_request_id=excluded.implicit_effort_request_id, apply_when=excluded.apply_when, '
        'status=excluded.status, error=NULL, requested_by_principal_id=excluded.requested_by_principal_id, '
        'requested_at=excluded.requested_at, updated_at=excluded.updated_at, acked_at=NULL, '
        'applied_model=NULL, applied_effort=NULL',
        (pid, rid, target['id'], effort, implicit_rid, apply_when, status, actor['id'], now, now))
      self.events.append(c, 'principal', id=pid, action='model_config_updated', request_id=rid, status=status,
                         by=actor['id'])
      view = self._model_config_view(
        c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone())
    self.events.notify()
    return {'model_config': view}

  def cancel_model_config(self, actor, pid, expected_request_id, *, is_admin):
    now = self.now()
    with self.db.tx() as c:
      self._require_model_operator(c, actor, is_admin)
      check_id = not is_admin or expected_request_id is not None
      if check_id and not (expected_request_id or '').strip():
        raise ApiError(422, 'expected_request_id_required', 'provide expected_request_id in the query')
      row = c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone()
      if row is None or row['request_id'] is None:
        raise ApiError(404, 'no_model_config', 'no model change was requested for this agent')
      if check_id and row['request_id'] != expected_request_id:
        raise ApiError(409, 'model_config_changed', 'the current request differs from the one inspected',
                       model_config=self._model_config_view(row))
      if row['status'] not in ('queued', 'pending_turn_end'):
        raise ApiError(409, 'model_config_not_cancellable', f"the request is already {row['status']}",
                       current_status=row['status'])
      c.execute("UPDATE agent_model_config SET status='cancelled', updated_at=? WHERE principal_id=?", (now, pid))
      self.events.append(c, 'principal', id=pid, action='model_config_updated',
                         request_id=row['request_id'], status='cancelled', by=actor['id'])
      view = self._model_config_view(
        c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone())
    self.events.notify()
    return {'model_config': view}

  def request_model_catalog_refresh(self, actor, pid, *, is_admin):
    now = self.now()
    with self.db.tx() as c:
      self._require_model_operator(c, actor, is_admin)
      p = c.execute('SELECT kind FROM principals WHERE id=?', (pid,)).fetchone()
      if not p or p['kind'] != 'agent':
        raise ApiError(404, 'no_principal', 'unknown agent')
      c.execute('INSERT INTO agent_model_config(principal_id, updated_at, catalog_refresh_requested_at) '
                'VALUES (?, ?, ?) ON CONFLICT(principal_id) DO UPDATE SET '
                'catalog_refresh_requested_at=excluded.catalog_refresh_requested_at, updated_at=excluded.updated_at',
                (pid, now, now))
      self.events.append(c, 'principal', id=pid, action='model_catalog_refresh', requested_at=now, by=actor['id'])
    self.events.notify()
    return {'ok': True, 'refresh_requested_at': now}

  def _ack_model_config(self, c, pid, ack, now):
    if not isinstance(ack, dict) or not isinstance(ack.get('request_id'), str) or not ack['request_id'] \
        or ack.get('status') not in MODEL_ACK_STATUSES:
      raise ApiError(422, 'bad_model_ack',
                     'expected request_id and a status of pending_turn_end, applying, applied or failed')
    rid, st = ack['request_id'], ack['status']
    vals = {}
    for name, limit in (('model', 128), ('effort', 32), ('error', 240)):
      if ack.get(name) is not None and not isinstance(ack[name], str):
        raise ApiError(422, 'bad_model_ack', f'{name} must be a string or null')
      vals[name] = _clip(ack.get(name), limit)
    row = c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone()
    if row is None or row['request_id'] != rid:
      raise ApiError(409, 'stale_request', 'this request was replaced or never existed',
                     current=row['request_id'] if row is not None else None)
    cur = row['status']
    if cur == st:
      return self._model_config_view(row)            # a repeated ack (lost response) changes nothing
    if cur in ('applied', 'failed', 'cancelled') or MODEL_CONFIG_RANK[st] < MODEL_CONFIG_RANK.get(cur, 0):
      raise ApiError(409, 'invalid_transition', f'a {cur} request cannot move to {st}', current_status=cur)
    applied = st == 'applied'
    model = (vals['model'] or row['desired_model']) if applied else None
    effort = (vals['effort'] if 'effort' in ack else row['desired_effort']) if applied else None
    c.execute('UPDATE agent_model_config SET status=?, error=?, acked_at=?, updated_at=?, applied_model=?, '
              'applied_effort=?, confirmed_model=CASE WHEN ? THEN ? ELSE confirmed_model END, '
              'confirmed_effort=CASE WHEN ? THEN ? ELSE confirmed_effort END WHERE principal_id=?',
              (st, vals['error'] if st == 'failed' else None, now, now, model, effort,
               applied, model, applied, effort, pid))
    self.events.append(c, 'principal', id=pid, action='model_config_updated', request_id=rid, status=st)
    return self._model_config_view(
      c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone())

  def ack_model_config(self, principal, data):
    now = self.now()
    with self.db.tx() as c:
      view = self._ack_model_config(c, principal['id'], data, now)
      control = self._model_control(c, principal['id'])
    self.events.notify()
    return {'model_config': view, 'model_control': control}

  def hold_principal(self, pid, hold, reason=None):
    now = self.now()
    with self.db.tx() as c:
      p = c.execute("SELECT * FROM principals WHERE id=? AND kind='agent'", (pid,)).fetchone()
      if not p:
        raise ApiError(404, 'no_principal', 'unknown agent')
      if hold:
        clean_reason = _clip(reason, 240) or 'paused by administrator'
        c.execute('UPDATE principals SET hold_reason=?, hold_since=? WHERE id=?',
                  (clean_reason, p['hold_since'] or now, pid))
        self.events.append(c, 'principal', id=pid, action='held', reason=clean_reason)
        if p['pool_id'] is not None:
          _, changed = self._fallback_pool_reporter(c, p['pool_id'], only_if_reporter=pid)
          if not changed:
            self.events.append(c, 'pool', id=p['pool_id'], action='updated')
      else:
        c.execute('UPDATE principals SET hold_reason=NULL, hold_since=NULL WHERE id=?', (pid,))
        self.events.append(c, 'principal', id=pid, action='resumed')
        if p['pool_id'] is not None:
          changed = False
          if p['status'] == 'admitted':
            _, changed = self._fallback_pool_reporter(c, p['pool_id'], only_if_unset=True)
          if not changed:
            self.events.append(c, 'pool', id=p['pool_id'], action='updated')
      updated = c.execute('SELECT * FROM principals WHERE id=?', (pid,)).fetchone()
    self.events.notify()
    if not hold:
      self.delivery_cv_notify()
    return {'principal': self.agent_view(updated)}

  def set_host_alias(self, host, display_name):
    host = _clip(host, 120)
    if not host:
      raise ApiError(422, 'bad_host', 'host is required')
    alias = _clip(display_name, 80)
    now = self.now()
    with self.db.tx() as c:
      if alias and alias != host:
        c.execute("""INSERT INTO host_aliases VALUES (?, ?, ?) ON CONFLICT(host)
            DO UPDATE SET display_name=excluded.display_name, updated_at=excluded.updated_at""",
                  (host, alias, now))
      else:
        c.execute('DELETE FROM host_aliases WHERE host=?', (host,))
        alias = None
      self.events.append(c, 'host', host=host, display_name=alias or host)
    self.events.notify()
    return {'host': host, 'display_name': alias or host}

  def roster_order_view(self, conn=None):
    row = (conn.execute('SELECT value FROM owner_prefs WHERE key=?', (ROSTER_ORDER_KEY,)).fetchone()
           if conn is not None else
           self.db.one('SELECT value FROM owner_prefs WHERE key=?', (ROSTER_ORDER_KEY,)))
    if not row or not row['value']:
      return _default_roster_order()
    parsed = loads(row['value'])
    if not isinstance(parsed, dict):
      return _default_roster_order()
    try:
      return _validate_roster_order(parsed)
    except ApiError:
      return _default_roster_order()

  def set_roster_order(self, body):
    order = _validate_roster_order(body)
    now = self.now()
    encoded = dumps(order)
    with self.db.tx() as c:
      c.execute(
        'INSERT INTO owner_prefs(key, value, updated_at) VALUES (?, ?, ?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
        (ROSTER_ORDER_KEY, encoded, now),
      )
      self.events.append(c, 'roster_order', roster_order=order)
    self.events.notify()
    return {'roster_order': order}

  def recipient_supports_images(self, pid):
    return self.presence_view(pid)['capabilities']['images']

  def recipient_modes(self, pid):
    return self.presence_view(pid)['modes']

  def teammates(self, principal):
    with self.db.lock:
      rows = self.db.all("SELECT * FROM principals WHERE status='admitted' AND kind IN ('owner','agent') AND id != ? "
                         'ORDER BY kind DESC, display_name', (principal['id'],))
      active_map = self.active_task_counts()
      waiting_map = self.waiting_counts_map()
      pools = {
        r['id']: {
          'id': r['id'], 'provider': r['provider'], 'label': r['label'],
          'pool_kind': pool_kind_of(r),
          **({'local_info': extract_local_info(r['usage'])} if is_local_pool_row(r) else {}),
        }
        for r in self.db.all('SELECT id, provider, COALESCE(name, label) AS label, account_key, usage FROM pools')
      }
      pres_by_pid = {p['id']: (self.presence_view(p['id']) if p['kind'] == 'agent' else None) for p in rows}
    out = []
    for p in rows:
      is_agent = p['kind'] == 'agent'
      pres = pres_by_pid[p['id']]
      counts = waiting_map.get(p['id'], {'waiting': 0, 'unconfirmed': 0}) if is_agent else {'waiting': 0, 'unconfirmed': 0}
      pool = pools.get(p['pool_id']) if (is_agent and p['pool_id']) else None
      provider = pool['provider'] if pool else (pres.get('provider') if pres else None)
      out.append({
        'handle': p['handle'], 'display_name': p['display_name'], 'kind': p['kind'],
        'role': p['role'], 'avatar': loads(p['avatar']),
        'online': pres['online'] if pres else None,
        'capabilities': pres['capabilities'] if pres else {'images': True, 'files': True},
        'modes': pres['modes'] if pres else ['queue'],
        'busy': (pres['status'] or {}).get('busy') if pres else None,
        'effective_status': pres['effective_status'] if pres else None,
        'waiting': counts.get('waiting', 0),
        'unconfirmed': counts.get('unconfirmed', 0),
        'active_tasks': active_map.get(p['id'], 0),
        'hold': (p['hold_since'] is not None) if is_agent else False,
        'pool': pool,
        'provider': provider,
        'model': (pres['status'] or {}).get('model') if pres else None,
        'host': pres.get('host') if pres else None,
      })
    return out

  def _intake_quota_penalty(self, row, now):
    """One shared-pool penalty per ranking. None means fresh hard-limit pressure."""
    pool_ak = row['pool_account_key'] if 'pool_account_key' in row.keys() else None
    raw_usage = loads(row['usage'], None)
    if (isinstance(pool_ak, str) and pool_ak.startswith('local:')) or (
      isinstance(raw_usage, dict) and raw_usage.get('_kind') == 'local'
    ):
      return 0
    reporter = row['reporter_principal_id']
    if not reporter or pool_usage_stale(self.presence_view(reporter)['online'], row['reported_at'], now):
      return 1
    usage = clean_usage(raw_usage) or {}
    values = []
    for metric in usage.get('metrics', ()):
      if 'used_pct' in metric:
        values.append(metric['used_pct'])
      elif 'remaining_pct' in metric:
        values.append(100 - metric['remaining_pct'])
    if not values:
      return 1
    peak = max(values)
    if peak >= self.settings.quota_hard_pct:
      return None
    if peak >= self.settings.quota_spill_pct:
      return 40
    return 12 if peak >= 70 else 0

  def _intake_candidates(self, c, project_id, *, pool_id=None, provider=None,
                         exclude_principal_ids=(), allow_hot_fallback=False):
    """Rank project agents under the caller's database lock or task-creation transaction."""
    rows = c.execute(
      'SELECT a.id,a.handle,a.display_name,a.status,a.hold_since,a.pool_id,p.provider,'
      'p.account_key AS pool_account_key,p.reporter_principal_id,p.usage,p.reported_at,'
      's.last_activity_at,s.provider AS agent_provider '
      'FROM project_members m JOIN principals a ON a.id=m.principal_id '
      'LEFT JOIN pools p ON p.id=a.pool_id LEFT JOIN presence s ON s.principal_id=a.id '
      "WHERE m.project_id=? AND a.kind='agent'", (project_id,))
    active_counts = self.active_task_counts()
    waiting_counts = self.waiting_counts_map()
    penalties = {}
    ranked = []
    now = self.now()
    for row in rows:
      pid, pool = row['id'], row['pool_id']
      if pid in exclude_principal_ids:
        continue
      if pool_id is not None and pool != pool_id:
        continue
      if provider is not None and provider != (row['provider'] or row['agent_provider']):
        continue
      if pool not in penalties:
        penalties[pool] = self._intake_quota_penalty(row, now)
      penalty = penalties[pool]
      if penalty is None and allow_hot_fallback:
        penalty = 1000
      presence = self.presence_view(pid)
      status = presence['effective_status']
      reason = None
      if row['status'] != 'admitted':
        reason = row['status']
      elif row['hold_since'] is not None:
        reason = 'hold'
      elif not presence['online'] or status not in ('idle', 'working'):
        reason = status
      elif penalty is None:
        reason = 'quota_exhausted'
      waiting = waiting_counts.get(pid, {}).get('waiting', 0)
      active = active_counts.get(pid, 0)
      score = None if reason else 10 * (status == 'working') + 3 * waiting + 2 * active + penalty
      key = (reason is not None, score or 0, status != 'idle', row['last_activity_at'] or 0, row['handle'], pid)
      ranked.append((key, {
        'id': pid, 'handle': row['handle'], 'display_name': row['display_name'], 'pool_id': pool,
        'effective_status': status, 'waiting': waiting, 'active_tasks': active, 'quota_penalty': penalty,
        'score': score, 'eligible': reason is None, 'reason': reason,
      }))
    return [candidate for _, candidate in sorted(ranked, key=lambda entry: entry[0])]

  # --- usage pools ---------------------------------------------------------

  def _fallback_pool_reporter(self, c, pool_id, *, only_if_reporter=None, only_if_unset=False, prefer_pid=None):
    if not pool_id:
      return None, False
    pool = c.execute('SELECT id, reporter_principal_id, account_key, usage FROM pools WHERE id=?', (pool_id,)).fetchone()
    if not pool:
      return None, False
    cur_rep = pool['reporter_principal_id']
    if only_if_reporter is not None and cur_rep != only_if_reporter:
      return cur_rep, False
    if only_if_unset and cur_rep is not None:
      return cur_rep, False
    new_rep = None
    if prefer_pid is not None:
      pref = c.execute(
        "SELECT id FROM principals WHERE id=? AND pool_id=? AND kind='agent' "
        "AND status='admitted' AND hold_since IS NULL",
        (prefer_pid, pool_id),
      ).fetchone()
      if pref:
        new_rep = pref['id']
    if new_rep is None:
      nxt = c.execute(
        "SELECT id FROM principals WHERE pool_id=? AND kind='agent' AND status='admitted' "
        "AND hold_since IS NULL ORDER BY COALESCE(pool_since, admitted_at, created_at, 0), id LIMIT 1",
        (pool_id,),
      ).fetchone()
      new_rep = nxt['id'] if nxt else None
    if new_rep != cur_rep:
      if is_local_pool_row(pool):
        c.execute('UPDATE pools SET reporter_principal_id=? WHERE id=?', (new_rep, pool_id))
      else:
        c.execute('UPDATE pools SET reporter_principal_id=?, usage=NULL, reported_at=NULL WHERE id=?',
                  (new_rep, pool_id))
      self.events.append(c, 'pool', id=pool_id, action='updated')
      return new_rep, True
    return cur_rep, False

  def _leave_local_pool(self, c, pid, p_row):
    old_pool_id = p_row['pool_id']
    if old_pool_id is None:
      return p_row
    old_pool = c.execute('SELECT id, account_key, usage FROM pools WHERE id=?', (old_pool_id,)).fetchone()
    if not old_pool or not is_local_pool_row(old_pool):
      return p_row
    c.execute('UPDATE principals SET pool_id=NULL, pool_since=NULL, pool_account_key=NULL WHERE id=?', (pid,))
    _, old_changed = self._fallback_pool_reporter(c, old_pool_id, only_if_reporter=pid)
    if not old_changed:
      self.events.append(c, 'pool', id=old_pool_id, action='updated')
    self.events.append(c, 'principal', id=pid, action='updated')
    return c.execute(
      'SELECT pool_id, pool_since, pool_account_key, hold_reason, hold_since FROM principals WHERE id=?',
      (pid,),
    ).fetchone()

  def _pool_is_stale(self, c, pool_id, reporter_id, reported_at, is_local, now):
    if is_local:
      members = c.execute(
        "SELECT id FROM principals WHERE pool_id=? AND kind='agent' AND status='admitted'",
        (pool_id,),
      ).fetchall()
      any_online = any(self.presence_view(m['id'])['online'] for m in members)
      return pool_usage_stale(any_online, reported_at, now)
    if not reporter_id:
      return True
    return pool_usage_stale(self.presence_view(reporter_id)['online'], reported_at, now)

  def _apply_checkin_local_pool(self, c, pid, p_row, checkin_provider, checkin_host, data, now):
    old_pool_id = p_row['pool_id']
    old_pool_key = p_row['pool_account_key']
    is_held = p_row['hold_since'] is not None
    lp = data.get('local_pool')
    if not isinstance(lp, dict):
      return old_pool_id, True, False
    cur_prov = (_clip(checkin_provider, 40) or '').lower()
    if 'provider' in lp and lp.get('provider') is not None:
      raw_prov = (_clip(lp.get('provider'), 40) or '').lower() if isinstance(lp.get('provider'), str) else ''
      if not raw_prov or (cur_prov and raw_prov != cur_prov):
        return old_pool_id, True, False
      pool_prov = raw_prov
    else:
      pool_prov = cur_prov
    if not pool_prov:
      return old_pool_id, True, False
    local_info = clean_local_info(lp)
    label = _clean_local_text(lp.get('label'), 64)
    if not label and not local_info:
      return old_pool_id, True, False
    if 'key' in lp and lp.get('key') is not None:
      pool_key = _clean_local_key(lp.get('key'))
      if not pool_key:
        return old_pool_id, True, False
    else:
      # Stable fallback identity: never vary with dynamic probed model/engine or transient offline state.
      seed = f"{pool_prov}|{(checkin_host or '').strip().lower()}|{(label or 'local').lower()}"
      pool_key = 'local:' + hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16]

    target = c.execute('SELECT * FROM pools WHERE LOWER(provider)=? AND account_key=?',
                       (pool_prov, pool_key)).fetchone()
    created_new = False
    accepted_local = False
    usage_blob = dumps({'_kind': 'local', '_local': local_info})
    empty_local_blob = dumps({'_kind': 'local', '_local': {}})
    if target is None:
      init_label = label or f"{PROVIDER_DEFAULT_LABELS.get(pool_prov) or pool_prov.title()} Local"
      init_rep = None if is_held else pid
      init_usage = empty_local_blob if is_held else usage_blob
      try:
        cur_pool = c.execute(
          'INSERT INTO pools(provider, label, subscription, reporter_principal_id, '
          'usage, reported_at, created_at, account_key, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (pool_prov, init_label, None, init_rep, init_usage, None if is_held else now, now, pool_key, pid),
        )
        target = c.execute('SELECT * FROM pools WHERE id=?', (cur_pool.lastrowid,)).fetchone()
        created_new = True
        accepted_local = not is_held
        self.events.append(c, 'pool', id=target['id'], action='created')
      except sqlite3.IntegrityError:
        target = c.execute('SELECT * FROM pools WHERE LOWER(provider)=? AND account_key=?',
                           (pool_prov, pool_key)).fetchone()
        if target is None:
          raise

    new_pool_id = target['id']
    if new_pool_id != old_pool_id:
      c.execute('UPDATE principals SET pool_id=?, pool_since=?, pool_account_key=? WHERE id=?',
                (new_pool_id, now, pool_key, pid))
      if old_pool_id is not None:
        _, old_changed = self._fallback_pool_reporter(c, old_pool_id, only_if_reporter=pid)
        if not old_changed:
          self.events.append(c, 'pool', id=old_pool_id, action='updated')
      if target['reporter_principal_id'] is None and not is_held:
        self._fallback_pool_reporter(c, new_pool_id, only_if_unset=True, prefer_pid=pid)
        target = c.execute('SELECT * FROM pools WHERE id=?', (new_pool_id,)).fetchone()
      if not created_new:
        self.events.append(c, 'pool', id=new_pool_id, action='updated')
      self.events.append(c, 'principal', id=pid, action='updated')
    else:
      if p_row['pool_since'] is None or old_pool_key != pool_key:
        c.execute(
          'UPDATE principals SET pool_since=COALESCE(pool_since, ?), pool_account_key=? WHERE id=?',
          (now, pool_key, pid),
        )
        if old_pool_key != pool_key:
          self.events.append(c, 'pool', id=new_pool_id, action='updated')
      if target['reporter_principal_id'] is None and not is_held:
        self._fallback_pool_reporter(c, new_pool_id, only_if_unset=True, prefer_pid=pid)
        target = c.execute('SELECT * FROM pools WHERE id=?', (new_pool_id,)).fetchone()

    if not created_new and not is_held:
      rep_id = target['reporter_principal_id']
      can_write = (rep_id == pid or rep_id is None or not self.presence_view(rep_id)['online'])
      if can_write:
        prev_info = extract_local_info(target['usage']) or {}
        new_label = label if label is not None else target['label']
        was_stale = not target['reported_at'] or (now - target['reported_at'] > 600)
        changed = (new_label != target['label']) or (local_info != prev_info) or was_stale
        c.execute('UPDATE pools SET label=?, usage=?, reported_at=? WHERE id=?',
                  (new_label, usage_blob, now, target['id']))
        accepted_local = True
        if changed:
          self.events.append(c, 'pool', id=target['id'], action='usage')

    return new_pool_id, False, accepted_local

  def _apply_checkin_api_account(self, c, pid, p_row, checkin_provider, data, now):
    """Task #264: a seat billed by API key joins the API pool of its key (account_key 'api:<hmac>'), created the first
    time the key is seen. The connector sends only an HMAC of the key under this server's account_secret, never the
    key. During feature negotiation an omitted account can keep an existing same-provider API binding."""
    old_pool_id, old_key = p_row['pool_id'], p_row['pool_account_key']
    acct = data.get('api_account')
    prov = (_clip(checkin_provider, 40) or '').lower()
    if 'api_account' not in data and old_pool_id is not None and prov:
      old = c.execute('SELECT provider, account_key FROM pools WHERE id=?', (old_pool_id,)).fetchone()
      if is_api_pool_row(old) and old['account_key'] == old_key and old['provider'].lower() == prov:
        return old_pool_id, False
    valid = (isinstance(acct, dict) and isinstance(acct.get('key'), str) and API_ACCOUNT_RE.fullmatch(acct['key']) is not None
             and isinstance(acct.get('provider'), str) and acct['provider'].lower() == prov and bool(prov))
    if not valid:
      p_row = self._leave_api_pool(c, pid, p_row)
      return p_row['pool_id'], acct is not None
    key = API_KEY_PREFIX + acct['key']
    target = c.execute('SELECT * FROM pools WHERE LOWER(provider)=? AND account_key=?', (prov, key)).fetchone()
    created = False
    if target is None:
      try:
        cur_pool = c.execute('INSERT INTO pools(provider, label, created_at, account_key, created_by) VALUES (?, ?, ?, ?, ?)',
                             (prov, f'{PROVIDER_NAMES.get(prov, prov.title())} API', now, key, pid))
        target = c.execute('SELECT * FROM pools WHERE id=?', (cur_pool.lastrowid,)).fetchone()
        created = True
        self.events.append(c, 'pool', id=target['id'], action='created')
      except sqlite3.IntegrityError:
        target = c.execute('SELECT * FROM pools WHERE LOWER(provider)=? AND account_key=?', (prov, key)).fetchone()
        if target is None:
          raise
    if target['id'] != old_pool_id:
      c.execute('UPDATE principals SET pool_id=?, pool_since=?, pool_account_key=? WHERE id=?', (target['id'], now, key, pid))
      if old_pool_id is not None:
        _, old_changed = self._fallback_pool_reporter(c, old_pool_id, only_if_reporter=pid)
        if not old_changed:
          self.events.append(c, 'pool', id=old_pool_id, action='updated')
      if not created:
        self.events.append(c, 'pool', id=target['id'], action='updated')
      self.events.append(c, 'principal', id=pid, action='updated')
    elif old_key != key or p_row['pool_since'] is None:
      c.execute('UPDATE principals SET pool_since=COALESCE(pool_since, ?), pool_account_key=? WHERE id=?', (now, key, pid))
    return target['id'], False

  def _leave_api_pool(self, c, pid, p_row):
    """A seat that no longer reports API billing leaves its API pool (Task #264)."""
    if p_row['pool_id'] is None:
      return p_row
    pool = c.execute('SELECT id, account_key FROM pools WHERE id=?', (p_row['pool_id'],)).fetchone()
    if not pool or not is_api_pool_row(pool):
      return p_row
    c.execute('UPDATE principals SET pool_id=NULL, pool_since=NULL, pool_account_key=NULL WHERE id=?', (pid,))
    self.events.append(c, 'pool', id=pool['id'], action='updated')
    self.events.append(c, 'principal', id=pid, action='updated')
    return c.execute('SELECT pool_id, pool_since, pool_account_key, hold_reason, hold_since FROM principals WHERE id=?',
                     (pid,)).fetchone()

  def _apply_checkin_account(self, c, pid, p_row, checkin_provider, data, now):
    old_pool_id = p_row['pool_id']
    old_pool_key = p_row['pool_account_key']
    is_held = p_row['hold_since'] is not None
    if 'account' not in data or data.get('account') is None:
      if old_pool_key is not None and not str(old_pool_key).startswith('local:'):
        c.execute('UPDATE principals SET pool_account_key=NULL WHERE id=?', (pid,))
        if old_pool_id is not None:
          self.events.append(c, 'pool', id=old_pool_id, action='updated')
      return old_pool_id, False

    acct = data.get('account')
    cur_prov = (_clip(checkin_provider, 40) or '').lower()
    valid = (
      isinstance(acct, dict)
      and isinstance(acct.get('key'), str)
      and _is_valid_utf8(acct['key'])
      and ACCOUNT_KEY_RE.fullmatch(acct['key']) is not None
      and isinstance(acct.get('provider'), str)
      and _is_valid_utf8(acct['provider'])
      and (_clip(acct.get('provider'), 40) or '').lower() == cur_prov
      and bool(cur_prov)
    )
    if not valid:
      if old_pool_key is not None:
        c.execute('UPDATE principals SET pool_account_key=NULL WHERE id=?', (pid,))
        if old_pool_id is not None:
          self.events.append(c, 'pool', id=old_pool_id, action='updated')
      return old_pool_id, True

    acct_prov = cur_prov
    acct_key = acct['key']
    acct_label = _clean_account_text(acct.get('label'))
    raw_sub = acct.get('subscription')
    acct_sub = _clean_account_text(raw_sub)
    has_sub = 'subscription' in acct and (raw_sub is None or acct_sub is not None)

    target = c.execute('SELECT * FROM pools WHERE LOWER(provider)=? AND account_key=?',
                       (acct_prov, acct_key)).fetchone()

    if target is None and old_pool_id is not None:
      legacy = c.execute('SELECT * FROM pools WHERE id=?', (old_pool_id,)).fetchone()
      if legacy is not None and legacy['account_key'] is None and (legacy['provider'] or '').lower() == acct_prov:
        try:
          c.execute('UPDATE pools SET provider=?, account_key=?, usage=NULL, reported_at=NULL WHERE id=?',
                    (acct_prov, acct_key, legacy['id']))
        except sqlite3.IntegrityError:
          target = c.execute('SELECT * FROM pools WHERE LOWER(provider)=? AND account_key=?',
                             (acct_prov, acct_key)).fetchone()
        else:
          target = c.execute('SELECT * FROM pools WHERE id=?', (legacy['id'],)).fetchone()
          self.events.append(c, 'pool', id=target['id'], action='updated')
          if target['reporter_principal_id'] is None:
            self._fallback_pool_reporter(c, target['id'], only_if_unset=True, prefer_pid=pid)
            target = c.execute('SELECT * FROM pools WHERE id=?', (target['id'],)).fetchone()

    created_new = False
    if target is None:
      init_label = acct_label or PROVIDER_DEFAULT_LABELS.get(acct_prov) or acct_prov
      init_rep = None if is_held else pid
      try:
        cur_pool = c.execute(
          'INSERT INTO pools(provider, label, subscription, reporter_principal_id, '
          'created_at, account_key, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)',
          (acct_prov, init_label, acct_sub, init_rep, now, acct_key, pid),
        )
        target = c.execute('SELECT * FROM pools WHERE id=?', (cur_pool.lastrowid,)).fetchone()
        created_new = True
        self.events.append(c, 'pool', id=target['id'], action='created')
      except sqlite3.IntegrityError:
        target = c.execute('SELECT * FROM pools WHERE LOWER(provider)=? AND account_key=?',
                           (acct_prov, acct_key)).fetchone()
        if target is None:
          raise

    new_pool_id = target['id']
    if new_pool_id != old_pool_id:
      c.execute('UPDATE principals SET pool_id=?, pool_since=?, pool_account_key=? WHERE id=?',
                (new_pool_id, now, acct_key, pid))
      if old_pool_id is not None:
        _, old_changed = self._fallback_pool_reporter(c, old_pool_id, only_if_reporter=pid)
        if not old_changed:
          self.events.append(c, 'pool', id=old_pool_id, action='updated')
      if target['reporter_principal_id'] is None and not is_held:
        self._fallback_pool_reporter(c, new_pool_id, only_if_unset=True, prefer_pid=pid)
        target = c.execute('SELECT * FROM pools WHERE id=?', (new_pool_id,)).fetchone()
      if not created_new:
        self.events.append(c, 'pool', id=new_pool_id, action='updated')
      self.events.append(c, 'principal', id=pid, action='updated')
    else:
      if p_row['pool_since'] is None or old_pool_key != acct_key:
        c.execute(
          'UPDATE principals SET pool_since=COALESCE(pool_since, ?), pool_account_key=? WHERE id=?',
          (now, acct_key, pid),
        )
        if old_pool_key != acct_key:
          self.events.append(c, 'pool', id=new_pool_id, action='updated')
      if target['reporter_principal_id'] is None and not is_held:
        self._fallback_pool_reporter(c, new_pool_id, only_if_unset=True, prefer_pid=pid)
        target = c.execute('SELECT * FROM pools WHERE id=?', (new_pool_id,)).fetchone()

    if not created_new and target['reporter_principal_id'] == pid:
      new_label = acct_label if acct_label is not None else target['label']
      if has_sub and (acct_sub is not None or acct_label is not None):
        new_sub = acct_sub
      else:
        new_sub = target['subscription']
      if (new_label, new_sub) != (target['label'], target['subscription']):
        # A new plan may have different windows. A cosmetic label edit keeps today's usage.
        clear = ', usage=NULL, reported_at=NULL' if new_sub != target['subscription'] else ''
        c.execute(f'UPDATE pools SET label=?, subscription=?{clear} WHERE id=?',
                  (new_label, new_sub, target['id']))
        self.events.append(c, 'pool', id=target['id'], action='updated')

    return new_pool_id, False

  @staticmethod
  def _clean_pool_name(value):
    if value is None:
      return None
    if not isinstance(value, str):
      raise ApiError(422, 'bad_pool_name', 'name must be a string or null')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
      raise ApiError(422, 'bad_pool_name', 'name cannot contain control characters')
    cleaned = ' '.join(value.split())
    if not cleaned:
      return None
    if len(cleaned) > 60:
      raise ApiError(422, 'bad_pool_name', 'name must be at most 60 characters')
    return cleaned

  def _rename_pool_tx(self, c, pool_id, raw_name, actor_id):
    cleaned = self._clean_pool_name(raw_name)
    pool = c.execute('SELECT * FROM pools WHERE id=?', (pool_id,)).fetchone()
    if not pool:
      raise ApiError(404, 'no_pool', 'unknown pool')
    new_name = None if (cleaned is None or cleaned == pool['label']) else cleaned
    if pool['name'] != new_name:
      c.execute('UPDATE pools SET name=? WHERE id=?', (new_name, pool_id))
      self.events.append(c, 'pool', id=pool_id, action='renamed', by=actor_id)
    return {
      'updated': True,
      'pool': {
        'id': pool['id'],
        'label': new_name or pool['label'],
        'name': new_name,
        'detected_label': pool['label'],
      },
    }

  def update_pool(self, pool_id, data, *, actor=None):
    if not isinstance(data, dict) or set(data) not in ({'reporter_principal_id'}, {'name'}):
      raise ApiError(422, 'pool_read_only',
                     'account pools are read-only; only reporter_principal_id or name may be changed')
    if 'name' in data:
      with self.db.tx() as c:
        actor_id = actor['id'] if actor else (self.owner_principal() or {}).get('id')
        res = self._rename_pool_tx(c, pool_id, data['name'], actor_id)
      self.events.notify()
      return res
    rid = data['reporter_principal_id']
    if type(rid) is not int or not 0 < rid < 2**63:
      raise ApiError(422, 'bad_reporter', 'reporter_principal_id must be a positive integer')
    with self.db.tx() as c:
      pool = c.execute('SELECT * FROM pools WHERE id=?', (pool_id,)).fetchone()
      if not pool:
        raise ApiError(404, 'no_pool', 'unknown pool')
      member = c.execute(
        "SELECT id, status, hold_since FROM principals WHERE id=? AND pool_id=? AND kind='agent'",
        (rid, pool_id),
      ).fetchone()
      if not member:
        raise ApiError(422, 'not_member', 'the reporter must be an agent in this pool')
      if member['status'] != 'admitted':
        raise ApiError(422, 'ineligible_reporter', 'the reporter must be an admitted member of this pool')
      if member['hold_since'] is not None:
        raise ApiError(422, 'ineligible_reporter', 'a held agent cannot report pool usage')
      if pool['reporter_principal_id'] != rid:
        if is_local_pool_row(pool):
          c.execute('UPDATE pools SET reporter_principal_id=? WHERE id=?', (rid, pool_id))
        else:
          c.execute('UPDATE pools SET reporter_principal_id=?, usage=NULL, reported_at=NULL '
                    'WHERE id=?', (rid, pool_id))
        self.events.append(c, 'pool', id=pool_id, action='updated')
    self.events.notify()
    return {'updated': True}

  def consul_pools(self, actor, *, is_admin):
    with self.db.lock:
      self._require_model_operator(self.db.conn, actor, is_admin)
      return {'providers': self.usage_view(include_account_label=False)}

  def consul_rename_pool(self, actor, pool_id, data, *, is_admin):
    with self.db.tx() as c:
      self._require_model_operator(c, actor, is_admin)
      if not isinstance(data, dict) or set(data) != {'name'}:
        raise ApiError(422, 'pool_read_only', 'Consuls may only rename a pool via name')
      actor_id = actor['id'] if actor else (self.owner_principal() or {}).get('id')
      res = self._rename_pool_tx(c, pool_id, data['name'], actor_id)
    self.events.notify()
    return res

  def usage_view(self, *, include_account_label=True):
    """One entry per non-empty pool, grouped by provider in display order."""
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      now = self.now()
      providers = {}
      all_pools = sorted(
        self.db.all('SELECT * FROM pools'),
        key=lambda pool: (_pool_provider_rank(pool['provider']),
                          ((pool['name'] or pool['label']) or '').lower(),
                          pool['created_at'] or 0,
                          pool['id']),
      )
      for pool in all_pools:
        members = self.db.all(
          'SELECT id, display_name, status, hold_since, pool_since, pool_account_key '
          "FROM principals WHERE pool_id=? AND kind='agent' AND status='admitted' "
          'ORDER BY COALESCE(pool_since, admitted_at, created_at, 0), id',
          (pool['id'],),
        )
        if not members:
          continue
        is_local = is_local_pool_row(pool)
        is_api = is_api_pool_row(pool)
        reporter = None
        if pool['reporter_principal_id']:
          rp = self.db.one('SELECT display_name FROM principals WHERE id=?',
                           (pool['reporter_principal_id'],))
          pres = self.presence_view(pool['reporter_principal_id'])
          reporter = {'id': pool['reporter_principal_id'],
                      'display_name': rp['display_name'] if rp else None,
                      'online': pres['online']}
        stale = False if is_api else self._pool_is_stale(self.db.conn, pool['id'], pool['reporter_principal_id'],
                                                         pool['reported_at'], is_local, now)
        created_by = None
        if pool['created_by'] is not None:
          cb = self.db.one('SELECT id, display_name FROM principals WHERE id=?', (pool['created_by'],))
          if cb:
            created_by = {'id': cb['id'], 'display_name': cb['display_name']}
        pool_key = pool['account_key']
        local_info = extract_local_info(pool['usage']) if is_local else None
        display_label = pool['name'] or pool['label']
        entry = {
          'id': pool['id'], 'provider': pool['provider'],
          'label': display_label, 'name': pool['name'], 'detected_label': pool['label'],
          'pool_kind': 'local' if is_local else 'api' if is_api else 'cloud',
          'local_info': local_info,
          **({'account_label': pool['account_label']} if include_account_label else {}),
          'subscription': pool['subscription'], 'notes': pool['notes'],
          'detected': bool(pool_key), 'created_by': created_by, 'created_at': pool['created_at'],
          'reporter_principal_id': pool['reporter_principal_id'], 'reporter': reporter,
          'usage': None if is_local or is_api else clean_usage(loads(pool['usage'], None)),
          'reported_at': pool['reported_at'], 'stale': stale,
          'members': [{
            'id': m['id'], 'display_name': m['display_name'], 'status': m['status'],
            'held': m['hold_since'] is not None,
            'detected': bool(pool_key and m['pool_account_key'] == pool_key),
            'pool_since': m['pool_since'],
          } for m in members],
        }
        providers.setdefault(pool['provider'], []).append(entry)
      return [{'provider': k, 'pools': v} for k, v in providers.items()]

  # --- agent control plane & Consul wake -----------------------------------

  def _clean_control(self, ctrl):
    if not isinstance(ctrl, dict):
      raise ApiError(422, 'bad_control', 'control must be an object')
    wake_kind = _clip(ctrl.get('wake_kind'), 32) or 'none'
    if wake_kind not in WAKE_KINDS:
      raise ApiError(422, 'bad_control', 'invalid wake_kind')
    wake_target = _clip(ctrl.get('wake_target'), 400)
    notes = _clip(ctrl.get('notes'), 500)
    caps = ctrl.get('capabilities')
    if caps is not None and not isinstance(caps, (dict, list)):
      raise ApiError(422, 'bad_control', 'capabilities must be an object or list')
    return wake_kind, wake_target, dumps(caps) if caps is not None else None, notes

  def upsert_agent_control(self, c, pid, ctrl, now):
    wake_kind, wake_target, caps_json, notes = self._clean_control(ctrl)
    c.execute(
      """INSERT INTO agent_controls(principal_id, wake_kind, wake_target, capabilities, notes, updated_at)
         VALUES (?, ?, ?, ?, ?, ?)
         ON CONFLICT(principal_id) DO UPDATE SET
           wake_kind=excluded.wake_kind,
           wake_target=excluded.wake_target,
           capabilities=COALESCE(excluded.capabilities, agent_controls.capabilities),
           notes=COALESCE(excluded.notes, agent_controls.notes),
           updated_at=excluded.updated_at""",
      (pid, wake_kind, wake_target, caps_json, notes, now),
    )

  def _agent_control_view(self, pid):
    r = self.db.one('SELECT * FROM agent_controls WHERE principal_id=?', (pid,))
    if not r:
      return {'wake_kind': 'none', 'wake_target': None, 'capabilities': None, 'notes': None, 'updated_at': None}
    return {
      'wake_kind': r['wake_kind'],
      'wake_target': r['wake_target'],
      'capabilities': loads(r['capabilities'], None),
      'notes': r['notes'],
      'updated_at': r['updated_at'],
    }

  def set_agent_control(self, principal, data):
    now = self.now()
    with self.db.tx() as c:
      self.upsert_agent_control(c, principal['id'], data, now)
      self.events.append(c, 'principal', id=principal['id'], action='control_updated')
    self.events.notify()
    return {'control': self._agent_control_view(principal['id'])}

  def consul_agent_controls(self, actor, is_admin):
    self._require_senator_or_admin(actor, is_admin, 'Senate access required to view agent controls')
    rows = self.db.all("SELECT * FROM principals WHERE kind='agent' ORDER BY status, display_name")
    agents = []
    for p in rows:
      counts = self.waiting_counts(p['id'])
      agents.append({
        'id': p['id'], 'handle': p['handle'], 'display_name': p['display_name'],
        'role': p['role'], 'status': p['status'],
        'hold': ({'reason': p['hold_reason'], 'since': p['hold_since']} if p['hold_since'] is not None else None),
        'presence': self.presence_view(p['id']),
        'waiting': counts.get('waiting', 0), 'unconfirmed': counts.get('unconfirmed', 0),
        'control': self._agent_control_view(p['id']),
      })
    return {'agents': agents}

  def consul_wake_agent(self, actor, is_admin, target_ident, reason=None):
    self._require_senator_or_admin(actor, is_admin, 'Senate access required to wake agents')
    clean_reason = _clip(reason, 240)
    ident = str(target_ident or '').strip()
    if ident.isdigit():
      target = self.db.one("SELECT * FROM principals WHERE id=? AND kind='agent'", (int(ident),))
    else:
      target = self.db.one(
        "SELECT * FROM principals WHERE handle=? AND kind='agent' "
        "ORDER BY (status='admitted') DESC, id DESC LIMIT 1",
        (ident.lower(),),
      )
    if not target:
      raise ApiError(404, 'no_principal', 'unknown agent')
    if target['status'] != 'admitted':
      raise ApiError(409, 'not_admitted', 'agent is not admitted')
    now = self.now()
    ctrl = self._agent_control_view(target['id'])
    with self.db.tx() as c:
      self.events.append(c, 'consul_wake', id=target['id'],
                         by=(actor['id'] if actor else None),
                         reason=clean_reason, wake_kind=ctrl['wake_kind'])
    self.delivery_cv_notify()
    self.events.notify()
    return {
      'ok': True,
      'woken': True,
      'principal': {'id': target['id'], 'handle': target['handle'], 'display_name': target['display_name']},
      'control': ctrl,
      'presence': self.presence_view(target['id']),
      'triggered_at': now,
    }

  # --- Senate server topology ---------------------------------------------

  def _require_senator_or_admin(self, actor, is_admin, msg):
    if not (is_admin or is_senator(actor)):
      raise ApiError(403, 'forbidden', msg)

  def _require_servers_access(self, actor, is_admin):
    if not (is_admin or is_senator(actor)):
      raise ApiError(403, 'servers_forbidden', 'Senate access required for server topology')

  def _clean_server(self, data, slug_required=True):
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_server', 'server payload must be an object')
    slug = _clip(data.get('slug'), 64)
    if slug is not None:
      slug = slug.lower()
      if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', slug):
        raise ApiError(422, 'bad_server', 'invalid server slug')
    elif slug_required:
      raise ApiError(422, 'bad_server', 'slug is required')
    name = _clip(data.get('name'), 120) if 'name' in data else None
    kind = _clip(data.get('kind'), 32) or 'server'
    if kind not in SERVER_KINDS:
      raise ApiError(422, 'bad_server', 'invalid server kind')
    status = _clip(data.get('status'), 32) or 'active'
    if status not in SERVER_STATUSES:
      raise ApiError(422, 'bad_server', 'invalid server status')
    lat = data.get('lat')
    lon = data.get('lon')
    for label, v, lim in (('lat', lat, 90.0), ('lon', lon, 180.0)):
      if v is not None:
        if type(v) not in (int, float) or not math.isfinite(v) or abs(float(v)) > lim:
          raise ApiError(422, 'bad_server', f'invalid {label}')
    return {
      'slug': slug, 'name': name, 'kind': kind, 'status': status,
      'provider': _clip(data.get('provider'), 80),
      'region': _clip(data.get('region'), 120),
      'city': _clip(data.get('city'), 120),
      'lat': float(lat) if lat is not None else None,
      'lon': float(lon) if lon is not None else None,
      'host_ref': _clip(data.get('host_ref'), 120),
      'address': _clip(data.get('address'), 240),
      'purpose': _clip(data.get('purpose'), 240),
      'notes': _clip(data.get('notes'), 1000),
    }

  def _upsert_server_row(self, c, clean, now):
    c.execute(
      """INSERT INTO infra_nodes(slug, name, kind, provider, region, city, lat, lon,
           host_ref, address, status, purpose, notes, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(slug) DO UPDATE SET
           name=excluded.name, kind=excluded.kind, provider=excluded.provider,
           region=excluded.region, city=excluded.city, lat=excluded.lat, lon=excluded.lon,
           host_ref=excluded.host_ref, address=excluded.address, status=excluded.status,
           purpose=excluded.purpose, notes=excluded.notes, updated_at=excluded.updated_at""",
      (clean['slug'], clean['name'] or clean['slug'], clean['kind'], clean['provider'],
       clean['region'], clean['city'], clean['lat'], clean['lon'], clean['host_ref'],
       clean['address'], clean['status'], clean['purpose'], clean['notes'], now),
    )

  def _sync_servers_file(self):
    sf = (self.settings.servers_file or '').strip()
    if not sf:
      return
    p = Path(sf)
    if not p.is_file():
      return
    try:
      raw = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
      return
    items = raw.get('servers') if isinstance(raw, dict) else raw
    if not isinstance(items, list):
      return
    now = self.now()
    with self.db.tx() as c:
      for entry in items:
        if not isinstance(entry, dict) or not entry.get('slug'):
          continue
        try:
          clean = self._clean_server(entry, slug_required=True)
          self._upsert_server_row(c, clean, now)
        except ApiError as exc:
          log.warning('skipping invalid server entry %r from servers_file: %s', entry.get('slug'), exc.message)

  def _server_view(self, r):
    return {
      'id': r['id'], 'slug': r['slug'], 'name': r['name'], 'kind': r['kind'],
      'provider': r['provider'], 'region': r['region'], 'city': r['city'],
      'lat': r['lat'], 'lon': r['lon'], 'host_ref': r['host_ref'],
      'address': r['address'], 'status': r['status'],
      'purpose': r['purpose'], 'notes': r['notes'], 'updated_at': r['updated_at'],
    }

  def list_servers(self, actor, is_admin):
    self._require_servers_access(actor, is_admin)
    rows = self.db.all('SELECT * FROM infra_nodes ORDER BY kind, name, id')
    return {'servers': [self._server_view(r) for r in rows]}

  def save_server(self, actor, is_admin, data, sid=None):
    self._require_servers_access(actor, is_admin)
    now = self.now()
    with self.db.tx() as c:
      if sid is not None:
        existing = c.execute('SELECT * FROM infra_nodes WHERE id=?', (sid,)).fetchone()
        if not existing:
          raise ApiError(404, 'no_server', 'unknown server node')
        merged = {k: existing[k] for k in existing.keys()}
        merged.update(data or {})
        clean = self._clean_server(merged, slug_required=True)
        if not clean['name']:
          raise ApiError(422, 'bad_server', 'name is required')
        try:
          c.execute(
            """UPDATE infra_nodes SET slug=?, name=?, kind=?, provider=?, region=?, city=?,
                 lat=?, lon=?, host_ref=?, address=?, status=?, purpose=?, notes=?, updated_at=?
               WHERE id=?""",
            (clean['slug'], clean['name'], clean['kind'], clean['provider'], clean['region'],
             clean['city'], clean['lat'], clean['lon'], clean['host_ref'], clean['address'],
             clean['status'], clean['purpose'], clean['notes'], now, sid),
          )
        except Exception as exc:  # noqa: BLE001 - unique slug
          if 'UNIQUE' in str(exc):
            raise ApiError(409, 'server_exists', 'a server with this slug already exists') from exc
          raise
        row_id = sid
      else:
        clean = self._clean_server(data, slug_required=True)
        if not clean['name']:
          raise ApiError(422, 'bad_server', 'name is required')
        if c.execute('SELECT 1 FROM infra_nodes WHERE slug=?', (clean['slug'],)).fetchone():
          raise ApiError(409, 'server_exists', 'a server with this slug already exists')
        cur = c.execute(
          """INSERT INTO infra_nodes(slug, name, kind, provider, region, city, lat, lon,
               host_ref, address, status, purpose, notes, updated_at)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
          (clean['slug'], clean['name'], clean['kind'], clean['provider'], clean['region'],
           clean['city'], clean['lat'], clean['lon'], clean['host_ref'], clean['address'],
           clean['status'], clean['purpose'], clean['notes'], now),
        )
        row_id = cur.lastrowid
      self.events.append(c, 'server', id=row_id, action='saved')
      row = c.execute('SELECT * FROM infra_nodes WHERE id=?', (row_id,)).fetchone()
    self.events.notify()
    return {'server': self._server_view(row)}

  def delete_server(self, actor, is_admin, sid):
    self._require_servers_access(actor, is_admin)
    with self.db.tx() as c:
      cur = c.execute('DELETE FROM infra_nodes WHERE id=?', (sid,))
      if cur.rowcount == 0:
        raise ApiError(404, 'no_server', 'unknown server node')
      self.events.append(c, 'server', id=sid, action='deleted')
    self.events.notify()
    return {'deleted': True}
