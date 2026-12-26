"""Task #264 Batch B: schema v38, API spend ingest and pricing, API pools, reconciliation, the soft monthly cap, Legatus
drift, the Owner-only board labels and the role matrix (Owner, admitted Consul, Senator, plain agent, guest)."""
from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import json
import re
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
SERVER = TESTS_DIR.parent
ROOT = SERVER.parent
for _p in (SERVER, TESTS_DIR):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from schema_fixtures import as_v47
from lyra_server import backup, billing  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from lyra_server.registry import clean_capabilities, clean_usage  # noqa: E402
from test_server import Client, PASSWORD, ServerCase, tmpdir  # noqa: E402

KEY_A, KEY_B = '1' * 32, '2' * 32
OLD_TREE = next(t for t, i in billing.legatus_manifest()['known'].items() if i['epoch'] == 1)


def load_script(name):
  spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def keys_named(obj, names, path=''):
  found = []
  if isinstance(obj, dict):
    for k, v in obj.items():
      if k in names:
        found.append(path + '/' + k)
      found.extend(keys_named(v, names, path + '/' + str(k)))
  elif isinstance(obj, list):
    for i, v in enumerate(obj):
      found.extend(keys_named(v, names, f'{path}[{i}]'))
  return found


BILLING_KEYS = {'spend', 'legatus', 'connector_release', 'billing_mode', 'cost_nusd', 'monthly_cap_nusd', 'month'}


# --- schema, bundled data, downgrade -----------------------------------------------------------------------------------

class BillingSchemaTests(unittest.TestCase):
  def fresh(self):
    d = Path(tmpdir())
    self.addCleanup(shutil.rmtree, d, True)
    path = d / 'lyra.sqlite'
    Database(path).close()
    return path

  def test_v37_database_migrates_to_38_and_is_idempotent(self):
    self.assertEqual(SCHEMA_VERSION, 71)
    for table in ('usage_ledger', 'price_overrides', 'billing_reconciliations'):
      self.assertIn(table, backup.TABLES)
    path = self.fresh()
    conn = sqlite3.connect(str(path))
    conn.executescript('DROP TABLE billing_reconciliations; DROP TABLE price_overrides; DROP TABLE usage_ledger; '
                       'ALTER TABLE pools DROP COLUMN monthly_cap_nusd; ALTER TABLE presence DROP COLUMN connector_release; '
                       "ALTER TABLE presence DROP COLUMN billing_mode; UPDATE meta SET value='37' WHERE key='schema_version';")
    conn.commit()
    conn.close()
    for _ in range(2):                                       # the second open is a no-op on a v38 database
      db = Database(path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '71')
        self.assertIn('monthly_cap_nusd', [r[1] for r in db.conn.execute('PRAGMA table_info(pools)')])
        cols = [r[1] for r in db.conn.execute('PRAGMA table_info(presence)')]
        self.assertTrue({'connector_release', 'billing_mode'} <= set(cols))
        ledger = [r[1] for r in db.conn.execute('PRAGMA table_info(usage_ledger)')]
        self.assertEqual(ledger[:5], ['id', 'principal_id', 'turn_id', 'line_no', 'payload_hash'])
        idx = {r[1] for r in db.conn.execute("SELECT type, name FROM sqlite_master WHERE type='index'")}
        self.assertTrue({'idx_usage_principal_time', 'idx_usage_scope_time', 'idx_usage_task_time'} <= idx)
      finally:
        db.close()

  def test_downgrade_exports_everything_v38_added_and_keeps_other_writes(self):
    path = self.fresh()
    db = Database(path)
    now = 1796000000.0
    with db.tx() as c:
      c.execute("INSERT INTO principals(id, kind, handle, display_name, status, created_at) VALUES (50, 'agent', 'seat', 'Seat', 'admitted', ?)", (now,))
      c.execute("INSERT INTO pools(id, provider, label, created_at, account_key, monthly_cap_nusd) VALUES (9, 'anthropic', 'Anthropic API', ?, ?, ?)",
                (now, 'api:' + KEY_A, 5 * 10 ** 9))
      c.execute('UPDATE principals SET pool_id=9, pool_account_key=? WHERE id=50', ('api:' + KEY_A,))
      c.execute("INSERT INTO presence(principal_id, billing_mode, connector_release) VALUES (50, 'api', '{\"tag\":\"x\"}')")
      c.execute("INSERT INTO usage_ledger(principal_id, turn_id, line_no, payload_hash, pool_id, provider, model, input_tokens, "
                "cost_nusd, cost_source, finished_at, received_at) VALUES (50, 't1', 0, 'h', 9, 'anthropic', 'claude-opus-5-5', 10, 40000, 'catalog', ?, ?)", (now, now))
      c.execute("INSERT INTO price_overrides(provider, model, effective_from, input_nusd_mtok, output_nusd_mtok, actor_id, created_at) "
                "VALUES ('openai', 'gpt-x', ?, 1, 2, 50, ?)", (now, now))
      c.execute("INSERT INTO billing_reconciliations(pool_id, period_start, period_end, official_nusd, ledger_nusd, ledger_tokens, "
                "ledger_unpriced_tokens, ledger_max_id, actor_id, created_at) VALUES (9, ?, ?, 1, 0, 0, 0, 1, 50, ?)", (now - 10, now, now))
      c.execute("INSERT INTO meta(key, value) VALUES ('billing_timezone', 'Asia/Kuala_Lumpur')")
      c.execute("INSERT INTO principals(id, kind, handle, display_name, status, created_at) VALUES (51, 'agent', 'later', 'Later', 'admitted', ?)", (now,))
    db.close()
    as_v47(path)
    self.assertEqual(load_script('downgrade_v47').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(path), '--export', str(path.parent / 'path-v45.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(path), '--export', str(path.parent / 'path-v44.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(path), '--export', str(path.parent / 'path-v43.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v42').main(
      [str(path), '--export', str(path.parent / 'path-v42.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v41').main(
      [str(path), '--export', str(path.parent / 'path-v41.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v40').main(
      [str(path), '--export', str(path.parent / 'billing.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v39').main(
      [str(path), '--export', str(path.parent / 'corrections.json'), '--yes']), 0)
    script = load_script('downgrade_v38')
    export = path.parent / 'export.json'
    self.assertEqual(script.main([str(path), '--export', str(export)]), 0)           # dry run changes nothing
    self.assertFalse(export.exists())
    self.assertEqual(script.main([str(path), '--export', str(export), '--yes']), 0)
    data = json.loads(export.read_text())
    self.assertEqual([len(data['tables'][t]) for t in script.TABLES], [1, 1, 1])
    self.assertEqual(data['api_pools'][0]['account_key'], 'api:' + KEY_A)
    self.assertEqual(data['api_pool_members'][0]['id'], 50)
    self.assertEqual(data['pool_caps'], [{'id': 9, 'monthly_cap_nusd': 5 * 10 ** 9}])
    self.assertEqual(data['billing_timezone'], 'Asia/Kuala_Lumpur')
    conn = sqlite3.connect(str(path))
    try:
      self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '37')
      tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
      self.assertFalse(tables & set(script.TABLES))
      self.assertNotIn('monthly_cap_nusd', [r[1] for r in conn.execute('PRAGMA table_info(pools)')])
      self.assertFalse({'connector_release', 'billing_mode'} & {r[1] for r in conn.execute('PRAGMA table_info(presence)')})
      self.assertEqual(conn.execute('SELECT pool_id FROM principals WHERE id=50').fetchone()[0], None)
      self.assertEqual(conn.execute('SELECT COUNT(*) FROM principals').fetchone()[0], 2)     # later writes stay
    finally:
      conn.close()
    self.assertEqual(script.main([str(path), '--export', str(path.parent / 'again.json'), '--yes']), 2)   # not v38 any more
    db = Database(path)                                     # the current server migrates it again
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '71')
    finally:
      db.close()

  def test_v40_migrates_populated_v39_replays_old_hash_and_round_trips(self):
    path = self.fresh()
    as_v47(path)
    self.assertEqual(load_script('downgrade_v47').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(path), '--export', str(path.parent / 'path-v45-b.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(path), '--export', str(path.parent / 'path-v44-b.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(path), '--export', str(path.parent / 'path-v43.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v42').main(
      [str(path), '--export', str(path.parent / 'path-v42.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v41').main(
      [str(path), '--export', str(path.parent / 'path-v41.json'), '--yes']), 0)
    script = load_script('downgrade_v40')
    args = [str(path), '--export', str(path.parent / 'empty.json'), '--yes']
    self.assertEqual(script.main(args), 0)
    # This digest was generated by the v39 cleaner. A change in key order also breaks retries.
    old_hash = '56265dc7a8f37d1fec08032382b9aba330b083759950d10e70aadccaff5aab52'
    now = 1796000000
    c = sqlite3.connect(path)
    try:
      c.executescript("""
        INSERT INTO principals(id,kind,handle,display_name,status,created_at) VALUES(50,'agent','seat','Seat','admitted',1);
        INSERT INTO pools(id,provider,label,created_at,account_key,monthly_cap_nusd)
          VALUES(9,'anthropic','API',1,'api:fake',5000000000);
        UPDATE principals SET pool_id=9 WHERE id=50;
        INSERT INTO presence(principal_id,provider) VALUES(50,'anthropic');
        INSERT INTO billing_reconciliations(id,pool_id,period_start,period_end,official_nusd,ledger_nusd,ledger_tokens,
          ledger_unpriced_tokens,ledger_max_id,actor_id,created_at,supersedes_id)
          VALUES(1,9,1,2,50,40,1,0,1,50,3,NULL),(2,9,1,2,55,40,1,0,1,50,4,1);
      """)
      c.execute("INSERT INTO usage_ledger(principal_id,turn_id,line_no,payload_hash,pool_id,provider,model,input_tokens,"
                "native_cost_nusd,cost_nusd,cost_source,finished_at,received_at) "
                "VALUES(50,'legacy',0,?,9,'anthropic','x',3,1,1,'native',?,?)", (old_hash,now,now))
      c.commit()
      old = c.execute('SELECT * FROM usage_ledger').fetchone()
    finally:
      c.close()
    db = Database(path)
    try:
      self.assertEqual(db._version(), 71)
      self.assertEqual(tuple(db.one('SELECT * FROM usage_ledger'))[:len(old)], old)
      self.assertEqual(db.one('SELECT cap_nanos FROM pool_caps')[0], 5000000000)
      self.assertEqual(db.one('SELECT supersedes_id FROM billing_reconciliations WHERE id=2')[0], 1)
      self.assertEqual(db.all('PRAGMA foreign_key_check'), [])
      app = billing.BillingMixin()
      app.db, app.now, app.settings = db, lambda:now, mock.Mock(billing_ingest=True)
      app.events = mock.Mock()
      actor = {'id':50}
      app.billing_pool(actor, True, 9, {'currency':'CNY','effective_from':now+1})
      row = {'turn_id':'legacy','model':'x','input_tokens':3,'finished_at':now,'cost_usd':'0.0000000005'}
      self.assertEqual(app.ingest_usage(actor, {'rows':[row]})['results'][0]['status'], 'duplicate')
      self.assertEqual(tuple(db.one('SELECT * FROM usage_ledger'))[:len(old)], old)
      app.now = lambda:now+5
      new = dict(row,turn_id='new',finished_at=now+2)
      self.assertEqual(app.ingest_usage(actor, {'rows':[new]})['created'], 1)
      app.billing_reconcile(actor,True,{'pool_id':9,'currency':'CNY','official_amount':'1.20',
                                       'period_start':now+1,'period_end':now+4})
    finally:
      db.close()
    snap, dest = path.parent/'snap.sqlite', path.parent/'restored.sqlite'
    self.assertEqual(backup.backup(path,snap)['rows'], backup.restore(snap,dest)['rows'])
    self.assertTrue(set(script.TABLES) <= backup.row_counts(dest).keys())
    as_v47(dest)
    self.assertEqual(load_script('downgrade_v47').main([str(dest), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(dest), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(dest), '--export', str(dest.parent / 'dest-v45.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(dest), '--export', str(dest.parent / 'dest-v44.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(dest), '--export', str(dest.parent / 'dest-v43.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v42').main(
      [str(dest), '--export', str(dest.parent / 'dest-v42.json'), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v41').main(
      [str(dest), '--export', str(dest.parent / 'dest-v41.json'), '--yes']), 0)
    before = backup.row_counts(dest)
    args = [str(dest),'--export',str(path.parent/'export.json')]
    self.assertEqual(script.main(args), 0)
    with mock.patch.object(script.os, 'fsync', side_effect=OSError('disk full')), self.assertRaises(OSError):
      script.main(args+['--yes'])
    self.assertEqual(script.main(args+['--yes']), 2)
    self.assertEqual(backup.row_counts(dest), before)
    args[2] = str(path.parent/'native.json')
    self.assertEqual(script.main(args+['--yes']), 0)
    tables = json.loads(Path(args[2]).read_text(encoding='utf-8'))['tables']
    self.assertEqual(tables['billing_reconciliations'][-1]['official_nanos'], 1200000000)
    self.assertIsNone(tables['billing_reconciliations'][-1]['official_tokens'])
    self.assertEqual(tables['usage_ledger'][-1]['currency'], 'CNY')
    self.assertEqual(backup.row_counts(dest)['usage_ledger'], 1)
    for _ in range(2):
      db = Database(dest)
      try:
        self.assertEqual(tuple(db.one('SELECT * FROM usage_ledger'))[:len(old)], old)
        self.assertEqual(db.all('PRAGMA foreign_key_check'), [])
      finally:
        db.close()

  def test_bundled_catalog_and_manifest_are_package_data(self):
    text = (SERVER / 'pyproject.toml').read_text()
    line = re.search(r'^lyra_server = \[(.*)\]$', text, re.M).group(1)
    for name in ('schema.sql', 'pricing_catalog.json', 'currencies.json', 'legatus_manifest.json'):
      self.assertIn(f'"{name}"', line)
      self.assertTrue((SERVER / 'lyra_server' / name).is_file())
    cat = billing.pricing_catalog()
    self.assertRegex(cat['as_of'], r'^\d{4}-\d{2}-\d{2}$')
    self.assertIn('anthropic/claude-opus-5-5', cat['models'])
    m = billing.legatus_manifest()
    # Task #499 promotes live-20261226-494-1 with a soft usage_ledger recommendation only.
    self.assertEqual((m['target_tag'], m['root_tree'], m['legatus_tree']),
                     ('live-20261226-494-1', '43eb0d3d39888602ecf3815ac950d1db20a610ce',
                      '0842145a6eddf1d66cc088ffcb2b2e83017f10d2'))
    self.assertEqual(m['legatus_epoch'], 92)
    for older in ('eaac023cadcbd1602ada099e48e13f6662509fad', '295d665925d5ca7a3658506a9b71cb483e0f86c1',
                  '2793b8e704c57555d853ecac75b17a2f2662b070', '390ec92fb686dd88f57aa43d0703947d27dbb8cb',
                  'bdad8fe811b28ba0474b55a2e8e5ad5d57394b30', 'b28e11fff400ad42b72693d4e74af7b7e9359bc6',
                  '01c373469cb654f1040a2c75a9b41ff9de9647fa', '1247cf9c5b32ab93e1701febe2191f5c298f6f3d',
                  '425d395b56681958d150c23631e2b668f214dc52', '31bb8df983c3c07314893f5ba6a22c53c5d9e5fe',
                  'c9eca85acc0a3a7b7a8e3cc96198968d7cc69f89', 'b0c54bef3ce5b928043fbbca6cdd856c85b0b088',
                  '0358692561b242108924c37afe87859426ef2695', 'bfa3c276079f9ed3a09527fdb89f96e92e7b31ca',
                  '2ccaa4c623f816245c593364d36902b955bfb584', '8b37d71bf28fb3a8ac27ab13cbd9d87b8c7ed7a7',
                  '6875637f6f6a501422aab0c9c5f74cefbc3c0e10', '89f5c54d7c52bb44ab1825d066ee61696bde5bf3',
                  '4b8951e1521cdb48f7f852131022e550adf38bd0', '76b5870fb0394ffd2da72ee26c0e3084110459cf',
                  '5daa013112643d678259733052ddd62a6ddd6e87', 'b1a2506d31ef4f66af86a6ab18f3a68fb1b23026'):
      self.assertLess(m['known'][older]['epoch'], m['legatus_epoch'])
    self.assertEqual(m['known']['d9caa029387c40dd604da6aa1c7f798ce473e053']['epoch'], m['legatus_epoch'] - 1)
    self.assertEqual((m['min_protocol'], m['required_capabilities'], m['recommended_capabilities']), (1, [], ['usage_ledger']))
    self.assertEqual(m['legatus_epoch'], max(i['epoch'] for i in m['known'].values()))
    self.assertEqual(len({i['epoch'] for i in m['known'].values()}), len(m['known']))      # epochs are distinct
    self.assertEqual(sorted(i['epoch'] for i in m['known'].values()), list(range(1, m['legatus_epoch'] + 1)))


# --- pricing -----------------------------------------------------------------------------------------------------------

class PricingTests(unittest.TestCase):
  def setUp(self):
    d = Path(tmpdir())
    self.addCleanup(shutil.rmtree, d, True)
    self.db = Database(d / 'lyra.sqlite')
    self.addCleanup(self.db.close)
    with self.db.tx() as c:
      c.execute("INSERT INTO principals(id, kind, handle, display_name, status, created_at) VALUES (5, 'owner', 'o', 'O', 'admitted', 0)")

  def row(self, **kw):
    r = {'provider': 'anthropic', 'model': 'claude-opus-5-5', 'finished_at': 1796000000.0, 'long_context': False,
         'native_cost_nusd': None, 'native_verified': False, **{f: None for f in billing.TOKEN_FIELDS}}
    r.update(kw)
    return r

  def test_model_names_resolve_to_catalog_keys(self):
    self.assertEqual(billing.canonical_model('models/Gemini-3.1-Pro (high)'), 'gemini-3.1-pro')
    self.assertEqual(billing.canonical_model('claude-opus-5-5[1m]'), 'claude-opus-5-5')
    self.assertEqual(billing.canonical_model('gpt-5.5-codex xhigh'), 'gpt-5.5-codex')
    self.assertEqual(billing.canonical_model('claude-haiku-4-5-20251001'), 'claude-haiku-4-5')
    self.assertEqual(billing.model_keys('Claude-Opus-5-5')[0], 'claude-opus-5-5')

  def test_catalog_price_in_nano_usd_with_buckets_and_long_context(self):
    with self.db.lock:
      c = self.db.conn
      # Opus 5.5: $4 in, $20 out, $0.20 cache read, $5 cache write per MTok; thinking at the output rate.
      cost, src, ref = billing.price_row(c, self.row(input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=2_000_000,
                                                     cache_write_tokens=10_000, thinking_tokens=50_000))
      self.assertEqual((src, ref), ('catalog', 'catalog:2026-11-03:anthropic/claude-opus-5-5'))
      self.assertEqual(cost, int((Decimal(4) + Decimal(2) + Decimal('0.4') + Decimal('0.05') + Decimal(1)) * 10 ** 9))
      # Haiku 5.5 long-context request: the long-context rates apply.
      cost, src, _ = billing.price_row(c, self.row(model='claude-haiku-5-5', input_tokens=200_000, long_context=True))
      self.assertEqual((cost, src), (100_000_000, 'catalog'))
      cost, _, _ = billing.price_row(c, self.row(model='claude-haiku-5-5', input_tokens=200_000))
      self.assertEqual(cost, 20_000_000)
      self.assertEqual(billing.price_row(c, self.row(model='claude-haiku-5-5', output_tokens=1))[0], 500)
    # Rounding happens once per row, half up: 1.5 nano-USD per token.
    self.assertEqual(billing.row_cost({'input_tokens': 1}, {'input': Decimal(1_500_000), 'output': Decimal(0)}), 2)
    self.assertEqual(billing.row_cost({'input_tokens': 3}, {'input': Decimal(1_500_000), 'output': Decimal(0)}), 5)

  def test_precedence_native_then_override_then_catalog_then_unpriced(self):
    with self.db.tx() as c:
      self.assertEqual(billing.price_row(c, self.row(input_tokens=10, native_cost_nusd=7))[:2], (7, 'native'))
      # An unverified zero falls through; a provider-verified zero is the price.
      self.assertEqual(billing.price_row(c, self.row(input_tokens=1000, native_cost_nusd=0))[1], 'catalog')
      self.assertEqual(billing.price_row(c, self.row(input_tokens=1000, native_cost_nusd=0, native_verified=True))[:2], (0, 'native'))
      c.execute("INSERT INTO price_overrides(provider, model, effective_from, input_nusd_mtok, output_nusd_mtok, actor_id, created_at) "
                "VALUES ('anthropic', 'claude-opus-5-5', 1796000000, 1000000000, 1000000000, 5, 0)")
      self.assertEqual(billing.price_row(c, self.row(input_tokens=1_000_000))[:2], (10 ** 9, 'override'))
      self.assertEqual(billing.price_row(c, self.row(input_tokens=1_000_000, finished_at=1795999999.0))[1], 'catalog')
      c.execute('UPDATE price_overrides SET revoked_at=1')
      self.assertEqual(billing.price_row(c, self.row(input_tokens=1_000_000))[1], 'catalog')
      self.assertEqual(billing.price_row(c, self.row(provider='openai', model='gpt-9', input_tokens=5)), (None, 'unpriced', None))

  def test_quota_windows_get_their_length(self):
    usage = clean_usage({'metrics': [
      {'name': '5-hour window', 'used_pct': 10}, {'name': 'Gemini Weekly', 'remaining_pct': 5}, {'name': 'Daily window', 'used_pct': 1},
      {'name': 'Monthly window', 'used_pct': 1}, {'name': 'Overage', 'used_pct': 1}, {'name': 'Custom', 'used_pct': 1, 'window_sec': 7200},
      {'name': 'Bad', 'used_pct': 1, 'window_sec': 5}]})
    self.assertEqual([m.get('win') for m in usage['metrics']], [18000, 604800, 86400, 2592000, None, 7200, None])


# --- the API -----------------------------------------------------------------------------------------------------------

class BillingApiTests(ServerCase):
  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    now = datetime.now(timezone.utc)
    cls.clock.t = datetime(now.year, now.month, 15, 12, tzinfo=timezone.utc).timestamp()   # mid-month: stable month math

  _n = 0

  def setUp(self):
    BillingApiTests._n += 1
    n = BillingApiTests._n
    self.app.settings.billing_ingest = True
    self.o = self.owner()
    self.key = f'{n:032x}'                            # one API key, so one API pool, per test
    self.seat = self.agent(self.o, f'apiseat{n}', provider='anthropic')
    self.api_checkin(self.seat, self.key)
    self.consul = self.agent(self.o, f'consul{n}')
    self.senator = self.agent(self.o, f'senator{n}')
    self.plain = self.agent(self.o, f'plain{n}')
    with self.app.db.tx() as c:                      # one class-wide server: free the Consul seats for this test
      c.execute("UPDATE principals SET role=NULL, consul_since=NULL WHERE role='consul'")
    self.api(self.o, 'POST', 'senate/consul', {'principal_id': self.consul.pid})
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': self.senator.pid})
    self.pool_id = self.app.db.one('SELECT pool_id FROM principals WHERE id=?', (self.seat.pid,))[0]

  def api_checkin(self, a, key, **extra):
    return self.checkin(a, provider='anthropic', connector='legatus', billing_mode='api',
                        api_account={'provider': 'anthropic', 'key': key},
                        capabilities={'usage_ledger': True}, **extra)

  def rows(self, n=1, turn='t1', **kw):
    base = {'turn_id': turn, 'model': 'claude-opus-5-5', 'input_tokens': 1000, 'output_tokens': 100,
            'finished_at': self.clock() - 60}
    return [{**base, 'line_no': i, **kw} for i in range(n)]

  def post(self, client, rows, expected=200):
    return self.api(client, 'POST', 'usage/turns', {'rows': rows}, expected=expected)

  _guests = 0

  def guest(self):
    BillingApiTests._guests += 1
    name = f'billguest{BillingApiTests._guests}'
    for k in ('guest-code-ip:127.0.0.1', 'guest-ip:127.0.0.1'):
      self.app.throttle.clear(k)
    code = self.api(self.o, 'POST', 'admin/guests/invites', {'label': name})['code']
    g = Client(self.base)
    self.api(g, 'POST', 'auth/guest/signup', {'code': code, 'username': name, 'password': PASSWORD})
    return g

  # --- API pools, ingest ---

  def test_api_seat_joins_its_key_pool_and_a_second_key_gets_another(self):
    pool = self.app.db.one('SELECT * FROM pools WHERE id=?', (self.pool_id,))
    self.assertEqual((pool['account_key'], pool['label']), ('api:' + self.key, 'Anthropic API'))
    kinds = {p['id']: p['pool_kind'] for prov in self.app.usage_view() for p in prov['pools']}
    self.assertEqual(kinds[self.pool_id], 'api')
    other = self.agent(self.o, f'apiother{self._n}', provider='anthropic')
    self.api_checkin(other, self.key)
    self.assertEqual(self.app.db.one('SELECT pool_id FROM principals WHERE id=?', (other.pid,))[0], self.pool_id)
    self.api_checkin(other, KEY_B)
    self.assertNotEqual(self.app.db.one('SELECT pool_id FROM principals WHERE id=?', (other.pid,))[0], self.pool_id)
    # Back to subscription: it leaves the API pool.
    self.checkin(other, provider='anthropic')
    self.assertIsNone(self.app.db.one('SELECT pool_id FROM principals WHERE id=?', (other.pid,))[0])
    # The key itself is never stored, only the connector's HMAC under the API prefix.
    self.assertFalse(self.app.db.one("SELECT COUNT(*) FROM pools WHERE account_key=?", (self.key,))[0])

  def test_api_restart_omission_preserves_pool_for_immediate_drain(self):
    self.checkin(self.seat, provider='anthropic', billing_mode='api')
    self.post(self.seat, self.rows(turn='restart'))
    row = self.app.db.one('SELECT pool_id FROM usage_ledger WHERE principal_id=? AND turn_id=?',
                          (self.seat.pid, 'restart'))
    self.assertEqual(row['pool_id'], self.pool_id)

  def test_api_explicit_account_or_provider_change_replaces_old_binding(self):
    def pool():
      return self.api(self.seat, 'GET', 'me')['principal']['pool_id']

    self.api_checkin(self.seat, KEY_B)
    self.assertIsNotNone(pool())
    self.assertNotEqual(pool(), self.pool_id)
    for change in ({'api_account': None}, {'api_account': {'key': 'invalid'}},
                   {'provider': 'deepseek'}, {'billing_mode': 'subscription'}, {'billing_mode': 'local'}):
      with self.subTest(change=change):
        self.api_checkin(self.seat, self.key)
        self.checkin(self.seat, **dict({'provider': 'anthropic', 'billing_mode': 'api'}, **change))
        self.assertIsNone(pool())

  def test_partial_telemetry_keeps_measured_pool_and_seat_totals(self):
    other = self.agent(self.o, f'missing{self._n}', provider='anthropic')
    self.checkin(other, provider='anthropic', billing_mode='api',
                 api_account={'provider': 'anthropic', 'key': self.key})
    self.post(self.seat, self.rows(input_tokens=12, output_tokens=3))
    for missing in (1, 2):
      board = self.api(self.o, 'GET', 'board')
      pool = next(p for p in board['pools'] if p['id'] == self.pool_id)
      labels = {a['id']: a['spend']['text'] for a in board['agents'] if 'spend' in a}
      self.assertIn('15 tok', pool['spend']['text'])
      self.assertIn(f'{missing} seat', pool['spend']['warning'])
      self.assertIn('15 tok', labels[self.seat.pid])
      self.assertIn('No telemetry', labels[other.pid])
      self.assertNotIn('0 tok', labels[other.pid])
      self.checkin(self.seat, provider='anthropic', billing_mode='api')

  def test_api_pool_kind_reaches_me_get_me_and_teammates_without_billing(self):
    # Batch D: a connector that joined its key's pool must see pool_kind 'api', or its start gate refuses the seat.
    me = self.api(self.seat, 'GET', 'me')['principal']
    self.assertEqual((me['pool_id'], me['pool_kind']), (self.pool_id, 'api'))
    from lyra_server.mcp_tools import _h_get_me
    row = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.seat.pid,))
    self.assertEqual(_h_get_me(self.app, row, {})[2]['structuredContent']['principal']['pool_kind'], 'api')
    self.assertEqual(self.api(self.plain, 'GET', 'me')['principal']['pool_kind'], None)
    mates = self.api(self.plain, 'GET', 'teammates')
    mate = next(t for t in (mates['teammates'] if isinstance(mates, dict) else mates) if t['handle'] == self.seat.handle)
    self.assertEqual(mate['pool'], {'id': self.pool_id, 'provider': 'anthropic', 'label': 'Anthropic API', 'pool_kind': 'api'})
    self.assertEqual(keys_named(mates, BILLING_KEYS), [])
    self.assertEqual(self.checkin(self.seat)['features']['api_pools'], 1)

  def test_ingest_is_idempotent_flags_conflicts_and_validates(self):
    out = self.post(self.seat, self.rows(2))
    self.assertEqual([r['status'] for r in out['results']], ['created', 'created'])
    self.assertEqual(out['results'][0]['cost_source'], 'catalog')
    again = self.post(self.seat, self.rows(2))
    self.assertEqual([r['status'] for r in again['results']], ['duplicate', 'duplicate'])
    changed = self.post(self.seat, self.rows(2, output_tokens=101))
    self.assertEqual([r['status'] for r in changed['results']], ['conflict', 'conflict'])
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM usage_ledger WHERE principal_id=?', (self.seat.pid,))[0], 2)
    bad = self.post(self.seat, [{'turn_id': 'x', 'model': 'm', 'finished_at': self.clock()},           # no tokens
                                {'turn_id': 'y', 'model': 'm', 'input_tokens': -1, 'finished_at': self.clock()},
                                {'turn_id': 'z', 'model': 'm', 'input_tokens': 1, 'finished_at': self.clock() - 40 * 86400},
                                {'turn_id': '', 'model': 'm', 'input_tokens': 1, 'finished_at': self.clock()},
                                {'turn_id': 'w', 'line_no': 0, 'model': 'm', 'input_tokens': 1, 'finished_at': self.clock()},
                                {'turn_id': 'w', 'line_no': 0, 'model': 'm', 'input_tokens': 2, 'finished_at': self.clock()}])
    self.assertEqual({r['status'] for r in bad['results']}, {'invalid'})
    self.post(self.seat, self.rows(101, turn='big'), expected=413)
    self.app.settings.billing_ingest = False
    self.post(self.seat, self.rows(1, turn='off'), expected=503)
    common = {'api_pools': 1, 'guest_read_redaction': 1, 'memory_delta': 1, 'skills': 1, 'legatus_release': 1}
    self.assertEqual(self.checkin(self.seat)['features'], {**common, 'usage_ledger': 0})
    self.app.settings.billing_ingest = True
    self.assertEqual(self.checkin(self.seat)['features'], {**common, 'usage_ledger': 1})

  def test_attribution_comes_from_the_seats_own_delivery(self):
    mine = self.api(self.o, 'POST', 'messages', {'to': self.seat.pid, 'body': 'please work'})['message']
    theirs = self.api(self.o, 'POST', 'messages', {'to': self.plain.pid, 'body': 'not yours'})['message']
    self.post(self.seat, self.rows(1, turn='a1', message_id=mine['id']))
    self.post(self.seat, self.rows(1, turn='a2', message_id=theirs['id']))
    got = {r['turn_id']: (r['conversation_id'], r['message_id']) for r in self.app.db.all(
      "SELECT turn_id, conversation_id, message_id FROM usage_ledger WHERE turn_id IN ('a1', 'a2') AND principal_id=?", (self.seat.pid,))}
    self.assertEqual(got['a1'], (mine['conversation_id'], mine['id']))
    self.assertEqual(got['a2'], (None, None))
    # A task chat: the seat's delivery row gives the task as well.
    proj = self.api(self.o, 'POST', 'projects', {'name': f'Spend {self._n}', 'member_ids': [self.seat.pid, self.plain.pid]})['project']
    task = self.api(self.o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Priced work', 'assignee_ids': [self.seat.pid]})['task']
    ask = self.api(self.o, 'POST', f"conversations/{task['conversation_id']}/messages",
                   {'body': f'@{self.seat.handle} @{self.plain.handle} please build it'})['message']
    self.assertTrue(self.app.db.one('SELECT 1 FROM message_deliveries WHERE message_id=? AND recipient_id=?', (ask['id'], self.seat.pid)))
    self.post(self.seat, self.rows(1, turn='a3', message_id=ask['id']))
    row = self.app.db.one("SELECT task_id, conversation_id FROM usage_ledger WHERE turn_id='a3' AND principal_id=?", (self.seat.pid,))
    self.assertEqual((row['task_id'], row['conversation_id']), (task['id'], task['conversation_id']))

  # --- roles ---

  def test_role_matrix(self):
    consul = Client(self.base, origin=None)
    consul.token = self.consul.token
    senator = Client(self.base, origin=None)
    senator.token = self.senator.token
    plain = Client(self.base, origin=None)
    plain.token = self.plain.token
    g = self.guest()
    reads = ['billing/usage?period=today', 'billing/prices', 'billing/reconciliations', 'billing/settings']
    for path in reads:
      for who, expected in ((self.o, 200), (consul, 200), (senator, 403), (plain, 403), (g, 403)):
        with self.subTest(path=path, who=expected):
          self.assertEqual(who.call('GET', '/api/v1/' + path)[0], expected)
    price = {'provider': 'openai', 'model': 'gpt-x', 'input_usd_mtok': '1', 'output_usd_mtok': '2'}
    for who, expected in ((senator, 403), (plain, 403), (g, 403), (consul, 201), (self.o, 201)):
      self.assertEqual(who.call('POST', '/api/v1/billing/prices', price)[0], expected)
    cap = {'monthly_cap_usd': 25}
    for who, expected in ((senator, 403), (plain, 403), (g, 403), (consul, 200)):
      self.assertEqual(who.call('PATCH', f'/api/v1/billing/pools/{self.pool_id}', cap)[0], expected)
    for who, expected in ((self.o, 200), (consul, 403), (senator, 403), (plain, 403), (g, 403)):
      self.assertEqual(who.call('GET', '/api/v1/admin/connectors')[0], expected)
    for who in (self.o, g):                                  # only a seat posts usage rows
      self.assertIn(who.call('POST', '/api/v1/usage/turns', {'rows': self.rows()})[0], (401, 403))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM usage_ledger WHERE principal_id=?', (self.seat.pid,))[0], 0)

  # --- overrides ---

  def test_override_prices_unpriced_rows_and_later_rows_and_revoke_stops_it(self):
    self.post(self.seat, self.rows(1, turn='u1', model='gpt-9-preview', provider='openai'))
    self.assertEqual(self.app.db.one("SELECT cost_source FROM usage_ledger WHERE turn_id='u1'")[0], 'unpriced')
    out = self.api(self.o, 'POST', 'billing/prices', {
      'provider': 'openai', 'model': 'gpt-9-preview (high)', 'input_usd_mtok': '2', 'output_usd_mtok': '8',
      'effective_from': self.clock() - 3600, 'note': 'Console price for alice@example.com', 'reprice_unpriced': True}, expected=201)
    self.assertEqual(out['repriced'], 1)
    self.assertEqual(out['override']['model'], 'gpt-9-preview')
    self.assertNotIn('alice@example.com', out['override']['note'])                  # notes are scrubbed
    row = self.app.db.one("SELECT cost_nusd, cost_source, price_ref FROM usage_ledger WHERE turn_id='u1'")
    self.assertEqual((row['cost_nusd'], row['cost_source']), (2_000_000 + 800_000, 'override'))
    self.post(self.seat, self.rows(1, turn='u2', model='gpt-9-preview', provider='openai'))
    self.assertEqual(self.app.db.one("SELECT cost_source FROM usage_ledger WHERE turn_id='u2'")[0], 'override')
    self.api(self.o, 'POST', f"billing/prices/{out['override']['id']}/revoke")
    self.post(self.seat, self.rows(1, turn='u-late', model='gpt-9-preview', provider='openai'))
    self.assertEqual(self.app.db.one("SELECT cost_source FROM usage_ledger WHERE turn_id='u-late'")[0], 'override')
    self.post(self.seat, self.rows(1, turn='u3', model='gpt-9-preview', provider='openai', finished_at=self.clock()))
    self.assertEqual(self.app.db.one("SELECT cost_source FROM usage_ledger WHERE turn_id='u3'")[0], 'unpriced')
    self.assertEqual(self.app.db.one("SELECT cost_source FROM usage_ledger WHERE turn_id='u2'")[0], 'override')   # raw rows keep their price

  # --- reconciliation, the monthly cap, today ---

  def test_reconciliation_late_rows_and_the_monthly_cap(self):
    now = self.clock()
    month = billing.utc_month_start(now)
    self.post(self.seat, self.rows(1, turn='r1', finished_at=now - 3600))            # inside the period
    cutoff = now - 1800
    body = {'pool_id': self.pool_id, 'period_start': month, 'period_end': cutoff, 'official_usd': '1.50',
            'note': 'Console invoice', 'idempotency_key': f'inv-{self._n}'}
    rec = self.api(self.o, 'POST', 'billing/reconciliations', body, expected=201)['reconciliation']
    ledger = self.app.db.one("SELECT cost_nusd FROM usage_ledger WHERE turn_id='r1'")[0]
    self.assertEqual((rec['ledger_nusd'], rec['delta_nusd']), (ledger, 1_500_000_000 - ledger))
    self.assertTrue(self.api(self.o, 'POST', 'billing/reconciliations', body)['replayed'])
    self.api(self.o, 'POST', 'billing/reconciliations', {**body, 'official_usd': '9'}, expected=409)
    self.post(self.seat, self.rows(1, turn='r2', finished_at=now - 2000))            # late: before the cutoff, sent after
    self.post(self.seat, self.rows(1, turn='r3', finished_at=now - 60))              # after the cutoff
    listed = self.api(self.o, 'GET', f'billing/reconciliations?pool={self.pool_id}')['reconciliations'][0]
    self.assertEqual((listed['late_rows'], listed['delta_nusd']), (1, rec['delta_nusd']))
    after = self.app.db.one("SELECT cost_nusd FROM usage_ledger WHERE turn_id='r3'")[0]
    self.api(self.o, 'PATCH', f'billing/pools/{self.pool_id}', {'monthly_cap_usd': '1.00'})
    board = self.api(self.o, 'GET', 'board')
    pool = next(p for p in board['pools'] if p['id'] == self.pool_id)
    self.assertEqual(pool['month']['spend_nusd'], 1_500_000_000 + after)            # official + post-cutoff, late row not twice
    self.assertTrue(pool['month']['over_cap'])
    self.assertEqual(pool['month']['cap_usd'], 'US$1.00')                              # formatted for the board's cap bar
    self.assertEqual(pool['month']['resets_at'], billing.utc_next_month_start(now))
    self.api(self.o, 'PATCH', f'billing/pools/{self.pool_id}', {'monthly_cap_usd': 0}, expected=422)
    self.api(self.o, 'PATCH', f'billing/pools/{self.pool_id}', {'monthly_cap_usd': None})
    self.api(self.o, 'POST', 'billing/reconciliations', {**body, 'idempotency_key': None, 'supersedes_id': rec['id'], 'official_usd': '1.40'},
             expected=201)
    month_view = self.api(self.o, 'GET', f'billing/usage?period=month&pool={self.pool_id}')['pools'][0]['month']
    self.assertEqual(month_view['spend_nusd'], 1_400_000_000 + after)                # the correction wins

  def test_today_follows_the_board_time_zone(self):
    self.api(self.o, 'PUT', 'billing/settings', {'timezone': 'Asia/Kuala_Lumpur'})
    out = self.api(self.o, 'GET', 'billing/usage?period=today')
    self.assertEqual(out['timezone'], 'Asia/Kuala_Lumpur')
    local = datetime.fromtimestamp(self.clock(), billing.ZoneInfo('Asia/Kuala_Lumpur'))
    self.assertEqual(out['start'], local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    self.api(self.o, 'PUT', 'billing/settings', {'timezone': 'Mars/Olympus'}, expected=422)
    self.assertEqual(self.api(self.o, 'GET', 'billing/usage?period=month')['timezone'], 'UTC')

  # --- the board and isolation ---

  def test_owner_board_labels_and_nothing_billing_reaches_others(self):
    self.post(self.seat, self.rows(1, turn='b1', input_tokens=1_000_000, output_tokens=0, cache_read_tokens=1_000_000))
    board = self.api(self.o, 'GET', 'board')
    pool = next(p for p in board['pools'] if p['id'] == self.pool_id)
    self.assertEqual(pool['pool_kind'], 'api')
    self.assertEqual(pool['spend']['text'], 'Today ~US$4.20 · 2.00M tok')
    self.assertEqual(pool['spend']['chip'], 'API Est. · 50% cached')
    seat = next(a for a in board['agents'] if a['id'] == self.seat.pid)
    self.assertEqual(seat['spend']['text'], 'Anthropic API · Today ~US$4.20 · 2.00M tok')
    sliced = self.api(self.o, 'GET', 'board?slice=presence')
    self.assertEqual(sliced['agents'][str(self.seat.pid)]['spend'], seat['spend'])
    # An API seat with no key telemetry says so instead of showing $0.
    bare = self.agent(self.o, f'bare{self._n}', provider='openai')
    self.checkin(bare, provider='openai', billing_mode='api')
    board = self.api(self.o, 'GET', 'board')
    self.assertEqual(next(a for a in board['agents'] if a['id'] == bare.pid)['spend'], {'text': 'API · No telemetry'})
    # Nobody else sees any of it: presence views, the agents' teammate list, a guest board, the event log.
    for pres in (self.app.presence_view(self.seat.pid),):
      self.assertEqual(keys_named(pres, BILLING_KEYS), [])
    self.assertEqual(keys_named(self.api(self.plain, 'GET', 'teammates'), BILLING_KEYS), [])
    g = self.guest()
    self.assertEqual(keys_named(self.api(g, 'GET', 'board'), BILLING_KEYS), [])
    payloads = [json.loads(r[0]) for r in self.app.db.all('SELECT payload FROM events')]
    self.assertEqual(keys_named(payloads, BILLING_KEYS - {'month'}), [])

  def test_board_label_keeps_warnings_apart_for_the_card(self):
    """Task #281 Batch B: an idle pool says so; what the total cannot count sits in `warning`, not in `text`."""
    pool = lambda: next(p for p in self.api(self.o, 'GET', 'board')['pools'] if p['id'] == self.pool_id)
    seat = lambda: next(a for a in self.api(self.o, 'GET', 'board')['agents'] if a['id'] == self.seat.pid)
    self.assertEqual(pool()['spend'], {'text': 'Today · no usage', 'chip': None, 'warning': None, 'tone': ''})
    self.post(self.seat, [{'turn_id': 'w0', 'line_no': 0, 'model': 'claude-opus-5-5', 'usage_missing': True,
                           'finished_at': self.clock() - 60}])
    self.assertEqual((pool()['spend']['text'], pool()['spend']['warning']), ('Today —', '1 turn without usage'))
    self.post(self.seat, self.rows(1, turn='w1', input_tokens=100_000))
    self.post(self.seat, self.rows(1, turn='w2', model='unknown-model-x', input_tokens=310_000))
    self.post(self.seat, [{'turn_id': 'w3', 'line_no': 0, 'model': 'claude-opus-5-5', 'usage_missing': True,
                           'finished_at': self.clock() - 60}])
    spend = pool()['spend']
    self.assertRegex(spend['text'], r'^Today ~US\$\d+\.\d\d · \d+K tok$')
    self.assertEqual((spend['chip'], spend['warning'], spend['tone']),
                     ('API Est.', '1 turn unpriced (310K tok) · 2 turns without usage', 'warn'))
    self.assertEqual(seat()['spend']['text'], f"Anthropic API · {spend['text']} · {spend['warning']}")

  def board_spend(self):
    board = self.api(self.o, 'GET', 'board')
    pool = next(p for p in board['pools'] if p['id'] == self.pool_id)
    return pool, {a['id']: a['spend']['text'] for a in board['agents'] if 'spend' in a}

  # Task #309: the DeepSeek pool may be waiting for a first measurement. Seat labels still require usage_ledger.
  def deepseek_checkin(self, seat, caps, **status):
    self.checkin(seat, provider='deepseek', connector='legatus', billing_mode='api',
                 api_account={'provider': 'deepseek', 'key': self.key},
                 capabilities=caps, status={'attached': True, **status})

  def deepseek_pool(self, caps):
    self.deepseek_checkin(self.seat, caps)
    self.pool_id = self.api(self.seat, 'GET', 'me')['principal']['pool_id']
    return f'billing/pools/{self.pool_id}'

  def test_deepseek_pending_capability_and_presence_refresh(self):
    for value in (False, None, 0, 1, 'true', [], {}):
      self.assertNotIn('usage_pending', clean_capabilities({'usage_pending': value}))
    self.assertIs(clean_capabilities({'usage_pending': True}).get('usage_pending'), True)
    self.deepseek_pool({})
    self.assertEqual(self.board_spend()[0]['spend']['text'], 'API · No telemetry')
    for caps, text in (({'usage_pending': True}, 'No usage recorded today'), ({}, 'API · No telemetry')):
      before = self.app.events.latest_id()
      self.deepseek_checkin(self.seat, caps)
      events = self.app.db.all("SELECT payload FROM events WHERE id>? AND type='presence'", (before,))
      self.assertTrue(any(json.loads(e[0])['id'] == self.seat.pid for e in events))
      view = self.api(self.o, 'GET', 'board?slice=presence')
      live = view['agents'][str(self.seat.pid)]['presence']
      self.assertEqual(live['capabilities'].get('usage_pending'), caps.get('usage_pending'))
      pool = next(p for p in view['pools'] if p['id'] == self.pool_id)
      self.assertEqual(pool['spend']['text'], text)
      self.assertEqual(pool['spend'], self.board_spend()[0]['spend'])

  def test_deepseek_first_measurement_loss_and_recovery(self):
    measured = {'usage_ledger': True}
    self.deepseek_pool(measured)
    self.post(self.seat, self.rows(model='deepseek-chat', input_tokens=12, output_tokens=3,
                                  cost_usd='1.25', cost_verified=True))
    baseline = self.board_spend()[0]['spend']
    self.assertEqual(baseline['text'], 'Today ~US$1.25 · 15 tok')
    self.deepseek_checkin(self.plain, {'usage_pending': True})
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend'], baseline)
    self.assertEqual(seats[self.plain.pid], 'DeepSeek API · No telemetry')
    self.assertEqual(keys_named(self.api(self.guest(), 'GET', 'board'), BILLING_KEYS | {'usage_pending'}), [])
    self.deepseek_checkin(self.plain, measured)
    self.assertEqual(self.board_spend()[0]['spend'], baseline)
    self.deepseek_checkin(self.plain, {})  # Failed measurement or an older connector.
    self.assertEqual(self.board_spend()[0]['spend'], dict(baseline, warning='1 seat without telemetry', tone='warn'))
    self.deepseek_checkin(self.plain, measured)
    self.assertEqual(self.board_spend()[0]['spend'], baseline)
    self.deepseek_checkin(self.plain, dict(measured, usage_pending=True), attached=False)
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend'], baseline)
    self.assertEqual(seats[self.plain.pid], 'DeepSeek API · Today · no usage')

  def test_deepseek_idle_pending_and_missing_keeps_warning(self):
    self.deepseek_pool({'usage_pending': True})
    self.deepseek_checkin(self.plain, {})
    expected = {'text': 'No usage recorded today', 'chip': None, 'warning': '1 seat without telemetry', 'tone': 'warn'}
    for path in ('board', 'board?slice=presence'):
      with self.subTest(path=path):
        board = self.api(self.o, 'GET', path)
        pool = next(p for p in board['pools'] if p['id'] == self.pool_id)
        self.assertEqual(pool['spend'], expected)

  def test_deepseek_pending_requires_live_attachment(self):
    pending = {'usage_pending': True}
    self.deepseek_pool({'usage_ledger': True})
    for attached in (False, None, 1, 'true'):
      self.deepseek_checkin(self.plain, pending, attached=attached, busy=True)
      self.assertEqual(self.board_spend()[0]['spend']['warning'], '1 seat without telemetry')
    self.deepseek_checkin(self.plain, pending)
    self.assertIsNone(self.board_spend()[0]['spend']['warning'])
    self.addCleanup(setattr, self.clock, 't', self.clock())
    self.clock.advance(self.app.offline_after_sec() + 1)
    self.assertEqual(self.board_spend()[0]['spend']['warning'], '1 seat without telemetry')
    self.deepseek_checkin(self.seat, pending)  # One live pending seat, one stale.
    self.assertEqual(self.board_spend()[0]['spend']['warning'], '1 seat without telemetry')
    self.deepseek_checkin(self.seat, {})
    self.assertEqual(self.board_spend()[0]['spend']['text'], 'API · No telemetry')

  def test_deepseek_pending_uses_existing_busy_grace(self):
    self.addCleanup(setattr, self.clock, 't', self.clock())
    self.deepseek_pool({'usage_ledger': True})
    self.deepseek_checkin(self.plain, {'usage_pending': True}, busy=True)
    mid = self.api(self.o, 'POST', 'messages', {'to': self.plain.pid, 'body': 'first turn'})['message']['id']
    self.clock.advance(self.settings.checkin_ttl_sec - 1)
    self.api(self.plain, 'PUT', f'messages/{mid}/progress', {'phase': 'working', 'summary': 'Step 1'})
    self.clock.advance(2)  # Past the regular check-in deadline, but the first turn is still active.
    self.assertIsNone(self.board_spend()[0]['spend']['warning'])
    self.clock.advance(self.settings.checkin_busy_grace_sec)
    self.assertEqual(self.board_spend()[0]['spend']['warning'], '1 seat without telemetry')

  def test_deepseek_idle_zero_cost_rows_and_day_rollover(self):
    pending = {'usage_pending': True}
    url = self.deepseek_pool(pending)
    self.deepseek_checkin(self.plain, pending)
    self.api(self.o, 'POST', url + '/currency', {'currency': 'CNY'}, 201)
    self.api(self.o, 'PATCH', url, {'currency': 'CNY', 'monthly_cap': '100'})
    pool, _ = self.board_spend()
    idle = {'text': 'No usage recorded today', 'chip': None, 'warning': None, 'tone': ''}
    self.assertEqual(pool['spend'], idle)
    self.assertEqual(pool['month'], self.api(self.o, 'GET', url)['month'])
    self.assertEqual((pool['month']['cap_text'], pool['month']['used_pct']), ('CN¥100.00', 0))
    self.post(self.seat, self.rows(model='deepseek-chat', finished_at=self.clock(), input_tokens=9, output_tokens=1,
                                  cost_currency='CNY', cost_amount='0', cost_verified=True))
    pool, _ = self.board_spend()
    self.assertEqual(pool['spend']['text'], 'Today ~CN¥0.00 · 10 tok')
    self.assertIsNone(pool['spend']['warning'])
    self.assertEqual(pool['month']['used_pct'], 0)
    self.post(self.seat, self.rows(turn='unknown', model='unknown-309', finished_at=self.clock(),
                                  input_tokens=4, output_tokens=1))
    self.post(self.seat, self.rows(turn='lost', model='deepseek-chat', finished_at=self.clock(),
                                  input_tokens=None, output_tokens=None, usage_missing=True))
    self.assertEqual(self.board_spend()[0]['spend']['warning'], '1 turn unpriced (5 tok) · 1 turn without usage')
    self.deepseek_checkin(self.seat, {})
    self.assertEqual(self.board_spend()[0]['spend']['warning'],
                     '1 turn unpriced (5 tok) · 1 turn without usage · 1 seat without telemetry')
    self.addCleanup(setattr, self.clock, 't', self.clock())
    self.clock.advance(86400)
    self.o = self.owner()  # The test Owner's session expired overnight.
    self.deepseek_checkin(self.seat, {'usage_ledger': True})
    self.deepseek_checkin(self.plain, pending)
    self.assertEqual(self.board_spend()[0]['spend'], idle)
    self.api(self.o, 'POST', 'billing/reconciliations', {
      'pool_id': self.pool_id, 'period_start': self.clock() - 86400, 'period_end': self.clock(),
      'currency': 'CNY', 'official_amount': '0'}, 201)
    self.assertEqual(self.board_spend()[0]['spend'], dict(idle, chip='Reconciled'))

  def test_deepseek_pending_flag_does_not_change_other_pools(self):
    self.assertEqual(self.board_spend()[0]['spend']['text'], 'Today · no usage')
    self.checkin(self.plain, provider='anthropic', billing_mode='api',
                 api_account={'provider': 'anthropic', 'key': self.key},
                 status={'attached': True}, capabilities={'usage_pending': True})
    pool, _ = self.board_spend()
    self.assertEqual((pool['spend']['text'], pool['spend']['warning']), ('Today · no usage', '1 seat without telemetry'))

  def test_board_zero_usd_keeps_tokens_cache_and_warnings(self):
    self.post(self.seat, self.rows(turn='free', cost_usd='0', cost_verified=True,
                                   input_tokens=50, cache_read_tokens=50, output_tokens=0))
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend']['text'], 'Today 100 tok')
    self.assertIn('50% cached', pool['spend']['chip'])
    self.assertEqual(seats[self.seat.pid], 'Anthropic API · Today 100 tok')
    self.post(self.seat, self.rows(turn='unknown', model='no-card-285', input_tokens=5, output_tokens=0))
    self.post(self.seat, [{'turn_id': 'missing', 'line_no': 0, 'model': 'no-card-285',
                           'usage_missing': True, 'finished_at': self.clock()}])
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend']['text'], 'Today 105 tok')
    self.assertEqual(pool['spend']['warning'], '1 turn unpriced (5 tok) · 1 turn without usage')
    self.assertEqual(seats[self.seat.pid], 'Anthropic API · Today 105 tok · ' + pool['spend']['warning'])

  def test_board_zero_usd_all_day_and_token_only_correction(self):
    now = self.clock()
    self.post(self.seat, self.rows(turn='yesterday', finished_at=now-86400, cost_usd='7'))
    self.post(self.seat, self.rows(turn='today', cost_usd='0.000000001'))
    body = dict(pool_id=self.pool_id, period_start=now-86400, period_end=now)
    rec = self.api(self.o, 'POST', 'billing/reconciliations', dict(body, official_usd='0'), 201)['reconciliation']
    pool, seats = self.board_spend()
    self.assertEqual((pool['spend']['text'], pool['spend']['chip']), ('Today 1K tok', 'Reconciled'))
    self.assertEqual(seats[self.seat.pid], 'Anthropic API · Today 1K tok')
    sliced = self.api(self.o, 'GET', 'board?slice=presence')
    self.assertEqual(sliced['agents'][str(self.seat.pid)]['spend']['text'], seats[self.seat.pid])
    self.api(self.o, 'POST', 'billing/reconciliations', dict(body, supersedes_id=rec['id'], official_tokens=0), 201)
    pool, seats = self.board_spend()
    self.assertIn('~< US$0.01', pool['spend']['text'])
    self.assertIn('~< US$0.01', seats[self.seat.pid])

  def test_board_zero_usd_before_currency_switch_keeps_cny_and_audit(self):
    now = self.clock()
    self.addCleanup(setattr, self.clock, 't', now)
    pid = self.pool_id
    self.post(self.seat, self.rows(turn='old-usd', cost_usd='3.25'))
    self.api(self.o, 'POST', f'billing/pools/{pid}/currency', {'currency': 'CNY'}, 201)
    self.api(self.o, 'POST', 'billing/reconciliations',
             dict(pool_id=pid, currency='USD', period_start=now-86400, period_end=now, official_amount='0.00'), 201)
    self.clock.advance(30)
    self.post(self.seat, self.rows(turn='late-usd', finished_at=now-1, cost_usd='1.25'))
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend']['text'], 'Today 2K tok')
    self.assertEqual(seats[self.seat.pid], 'Anthropic API · Today 2K tok')
    self.api(self.o, 'POST', 'billing/adjustments', dict(pool_id=pid, currency='CNY', amount='0.50', reason='test'), 201)
    self.post(self.seat, self.rows(turn='cny', finished_at=now, cost_amount='1.60', cost_currency='CNY', cost_verified=True))
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend']['text'], 'Today ~CN¥1.60 · 3K tok')
    self.assertEqual(seats[self.seat.pid], 'Anthropic API · Today ~CN¥1.60 · 3K tok')
    self.assertEqual(pool['month']['amount_text'], 'CN¥2.10')
    self.assertEqual(pool['month']['previous'][0]['amount_text'], 'US$0.00')
    audit = self.api(self.o, 'GET', f'billing/usage?period=today&pool={pid}')
    self.assertEqual(audit['totals_by_currency']['USD']['amount_text'], 'US$4.50')
    bill, = self.api(self.o, 'GET', f'billing/reconciliations?pool={pid}')['reconciliations']
    self.assertEqual((bill['official_nanos'], bill['late_rows']), (0, 1))

  def test_board_zero_usd_only_excludes_covered_rows_and_respects_corrections(self):
    now = self.clock()
    peer = self.agent(self.o, f'peer285{self._n}', provider='anthropic')
    self.api_checkin(peer, self.key)
    self.post(self.seat, self.rows(turn='covered', finished_at=now-300, cost_usd='2'))
    self.post(peer, self.rows(turn='covered-peer', finished_at=now-200, cost_usd='4'))
    self.post(peer, self.rows(turn='cutoff', finished_at=now-100, cost_usd='0.01'))
    body = dict(pool_id=self.pool_id, period_start=now-300, period_end=now-100, official_usd='0')
    bill = self.api(self.o, 'POST', 'billing/reconciliations', body, 201)['reconciliation']
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend']['text'], 'Today ~US$0.01 · 3K tok')
    self.assertEqual(seats[self.seat.pid], 'Anthropic API · Today 1K tok')
    self.assertEqual(seats[peer.pid], 'Anthropic API · Today ~US$0.01 · 2K tok')
    self.api(self.o, 'POST', 'billing/reconciliations', dict(body, supersedes_id=bill['id'], official_usd='6'), 201)
    pool, seats = self.board_spend()
    self.assertEqual(pool['spend']['text'], 'Today ~US$6.01 · 3K tok')
    self.assertIn('~US$2.00', seats[self.seat.pid])
    self.assertIn('~US$4.01', seats[peer.pid])

  def test_currency_history_late_bills_caps_adjustments_and_switch_back(self):
    pid = self.pool_id
    url = f'billing/pools/{pid}'
    now = self.clock()
    self.addCleanup(setattr,self.clock,'t',now)
    def pool():
      return self.api(self.consul,'GET',url)
    def cap(code,value):
      return self.api(self.o,'PATCH',url,{'currency':code,'monthly_cap':value})['month']
    def bill(code,start,end,value,status=201,**extra):
      return self.api(self.o,'POST','billing/reconciliations',
                      dict(pool_id=pid,currency=code,period_start=start,period_end=end,official_amount=value,**extra),status)
    cap('USD','5')
    old = self.rows(turn='old',cost_usd='0.0000000005')
    self.post(self.seat,old)
    frozen = tuple(self.app.db.one('SELECT * FROM usage_ledger WHERE pool_id=?',(pid,)))
    self.api(self.o,'POST',url+'/currency',{'currency':'CNY','effective_from':now-1},422)
    self.api(self.consul,'POST',url+'/currency',{'currency':'CNY','reason':'test'},201)
    self.assertEqual(pool()['month']['previous'][0]['cap_text'], 'US$5.00')
    self.assertIsNone(pool()['month']['cap_nanos'])
    self.api(self.o,'PATCH',url,{'monthly_cap_usd':'5'},422)
    cap('CNY','2')
    self.api(self.o,'POST',url+'/currency',{'currency':'USD','effective_from':now+100},201)
    self.clock.advance(80)
    self.assertEqual(pool()['currency'],'CNY')
    self.assertEqual(self.post(self.seat,old)['results'][0]['status'],'duplicate')
    self.assertEqual(tuple(self.app.db.one('SELECT * FROM usage_ledger WHERE pool_id=?',(pid,))),frozen)
    self.assertEqual(self.app.db.one('SELECT cost_nusd FROM usage_ledger WHERE pool_id=?',(pid,))[0],1)
    self.post(self.seat,self.rows(turn='cn',finished_at=now,cost_verified=True,cost_amount='1.6',cost_currency='CNY'))
    self.assertTrue(pool()['month']['warning'])
    self.assertFalse(pool()['month']['over_cap'])
    self.assertEqual(pool()['month']['used_pct'],80)
    self.assertEqual(bill('USD',now-90,now+30,'1',422)['error'],'currency_boundary')
    usd = bill('USD',now-90,now,'1.50')['reconciliation']
    cn = bill('CNY',now,now+40,'2.50',idempotency_key='billcn')['reconciliation']
    self.assertIsNone(cn['official_tokens'])
    self.assertEqual([cn[k+'_nusd'] for k in ('official','ledger','delta')],[None]*3)
    self.assertEqual(cn['delta_nanos'],900000000)
    self.assertTrue(bill('CNY',now,now+40,'2.50',200,idempotency_key='billcn')['replayed'])
    self.post(self.seat,self.rows(turn='late-us',finished_at=now-1,cost_usd='0.2'))
    late = self.app.db.one("SELECT * FROM usage_ledger WHERE turn_id='late-us'")
    self.assertEqual((late['currency'],late['cost_nusd']),('USD',200000000))
    trail = self.api(self.o,'GET',f'billing/reconciliations?pool={pid}')['reconciliations']
    self.assertEqual(next(r for r in trail if r['id']==usd['id'])['late_nanos'],200000000)
    bill('CNY',now,now+40,'2.25',supersedes_id=cn['id'])
    bill('CNY',now+40,now+60,'0.25')
    adj = {'pool_id':pid,'currency':'CNY','amount':'-0.50','reason':'credit','idempotency_key':'adjcn'}
    self.api(self.o,'POST','billing/adjustments',adj,201)
    self.assertTrue(self.api(self.o,'POST','billing/adjustments',adj)['replayed'])
    self.assertTrue(pool()['month']['over_cap'])
    self.assertEqual(pool()['month']['amount_text'],'CN¥2.00')
    self.clock.advance(25)
    data = pool()
    self.assertEqual(data['currency'],'USD')
    self.assertEqual([p['amount_text'] for p in data['month']['previous']],['US$1.50','CN¥2.00'])
    self.assertIsNone(data['month']['cap_nanos'])
    self.assertFalse(any(x['active'] for x in data['caps']))
    self.assertEqual(cap('USD','3')['spend_nanos'],0)
    self.assertEqual([h['currency'] for h in pool()['history']],['USD','CNY','USD'])
    self.assertEqual(pool()['adjustments'][0]['amount_text'],'-CN¥0.50')
    report = self.api(self.o,'GET',f'billing/usage?pool={pid}&period=month')
    self.assertEqual(report['totals']['cost_nusd'],200000001)
    self.assertEqual(report['totals_by_currency']['CNY']['amount_nanos'],1600000000)
    self.assertNotIn('amount_nanos',report)
    self.assertEqual(report['tokens'],3300)

  def test_dated_cards_cost_provenance_and_missing_usage(self):
    now = self.clock()
    self.addCleanup(setattr,self.clock,'t',now)
    pid = self.pool_id
    url = f'billing/pools/{pid}'
    self.api(self.o,'POST',url+'/currency',{'currency':'CNY'},201)
    def usage():
      return self.api(self.o,'GET',f'billing/usage?pool={pid}')
    def put(turn,**kw):
      row = dict(provider='deepseek',model='synthetic',finished_at=self.clock(),input_tokens=1000000,output_tokens=0)
      row.update(kw)
      result = self.post(self.seat,self.rows(turn=turn,**row))['results'][0]
      self.assertEqual(result['status'],'created',result)
      return self.app.db.one('SELECT * FROM usage_ledger WHERE pool_id=? AND turn_id=?',(pid,turn))
    def rate(value,**kw):
      return self.api(self.consul,'POST','billing/prices',
                      dict(currency='CNY',provider='deepseek',model='synthetic',input_mtok=value,output_mtok='3',
                           cache_read_mtok='0.2',lc_input_mtok='8',effective_from=now,**kw),201)
    put('no-stats',input_tokens=None,output_tokens=None,usage_missing=True,usage_source='test')
    missing = usage()
    self.assertIsNone(missing['tokens'])
    self.assertEqual((missing['missing_turns'],missing['unpriced_turns']),(1,0))
    self.assertIsNone(put('unpriced',cost_usd='55',cost_verified=True)['cost_nanos'])
    self.assertEqual(usage()['unpriced_tokens'],1000000)
    self.assertEqual(usage()['pools'][0]['month']['unpriced_turns'],1)
    global_rate = rate('1')
    self.assertEqual(global_rate['repriced'],0)
    self.assertEqual(put('global',cost_currency='CNY',cost_amount='11')['cost_nanos'],10**9)
    card = rate('2',pool_id=pid,reprice_unpriced=True)
    self.assertEqual(card['repriced'],1)
    settled = self.app.db.one("SELECT * FROM usage_ledger WHERE pool_id=? AND turn_id='unpriced'",(pid,))
    self.assertEqual(settled['price_ref'],"rate:"+str(card['rate_card']['id']))
    self.assertEqual((settled['cost_nanos'],settled['cost_currency'],settled['cost_amount_nanos']),(2*10**9,'USD',55*10**9))
    self.assertIsNone(settled['native_cost_nusd'])
    self.assertIsNone(settled['cost_nusd'])
    self.assertEqual(put('long',cache_read_tokens=1000000,long_context=True)['cost_nanos'],8200000000)
    self.assertEqual(put('free',cost_currency='CNY',cost_amount='0',cost_verified=True)['cost_nanos'],0)
    self.clock.advance(2)
    self.api(self.o,'POST',f"billing/rates/{card['rate_card']['id']}/revoke")
    self.assertEqual(put('before',finished_at=now+1)['cost_nanos'],2*10**9)
    self.assertEqual(put('after')['cost_nanos'],10**9)
    self.assertEqual(usage()['totals_by_currency']['CNY']['amount_nanos'],14200000000)
    self.assertEqual(usage()['totals']['cost_nusd'],0)
    self.assertEqual(usage()['missing_turns'],1)
    self.assertEqual(rate('20',pool_id=pid,reprice_unpriced=True)['repriced'],0)
    self.assertEqual(put('unverified',finished_at=now-1,cost_usd='1')['cost_source'],'unpriced')
    self.assertEqual(put('verified',finished_at=now-1,cost_usd='1',cost_verified=True)['cost_nusd'],10**9)

  def test_currency_precision_roles_two_seats_and_mixed_pools(self):
    pid = self.pool_id
    url = f'billing/pools/{pid}'
    codes = self.api(self.o,'GET','billing/prices')['currencies']
    for code, digits in (('USD',2),('CNY',2),('JPY',0),('KWD',3)):
      self.assertEqual(codes[code]['minor_units'],digits)
    for code in ('XTS','XXX','XAU','CLF','cny','BAD'):
      self.api(self.o,'POST',url+'/currency',{'currency':code},422)
    for seat in (self.senator,self.plain,self.guest()):
      self.api(seat,'GET',url,expected=403)
      self.api(seat,'POST',url+'/currency',{'currency':'JPY'},403)
      self.api(seat,'POST','billing/adjustments',{},403)
      self.api(seat,'POST','billing/rates/1/revoke',{},403)
    self.api(self.consul,'POST',url+'/currency',{'currency':'JPY'},201)
    self.api(self.o,'PATCH',url,{'currency':'JPY','monthly_cap':'1.2'},422)
    self.api(self.o,'PATCH',url,{'currency':'JPY','monthly_cap':'10'})
    other = self.agent(self.o, f'peer{self._n}', provider='anthropic')
    self.api_checkin(other,self.key)
    foreign = self.agent(self.o, f'kwd{self._n}', provider='anthropic')
    self.api_checkin(foreign,'f'*31+'a')
    fid = self.app.db.one('SELECT pool_id FROM principals WHERE id=?',(foreign.pid,))[0]
    furl = f'billing/pools/{fid}'
    self.api(self.o,'POST',furl+'/currency',{'currency':'KWD'},201)
    self.api(self.o,'PATCH',furl,{'currency':'KWD','monthly_cap':'1.2345'},422)
    self.api(self.o,'PATCH',furl,{'currency':'KWD','monthly_cap':'1.250'})
    for agent,code,value in ((self.seat,'JPY','4'),(other,'JPY','6'),(foreign,'KWD','1.234')):
      self.post(agent,self.rows(turn='same',finished_at=self.clock(),model='money-test',
                                cost_amount=value,cost_currency=code,cost_verified=True))
    spend = self.api(self.o,'GET','billing/usage?period=month')
    model = next(x for x in spend['models'] if x['model']=='money-test')
    self.assertNotIn('amount_nanos',model)
    self.assertEqual({k:v['amount_text'] for k,v in model['totals_by_currency'].items()},
                     {'JPY':'JP¥10','KWD':'KWD 1.234'})
    views = {r['principal_id']:r['amount_text'] for r in spend['seats'] if 'amount_text' in r}
    self.assertEqual([views[a.pid] for a in (self.seat,other,foreign)],['JP¥4','JP¥6','KWD 1.234'])
    self.assertTrue(self.api(self.o,'GET',url)['month']['over_cap'])
    month = self.api(self.o,'GET',furl)['month']
    self.assertEqual((month['cap_text'],month['warning'],month['over_cap']),('KWD 1.250',True,False))
    self.assertEqual(billing.money(1,'CNY'),'< CN¥0.01')
    self.assertEqual(billing.money(1234*10**9,'JPY'),'JP¥1,234')
    for code,nanos in (('USD',1),('JPY',0)):
      self.assertEqual(billing.row_cost({'currency':code,'input_tokens':1},{'input':500000,'output':0}),nanos)

  def test_usage_api_totals_leave_out_subscription_seats(self):
    n = self._n
    sub = self.agent(self.o, f'maxseat{n}', provider='anthropic')
    self.checkin(sub, provider='anthropic', connector='legatus', capabilities={'usage_ledger': True},
                 account={'provider': 'anthropic', 'key': self.account_key(sub.account_secret, 'anthropic', f'max-{n}'),
                          'label': 'Claude Max'})
    yuan = self.agent(self.o, f'yuan{n}', provider='anthropic')
    self.api_checkin(yuan, 'e' * 24 + f'{n:08x}')
    yid = self.app.db.one('SELECT pool_id FROM principals WHERE id=?', (yuan.pid,))[0]
    self.api(self.o, 'POST', f'billing/pools/{yid}/currency', {'currency': 'CNY'}, 201)
    usage = lambda q='': self.api(self.o, 'GET', 'billing/usage?period=month' + q)
    before = usage()                                  # one class-wide ledger: compare what this test adds
    at = self.clock()
    def turns(cost, code):
      return [{'turn_id': 'paid', 'line_no': 0, 'model': 'claude-opus-5-5', 'finished_at': at, 'input_tokens': 1000,
               'output_tokens': 100, 'cost_amount': cost, 'cost_currency': code, 'cost_verified': True},
              {'turn_id': 'odd', 'line_no': 0, 'model': 'no-such-model', 'finished_at': at, 'input_tokens': 700, 'output_tokens': 70},
              {'turn_id': 'gone', 'line_no': 0, 'model': 'claude-opus-5-5', 'finished_at': at, 'usage_missing': True}]
    for agent, cost, code in ((self.seat, '1.25', 'USD'), (yuan, '12.50', 'CNY'), (sub, '40', 'USD')):
      self.assertEqual({r['status'] for r in self.post(agent, turns(cost, code))['results']}, {'created'})
    self.assertIsNotNone(self.app.db.one('SELECT pool_id FROM principals WHERE id=?', (sub.pid,))[0])   # a real seat in a real pool
    self.assertEqual([r['pool_id'] for r in self.app.db.all('SELECT pool_id FROM usage_ledger WHERE principal_id=?', (sub.pid,))], [None] * 3)
    after = usage()
    def added(pick):
      def money(d, code):
        return (pick(d)['totals_by_currency'].get(code) or {'amount_nanos': 0})['amount_nanos']
      return {**{c: money(after, c) - money(before, c) for c in ('USD', 'CNY')},
              **{k: pick(after)[k] - pick(before)[k] for k in ('rows', 'unpriced_turns', 'unpriced_tokens', 'missing_turns')}}
    self.assertEqual(added(lambda d: d['api_totals']), {'USD': 1_250_000_000, 'CNY': 12_500_000_000, 'rows': 6,
                                                        'unpriced_turns': 2, 'unpriced_tokens': 1540, 'missing_turns': 2})
    self.assertEqual(added(lambda d: d), {'USD': 41_250_000_000, 'CNY': 12_500_000_000, 'rows': 9,
                                          'unpriced_turns': 3, 'unpriced_tokens': 2310, 'missing_turns': 3})
    # The other filters still apply, and an empty set is zeros rather than an error.
    only = usage(f'&principal={sub.pid}')
    self.assertEqual((only['rows'], only['totals']['usd'], only['api_totals']['rows'], only['api_totals']['totals_by_currency'],
                      only['api_totals']['missing_turns']), (3, 'US$40.00', 0, {}, 0))
    pool = usage(f'&pool={yid}')
    self.assertEqual(pool['api_totals'], {k: pool[k] for k in pool['api_totals']})

  # --- Legatus drift ---

  def test_legatus_drift_labels_and_connector_health(self):
    target = billing.legatus_manifest()['legatus_tree']
    self.api_checkin(self.seat, self.key, connector_release={'tag': 'live-old', 'legatus_tree': OLD_TREE, 'protocol': 1})
    board = self.api(self.o, 'GET', 'board')
    lg = next(a for a in board['agents'] if a['id'] == self.seat.pid)['legatus']
    self.assertEqual((lg['text'], lg['pill'], lg['tone'], lg['card']), ('live-old', 'Update available', 'warn', False))
    health = self.api(self.o, 'GET', 'admin/connectors')
    self.assertIn('legatus upgrade --from <checkout> --tag live-', health['update_command'])
    host = next(h for h in health['hosts'] if any(s['id'] == self.seat.pid for s in h['sessions']))
    self.assertEqual(host['state'], 'behind')
    label = lambda: next(a for a in self.api(self.o, 'GET', 'board')['agents'] if a['id'] == self.seat.pid)['legatus']
    self.api_checkin(self.seat, self.key, connector_release={'tag': 'live-now', 'legatus_tree': target, 'protocol': 1})
    self.assertEqual({k: label()[k] for k in ('text', 'pill', 'tone', 'card')},
                     {'text': 'live-now', 'pill': 'Current', 'tone': 'ok', 'card': False})
    # An unpublished tree (a local or newer build) is shown without any alarm.
    self.api_checkin(self.seat, self.key, connector_release={'tag': 'dev', 'legatus_tree': 'f' * 40, 'protocol': 1})
    self.assertEqual({k: label()[k] for k in ('text', 'pill', 'tone', 'card')}, {'text': 'dev', 'pill': None, 'tone': '', 'card': False})
    # A Legatus before Batch C reports no release at all: a soft update, never the card's red pill.
    with self.app.db.tx() as c:
      c.execute('UPDATE presence SET connector_release=NULL WHERE principal_id=?', (self.seat.pid,))
    self.assertEqual({k: label()[k] for k in ('text', 'pill', 'tone', 'card')},
                     {'text': 'Version not reported', 'pill': 'Update available', 'tone': 'warn', 'card': False})
    self.assertIn('do not report their version', label()['tip'])
    host = next(h for h in self.api(self.o, 'GET', 'admin/connectors')['hosts'] if any(s['id'] == self.seat.pid for s in h['sessions']))
    self.assertEqual(host['state'], 'unreported')
    self.api_checkin(self.seat, self.key, connector_release={'tag': 'live-now', 'legatus_tree': target, 'protocol': 1})
    floor = {**billing.legatus_manifest(), 'required_capabilities': ['steer']}
    with mock.patch.object(billing, 'legatus_manifest', return_value=floor):
      lg = next(a for a in self.api(self.o, 'GET', 'board')['agents'] if a['id'] == self.seat.pid)['legatus']
      self.assertEqual((lg['pill'], lg['tone'], lg['card']), ('Update required', 'bad', True))
      self.assertIn('missing steer', lg['tip'])

  def test_the_reported_runtime_is_stored_as_sent(self):
    # Legatus doctor compares the board's runtime with its own, so "acp" stays "acp"; the board names it (Batch A).
    a = self.agent(self.o, f'agy{self._n}', provider='google')
    self.checkin(a, provider='google', runtime='acp', connector='legatus')
    self.assertEqual(self.app.presence_view(a.pid)['runtime'], 'acp')

  def test_checkin_legatus_release_target_monotonic_matrix_and_zero_extra_sql(self):
    manifest = billing.legatus_manifest()
    target_tree = manifest['legatus_tree']
    base_fields = {
      'target_tag': manifest['target_tag'],
      'root_tree': manifest['root_tree'],
      'legatus_tree': target_tree,
      'legatus_epoch': manifest['legatus_epoch'],
      'min_protocol': manifest['min_protocol'],
    }
    expected_keys = set(base_fields) | {'seat_epoch', 'drift', 'eligible', 'required'}

    # Helper contract covers full monotonic matrix with zero extra SQL queries.
    sql_calls = []
    self.app.db.set_trace_callback(sql_calls.append)
    try:
      cur = billing.legatus_release_target({'tag': manifest['target_tag'], 'legatus_tree': target_tree, 'protocol': 1}, {})
      behind = billing.legatus_release_target({'tag': 'live-old', 'legatus_tree': OLD_TREE, 'protocol': 1}, {})
      unk = billing.legatus_release_target({'tag': 'dev', 'legatus_tree': 'f' * 40, 'protocol': 1}, {})
      unrep = billing.legatus_release_target(None, {})
      floor_proto = billing.legatus_release_target(
        {'tag': 'live-old', 'legatus_tree': OLD_TREE, 'protocol': 1}, {},
        manifest={**manifest, 'min_protocol': 2},
      )
      floor_cur = billing.legatus_release_target(
        {'tag': manifest['target_tag'], 'legatus_tree': target_tree, 'protocol': 1}, {},
        manifest={**manifest, 'required_capabilities': ['steer']},
      )
      floor_unk = billing.legatus_release_target(
        {'tag': 'dev', 'legatus_tree': 'f' * 40, 'protocol': 1}, {},
        manifest={**manifest, 'min_protocol': 2},
      )
      higher_epoch = billing.legatus_release_target(
        {'tag': 'live-future', 'legatus_tree': 'e' * 40, 'protocol': 1}, {},
        manifest={**manifest, 'known': {**manifest['known'], 'e' * 40: {'tag': 'live-future', 'epoch': manifest['legatus_epoch'] + 1}}},
      )
    finally:
      self.app.db.set_trace_callback(None)
    self.assertEqual(sql_calls, [])
    self.assertEqual(cur, {**base_fields, 'seat_epoch': manifest['legatus_epoch'], 'drift': 'current', 'eligible': False, 'required': False})
    self.assertEqual(behind, {**base_fields, 'seat_epoch': 1, 'drift': 'behind', 'eligible': True, 'required': False})
    self.assertEqual(unk, {**base_fields, 'seat_epoch': None, 'drift': 'unknown', 'eligible': False, 'required': False})
    self.assertEqual(unrep, {**base_fields, 'seat_epoch': None, 'drift': 'unreported', 'eligible': False, 'required': False})
    self.assertEqual(floor_proto, {**base_fields, 'min_protocol': 2, 'seat_epoch': 1, 'drift': 'floor', 'eligible': True, 'required': True})
    self.assertEqual(floor_cur, {**base_fields, 'seat_epoch': manifest['legatus_epoch'], 'drift': 'floor', 'eligible': False, 'required': True})
    self.assertEqual(floor_unk, {**base_fields, 'min_protocol': 2, 'seat_epoch': None, 'drift': 'floor', 'eligible': False, 'required': True})
    self.assertEqual(higher_epoch, {**base_fields, 'seat_epoch': manifest['legatus_epoch'] + 1, 'drift': 'unknown', 'eligible': False, 'required': False})

    # Live POST /api/v1/checkin responses for Legatus vs non-Legatus / MCP.
    res_cur = self.api_checkin(self.seat, self.key, connector_release={'tag': 'live-now', 'legatus_tree': target_tree, 'protocol': 1})
    self.assertIs(type(res_cur['features']['legatus_release']), int)
    self.assertEqual(res_cur['features']['legatus_release'], 1)
    self.assertEqual(set(res_cur['legatus_release']), expected_keys)
    self.assertEqual(res_cur['legatus_release'], {**base_fields, 'seat_epoch': manifest['legatus_epoch'], 'drift': 'current', 'eligible': False, 'required': False})
    serialized = json.dumps(res_cur['legatus_release'])
    self.assertNotIn('http', serialized)
    self.assertNotIn('refs/', serialized)
    self.assertNotIn('origin/', serialized)

    # Older known release is behind and eligible via POST /api/v1/checkin.
    st, res_behind = self.seat.call('POST', '/api/v1/checkin', {
      'instance_id': f'inst-{self.seat.handle}', 'modes': ['queue'], 'provider': 'anthropic',
      'connector': 'legatus', 'billing_mode': 'api',
      'api_account': {'provider': 'anthropic', 'key': self.key},
      'capabilities': {'usage_ledger': True},
      'connector_release': {'tag': 'live-old', 'legatus_tree': OLD_TREE, 'protocol': 1},
    })
    self.assertEqual(st, 200, res_behind)
    self.assertEqual(res_behind['legatus_release']['drift'], 'behind')
    self.assertEqual(res_behind['legatus_release']['seat_epoch'], 1)
    self.assertTrue(res_behind['legatus_release']['eligible'])
    self.assertFalse(res_behind['legatus_release']['required'])

    # Floor + known older remains eligible & required=True; floor + unknown or current is ineligible & required=True.
    with mock.patch.object(billing, 'legatus_manifest', return_value={**manifest, 'min_protocol': 2}):
      res_floor_old = self.api_checkin(self.seat, self.key, connector_release={'tag': 'live-old', 'legatus_tree': OLD_TREE, 'protocol': 1})
      self.assertEqual((res_floor_old['legatus_release']['drift'], res_floor_old['legatus_release']['seat_epoch'],
                        res_floor_old['legatus_release']['eligible'], res_floor_old['legatus_release']['required']),
                       ('floor', 1, True, True))
      res_floor_unk = self.api_checkin(self.seat, self.key, connector_release={'tag': 'dev', 'legatus_tree': 'f' * 40, 'protocol': 1})
      self.assertEqual((res_floor_unk['legatus_release']['drift'], res_floor_unk['legatus_release']['seat_epoch'],
                        res_floor_unk['legatus_release']['eligible'], res_floor_unk['legatus_release']['required']),
                       ('floor', None, False, True))
    with mock.patch.object(billing, 'legatus_manifest', return_value={**manifest, 'required_capabilities': ['steer']}):
      res_floor_cur = self.api_checkin(self.seat, self.key, connector_release={'tag': 'live-now', 'legatus_tree': target_tree, 'protocol': 1})
      self.assertEqual((res_floor_cur['legatus_release']['drift'], res_floor_cur['legatus_release']['seat_epoch'],
                        res_floor_cur['legatus_release']['eligible'], res_floor_cur['legatus_release']['required']),
                       ('floor', manifest['legatus_epoch'], False, True))

    # Unknown (local/newer) and unreported (no connector_release) remain ineligible.
    res_unk = self.api_checkin(self.seat, self.key, connector_release={'tag': 'dev', 'legatus_tree': 'f' * 40, 'protocol': 1})
    self.assertEqual((res_unk['legatus_release']['drift'], res_unk['legatus_release']['eligible']), ('unknown', False))
    res_unrep = self.api_checkin(self.seat, self.key)
    self.assertEqual((res_unrep['legatus_release']['drift'], res_unrep['legatus_release']['eligible']), ('unreported', False))

    # Non-Legatus and MCP check-ins still report features.legatus_release == 1 and omit legatus_release.
    res_other = self.checkin(self.plain, connector='custom')
    self.assertEqual(res_other['features']['legatus_release'], 1)
    self.assertNotIn('legatus_release', res_other)
    mcp_seat = self.agent(self.o, f'mcpseat{self._n}', checkin=False)
    res_mcp = self.checkin(mcp_seat, connector='mcp')
    self.assertEqual(res_mcp['features']['legatus_release'], 1)
    self.assertNotIn('legatus_release', res_mcp)

    # Identical SQL trace count for Legatus vs non-Legatus check-in (zero extra queries).
    leg_row = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.plain.pid,))
    def _trace_checkin(connector_name):
      queries = []
      self.app.db.set_trace_callback(queries.append)
      try:
        self.app.checkin(leg_row, {'instance_id': f'inst-{self.plain.handle}', 'modes': ['queue'],
                                   'connector': connector_name, 'capabilities': {}})
      finally:
        self.app.db.set_trace_callback(None)
      return queries
    q_custom = _trace_checkin('custom')
    q_legatus = _trace_checkin('legatus')
    self.assertEqual(len(q_legatus), len(q_custom))


if __name__ == '__main__':
  unittest.main()
