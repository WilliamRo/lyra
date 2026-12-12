#!/usr/bin/env python3
"""Offline only. Stop Lyra and back up first. Export native billing before returning to v39.

Rows that v39 cannot faithfully represent are exported and removed, never converted. Keep the
pre-downgrade backup to restore complete currency history. Do not resume ingestion on the old
server for a switched pool.
"""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

TABLES = ('pool_caps', 'pool_currencies', 'rate_cards', 'billing_adjustments')
LEDGER_COLS = ('usage_source', 'usage_missing', 'cost_currency', 'cost_amount_nanos', 'cost_nanos', 'currency')
BILLS_V39 = """CREATE TABLE IF NOT EXISTS billing_reconciliations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pool_id INTEGER NOT NULL REFERENCES pools(id),
  period_start REAL NOT NULL,
  period_end REAL NOT NULL,
  official_nusd INTEGER,
  official_tokens INTEGER,
  ledger_nusd INTEGER NOT NULL,
  ledger_tokens INTEGER NOT NULL,
  ledger_unpriced_tokens INTEGER NOT NULL,
  ledger_max_id INTEGER NOT NULL,
  delta_nusd INTEGER,
  delta_tokens INTEGER,
  note TEXT,
  actor_id INTEGER NOT NULL REFERENCES principals(id),
  created_at REAL NOT NULL,
  supersedes_id INTEGER REFERENCES billing_reconciliations(id),
  idempotency_key TEXT UNIQUE,
  CHECK (official_nusd IS NOT NULL OR official_tokens IS NOT NULL),
  CHECK (period_end > period_start)
);
CREATE INDEX IF NOT EXISTS idx_billing_recon_pool ON billing_reconciliations(pool_id, period_end);
"""


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('db', type=Path)
  parser.add_argument('--export', type=Path, required=True)
  parser.add_argument('--yes', action='store_true')
  a = parser.parse_args(argv)
  if not a.db.is_file():
    return 2
  c = sqlite3.connect(str(a.db), isolation_level=None)
  c.row_factory = sqlite3.Row
  try:
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('BEGIN IMMEDIATE' if a.yes else 'BEGIN')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != '40':
      print('Expected schema 40', file=sys.stderr)
      return 2
    if not a.yes:
      print('Dry run. Export billing data and remove nonrepresentable rows only with --yes.')
      return 0
    # Stream the snapshot under the same write lock. Never overwrite an earlier export.
    try:
      with a.export.open('x', encoding='utf-8') as out:
        out.write('{"schema_version":40,"tables":{')
        for index, table in enumerate((*TABLES, 'usage_ledger', 'billing_reconciliations', 'pools')):
          if index:
            out.write(',')
          out.write(json.dumps(table) + ':[')
          cols = 'id,monthly_cap_nusd,monthly_cap_nanos,monthly_cap_currency' if table == 'pools' else '*'
          for i, row in enumerate(c.execute(f'SELECT {cols} FROM {table} ORDER BY id')):
            if i:
              out.write(',')
            json.dump(dict(row), out, ensure_ascii=False)
          out.write(']')
        out.write('}}')
        out.flush()
        os.fsync(out.fileno())
    except FileExistsError:
      print('Choose a new export file', file=sys.stderr)
      return 2
    # Keep complete USD turns only. Removing one bucket would make a retry conflict with its siblings.
    c.execute("DELETE FROM usage_ledger WHERE (principal_id,turn_id) IN (SELECT principal_id,turn_id "
              "FROM usage_ledger WHERE currency!='USD' OR usage_missing=1)")
    for col in LEDGER_COLS:
      c.execute('ALTER TABLE usage_ledger DROP COLUMN ' + col)
    # A switch back to USD keeps only a cap explicitly set in the returning USD interval.
    c.execute("""UPDATE pools SET monthly_cap_nusd=(
        SELECT cap_nanos FROM pool_caps WHERE currency_id=(
          SELECT id FROM pool_currencies WHERE pool_id=pools.id AND effective_from<=unix_now
          ORDER BY effective_from DESC LIMIT 1)
        AND currency='USD' ORDER BY effective_from DESC,id DESC LIMIT 1)
      FROM (SELECT CAST(strftime('%s','now') AS INTEGER) AS unix_now)
      WHERE EXISTS (SELECT 1 FROM pool_currencies WHERE pool_id=pools.id AND effective_from<=unix_now)""")
    for col in ('monthly_cap_currency', 'monthly_cap_nanos'):
      c.execute('ALTER TABLE pools DROP COLUMN ' + col)
    for table in TABLES:
      c.execute('DROP TABLE ' + table)
    table, index, _ = BILLS_V39.split(';')
    c.execute(table.replace('billing_reconciliations', 'bills_v39'))
    cols = ','.join(r[1] for r in c.execute('PRAGMA table_info(bills_v39)'))
    # Omit only unrepresentable correction chains. Leaving half a chain can reactivate a superseded bill.
    c.execute(f"""WITH RECURSIVE omitted(id) AS (
        SELECT id FROM billing_reconciliations
          WHERE currency!='USD' OR ledger_tokens IS NULL OR ledger_missing_turns>0
        UNION SELECT b.id FROM billing_reconciliations b JOIN omitted o ON b.supersedes_id=o.id
        UNION SELECT b.supersedes_id FROM billing_reconciliations b JOIN omitted o ON b.id=o.id
          WHERE b.supersedes_id IS NOT NULL)
      INSERT INTO bills_v39({cols}) SELECT {cols} FROM billing_reconciliations
      WHERE id NOT IN (SELECT id FROM omitted)""")
    c.execute('DROP TABLE billing_reconciliations')
    c.execute('ALTER TABLE bills_v39 RENAME TO billing_reconciliations')
    c.execute(index)
    c.execute("UPDATE meta SET value='39' WHERE key='schema_version'")
    c.commit()
    return 0
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
