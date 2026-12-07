# =============================================================================
# account.py: Local provider account detection, HMAC hashing, and check preview.
# =============================================================================

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import unicodedata

from . import store


SECRET_RE = re.compile(r'[0-9a-f]{64}')
KEY_RE = re.compile(r'[0-9a-f]{32}')
LABEL_MAX_LEN = 64
LABEL_FORBIDDEN = ('@', '/', '\\')

ANTHROPIC_ORG_LABELS = {
  'claude_max': 'Claude Max',
  'claude_pro': 'Claude Pro',
  'claude_team': 'Claude Team',
  'claude_enterprise': 'Claude Enterprise',
}

OPENAI_PLAN_LABELS = {
  'plus': 'ChatGPT Plus',
  'pro': 'ChatGPT Pro',
  'business': 'ChatGPT Business',
  'team': 'ChatGPT Business',
  'enterprise': 'ChatGPT Enterprise',
  'edu': 'ChatGPT Edu',
}

MAX_TIER_RE = re.compile(r'_max_([1-9]\d*)x$', re.IGNORECASE)


def is_valid_secret(value):
  return isinstance(value, str) and SECRET_RE.fullmatch(value) is not None


def is_valid_utf8(value):
  try:
    value.encode('utf-8')
    return True
  except UnicodeEncodeError:
    return False


def clean_text(value):
  """Normalize label or subscription using server section 1.3 ii rules."""
  if not isinstance(value, str):
    return None
  text = value.strip()
  if not text or len(text) > LABEL_MAX_LEN or not is_valid_utf8(text):
    return None
  if any(ch in LABEL_FORBIDDEN or unicodedata.category(ch) == 'Cc' for ch in text):
    return None
  return text


def validate_account_label(value):
  cleaned = clean_text(value)
  if cleaned is None:
    raise ValueError(
      'account label must be 1 to 64 UTF-8 characters without @, /, \\, or control characters'
    )
  return cleaned


def validate_account_id(value):
  if not isinstance(value, str) or not value.strip() or not is_valid_utf8(value):
    raise ValueError('account id must be a non-empty UTF-8 string')
  return value


def validate_runtime(value):
  if not isinstance(value, str) or not value.strip() or not is_valid_utf8(value):
    raise ValueError('runtime must be a non-empty UTF-8 string')
  return value.strip().lower()


def compute_key(account_secret, provider, account_id):
  """HMAC-SHA256 with raw 32-byte key from hex account_secret, truncated to 32 lowercase hex."""
  if not is_valid_secret(account_secret):
    raise ValueError('invalid account_secret')
  prov = (provider or '').strip().lower()
  if not prov or not is_valid_utf8(prov):
    raise ValueError('invalid provider')
  if not isinstance(account_id, str) or not account_id or not is_valid_utf8(account_id):
    raise ValueError('invalid account_id')
  msg = f'lyra-account-v1\n{prov}\n{account_id}'.encode('utf-8')
  return hmac.new(bytes.fromhex(account_secret), msg, hashlib.sha256).hexdigest()[:32]


def _first_utf8_str(*values):
  for v in values:
    if isinstance(v, str) and v.strip() and is_valid_utf8(v):
      return v
  return None


def _read_json_dict(path):
  try:
    raw = path.read_text(encoding='utf-8')
  except OSError:
    return None, 'missing file'
  except UnicodeDecodeError:
    return None, 'invalid json'
  try:
    data = json.loads(raw)
  except ValueError:
    return None, 'invalid json'
  if not isinstance(data, dict):
    return None, 'invalid json'
  return data, None


def _detect_anthropic(claude_config_dir=None):
  if claude_config_dir is None:
    cfg_dir = (os.environ.get('CLAUDE_CONFIG_DIR') or '').strip()
  else:
    cfg_dir = str(claude_config_dir).strip()
  path = (Path(cfg_dir).expanduser() / '.claude.json') if cfg_dir else (Path.home() / '.claude.json')
  data, err = _read_json_dict(path)
  if err:
    return None, err
  oauth = data.get('oauthAccount')
  if not isinstance(oauth, dict):
    return None, 'missing oauthAccount'
  acc = _first_utf8_str(oauth.get('accountUuid'))
  if acc is None:
    return None, 'missing accountUuid'
  org = _first_utf8_str(oauth.get('organizationUuid'))
  if org is None:
    return None, 'missing organizationUuid'
  org_type = oauth.get('organizationType')
  org_key = org_type.strip().lower() if isinstance(org_type, str) else ''
  label = ANTHROPIC_ORG_LABELS.get(org_key, 'Claude')
  tier = oauth.get('organizationRateLimitTier')
  m = MAX_TIER_RE.search(tier.strip()) if isinstance(tier, str) else None
  subscription = f'Max {m.group(1)}x' if m else None
  return {'id': f'{acc}/{org}', 'label': label, 'subscription': subscription}, None


def _detect_openai(codex_home=None):
  if codex_home is None:
    codex_home = (os.environ.get('CODEX_HOME') or '').strip()
  path = (Path(codex_home).expanduser() / 'auth.json') if codex_home else (Path.home() / '.codex' / 'auth.json')
  data, err = _read_json_dict(path)
  if err:
    return None, err
  tokens = data.get('tokens')
  id_tok = tokens.get('id_token') if isinstance(tokens, dict) else None
  if not isinstance(id_tok, str) or not id_tok.strip():
    return None, 'missing tokens.id_token'
  parts = id_tok.strip().split('.')
  if len(parts) < 2 or not parts[1]:
    return None, 'invalid id_token payload'
  try:
    b64 = parts[1] + '=' * (-len(parts[1]) % 4)
    claims = json.loads(base64.urlsafe_b64decode(b64.encode('ascii')).decode('utf-8'))
  except Exception:
    return None, 'invalid id_token payload'
  if not isinstance(claims, dict):
    return None, 'invalid id_token payload'
  auth = claims.get('https://api.openai.com/auth')
  if not isinstance(auth, dict):
    return None, 'missing auth claim'
  user_id = _first_utf8_str(auth.get('chatgpt_user_id'), auth.get('user_id'))
  if user_id is None:
    return None, 'missing chatgpt_user_id'
  acct_id = _first_utf8_str(auth.get('chatgpt_account_id'), tokens.get('account_id'))
  if acct_id is None:
    return None, 'missing chatgpt_account_id'
  plan = auth.get('chatgpt_plan_type')
  plan_key = plan.strip().lower() if isinstance(plan, str) else ''
  label = OPENAI_PLAN_LABELS.get(plan_key, 'ChatGPT')
  return {'id': f'{user_id}/{acct_id}', 'label': label, 'subscription': None}, None


def _detect_google():
  primary = Path.home() / '.gemini' / 'google_accounts.json'
  fallback = Path.home() / '.cache' / '.gemini' / 'google_accounts.json'
  path = primary if primary.exists() else fallback
  data, err = _read_json_dict(path)
  if err:
    return None, err
  active = _first_utf8_str(data.get('active'))
  if active is None:
    return None, 'missing active email'
  return {'id': active.strip().lower(), 'label': 'Google AI', 'subscription': None}, None


_DETECTORS = {
  ('anthropic', 'claude-code'): _detect_anthropic,
  ('openai', 'codex-cli'): _detect_openai,
  ('google', 'gemini-cli'): _detect_google,
}


def resolve(cfg, creds):
  """Return (report_dict_or_None, status_or_None) without exposing raw ids or secrets."""
  cfg = cfg if isinstance(cfg, dict) else {}
  creds = creds if isinstance(creds, dict) else {}
  if cfg.get('no_account'):
    return None, 'off'
  raw_provider = cfg.get('provider')
  provider = raw_provider.strip().lower() if isinstance(raw_provider, str) else ''
  if not provider or not is_valid_utf8(provider):
    return None, 'missing provider'
  secret = creds.get('account_secret')
  override_label = clean_text(cfg.get('account_label'))

  acct_key = cfg.get('account_key')
  if isinstance(acct_key, str) and KEY_RE.fullmatch(acct_key):
    if not is_valid_secret(secret):
      return None, 'waiting for account_secret'
    return {
      'provider': provider, 'key': acct_key,
      'label': override_label, 'subscription': None,
    }, None

  raw_runtime = cfg.get('runtime')
  runtime = raw_runtime if isinstance(raw_runtime, str) else ''
  detector = _DETECTORS.get((provider, runtime))
  if detector is None:
    return None, 'no local detector for this runtime'
  detected, reason = detector()
  if reason or not detected:
    return None, reason or 'missing identity'
  if not is_valid_secret(secret):
    return None, 'waiting for account_secret'
  label = override_label if override_label is not None else clean_text(detected.get('label'))
  sub = clean_text(detected.get('subscription'))
  return {
    'provider': provider,
    'key': compute_key(secret, provider, detected['id']),
    'label': label,
    'subscription': sub,
  }, None


def build_report(cfg, creds):
  report, _ = resolve(cfg, creds)
  return report


def preview(cfg, creds):
  """Safe status preview for link.check: key prefix (8 hex) only, never secret or raw id."""
  held = is_valid_secret((creds or {}).get('account_secret'))
  report, status = resolve(cfg, creds)
  if status == 'off':
    account_view = 'off'
  elif report is not None:
    account_view = {
      'provider': report['provider'],
      'key_prefix': report['key'][:8],
      'label': report['label'],
      'subscription': report['subscription'],
    }
  else:
    account_view = f'none ({status})'
  return {'account_secret_held': held, 'account': account_view}


def save_secret_from_response(handle, resp, cfg, creds, log=None):
  """Persist server-issued account_secret in 0600 credentials.json without logging it."""
  new_sec = resp.get('account_secret') if isinstance(resp, dict) else None
  if not is_valid_secret(new_sec):
    return False
  changed = False
  if creds.get('account_secret') != new_sec:
    on_disk = store.read_json(store.creds_path(handle)) or {}
    on_disk['account_secret'] = new_sec
    creds['account_secret'] = new_sec
    store.write_json(store.creds_path(handle), on_disk)
    changed = True
  if changed and log:
    log('account_secret updated')
  return changed
