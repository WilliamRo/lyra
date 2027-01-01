#!/usr/bin/env python3
"""Read-only SQLite storage & redundancy diagnostic report for Lyra backups (stdlib-only).

Inspects an offline SQLite snapshot copy strictly read-only (?mode=ro&immutable=1 by default,
refusing symlinks and live WAL/journal sidecars unless --allow-wal is explicitly passed on an
offline copy). Reports page/freelist/auto_vacuum PRAGMAs, per-table and per-index dbstat byte
totals, and UTF-8 byte sums for high-impact JSON/TEXT columns.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import errno
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple


SQLITE_MAGIC = b'SQLite format 3\x00'

AUTO_VACUUM_NAMES = {
  0: 'NONE',
  1: 'FULL',
  2: 'INCREMENTAL',
}

# Target tables and JSON/TEXT columns audited for storage & redundancy hotspots.
TARGET_COLUMNS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
  ('widget_bot_events', ('detail_json',)),
  ('widget_state_audit', ('before_json', 'after_json', 'fields_json')),
  ('widget_record_log', ('detail_json',)),
  ('widget_records', ('body', 'meta_json', 'title')),
  ('events', ('payload',)),
  ('messages', ('body', 'hook_warnings')),
  ('atrium_audit', ('response_json', 'before_json', 'after_json')),
  ('delivery_attempts', ()),
  ('usage_ledger', ()),
  ('ci_runs', ('checks_json',)),
  ('idle_visits', ('gate_json', 'result_json')),
  ('widget_states', ('public_json',)),
  ('widget_actions', ('payload_json',)),
  ('delivery_progress', ('summary', 'bullets')),
  ('message_progress', ('summary', 'bullets')),
)


class ReportError(RuntimeError):
  """Raised when the target database path is invalid, unsafe, or unreadable."""


def _quote_ident(name: str) -> str:
  return '"' + str(name).replace('"', '""') + '"'


def _lstat_if_exists(path: Path) -> Optional[os.stat_result]:
  try:
    return os.lstat(path)
  except FileNotFoundError:
    return None
  except OSError as exc:
    raise ReportError(f'cannot stat {path}: {exc}') from exc


def _verify_sqlite_regular_file(path: Path) -> os.stat_result:
  st = _lstat_if_exists(path)
  if st is None:
    raise ReportError(f'database file not found: {path}')
  if stat.S_ISLNK(st.st_mode):
    raise ReportError(f'refusing symlink database path: {path}')
  if not stat.S_ISREG(st.st_mode):
    raise ReportError(f'database path is not a regular file: {path}')

  flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
  try:
    fd = os.open(str(path), flags)
  except OSError as exc:
    if exc.errno == errno.ELOOP:
      raise ReportError(f'refusing symlink database path: {path}') from exc
    raise ReportError(f'cannot open database file read-only: {path} ({exc})') from exc
  try:
    fst = os.fstat(fd)
    if not stat.S_ISREG(fst.st_mode):
      raise ReportError(f'database path is not a regular file: {path}')
    header = os.read(fd, len(SQLITE_MAGIC))
  finally:
    os.close(fd)

  if header != SQLITE_MAGIC:
    raise ReportError(f'not a valid SQLite 3 database file: {path}')
  return fst


def _copy_regular_nofollow(src: Path, dst: Path) -> None:
  """Copy a regular non-symlink file into a private 0600 file without following symlinks."""
  binary_flag = getattr(os, 'O_BINARY', 0)
  read_flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | binary_flag
  try:
    src_fd = os.open(str(src), read_flags)
  except OSError as exc:
    if exc.errno == errno.ELOOP:
      raise ReportError(f'refusing symlink file: {src}') from exc
    raise ReportError(f'cannot read file: {src} ({exc})') from exc
  try:
    st = os.fstat(src_fd)
    if not stat.S_ISREG(st.st_mode):
      raise ReportError(f'not a regular file: {src}')
    write_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | binary_flag
    dst_fd = os.open(str(dst), write_flags, 0o600)
    try:
      while True:
        chunk = os.read(src_fd, 1024 * 1024)
        if not chunk:
          break
        view = memoryview(chunk)
        written = 0
        while written < len(view):
          written += os.write(dst_fd, view[written:])
    finally:
      os.close(dst_fd)
  finally:
    os.close(src_fd)


def _open_readonly(db_path: Path, *, allow_wal: bool = False) -> Tuple[sqlite3.Connection, Dict[str, Any], Optional[Path]]:
  """Validate path safety and open SQLite strictly read-only without mutating source files.

  When sidecars exist and allow_wal=True, copies the DB and its WAL/journal sidecars into a
  private 0700 temp directory first so SQLite never creates or modifies -shm in the source directory.
  """
  fst = _verify_sqlite_regular_file(db_path)

  sidecar_names = ('-wal', '-shm', '-journal')
  sidecar_sizes: Dict[str, int] = {}
  present_sidecars: List[str] = []
  for suffix in sidecar_names:
    sp = db_path.parent / (db_path.name + suffix)
    sst = _lstat_if_exists(sp)
    if sst is None:
      sidecar_sizes[suffix] = 0
      continue
    if stat.S_ISLNK(sst.st_mode):
      raise ReportError(f'refusing symlink sidecar file: {sp}')
    if not stat.S_ISREG(sst.st_mode):
      raise ReportError(f'refusing non-regular sidecar file: {sp}')
    sidecar_sizes[suffix] = int(sst.st_size)
    present_sidecars.append(sp.name)

  if present_sidecars and not allow_wal:
    names = ', '.join(present_sidecars)
    raise ReportError(
      f'refusing database with sidecar file(s) ({names}) beside {db_path.name}; '
      'inspect an offline backup snapshot copy instead, or pass --allow-wal on an offline copy'
    )

  temp_dir: Optional[Path] = None
  open_target = db_path
  # Without sidecars, open source directly with immutable=1 (zero disk/SHM writes).
  # With sidecars + allow_wal, inspect a disposable private copy so source files and directory stay untouched.
  has_replay_sidecars = bool(sidecar_sizes['-wal'] or sidecar_sizes['-journal']) or (
    (db_path.parent / (db_path.name + '-wal')).exists()
    or (db_path.parent / (db_path.name + '-journal')).exists()
  )
  use_immutable = not present_sidecars
  try:
    if present_sidecars:
      temp_dir = Path(tempfile.mkdtemp(prefix='db_size_report_wal_'))
      os.chmod(temp_dir, 0o700)
      open_target = temp_dir / 'snapshot.sqlite'
      _copy_regular_nofollow(db_path, open_target)
      for suffix in ('-wal', '-journal'):
        sp = db_path.parent / (db_path.name + suffix)
        if _lstat_if_exists(sp) is not None:
          _copy_regular_nofollow(sp, temp_dir / ('snapshot.sqlite' + suffix))
      # If only a stale -shm existed without -wal/-journal, open the copy immutable too.
      use_immutable = not has_replay_sidecars

    base_uri = open_target.resolve().as_uri()
    uri = f'{base_uri}?mode=ro&immutable=1' if use_immutable else f'{base_uri}?mode=ro'

    try:
      conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)
    except sqlite3.Error as exc:
      raise ReportError(f'failed to open SQLite database read-only: {exc}') from exc

    try:
      conn.row_factory = sqlite3.Row
      conn.execute('PRAGMA query_only=ON')
      conn.execute('PRAGMA temp_store=MEMORY')
      qonly = conn.execute('PRAGMA query_only').fetchone()
      if not qonly or int(qonly[0]) != 1:
        raise ReportError('failed to enforce PRAGMA query_only=ON')
    except BaseException:
      conn.close()
      raise
  except BaseException:
    if temp_dir is not None:
      shutil.rmtree(temp_dir, ignore_errors=True)
    raise

  file_bytes = int(fst.st_size)
  wal_bytes = sidecar_sizes['-wal']
  shm_bytes = sidecar_sizes['-shm']
  journal_bytes = sidecar_sizes['-journal']
  meta = {
    'file_bytes': file_bytes,
    'wal_bytes': wal_bytes,
    'shm_bytes': shm_bytes,
    'journal_bytes': journal_bytes,
    'total_bytes': file_bytes + wal_bytes + shm_bytes + journal_bytes,
    'immutable': use_immutable,
    'temp_copy': temp_dir is not None,
  }
  return conn, meta, temp_dir


def _pragma_scalar(conn: sqlite3.Connection, name: str) -> Any:
  row = conn.execute(f'PRAGMA {name}').fetchone()
  return row[0] if row is not None else None


def _table_columns(conn: sqlite3.Connection, table: str) -> set:
  rows = conn.execute(f'PRAGMA table_info({_quote_ident(table)})').fetchall()
  return {str(r[1]) for r in rows}


def _collect_dbstat(conn: sqlite3.Connection, top: int, total_page_bytes: int) -> Tuple[bool, List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, int]]:
  try:
    rows = conn.execute(
      'SELECT name, COUNT(*) AS pages, COALESCE(SUM(pgsize), 0) AS bytes, '
      'COALESCE(SUM(payload), 0) AS payload_bytes, COALESCE(SUM(unused), 0) AS unused_bytes '
      'FROM dbstat GROUP BY name ORDER BY bytes DESC, name ASC'
    ).fetchall()
  except sqlite3.OperationalError:
    return False, [], [], {}

  master_rows = conn.execute(
    "SELECT name, type, tbl_name FROM sqlite_master WHERE type IN ('table', 'index')"
  ).fetchall()
  master_map = {str(r['name']): (str(r['type']), str(r['tbl_name'])) for r in master_rows}

  objects: List[Dict[str, Any]] = []
  by_table: Dict[str, Dict[str, Any]] = {}
  for r in rows:
    name = str(r['name'])
    obj_type, tbl_name = master_map.get(name, ('internal', name))
    n_pages = int(r['pages'])
    n_bytes = int(r['bytes'])
    n_payload = int(r['payload_bytes'])
    n_unused = int(r['unused_bytes'])
    pct = round(100.0 * n_bytes / total_page_bytes, 2) if total_page_bytes > 0 else 0.0
    objects.append({
      'name': name,
      'type': obj_type,
      'table': tbl_name,
      'pages': n_pages,
      'bytes': n_bytes,
      'payload_bytes': n_payload,
      'unused_bytes': n_unused,
      'pct_of_db': pct,
    })

    bucket = by_table.setdefault(tbl_name, {
      'table': tbl_name,
      'table_bytes': 0,
      'index_bytes': 0,
      'total_bytes': 0,
      'pages': 0,
      'payload_bytes': 0,
      'unused_bytes': 0,
      'index_count': 0,
    })
    if obj_type == 'index' or name.startswith('sqlite_autoindex_'):
      bucket['index_bytes'] += n_bytes
      bucket['index_count'] += 1
    else:
      bucket['table_bytes'] += n_bytes
    bucket['total_bytes'] += n_bytes
    bucket['pages'] += n_pages
    bucket['payload_bytes'] += n_payload
    bucket['unused_bytes'] += n_unused

  table_totals = {k: int(v['total_bytes']) for k, v in by_table.items()}
  sorted_tables = sorted(by_table.values(), key=lambda x: (-x['total_bytes'], x['table']))
  user_tables = {str(r['name']) for r in master_rows if r['type'] == 'table'}

  top_tables: List[Dict[str, Any]] = []
  for item in sorted_tables[:top]:
    tname = item['table']
    row_count: Optional[int] = None
    if tname in user_tables:
      row_count = int(conn.execute(f'SELECT COUNT(*) FROM {_quote_ident(tname)}').fetchone()[0])
    pct = round(100.0 * item['total_bytes'] / total_page_bytes, 2) if total_page_bytes > 0 else 0.0
    top_tables.append({
      **item,
      'rows': row_count,
      'pct_of_db': pct,
    })

  return True, top_tables, objects[:top], table_totals


def _collect_column_payloads(conn: sqlite3.Connection, table_totals: Dict[str, int]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
  existing_tables = {
    str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
  }
  payloads: List[Dict[str, Any]] = []
  breakdowns: Dict[str, Any] = {}

  for table, target_cols in TARGET_COLUMNS:
    if table not in existing_tables:
      continue
    present_cols = _table_columns(conn, table)
    cols = [c for c in target_cols if c in present_cols]
    qtbl = _quote_ident(table)
    select_parts = ['COUNT(*) AS _row_count']
    for col in cols:
      qcol = _quote_ident(col)
      select_parts.append(f'SUM(CASE WHEN {qcol} IS NOT NULL THEN 1 ELSE 0 END) AS {_quote_ident(col + "__nn")}')
      select_parts.append(f'COALESCE(SUM(LENGTH(CAST({qcol} AS BLOB))), 0) AS {_quote_ident(col + "__bytes")}')
      select_parts.append(f'COALESCE(MAX(LENGTH(CAST({qcol} AS BLOB))), 0) AS {_quote_ident(col + "__max")}')
    row = conn.execute(f'SELECT {", ".join(select_parts)} FROM {qtbl}').fetchone()
    col_stats: Dict[str, Dict[str, int]] = {}
    sum_bytes = 0
    for col in cols:
      c_bytes = int(row[col + '__bytes'])
      sum_bytes += c_bytes
      col_stats[col] = {
        'non_null_rows': int(row[col + '__nn'] or 0),
        'bytes': c_bytes,
        'max_bytes': int(row[col + '__max']),
      }
    payloads.append({
      'table': table,
      'rows': int(row['_row_count']),
      'columns_bytes': sum_bytes,
      'dbstat_bytes': table_totals.get(table),
      'columns': col_stats,
    })

  # High-signal breakdowns for known redundancy hotspots.
  if 'widget_bot_events' in existing_tables:
    wbe_cols = _table_columns(conn, 'widget_bot_events')
    if {'event_kind', 'idempotency_key', 'detail_json'}.issubset(wbe_cols):
      r = conn.execute(
        """
        SELECT
          COUNT(*) AS patch_rows,
          COALESCE(SUM(LENGTH(CAST(detail_json AS BLOB))), 0) AS patch_bytes,
          SUM(CASE WHEN idempotency_key IS NULL THEN 1 ELSE 0 END) AS null_idem_rows,
          COALESCE(SUM(CASE WHEN idempotency_key IS NULL THEN LENGTH(CAST(detail_json AS BLOB)) ELSE 0 END), 0) AS null_idem_bytes,
          SUM(CASE WHEN idempotency_key IS NULL AND instr(detail_json, '"response":') > 0 THEN 1 ELSE 0 END) AS null_idem_resp_rows,
          COALESCE(SUM(CASE WHEN idempotency_key IS NULL AND instr(detail_json, '"response":') > 0 THEN LENGTH(CAST(detail_json AS BLOB)) ELSE 0 END), 0) AS null_idem_resp_bytes,
          SUM(CASE WHEN idempotency_key IS NOT NULL THEN 1 ELSE 0 END) AS non_null_idem_rows,
          COALESCE(SUM(CASE WHEN idempotency_key IS NOT NULL THEN LENGTH(CAST(detail_json AS BLOB)) ELSE 0 END), 0) AS non_null_idem_bytes,
          SUM(CASE WHEN idempotency_key IS NOT NULL AND instr(detail_json, '"response":') > 0 THEN 1 ELSE 0 END) AS non_null_idem_resp_rows,
          COALESCE(SUM(CASE WHEN idempotency_key IS NOT NULL AND instr(detail_json, '"response":') > 0 THEN LENGTH(CAST(detail_json AS BLOB)) ELSE 0 END), 0) AS non_null_idem_resp_bytes
        FROM widget_bot_events
        WHERE event_kind = 'patch'
        """
      ).fetchone()
      breakdowns['widget_bot_events_patch'] = {
        'patch_rows': int(r['patch_rows'] or 0),
        'patch_bytes': int(r['patch_bytes'] or 0),
        'null_idem_rows': int(r['null_idem_rows'] or 0),
        'null_idem_bytes': int(r['null_idem_bytes'] or 0),
        'null_idem_with_response_rows': int(r['null_idem_resp_rows'] or 0),
        'null_idem_with_response_bytes': int(r['null_idem_resp_bytes'] or 0),
        'non_null_idem_rows': int(r['non_null_idem_rows'] or 0),
        'non_null_idem_bytes': int(r['non_null_idem_bytes'] or 0),
        'non_null_idem_with_response_rows': int(r['non_null_idem_resp_rows'] or 0),
        'non_null_idem_with_response_bytes': int(r['non_null_idem_resp_bytes'] or 0),
      }

  if 'widget_state_audit' in existing_tables:
    wsa_cols = _table_columns(conn, 'widget_state_audit')
    if {'actor_kind', 'before_json', 'after_json'}.issubset(wsa_cols):
      actor_rows = conn.execute(
        "SELECT COALESCE(actor_kind, 'unknown') AS kind, COUNT(*) AS rows, "
        'COALESCE(SUM(LENGTH(CAST(before_json AS BLOB))), 0) AS before_bytes, '
        'COALESCE(SUM(LENGTH(CAST(after_json AS BLOB))), 0) AS after_bytes '
        "FROM widget_state_audit GROUP BY COALESCE(actor_kind, 'unknown') ORDER BY (before_bytes + after_bytes) DESC"
      ).fetchall()
      breakdowns['widget_state_audit_by_actor'] = {
        str(r['kind']): {
          'rows': int(r['rows']),
          'before_bytes': int(r['before_bytes']),
          'after_bytes': int(r['after_bytes']),
          'total_bytes': int(r['before_bytes']) + int(r['after_bytes']),
        }
        for r in actor_rows
      }

  if 'events' in existing_tables:
    ev_cols = _table_columns(conn, 'events')
    if {'type', 'payload'}.issubset(ev_cols):
      ev_rows = conn.execute(
        'SELECT type, COUNT(*) AS rows, COALESCE(SUM(LENGTH(CAST(payload AS BLOB))), 0) AS payload_bytes '
        'FROM events GROUP BY type ORDER BY payload_bytes DESC, rows DESC LIMIT 10'
      ).fetchall()
      breakdowns['events_by_type_top'] = [
        {'type': str(r['type']), 'rows': int(r['rows']), 'payload_bytes': int(r['payload_bytes'])}
        for r in ev_rows
      ]

  progress_done: Dict[str, Dict[str, int]] = {}
  for ptbl in ('delivery_progress', 'message_progress'):
    if ptbl not in existing_tables:
      continue
    pcols = _table_columns(conn, ptbl)
    if {'phase', 'summary', 'bullets'}.issubset(pcols):
      pr = conn.execute(
        f'SELECT COUNT(*) AS rows, '
        f'COALESCE(SUM(COALESCE(LENGTH(CAST(summary AS BLOB)), 0) + COALESCE(LENGTH(CAST(bullets AS BLOB)), 0)), 0) AS payload_bytes '
        f"FROM {_quote_ident(ptbl)} WHERE phase = 'done' AND (summary IS NOT NULL OR bullets IS NOT NULL)"
      ).fetchone()
      progress_done[ptbl] = {'rows': int(pr['rows'] or 0), 'payload_bytes': int(pr['payload_bytes'] or 0)}
  if progress_done:
    breakdowns['progress_done_nonnull'] = progress_done

  payloads.sort(key=lambda x: (-(x['columns_bytes'] or 0), -(x['dbstat_bytes'] or 0), x['table']))
  return payloads, breakdowns


def build_report(db_path: Path, *, top: int = 25, allow_wal: bool = False) -> Dict[str, Any]:
  """Build a strictly read-only SQLite storage breakdown report."""
  if top < 1:
    raise ReportError('--top must be >= 1')
  path = Path(db_path)
  conn, file_meta, temp_dir = _open_readonly(path, allow_wal=allow_wal)
  try:
    with closing(conn):
      page_size = int(_pragma_scalar(conn, 'page_size') or 0)
      page_count = int(_pragma_scalar(conn, 'page_count') or 0)
      freelist_count = int(_pragma_scalar(conn, 'freelist_count') or 0)
      auto_vacuum = int(_pragma_scalar(conn, 'auto_vacuum') or 0)
      journal_mode = str(_pragma_scalar(conn, 'journal_mode') or '')
      user_version = int(_pragma_scalar(conn, 'user_version') or 0)

      schema_version: Optional[int] = user_version
      if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        mrow = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if mrow is not None:
          try:
            schema_version = int(mrow[0])
          except (TypeError, ValueError):
            schema_version = user_version

      total_page_bytes = page_size * page_count
      freelist_bytes = page_size * freelist_count
      used_bytes = max(0, total_page_bytes - freelist_bytes)
      freelist_pct = round(100.0 * freelist_count / page_count, 2) if page_count > 0 else 0.0

      dbstat_ok, top_tables, top_objects, table_totals = _collect_dbstat(conn, top, total_page_bytes)
      col_payloads, breakdowns = _collect_column_payloads(conn, table_totals)

      return {
        'path': str(path),
        'read_only': True,
        'immutable': file_meta['immutable'],
        'temp_copy': file_meta['temp_copy'],
        'sqlite_version': sqlite3.sqlite_version,
        'file_bytes': file_meta['file_bytes'],
        'wal_bytes': file_meta['wal_bytes'],
        'shm_bytes': file_meta['shm_bytes'],
        'journal_bytes': file_meta['journal_bytes'],
        'total_bytes': file_meta['total_bytes'],
        'pragmas': {
          'page_size': page_size,
          'page_count': page_count,
          'freelist_count': freelist_count,
          'freelist_bytes': freelist_bytes,
          'used_bytes': used_bytes,
          'freelist_pct': freelist_pct,
          'auto_vacuum': auto_vacuum,
          'auto_vacuum_name': AUTO_VACUUM_NAMES.get(auto_vacuum, str(auto_vacuum)),
          'journal_mode': journal_mode,
          'user_version': user_version,
          'schema_version': schema_version,
        },
        'dbstat_available': dbstat_ok,
        'tables': top_tables,
        'objects': top_objects,
        'column_payloads': col_payloads,
        'breakdowns': breakdowns,
      }
  finally:
    if temp_dir is not None:
      shutil.rmtree(temp_dir, ignore_errors=True)


def _fmt_bytes(n: Optional[int]) -> str:
  if n is None:
    return '-'
  val = float(n)
  for unit in ('B', 'KB', 'MB', 'GB'):
    if abs(val) < 1024.0 or unit == 'GB':
      return f'{int(val)} B' if unit == 'B' else f'{val:.2f} {unit}'
    val /= 1024.0
  return f'{val:.2f} GB'


def format_report(report: Dict[str, Any]) -> str:
  p = report['pragmas']
  mode_bits = ['read-only']
  if report.get('temp_copy'):
    mode_bits.append('disposable copy')
  if report['immutable']:
    mode_bits.append('immutable')
  lines = [
    f"SQLite Storage Report ({' + '.join(mode_bits)})",
    f"  Path:           {report['path']}",
    f"  SQLite:         {report['sqlite_version']} | schema_version={p['schema_version']} (user_version={p['user_version']})",
    f"  File size:      {_fmt_bytes(report['file_bytes'])} (WAL: {_fmt_bytes(report['wal_bytes'])}, SHM: {_fmt_bytes(report['shm_bytes'])}, Total: {_fmt_bytes(report['total_bytes'])})",
    f"  Pages:          {p['page_count']:,} x {p['page_size']} B | Used: {_fmt_bytes(p['used_bytes'])} | Freelist: {p['freelist_count']:,} pages ({_fmt_bytes(p['freelist_bytes'])}, {p['freelist_pct']:.2f}%)",
    f"  Settings:       auto_vacuum={p['auto_vacuum']} ({p['auto_vacuum_name']}) | journal_mode={p['journal_mode']}",
  ]

  if report['dbstat_available'] and report['tables']:
    lines.append('')
    lines.append('Top Tables (table + indexes via dbstat):')
    lines.append(f"  {'Table':32s} {'Rows':>10s} {'Table':>11s} {'Indexes':>11s} {'Total':>11s} {'Unused':>10s} {'%DB':>6s}")
    for t in report['tables']:
      rows_str = '-' if t['rows'] is None else f"{t['rows']:,}"
      lines.append(
        f"  {t['table'][:32]:32s} {rows_str:>10s} {_fmt_bytes(t['table_bytes']):>11s} "
        f"{_fmt_bytes(t['index_bytes']):>11s} {_fmt_bytes(t['total_bytes']):>11s} "
        f"{_fmt_bytes(t['unused_bytes']):>10s} {t['pct_of_db']:5.1f}%"
      )
  elif not report['dbstat_available']:
    lines.append('')
    lines.append('Note: SQLite dbstat virtual table is unavailable in this Python build; showing PRAGMA and column payload sums only.')

  if report['column_payloads']:
    lines.append('')
    lines.append('Targeted Column UTF-8 Payload Sums:')
    lines.append(f"  {'Table':26s} {'Rows':>10s} {'Payload Sum':>12s} {'dbstat Tot':>12s}  Columns")
    for item in report['column_payloads']:
      col_parts = [f"{c}={_fmt_bytes(st['bytes'])} (max {_fmt_bytes(st['max_bytes'])})" for c, st in item['columns'].items()]
      col_desc = ', '.join(col_parts) if col_parts else '(row-count / dbstat only)'
      lines.append(
        f"  {item['table'][:26]:26s} {item['rows']:10,d} {_fmt_bytes(item['columns_bytes']):>12s} "
        f"{_fmt_bytes(item['dbstat_bytes']):>12s}  {col_desc}"
      )

  bd = report.get('breakdowns') or {}
  highlights: List[str] = []
  wbe = bd.get('widget_bot_events_patch')
  if wbe and wbe.get('patch_rows'):
    highlights.append(
      f"widget_bot_events(patch): {wbe['patch_rows']:,} rows ({_fmt_bytes(wbe['patch_bytes'])}) | "
      f"NULL idem w/ response: {wbe['null_idem_with_response_rows']:,} ({_fmt_bytes(wbe['null_idem_with_response_bytes'])}) | "
      f"non-NULL idem w/ response: {wbe['non_null_idem_with_response_rows']:,} ({_fmt_bytes(wbe['non_null_idem_with_response_bytes'])})"
    )
  wsa = bd.get('widget_state_audit_by_actor')
  if wsa:
    parts = [f"{k}: {v['rows']:,} rows ({_fmt_bytes(v['total_bytes'])})" for k, v in wsa.items()]
    highlights.append('widget_state_audit by actor_kind: ' + '; '.join(parts))
  ev_top = bd.get('events_by_type_top')
  if ev_top:
    parts = [f"{e['type']}={_fmt_bytes(e['payload_bytes'])} ({e['rows']:,})" for e in ev_top[:5]]
    highlights.append('events top types: ' + ', '.join(parts))
  if highlights:
    lines.append('')
    lines.append('Redundancy Highlights:')
    for h in highlights:
      lines.append('  - ' + h)

  return '\n'.join(lines) + '\n'


def main(argv: Optional[Sequence[str]] = None) -> int:
  parser = argparse.ArgumentParser(
    description='Read-only SQLite size and redundancy report for an offline Lyra DB snapshot copy.',
  )
  parser.add_argument('db_path', help='Path to an offline SQLite snapshot copy (never pass a live DB).')
  parser.add_argument('--top', type=int, default=25, help='Number of top tables/objects to include (default: 25).')
  parser.add_argument('--json', action='store_true', dest='as_json', help='Emit machine-readable JSON.')
  parser.add_argument(
    '--allow-wal',
    action='store_true',
    help='Permit inspecting an offline copy that still has -wal/-shm sidecars (still strictly read-only).',
  )
  args = parser.parse_args(argv)
  try:
    report = build_report(Path(args.db_path), top=args.top, allow_wal=args.allow_wal)
  except ReportError as exc:
    sys.stderr.write(f'error: {exc}\n')
    return 2
  if args.as_json:
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + '\n')
  else:
    sys.stdout.write(format_report(report))
  return 0


if __name__ == '__main__':
  raise SystemExit(main())
