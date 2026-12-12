#!/usr/bin/env python3
# =============================================================================
# downgrade_v38.py: take a schema-38 Lyra database back to schema 37 without losing later writes (Task #264).
#
#   python3 scripts/downgrade_v38.py /path/to/lyra.sqlite --export v38-billing.json          # dry run: counts only
#   python3 scripts/downgrade_v38.py /path/to/lyra.sqlite --export v38-billing.json --yes    # export, then downgrade
#
# Stop the server first and keep a backup. The script writes everything schema 38 added to a JSON file (the usage
# ledger, price overrides, reconciliations, the monthly caps, presence.connector_release and billing_mode, the
# billing time zone, and the API pools with their members) and then, in one transaction, detaches the seats from the
# API pools, deletes those pools, drops the v38 tables and columns and sets schema_version to 37. Every other row stays
# as it is, so a v37 server can run on writes made after the v38 deploy. A v38 server later migrates the file again;
# the exported rows are not imported back automatically. Needs SQLite 3.35 or later (ALTER TABLE ... DROP COLUMN).
# =============================================================================

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

TABLES = ('usage_ledger', 'price_overrides', 'billing_reconciliations')
INDEXES = ('idx_usage_principal_time', 'idx_usage_scope_time', 'idx_usage_task_time', 'idx_price_overrides_model',
           'idx_billing_recon_pool')
COLUMNS = (('pools', 'monthly_cap_nusd'), ('presence', 'connector_release'), ('presence', 'billing_mode'))


def rows(c, sql, args=()):
  cur = c.execute(sql, args)
  names = [d[0] for d in cur.description]
  return [dict(zip(names, r)) for r in cur.fetchall()]


def collect(c):
  api_pools = rows(c, "SELECT * FROM pools WHERE account_key LIKE 'api:%'")
  ids = [p['id'] for p in api_pools]
  members = rows(c, f"SELECT id, pool_id, pool_since, pool_account_key FROM principals WHERE pool_id IN ({','.join('?' * len(ids))})",
                 ids) if ids else []
  tz = c.execute("SELECT value FROM meta WHERE key='billing_timezone'").fetchone()
  return {
    'schema_version': 38,
    'tables': {t: rows(c, f'SELECT * FROM {t} ORDER BY id') for t in TABLES},
    'pool_caps': rows(c, 'SELECT id, monthly_cap_nusd FROM pools WHERE monthly_cap_nusd IS NOT NULL'),
    'presence': rows(c, 'SELECT principal_id, connector_release, billing_mode FROM presence '
                        'WHERE connector_release IS NOT NULL OR billing_mode IS NOT NULL'),
    'api_pools': api_pools, 'api_pool_members': members,
    'billing_timezone': tz[0] if tz else None,
  }


def downgrade(c, data):
  ids = [p['id'] for p in data['api_pools']]
  c.execute('BEGIN IMMEDIATE')
  try:
    if ids:
      marks = ','.join('?' * len(ids))
      c.execute(f'UPDATE principals SET pool_id=NULL, pool_since=NULL, pool_account_key=NULL WHERE pool_id IN ({marks})', ids)
      c.execute(f'UPDATE invites SET pool_id=NULL WHERE pool_id IN ({marks})', ids)
      c.execute(f'DELETE FROM pools WHERE id IN ({marks})', ids)
    for name in INDEXES:
      c.execute(f'DROP INDEX IF EXISTS {name}')
    for name in reversed(TABLES):                       # reconciliations reference nothing the others need
      c.execute(f'DROP TABLE IF EXISTS {name}')
    for table, col in COLUMNS:
      if col in {r[1] for r in c.execute(f'PRAGMA table_info({table})')}:
        c.execute(f'ALTER TABLE {table} DROP COLUMN {col}')
    c.execute("DELETE FROM meta WHERE key='billing_timezone'")
    c.execute("UPDATE meta SET value='37' WHERE key='schema_version'")
    c.execute('COMMIT')
  except BaseException:
    c.execute('ROLLBACK')
    raise


def main(argv=None):
  ap = argparse.ArgumentParser(description='Export the schema 38 billing data, then take the database back to schema 37.')
  ap.add_argument('db', type=Path)
  ap.add_argument('--export', type=Path, required=True, help='JSON file to write first (must not exist)')
  ap.add_argument('--yes', action='store_true', help='really downgrade (without it: report what would happen)')
  a = ap.parse_args(argv)
  if sqlite3.sqlite_version_info < (3, 35, 0):
    print(f'SQLite {sqlite3.sqlite_version} cannot drop columns; 3.35 or later is needed', file=sys.stderr)
    return 2
  if not a.db.is_file():
    print(f'{a.db}: no such database', file=sys.stderr)
    return 2
  c = sqlite3.connect(str(a.db), isolation_level=None)
  try:
    c.execute('PRAGMA busy_timeout=5000')
    v = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not v or v[0] != '38':
      print(f'{a.db}: schema {v[0] if v else "unknown"}, not 38; nothing to do', file=sys.stderr)
      return 2
    data = collect(c)
    counts = {t: len(data['tables'][t]) for t in TABLES}
    counts.update(api_pools=len(data['api_pools']), api_pool_members=len(data['api_pool_members']),
                  pool_caps=len(data['pool_caps']), presence=len(data['presence']))
    print('would export and drop' if not a.yes else 'exporting and dropping', json.dumps(counts))
    if not a.yes:
      return 0
    if a.export.exists():
      print(f'{a.export} exists; choose a new file', file=sys.stderr)
      return 2
    with open(a.export, 'x', encoding='utf-8') as fh:
      json.dump(data, fh, ensure_ascii=False, indent=1)
      fh.flush()
      os.fsync(fh.fileno())
    downgrade(c, data)
    bad = c.execute('PRAGMA foreign_key_check').fetchall()
    ok = c.execute('PRAGMA integrity_check').fetchone()[0]
    print(f'schema 37; integrity {ok}; foreign key issues {len(bad)}; export {a.export}')
    return 0 if ok == 'ok' else 1
  finally:
    c.close()


if __name__ == '__main__':
  sys.exit(main())
