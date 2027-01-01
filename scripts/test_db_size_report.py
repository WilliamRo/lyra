#!/usr/bin/env python3
"""Unit tests for scripts/db_size_report.py (Task #570 A0)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT / 'scripts'), str(REPO_ROOT / 'server')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

import db_size_report  # noqa: E402
from lyra_server import backup as lyra_backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.widgets import bundle_path  # noqa: E402


class DbSizeReportTests(unittest.TestCase):

  def setUp(self):
    self.dir = Path(tempfile.mkdtemp(prefix='db_size_report_'))
    self.addCleanup(shutil.rmtree, self.dir, True)

  def _make_lyra_snapshot(self, name='snapshot.sqlite'):
    live_path = self.dir / 'live' / 'lyra.sqlite'
    db = Database(live_path)
    try:
      with db.tx() as c:
        c.execute(
          "INSERT INTO principals(id, kind, handle, display_name, status, created_at) "
          "VALUES (1, 'owner', 'owner', 'Owner', 'admitted', 1000.0)"
        )
        c.execute(
          "INSERT INTO principals(id, kind, handle, display_name, status, created_at) "
          "VALUES (2, 'agent', 'bot', 'Bot', 'admitted', 1000.0)"
        )
        c.execute(
          "INSERT INTO conversations(id, kind, dm_pair_key, created_at) VALUES (1, 'owner_agent', '1:2', 1000.0)"
        )
        # Multi-byte UTF-8 body ('中' is 3 UTF-8 bytes) to verify byte-accurate LENGTH(CAST(... AS BLOB)).
        c.execute(
          "INSERT INTO messages(id, conversation_id, sender_id, recipient_id, body, mode, priority, state, created_at) "
          "VALUES (10, 1, 1, 2, ?, 'queue', 0, 'delivered', 1001.0)",
          ('中文' * 100,),
        )
        raw_html = b'<!doctype html><div>ok</div>'
        sha = hashlib.sha256(raw_html).hexdigest()
        gz_html = gzip.compress(raw_html)
        rel_bundle = bundle_path(sha)
        bundle_file = live_path.parent / 'attachments' / rel_bundle
        bundle_file.parent.mkdir(parents=True, exist_ok=True)
        bundle_file.write_bytes(gz_html)
        c.execute(
          "INSERT INTO widget_bundles(sha256, storage_path, raw_bytes, gz_bytes, format_version, created_at) "
          "VALUES (?, ?, ?, ?, 1, 1001.0)",
          (sha, rel_bundle, len(raw_html), len(gz_html)),
        )
        c.execute(
          "INSERT INTO widget_states(message_id, bundle_sha256, mode, title, summary, controller_principal_id, "
          "rev, public_json, ended, updated_at) VALUES (10, ?, 'live', 'W', 'S', 2, 1, ?, 0, 1001.0)",
          (sha, json.dumps({'state': 'ok'})),
        )
        c.execute(
          "INSERT INTO widget_bot_events(widget_message_id, bot_token_id, bot_label, event_kind, idempotency_key, detail_json, created_at) "
          "VALUES (10, 1, 'B', 'patch', NULL, ?, 1002.0)",
          (json.dumps({'rev': 1, 'request_hash': 'h1', 'response': {'public': 'x' * 2000}}),),
        )
        c.execute(
          "INSERT INTO widget_bot_events(widget_message_id, bot_token_id, bot_label, event_kind, idempotency_key, detail_json, created_at) "
          "VALUES (10, 1, 'B', 'patch', NULL, ?, 1003.0)",
          (json.dumps({'rev': 2}),),
        )
        c.execute(
          "INSERT INTO widget_bot_events(widget_message_id, bot_token_id, bot_label, event_kind, idempotency_key, detail_json, created_at) "
          "VALUES (10, 1, 'B', 'patch', 'idem-1', ?, 1004.0)",
          (json.dumps({'rev': 3, 'request_hash': 'h3', 'response': {'public': 'y' * 1500}}),),
        )
        c.execute(
          "INSERT INTO widget_state_audit(message_id, rev, event_kind, actor_principal_id, fields_json, before_json, after_json, created_at, actor_kind) "
          "VALUES (10, 1, 'state_edit', 2, '[\"public\"]', ?, ?, 1002.0, 'bot')",
          ('{"b":"' + '1' * 500 + '"}', '{"a":"' + '2' * 600 + '"}'),
        )
        c.execute(
          "INSERT INTO events(ts, type, payload) VALUES (1005.0, 'message_progress', ?)",
          (json.dumps({'summary': 'working', 'bullets': ['a' * 400]}),),
        )
        c.execute(
          "INSERT INTO delivery_progress(message_id, recipient_id, phase, summary, bullets, updated_at) "
          "VALUES (10, 2, 'done', 'finished', '[\"step\"]', 1006.0)"
        )
      snap_path = self.dir / name
      lyra_backup.backup(live_path, out=snap_path)
    finally:
      db.close()
    return snap_path

  def test_full_lyra_snapshot_report_and_utf8_byte_sums(self):
    snap = self._make_lyra_snapshot()
    report = db_size_report.build_report(snap, top=15)
    self.assertTrue(report['read_only'])
    self.assertTrue(report['immutable'])
    self.assertEqual(report['wal_bytes'], 0)
    self.assertEqual(report['shm_bytes'], 0)
    self.assertEqual(report['pragmas']['schema_version'], SCHEMA_VERSION)
    self.assertEqual(report['pragmas']['auto_vacuum'], 2)
    self.assertEqual(report['pragmas']['auto_vacuum_name'], 'INCREMENTAL')
    self.assertGreater(report['pragmas']['page_count'], 0)
    if report['dbstat_available']:
      self.assertGreater(len(report['tables']), 0)
      self.assertLessEqual(len(report['tables']), 15)
    else:
      self.assertEqual(report['tables'], [])
      self.assertEqual(report['objects'], [])

    by_tbl = {item['table']: item for item in report['column_payloads']}
    # '中文' * 100 = 200 CJK chars = 600 UTF-8 bytes (not 200 chars).
    self.assertEqual(by_tbl['messages']['columns']['body']['bytes'], len(('中文' * 100).encode('utf-8')))
    self.assertEqual(by_tbl['messages']['columns']['body']['bytes'], 600)

    wbe = report['breakdowns']['widget_bot_events_patch']
    self.assertEqual(wbe['patch_rows'], 3)
    self.assertEqual(wbe['null_idem_rows'], 2)
    self.assertEqual(wbe['null_idem_with_response_rows'], 1)
    self.assertGreater(wbe['null_idem_with_response_bytes'], 2000)
    self.assertEqual(wbe['non_null_idem_rows'], 1)
    self.assertEqual(wbe['non_null_idem_with_response_rows'], 1)
    self.assertGreater(wbe['non_null_idem_with_response_bytes'], 1500)

    wsa = report['breakdowns']['widget_state_audit_by_actor']
    self.assertIn('bot', wsa)
    self.assertEqual(wsa['bot']['rows'], 1)
    self.assertGreater(wsa['bot']['total_bytes'], 1100)

    ev_top = report['breakdowns']['events_by_type_top']
    self.assertEqual(ev_top[0]['type'], 'message_progress')
    self.assertGreater(ev_top[0]['payload_bytes'], 400)

    prog = report['breakdowns']['progress_done_nonnull']
    self.assertEqual(prog['delivery_progress']['rows'], 1)
    self.assertGreater(prog['delivery_progress']['payload_bytes'], 0)

    text = db_size_report.format_report(report)
    self.assertIn('SQLite Storage Report', text)
    self.assertIn('widget_bot_events', text)
    self.assertIn('Redundancy Highlights:', text)

  def test_strict_readonly_zero_disk_mutation_in_readonly_dir(self):
    ro_dir = self.dir / 'ro_zone'
    ro_dir.mkdir()
    snap = self._make_lyra_snapshot(name='ro_zone/copy #1.sqlite')
    os.chmod(snap, 0o444)
    os.chmod(ro_dir, 0o555)
    self.addCleanup(lambda: (os.chmod(ro_dir, 0o700), os.chmod(snap, 0o600)))

    before_stat = os.lstat(snap)
    before_entries = sorted(os.listdir(ro_dir))

    proc = subprocess.run(
      [sys.executable, str(REPO_ROOT / 'scripts' / 'db_size_report.py'), str(snap), '--json'],
      capture_output=True, text=True, timeout=30,
    )
    self.assertEqual(proc.returncode, 0, proc.stderr)
    parsed = json.loads(proc.stdout)
    self.assertTrue(parsed['read_only'])
    self.assertTrue(parsed['immutable'])

    after_stat = os.lstat(snap)
    after_entries = sorted(os.listdir(ro_dir))
    self.assertEqual((before_stat.st_ino, before_stat.st_size, before_stat.st_mtime_ns),
                     (after_stat.st_ino, after_stat.st_size, after_stat.st_mtime_ns))
    self.assertEqual(before_entries, after_entries)

  def test_refuses_symlinks_non_sqlite_and_active_wal_without_flag(self):
    snap = self._make_lyra_snapshot()
    # 1. Symlink to valid DB
    link = self.dir / 'link.sqlite'
    link.symlink_to(snap)
    with self.assertRaisesRegex(db_size_report.ReportError, 'symlink'):
      db_size_report.build_report(link)

    # 2. Broken symlink
    broken = self.dir / 'broken.sqlite'
    broken.symlink_to(self.dir / 'does_not_exist.sqlite')
    with self.assertRaisesRegex(db_size_report.ReportError, 'symlink'):
      db_size_report.build_report(broken)

    # 3. Directory & non-SQLite file
    with self.assertRaisesRegex(db_size_report.ReportError, 'not a regular file'):
      db_size_report.build_report(self.dir)
    bogus = self.dir / 'not_db.sqlite'
    bogus.write_bytes(b'not a sqlite database file at all')
    with self.assertRaisesRegex(db_size_report.ReportError, 'not a valid SQLite 3'):
      db_size_report.build_report(bogus)

    # 4. Active WAL sidecars refused by default; --allow-wal inspects a disposable private copy
    #    with zero mutation of source directory or existing -wal/-shm bytes (both with and without -shm).
    wal_live = self.dir / 'wal_live.sqlite'
    c = sqlite3.connect(str(wal_live), isolation_level=None)
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT)')
    c.execute("INSERT INTO messages(body) VALUES ('hello_from_wal')")
    self.assertTrue((self.dir / 'wal_live.sqlite-wal').exists())
    self.assertTrue((self.dir / 'wal_live.sqlite-shm').exists())

    def dir_hashes(folder):
      return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}

    # 4a. Offline copy with db + -wal ONLY (no -shm) inside a read-only 0555 directory
    no_shm_dir = self.dir / 'wal_no_shm'
    no_shm_dir.mkdir()
    shutil.copy2(wal_live, no_shm_dir / 'copy.sqlite')
    shutil.copy2(self.dir / 'wal_live.sqlite-wal', no_shm_dir / 'copy.sqlite-wal')

    # 4b. Offline copy with db + -wal + -shm
    with_shm_dir = self.dir / 'wal_with_shm'
    with_shm_dir.mkdir()
    shutil.copy2(wal_live, with_shm_dir / 'copy.sqlite')
    shutil.copy2(self.dir / 'wal_live.sqlite-wal', with_shm_dir / 'copy.sqlite-wal')
    shutil.copy2(self.dir / 'wal_live.sqlite-shm', with_shm_dir / 'copy.sqlite-shm')
    c.close()

    for p in (no_shm_dir / 'copy.sqlite', no_shm_dir / 'copy.sqlite-wal'):
      os.chmod(p, 0o444)
    os.chmod(no_shm_dir, 0o555)
    self.addCleanup(lambda: (
      os.chmod(no_shm_dir, 0o700),
      os.chmod(no_shm_dir / 'copy.sqlite', 0o600),
      os.chmod(no_shm_dir / 'copy.sqlite-wal', 0o600),
    ))

    before_no_shm = dir_hashes(no_shm_dir)
    before_with_shm = dir_hashes(with_shm_dir)

    with self.assertRaisesRegex(db_size_report.ReportError, 'sidecar'):
      db_size_report.build_report(no_shm_dir / 'copy.sqlite')
    with self.assertRaisesRegex(db_size_report.ReportError, 'sidecar'):
      db_size_report.build_report(with_shm_dir / 'copy.sqlite')

    res_a = db_size_report.build_report(no_shm_dir / 'copy.sqlite', allow_wal=True)
    self.assertTrue(res_a['read_only'])
    self.assertTrue(res_a['temp_copy'])
    self.assertFalse(res_a['immutable'])
    self.assertGreater(res_a['wal_bytes'], 0)
    self.assertEqual(res_a['shm_bytes'], 0)
    msg_a = {x['table']: x for x in res_a['column_payloads']}['messages']
    self.assertEqual(msg_a['rows'], 1)
    self.assertEqual(msg_a['columns']['body']['bytes'], len(b'hello_from_wal'))
    # Zero -shm created and exact SHA-256 preserved on source copy.
    self.assertEqual(dir_hashes(no_shm_dir), before_no_shm)

    res_b = db_size_report.build_report(with_shm_dir / 'copy.sqlite', allow_wal=True)
    self.assertTrue(res_b['read_only'])
    self.assertTrue(res_b['temp_copy'])
    self.assertGreater(res_b['wal_bytes'], 0)
    self.assertGreater(res_b['shm_bytes'], 0)
    msg_b = {x['table']: x for x in res_b['column_payloads']}['messages']
    self.assertEqual(msg_b['rows'], 1)
    # Existing -shm bytes and all other source files are bit-for-bit unchanged.
    self.assertEqual(dir_hashes(with_shm_dir), before_with_shm)

    # 5. Symlinked sidecar refused even with --allow-wal
    sym_wal = self.dir / 'sym_wal.sqlite'
    shutil.copy2(snap, sym_wal)
    (self.dir / 'sym_wal.sqlite-wal').symlink_to(bogus)
    with self.assertRaisesRegex(db_size_report.ReportError, 'symlink sidecar'):
      db_size_report.build_report(sym_wal, allow_wal=True)

  def test_cli_errors_minimal_schema_and_dbstat_unavailable_fallback(self):
    empty_db = self.dir / 'minimal.sqlite'
    c = sqlite3.connect(str(empty_db))
    c.execute('CREATE TABLE notes(id INTEGER PRIMARY KEY, txt TEXT)')
    c.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT)')
    c.execute("INSERT INTO messages(body) VALUES ('abc')")
    c.commit()
    c.close()

    proc_json = subprocess.run(
      [sys.executable, str(REPO_ROOT / 'scripts' / 'db_size_report.py'), str(empty_db), '--json'],
      capture_output=True, text=True, timeout=30,
    )
    self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
    parsed = json.loads(proc_json.stdout)

    proc = subprocess.run(
      [sys.executable, str(REPO_ROOT / 'scripts' / 'db_size_report.py'), str(empty_db)],
      capture_output=True, text=True, timeout=30,
    )
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertIn('SQLite Storage Report', proc.stdout)
    self.assertIn('messages', proc.stdout)
    if parsed['dbstat_available']:
      self.assertIn('notes', proc.stdout)
    else:
      self.assertIn('dbstat virtual table is unavailable', proc.stdout)

    # Explicitly exercise fallback path when dbstat is unavailable.
    with mock.patch.object(db_size_report, '_collect_dbstat', return_value=(False, [], [], {})):
      fallback_rep = db_size_report.build_report(empty_db)
    self.assertFalse(fallback_rep['dbstat_available'])
    self.assertEqual(fallback_rep['tables'], [])
    self.assertEqual(fallback_rep['objects'], [])
    self.assertIn('dbstat virtual table is unavailable', db_size_report.format_report(fallback_rep))

    bad_top = subprocess.run(
      [sys.executable, str(REPO_ROOT / 'scripts' / 'db_size_report.py'), str(empty_db), '--top', '0'],
      capture_output=True, text=True, timeout=30,
    )
    self.assertEqual(bad_top.returncode, 2)

  def test_binary_copy_preserves_ctrl_z_and_crlf_and_passes_o_binary(self):
    # 1. Raw binary payload with DOS EOF (0x1A), LF, CRLF, NUL, and high bytes must copy byte-for-byte.
    raw_bytes = b'SQLite format 3\x00' + b'\x00\x1a\n\r\n\x1a\xfe\xff' * 512
    src_bin = self.dir / 'bin_src.dat'
    dst_bin = self.dir / 'bin_dst.dat'
    src_bin.write_bytes(raw_bytes)
    db_size_report._copy_regular_nofollow(src_bin, dst_bin)
    self.assertEqual(dst_bin.read_bytes(), raw_bytes)

    # 2. End-to-end --allow-wal with 0x1A and LF/CRLF inside a committed WAL frame.
    wal_bin_live = self.dir / 'wal_bin_live.sqlite'
    payload = 'before\x1aafter\nline2\r\n\x1aend'
    c = sqlite3.connect(str(wal_bin_live), isolation_level=None)
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT)')
    c.execute('INSERT INTO messages(body) VALUES (?)', (payload,))
    wal_src_dir = self.dir / 'wal_bin_copy'
    wal_src_dir.mkdir()
    shutil.copy2(wal_bin_live, wal_src_dir / 'bin.sqlite')
    shutil.copy2(self.dir / 'wal_bin_live.sqlite-wal', wal_src_dir / 'bin.sqlite-wal')
    c.close()

    self.assertIn(b'\x1a', (wal_src_dir / 'bin.sqlite-wal').read_bytes())
    rep = db_size_report.build_report(wal_src_dir / 'bin.sqlite', allow_wal=True)
    msg_stat = {x['table']: x for x in rep['column_payloads']}['messages']
    self.assertEqual(msg_stat['rows'], 1)
    self.assertEqual(msg_stat['columns']['body']['bytes'], len(payload.encode('utf-8')))

    # 3. Verify os.O_BINARY is passed to every os.open() call when defined on the platform (Windows).
    real_open = os.open
    fake_o_binary = 1 << 30
    mocked_o_binary = fake_o_binary | getattr(os, 'O_BINARY', 0)
    seen_flags = []

    def spy_open(path, flags, *args, **kwargs):
      seen_flags.append(flags)
      return real_open(path, flags & ~fake_o_binary, *args, **kwargs)

    dst_bin2 = self.dir / 'bin_dst2.dat'
    with mock.patch.object(db_size_report.os, 'O_BINARY', mocked_o_binary, create=True), \
         mock.patch.object(db_size_report.os, 'open', side_effect=spy_open):
      db_size_report._verify_sqlite_regular_file(src_bin)
      db_size_report._copy_regular_nofollow(src_bin, dst_bin2)
    self.assertEqual(len(seen_flags), 3)
    self.assertTrue(all(f & fake_o_binary for f in seen_flags), seen_flags)
    self.assertEqual(dst_bin2.read_bytes(), raw_bytes)


if __name__ == '__main__':
  unittest.main()
