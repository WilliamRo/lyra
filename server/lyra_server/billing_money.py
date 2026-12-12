"""Currency metadata, exact amounts and the dated API pool configuration (Task #281)."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP
from functools import lru_cache
from importlib import resources
import json
import re

from .events import ApiError

NANO = 10 ** 9
PREFIX = {'USD': 'US$', 'CNY': 'CN¥', 'JPY': 'JP¥'}
RATE_KEYS = ('input', 'output', 'cache_read', 'cache_write', 'thinking', 'lc_input', 'lc_output')


@lru_cache(maxsize=1)
def currency_list():
  return json.loads(resources.files('lyra_server').joinpath('currencies.json').read_text('utf-8'))


def currency(code):
  if not isinstance(code, str) or code not in currency_list()['currencies']:
    raise ApiError(422, 'bad_currency', 'choose a supported uppercase ISO 4217 currency')
  return code


def units(code):
  data = currency_list()
  return (data['currencies'].get(code) or data['historic'][code])['minor_units']


def amount(value, code, *, rate=False, signed=False, legacy=False):
  """Manual amounts respect minor units. Rates and reported amounts may have up to nine decimals."""
  limit = 100000 if rate else 10 ** 7
  places = 9 if rate else units(code)
  if type(value) not in ((str, int, float) if legacy else (str, int)):
    raise ApiError(422, 'bad_billing', 'use a decimal string for the amount')
  raw = str(value).strip()
  if len(raw) > 48 or (not legacy and not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', raw)):
    raise ApiError(422, 'bad_billing', 'invalid decimal amount')
  try:
    d = Decimal(raw)
  except InvalidOperation:
    raise ApiError(422, 'bad_billing', 'invalid decimal amount') from None
  if not d.is_finite() or d.copy_abs() > limit or (not signed and d < 0) or d.as_tuple().exponent < -places:
    raise ApiError(422, 'bad_billing', f'amount out of range or more than {places} decimal places')
  return int(d * NANO)


def money(nanos, code):
  if nanos is None:
    return None
  n = units(code)
  prefix = PREFIX.get(code, code + ' ')
  value = Decimal(abs(nanos)) / NANO
  step = Decimal(1).scaleb(-n)
  if 0 < value < step:
    return ('> -' if nanos < 0 else '< ') + prefix + f'{step:.{n}f}'
  rounded = value.quantize(step, rounding=ROUND_HALF_UP if code == 'USD' else ROUND_HALF_EVEN)
  return ('-' if nanos < 0 else '') + prefix + f'{rounded:,.{n}f}'


def api_pool(c, pool_id):
  if type(pool_id) is not int or not 0 < pool_id < 2**63:
    raise ApiError(422, 'bad_billing', 'pool_id must be a positive integer')
  pool = c.execute('SELECT * FROM pools WHERE id=?', (pool_id,)).fetchone()
  if not pool or not (pool['account_key'] or '').startswith('api:'):
    raise ApiError(404, 'not_found', 'no such API pool')
  return pool


def currency_at(c, pool_id, at):
  row = c.execute('SELECT * FROM pool_currencies WHERE pool_id=? AND effective_from<=? '
                  'ORDER BY effective_from DESC LIMIT 1', (pool_id, at)).fetchone()
  return dict(row) if row else {'id': None, 'pool_id': pool_id, 'currency': 'USD', 'effective_from': 0}


def check_currency(c, pool_id, code, at):
  epoch = currency_at(c, pool_id, at)
  if currency(code) != epoch['currency']:
    raise ApiError(422, 'currency_mismatch', 'use the pool currency in effect at that time')
  return epoch


def cap_at(c, epoch, at):
  r = c.execute('SELECT cap_nanos FROM pool_caps WHERE pool_id=? AND currency_id IS ? AND effective_from<=? '
                'ORDER BY effective_from DESC,id DESC LIMIT 1', (epoch['pool_id'], epoch['id'], at)).fetchone()
  return r[0] if r else None
