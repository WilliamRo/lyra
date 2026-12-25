"""API usage and settlement. Freeze prices in the pool currency at completion, keeping the v38 USD retry contract.
The ledger is immutable except for explicitly pricing previously unpriced rows. Only the Owner and sitting Consuls
can read billing data. Board projections go to the Owner only.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP
from functools import lru_cache
import hashlib
from importlib import resources
import json
import math
import re

try:
  from zoneinfo import ZoneInfo
except ImportError:      # pragma: no cover - Python 3.9+ ships zoneinfo
  ZoneInfo = None

from .billing_money import (RATE_KEYS, amount, api_pool, cap_at, check_currency, currency, currency_at,
                            currency_list, money)
from .ci import scrub_text
from .db import dumps, loads
from .events import ApiError
from .host_config import project_host_config, summarize_host_configs

MAX_ROWS = 100
MAX_TOKENS = 10 ** 10
MAX_NOTE = 500
MAX_MODEL = 128
MAX_COST_USD = Decimal(100000)
MAX_RATE_USD = Decimal(100000)          # per million tokens
INGEST_PAST_SEC = 35 * 86400
INGEST_FUTURE_SEC = 300
NANO = Decimal(10) ** 9
MTOK = Decimal(10) ** 6
TOKEN_FIELDS = ('input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens', 'thinking_tokens')
OUTCOMES = ('ok', 'error', 'cancelled')
PERIODS = ('today', '7d', '30d', 'month', 'task')
TURN_ID_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,79}')
PROVIDER_RE = re.compile(r'[a-z0-9][a-z0-9._-]{0,39}')
TREE_RE = re.compile(r'[0-9a-f]{40}')
TAG_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/+-]{0,63}')
API_KEY_PREFIX = 'api:'
API_ACCOUNT_RE = re.compile(r'[0-9a-f]{32}')
EFFORT_SUFFIX_RE = re.compile(r'[\s:_-]+(?:minimal|low|medium|high|xhigh|max|thinking)$')
PROVIDER_NAMES = {'anthropic': 'Anthropic', 'openai': 'OpenAI', 'google': 'Google', 'moonshot': 'Moonshot',
                  'xai': 'xAI', 'deepseek': 'DeepSeek', 'qwen': 'Qwen', 'meta': 'Meta'}
UPDATE_COMMAND = 'legatus upgrade --from <checkout> --tag {tag} --tree {tree}'


# --- bundled data ------------------------------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def pricing_catalog():
  """The bundled offline catalog: {as_of, source, models: {provider/model: rates}} (USD per million tokens)."""
  data = json.loads(resources.files('lyra_server').joinpath('pricing_catalog.json').read_text('utf-8'))
  models = {}
  for key, entry in data['models'].items():
    rates = _rates_from_usd(entry)
    if isinstance(entry.get('long_context'), dict):
      lc = entry['long_context']
      rates['long_context'] = {'threshold_tokens': int(lc['threshold_tokens']), **_rates_from_usd(lc)}
    models[key.lower()] = rates
  return {'as_of': data['as_of'], 'source': data['source'], 'models': models}


@lru_cache(maxsize=1)
def legatus_manifest():
  """The bundled Legatus release this server was shipped with (target tree, epochs, protocol floor, capabilities)."""
  data = json.loads(resources.files('lyra_server').joinpath('legatus_manifest.json').read_text('utf-8'))
  known = {tree: dict(info) for tree, info in data['known'].items()}
  known.setdefault(data['legatus_tree'], {'tag': data['target_tag'], 'epoch': data['legatus_epoch']})
  return {**data, 'known': known}


def legatus_label(state, release, missing_req, missing_rec, manifest):
  """The Owner's Legatus row for one seat. Only a confirmed floor is red and marks the collapsed card."""
  target = manifest['target_tag']
  tag = (release or {}).get('tag') or ((release or {}).get('legatus_tree') or '')[:8] or 'unknown build'
  missing = missing_req if state == 'floor' else missing_rec
  gap = f" · missing {', '.join(missing)}" if missing else ''
  if state == 'floor':
    return {'text': tag, 'pill': 'Update required', 'tone': 'bad', 'card': True, 'tip': f'Approved: {target}{gap}'}
  if state == 'behind':
    return {'text': tag, 'pill': 'Update available', 'tone': 'warn', 'card': False, 'tip': f'Approved: {target}{gap}'}
  if state == 'unreported':
    return {'text': 'Version not reported', 'pill': 'Update available', 'tone': 'warn', 'card': False,
            'tip': f'Releases before {target} do not report their version (nor does a source checkout){gap}'}
  if state == 'current':
    return {'text': tag, 'pill': 'Current', 'tone': 'ok', 'card': False, 'tip': f'Approved: {target}'}
  return {'text': tag, 'pill': None, 'tone': '', 'card': False, 'tip': f'Not a published release · approved: {target}'}


def _rates_from_usd(entry):
  rates = {}
  for key in ('input', 'output', 'cache_read', 'cache_write', 'thinking'):
    if entry.get(key) is not None:
      rates[key] = Decimal(str(entry[key])) * NANO           # nano-USD per million tokens
  return rates


# --- model names and prices -------------------------------------------------------------------------------------------

def model_keys(model):
  """Lookup keys for a model name, most exact first: the name, then without a models/ prefix, a [1m]-style tag, a
  parenthesised or trailing effort, and a -YYYYMMDD snapshot date."""
  name = ' '.join(str(model or '').lower().split())
  keys = [name]
  cur = name[len('models/'):] if name.startswith('models/') else name
  cur = re.sub(r'\[[^\]]*\]$', '', cur).strip()
  cur = re.sub(r'\s*\([^)]*\)$', '', cur).strip()
  cur = EFFORT_SUFFIX_RE.sub('', cur).strip()
  keys.append(cur)
  keys.append(re.sub(r'-\d{8}$', '', cur))
  return [k for i, k in enumerate(keys) if k and k not in keys[:i]]


def canonical_model(model):
  keys = model_keys(model)
  return keys[-1] if keys else ''


def row_cost(row, rates):
  """Nano-units for one ledger row at the given rates (nano-units per million tokens). Missing cache rates fall back to
  the input rate, a missing thinking rate to the output rate; long-context rows use the long-context rates when the
  rates carry them."""
  lc = rates.get('long_context') if row.get('long_context') else None
  base = dict(rates)
  if lc:
    base.update({k: v for k, v in lc.items() if k != 'threshold_tokens'})
  r_in, r_out = base['input'], base['output']
  per = {'input_tokens': r_in, 'cache_read_tokens': base.get('cache_read', r_in), 'cache_write_tokens': base.get('cache_write', r_in),
         'output_tokens': r_out, 'thinking_tokens': base.get('thinking', r_out)}
  total = sum((Decimal(row.get(f) or 0) * per[f] for f in TOKEN_FIELDS), Decimal(0)) / MTOK
  rounding = ROUND_HALF_UP if row.get('currency', 'USD') == 'USD' else ROUND_HALF_EVEN
  return int(total.quantize(Decimal(1), rounding=rounding))


def override_rates(o, unit='nusd'):
  rates = {k: Decimal(o[f'{k}_{unit}_mtok']) for k in RATE_KEYS if o[f'{k}_{unit}_mtok'] is not None}
  if 'lc_input' in rates or 'lc_output' in rates:
    rates['long_context'] = {k: rates.get('lc_' + k, rates[k]) for k in ('input', 'output')}
  return rates


def price_row(c, row):
  """Use half-open validity windows even for delayed turns. Never convert between currencies."""
  code = row.get('currency', 'USD')
  native = row.get('cost_amount_nanos')
  if native is None:
    native = row.get('native_cost_nusd')
  if row.get('usage_missing'):
    return None, 'unpriced', None
  if native is not None and (row.get('cost_currency') or 'USD') == code:
    if row.get('native_verified') or (code == 'USD' and row['provider'] == 'anthropic' and native > 0):
      return native, 'native', 'native'
  keys = model_keys(row['model'])
  marks = ','.join('?' * len(keys))
  ts = row['finished_at']
  where = (f'provider=? AND model IN ({marks}) AND effective_from<=? AND (revoked_at IS NULL OR revoked_at>?) ')
  args = (row['provider'], *keys, ts, ts)
  card = c.execute('SELECT * FROM rate_cards WHERE ' + where + 'AND currency=? AND (pool_id IS NULL OR pool_id=?) '
                   'ORDER BY pool_id IS NOT NULL DESC, effective_from DESC, id DESC LIMIT 1',
                   (*args, code, row.get('pool_id'))).fetchone()
  if code == 'USD' and (not card or card['pool_id'] is None):
    legacy = c.execute('SELECT * FROM price_overrides WHERE ' + where + 'ORDER BY effective_from DESC,id DESC LIMIT 1',
                       args).fetchone()
    if legacy and (not card or legacy['effective_from'] > card['effective_from']):
      return row_cost(row, override_rates(legacy)), 'override', f"override:{legacy['id']}"
  if card:
    return row_cost(row, override_rates(card, 'nanos')), 'override', f"rate:{card['id']}"
  cat = pricing_catalog()
  if code == 'USD' and ts >= datetime.fromisoformat(cat['as_of']).replace(tzinfo=timezone.utc).timestamp():
    for key in keys:
      rates = cat['models'].get(f"{row['provider']}/{key}")
      if rates:
        return row_cost(row, rates), 'catalog', f"catalog:{cat['as_of']}:{row['provider']}/{key}"
  return None, 'unpriced', None


# --- small helpers ----------------------------------------------------------------------------------------------------

def _bad(message, code='bad_billing'):
  return ApiError(422, code, message)


def _int_or_none(value, name, hi=MAX_TOKENS):
  if value is None:
    return None
  if type(value) is not int or not 0 <= value <= hi:
    raise _bad(f'{name} must be a whole number from 0 to {hi}')
  return value


def _usd_to_nusd(value, name, hi=MAX_COST_USD):
  if value is None:
    return None
  if isinstance(value, bool) or not isinstance(value, (int, float, str)):
    raise _bad(f'{name} must be a number of US dollars')
  try:
    d = Decimal(str(value))
  except InvalidOperation:
    raise _bad(f'{name} must be a number of US dollars') from None
  if not d.is_finite() or d < 0 or d > hi:
    raise _bad(f'{name} must be from 0 to {hi} US dollars')
  return int((d * NANO).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _ts(value, name):
  if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
    raise _bad(f'{name} must be a Unix time in seconds')
  return float(value)


def usd_text(nusd):
  return money(nusd, 'USD')


def tok_text(n):
  n = int(n or 0)
  if n >= 10 ** 6:
    return f'{n / 10 ** 6:.2f}M'
  if n >= 1000:
    return f'{round(n / 1000)}K'
  return str(n)


def is_api_pool_row(row):
  ak = row['account_key'] if row is not None and 'account_key' in row.keys() else None
  return isinstance(ak, str) and ak.startswith(API_KEY_PREFIX)


def clean_connector_release(value):
  """{tag, legatus_tree, protocol} from a Legatus check-in, or None."""
  if not isinstance(value, dict):
    return None
  tree, tag, proto = value.get('legatus_tree'), value.get('tag'), value.get('protocol')
  out = {}
  if isinstance(tree, str) and TREE_RE.fullmatch(tree):
    out['legatus_tree'] = tree
  if isinstance(tag, str) and TAG_RE.fullmatch(tag):
    out['tag'] = tag
  if type(proto) is int and 0 < proto < 1000:
    out['protocol'] = proto
  return out or None


def clean_billing_mode(value):
  return value if value in ('api', 'subscription') else None


def utc_month_start(now):
  d = datetime.fromtimestamp(now, timezone.utc)
  return datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp()


def utc_next_month_start(now):
  d = datetime.fromtimestamp(now, timezone.utc)
  y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
  return datetime(y, m, 1, tzinfo=timezone.utc).timestamp()


def drift_state(release, capabilities, manifest):
  """('current' | 'behind' | 'floor' | 'unreported' | 'unknown', missing required, missing recommended) for one seat.
  'unreported' is a Legatus that sends no connector_release: a release before Task #264 Batch C, or a source checkout."""
  caps = capabilities or {}
  missing_req = [c for c in manifest['required_capabilities'] if caps.get(c) is not True]
  missing_rec = [c for c in manifest['recommended_capabilities'] if caps.get(c) is not True]
  if not release:
    return 'unreported', missing_req, missing_rec
  if not release.get('legatus_tree'):
    return 'unknown', missing_req, missing_rec
  if missing_req or (release.get('protocol') or 0) < manifest['min_protocol']:
    return 'floor', missing_req, missing_rec
  tree = release['legatus_tree']
  if tree == manifest['legatus_tree']:
    return 'current', missing_req, missing_rec
  info = manifest['known'].get(tree)
  if info and info['epoch'] < manifest['legatus_epoch']:
    return 'behind', missing_req, missing_rec
  return 'unknown', missing_req, missing_rec        # unrecognised (a local or newer build): no alarm


def legatus_release_target(release, capabilities, manifest=None):
  """Compact manifest-target summary piggybacked onto Legatus check-ins (Task #301 Batch 1)."""
  m = legatus_manifest() if manifest is None else manifest
  state, _, _ = drift_state(release, capabilities, m)
  tree = release.get('legatus_tree') if isinstance(release, dict) else None
  seat_info = m['known'].get(tree) if isinstance(tree, str) else None
  seat_epoch = seat_info['epoch'] if isinstance(seat_info, dict) and type(seat_info.get('epoch')) is int else None
  target_epoch = m['legatus_epoch']
  eligible = bool(
    state in ('behind', 'floor')
    and isinstance(tree, str) and TREE_RE.fullmatch(tree)
    and tree != m['legatus_tree']
    and seat_epoch is not None
    and seat_epoch < target_epoch
  )
  return {
    'target_tag': m['target_tag'],
    'root_tree': m['root_tree'],
    'legatus_tree': m['legatus_tree'],
    'legatus_epoch': target_epoch,
    'min_protocol': m['min_protocol'],
    'seat_epoch': seat_epoch,
    'drift': state,
    'eligible': eligible,
    'required': state == 'floor',
  }


# --- the mixin --------------------------------------------------------------------------------------------------------

class BillingMixin:
  @staticmethod
  def _billing_operator(c, actor, is_admin):
    """The Owner, or an admitted Consul (the guard the Consul pool, hook and CI reporter routes use). Senators, other
    agents and guests are refused; is_senator() would wrongly admit a Senator, so it is not used here."""
    if is_admin:
      return
    if not actor or not c.execute(
        "SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted' AND role='consul'",
        (actor['id'],)).fetchone():
      raise ApiError(403, 'consul_required', 'the Owner or a sitting Consul is required')

  def _message_usage_audit(self, c, m, viewer, is_admin):
    """Per-turn token & cost entries for a message (Owner / admitted Consul only; None for everyone else)."""
    try:
      self._billing_operator(c, viewer, bool(is_admin) or (viewer is not None and viewer['kind'] == 'owner'))
    except ApiError:
      return None
    rows = c.execute(
      'SELECT u.*, p.display_name FROM usage_ledger u JOIN principals p ON p.id=u.principal_id '
      'WHERE u.message_id=? ORDER BY u.finished_at ASC, u.principal_id ASC, u.turn_id ASC, u.line_no ASC',
      (m['id'],),
    ).fetchall()
    if not rows and m['reply_to_id'] is not None:
      sender = c.execute('SELECT kind FROM principals WHERE id=?', (m['sender_id'],)).fetchone()
      if sender and sender['kind'] == 'agent':
        rows = c.execute(
          'SELECT u.*, p.display_name FROM usage_ledger u JOIN principals p ON p.id=u.principal_id '
          'WHERE u.principal_id=? AND u.message_id=? '
          'ORDER BY u.finished_at ASC, u.turn_id ASC, u.line_no ASC',
          (m['sender_id'], m['reply_to_id']),
        ).fetchall()
    if not rows:
      return []

    from .registry import POOL_USAGE_TTL, pool_kind_of, reset_time, window_seconds
    now = self.now()
    grouped = {}
    order = []
    for r in rows:
      key = (r['principal_id'], r['turn_id'])
      if key not in grouped:
        grouped[key] = []
        order.append(key)
      grouped[key].append(r)

    pool_cache = {}
    win_tok_cache = {}

    def _pool_share(pid, turn_tokens, turn_finished_at):
      if not turn_tokens or turn_tokens <= 0:
        return None
      if pid not in pool_cache:
        pool_cache[pid] = c.execute(
          'SELECT p.* FROM principals x JOIN pools p ON p.id=x.pool_id WHERE x.id=?',
          (pid,),
        ).fetchone()
      pool = pool_cache[pid]
      if pool_kind_of(pool) != 'cloud':
        return None
      usage_obj = loads(pool['usage'], None)
      if not isinstance(usage_obj, dict):
        return None
      candidates = []
      for metric in usage_obj.get('metrics') or ():
        if not isinstance(metric, dict) or window_seconds(metric) != 18000:
          continue
        seen = metric.get('_reported_at', pool['reported_at'])
        if seen is None or isinstance(seen, bool) or not isinstance(seen, (int, float)):
          continue
        if not (0.0 <= now - float(seen) <= POOL_USAGE_TTL):
          continue
        resets = reset_time(metric.get('resets_at'))
        if resets is None or resets <= now:
          continue
        win_start = resets - 18000.0
        if not (win_start <= turn_finished_at <= resets):
          continue
        used_pct = metric.get('used_pct')
        if used_pct is None and metric.get('remaining_pct') is not None and not isinstance(metric.get('remaining_pct'), bool):
          used_pct = 100.0 - float(metric['remaining_pct'])
        if isinstance(used_pct, bool) or not isinstance(used_pct, (int, float)) or not math.isfinite(used_pct) or used_pct <= 0:
          continue
        candidates.append((metric, win_start, resets, float(used_pct)))
      if not candidates:
        return None
      ungrouped = [item for item in candidates if not item[0].get('group')]
      if ungrouped:
        _, win_start, resets, used_pct = ungrouped[0]
      elif len(candidates) == 1:
        _, win_start, resets, used_pct = candidates[0]
      else:
        return None
      wkey = (pool['id'], win_start, resets)
      if wkey not in win_tok_cache:
        win_tok_cache[wkey] = int(c.execute(
          'SELECT COALESCE(SUM('
          'COALESCE(input_tokens,0)+COALESCE(cache_read_tokens,0)+COALESCE(cache_write_tokens,0)'
          '+COALESCE(output_tokens,0)+COALESCE(thinking_tokens,0)), 0) '
          'FROM usage_ledger '
          'WHERE principal_id IN (SELECT id FROM principals WHERE pool_id=?) '
          'AND pool_id IS NULL AND finished_at>=? AND finished_at<=? AND usage_missing=0',
          (pool['id'], win_start, resets),
        ).fetchone()[0] or 0)
      win_tokens = win_tok_cache[wkey]
      if win_tokens <= 0:
        return None
      est = min(used_pct, used_pct * (float(turn_tokens) / float(win_tokens)))
      return round(est, 1) if est >= 0.1 else round(est, 2)

    entries = []
    for pid, turn_id in order:
      grp = grouped[(pid, turn_id)]
      has_tok = any((not r['usage_missing']) and any(r[f] is not None for f in TOKEN_FIELDS) for r in grp)
      if has_tok:
        toks = {f: sum(int(r[f] or 0) for r in grp) for f in TOKEN_FIELDS}
        total_tokens = sum(toks.values())
        prompt = toks['input_tokens'] + toks['cache_read_tokens'] + toks['cache_write_tokens']
        cached_pct = (round(100 * toks['cache_read_tokens'] / prompt)
                      if prompt > 0 and any(r['cache_read_tokens'] is not None for r in grp) else None)
        parts = []
        if toks['input_tokens']:
          parts.append(f"in {tok_text(toks['input_tokens'])}")
        if toks['cache_read_tokens']:
          hit = f' ({cached_pct}%)' if cached_pct is not None else ''
          parts.append(f"cache {tok_text(toks['cache_read_tokens'])}{hit}")
        if toks['cache_write_tokens']:
          parts.append(f"write {tok_text(toks['cache_write_tokens'])}")
        if toks['output_tokens']:
          parts.append(f"out {tok_text(toks['output_tokens'])}")
        if toks['thinking_tokens']:
          parts.append(f"think {tok_text(toks['thinking_tokens'])}")
        tokens_text = tok_text(total_tokens)
        breakdown_text = ' / '.join(parts)
      else:
        toks = {f: None for f in TOKEN_FIELDS}
        total_tokens = None
        cached_pct = None
        tokens_text = None
        breakdown_text = ''

      model_weights = {}
      providers = []
      by_curr = {}
      sources = set()
      outcome = None
      last_finished = max(float(r['finished_at']) for r in grp)
      for r in grp:
        if r['provider'] and r['provider'] not in providers:
          providers.append(r['provider'])
        if r['model']:
          rtok = sum(int(r[f] or 0) for f in TOKEN_FIELDS)
          model_weights[r['model']] = model_weights.get(r['model'], 0) + rtok
        src = r['cost_source'] or 'unpriced'
        sources.add(src)
        amt = r['cost_nanos'] if r['cost_nanos'] is not None else r['cost_nusd']
        if src != 'unpriced' and amt is not None:
          code = r['currency'] or 'USD'
          by_curr[code] = by_curr.get(code, 0) + int(amt)
        if r['outcome'] is not None:
          outcome = r['outcome']

      models = sorted(model_weights, key=lambda name: (-model_weights[name], name))
      model = ' + '.join(models) if models else ''
      provider = ' + '.join(providers) if providers else ''
      if not by_curr:
        cost_text = None
        cost_source = 'unpriced'
      else:
        cost_text = ' + '.join(money(amt, code) for code, amt in sorted(by_curr.items()))
        if len(sources) == 1:
          cost_source = next(iter(sources))
        elif 'unpriced' in sources:
          cost_source = 'partial'
        else:
          cost_source = 'mixed'

      entry = {
        'principal_id': pid,
        'display_name': grp[0]['display_name'],
        'provider': provider,
        'model': model,
        **toks,
        'total_tokens': total_tokens,
        'tokens_text': tokens_text,
        'breakdown_text': breakdown_text,
        'cached_pct': cached_pct,
        'cost_text': cost_text,
        'cost_source': cost_source,
        'outcome': outcome,
        'turn_id': turn_id,
      }
      share = _pool_share(pid, total_tokens, last_finished) if all(r['pool_id'] is None for r in grp) else None
      if share is not None:
        entry['pool_share_est'] = share
      entries.append(entry)
    return entries

  # --- ingest -----------------------------------------------------------------------------------------------------

  def ingest_usage(self, principal, body):
    if not self.settings.billing_ingest:
      raise ApiError(503, 'billing_ingest_off', 'usage ingest is switched off on this server; keep the rows and retry later')
    rows = body.get('rows') if isinstance(body, dict) else None
    if not isinstance(rows, list) or not rows:
      raise _bad('rows must be a non-empty list')
    if len(rows) > MAX_ROWS:
      raise ApiError(413, 'too_many_rows', f'at most {MAX_ROWS} rows per call')
    now = self.now()
    pid = principal['id']
    results = [None] * len(rows)
    turns = {}
    for i, raw in enumerate(rows):
      turn_id = raw.get('turn_id') if isinstance(raw, dict) else None
      key = turn_id if isinstance(turn_id, str) and TURN_ID_RE.fullmatch(turn_id) else None
      turns.setdefault(key, []).append(i)
    with self.db.tx() as c:
      pres = c.execute('SELECT provider FROM presence WHERE principal_id=?', (pid,)).fetchone()
      seat_provider = (pres['provider'] or '').lower() if pres else ''
      seat_pool = c.execute('SELECT p.id, p.account_key FROM principals x JOIN pools p ON p.id=x.pool_id WHERE x.id=?',
                            (pid,)).fetchone()
      pool_id = seat_pool['id'] if seat_pool and is_api_pool_row(seat_pool) else None
      for turn_id, idxs in turns.items():
        if turn_id is None:
          for i in idxs:
            results[i] = {'index': i, 'status': 'invalid', 'error': 'turn_id must be 1 to 80 letters, digits or ._:-'}
          continue
        cleaned, errors = [], {}
        for i in idxs:
          try:
            cleaned.append((i, self._clean_usage_row(rows[i], seat_provider, now)))
          except ApiError as exc:
            errors[i] = exc.message
        lines = [r['line_no'] for _, r in cleaned]
        if errors or len(set(lines)) != len(lines):
          for i in idxs:
            results[i] = {'index': i, 'turn_id': turn_id, 'status': 'invalid',
                          'error': errors.get(i) or ('another row of this turn is invalid' if errors else 'line_no repeats in this turn')}
          continue
        ordered = sorted((r for _, r in cleaned), key=lambda r: r['line_no'])
        payload_hash = hashlib.sha256(dumps(ordered).encode('utf-8')).hexdigest()
        stored = c.execute('SELECT line_no, payload_hash FROM usage_ledger WHERE principal_id=? AND turn_id=?',
                           (pid, turn_id)).fetchall()
        if stored:
          same = ({r['line_no'] for r in stored} == set(lines) and all(r['payload_hash'] == payload_hash for r in stored))
          for i, r in cleaned:
            results[i] = {'index': i, 'turn_id': turn_id, 'line_no': r['line_no'], 'status': 'duplicate' if same else 'conflict'}
          continue
        task_id = conv_id = None
        mid = ordered[0].get('message_id')
        if mid is not None:
          # The seat's own message: a DM names it as the recipient, a group chat gives it a delivery row.
          att = c.execute('SELECT m.conversation_id, cv.task_id FROM messages m JOIN conversations cv ON cv.id=m.conversation_id '
                          'WHERE m.id=? AND (m.recipient_id=? OR EXISTS (SELECT 1 FROM message_deliveries d '
                          'WHERE d.message_id=m.id AND d.recipient_id=?))', (mid, pid, pid)).fetchone()
          if att:
            conv_id, task_id = att['conversation_id'], att['task_id']
          else:
            mid = None                                # not this seat's delivery: no attribution at all
        for i, r in cleaned:
          # Attach settlement data only AFTER hashing the exact legacy payload.
          code = currency_at(c, pool_id, r['finished_at'])['currency']
          r.update(pool_id=pool_id, currency=code)
          cost, source, ref = price_row(c, r)
          reported = r.get('cost_amount_nanos', r['native_cost_nusd'])
          reported_code = r.get('cost_currency', 'USD') if reported is not None else None
          c.execute(
            'INSERT INTO usage_ledger(principal_id, turn_id, line_no, payload_hash, pool_id, provider, model, task_id, '
            'conversation_id, message_id, input_tokens, cache_read_tokens, cache_write_tokens, output_tokens, thinking_tokens, '
            'long_context, native_cost_nusd, native_verified, cost_nusd, cost_source, price_ref, outcome, finished_at, received_at, '
            'currency,cost_nanos,cost_amount_nanos,cost_currency,usage_missing,usage_source) '
            'VALUES (' + ','.join('?' * 30) + ')',
            (pid, turn_id, r['line_no'], payload_hash, pool_id, r['provider'], r['model'], task_id, conv_id, mid,
             *(r[f] for f in TOKEN_FIELDS), int(r['long_context']),
             reported if code == reported_code == 'USD' else None, int(r['native_verified']),
             cost if code == 'USD' else None, source, ref, r['outcome'], r['finished_at'], now,
             code, cost, reported, reported_code, int(r.get('usage_missing', False)), r.get('usage_source')))
          results[i] = {'index': i, 'turn_id': turn_id, 'line_no': r['line_no'], 'status': 'created', 'cost_source': source}
    created = sum(1 for r in results if r['status'] == 'created')
    return {'ok': True, 'created': created, 'results': results}

  @staticmethod
  def _clean_usage_row(raw, seat_provider, now):
    if not isinstance(raw, dict):
      raise _bad('each row must be an object')
    line_no = raw.get('line_no', 0)
    if type(line_no) is not int or not 0 <= line_no <= 999:
      raise _bad('line_no must be a whole number from 0 to 999')
    model = raw.get('model')
    if not isinstance(model, str) or not model.strip() or len(model) > MAX_MODEL or any(ord(ch) < 32 for ch in model):
      raise _bad(f'model must be 1 to {MAX_MODEL} printable characters')
    provider = raw.get('provider', seat_provider)
    provider = provider.lower() if isinstance(provider, str) else ''
    if not PROVIDER_RE.fullmatch(provider):
      raise _bad('provider must be a lowercase provider key')
    tokens = {f: _int_or_none(raw.get(f), f) for f in TOKEN_FIELDS}
    missing = raw.get('usage_missing', False)
    if type(missing) is not bool or missing != all(v is None for v in tokens.values()):
      raise _bad('send token counts or usage_missing=true, never both')
    finished = _ts(raw.get('finished_at'), 'finished_at')
    if not now - INGEST_PAST_SEC <= finished <= now + INGEST_FUTURE_SEC:
      raise _bad('finished_at must be within the last 35 days')
    outcome = raw.get('outcome')
    if outcome is not None and outcome not in OUTCOMES:
      raise _bad('outcome must be ok, error or cancelled')
    mid = raw.get('message_id')
    if mid is not None and (type(mid) is not int or mid <= 0):
      raise _bad('message_id must be a positive integer')
    if raw.get('long_context') not in (None, True, False) or raw.get('cost_verified') not in (None, True, False):
      raise _bad('long_context and cost_verified must be true or false')
    extra = {}
    if missing:
      extra['usage_missing'] = True
    if raw.get('usage_source') is not None:
      if not isinstance(raw['usage_source'], str) or not TURN_ID_RE.fullmatch(raw['usage_source']):
        raise _bad('usage_source must be a short source identifier')
      extra['usage_source'] = raw['usage_source']
    if raw.get('cost_amount') is not None:
      if raw.get('cost_usd') is not None:
        raise _bad('send cost_usd or cost_amount, never both')
      extra['cost_currency'] = currency(raw.get('cost_currency'))
      extra['cost_amount_nanos'] = amount(raw['cost_amount'], extra['cost_currency'], rate=True)
    elif raw.get('cost_currency') is not None and (raw.get('cost_usd') is None or raw['cost_currency'] != 'USD'):
      raise _bad('cost_currency requires cost_amount, or USD with cost_usd')
    return {**extra, 'line_no': line_no, 'model': ' '.join(model.split()), 'provider': provider, **tokens,
            'long_context': raw.get('long_context') is True,
            'native_cost_nusd': _usd_to_nusd(raw.get('cost_usd'), 'cost_usd'),
            'native_verified': raw.get('cost_verified') is True,
            'outcome': outcome, 'finished_at': finished, 'message_id': mid}

  # --- reading ----------------------------------------------------------------------------------------------------

  def _billing_tz(self, c, override=None):
    name = override or (c.execute("SELECT value FROM meta WHERE key='billing_timezone'").fetchone() or [None])[0] or 'UTC'
    if ZoneInfo is None:
      return 'UTC', timezone.utc
    try:
      return name, ZoneInfo(name)
    except Exception:
      if override:
        raise _bad('tz must be an IANA time zone name, such as Asia/Kuala_Lumpur') from None
      return 'UTC', timezone.utc

  @staticmethod
  def _today_start(now, tz):
    local = datetime.fromtimestamp(now, tz)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

  @staticmethod
  def _totals(c, where, args):
    """A mixed set has a token total but no scalar money. Keep the v38 totals object USD-only."""
    buckets = ', '.join(f'SUM({f}) AS {f}' for f in TOKEN_FIELDS)
    payload = '+'.join(f'COALESCE({f},0)' for f in TOKEN_FIELDS)
    turn = "principal_id || ':' || turn_id"
    sources = ('native', 'override', 'catalog')
    split = ', '.join(f"SUM(CASE WHEN cost_source='{k}' THEN COALESCE(cost_nanos,cost_nusd) END) AS {k}" for k in sources)
    rows = c.execute(
      f'SELECT currency, COUNT(*) AS n, {buckets}, {split}, '
      f'COUNT(DISTINCT CASE WHEN usage_missing THEN {turn} END) AS missing, '
      f"COUNT(DISTINCT CASE WHEN cost_source='unpriced' AND NOT usage_missing THEN {turn} END) AS unpriced, "
      f"SUM(CASE WHEN cost_source='unpriced' AND NOT usage_missing THEN {payload} ELSE 0 END) AS unpriced_tokens, "
      f"COUNT(CASE WHEN cost_source!='unpriced' THEN 1 END) AS priced_rows "
      f'FROM usage_ledger WHERE {where} GROUP BY currency ORDER BY currency', args).fetchall()

    def view(r):
      code = r['currency']
      portions = {k: r[k] or 0 for k in sources}
      cost = sum(portions.values())
      known = any(r[k] is not None for k in TOKEN_FIELDS)
      tokens = sum(r[k] or 0 for k in TOKEN_FIELDS) if known or not r['n'] else None
      prompt = sum(r[k] or 0 for k in TOKEN_FIELDS[:3])
      t = {'currency': code, 'amount_nanos': cost, 'amount_text': money(cost, code), 'sources_nanos': portions,
           'rows': r['n'], 'tokens': tokens, **{k: r[k] for k in TOKEN_FIELDS}, 'priced_rows': r['priced_rows'],
           'unpriced_tokens': r['unpriced_tokens'], 'unpriced_turns': r['unpriced'], 'missing_turns': r['missing'],
           'cached_pct': round(100 * r['cache_read_tokens'] / prompt) if prompt and r['cache_read_tokens'] is not None else None}
      if code == 'USD':
        t.update(cost_nusd=cost, usd=t['amount_text'], sources_nusd=portions)
      return t

    groups = {r['currency']: view(r) for r in rows}
    usd = groups.get('USD') or view(dict.fromkeys((*TOKEN_FIELDS, *sources, 'n', 'unpriced', 'missing',
                                                    'unpriced_tokens', 'priced_rows'), 0) | {'currency': 'USD'})
    tokens = [v['tokens'] for v in groups.values() if v['tokens'] is not None]
    out = {'rows': sum(r['n'] for r in rows), 'totals': usd, 'totals_by_currency': groups,
           'tokens': sum(tokens) if tokens or not rows else None,
           'missing_turns': sum(r['missing'] for r in rows), 'unpriced_turns': sum(r['unpriced'] for r in rows),
           'unpriced_tokens': sum(r['unpriced_tokens'] for r in rows)}
    if len(groups) == 1:
      only = next(iter(groups.values()))
      out.update({k: only[k] for k in ('currency','amount_nanos','amount_text')})
    return out

  def billing_usage(self, actor, is_admin, query):
    period = query.get('period') or 'today'
    if period not in PERIODS:
      raise _bad('period must be today, 7d, 30d, month or task')
    try:
      pool = int(query['pool']) if query.get('pool') not in (None, '') else None
      seat = int(query['principal']) if query.get('principal') not in (None, '') else None
      task = int(query['task']) if query.get('task') not in (None, '') else None
    except ValueError:
      raise _bad('pool, principal and task must be integers') from None
    if period == 'task' and task is None:
      raise _bad('period=task needs task')
    with self.db.lock:
      c = self.db.conn
      self._billing_operator(c, actor, is_admin)
      now = self.now()
      tz_name, tz = self._billing_tz(c, query.get('tz') or None)
      start = {'today': lambda: self._today_start(now, tz), '7d': lambda: now - 7 * 86400, '30d': lambda: now - 30 * 86400,
               'month': lambda: utc_month_start(now), 'task': lambda: 0.0}[period]()
      where, args = ['finished_at>=?', 'finished_at<=?'], [start, now + INGEST_FUTURE_SEC]
      for col, val in (('pool_id', pool), ('principal_id', seat), ('task_id', task)):
        if val is not None:
          where.append(f'{col}=?')
          args.append(val)
      w = ' AND '.join(where)
      out = {'period': period, 'start': start, 'end': now, 'timezone': tz_name if period == 'today' else 'UTC',
             'catalog_as_of': pricing_catalog()['as_of'], **self._totals(c, w, args),
             # Ingest sets pool_id only for API-key pools, so this leaves out subscription, cloud and local seats.
             'api_totals': self._totals(c, w + ' AND pool_id IS NOT NULL', args)}
      out['pools'] = []
      ids = {r[0] for r in c.execute(f'SELECT DISTINCT pool_id FROM usage_ledger WHERE {w} AND pool_id IS NOT NULL', args)}
      if pool:
        ids.add(pool)
      for pid in sorted(ids):
        prow = c.execute('SELECT COALESCE(name,label) AS label FROM pools WHERE id=?', (pid,)).fetchone()
        if not prow:
          continue
        month = self._month_view(c, pid, now)
        entry = {**self._totals(c, w + ' AND pool_id=?', [*args, pid]), 'pool_id': pid, 'label': prow['label'],
                 'pool_currency': month['currency'], 'month': month, 'reconciliation': self._latest_recon(c, pid)}
        out['pools'].append(entry)
      out['seats'] = []
      for r in c.execute(f'SELECT DISTINCT principal_id FROM usage_ledger WHERE {w}', args).fetchall():
        name = c.execute('SELECT display_name FROM principals WHERE id=?', (r['principal_id'],)).fetchone()
        out['seats'].append({'principal_id': r['principal_id'], 'display_name': name['display_name'] if name else None,
                             **self._totals(c, w + ' AND principal_id=?', [*args, r['principal_id']])})
      out['models'] = [{'provider': r['provider'], 'model': r['model'],
                        **self._totals(c, w + ' AND provider=? AND model=?', [*args, r['provider'], r['model']])}
                       for r in c.execute(f'SELECT DISTINCT provider, model FROM usage_ledger WHERE {w}', args).fetchall()]
      return out

  # --- prices -----------------------------------------------------------------------------------------------------

  def billing_prices(self, actor, is_admin):
    with self.db.lock:
      c = self.db.conn
      self._billing_operator(c, actor, is_admin)
      cat = pricing_catalog()
      order = ' ORDER BY provider, model, effective_from DESC, id DESC'
      return {'catalog': {'currency': 'USD', 'as_of': cat['as_of'], 'source': cat['source'], 'models': sorted(cat['models'])},
              'overrides': [self._override_view(r) for r in c.execute('SELECT * FROM price_overrides' + order)],
              'rate_cards': [self._override_view(r) for r in c.execute('SELECT * FROM rate_cards' + order)],
              'currencies': currency_list()['currencies'], 'currencies_as_of': currency_list()['as_of']}

  @staticmethod
  def _override_view(r):
    data = dict(r)
    legacy = 'currency' not in data
    unit = 'nusd' if legacy else 'nanos'
    values = {k: data.pop(f'{k}_{unit}_mtok') for k in RATE_KEYS}
    prices = {k: None if v is None else f'{Decimal(v) / NANO:f}' for k, v in values.items()}
    if legacy:
      data.update(currency='USD', pool_id=None, usd_per_mtok=prices)
    return {**data, 'per_mtok': prices, 'nanos_per_mtok': values}

  def billing_price_create(self, actor, is_admin, body):
    if not isinstance(body, dict):
      raise _bad('body must be an object')
    provider, model = body.get('provider'), body.get('model')
    if not isinstance(provider, str) or not PROVIDER_RE.fullmatch(provider.lower()):
      raise _bad('provider must be a lowercase provider key')
    if not isinstance(model, str) or len(model) > MAX_MODEL or not canonical_model(model):
      raise _bad(f'model must be 1 to {MAX_MODEL} characters')
    provider, model = provider.lower(), canonical_model(model)
    legacy = 'currency' not in body
    pool = body.get('pool_id')
    if legacy and pool is not None or not legacy and any(k.endswith('_usd_mtok') for k in body):
      raise _bad('use currency and native rates for a new rate card')
    code = currency(body.get('currency', 'USD'))
    rates = {}
    for k in RATE_KEYS:
      field = k + ('_usd_mtok' if legacy else '_mtok')
      raw = body.get(field)
      if raw is None and k in ('input','output'):
        raise _bad(field + ' is required')
      rates[k] = (_usd_to_nusd(raw, field, MAX_RATE_USD) if legacy else
                  amount(raw, code, rate=True) if raw is not None else None)
    note = scrub_text(body.get('note'), MAX_NOTE) or None if body.get('note') is not None else None
    table, unit, label = ('price_overrides','nusd','override') if legacy else ('rate_cards','nanos','rate_card')
    with self.db.tx() as c:
      self._billing_operator(c, actor, is_admin)
      if pool is not None:
        api_pool(c, pool)
      now = self.now()
      effective = _ts(body['effective_from'], 'effective_from') if body.get('effective_from') is not None else now
      fields = {'provider': provider, 'model': model, 'effective_from': effective, 'created_at': now,
                'actor_id': actor['id'], 'note': note, **{f'{k}_{unit}_mtok': v for k,v in rates.items()}}
      if not legacy:
        fields.update(pool_id=pool, currency=code)
      cur = c.execute(f"INSERT INTO {table}({','.join(fields)}) VALUES ({','.join('?' * len(fields))})", tuple(fields.values()))
      o = c.execute(f'SELECT * FROM {table} WHERE id=?', (cur.lastrowid,)).fetchone()
      repriced = 0
      if body.get('reprice_unpriced') is True:
        rows = c.execute("SELECT * FROM usage_ledger WHERE cost_source='unpriced' AND usage_missing=0 "
                         "AND currency=? AND provider=? AND finished_at>=? AND (? IS NULL OR pool_id=?)",
                         (code, provider, effective, pool, pool)).fetchall()
        for r in rows:
          if model not in model_keys(r['model']):
            continue
          cost, source, ref = price_row(c, dict(r))
          if ref != ('override:' if legacy else 'rate:') + str(o['id']):
            continue
          c.execute("UPDATE usage_ledger SET cost_nanos=?,cost_nusd=?,cost_source=?,price_ref=? "
                    "WHERE id=? AND cost_source='unpriced'", (cost, cost if code == 'USD' else None, source, ref, r['id']))
          repriced += 1
    return {label: self._override_view(o), 'repriced': repriced}

  def billing_price_revoke(self, actor, is_admin, override_id, *, rate=False):
    table, label = ('rate_cards', 'rate_card') if rate else ('price_overrides', 'override')
    with self.db.tx() as c:
      self._billing_operator(c, actor, is_admin)
      c.execute(f'UPDATE {table} SET revoked_at=?, revoked_by=? WHERE id=? AND revoked_at IS NULL',
                (self.now(), actor['id'], override_id))
      o = c.execute(f'SELECT * FROM {table} WHERE id=?', (override_id,)).fetchone()
      if not o:
        raise ApiError(404, 'not_found', 'no such price')
    return {label: self._override_view(o)}

  # --- reconciliation and the monthly cap --------------------------------------------------------------------------

  @staticmethod
  def _recon_view(c, r):
    data = dict(r)
    code = r['currency']
    late = c.execute('SELECT COUNT(*), COALESCE(SUM(COALESCE(cost_nanos,cost_nusd)),0) FROM usage_ledger '
                     'WHERE pool_id=? AND id>? AND finished_at>=? AND finished_at<? AND currency=?',
                     (r['pool_id'], r['ledger_max_id'], r['period_start'], r['period_end'], code)).fetchone()
    superseded = c.execute('SELECT id FROM billing_reconciliations WHERE supersedes_id=? ORDER BY id DESC LIMIT 1',
                           (r['id'],)).fetchone()
    data.update(superseded_by=superseded[0] if superseded else None, late_rows=late[0], late_nanos=late[1],
                late_nusd=late[1] if code == 'USD' else None)
    for k in ('official','ledger','delta','late'):
      if data[k + '_nanos'] is None:
        data[k + '_nanos'] = data[k + '_nusd']
      data[k + '_text'] = money(data[k + '_nanos'], code)
    return data

  def _latest_recon(self, c, pool_id):
    r = c.execute('SELECT * FROM billing_reconciliations r WHERE pool_id=? AND NOT EXISTS '
                  '(SELECT 1 FROM billing_reconciliations s WHERE s.supersedes_id=r.id) ORDER BY period_end DESC, id DESC LIMIT 1',
                  (pool_id,)).fetchone()
    return self._recon_view(c, r) if r else None

  def billing_reconciliations(self, actor, is_admin, pool_id=None):
    with self.db.lock:
      c = self.db.conn
      self._billing_operator(c, actor, is_admin)
      rows = c.execute('SELECT * FROM billing_reconciliations' + (' WHERE pool_id=?' if pool_id else '')
                       + ' ORDER BY period_end DESC, id DESC', (pool_id,) if pool_id else ()).fetchall()
      return {'reconciliations': [self._recon_view(c, r) for r in rows]}

  def billing_reconcile(self, actor, is_admin, body):
    if not isinstance(body, dict):
      raise _bad('body must be an object')
    pool_id = body.get('pool_id')
    if type(pool_id) is not int:
      raise _bad('pool_id must be an integer')
    start, end = _ts(body.get('period_start'), 'period_start'), _ts(body.get('period_end'), 'period_end')
    if end <= start:
      raise _bad('period_end must be after period_start')
    legacy = 'official_usd' in body
    if legacy and ('official_amount' in body or body.get('currency', 'USD') != 'USD'):
      raise _bad('official_usd requires USD and cannot be combined with official_amount')
    raw = body.get('official_usd' if legacy else 'official_amount')
    code = currency(body.get('currency', 'USD'))
    official = amount(raw, code, legacy=legacy) if raw is not None else None
    official_tokens = _int_or_none(body.get('official_tokens'), 'official_tokens', 10 ** 14)
    if official is None and official_tokens is None:
      raise _bad('an official amount or token count is required')
    note = scrub_text(body.get('note'), MAX_NOTE) or None if body.get('note') is not None else None
    key = body.get('idempotency_key')
    if key is not None and (not isinstance(key, str) or not TURN_ID_RE.fullmatch(key)):
      raise _bad('idempotency_key must be 1 to 80 letters, digits or ._:-')
    supersedes = body.get('supersedes_id')
    if supersedes is not None and type(supersedes) is not int:
      raise _bad('supersedes_id must be an integer')
    now = self.now()
    if end > now + 60:
      raise _bad('period_end cannot be in the future')
    with self.db.tx() as c:
      self._billing_operator(c, actor, is_admin)
      if key is not None:
        prev = c.execute('SELECT * FROM billing_reconciliations WHERE idempotency_key=?', (key,)).fetchone()
        if prev:
          same = ((prev['pool_id'], prev['period_start'], prev['period_end'], prev['currency'],
                   prev['official_nanos'] if prev['official_nanos'] is not None else prev['official_nusd'], prev['official_tokens'],
                   prev['supersedes_id'], prev['note']) == (pool_id, start, end, code, official, official_tokens, supersedes, note))
          if not same:
            raise ApiError(409, 'idempotency_conflict', 'this idempotency_key was used for a different reconciliation')
          return {'reconciliation': self._recon_view(c, prev), 'replayed': True}
      api_pool(c, pool_id)
      if c.execute('SELECT 1 FROM pool_currencies WHERE pool_id=? AND effective_from>? AND effective_from<?',
                   (pool_id, start, end)).fetchone():
        raise _bad('split the bill at each currency switch', 'currency_boundary')
      check_currency(c, pool_id, code, start)
      if supersedes is not None and not c.execute(
          'SELECT 1 FROM billing_reconciliations r WHERE id=? AND pool_id=? AND currency=? '
          'AND NOT EXISTS (SELECT 1 FROM billing_reconciliations s WHERE s.supersedes_id=r.id)',
          (supersedes, pool_id, code)).fetchone():
        raise _bad('supersedes_id must name an active bill of the same pool and currency')
      if official is not None and c.execute(
          'SELECT 1 FROM billing_reconciliations r WHERE pool_id=? AND currency=? AND id IS NOT ? '
          'AND COALESCE(official_nanos,official_nusd) IS NOT NULL AND period_start<? AND period_end>? '
          'AND NOT EXISTS (SELECT 1 FROM billing_reconciliations s WHERE s.supersedes_id=r.id)',
          (pool_id, code, supersedes, end, start)).fetchone():
        raise ApiError(409, 'bill_overlap', 'supersede the overlapping bill or split the period')
      where = 'pool_id=? AND finished_at>=? AND finished_at<?'
      args = [pool_id, start, end]
      t = self._totals(c, where + ' AND currency=?', [*args, code])
      other = c.execute('SELECT COUNT(*) FROM usage_ledger WHERE ' + where + ' AND currency!=?', (*args,code)).fetchone()[0]
      max_id = c.execute('SELECT COALESCE(MAX(id), 0) FROM usage_ledger').fetchone()[0]
      ledger = t.get('amount_nanos', 0)
      delta = None if official is None else official - ledger
      tokens = t['tokens']
      delta_tokens = None if official_tokens is None or tokens is None or t['missing_turns'] else official_tokens - tokens
      cur = c.execute(
        'INSERT INTO billing_reconciliations(pool_id, period_start, period_end, official_nusd, official_tokens, ledger_nusd, '
        'ledger_tokens, ledger_unpriced_tokens, ledger_max_id, delta_nusd, delta_tokens, note, actor_id, created_at, '
        'supersedes_id, idempotency_key, currency, official_nanos, ledger_nanos, delta_nanos, ledger_missing_turns, '
        'ledger_unpriced_turns, not_comparable_rows) VALUES (' + ','.join('?' * 23) + ')',
        (pool_id, start, end, official if code == 'USD' else None, official_tokens, ledger if code == 'USD' else None,
         tokens, t['unpriced_tokens'], max_id, delta if code == 'USD' else None, delta_tokens, note, actor['id'], now,
         supersedes, key, code, official, ledger, delta, t['missing_turns'], t['unpriced_turns'], other))
      r = c.execute('SELECT * FROM billing_reconciliations WHERE id=?', (cur.lastrowid,)).fetchone()
      return {'reconciliation': self._recon_view(c, r), 'replayed': False}

  def _month_interval(self, c, epoch, start, end):
    """Replace each billed interval once, including late rows. Never net one currency against another."""
    pid, code = epoch['pool_id'], epoch['currency']
    w = 'pool_id=? AND currency=? AND finished_at>=? AND finished_at<?'
    totals = self._totals(c, w, [pid, code, start, end])
    spend = totals.get('amount_nanos', 0)
    bills = c.execute(
      'SELECT id, period_start, period_end, COALESCE(official_nanos, official_nusd) AS official '
      'FROM billing_reconciliations r WHERE pool_id=? AND currency=? AND period_start>=? AND period_end<=? '
      'AND COALESCE(official_nanos, official_nusd) IS NOT NULL AND NOT EXISTS '
      '(SELECT 1 FROM billing_reconciliations s WHERE s.supersedes_id=r.id) ORDER BY period_end DESC,id DESC',
      (pid, code, start, end)).fetchall()
    applied = []
    cutoff = end
    for r in bills:
      if r['period_end'] > cutoff:  # Legacy overlapping snapshots: newest cutoff wins.
        continue
      covered = c.execute('SELECT COALESCE(SUM(COALESCE(cost_nanos,cost_nusd)),0) FROM usage_ledger WHERE ' + w,
                          (pid, code, r['period_start'], r['period_end'])).fetchone()[0]
      spend += r['official'] - covered
      applied.append(r['id'])
      cutoff = r['period_start']
    adjustment = c.execute('SELECT COALESCE(SUM(amount_nanos),0) FROM billing_adjustments '
                           'WHERE pool_id=? AND currency=? AND effective_at>=? AND effective_at<?',
                           (pid, code, start, end)).fetchone()[0]
    spend += adjustment
    # currency_id disambiguates an outgoing cap and a switch stamped in the same clock tick.
    cap = cap_at(c, epoch, end)
    out = {'currency': code, 'start': start, 'spend_nanos': spend, 'amount_nanos': spend, 'amount_text': money(spend, code),
           'adjustment_nanos': adjustment, 'cap_nanos': cap, 'cap_text': money(cap, code),
           'unpriced_turns': totals['unpriced_turns'], 'unpriced_tokens': totals['unpriced_tokens'],
           'missing_turns': totals['missing_turns'], 'reconciliation_ids': applied,
           'reconciliation_id': applied[0] if applied else None,
           'spend_nusd': spend if code == 'USD' else None, 'cap_nusd': cap if code == 'USD' else None,
           'usd': money(spend, code) if code == 'USD' else None}
    if cap:
      if code == 'USD':
        out['cap_usd'] = out['cap_text']
      out.update(used_pct=float((Decimal(spend) * 100 / cap).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)),
                 over_cap=spend >= cap, warning=spend * 5 >= cap * 4)
    return out

  def _month_view(self, c, pool_id, now):
    start = utc_month_start(now)
    epochs = [currency_at(c, pool_id, start)]
    epochs.extend(dict(r) for r in c.execute('SELECT * FROM pool_currencies WHERE pool_id=? AND effective_from>? '
                                            'AND effective_from<=? ORDER BY effective_from', (pool_id, start, now)))
    prior = []
    for current, following in zip(epochs, epochs[1:]):
      end = following['effective_from']
      prior.append({**self._month_interval(c, current, start, end), 'end': end, 'active': False})
      start = end
    return {**self._month_interval(c, epochs[-1], start, math.nextafter(now, math.inf)),
            'resets_at': utc_next_month_start(now), 'previous': prior}

  def billing_set_cap(self, actor, is_admin, pool_id, body):
    if not isinstance(body, dict) or ('monthly_cap_usd' in body) == ('monthly_cap' in body):
      raise _bad('supply one monthly cap, or null to clear')
    legacy = 'monthly_cap_usd' in body
    code = currency(body.get('currency', 'USD' if legacy else None))
    if legacy and code != 'USD':
      raise _bad('monthly_cap_usd requires USD')
    raw = body['monthly_cap_usd' if legacy else 'monthly_cap']
    cap = amount(raw, code, legacy=legacy) if raw is not None else None
    if cap == 0:
      raise _bad('cap must be above zero or null')
    with self.db.tx() as c:
      self._billing_operator(c, actor, is_admin)
      api_pool(c, pool_id)
      now = self.now()
      epoch = check_currency(c, pool_id, code, now)
      c.execute('INSERT INTO pool_caps(pool_id,currency_id,currency,cap_nanos,effective_from,actor_id) VALUES (?,?,?,?,?,?)',
                (pool_id, epoch['id'], code, cap, now, actor['id']))
      c.execute('UPDATE pools SET monthly_cap_nusd=?,monthly_cap_nanos=?,monthly_cap_currency=? WHERE id=?',
                (cap if code == 'USD' else None, cap, code if cap else None, pool_id))
      self.events.append(c, 'pool', id=pool_id, action='updated')
      return {'pool_id': pool_id, 'month': self._month_view(c, pool_id, now)}

  def billing_pool(self, actor, is_admin, pool_id, change=None):
    with self.db.tx() as c:
      self._billing_operator(c, actor, is_admin)
      api_pool(c, pool_id)
      now = self.now()
      if change is not None:
        if not isinstance(change, dict):
          raise _bad('body must be an object')
        code = currency(change.get('currency'))
        at = _ts(change['effective_from'], 'effective_from') if change.get('effective_from') is not None else now
        if at < now:
          raise _bad('a currency switch cannot be backdated')
        latest = c.execute('SELECT currency,effective_from FROM pool_currencies WHERE pool_id=? '
                           'ORDER BY effective_from DESC LIMIT 1', (pool_id,)).fetchone()
        if (latest and at <= latest['effective_from']) or code == (latest['currency'] if latest else 'USD'):
          raise _bad('append a different currency after the latest switch')
        if c.execute('SELECT 1 FROM usage_ledger WHERE pool_id=? AND finished_at>=? UNION ALL '
                     'SELECT 1 FROM billing_reconciliations WHERE pool_id=? AND period_end>? LIMIT 1',
                     (pool_id, at, pool_id, at)).fetchone():
          raise ApiError(409, 'currency_in_use', 'choose a time after already recorded usage and bills')
        c.execute('INSERT INTO pool_currencies(pool_id,currency,effective_from,actor_id,created_at,reason) VALUES (?,?,?,?,?,?)',
                  (pool_id, code, at, actor['id'], now, scrub_text(change.get('reason'), MAX_NOTE) or None))
        self.events.append(c, 'pool', id=pool_id, action='updated')
      active = currency_at(c, pool_id, now)
      history = [currency_at(c, pool_id, 0)] + [dict(r) for r in c.execute(
        'SELECT * FROM pool_currencies WHERE pool_id=? ORDER BY effective_from', (pool_id,))]
      caps = [dict(r) for r in c.execute('SELECT * FROM pool_caps WHERE pool_id=? ORDER BY effective_from DESC,id DESC', (pool_id,))]
      for i, row in enumerate(caps):
        row.update(active=i == 0 and row['currency_id'] == active['id'] and row['cap_nanos'] is not None,
                   cap_text=money(row['cap_nanos'], row['currency']))
      adjustments = [self._adjustment_view(r) for r in c.execute(
        'SELECT * FROM billing_adjustments WHERE pool_id=? ORDER BY effective_at DESC,id DESC', (pool_id,))]
      return {'pool_id': pool_id, 'currency': active['currency'], 'history': history, 'caps': caps,
              'month': self._month_view(c, pool_id, now), 'adjustments': adjustments}

  @staticmethod
  def _adjustment_view(r):
    return {**dict(r), 'amount_text': money(r['amount_nanos'], r['currency'])}

  def billing_adjust(self, actor, is_admin, body):
    with self.db.tx() as c:
      self._billing_operator(c, actor, is_admin)
      if not isinstance(body, dict):
        raise _bad('body must be an object')
      pid = body.get('pool_id')
      api_pool(c, pid)
      now = self.now()
      at = _ts(body['effective_at'], 'effective_at') if body.get('effective_at') is not None else now
      code = currency(body.get('currency'))
      check_currency(c, pid, code, at)
      value = amount(body.get('amount'), code, signed=True)
      reason = scrub_text(body.get('reason'), MAX_NOTE)
      if not value or not reason or at > now:
        raise _bad('a nonzero adjustment needs a reason and cannot be in the future')
      key = body.get('idempotency_key')
      if key is not None:
        if not isinstance(key, str) or not TURN_ID_RE.fullmatch(key):
          raise _bad('invalid idempotency_key')
        prev = c.execute('SELECT * FROM billing_adjustments WHERE idempotency_key=?', (key,)).fetchone()
        if prev:
          if (prev['pool_id'], prev['currency'], prev['amount_nanos'], prev['reason']) != (pid, code, value, reason) or (
              body.get('effective_at') is not None and prev['effective_at'] != at):
            raise ApiError(409, 'idempotency_conflict', 'key already used for a different adjustment')
          return {'adjustment': self._adjustment_view(prev), 'replayed': True}
      cur = c.execute('INSERT INTO billing_adjustments(pool_id,currency,amount_nanos,effective_at,reason,actor_id,created_at,'
                      'idempotency_key) VALUES (?,?,?,?,?,?,?,?)', (pid, code, value, at, reason, actor['id'], now, key))
      r = c.execute('SELECT * FROM billing_adjustments WHERE id=?', (cur.lastrowid,)).fetchone()
      self.events.append(c, 'pool', id=pid, action='updated')
      return {'adjustment': self._adjustment_view(r), 'replayed': False}

  def billing_settings(self, actor, is_admin, body=None):
    with self.db.tx() as c:
      self._billing_operator(c, actor, is_admin)
      if body is not None:
        tz = body.get('timezone') if isinstance(body, dict) else None
        if not isinstance(tz, str) or not tz or len(tz) > 64:
          raise _bad('timezone must be an IANA time zone name')
        name, _ = self._billing_tz(c, tz)
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('billing_timezone', ?)", (name,))
      name, _ = self._billing_tz(c)
    return {'timezone': name, 'ingest': bool(self.settings.billing_ingest), 'catalog_as_of': pricing_catalog()['as_of']}

  # --- connectors (Owner only) ------------------------------------------------------------------------------------

  def connector_health(self):
    m = legatus_manifest()
    with self.db.lock:
      rows = self.db.all("SELECT p.id, p.handle, p.display_name, p.status, pr.instance_id, pr.host, pr.connector, "
                         "pr.connector_release, pr.capabilities, pr.last_checkin_at, pr.online, "
                         "hc.connector_instance_id AS hc_instance_id, hc.fingerprint AS hc_fingerprint, "
                         "hc.host_fingerprint AS hc_host_fingerprint, hc.snapshot_json AS hc_snapshot_json, "
                         "hc.invalid_reason AS hc_invalid_reason, hc.loaded_at AS hc_loaded_at, "
                         "hc.changed_since_load AS hc_changed_since_load, hc.reported_at AS hc_reported_at "
                         "FROM principals p JOIN presence pr ON pr.principal_id=p.id "
                         "LEFT JOIN connector_host_config hc ON hc.principal_id=p.id "
                         "WHERE p.kind='agent' AND p.status='admitted' AND (pr.connector='legatus' OR pr.connector_release IS NOT NULL) "
                         'ORDER BY pr.host, p.display_name')
      aliases = {r['host']: r['display_name'] for r in self.db.all('SELECT host, display_name FROM host_aliases')}
    order = {'floor': 0, 'behind': 1, 'unreported': 2, 'unknown': 3, 'current': 4}
    hosts = {}
    for r in rows:
      release = loads(r['connector_release'])
      caps = loads(r['capabilities'], {})
      state, req, rec = drift_state(release, caps, m)
      h = hosts.setdefault(r['host'] or '', {'host': r['host'], 'display_name': aliases.get(r['host']), 'sessions': []})
      h['sessions'].append({'id': r['id'], 'handle': r['handle'], 'display_name': r['display_name'], 'online': bool(r['online']),
                            'last_checkin_at': r['last_checkin_at'], 'release': release, 'state': state,
                            'missing_required': req, 'missing_recommended': rec,
                            'host_config_capable': isinstance(caps, dict) and caps.get('host_config_v1') is True,
                            'host_config': project_host_config(r)})
    for h in hosts.values():
      h['state'] = min((s['state'] for s in h['sessions']), key=order.get)
      online_host_fps = {
        s['host_config']['host_fingerprint']
        for s in h['sessions']
        if s['online'] and s['host_config']['state'] in ('current', 'stale') and s['host_config']['host_fingerprint']
      }
      h['config_disagreement'] = bool(h['host']) and len(online_host_fps) > 1
      h['host_summary'] = summarize_host_configs(
        h['sessions'],
        host_state=h['state'],
        config_disagreement=h['config_disagreement'],
      )
    return {'manifest': {k: m[k] for k in ('target_tag', 'root_tree', 'legatus_tree', 'legatus_epoch', 'min_protocol',
                                           'required_capabilities', 'recommended_capabilities')},
            'update_command': UPDATE_COMMAND.format(tag=m['target_tag'], tree=m['root_tree']),
            'hosts': sorted(hosts.values(), key=lambda h: (order[h['state']], h['host'] or ''))}

  # --- Owner board projections ------------------------------------------------------------------------------------

  @staticmethod
  def _zero_billed_usd(c, today):
    """Today's estimates covered by a zero USD bill, including rows received after reconciliation.

    Only a zero bill has an unambiguous per-seat allocation. Match the pool at completion even if a
    seat has since moved. Count each row once in case legacy reconciliation intervals overlap.
    """
    pools, seats = {}, {}
    # Keep the small bill table outermost. SQLite can otherwise scan the entire ledger on every refresh.
    rows = c.execute("""
      SELECT pool_id, principal_id, SUM(amount) AS covered FROM (
        SELECT DISTINCT u.id, u.pool_id, u.principal_id, COALESCE(u.cost_nanos, u.cost_nusd) AS amount
        FROM billing_reconciliations r CROSS JOIN usage_ledger u ON u.pool_id=r.pool_id AND u.currency=r.currency
          AND u.finished_at>=MAX(r.period_start, ?) AND u.finished_at<r.period_end
        WHERE r.currency='USD' AND r.period_end>? AND COALESCE(r.official_nanos, r.official_nusd)=0
          AND NOT EXISTS (SELECT 1 FROM billing_reconciliations s WHERE s.supersedes_id=r.id)
      ) GROUP BY pool_id, principal_id
    """, (today, today))
    for pid, sid, covered in rows:
      if covered:
        pools[pid] = pools.get(pid, 0) + covered
        seats[sid] = seats.get(sid, 0) + covered
    return pools, seats

  def owner_billing_projection(self, c, agents, pools, now):
    """Adds the Owner-only labels the board shows: pool.spend and pool.month on API pools, agent.spend on API seats and
    agent.legatus when a seat's Legatus is behind or below the floor. Formatted here, so the cold board stays small."""
    _, tz = self._billing_tz(c)
    today = self._today_start(now, tz)
    m = legatus_manifest()
    pres = {r['principal_id']: r for r in c.execute(
      'SELECT principal_id, billing_mode, connector_release, capabilities FROM presence').fetchall()}
    labels = {}
    pool_zero, seat_zero = self._zero_billed_usd(c, today)
    reporting = {mid for mid, p in pres.items() if (loads(p['capabilities'], {}) or {}).get('usage_ledger') is True}
    # Both board views already derive online via _is_presence_online, including busy grace.
    # Pending applies only to a live attachment. It never qualifies a seat as measured.
    pending = set()
    for a in agents:
      live = a.get('presence') or {}
      if (a['id'] not in reporting and live.get('online') and live['status'].get('attached') is True
          and live['capabilities'].get('usage_pending') is True):
        pending.add(a['id'])
    for pool in pools:
      if pool.get('pool_kind') != 'api':
        continue
      deepseek = pool['provider'] == 'deepseek'
      members = {x['id'] for x in pool.get('members') or []}
      missing = len(members - reporting - pending) if deepseek else len(members - reporting)
      t = self._totals(c, 'pool_id=? AND finished_at>=?', [pool['id'], today])
      telemetry = bool(t['rows']) or missing < len(members)
      pool['spend'] = self._spend_label(t, telemetry, self._covered(c, pool['id'], today, now),
                                        pool_zero.get(pool['id'], 0))
      if deepseek and telemetry and not t['rows']:
        pool['spend']['text'] = 'No usage recorded today'
      if missing and telemetry:  # Task #281: what the total cannot count is a warning line, not part of the text
        note = f"{missing} seat{'' if missing == 1 else 's'} without telemetry"
        pool['spend']['warning'] = ' · '.join(filter(None, (pool['spend']['warning'], note)))
        pool['spend']['tone'] = 'warn'
      cap = c.execute('SELECT monthly_cap_nusd FROM pools WHERE id=?', (pool['id'],)).fetchone()['monthly_cap_nusd']
      epoch = currency_at(c, pool['id'], now)
      pool['currency'] = epoch['currency']
      if cap or epoch['id'] is not None:
        pool['month'] = self._month_view(c, pool['id'], now)
      labels[pool['id']] = pool.get('name') or pool.get('label')
    for a in agents:
      p = pres.get(a['id'])
      pool_id = (a.get('pool') or {}).get('id')
      if pool_id in labels:
        t = self._totals(c, 'principal_id=? AND finished_at>=?', [a['id'], today])
        measured = a['id'] in reporting
        label = self._spend_label(t, True, False, seat_zero.get(a['id'], 0)) if measured or t['rows'] else {}
        a['spend'] = {'text': ' · '.join(filter(None, (labels[pool_id], label.get('text'), label.get('warning'),
                                                    None if measured else 'No telemetry')))}
      elif p is not None and p['billing_mode'] == 'api':
        a['spend'] = {'text': 'API · No telemetry'}
      if p is not None and (a.get('presence') or {}).get('connector') == 'legatus':
        release = loads(p['connector_release'])
        state, req, rec = drift_state(release, loads(p['capabilities'], {}), m)
        a['legatus'] = legatus_label(state, release, req, rec, m)

  @staticmethod
  def _covered(c, pool_id, start, now):
    return bool(c.execute('SELECT 1 FROM billing_reconciliations r WHERE pool_id=? AND COALESCE(official_nanos,official_nusd) IS NOT NULL '
                          'AND period_start<=? AND period_end>=? AND NOT EXISTS '
                          '(SELECT 1 FROM billing_reconciliations s WHERE s.supersedes_id=r.id) LIMIT 1',
                          (pool_id, start, now)).fetchone())

  @staticmethod
  def _spend_label(t, telemetry, reconciled, covered_usd=0):
    """`warning` (unpriced or missing usage) stays apart from `text`, so a narrow pool card gives it its own line."""
    if not telemetry:
      return {'text': 'API · No telemetry', 'chip': None, 'warning': None, 'tone': ''}
    if not t['rows']:
      return {'text': 'Today · no usage', 'chip': 'Reconciled' if reconciled else None, 'warning': None, 'tone': ''}
    groups = list(t['totals_by_currency'].values())
    tokens = '—' if t['tokens'] is None else tok_text(t['tokens']) + ' tok'
    priced = [g for g in groups if g['priced_rows']]
    parts = []
    for g in priced:
      code, value = g['currency'], g['amount_nanos']
      if code == 'USD':
        value -= covered_usd
        if value == 0:
          continue
      amount_text = money(value, code) if value != g['amount_nanos'] else g['amount_text']
      parts.append(('' if reconciled else '~') + amount_text)
    turns = lambda n: f"{n} turn{'' if n == 1 else 's'}"
    warnings = []
    if t['unpriced_turns'] and priced:  # a hidden zero is still priced
      warnings.append(f"{turns(t['unpriced_turns'])} unpriced ({tok_text(t['unpriced_tokens'])} tok)")
    if t['missing_turns']:
      warnings.append(f"{turns(t['missing_turns'])} without usage")
    if not priced and t['unpriced_turns']:
      text, chip = f'Today {tokens} · unpriced', 'API · no price for this model'
    else:
      text = 'Today ' + ' · '.join([*parts, tokens])
      chip = 'Reconciled' if reconciled else 'API Est.'
    if len(groups) == 1 and groups[0]['cached_pct'] is not None and not warnings:
      chip += f" · {groups[0]['cached_pct']}% cached"
    return {'text': text, 'chip': chip, 'warning': ' · '.join(warnings) or None,
            'tone': 'warn' if warnings else 'ok' if reconciled else 'info'}
