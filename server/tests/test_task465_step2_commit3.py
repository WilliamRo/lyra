"""Commit 3 tests for Task #465 Step 2: 30+90 backup/restore matrices, 40-night simulation, Rules 4a-4d, release check & room."""

from contextlib import closing
import hashlib
import itertools
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from deploy import release_target
from lyra_server import backup, config, db, external_store
from lyra_server.core import Lyra
from lyra_server.events import ApiError

from schema_fixtures import as_v67, as_v68, as_v69, as_v70, as_v71
from test_server import Clock
from webdav_stub import StandInWebDav


def _run_probe(backup_path, expected_schema, avatar_dir):
  """Run deploy/release_target.py's exact DB_PROBE check against a backup snapshot."""
  proc = subprocess.run(
    [sys.executable, '-c', release_target.DB_PROBE, 'check', str(backup_path), str(expected_schema), str(avatar_dir)],
    capture_output=True, text=True,
  )
  if proc.returncode != 0:
    return False, {}, proc.stderr or proc.stdout
  parsed = json.loads(proc.stdout)
  return bool(parsed.get('ok')), parsed.get('result') or {}, parsed.get('reason') or ''


def _seed_base_db(data_dir):
  data_dir = Path(data_dir)
  data_dir.mkdir(parents=True, exist_ok=True)
  (data_dir / 'attachments').mkdir(mode=0o700, exist_ok=True)
  (data_dir / 'avatars').mkdir(mode=0o700, exist_ok=True)
  d = db.Database(data_dir / 'lyra.db')
  with d.tx() as c:
    uid = c.execute(
      "INSERT INTO principals(kind, handle, display_name, status, created_at) VALUES ('owner', 'owner', 'Owner', 'active', 1.0)"
    ).lastrowid
    c.execute(
      "INSERT INTO external_store(id, scheme, host, port, path, username, password_sealed, network, address, "
      "cert_sha256, folder_id, writer, move_over_bytes, cache_bytes, mode, problem, created_at, updated_at) "
      "VALUES (1, 'https', 'nas.example', 443, '/lyra/', 'u', X'cafe', 'private', '', '', ?, ?, 1024, 1024, 'on', '', 1.0, 1.0)",
      ('a' * 64, 'b' * 32),
    )
  return d, uid


class BackupMatrixAndRestoreTests(unittest.TestCase):
  def test_all_30_single_attachment_combinations_backup_probe_restore(self):
    """Spec section 7: all 30 combinations of (remote_state x live_disk x older_backup_copy)."""
    data = b'matrix-single-attachment-payload-' * 200
    sha = hashlib.sha256(data).hexdigest()
    damaged_data = b'CORRUPTED' + data[9:]
    blk_hash = hashlib.sha256(data).digest()

    combos = list(itertools.product(
      (None, 'copying', 'checked', 'moved', 'lost'),
      ('good', 'missing', 'damaged'),
      (False, True),
    ))
    self.assertEqual(len(combos), 30)

    for rstate, disk_state, has_bk in combos:
      with self.subTest(rstate=rstate, disk=disk_state, older_bk=has_bk), tempfile.TemporaryDirectory() as td:
        src_dir = Path(td) / 'src'
        dst_dir = Path(td) / 'dst'
        d, uid = _seed_base_db(src_dir)
        rel = f'{sha[:2]}/aa01.bin'
        att_path = src_dir / 'attachments' / rel
        att_path.parent.mkdir(parents=True, exist_ok=True)
        if disk_state == 'good':
          att_path.write_bytes(data)
        elif disk_state == 'damaged':
          att_path.write_bytes(damaged_data)
        if has_bk:
          bk_blob = src_dir / 'backups' / 'files' / sha[:2] / sha
          bk_blob.parent.mkdir(parents=True, exist_ok=True)
          bk_blob.write_bytes(data)
        with d.tx() as c:
          c.execute(
            'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?, 1.0)',
            (uid, sha, 'video/mp4', 'v.mp4', len(data), rel),
          )
          if rstate is not None:
            c.execute(
              'INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state, checked_at, moved_at) '
              'VALUES (?, ?, 65536, 1, ?, ?, 1.0, 2.0)',
              (sha, len(data), blk_hash, rstate),
            )
        d.close()

        res = backup.backup(src_dir / 'lyra.db')
        snap = Path(res['backup'])

        # 1) Release check DB_PROBE must PASS on ALL 30 combinations!
        ok, summary, reason = _run_probe(snap, 78, src_dir / 'avatars')
        self.assertTrue(ok, (rstate, disk_state, has_bk, summary, reason))

        # Verify expected bucket!
        if disk_state == 'good':
          self.assertEqual((res['files'], res['external_files'], len(res['missing_files'])), (1, 0, 0))
        elif rstate in ('checked', 'moved', 'lost'):
          self.assertEqual((res['files'], res['external_files'], len(res['missing_files'])), (0, 1, 0))
          self.assertEqual(summary['external_files'], 1)
        elif has_bk:
          self.assertEqual((res['files'], res['external_files'], len(res['missing_files'])), (1, 0, 0))
        else:
          self.assertEqual((res['files'], res['external_files'], len(res['missing_files'])), (0, 0, 1))

        # 2) Snapshot itself has mode='restored' (Claude Smaller Point 5)!
        with closing(sqlite3.connect(str(snap))) as sc:
          self.assertEqual(sc.execute('SELECT mode FROM external_store WHERE id=1').fetchone()[0], 'restored')

        # 3) Restore into a brand new directory with NO external storage!
        r_res = backup.restore(snap, dst_dir / 'lyra.db')
        restored_file = dst_dir / 'attachments' / rel
        if disk_state == 'good' or (rstate in (None, 'copying') and has_bk):
          self.assertEqual(restored_file.read_bytes(), data)
          self.assertNotIn('missing_files', r_res)
        elif rstate in ('checked', 'moved', 'lost'):
          self.assertFalse(restored_file.exists())
          self.assertNotIn('missing_files', r_res)
        else:
          self.assertEqual(len(r_res.get('missing_files', [])), 1)

        with closing(sqlite3.connect(str(dst_dir / 'lyra.db'))) as rc_db:
          self.assertEqual(rc_db.execute('SELECT mode FROM external_store WHERE id=1').fetchone()[0], 'restored')
          self.assertIsNone(rc_db.execute("SELECT 1 FROM sqlite_master WHERE name='backup_external_files'").fetchone())

  def test_all_90_two_attachment_combinations_rule_4a(self):
    """Claude Rule 4a: decide per content across 2 attachments sharing one sha256 (5 x 9 x 2 = 90)."""
    data = b'two-att-shared-content-' * 200
    sha = hashlib.sha256(data).hexdigest()
    damaged = b'BAD!' + data[4:]
    blk_hash = hashlib.sha256(data).digest()

    combos = list(itertools.product(
      (None, 'copying', 'checked', 'moved', 'lost'),
      ('good', 'missing', 'damaged'),
      ('good', 'missing', 'damaged'),
      (False, True),
    ))
    self.assertEqual(len(combos), 90)

    with tempfile.TemporaryDirectory() as td:
      base_td = Path(td)
      for idx, (rstate, d1, d2, has_bk) in enumerate(combos):
        case_dir = base_td / f'c{idx}'
        src_dir = case_dir / 'src'
        dst_dir = case_dir / 'dst'
        d, uid = _seed_base_db(src_dir)
        rel1 = f'{sha[:2]}/a1.bin'
        rel2 = f'{sha[:2]}/a2.bin'
        (src_dir / 'attachments' / sha[:2]).mkdir(parents=True, exist_ok=True)
        for rel, st in ((rel1, d1), (rel2, d2)):
          if st == 'good':
            (src_dir / 'attachments' / rel).write_bytes(data)
          elif st == 'damaged':
            (src_dir / 'attachments' / rel).write_bytes(damaged)
        if has_bk:
          bk_blob = src_dir / 'backups' / 'files' / sha[:2] / sha
          bk_blob.parent.mkdir(parents=True, exist_ok=True)
          bk_blob.write_bytes(data)
        with d.tx() as c:
          for rel in (rel1, rel2):
            c.execute(
              'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
              'VALUES (?, ?, ?, ?, ?, ?, 1.0)',
              (uid, sha, 'video/mp4', 'dup.mp4', len(data), rel),
            )
          if rstate is not None:
            c.execute(
              'INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state, checked_at, moved_at) '
              'VALUES (?, ?, 65536, 1, ?, ?, 1.0, 2.0)',
              (sha, len(data), blk_hash, rstate),
            )
        d.close()

        res = backup.backup(src_dir / 'lyra.db')
        snap = Path(res['backup'])
        ok, summary, reason = _run_probe(snap, 78, src_dir / 'avatars')
        self.assertTrue(ok, (rstate, d1, d2, has_bk, summary, reason))
        backup.restore(snap, dst_dir / 'lyra.db')
        # If EITHER attachment had a good live copy, BOTH restored cards MUST have intact local files!
        if d1 == 'good' or d2 == 'good':
          self.assertEqual((dst_dir / 'attachments' / rel1).read_bytes(), data, (rstate, d1, d2, has_bk))
          self.assertEqual((dst_dir / 'attachments' / rel2).read_bytes(), data, (rstate, d1, d2, has_bk))

  def test_40_night_simulation_readback_protection_and_senate_prune_rule_4c(self):
    """Spec section 7 + Claude Rule 4c: backup copy leaves only after snapshots rotate AND read_back_at >= moved_at."""
    with tempfile.TemporaryDirectory() as td:
      src_dir = Path(td) / 'src'
      d, uid = _seed_base_db(src_dir)
      d_early = b'early-readback-' * 500
      d_late = b'late-readback-' * 500
      d_never = b'never-readback-' * 500
      items = []
      for idx, payload in enumerate((d_early, d_late, d_never)):
        sha = hashlib.sha256(payload).hexdigest()
        rel = f'{sha[:2]}/000{idx}.bin'
        p = src_dir / 'attachments' / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(payload)
        with d.tx() as c:
          c.execute(
            'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?, 1.0)',
            (uid, sha, 'video/mp4', f'n{idx}.mp4', len(payload), rel),
          )
        items.append((sha, rel, payload))
      d.close()

      # Night 1: all 3 files are local -> backed up into backups/files/.
      bk_dir = src_dir / 'backups'
      with mock.patch.object(backup, '_weekly_check', return_value={}):
        snap1 = bk_dir / 'lyra-20260101-010000.sqlite'
        backup.backup(src_dir / 'lyra.db', out=snap1)
        # Move all 3 files to external storage after Night 1 (local files unlinked, read_back_at=NULL).
        d = db.Database(src_dir / 'lyra.db')
        with d.tx() as c:
          for sha, rel, payload in items:
            (src_dir / 'attachments' / rel).unlink()
            c.execute(
              "INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state, checked_at, moved_at, read_back_at) "
              "VALUES (?, ?, 65536, 1, ?, 'moved', 10.0, 100.0, NULL)",
              (sha, len(payload), hashlib.sha256(payload).digest()),
            )
        d.close()

        # Simulate nights 2..40 with keep=14 (using distinct nightly snapshot filenames).
        sha_early, sha_late, sha_never = items[0][0], items[1][0], items[2][0]
        for night in range(2, 41):
          if night == 3:
            # Early read-back completes for sha_early!
            d = db.Database(src_dir / 'lyra.db')
            with d.tx() as c:
              c.execute('UPDATE remote_files SET read_back_at=200.0 WHERE sha256=?', (sha_early,))
            d.close()
          if night == 25:
            # Late read-back completes for sha_late!
            d = db.Database(src_dir / 'lyra.db')
            with d.tx() as c:
              c.execute('UPDATE remote_files SET read_back_at=300.0 WHERE sha256=?', (sha_late,))
            d.close()

          # Write nightly snapshot directly with rotation (keep=14) by mocking datetime.now!
          fake_dt = type('FakeDT', (), {'now': staticmethod(lambda n=night: type('D', (), {'strftime': lambda _s, _f: f'202601{n:02d}-010000'})())})
          with mock.patch.object(backup, 'datetime', fake_dt):
            backup.backup(src_dir / 'lyra.db', keep=14)

          present = backup.shared_names(bk_dir)
          if night < 15:
            self.assertIn(sha_early, present, f'night {night}')
            self.assertIn(sha_late, present, f'night {night}')
            self.assertIn(sha_never, present, f'night {night}')
          elif night == 16:
            # Night 1 snapshot rotated away -> early read-back file is GONE, late & never STAY!
            self.assertNotIn(sha_early, present)
            self.assertIn(sha_late, present)
            self.assertIn(sha_never, present)
          elif night == 24:
            self.assertIn(sha_late, present)
            self.assertIn(sha_never, present)
          elif night == 25:
            # Late read-back finished -> sha_late leaves on night 25; sha_never STILL stays!
            self.assertNotIn(sha_late, present)
            self.assertIn(sha_never, present)

        # Claude Rule 4c: Senate prune_backups(keep=1) STILL protects sha_never (no read-back yet)!
        backup.prune_backups(bk_dir, keep=1, db_path=src_dir / 'lyra.db')
        self.assertIn(sha_never, backup.shared_names(bk_dir))
        # Once sha_never completes read-back, prune_backups(keep=1) removes it!
        d = db.Database(src_dir / 'lyra.db')
        with d.tx() as c:
          c.execute('UPDATE remote_files SET read_back_at=400.0 WHERE sha256=?', (sha_never,))
        d.close()
        backup.prune_backups(bk_dir, keep=1, db_path=src_dir / 'lyra.db')
        self.assertNotIn(sha_never, backup.shared_names(bk_dir))

  def test_undo_restore_of_displaced_live_db_rule_4d_and_moving_during_backup(self):
    """Claude Rule 4d (displaced DB with no backup_* lists) + file finishing move between snapshot & pass iii."""
    with tempfile.TemporaryDirectory() as td:
      src_dir = Path(td) / 'src'
      d, uid = _seed_base_db(src_dir)
      data_moved = b'moved-only-' * 300
      sha_m = hashlib.sha256(data_moved).hexdigest()
      rel_m = f'{sha_m[:2]}/aa01.bin'

      data_moving = b'moving-during-backup-' * 300
      sha_mv = hashlib.sha256(data_moving).hexdigest()
      rel_mv = f'{sha_mv[:2]}/aa02.bin'
      (src_dir / 'attachments' / sha_mv[:2]).mkdir(parents=True, exist_ok=True)
      (src_dir / 'attachments' / rel_mv).write_bytes(data_moving)

      with d.tx() as c:
        c.execute(
          'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, 1.0)', (uid, sha_m, 'video/mp4', 'm.mp4', len(data_moved), rel_m),
        )
        c.execute(
          'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, 1.0)', (uid, sha_mv, 'video/mp4', 'mv.mp4', len(data_moving), rel_mv),
        )
        c.execute(
          "INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state, checked_at, moved_at) "
          "VALUES (?, ?, 65536, 1, ?, 'moved', 1.0, 2.0)",
          (sha_m, len(data_moved), hashlib.sha256(data_moved).digest()),
        )
        c.execute(
          "INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state, checked_at) "
          "VALUES (?, ?, 65536, 1, ?, 'checked', 1.0)",
          (sha_mv, len(data_moving), hashlib.sha256(data_moving).digest()),
        )
      d.close()

      # Unlink data_moving right after _snapshot runs (simulating step v finishing during backup!).
      real_snap = backup._snapshot
      def unlink_during_backup(src, dst, db_path, widget_temp):
        real_snap(src, dst, db_path, widget_temp)
        (src_dir / 'attachments' / rel_mv).unlink(missing_ok=True)
      with mock.patch.object(backup, '_snapshot', unlink_during_backup):
        res = backup.backup(src_dir / 'lyra.db')
      snap = Path(res['backup'])
      ok, summary, reason = _run_probe(snap, 78, src_dir / 'avatars')
      self.assertTrue(ok, (summary, reason))
      self.assertEqual(res['external_files'], 2)
      self.assertEqual(res['missing_files'], [])

      # Now restore snap with --force over src_dir -> creates lyra.replaced-<stamp> (which has NO backup_* tables!).
      backup.restore(snap, src_dir / 'lyra.db', force=True)
      displaced = list(src_dir.glob('lyra.replaced-*'))
      displaced = [p for p in displaced if not p.name.endswith(('-wal', '-shm'))]
      self.assertEqual(len(displaced), 1)

      # Claude Rule 4d: undo the restore using the displaced DB — succeeds WITHOUT --allow-missing-files
      # and reports ZERO missing files!
      undo = backup.restore(displaced[0], src_dir / 'lyra.db', force=True)
      self.assertNotIn('missing_files', undo)
      undo2 = backup.restore(displaced[0], src_dir / 'lyra.db', force=True, allow_missing=True)
      self.assertNotIn('missing_files', undo2)

  def test_release_check_on_schema_67_to_71_and_tampered_71(self):
    """Spec section 10: release check passes on schema 67..71 backups, and rejects tampered 71."""
    with tempfile.TemporaryDirectory() as td:
      # Schema 67..70 backups (no backup_external_files table) MUST pass!
      for ver, make_fn in ((67, as_v67), (68, as_v68), (69, as_v69), (70, as_v70)):
        d_dir = Path(td) / f'v{ver}'
        d_dir.mkdir(parents=True)
        (d_dir / 'avatars').mkdir()
        db_p = d_dir / 'lyra.db'
        db.Database(db_p).close()
        make_fn(db_p)
        snap = d_dir / 'backups' / f'snap-v{ver}.sqlite'
        backup.backup(db_p, out=snap)
        # Drop backup_external_files to faithfully replicate a snapshot made by schema 67-70 code!
        with closing(sqlite3.connect(str(snap))) as c:
          c.execute('DROP TABLE IF EXISTS backup_external_files')
          c.commit()
        ok, summary, reason = _run_probe(snap, ver, d_dir / 'avatars')
        self.assertTrue(ok, (ver, summary, reason))

      # Schema 71 backup passes, and tampered external row (state='copying') fails!
      d71 = Path(td) / 'v71'
      d, uid = _seed_base_db(d71)
      payload = b'probe-71-' * 100
      sha = hashlib.sha256(payload).hexdigest()
      with d.tx() as c:
        c.execute(
          'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, 1.0)', (uid, sha, 'video/mp4', 'p.mp4', len(payload), f'{sha[:2]}/ab01.bin'),
        )
        c.execute(
          "INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state) "
          "VALUES (?, ?, 65536, 1, ?, 'moved')", (sha, len(payload), hashlib.sha256(payload).digest()),
        )
      d.close()
      as_v71(d71 / 'lyra.db')
      res = backup.backup(d71 / 'lyra.db')
      snap = Path(res['backup'])
      ok, summary, reason = _run_probe(snap, 71, d71 / 'avatars')
      self.assertTrue(ok, (summary, reason))
      self.assertEqual(summary['external_files'], 1)

      # Tamper remote_files state to 'copying' -> DB_PROBE MUST reject!
      with closing(sqlite3.connect(str(snap))) as c:
        c.execute("UPDATE remote_files SET state='copying'")
        c.commit()
      ok_bad, _sum, reason_bad = _run_probe(snap, 71, d71 / 'avatars')
      self.assertFalse(ok_bad)
      self.assertIn('remote_files', reason_bad)

  def test_removed_during_backup_waits_for_backups_lock_rule_4b_and_room_cache_eviction(self):
    """Claude Rule 4b (worker holds backups_lock(wait=0) before deleting) + Spec 5/6 room & cache eviction."""
    with tempfile.TemporaryDirectory() as td:
      data_dir = Path(td) / 'data'
      dav_dir = Path(td) / 'dav'
      dav = StandInWebDav(dav_dir, username='lyra', password='pw1')
      try:
        clock = Clock()
        settings = config.Settings(
          bind='127.0.0.1', port=0, data_dir=str(data_dir),
          external_store_loopback_port=dav.port,
          storage_quota_gb=0.004,   # ~4 MiB quota for deterministic cache-eviction room check
          storage_reserve_gb=0.0,
        )
        app = Lyra(settings, clock=clock)
        app.init_admin('owner', 'owner-password-1', display_name='Owner')
        app._ext_block_bytes = 64 * 1024
        app._ext_part_bytes = 128 * 1024
        fid = 'c' * 64
        wid = 'd' * 32
        (dav_dir / 'lyra').mkdir(parents=True, exist_ok=True)
        (dav_dir / 'lyra' / external_store.MARKER_NAME).write_bytes(
          external_store.build_marker(fid, wid, part_bytes=128 * 1024)
        )
        row_data = {
          'scheme': 'http', 'host': '127.0.0.1', 'port': dav.port, 'path': '/lyra/',
          'username': 'lyra', 'network': 'loopback', 'address': '127.0.0.1', 'cert_sha256': '',
        }
        sealed = app._seal_store_password(row_data, 'pw1')
        payload = b'r' * (128 * 1024)
        sha = hashlib.sha256(payload).hexdigest()
        obj = external_store.object_name(fid, sha)
        (dav_dir / 'lyra' / obj).mkdir(parents=True, exist_ok=True)
        (dav_dir / 'lyra' / obj / '0000').write_bytes(payload)
        with app.db.tx() as c:
          c.execute(
            "INSERT INTO external_store(id, scheme, host, port, path, username, password_sealed, network, address, "
            "cert_sha256, folder_id, writer, move_over_bytes, cache_bytes, mode, problem, created_at, updated_at) "
            "VALUES (1, 'http', '127.0.0.1', ?, '/lyra/', 'lyra', ?, 'loopback', '127.0.0.1', '', ?, ?, 1024, 2000000, 'on', '', 1.0, 1.0)",
            (dav.port, sealed, fid, wid),
          )
          c.execute('INSERT INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES (?, ?, 1.0, 0)',
                    (obj, len(payload)))

        # Rule 4b: while backup holds backups_lock, worker MUST skip deleting on WebDAV!
        with backup.backups_lock(data_dir / 'backups'):
          self.assertFalse(app._worker_delete_one(app._store_row()))
          self.assertTrue((dav_dir / 'lyra' / obj / '0000').is_file())
        # Once lock is released (and no snapshot names obj), worker deletes it cleanly!
        self.assertTrue(app._worker_delete_one(app._store_row()))
        self.assertFalse((dav_dir / 'lyra' / obj).exists())

        # Spec 5 & 6: storage_view counts cache_bytes, omits 'external' when include_external=False,
        # and _require_room excludes moved files from not_backed_up AND evicts oldest cache blocks first!
        cdir = data_dir / 'cache' / 'external' / ('e' * 64)
        cdir.mkdir(parents=True, exist_ok=True)
        for i in range(10):
          p = cdir / str(i)
          p.write_bytes(b'z' * (256 * 1024))  # 2.5 MiB cache inside ~4 MiB quota
          os.utime(p, (1000 + i, 1000 + i))

        sv_pub = app.storage_view(include_external=False)
        sv_own = app.storage_view(include_external=True)
        self.assertNotIn('external', sv_pub)
        self.assertIn('external', sv_own)
        self.assertEqual(sv_own['cache_bytes'], 10 * 256 * 1024)
        self.assertGreaterEqual(sv_own['total_bytes'], sv_own['cache_bytes'])

        # Add a huge 'moved' attachment row (500 MiB) — MUST NOT block _require_room because moved files need no backup copy!
        with app.db.tx() as c:
          uid = c.execute("SELECT id FROM principals WHERE kind='owner'").fetchone()[0]
          big_sha = 'f' * 64
          c.execute(
            'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?, 1.0)', (uid, big_sha, 'video/mp4', 'huge.mp4', 500 * 1024 * 1024, 'ff/cafe01.bin'),
          )
          c.execute(
            "INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state) "
            "VALUES (?, ?, 65536, 1, ?, 'moved')", (big_sha, 500 * 1024 * 1024, b'\x00' * 32),
          )

        # Requesting 1 MiB upload (needs 2 MiB room inside ~4 MiB quota with 2.5 MiB cache) MUST SUCCEED
        # by evicting oldest cache blocks (0, 1, ...) first!
        app._require_room(1024 * 1024)
        self.assertLess(app.external_cache_bytes(), 10 * 256 * 1024)
        self.assertFalse((cdir / '0').exists())  # oldest evicted first
        self.assertTrue((cdir / '9').exists())   # newest kept

        # Requesting 2.5 MiB upload (needs 5 MiB > ~4 MiB quota even after full cache eviction) -> 507!
        with self.assertRaises(ApiError) as ctx:
          app._require_room(2500 * 1024)
        self.assertEqual(ctx.exception.status, 507)
        app.db.close()
      finally:
        dav.close()


if __name__ == '__main__':
  unittest.main()
