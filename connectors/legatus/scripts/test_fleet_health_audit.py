"""Unit tests for connectors/legatus/scripts/fleet_health_audit.py (Task #518)."""

import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_health_audit as fha  # noqa: E402


def _git(repo, *args):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test Bot",
        "GIT_AUTHOR_EMAIL": "bot@example.invalid",
        "GIT_COMMITTER_NAME": "Test Bot",
        "GIT_COMMITTER_EMAIL": "bot@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _init_connector_repo(repo_dir, *, protocol=1):
    repo = Path(repo_dir)
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    leg_dir = repo / "connectors" / "legatus"
    leg_dir.mkdir(parents=True, exist_ok=True)
    (leg_dir / "RELEASE_PROTOCOL").write_text(f"{protocol}\n", encoding="utf-8")
    (leg_dir / "marker.txt").write_text("v1\n", encoding="utf-8")
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v1")
    _git(repo, "tag", "live-20261220-100-1")
    v1_tree = _git(repo, "rev-parse", "HEAD:connectors/legatus").stdout.strip()
    v1_root = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    v1_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()

    (leg_dir / "marker.txt").write_text("v2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v2")
    _git(repo, "tag", "live-20261226-200-1")
    v2_tree = _git(repo, "rev-parse", "HEAD:connectors/legatus").stdout.strip()
    v2_root = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    v2_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()

    manifest = {
        "target_tag": "live-20261226-200-1",
        "root_tree": v2_root,
        "legatus_tree": v2_tree,
        "legatus_epoch": 2,
        "min_protocol": 1,
        "required_capabilities": [],
        "recommended_capabilities": [],
        "known": {
            v1_tree: {"tag": "live-20261220-100-1", "epoch": 1},
            v2_tree: {"tag": "live-20261226-200-1", "epoch": 2},
        },
    }
    manifest_path = repo.parent / "legatus_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {
        "repo": repo,
        "manifest": manifest_path,
        "v1_commit": v1_commit,
        "v2_commit": v2_commit,
        "v1_tree": v1_tree,
        "v2_tree": v2_tree,
    }


def _mkdir_0700(path):
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(p, 0o700)
    return p


def _write_0600(path, text):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    if os.name != "nt":
        os.chmod(p, 0o600)
    return p


def _snapshot_tree(root):
    snap = {}
    for cur, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        files.sort()
        cur_p = Path(cur)
        st = cur_p.lstat()
        snap[str(cur_p)] = ("d", stat.S_IMODE(st.st_mode), None)
        for name in files:
            fp = cur_p / name
            fst = fp.lstat()
            snap[str(fp)] = ("f", stat.S_IMODE(fst.st_mode), fst.st_size)
    return snap


class FleetHealthAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = _mkdir_0700(self.root / "home")
        self.repo_info = _init_connector_repo(self.root / "repo")

    def tearDown(self):
        self.tmp.cleanup()

    def _make_canonical(self, base=None):
        lyra_home = _mkdir_0700(base or (self.home / ".lyra"))
        for sub in ("bin", "repo", "config", "state", "secrets", "logs"):
            _mkdir_0700(lyra_home / sub)
        _mkdir_0700(lyra_home / "state" / "legatus")
        _mkdir_0700(lyra_home / "state" / "lyra-link")
        _write_0600(lyra_home / "config" / "host.json", "{}\n")
        _write_0600(lyra_home / "secrets" / "credentials.json", '{"token":"redacted"}\n')
        _write_0600(lyra_home / "logs" / "legatus.log", "started\n")
        return lyra_home

    def _make_legacy(self):
        _mkdir_0700(self.home / ".config")
        _mkdir_0700(self.home / ".config" / "lyra-legatus")
        _write_0600(self.home / ".config" / "lyra-legatus" / "host.json", "{}\n")
        _mkdir_0700(self.home / ".local")
        _mkdir_0700(self.home / ".local" / "share")
        _mkdir_0700(self.home / ".local" / "share" / "lyra-legatus")
        _mkdir_0700(self.home / ".local" / "share" / "lyra-link")
        _mkdir_0700(self.home / ".local" / "share" / "lyra-link" / "demo")
        _write_0600(self.home / ".local" / "share" / "lyra-link" / "demo" / "credentials.json", '{"token":"secret"}\n')

    def test_canonical_layout_healthy_and_strict_passes(self):
        self._make_canonical()
        rep = fha.audit_local_host(
            host_label="host-a",
            home=self.home,
            env={},
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertEqual(rep["layout"]["classification"], "canonical")
        self.assertEqual(rep["layout"]["migration_hints"], [])
        self.assertEqual(rep["connector"]["drift_status"], "up_to_date")
        self.assertEqual(rep["critical_findings"], [])
        self.assertEqual(rep["warnings"], [])
        self.assertEqual(rep["status"], "healthy")
        self.assertTrue(rep["cloud_sync"]["safe"])
        self.assertTrue(rep["read_only"])

    def test_legacy_and_mixed_layouts_emit_non_destructive_hints(self):
        self._make_legacy()
        rep_legacy = fha.audit_local_host(
            host_label="host-legacy",
            home=self.home,
            env={},
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertEqual(rep_legacy["layout"]["classification"], "legacy")
        self.assertIn("legacy_connector_layout", rep_legacy["warnings"])
        self.assertEqual(rep_legacy["critical_findings"], [])
        self.assertTrue(rep_legacy["layout"]["migration_hints"])
        self.assertTrue(any("copy" in h.lower() for h in rep_legacy["layout"]["migration_hints"]))

        # Adding canonical root alongside legacy yields "mixed".
        self._make_canonical()
        rep_mixed = fha.audit_local_host(
            host_label="host-mixed",
            home=self.home,
            env={},
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertEqual(rep_mixed["layout"]["classification"], "mixed")
        self.assertIn("mixed_connector_layout", rep_mixed["warnings"])
        self.assertTrue(rep_mixed["layout"]["migration_hints"])
        self.assertGreaterEqual(len(rep_mixed["layout"]["legacy_paths"]), 2)

    def test_lyra_home_env_override_and_env_pointed_inside_canonical(self):
        custom_root = self._make_canonical(self.root / "custom-lyra-root")
        env = {
            "LYRA_HOME": str(custom_root),
            "LYRA_LEGATUS_STATE_DIR": str(custom_root / "state" / "legatus"),
            "LYRA_LEGATUS_CONFIG": str(custom_root / "config" / "host.json"),
            "LYRA_LINK_STATE_DIR": str(custom_root / "state" / "lyra-link"),
        }
        rep = fha.audit_local_host(
            host_label="host-custom",
            home=self.home,
            env=env,
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertEqual(rep["layout"]["classification"], "canonical")
        self.assertTrue(rep["layout"]["lyra_home_env_set"])
        self.assertEqual(rep["layout"]["legacy_paths"], [])
        self.assertEqual(rep["status"], "healthy")

    @unittest.skipIf(os.name == "nt", "POSIX file mode checks only apply on POSIX")
    def test_posix_permission_hygiene_world_vs_group_and_dir_modes(self):
        lyra_home = self._make_canonical()
        cred = lyra_home / "secrets" / "credentials.json"
        cfg = lyra_home / "config" / "host.json"
        os.chmod(cred, 0o644)  # world-readable -> critical
        os.chmod(cfg, 0o640)   # group-readable -> warning
        os.chmod(lyra_home / "config", 0o755)  # permissive dir -> warning

        rep = fha.audit_local_host(
            host_label="host-perms",
            home=self.home,
            env={},
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertEqual(rep["status"], "critical")
        self.assertEqual(rep["permissions"]["critical_count"], 1)
        self.assertGreaterEqual(rep["permissions"]["warning_count"], 2)
        self.assertTrue(any("world_accessible_secret" in f for f in rep["critical_findings"]))
        self.assertTrue(any("group_accessible_secret" in w for w in rep["warnings"]))
        self.assertTrue(any("permissive_dir_mode" in w for w in rep["warnings"]))

    def test_windows_skips_posix_mode_check_cleanly(self):
        self._make_canonical()
        rep = fha.audit_local_host(
            host_label="host-win",
            home=self.home,
            env={},
            platform="win32",
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertFalse(rep["permissions"]["checked"])
        self.assertEqual(rep["permissions"]["issues"], [])

    def test_cloud_sync_folder_detection_flags_dropbox_icloud_onedrive_gdrive(self):
        for name in (
            "Dropbox/lyra-home",
            "Library/CloudStorage/GoogleDrive-demo/lyra-home",
            "Library/Mobile Documents/com~apple~CloudDocs/lyra-home",
            "OneDrive - Org/lyra-home",
        ):
            with self.subTest(path=name):
                synced_root = self._make_canonical(self.home / name)
                rep = fha.audit_local_host(
                    host_label="host-sync",
                    home=self.home,
                    env={"LYRA_HOME": str(synced_root)},
                    repo=self.repo_info["repo"],
                    manifest_path=self.repo_info["manifest"],
                )
                self.assertFalse(rep["cloud_sync"]["safe"])
                self.assertEqual(rep["status"], "critical")
                self.assertTrue(any(f.startswith("cloud_synced_path:") for f in rep["critical_findings"]))

        # Marker file (.stfolder) in parent dir also detected, while ~/.dropbox dir is ignored.
        _mkdir_0700(self.home / ".dropbox")
        clean_home = self._make_canonical()
        rep_clean = fha.audit_local_host(
            host_label="host-clean-dropbox-cfg",
            home=self.home,
            env={},
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertTrue(rep_clean["cloud_sync"]["safe"], rep_clean["cloud_sync"])

        syncthing_parent = _mkdir_0700(self.root / "synced-parent")
        _mkdir_0700(syncthing_parent / ".stfolder")
        st_home = self._make_canonical(syncthing_parent / ".lyra")
        rep_st = fha.audit_local_host(
            host_label="host-st",
            home=self.home,
            env={"LYRA_HOME": str(st_home)},
            repo=self.repo_info["repo"],
            manifest_path=self.repo_info["manifest"],
        )
        self.assertFalse(rep_st["cloud_sync"]["safe"])
        self.assertEqual(rep_st["status"], "critical")

    def test_manifest_drift_behind_ahead_dirty_diverged_and_unsupported_protocol(self):
        self._make_canonical()
        repo = self.repo_info["repo"]
        manifest = self.repo_info["manifest"]

        # Behind (detached at v1 tag).
        _git(repo, "checkout", "--detach", self.repo_info["v1_commit"])
        rep_behind = fha.audit_local_host(
            host_label="host-behind", home=self.home, env={}, repo=repo, manifest_path=manifest
        )
        self.assertEqual(rep_behind["connector"]["drift_status"], "behind")
        self.assertTrue(rep_behind["connector"]["detached"])
        self.assertEqual(rep_behind["connector"]["epoch_lag"], 1)
        self.assertEqual(rep_behind["critical_findings"], [])
        self.assertTrue(any("connector_behind_manifest" in w for w in rep_behind["warnings"]))

        # Ahead + dirty connector worktree.
        _git(repo, "checkout", "main")
        (repo / "connectors" / "legatus" / "marker.txt").write_text("v3\n", encoding="utf-8")
        _git(repo, "add", "connectors/legatus/marker.txt")
        _git(repo, "commit", "-m", "v3")
        (repo / "connectors" / "legatus" / "untracked.txt").write_text("temp\n", encoding="utf-8")
        rep_ahead = fha.audit_local_host(
            host_label="host-ahead", home=self.home, env={}, repo=repo, manifest_path=manifest
        )
        self.assertEqual(rep_ahead["connector"]["drift_status"], "ahead")
        self.assertTrue(rep_ahead["connector"]["dirty_connectors"])
        self.assertTrue(any("dirty_connector_worktree" in w for w in rep_ahead["warnings"]))
        (repo / "connectors" / "legatus" / "untracked.txt").unlink()

        # Diverged branch -> critical unsupported_manifest_drift.
        _git(repo, "checkout", "-b", "side", self.repo_info["v1_commit"])
        (repo / "connectors" / "legatus" / "marker.txt").write_text("side-branch\n", encoding="utf-8")
        _git(repo, "add", "connectors/legatus/marker.txt")
        _git(repo, "commit", "-m", "side")
        rep_div = fha.audit_local_host(
            host_label="host-div", home=self.home, env={}, repo=repo, manifest_path=manifest
        )
        self.assertEqual(rep_div["connector"]["drift_status"], "diverged")
        self.assertEqual(rep_div["status"], "critical")
        self.assertTrue(any("unsupported_manifest_drift" in f for f in rep_div["critical_findings"]))

        # Unsupported protocol (local_protocol < min_protocol) -> critical.
        _git(repo, "checkout", "main")
        manifest_v2 = json.loads(manifest.read_text(encoding="utf-8"))
        manifest_v2["min_protocol"] = 3
        manifest_hi = self.root / "manifest_hi.json"
        manifest_hi.write_text(json.dumps(manifest_v2), encoding="utf-8")
        rep_unsup = fha.audit_local_host(
            host_label="host-unsup", home=self.home, env={}, repo=repo, manifest_path=manifest_hi
        )
        self.assertEqual(rep_unsup["connector"]["drift_status"], "unsupported")
        self.assertEqual(rep_unsup["status"], "critical")
        self.assertTrue(any("unsupported_manifest_drift" in f for f in rep_unsup["critical_findings"]))

    def test_disk_usage_and_stale_lock_detection_strictly_read_only(self):
        lyra_home = self._make_canonical()
        now = 1_700_000_000.0
        old_lock = _write_0600(lyra_home / "state" / "legatus" / "host.lock", "999999\n")
        os.utime(old_lock, (now - 48 * 3600, now - 48 * 3600))
        # Persistent 0-byte flock sentinel (like canary.lock / manage.lock) stays idle even when old.
        old_sentinel = _write_0600(lyra_home / "state" / "legatus" / "manage.lock", "")
        os.utime(old_sentinel, (now - 72 * 3600, now - 72 * 3600))
        # Immutable release snapshot dir (0555 under 0700 state dir) should not emit noisy perm warnings.
        rel_snap = lyra_home / "state" / "legatus" / "release" / "live-20261226-200-1"
        rel_snap.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(lyra_home / "state" / "legatus" / "release", 0o700)
            os.chmod(rel_snap, 0o555)
        dead_pid = _write_0600(lyra_home / "state" / "legatus" / "daemon.pid", "424242\n")
        os.utime(dead_pid, (now - 30, now - 30))
        live_pid = _write_0600(lyra_home / "state" / "legatus" / "active.pid", "11111\n")
        os.utime(live_pid, (now - 30, now - 30))
        big_log = _write_0600(lyra_home / "logs" / "daemon.log", "x" * (2 * 1024 * 1024))
        os.utime(big_log, (now - 10, now - 10))

        try:
            before = _snapshot_tree(self.home)
            rep = fha.audit_local_host(
                host_label="host-locks",
                home=self.home,
                env={},
                repo=self.repo_info["repo"],
                manifest_path=self.repo_info["manifest"],
                max_disk_mb=1.0,
                stale_lock_hours=24.0,
                pid_alive_fn=lambda pid: pid == 11111,
                now_ts=now,
            )
            after = _snapshot_tree(self.home)
            # Strictly read-only: zero files created, removed, or modified.
            self.assertEqual(before, after)
            self.assertTrue(old_lock.exists())
            self.assertTrue(dead_pid.exists())

            self.assertTrue(rep["disk"]["over_threshold"])
            self.assertGreaterEqual(rep["disk"]["log_bytes"], 2 * 1024 * 1024)
            self.assertEqual(rep["locks"]["stale_count"], 2)
            self.assertEqual(rep["locks"]["active_count"], 1)
            self.assertEqual(rep["permissions"]["issues"], [])
            self.assertTrue(any("high_disk_usage" in w for w in rep["warnings"]))
            self.assertTrue(any("stale_lock" in w for w in rep["warnings"]))
        finally:
            if os.name != "nt":
                os.chmod(rel_snap, 0o700)

    def test_multi_host_json_aggregation_and_strict_exit_codes(self):
        # Host A: healthy canonical
        self._make_canonical()
        rep_a = fha.audit_local_host(
            host_label="host-a", home=self.home, env={},
            repo=self.repo_info["repo"], manifest_path=self.repo_info["manifest"],
        )

        # Host B: legacy warning only (non-critical -> --strict exits 0)
        home_b = _mkdir_0700(self.root / "home-b")
        _mkdir_0700(home_b / ".local")
        _mkdir_0700(home_b / ".local" / "share")
        _mkdir_0700(home_b / ".local" / "share" / "lyra-legatus")
        rep_b = fha.audit_local_host(
            host_label="host-b", home=home_b, env={},
            repo=self.repo_info["repo"], manifest_path=self.repo_info["manifest"],
        )

        # Host C: cloud-synced critical finding (--strict exits 1)
        home_c = _mkdir_0700(self.root / "home-c")
        synced = self._make_canonical(home_c / "Dropbox" / "lyra")
        rep_c = fha.audit_local_host(
            host_label="host-c", home=home_c, env={"LYRA_HOME": str(synced)},
            repo=self.repo_info["repo"], manifest_path=self.repo_info["manifest"],
        )

        fa = self.root / "host-a.json"
        fb = self.root / "host-b.json"
        fc = self.root / "host-c.json"
        fa.write_text(json.dumps(rep_a), encoding="utf-8")
        fb.write_text(json.dumps(rep_b), encoding="utf-8")
        fc.write_text(json.dumps(rep_c), encoding="utf-8")

        # Warning-only fleet with --strict -> exit 0!
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_warn = fha.main(["--from-json", str(fa), str(fb), "--strict"])
        self.assertEqual(rc_warn, 0, buf.getvalue())
        self.assertIn("FLEET HEALTH: WARNING", buf.getvalue())
        self.assertIn("host-a", buf.getvalue())
        self.assertIn("host-b", buf.getvalue())

        # Fleet including critical host without --strict -> exit 0; with --strict -> exit 1!
        buf_no_strict = io.StringIO()
        with contextlib.redirect_stdout(buf_no_strict):
            rc_open = fha.main(["--from-json", str(fa), str(fb), str(fc), "--json"])
        self.assertEqual(rc_open, 0)
        fleet = json.loads(buf_no_strict.getvalue())
        self.assertEqual(fleet["mode"], "fleet")
        self.assertEqual(fleet["host_count"], 3)
        self.assertEqual(fleet["status"], "critical")
        self.assertEqual(fleet["summary"]["status_counts"], {"healthy": 1, "warning": 1, "critical": 1})
        self.assertEqual(fleet["summary"]["layout_counts"]["canonical"], 2)
        self.assertEqual(fleet["summary"]["layout_counts"]["legacy"], 1)
        self.assertGreaterEqual(fleet["summary"]["total_critical"], 1)

        buf_strict = io.StringIO()
        with contextlib.redirect_stdout(buf_strict):
            rc_strict = fha.main(["--from-json", str(fa), str(fb), str(fc), "--strict"])
        self.assertEqual(rc_strict, 1)
        self.assertIn("[CRIT] host-c: cloud_synced_path:", buf_strict.getvalue())

    def test_cli_from_json_missing_file_returns_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = fha.main(["--from-json", str(self.root / "missing.json")])
        self.assertEqual(rc, 2)
        self.assertIn("snapshot file not found", err.getvalue())

    @unittest.skipIf(os.name == "nt", "POSIX read-only/unreadable file tests apply on POSIX")
    def test_never_reads_secret_contents_and_tolerates_symlinks_and_readonly_dirs(self):
        lyra_home = self._make_canonical()
        # Mode 0000 secret file proves audit only lstats secrets and never opens them.
        secret_file = lyra_home / "secrets" / "api.token"
        secret_file.write_text("SHOULD-NEVER-BE-READ\n", encoding="utf-8")
        os.chmod(secret_file, 0o000)
        link_cred = lyra_home / "secrets" / "linked.key"
        os.symlink(self.root / "nonexistent-target", link_cred)
        os.chmod(lyra_home / "logs", 0o500)
        try:
            rep = fha.audit_local_host(
                host_label="host-ro",
                home=self.home,
                env={},
                repo=self.repo_info["repo"],
                manifest_path=self.repo_info["manifest"],
            )
            self.assertEqual(rep["critical_findings"], [])
            self.assertTrue(any("symlink_in_private_path" in w for w in rep["warnings"]))
            self.assertNotIn("SHOULD-NEVER-BE-READ", json.dumps(rep))
        finally:
            os.chmod(lyra_home / "logs", 0o700)
            os.chmod(secret_file, 0o600)

    def test_cli_local_host_json_and_human_output_roundtrip(self):
        self._make_canonical()
        out_json = io.StringIO()
        clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        with patch.object(Path, "home", return_value=self.home), \
             patch.dict(os.environ, clean_env, clear=True), \
             contextlib.redirect_stdout(out_json):
            rc = fha.main([
                "--host-label", "demo-node",
                "--lyra-home", str(self.home / ".lyra"),
                "--repo", str(self.repo_info["repo"]),
                "--manifest", str(self.repo_info["manifest"]),
                "--json",
                "--strict",
            ])
        self.assertEqual(rc, 0)
        parsed = json.loads(out_json.getvalue())
        self.assertEqual(parsed["host"], "demo-node")
        self.assertEqual(parsed["mode"], "host")
        self.assertEqual(parsed["status"], "healthy")
        text = fha.format_human_report(parsed)
        self.assertIn("HOST HEALTH: HEALTHY", text)
        self.assertIn("demo-node", text)

    # --- snapshots from other hosts are untrusted input ---------------------

    def _audit(self, env=None, home=None, **kwargs):
        kwargs.setdefault("repo", self.repo_info["repo"])
        kwargs.setdefault("manifest_path", self.repo_info["manifest"])
        return fha.audit_local_host(host_label="host-x", home=home or self.home, env=env or {}, **kwargs)

    def _cli(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
             patch.object(sys, "stdin", io.StringIO(stdin or "")):
            try:
                rc = fha.main(list(argv))
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def _snapshot_file(self, data, name="snap.json"):
        path = self.root / name
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode("utf-8"))
        return str(path)

    def test_damaged_snapshots_are_refused_with_exit_2_not_a_traceback(self):
        self._make_canonical()
        good = self._audit()
        self.assertEqual(self._cli("--from-json", self._snapshot_file(good), "--strict")[0], 0)

        def changed(*path_and_value):
            rep = json.loads(json.dumps(good))
            *path, last, value = path_and_value
            node = rep
            for key in path:
                node = node[key]
            if value is KeyError:
                del node[last]
            else:
                node[last] = value
            return rep

        cases = {
            "layout text": changed("layout", "canonical"),
            "connector list": changed("connector", []),
            "disk missing": changed("disk", KeyError),
            "host number": changed("host", 7),
            "host blank": changed("host", " "),
            "findings number": changed("critical_findings", 3),
            "findings text": changed("critical_findings", "abc"),
            "findings of dicts": changed("warnings", [{}]),
            "status list": changed("status", []),
            "status unknown": changed("status", "fine"),
            "hints number": changed("layout", "migration_hints", 5),
            "layout word": changed("layout", "classification", "odd"),
            "drift word": changed("connector", "drift_status", "odd"),
            "commit number": changed("connector", "head_commit", 1),
            "count text": changed("permissions", "critical_count", "2"),
            "count bool": changed("permissions", "warning_count", True),
            "count negative": changed("locks", "stale_count", -1),
            "disk too large": changed("disk", "total_bytes", 10 ** 400),
            "disk float": changed("disk", "total_bytes", 1.5),
            "flagged number": changed("cloud_sync", "flagged", 1),
            "schema 99": changed("schema_version", 99),
            "schema true": changed("schema_version", True),
            "schema missing": changed("schema_version", KeyError),
            "infinity": json.dumps(changed("disk", "file_count", float("inf"))).encode(),
            "cut off": json.dumps(good)[:200].encode(),
            "not text": b"\xff\xfe\x00",
            "deep nesting": b"[" * 100000,
            "nested lists": [[[[[[good]]]]]],
        }
        for name, data in cases.items():
            with self.subTest(name):
                rc, out, err = self._cli("--from-json", self._snapshot_file(data), "--strict")
                self.assertEqual((rc, out), (2, ""), err)
                self.assertTrue(err.startswith("fleet_health_audit: "), err)

    def test_nothing_to_aggregate_is_an_error_not_a_healthy_fleet(self):
        for name, data in (("list", []), ("fleet", {"mode": "fleet", "hosts": []})):
            with self.subTest(name):
                rc, out, err = self._cli("--from-json", self._snapshot_file(data), "--strict")
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("no host snapshots", err)

    def test_a_critical_section_without_its_finding_cannot_pass_strict(self):
        self._make_canonical()
        good = self._audit()
        self.assertEqual(good["status"], "healthy")
        for name, section, key, value in (
            ("permissions", "permissions", "critical_count", 1),
            ("cloud sync", "cloud_sync", "safe", False),
            ("unsupported", "connector", "drift_status", "unsupported"),
            ("diverged", "connector", "drift_status", "diverged"),
            ("status", None, "status", "critical"),
        ):
            rep = json.loads(json.dumps(good))
            (rep[section] if section else rep)[key] = value
            with self.subTest(name):
                self.assertEqual(self._cli("--from-json", self._snapshot_file(rep), "--strict")[0], 2)

    def test_snapshots_written_by_windows_shells_are_read(self):
        self._make_canonical()
        text = json.dumps(self._audit())
        for name in ("utf-8", "utf-8-sig", "utf-16"):
            with self.subTest(name):
                rc, out, err = self._cli("--from-json", self._snapshot_file(text.encode(name)))
                self.assertEqual(rc, 0, err)
                self.assertIn("host-x", out)
        rc, out, err = self._cli("--from-json", "-", stdin=text)
        self.assertEqual(rc, 0, err)

    def test_a_snapshot_cannot_steer_the_terminal_or_fake_lines(self):
        self._make_canonical()
        rep = self._audit()
        rep["host"] = "web\x1b[2K\r\nFLEET HEALTH: HEALTHY"
        rep["warnings"] = ["a\n  [CRIT] made up", "bidi \u202e", "half \ud83d", "\x9b31m"]
        rep["status"] = "warning"
        rep["layout"]["migration_hints"] = ["\x1b]52;c;eA==\x07"]
        rc, out, err = self._cli("--from-json", self._snapshot_file(rep))
        self.assertEqual(rc, 0, err)
        self.assertEqual([ch for ch in out if ch != "\n" and not ch.isprintable()], [])
        self.assertEqual([ln for ln in out.splitlines() if ln.startswith(("  [CRIT]", "FLEET HEALTH: HEALTHY"))], [])
        self.assertIn("web\\x1b[2K\\r\\n", out)

    def test_report_prints_on_a_console_with_few_characters(self):
        self._make_canonical()
        rep = self._audit()
        rep["host"] = "host \u4e3b\u673a"
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252", write_through=True)
        with contextlib.redirect_stdout(console):
            self.assertEqual(fha.main(["--from-json", self._snapshot_file(rep)]), 0)
        self.assertIn(b"host \\u4e3b\\u673a", raw.getvalue())

    def test_two_snapshots_with_one_label_are_reported(self):
        self._make_canonical()
        rep = self._audit()
        fleet = fha.aggregate_host_reports([rep, rep])
        self.assertEqual(fleet["status"], "warning")
        self.assertEqual(fleet["warnings"], ["host-x: duplicate_host_label:2 snapshots"])

    # --- links --------------------------------------------------------------

    @unittest.skipIf(os.name == "nt", "symlink and POSIX mode tests")
    def test_links_do_not_hide_open_or_synced_secrets(self):
        def linked_file(link, target_dir, mode):
            target = _write_0600(_mkdir_0700(target_dir) / "credentials.json", "{}")
            os.chmod(target, mode)
            link.symlink_to(target)

        def linked_dir(link, target_dir, dir_mode, file_mode):
            target = _mkdir_0700(target_dir)
            os.chmod(_write_0600(target / "credentials.json", "{}"), file_mode)
            os.chmod(target, dir_mode)
            if link.is_dir():
                for item in link.iterdir():
                    item.unlink()
                link.rmdir()
            link.symlink_to(target)

        cases = {
            "file, open target": (
                lambda root, other: linked_file(root / "secrets" / "a.json", other, 0o644),
                "world_accessible_secret:~/.lyra/secrets/a.json(0644)"),
            "file, synced target": (
                lambda root, other: linked_file(root / "secrets" / "a.json", other / "Dropbox", 0o600),
                "cloud_synced_path:~/.lyra/secrets/a.json:"),
            "secrets folder": (
                lambda root, other: linked_dir(root / "secrets", other, 0o700, 0o644),
                "world_accessible_secret:~/.lyra/secrets/credentials.json(0644)"),
            "secrets folder mode": (
                lambda root, other: linked_dir(root / "secrets", other, 0o755, 0o600),
                "world_accessible_secrets_dir:~/.lyra/secrets(0755)"),
            "folder in secrets": (
                lambda root, other: linked_dir(root / "secrets" / "git", other, 0o700, 0o604),
                "world_accessible_secret:~/.lyra/secrets/git/credentials.json(0604)"),
            "state component, open": (
                lambda root, other: linked_dir(root / "state" / "lyra-link", other, 0o700, 0o644),
                "world_accessible_secret:~/.lyra/state/lyra-link/credentials.json(0644)"),
            "state component, synced": (
                lambda root, other: linked_dir(root / "state" / "lyra-link", other / "Dropbox", 0o700, 0o600),
                "cloud_synced_path:~/.lyra/state/lyra-link:"),
            "handle folder, synced": (
                lambda root, other: linked_dir(root / "state" / "lyra-link" / "bot", other / "OneDrive", 0o700, 0o600),
                "cloud_synced_path:~/.lyra/state/lyra-link/bot:"),
        }
        for idx, (name, (arrange, finding)) in enumerate(cases.items()):
            with self.subTest(name):
                home = _mkdir_0700(self.root / f"home-l{idx}")
                arrange(self._make_canonical(home / ".lyra"), self.root / f"other{idx}")
                rep = self._audit(home=home)
                self.assertEqual([f for f in rep["critical_findings"] if not f.startswith(finding)], [])
                self.assertEqual(len(rep["critical_findings"]), 1, rep["warnings"])

    @unittest.skipIf(os.name == "nt", "symlink tests")
    def test_links_to_home_or_in_a_circle_stay_harmless(self):
        lyra_home = self._make_canonical()
        os.chmod(_write_0600(self.home / "certs" / "public-ca.pem", "x"), 0o644)
        (lyra_home / "state" / "home").symlink_to(self.home)
        os.chmod(_write_0600(lyra_home / "state" / "events.jsonl", "x"), 0o644)
        (lyra_home / "secrets" / "up").symlink_to(lyra_home)
        (lyra_home / "secrets" / "loop").symlink_to(lyra_home / "secrets" / "loop")
        rep = self._audit()
        self.assertEqual(rep["critical_findings"], [])
        away = self._make_canonical(self.root / "away")
        (away / "state" / "home").symlink_to(self.home)
        self.assertEqual(self._audit(env={"LYRA_HOME": str(away)})["critical_findings"], [])
        broken = _mkdir_0700(self.root / "home-broken") / ".lyra"
        _mkdir_0700(broken)
        (broken / "state").symlink_to(broken / "state")
        rep = self._audit(home=broken.parent)
        self.assertIn("symlink_in_private_path:~/.lyra/state", rep["warnings"])

    @unittest.skipIf(os.name == "nt", "POSIX mode tests")
    def test_every_file_in_secrets_and_known_names_elsewhere_are_checked(self):
        lyra_home = self._make_canonical()
        deep = lyra_home / "secrets" / "release" / "a" / "b" / "c" / "d" / "plain.txt"
        folder = deep.parent
        _write_0600(deep, "x")
        while folder != lyra_home / "secrets":
            os.chmod(folder, 0o700)
            folder = folder.parent
        handle = _mkdir_0700(lyra_home / "state" / "lyra-link" / "bot")
        names = ("auth.json", ".credentials.json", "git-creds.json", "token", "id_ed25519", "service.env")
        for path in (deep, *(_write_0600(handle / name, "x") for name in names)):
            os.chmod(path, 0o644)
        for name in ("id_ed25519.pub", "tokenizer.json", "notes.txt"):
            os.chmod(_write_0600(handle / name, "x"), 0o644)
        found = {f.split(":")[1].split("(")[0].rsplit("/", 1)[1] for f in self._audit()["critical_findings"]}
        self.assertEqual(found, {"plain.txt", *names})

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, "needs a normal POSIX user")
    def test_a_folder_that_cannot_be_checked_is_reported(self):
        closed = _mkdir_0700(self._make_canonical() / "secrets" / "closed")
        os.chmod(closed, 0)
        try:
            self.assertIn("unreadable_dir:~/.lyra/secrets/closed", self._audit()["warnings"])
        finally:
            os.chmod(closed, 0o700)

    # --- layout, locks, cloud folders ---------------------------------------

    def test_config_file_in_home_does_not_make_home_a_legacy_path(self):
        self._make_canonical()
        _write_0600(self.home / "my-host.json", "{}")
        for name in ("certs/public-ca.pem", "proj/demo/.env"):
            path = _write_0600(self.home / name, "x")
            if os.name != "nt":
                os.chmod(path, 0o644)
        rep = self._audit(env={"LYRA_LEGATUS_CONFIG": str(self.home / "my-host.json")})
        self.assertEqual([item["path"] for item in rep["layout"]["legacy_paths"]], ["~/my-host.json"])
        self.assertEqual(rep["critical_findings"], [])
        if os.name != "nt":
            os.chmod(self.home / "my-host.json", 0o644)
            rep = self._audit(env={"LYRA_LEGATUS_CONFIG": str(self.home / "my-host.json")})
            self.assertEqual(rep["critical_findings"], ["world_accessible_secret:~/my-host.json(0644)"])

    def test_onedrive_in_a_custom_folder_is_found_with_windows_style_names(self):
        base = _mkdir_0700(self.root / "work-files")
        self._make_canonical(base / "lyra")
        for name in ("OneDrive", "ONEDRIVE", "ONEDRIVECOMMERCIAL"):
            with self.subTest(name):
                rep = self._audit(env={"LYRA_HOME": str(base / "lyra"), name: str(base)})
                self.assertTrue(any(f.startswith("cloud_synced_path:") for f in rep["critical_findings"]))

    def test_old_one_byte_lock_is_idle_and_absurd_pids_do_not_crash(self):
        state = self._make_canonical() / "state" / "legatus"
        for name, text in (("host.lock", "0"), ("huge.pid", "9999999999"), ("large.pid", "3000000000"),
                           ("huge.lock", '{"pid": 9999999999}'),
                           ("long.lock", "x" * 40)):
            path = _write_0600(state / name, text)
            os.utime(path, (1, 1))
        locks = {lk["path"].rsplit("/", 1)[1]: lk for lk in self._audit()["locks"]["all_locks"]}
        self.assertEqual({name: lk["state"] for name, lk in locks.items()},
                         {"host.lock": "idle", "huge.pid": "stale", "large.pid": "stale",
                          "huge.lock": "stale", "long.lock": "stale"})

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, "needs a normal POSIX user")
    def test_lock_that_cannot_be_opened_is_not_called_active(self):
        path = _write_0600(self._make_canonical() / "state" / "legatus" / "host.lock", "0")
        os.chmod(path, 0)
        rep = self._audit()
        self.assertEqual([lk["state"] for lk in rep["locks"]["all_locks"]], ["unknown"])
        self.assertEqual(rep["locks"]["active_count"], 0)

    def test_limits_must_be_finite_numbers(self):
        for flag in ("--max-disk-mb", "--stale-lock-hours"):
            for value in ("inf", "nan", "-1", "1e300", "x"):
                with self.subTest(flag=flag, value=value):
                    self.assertEqual(self._cli(f"{flag}={value}", "--from-json", "missing")[0], 2)
                    self.assertIn("argument " + flag, self._cli(f"{flag}={value}", "--from-json", "missing")[2])

    # --- git ----------------------------------------------------------------

    def test_empty_canonical_repo_does_not_hide_the_checkout_in_use(self):
        self._make_canonical()
        with patch.object(fha, "_infer_repo_root", return_value=self.repo_info["repo"]):
            rep = self._audit(repo=None)
            self.assertEqual(rep["connector"]["drift_status"], "up_to_date")
        (self.home / ".lyra" / "repo").rmdir()
        _git(self.root, "clone", "-q", str(self.repo_info["repo"]), str(self.home / ".lyra" / "repo"))
        with patch.object(fha, "_infer_repo_root", return_value=None):
            rep = self._audit(repo=None)
            self.assertEqual(rep["connector"]["repo_path"], "~/.lyra/repo")
            self.assertEqual(rep["connector"]["drift_status"], "up_to_date")

    def test_a_dotfiles_repository_is_not_taken_for_the_connector_checkout(self):
        tools = _mkdir_0700(self.home / "tools")
        _git(self.home, "init", "-q")
        self.assertNotEqual(fha._infer_repo_root(fha._run_git_readonly, tools), self.home.resolve())
        inside = self.repo_info["repo"] / "connectors" / "legatus"
        self.assertEqual(fha._infer_repo_root(fha._run_git_readonly, inside).resolve(), self.repo_info["repo"].resolve())

    def test_shallow_clone_behind_the_target_is_not_called_diverged(self):
        self._make_canonical()
        src = self.repo_info["repo"]
        _git(src, "branch", "old", self.repo_info["v1_commit"])
        clone = self.root / "shallow"
        _git(self.root, "clone", "-q", "--depth", "1", "--branch", "old", src.as_uri(), str(clone))
        _git(clone, "fetch", "-q", "--depth", "1", "origin", "tag", "live-20261226-200-1")
        rep = self._audit(repo=clone)
        self.assertEqual((rep["connector"]["drift_status"], rep["critical_findings"]), ("behind", []))
        manifest = json.loads(self.repo_info["manifest"].read_text(encoding="utf-8"))
        manifest["known"] = {}
        other = self.root / "other.json"
        other.write_text(json.dumps(manifest), encoding="utf-8")
        rep = self._audit(repo=clone, manifest_path=other)
        self.assertEqual(rep["connector"]["drift_status"], "unknown")
        self.assertEqual(rep["connector"]["drift_reason"], "shallow_clone_history_incomplete")
        self.assertEqual(rep["critical_findings"], [])

    def test_a_partial_clone_is_audited_without_downloading_anything(self):
        self._make_canonical()
        src = self.repo_info["repo"]
        _git(src, "config", "uploadpack.allowFilter", "true")
        _git(src, "config", "uploadpack.allowAnySHA1InWant", "true")
        clone = self.root / "partial"
        _git(self.root, "clone", "-q", "--no-checkout", "--filter=blob:none", src.as_uri(), str(clone))
        before = _snapshot_tree(clone)
        self.assertIsNone(self._audit(repo=clone)["connector"]["local_protocol"])
        self.assertEqual(_snapshot_tree(clone), before)
        _git(clone, "cat-file", "blob", "HEAD:connectors/legatus/RELEASE_PROTOCOL")
        self.assertNotEqual(_snapshot_tree(clone), before, "control: a plain read downloads the object")

    @unittest.skipIf(os.name == "nt", "uses a shell script")
    def test_settings_of_the_checkout_and_the_caller_cannot_make_git_write(self):
        self._make_canonical()
        repo = self.repo_info["repo"]
        hook = self.root / "watch.sh"
        hook.write_text(f'#!/bin/sh\ntouch "{self.root}/ran"\n', encoding="utf-8")
        os.chmod(hook, 0o700)
        _git(repo, "config", "core.fsmonitor", str(hook))
        _git(repo, "status")
        self.assertTrue((self.root / "ran").exists(), "control: a plain status runs the command")
        (self.root / "ran").unlink()
        other = _init_connector_repo(self.root / "elsewhere" / "repo", protocol=9)["repo"]
        before = _snapshot_tree(self.root)
        with patch.dict(os.environ, {
            "GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other), "GIT_TRACE": str(self.root / "trace"),
        }):
            rep = self._audit()
        self.assertEqual(_snapshot_tree(self.root), before)
        self.assertEqual(rep["connector"]["head_commit"], self.repo_info["v2_commit"])
        self.assertEqual(rep["connector"]["local_protocol"], 1)


if __name__ == "__main__":
    unittest.main()
