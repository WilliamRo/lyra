# =============================================================================
# host_config.py: Read-only Legatus host.json snapshot validation, storage,
# and Owner-only projection (Task #369, Schema v53).
# Self-reported telemetry only — never used for server authorization.
# =============================================================================

import hashlib
import json
import re

FORMAT_VERSION = 1
MAX_SNAPSHOT_BYTES = 4096

FINGERPRINT_RE = re.compile(r'^[0-9a-f]{8}$', re.ASCII)
CLI_VERSION_RE = re.compile(r'^\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.+-]*)?$', re.ASCII)

INVALID_REASONS = frozenset({'oversized', 'bad_format', 'bad_version', 'bad_schema', 'bad_fingerprint'})
VALID_SOURCES = frozenset({'session', 'host', 'provider', 'default'})
VALID_GUEST_POLICY_SOURCES = frozenset({'host', 'default'})
VALID_POLICIES = frozenset({'deny_all', 'read_only', 'workspace_write', 'allow_all', 'full_access'})
VALID_GUEST_POLICIES = frozenset({'deny_all', 'read_only', 'workspace_write', 'allow_all'})
VALID_EFFECTIVE_GUEST = frozenset({'deny_all', 'read_only'})
VALID_PROVIDER_KINDS = frozenset({'acp', 'codex', 'claude', 'openai_local', 'Unknown'})
VALID_GUEST_BACKENDS = frozenset({'claude', 'openai_local', 'none'})
VALID_RESTART_MODES = frozenset({'service', 'stage_only'})
VALID_EFFORTS = frozenset({'Off', 'Default', 'On', 'Minimal', 'Low', 'Medium', 'High', 'XHigh', 'Max'})
VALID_SENDERS = frozenset({'owner', 'agent'})

RECOGNIZED_PROVIDERS = frozenset({
  'anthropic', 'openai', 'google', 'xai', 'moonshot', 'deepseek', 'qwen', 'meta',
  'local', 'mistral', 'cohere', 'groq', 'together', 'fireworks', 'openrouter',
  'ollama', 'lmstudio', 'vllm', 'mlx',
})

RECOGNIZED_COMMAND_BASENAMES = frozenset({
  'claude', 'codex', 'agy', 'antigravity', 'gemini', 'grok', 'kimi', 'kimi-code',
  'qwen', 'qwen-code', 'deepseek-harness-acp', 'deepseek-harness', 'dsh',
  'opencode', 'goose', 'aider', 'node', 'bun', 'deno', 'npx',
  'python', 'python3', 'py', 'uv', 'uvx',
})

_RECOGNIZED_MODEL_ALIASES = frozenset({
  'opus', 'sonnet', 'haiku', 'fable', 'mythos', 'default', 'auto', 'neon', 'hydrogen',
  'kimi-for-coding', 'command-r', 'command-r-plus', 'command-a',
})
_MODEL_FAMILY_WITH_VERSION_RE = re.compile(
  r'^(?:o[134]|(?:qwen|llama|gemma|phi|glm|gpt|grok)\d{1,2}(?:\.\d{1,2})?)$',
  re.ASCII,
)
_MODEL_FAMILY_RE = re.compile(
  r'^(?:claude|gpt|codex|gemini|grok|kimi|moonshot|deepseek|qwen|llama|'
  r'mistral|mixtral|gemma|phi|glm|minimax|command|neon|hydrogen)$',
  re.ASCII,
)
_MODEL_NUMERIC_TOKEN_RE = re.compile(
  r'^(?:\d{1,2}(?:\.\d{1,2}){0,2}|20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|'
  r'20\d{2}|(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|(?:2[3-9]|3\d)(?:0[1-9]|1[0-2])|'
  r'4o|(?:v|k|r|m)\d{1,2}(?:\.\d{1,2})?|(?:\d{1,2}x)?\d{1,3}(?:\.\d)?b|'
  r'a\d{1,3}(?:\.\d)?b|(?:\d{1,3}k|1m|2m))$',
  re.ASCII,
)
_RECOGNIZED_MODEL_VARIANTS = frozenset({
  'opus', 'sonnet', 'haiku', 'fable', 'mythos', 'codex', 'mini', 'nano', 'lite', 'flash',
  'pro', 'turbo', 'max', 'ultra', 'plus', 'oss', 'spark', 'sol', 'astra', 'neon', 'hydrogen',
  'build', 'fast', 'code', 'coder', 'coding', 'chat', 'instruct', 'reasoner', 'reasoning',
  'thinking', 'think', 'preview', 'latest', 'exp', 'experimental', 'minimal', 'low', 'medium',
  'high', 'xhigh', 'large', 'small', 'tiny', 'base', 'air', 'next', 'it', 'pt', 'vl', 'omni',
  'vision', 'audio', 'realtime', 'search', 'transcribe', 'tts', 'image', 'distill', 'scout',
  'maverick', 'nemo', 'saba', 'fp8', 'fp16', 'bf16', 'int4', 'int8', 'awq', 'gptq', 'nvfp4',
  'mxfp4',
})

_TOP_KEYS = frozenset({
  'format_version', 'loaded_at', 'changed_since_load', 'policies', 'effective_permissions',
  'guest_isolation', 'runtime', 'operations', 'workspace', 'fingerprint', 'host_fingerprint',
})
_TOP_KEYS_WITH_SHARED = _TOP_KEYS | frozenset({'host_shared'})
_HOST_SHARED_KEYS = frozenset({
  'permission_policy', 'teammate_policy', 'guest_policy',
  'teammate_unrestricted', 'full_access_senders',
  'auto_upgrade_enabled', 'restart_mode',
  'max_turn_seconds', 'guardrail_enabled',
  'drain_seconds', 'compact_timeout_seconds', 'auto_compact_min_turns',
  'watchdog_triage', 'watchdog_triage_seconds', 'watchdog_triage_timeout_seconds',
  'watchdog_silence', 'watchdog_silence_alert_seconds', 'watchdog_silence_cancel_seconds',
  'coalesce_limit', 'report_local_activity', 'workspaces_count',
})
_POLICY_KEYS = frozenset({
  'permission_policy', 'teammate_policy', 'guest_policy', 'allow_bypass',
  'teammate_unrestricted', 'shell_tool', 'full_access_senders',
})
_POLICY_ENTRY_KEYS = frozenset({'value', 'source'})
_EFFECTIVE_KEYS = frozenset({'owner', 'agent', 'system', 'guest'})
_GUEST_ISOLATION_KEYS = frozenset({
  'guest_turns', 'guest_tool_mode', 'guest_backend', 'guest_widget_actions',
  'guest_quarantined', 'enforces_read_permission',
})
_RUNTIME_KEYS = frozenset({
  'provider', 'provider_kind', 'command_basename', 'cli_version', 'model', 'effort', 'attached',
})
_OPERATIONS_KEYS = frozenset({
  'auto_upgrade_enabled', 'restart_mode', 'max_turn_seconds', 'request_timeout_seconds',
  'guardrail_enabled', 'auto_compact_pct',
})
_WORKSPACE_KEYS = frozenset({
  'configured', 'shared', 'protected_dirs_count', 'allowed_read_roots_count',
})


def _canonical_bytes(data):
  return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('utf-8')


def _short_fingerprint(data):
  return hashlib.sha256(_canonical_bytes(data)).hexdigest()[:8]


def _is_fingerprint(value):
  return isinstance(value, str) and bool(FINGERPRINT_RE.fullmatch(value))


def _is_valid_provider(value):
  return isinstance(value, str) and (value in RECOGNIZED_PROVIDERS or value in ('Custom', 'Unknown'))


def _is_valid_command_basename(value):
  if value is None:
    return True
  return isinstance(value, str) and (value in RECOGNIZED_COMMAND_BASENAMES or value == 'Custom')


def _is_valid_model(value):
  if not isinstance(value, str):
    return False
  if value in ('Unknown', 'Custom'):
    return True
  if (not value or value != value.strip() or len(value) > 64 or not value.isascii() or not value.isprintable()
      or '/' in value or '\\' in value or '@' in value or ':' in value or '..' in value
      or any(ch.isspace() for ch in value)):
    return False
  lower = value.lower()
  if lower in _RECOGNIZED_MODEL_ALIASES:
    return True
  tokens = re.split(r'[-_]', lower)
  if not tokens or len(tokens) > 8 or any(not tok for tok in tokens):
    return False
  head, tail = tokens[0], tokens[1:]
  if not (_MODEL_FAMILY_WITH_VERSION_RE.fullmatch(head) or (_MODEL_FAMILY_RE.fullmatch(head) and tail)):
    return False
  return all(tok in _RECOGNIZED_MODEL_VARIANTS or _MODEL_NUMERIC_TOKEN_RE.fullmatch(tok) for tok in tail)


def _is_valid_cli_version(value):
  if value is None:
    return True
  if not isinstance(value, str):
    return False
  if (not value or value != value.strip() or value.lower() == 'unknown' or len(value) > 48
      or not value.isascii() or not value.isprintable()
      or '/' in value or '\\' in value or '@' in value or '..' in value
      or any(ch.isspace() for ch in value)):
    return False
  if value == 'openai-local-1':
    return True
  return bool(CLI_VERSION_RE.fullmatch(value))


def _in_str_set(value, allowed):
  return isinstance(value, str) and value in allowed


def _bad(reason):
  return (None, None, None, None, None, 0, reason)


def validate_host_config(raw, *, expected_fp=None, expected_host_fp=None):
  """Validate a self-reported host_config snapshot strictly against the Part B allowlist.

  Returns (clean_dict, canonical_json_str, fp, host_fp, loaded_at, changed_since_load, invalid_reason).
  """
  try:
    return _validate_host_config_inner(raw, expected_fp=expected_fp, expected_host_fp=expected_host_fp)
  except (TypeError, KeyError, AttributeError):
    return _bad('bad_schema')


def _validate_host_config_inner(raw, *, expected_fp=None, expected_host_fp=None):
  if not isinstance(raw, dict):
    return _bad('bad_format')
  try:
    encoded_raw = _canonical_bytes(raw)
  except (TypeError, ValueError):
    return _bad('bad_format')
  if len(encoded_raw) > MAX_SNAPSHOT_BYTES:
    return _bad('oversized')
  if 'format_version' not in raw:
    return _bad('bad_schema')
  fv = raw['format_version']
  if type(fv) is not int or fv != FORMAT_VERSION:
    return _bad('bad_version')
  raw_keys = set(raw.keys())
  if raw_keys != _TOP_KEYS and raw_keys != _TOP_KEYS_WITH_SHARED:
    return _bad('bad_schema')

  fp = raw['fingerprint']
  host_fp = raw['host_fingerprint']
  if not _is_fingerprint(fp) or not _is_fingerprint(host_fp):
    return _bad('bad_fingerprint')
  if expected_fp is not None and fp != expected_fp:
    return _bad('bad_fingerprint')
  if expected_host_fp is not None and host_fp != expected_host_fp:
    return _bad('bad_fingerprint')

  loaded_at = raw['loaded_at']
  changed_since_load = raw['changed_since_load']
  if type(loaded_at) is not int or not (0 <= loaded_at <= 10 ** 11):
    return _bad('bad_schema')
  if type(changed_since_load) is not bool:
    return _bad('bad_schema')

  # policies
  policies_raw = raw['policies']
  if not isinstance(policies_raw, dict) or set(policies_raw.keys()) != _POLICY_KEYS:
    return _bad('bad_schema')
  policies = {}
  for key in ('permission_policy', 'teammate_policy'):
    entry = policies_raw[key]
    if (not isinstance(entry, dict) or set(entry.keys()) != _POLICY_ENTRY_KEYS
        or not _in_str_set(entry['value'], VALID_POLICIES) or not _in_str_set(entry['source'], VALID_SOURCES)):
      return _bad('bad_schema')
    policies[key] = {'value': entry['value'], 'source': entry['source']}

  g_entry = policies_raw['guest_policy']
  if (not isinstance(g_entry, dict) or set(g_entry.keys()) != _POLICY_ENTRY_KEYS
      or not _in_str_set(g_entry['value'], VALID_GUEST_POLICIES)
      or not _in_str_set(g_entry['source'], VALID_GUEST_POLICY_SOURCES)):
    return _bad('bad_schema')
  policies['guest_policy'] = {'value': g_entry['value'], 'source': g_entry['source']}

  for key in ('allow_bypass', 'teammate_unrestricted'):
    entry = policies_raw[key]
    if (not isinstance(entry, dict) or set(entry.keys()) != _POLICY_ENTRY_KEYS
        or type(entry['value']) is not bool or not _in_str_set(entry['source'], VALID_SOURCES)):
      return _bad('bad_schema')
    policies[key] = {'value': entry['value'], 'source': entry['source']}

  sh_entry = policies_raw['shell_tool']
  if (not isinstance(sh_entry, dict) or set(sh_entry.keys()) != _POLICY_ENTRY_KEYS
      or not (sh_entry['value'] is None or type(sh_entry['value']) is bool)
      or not _in_str_set(sh_entry['source'], VALID_SOURCES)):
    return _bad('bad_schema')
  policies['shell_tool'] = {'value': sh_entry['value'], 'source': sh_entry['source']}

  fa_entry = policies_raw['full_access_senders']
  if (not isinstance(fa_entry, dict) or set(fa_entry.keys()) != _POLICY_ENTRY_KEYS
      or not _in_str_set(fa_entry['source'], VALID_SOURCES)):
    return _bad('bad_schema')
  fa_val = fa_entry['value']
  if (not isinstance(fa_val, list) or not all(isinstance(item, str) and item in VALID_SENDERS for item in fa_val)
      or len(fa_val) != len(set(fa_val))):
    return _bad('bad_schema')
  policies['full_access_senders'] = {
    'value': [kind for kind in ('owner', 'agent') if kind in fa_val],
    'source': fa_entry['source'],
  }

  # effective_permissions
  eff_raw = raw['effective_permissions']
  if not isinstance(eff_raw, dict) or set(eff_raw.keys()) != _EFFECTIVE_KEYS:
    return _bad('bad_schema')
  if (not _in_str_set(eff_raw['owner'], VALID_POLICIES)
      or not _in_str_set(eff_raw['agent'], VALID_POLICIES)
      or not _in_str_set(eff_raw['system'], VALID_GUEST_POLICIES)
      or not _in_str_set(eff_raw['guest'], VALID_EFFECTIVE_GUEST)):
    return _bad('bad_schema')
  effective_permissions = {k: eff_raw[k] for k in ('owner', 'agent', 'system', 'guest')}

  # guest_isolation
  gi_raw = raw['guest_isolation']
  if not isinstance(gi_raw, dict) or set(gi_raw.keys()) != _GUEST_ISOLATION_KEYS:
    return _bad('bad_schema')
  if (not (isinstance(gi_raw['guest_tool_mode'], str) and gi_raw['guest_tool_mode'] == 'none')
      or not _in_str_set(gi_raw['guest_backend'], VALID_GUEST_BACKENDS)):
    return _bad('bad_schema')
  for key in ('guest_turns', 'guest_widget_actions', 'guest_quarantined', 'enforces_read_permission'):
    if type(gi_raw[key]) is not bool:
      return _bad('bad_schema')
  guest_isolation = {
    'guest_turns': gi_raw['guest_turns'],
    'guest_tool_mode': 'none',
    'guest_backend': gi_raw['guest_backend'],
    'guest_widget_actions': gi_raw['guest_widget_actions'],
    'guest_quarantined': gi_raw['guest_quarantined'],
    'enforces_read_permission': gi_raw['enforces_read_permission'],
  }

  # runtime
  rt_raw = raw['runtime']
  if not isinstance(rt_raw, dict) or set(rt_raw.keys()) != _RUNTIME_KEYS:
    return _bad('bad_schema')
  if (not _is_valid_provider(rt_raw['provider'])
      or not _in_str_set(rt_raw['provider_kind'], VALID_PROVIDER_KINDS)
      or not _is_valid_command_basename(rt_raw['command_basename'])
      or not _is_valid_cli_version(rt_raw['cli_version'])
      or not _is_valid_model(rt_raw['model'])
      or not (rt_raw['effort'] is None or _in_str_set(rt_raw['effort'], VALID_EFFORTS))
      or type(rt_raw['attached']) is not bool):
    return _bad('bad_schema')
  runtime = {
    'provider': rt_raw['provider'],
    'provider_kind': rt_raw['provider_kind'],
    'command_basename': rt_raw['command_basename'],
    'cli_version': rt_raw['cli_version'],
    'model': rt_raw['model'],
    'effort': rt_raw['effort'],
    'attached': rt_raw['attached'],
  }

  # operations
  op_raw = raw['operations']
  if not isinstance(op_raw, dict) or set(op_raw.keys()) != _OPERATIONS_KEYS:
    return _bad('bad_schema')
  max_turn = op_raw['max_turn_seconds']
  req_timeout = op_raw['request_timeout_seconds']
  compact_pct = op_raw['auto_compact_pct']
  if (type(op_raw['auto_upgrade_enabled']) is not bool
      or not _in_str_set(op_raw['restart_mode'], VALID_RESTART_MODES)
      or not (max_turn is None or (type(max_turn) is int and max_turn >= 60))
      or not (req_timeout is None or (type(req_timeout) is int and 30 <= req_timeout <= 1800))
      or type(op_raw['guardrail_enabled']) is not bool
      or not (compact_pct is None or (type(compact_pct) is int and 50 <= compact_pct <= 95))):
    return _bad('bad_schema')
  operations = {
    'auto_upgrade_enabled': op_raw['auto_upgrade_enabled'],
    'restart_mode': op_raw['restart_mode'],
    'max_turn_seconds': max_turn,
    'request_timeout_seconds': req_timeout,
    'guardrail_enabled': op_raw['guardrail_enabled'],
    'auto_compact_pct': compact_pct,
  }

  # workspace
  ws_raw = raw['workspace']
  if not isinstance(ws_raw, dict) or set(ws_raw.keys()) != _WORKSPACE_KEYS:
    return _bad('bad_schema')
  pdirs = ws_raw['protected_dirs_count']
  rroots = ws_raw['allowed_read_roots_count']
  if (type(ws_raw['configured']) is not bool
      or type(ws_raw['shared']) is not bool
      or type(pdirs) is not int or not (0 <= pdirs <= 100000)
      or type(rroots) is not int or not (0 <= rroots <= 100000)):
    return _bad('bad_schema')
  workspace = {
    'configured': ws_raw['configured'],
    'shared': ws_raw['shared'],
    'protected_dirs_count': pdirs,
    'allowed_read_roots_count': rroots,
  }

  clean_host_shared = None
  if 'host_shared' in raw:
    hs_raw = raw['host_shared']
    if not isinstance(hs_raw, dict) or set(hs_raw.keys()) != _HOST_SHARED_KEYS:
      return _bad('bad_schema')
    hs_fa = hs_raw['full_access_senders']
    hs_max_turn = hs_raw['max_turn_seconds']
    hs_guard = hs_raw['guardrail_enabled']
    hs_drain = hs_raw['drain_seconds']
    hs_compact_to = hs_raw['compact_timeout_seconds']
    hs_min_turns = hs_raw['auto_compact_min_turns']
    hs_wt = hs_raw['watchdog_triage']
    hs_wt_sec = hs_raw['watchdog_triage_seconds']
    hs_wt_to = hs_raw['watchdog_triage_timeout_seconds']
    hs_ws_alert = hs_raw['watchdog_silence_alert_seconds']
    hs_ws_cancel = hs_raw['watchdog_silence_cancel_seconds']
    hs_coalesce = hs_raw['coalesce_limit']
    hs_local_act = hs_raw['report_local_activity']
    hs_ws_count = hs_raw['workspaces_count']
    if (not _in_str_set(hs_raw['permission_policy'], VALID_POLICIES)
        or not _in_str_set(hs_raw['teammate_policy'], VALID_POLICIES)
        or not _in_str_set(hs_raw['guest_policy'], VALID_GUEST_POLICIES)
        or type(hs_raw['teammate_unrestricted']) is not bool
        or not isinstance(hs_fa, list) or not hs_fa
        or not all(isinstance(item, str) and item in VALID_SENDERS for item in hs_fa)
        or len(hs_fa) != len(set(hs_fa))
        or hs_fa != [kind for kind in ('owner', 'agent') if kind in hs_fa]
        or type(hs_raw['auto_upgrade_enabled']) is not bool
        or not _in_str_set(hs_raw['restart_mode'], VALID_RESTART_MODES)
        or not (hs_max_turn is None or (type(hs_max_turn) is int and hs_max_turn >= 60))
        or not (hs_guard is None or type(hs_guard) is bool)
        or type(hs_drain) is not int or hs_drain < 0
        or type(hs_compact_to) is not int or hs_compact_to < 1
        or not (hs_min_turns is None or (type(hs_min_turns) is int and hs_min_turns >= 0))
        or not (hs_wt is None or type(hs_wt) is bool)
        or not (hs_wt_sec is None or (type(hs_wt_sec) is int and hs_wt_sec >= 60))
        or not (hs_wt_to is None or (type(hs_wt_to) is int and 15 <= hs_wt_to <= 300))
        or type(hs_raw['watchdog_silence']) is not bool
        or not (hs_ws_alert is None or (type(hs_ws_alert) is int and 60 <= hs_ws_alert <= 86400))
        or not (hs_ws_cancel is None or (type(hs_ws_cancel) is int and 60 <= hs_ws_cancel <= 86400))
        or not (hs_coalesce is None or (type(hs_coalesce) is int and 1 <= hs_coalesce <= 10))
        or not (hs_local_act is None or type(hs_local_act) is bool)
        or type(hs_ws_count) is not int or not (0 <= hs_ws_count <= 1000)):
      return _bad('bad_schema')
    clean_host_shared = {
      'permission_policy': hs_raw['permission_policy'],
      'teammate_policy': hs_raw['teammate_policy'],
      'guest_policy': hs_raw['guest_policy'],
      'teammate_unrestricted': hs_raw['teammate_unrestricted'],
      'full_access_senders': list(hs_fa),
      'auto_upgrade_enabled': hs_raw['auto_upgrade_enabled'],
      'restart_mode': hs_raw['restart_mode'],
      'max_turn_seconds': hs_max_turn,
      'guardrail_enabled': hs_guard,
      'drain_seconds': hs_drain,
      'compact_timeout_seconds': hs_compact_to,
      'auto_compact_min_turns': hs_min_turns,
      'watchdog_triage': hs_wt,
      'watchdog_triage_seconds': hs_wt_sec,
      'watchdog_triage_timeout_seconds': hs_wt_to,
      'watchdog_silence': hs_raw['watchdog_silence'],
      'watchdog_silence_alert_seconds': hs_ws_alert,
      'watchdog_silence_cancel_seconds': hs_ws_cancel,
      'coalesce_limit': hs_coalesce,
      'report_local_activity': hs_local_act,
      'workspaces_count': hs_ws_count,
    }
    if _short_fingerprint(clean_host_shared) != host_fp:
      return _bad('bad_fingerprint')

  clean = {
    'format_version': FORMAT_VERSION,
    'loaded_at': loaded_at,
    'changed_since_load': changed_since_load,
    'policies': policies,
    'effective_permissions': effective_permissions,
    'guest_isolation': guest_isolation,
    'runtime': runtime,
    'operations': operations,
    'workspace': workspace,
    'fingerprint': fp,
    'host_fingerprint': host_fp,
  }
  if clean_host_shared is not None:
    clean['host_shared'] = clean_host_shared
  encoded = _canonical_bytes(clean)
  if len(encoded) > MAX_SNAPSHOT_BYTES:
    return _bad('oversized')
  return (clean, encoded.decode('ascii'), fp, host_fp, loaded_at, changed_since_load, None)


def ingest_host_config(c, pid, instance_id, prev_instance_id, data, now):
  """Persist sanitized host_config telemetry inside the check-in transaction.

  Never raises on malformed input. Returns True when the connector should resend
  its full host_config snapshot on the next heartbeat.
  """
  existing = c.execute(
    'SELECT connector_instance_id, fingerprint, host_fingerprint, snapshot_json, invalid_reason '
    'FROM connector_host_config WHERE principal_id=?',
    (pid,),
  ).fetchone()
  if existing and ((prev_instance_id is not None and instance_id != prev_instance_id)
                   or existing['connector_instance_id'] != instance_id):
    c.execute('DELETE FROM connector_host_config WHERE principal_id=?', (pid,))
    existing = None

  raw_snapshot = data.get('host_config') if 'host_config' in data else None
  raw_fp = data.get('host_config_fingerprint') if 'host_config_fingerprint' in data else None
  raw_hfp = data.get('host_config_host_fingerprint') if 'host_config_host_fingerprint' in data else None
  if raw_snapshot is None and raw_fp is None and raw_hfp is None:
    return False

  def _store_invalid(reason):
    safe_reason = reason if _in_str_set(reason, INVALID_REASONS) else 'bad_format'
    c.execute(
      'INSERT OR REPLACE INTO connector_host_config '
      '(principal_id, connector_instance_id, fingerprint, host_fingerprint, snapshot_json, '
      'invalid_reason, loaded_at, changed_since_load, reported_at, updated_at) '
      'VALUES (?, ?, NULL, NULL, NULL, ?, NULL, 0, ?, ?)',
      (pid, instance_id, safe_reason, now, now),
    )

  if raw_fp is not None and not _is_fingerprint(raw_fp):
    _store_invalid('bad_fingerprint')
    return False
  if raw_hfp is not None and not _is_fingerprint(raw_hfp):
    _store_invalid('bad_fingerprint')
    return False

  if raw_snapshot is not None:
    clean, canonical_json, fp, host_fp, loaded_at, changed, err = validate_host_config(
      raw_snapshot, expected_fp=raw_fp, expected_host_fp=raw_hfp,
    )
    if err is not None:
      _store_invalid(err)
      return False
    c.execute(
      'INSERT OR REPLACE INTO connector_host_config '
      '(principal_id, connector_instance_id, fingerprint, host_fingerprint, snapshot_json, '
      'invalid_reason, loaded_at, changed_since_load, reported_at, updated_at) '
      'VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)',
      (pid, instance_id, fp, host_fp, canonical_json, loaded_at, 1 if changed else 0, now, now),
    )
    return False

  # Fingerprint-only heartbeat without full snapshot.
  if (existing is not None
      and existing['snapshot_json'] is not None
      and existing['invalid_reason'] is None
      and (raw_fp is None or existing['fingerprint'] == raw_fp)
      and (raw_hfp is None or existing['host_fingerprint'] == raw_hfp)
      and (raw_fp is not None or existing['fingerprint'] is not None)):
    c.execute('UPDATE connector_host_config SET updated_at=? WHERE principal_id=?', (now, pid))
    return False
  return True


def _unreported():
  return {
    'state': 'unreported',
    'fingerprint': None,
    'host_fingerprint': None,
    'loaded_at': None,
    'changed_since_load': False,
    'reported_at': None,
    'invalid_reason': None,
    'snapshot': None,
  }


def _invalid(reason, reported_at):
  return {
    'state': 'invalid',
    'fingerprint': None,
    'host_fingerprint': None,
    'loaded_at': None,
    'changed_since_load': False,
    'reported_at': reported_at,
    'invalid_reason': reason if _in_str_set(reason, INVALID_REASONS) else 'bad_format',
    'snapshot': None,
  }


def project_host_config(row):
  """Build the Owner-only host_config projection for a connector_health session row."""
  if row['hc_reported_at'] is None or row['hc_instance_id'] != row['instance_id']:
    return _unreported()
  if row['hc_invalid_reason'] is not None or row['hc_snapshot_json'] is None:
    return _invalid(row['hc_invalid_reason'], row['hc_reported_at'])
  try:
    snapshot = json.loads(row['hc_snapshot_json'])
  except (TypeError, ValueError):
    return _invalid('bad_format', row['hc_reported_at'])
  if not isinstance(snapshot, dict):
    return _invalid('bad_format', row['hc_reported_at'])
  if not bool(row['online']):
    state = 'offline'
  elif bool(row['hc_changed_since_load']):
    state = 'stale'
  else:
    state = 'current'
  return {
    'state': state,
    'fingerprint': row['hc_fingerprint'],
    'host_fingerprint': row['hc_host_fingerprint'],
    'loaded_at': row['hc_loaded_at'],
    'changed_since_load': bool(row['hc_changed_since_load']),
    'reported_at': row['hc_reported_at'],
    'invalid_reason': None,
    'snapshot': snapshot,
  }


_LEGACY_POLICY_KEYS = (
  'permission_policy', 'teammate_policy', 'guest_policy',
  'teammate_unrestricted', 'full_access_senders',
)
_LEGACY_OP_KEYS = ('auto_upgrade_enabled', 'restart_mode', 'max_turn_seconds', 'guardrail_enabled')
_SHARED_ONLY_KEYS = (
  'drain_seconds', 'compact_timeout_seconds', 'auto_compact_min_turns',
  'watchdog_triage', 'watchdog_triage_seconds', 'watchdog_triage_timeout_seconds',
  'watchdog_silence', 'watchdog_silence_alert_seconds', 'watchdog_silence_cancel_seconds',
  'coalesce_limit', 'report_local_activity', 'workspaces_count',
)


def _consensus_value(values):
  if not values:
    return None
  first = values[0]
  return first if all(type(v) is type(first) and v == first for v in values[1:]) else None


def _derive_shared_config(online_reporting):
  """Derive host-level shared config from authoritative host_shared or legacy 11-key consensus."""
  snaps = [s['host_config']['snapshot'] for s in online_reporting]
  explicit = [snap['host_shared'] for snap in snaps if isinstance(snap.get('host_shared'), dict)]
  if explicit:
    first = explicit[0]
    if all(item == first for item in explicit[1:]):
      out = dict(first)
      if isinstance(out.get('full_access_senders'), list):
        out['full_access_senders'] = list(out['full_access_senders'])
      return out
    return None
  shared = {}
  for key in _LEGACY_POLICY_KEYS:
    host_vals = []
    for snap in snaps:
      entry = (snap.get('policies') or {}).get(key)
      if isinstance(entry, dict) and entry.get('source') in ('host', 'default'):
        val = entry.get('value')
        host_vals.append(list(val) if isinstance(val, list) else val)
    shared[key] = _consensus_value(host_vals)
  for key in _LEGACY_OP_KEYS:
    op_vals = []
    for snap in snaps:
      ops = snap.get('operations')
      if isinstance(ops, dict) and key in ops:
        op_vals.append(ops[key])
    shared[key] = _consensus_value(op_vals) if len(op_vals) == len(snaps) else None
  for key in _SHARED_ONLY_KEYS:
    shared[key] = None
  return shared


def summarize_host_configs(sessions, *, host_state='current', config_disagreement=False):
  """Compute the additive Owner-only host_summary object for one Legatus host."""
  agents_total = len(sessions)
  agents_online = 0
  current_count = 0
  stale_count = 0
  invalid_count = 0
  unreported_count = 0
  offline_count = 0
  override_count = 0
  quarantine_count = 0
  capable_count = 0
  release_counts = {}
  missing_required = []
  missing_recommended = []
  latest_checkin_at = None
  latest_reported_at = None
  online_reporting = []
  online_host_fps = set()

  for s in sessions:
    online = bool(s.get('online'))
    if online:
      agents_online += 1
    if s.get('host_config_capable') is True:
      capable_count += 1
    checkin_at = s.get('last_checkin_at')
    if checkin_at is not None and (latest_checkin_at is None or checkin_at > latest_checkin_at):
      latest_checkin_at = checkin_at

    rel = s.get('release') or {}
    tag = rel.get('tag') or (rel.get('legatus_tree') or '')[:8] or 'unreported'
    release_counts[tag] = release_counts.get(tag, 0) + 1
    for cap in s.get('missing_required') or ():
      if cap not in missing_required:
        missing_required.append(cap)
    for cap in s.get('missing_recommended') or ():
      if cap not in missing_recommended:
        missing_recommended.append(cap)

    hc = s.get('host_config') or _unreported()
    hc_state = hc.get('state')
    reported_at = hc.get('reported_at')
    if reported_at is not None and (latest_reported_at is None or reported_at > latest_reported_at):
      latest_reported_at = reported_at
    if hc_state == 'current':
      current_count += 1
    elif hc_state == 'stale':
      stale_count += 1
    elif hc_state == 'offline':
      offline_count += 1
    elif hc_state == 'invalid':
      invalid_count += 1
    else:
      unreported_count += 1

    snap = hc.get('snapshot') if isinstance(hc.get('snapshot'), dict) else None
    if snap is not None and hc_state in ('current', 'stale', 'offline'):
      pols = snap.get('policies') or {}
      if any(isinstance(entry, dict) and entry.get('source') == 'session' for entry in pols.values()):
        override_count += 1
      gi = snap.get('guest_isolation') or {}
      if gi.get('guest_quarantined') is True:
        quarantine_count += 1
      if online and hc_state in ('current', 'stale'):
        online_reporting.append(s)
        if hc.get('host_fingerprint'):
          online_host_fps.add(hc['host_fingerprint'])

  reporting_count = current_count + stale_count + offline_count
  unanimous_fp = next(iter(online_host_fps)) if not config_disagreement and len(online_host_fps) == 1 else None
  if config_disagreement or not online_reporting or len(online_host_fps) > 1:
    shared = None
  else:
    shared = _derive_shared_config(online_reporting)

  needs_attention = bool(
    host_state in ('floor', 'behind', 'unreported')
    or config_disagreement
    or stale_count > 0
    or invalid_count > 0
    or unreported_count > 0
    or quarantine_count > 0
    or agents_online < agents_total
  )

  return {
    'agents_total': agents_total,
    'agents_online': agents_online,
    'reporting_count': reporting_count,
    'current_count': current_count,
    'stale_count': stale_count,
    'invalid_count': invalid_count,
    'unreported_count': unreported_count,
    'offline_count': offline_count,
    'override_count': override_count,
    'quarantine_count': quarantine_count,
    'capable_count': capable_count,
    'needs_attention': needs_attention,
    'release_counts': dict(sorted(release_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
    'missing_required': missing_required,
    'missing_recommended': missing_recommended,
    'latest_checkin_at': latest_checkin_at,
    'latest_reported_at': latest_reported_at,
    'host_fingerprint': unanimous_fp,
    'config_disagreement': bool(config_disagreement),
    'shared': shared,
  }
