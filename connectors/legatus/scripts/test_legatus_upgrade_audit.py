"""Unit tests for strictly read-only multi-host connector upgrade readiness audit helper."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import legatus  # noqa: E402
from legatuslib import auto_upgrade, host, release, upgrade_audit  # noqa: E402


def _git(repo, *args):
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        },
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return res.stdout.decode("utf-8", errors="replace").strip()


def _init_fixture_repo(repo):
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("fixture repo\n", encoding="utf-8")
    leg_scripts = repo / "connectors" / "legatus" / "scripts"
    link_scripts = repo / "connectors" / "lyra-link" / "scripts"
    leg_scripts.mkdir(parents=True)
    link_scripts.mkdir(parents=True)
    (repo / "connectors" / "legatus" / "RELEASE_PROTOCOL").write_text("1\n", encoding="utf-8")
    (leg_scripts / "legatus.py").write_text("# v1\n", encoding="utf-8")
    (link_scripts / "lyra_link.py").write_text("# v1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "v1")
    _git(repo, "tag", "live-20261219-371-2")
    v1_commit = _git(repo, "rev-parse", "HEAD")
    v1_tree = _git(repo, "rev-parse", "HEAD^{tree}")
    v1_leg_tree = _git(repo, "rev-parse", "HEAD:connectors/legatus")

    (leg_scripts / "legatus.py").write_text("# v2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "v2")
    _git(repo, "tag", "live-20261226-494-1")
    v2_commit = _git(repo, "rev-parse", "HEAD")
    v2_tree = _git(repo, "rev-parse", "HEAD^{tree}")
    v2_leg_tree = _git(repo, "rev-parse", "HEAD:connectors/legatus")

    return {
        "v1": {"tag": "live-20261219-371-2", "commit": v1_commit, "tree": v1_tree, "legatus_tree": v1_leg_tree},
        "v2": {"tag": "live-20261226-494-1", "commit": v2_commit, "tree": v2_tree, "legatus_tree": v2_leg_tree},
    }


def _snapshot_tree(root):
    snap = {}
    if not root.exists():
        return snap
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_file():
            snap[rel] = p.read_bytes()
        elif p.is_dir():
            snap[rel + "/"] = None
    return snap


class UpgradeAuditGitAndReadinessTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.repo = self.tmp / "repo"
        self.pins = _init_fixture_repo(self.repo)
        self.state = self.tmp / "state"
        self.cfg_path = self.tmp / "host.json"

    def _write_host_json(self, extra=None):
        doc = {
            "server": "https://example.invalid",
            "providers": {"agy": {"command": ["agy", "acp"]}},
            "workspaces": [str(self.tmp / "ws")],
            "sessions": [{"handle": "alice", "provider": "agy", "workspace": str(self.tmp / "ws")}],
            "auto_upgrade": {"enabled": False, "source": str(self.repo), "restart_mode": "service"},
        }
        if extra:
            doc.update(extra)
        self.cfg_path.write_text(json.dumps(doc), encoding="utf-8")

    def test_behind_same_ahead_diverged_and_missing_tag_ancestry(self):
        self._write_host_json()
        # 1. Behind target -> ready_manual.
        _git(self.repo, "checkout", "-q", self.pins["v1"]["commit"])
        rep_behind = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_behind["status"], "ready_manual")
        self.assertTrue(rep_behind["ready_for_manual_upgrade"])
        self.assertEqual(rep_behind["comparison"]["ancestry"], "behind")
        self.assertFalse(rep_behind["comparison"]["checkout_legatus_matches_target"])
        self.assertTrue(rep_behind["comparison"]["upgrade_needed"])
        self.assertEqual(rep_behind["target"]["legatus_tree"], self.pins["v2"]["legatus_tree"])
        self.assertEqual(rep_behind["target"]["protocol"], 1)

        # 2. Same commit -> up_to_date.
        _git(self.repo, "checkout", "-q", "main")
        rep_same = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_same["status"], "up_to_date")
        self.assertEqual(rep_same["comparison"]["ancestry"], "same_commit")
        self.assertTrue(rep_same["comparison"]["checkout_legatus_matches_target"])
        self.assertFalse(rep_same["comparison"]["upgrade_needed"])

        # 3. Ahead of target -> checkout_ahead_of_target warning, up_to_date.
        (self.repo / "connectors" / "legatus" / "scripts" / "legatus.py").write_text("# v3\n", encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "v3")
        rep_ahead = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_ahead["comparison"]["ancestry"], "ahead")
        self.assertIn("checkout_ahead_of_target", rep_ahead["warnings"])
        self.assertFalse(rep_ahead["comparison"]["upgrade_needed"])

        # 4. Diverged branch -> blocked.
        _git(self.repo, "checkout", "-q", "-b", "side", self.pins["v1"]["commit"])
        (self.repo / "README.md").write_text("diverged\n", encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "side")
        rep_div = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_div["status"], "blocked")
        self.assertEqual(rep_div["comparison"]["ancestry"], "diverged")
        self.assertIn("ancestry_diverged", rep_div["blockers"])

        # 5. Missing local tag -> blocked.
        rep_miss = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag="live-20990101-999-1",
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_miss["status"], "blocked")
        self.assertIn("target_tag_not_found_locally", rep_miss["blockers"])

    def test_dirty_connector_worktree_blocks_even_on_first_porcelain_line(self):
        self._write_host_json()
        _git(self.repo, "checkout", "-q", self.pins["v1"]["commit"])
        # Modify a single connector file so git status --porcelain begins with leading space (" M connectors/...").
        (self.repo / "connectors" / "legatus" / "scripts" / "legatus.py").write_text("# dirty\n", encoding="utf-8")
        rep = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep["status"], "blocked")
        self.assertTrue(rep["source_repo"]["checked_out"]["dirty"])
        self.assertTrue(rep["source_repo"]["checked_out"]["dirty_connectors"])
        self.assertEqual(rep["source_repo"]["checked_out"]["dirty_connectors_count"], 1)
        self.assertIn("dirty_connector_worktree", rep["blockers"])

        # Dirty file outside connectors/ is a warning only, not a connector blocker.
        _git(self.repo, "checkout", "--", "connectors/legatus/scripts/legatus.py")
        (self.repo / "README.md").write_text("local note\n", encoding="utf-8")
        rep_out = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_out["status"], "ready_manual")
        self.assertTrue(rep_out["source_repo"]["checked_out"]["dirty"])
        self.assertFalse(rep_out["source_repo"]["checked_out"]["dirty_connectors"])
        self.assertIn("dirty_worktree_outside_connectors", rep_out["warnings"])

    def test_managed_release_staging_probation_and_auto_upgrade_ready(self):
        self._write_host_json({
            "auto_upgrade": {"enabled": True, "source": str(self.repo), "restart_mode": "service", "systemd_scope": "user"},
        })
        # Checkout is already at v2, but installed managed release is still at v1.
        _git(self.repo, "checkout", "-q", "main")
        rel_dir = self.state / "release"
        (rel_dir / self.pins["v1"]["tag"]).mkdir(parents=True)
        (rel_dir / self.pins["v2"]["tag"]).mkdir(parents=True)
        (rel_dir / "active.json").write_text(json.dumps({
            "active": {"tag": self.pins["v1"]["tag"], "tree": self.pins["v1"]["tree"], "legatus_tree": self.pins["v1"]["legatus_tree"]},
            "previous": None,
            "activation": "act-1",
        }), encoding="utf-8")
        (self.state / "auto-upgrade.json").write_text(json.dumps({
            **auto_upgrade.default_state(),
            "max_activated_epoch": 82,
            "staged": {
                "tag": self.pins["v2"]["tag"],
                "tree": self.pins["v2"]["tree"],
                "legatus_tree": self.pins["v2"]["legatus_tree"],
                "epoch": 92,
            },
        }), encoding="utf-8")

        def fake_live(_root, cmd):
            if cmd == "auto-upgrade":
                return {"ok": True, "status": "staged", "blocker": None, "idle_blocker": None, "service_managed": True, "claim_paused": False}
            if cmd == "identify":
                return {"ok": True, "activation": "act-1", "tree": self.pins["v1"]["tree"], "pid": 4242}
            raise AssertionError(f"unexpected non-readonly command: {cmd}")

        rep = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, live_request_fn=fake_live,
            process_commands_fn=lambda: [],
            service_owns_pid_fn=lambda pid, **kw: (True, "lyra-legatus.service"),
        )
        self.assertEqual(rep["status"], "ready_auto")
        self.assertFalse(rep["self_restart_forbidden"])
        self.assertFalse(rep["comparison"]["installed_legatus_matches_target"])
        self.assertTrue(rep["comparison"]["upgrade_needed"])
        self.assertTrue(rep["auto_upgrade"]["staged"]["dir_exists"])
        self.assertTrue(rep["auto_upgrade"]["staged"]["matches_target"])
        self.assertEqual(rep["auto_upgrade"]["staging_dirs"], sorted([self.pins["v1"]["tag"], self.pins["v2"]["tag"]]))

        # Probation active blocks upgrade cleanly.
        (self.state / "auto-upgrade.json").write_text(json.dumps({
            **auto_upgrade.default_state(),
            "upgrade_attempt": {
                "tag": self.pins["v2"]["tag"],
                "root_tree": self.pins["v2"]["tree"],
                "epoch": 92,
                "boot_count": 1,
                "checked_in": True,
            },
        }), encoding="utf-8")
        rep_prob = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={},
            live_request_fn=lambda _r, c: (
                {"ok": True, "status": "probation", "probation_remaining_seconds": 95, "service_managed": True}
                if c == "auto-upgrade" else {"ok": False}
            ),
            process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_prob["status"], "blocked")
        self.assertTrue(rep_prob["auto_upgrade"]["probation"]["active"])
        self.assertEqual(rep_prob["auto_upgrade"]["probation"]["remaining_seconds"], 95)
        self.assertIn("probation_active", rep_prob["blockers"])

        # Paused circuit breaker downgrades ready_auto -> ready_manual.
        (self.state / "auto-upgrade.json").write_text(json.dumps({
            **auto_upgrade.default_state(),
            "paused": True,
            "pause_reason": "consecutive_failures",
            "consecutive_failures": 2,
            "blocked_targets": {
                f"{self.pins['v2']['tag']}:{self.pins['v2']['tree']}": {
                    "tag": self.pins["v2"]["tag"], "reason": "startup_crash",
                }
            },
        }), encoding="utf-8")
        rep_paused = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, live_request_fn=fake_live,
            process_commands_fn=lambda: [],
            service_owns_pid_fn=lambda pid, **kw: (True, "lyra-legatus.service"),
        )
        self.assertEqual(rep_paused["status"], "ready_manual")
        self.assertIn("target_blocked_in_auto_upgrade", rep_paused["warnings"])
        self.assertIn("auto_upgrade_paused:consecutive_failures", rep_paused["warnings"])

        # Interrupted restart (before_restart in active.json) blocks cleanly.
        (rel_dir / "active.json").write_text(json.dumps({
            "active": {"tag": self.pins["v2"]["tag"], "tree": self.pins["v2"]["tree"], "legatus_tree": self.pins["v2"]["legatus_tree"]},
            "previous": {"tag": self.pins["v1"]["tag"], "tree": self.pins["v1"]["tree"]},
            "before_restart": {"active": {"tag": self.pins["v1"]["tag"], "tree": self.pins["v1"]["tree"]}},
            "activation": "act-2",
        }), encoding="utf-8")
        rep_rst = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="win32", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_rst["status"], "blocked")
        self.assertTrue(rep_rst["installed_release"]["before_restart_present"])
        self.assertIn("restart_in_progress", rep_rst["blockers"])

    def test_serving_release_mismatch_blocks_and_never_reports_up_to_date(self):
        self._write_host_json({
            "auto_upgrade": {"enabled": True, "source": str(self.repo), "restart_mode": "service"},
        })
        _git(self.repo, "checkout", "-q", "main")
        rel_dir = self.state / "release"
        (rel_dir / self.pins["v2"]["tag"]).mkdir(parents=True)
        # active.json already points to v2 (matches target_tag), but serving daemon still runs v1!
        (rel_dir / "active.json").write_text(json.dumps({
            "active": {"tag": self.pins["v2"]["tag"], "tree": self.pins["v2"]["tree"], "legatus_tree": self.pins["v2"]["legatus_tree"]},
            "previous": {"tag": self.pins["v1"]["tag"], "tree": self.pins["v1"]["tree"]},
            "activation": "act-new",
        }), encoding="utf-8")

        def stale_live(_root, cmd):
            if cmd == "auto-upgrade":
                return {"ok": True, "status": "watching", "service_managed": True, "idle_blocker": None}
            if cmd == "identify":
                return {"ok": True, "activation": "act-old", "tree": self.pins["v1"]["tree"], "pid": 4321}
            raise AssertionError(f"unexpected command: {cmd}")

        rep = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, live_request_fn=stale_live,
            process_commands_fn=lambda: [],
            service_owns_pid_fn=lambda pid, **kw: (True, "lyra-legatus.service"),
        )
        self.assertFalse(rep["installed_release"]["serving_matches_active"])
        self.assertIn("serving_release_mismatch", rep["blockers"])
        self.assertEqual(rep["status"], "blocked")
        self.assertNotEqual(rep["status"], "up_to_date")
        self.assertFalse(rep["ready_for_manual_upgrade"])
        summary_text = upgrade_audit.format_text_summary(rep)
        self.assertIn("serving=mismatch", summary_text)
        self.assertIn("serving_release_mismatch", summary_text)

    def test_run_git_readonly_sets_git_optional_locks_zero(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return subprocess.CompletedProcess(argv, 0, b"ok\n", b"")

        with patch.object(upgrade_audit.subprocess, "run", side_effect=fake_run):
            res = upgrade_audit._run_git_readonly(self.repo, ["status", "--porcelain"])
        self.assertEqual(res.returncode, 0)
        self.assertEqual(captured["argv"][:3], ["git", "--no-replace-objects", "-C"])
        self.assertEqual(captured["kwargs"]["env"].get("GIT_OPTIONAL_LOCKS"), "0")
        self.assertIs(captured["kwargs"]["stdin"], subprocess.DEVNULL)

    def test_idle_blockers_live_canary_lock_and_offline_session_phase(self):
        self._write_host_json()
        _git(self.repo, "checkout", "-q", self.pins["v1"]["commit"])
        self.state.mkdir(parents=True)

        # 1. Live host reports active turn blocker.
        rep_live = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={},
            live_request_fn=lambda _r, c: (
                {"ok": True, "status": "waiting_idle:turn_in_progress", "idle_blocker": "turn_in_progress", "service_managed": True}
                if c == "auto-upgrade" else {"ok": False}
            ),
            process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_live["status"], "blocked")
        self.assertEqual(rep_live["host_idle_blocker"]["active_idle_blocker"], "turn_in_progress")
        self.assertIn("host_idle_blocker:turn_in_progress", rep_live["blockers"])

        # 2. Offline open canary blocks.
        (self.state / "canaries").mkdir()
        (self.state / "canaries" / "agy.json").write_text(json.dumps({"open": True}), encoding="utf-8")
        rep_can = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertEqual(rep_can["host_idle_blocker"]["open_canaries"], ["agy"])
        self.assertIn("host_idle_blocker:canary_open", rep_can["blockers"])
        (self.state / "canaries" / "agy.json").unlink()

        # 3. Offline held manage.lock blocks without mutating.
        with host.exclusive(self.state / "manage.lock"):
            rep_lock = upgrade_audit.audit_upgrade_readiness(
                root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
                platform="linux", env={}, process_commands_fn=lambda: [],
            )
            self.assertTrue(rep_lock["host_idle_blocker"]["locks_busy"]["manage_lock"])
            self.assertIn("host_idle_blocker:manage_lock_busy", rep_lock["blockers"])
        (self.state / "manage.lock").unlink()

        # 4. Offline busy session phase.
        sdir = self.state / "sessions" / "alice"
        sdir.mkdir(parents=True)
        (sdir / "status.json").write_text(json.dumps({"phase": "working"}), encoding="utf-8")
        rep_busy = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={}, process_commands_fn=lambda: [],
        )
        self.assertIn("host_idle_blocker:session_busy:alice", rep_busy["blockers"])

    def test_gui_tmux_safety_detection_across_macos_and_linux_seats(self):
        self._write_host_json()
        _git(self.repo, "checkout", "-q", self.pins["v1"]["commit"])

        # macOS inside tmux -> self_restart_forbidden=True.
        rep_mac_tmux = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="darwin", env={"TMUX": "/tmp/tmux-501/default,123,0", "TERM_PROGRAM": "tmux"},
            process_commands_fn=lambda: [],
        )
        self.assertTrue(rep_mac_tmux["self_restart_forbidden"])
        self.assertIn("macos_gui_tmux_session", rep_mac_tmux["gui_tmux_safety"]["reasons"])
        self.assertEqual(rep_mac_tmux["gui_tmux_safety"]["recommended_strategy"], "operator_or_isolated_service_seat")
        self.assertIn("self_restart_forbidden_gui_tmux", rep_mac_tmux["warnings"])

        # macOS over plain SSH inspecting a tmux-hosted unmanaged legatus.py run -> still self_restart_forbidden=True.
        rep_mac_ssh = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="darwin", env={"SSH_TTY": "/dev/ttys002"},
            process_commands_fn=lambda: [["tmux", "new-session"], ["python3", "legatus.py", "run"]],
        )
        self.assertTrue(rep_mac_ssh["self_restart_forbidden"])
        self.assertIn("macos_tmux_unmanaged_legatus", rep_mac_ssh["gui_tmux_safety"]["reasons"])

        # macOS isolated LaunchAgent -> self_restart_forbidden=False.
        rep_mac_svc = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="darwin", env={"XPC_SERVICE_NAME": "org.lyra.legatus"},
            live_request_fn=lambda _r, c: (
                {"ok": True, "status": "watching", "service_managed": True}
                if c == "auto-upgrade" else {"ok": False}
            ),
            process_commands_fn=lambda: [["python3", "legatus.py", "run", "--service-paths", "/a", "/b"]],
        )
        self.assertFalse(rep_mac_svc["self_restart_forbidden"])
        self.assertTrue(rep_mac_svc["gui_tmux_safety"]["launchd_service_env"])

        # Linux tmux interactive unmanaged seat -> self_restart_forbidden=True.
        rep_lin_tmux = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={"TMUX": "/tmp/tmux-1000/default,55,0"},
            live_request_fn=lambda _r, c: (
                {"ok": True, "status": "watching", "service_managed": False}
                if c == "auto-upgrade" else {"ok": False}
            ),
            process_commands_fn=lambda: [],
        )
        self.assertTrue(rep_lin_tmux["self_restart_forbidden"])
        self.assertIn("tmux_interactive_unmanaged_seat", rep_lin_tmux["gui_tmux_safety"]["reasons"])

    def test_strictly_read_only_and_zero_secrets_leaked_in_json_or_text(self):
        secrets_list = [
            "SECRET_ANTHROPIC_KEY_XYZ987",
            "SECRET_LYRA_BEARER_TOKEN_456",
            "SECRET_CONTROL_TOKEN_321",
            "SECRET_SWITCH_TOKEN_654",
            "SECRET_SERVICE_ENV_PASS_111",
        ]
        self._write_host_json({
            "service": {"env": {"MY_PASS": secrets_list[4]}},
            "providers": {
                "agy": {
                    "command": ["agy", "acp"],
                    "env": {"ANTHROPIC_API_KEY": secrets_list[0]},
                }
            },
        })
        sdir = self.state / "sessions" / "alice"
        sdir.mkdir(parents=True)
        (sdir / "credentials.json").write_text(
            json.dumps({"token": secrets_list[1], "principal_id": 7, "server": "https://example.invalid"}),
            encoding="utf-8",
        )
        (self.state / "control.json").write_text(
            json.dumps({"port": 12345, "token": secrets_list[2]}),
            encoding="utf-8",
        )
        before_snap = _snapshot_tree(self.state)
        requested_cmds = []

        def spy_live(_root, cmd):
            requested_cmds.append(cmd)
            if cmd == "auto-upgrade":
                return {
                    "ok": True,
                    "status": "switching",
                    "service_managed": True,
                    "switch_token": secrets_list[3],
                    "idle_blocker": None,
                }
            if cmd == "identify":
                return {"ok": True, "activation": "act-x", "tree": self.pins["v1"]["tree"], "pid": 999}
            raise AssertionError(f"forbidden mutating command: {cmd}")

        rep = upgrade_audit.audit_upgrade_readiness(
            root=self.state, config_path=self.cfg_path, target_tag=self.pins["v2"]["tag"],
            platform="linux", env={"TERM_PROGRAM": "CUSTOM_SECRET_TERM_" + secrets_list[0]},
            live_request_fn=spy_live, process_commands_fn=lambda: [],
        )
        after_snap = _snapshot_tree(self.state)
        self.assertEqual(before_snap, after_snap)
        self.assertEqual(set(requested_cmds), {"auto-upgrade", "identify"})

        serialized = json.dumps(rep, sort_keys=True) + "\n" + upgrade_audit.format_text_summary(rep)
        for secret in secrets_list:
            self.assertNotIn(secret, serialized)

    def test_cli_json_text_strict_and_invalid_tag(self):
        self._write_host_json()
        _git(self.repo, "checkout", "-q", self.pins["v1"]["commit"])
        missing_state = self.tmp / "nonexistent-state"

        with patch.object(upgrade_audit, "_detect_gui_tmux_safety", return_value={
            "platform": "linux", "in_tmux": False, "term_program": None, "gui_terminal": False,
            "launchd_service_env": False, "tmux_running": False, "legatus_unmanaged_process": False,
            "process_scan_ok": True, "service_owns_serving_pid": None, "service_owns_reason": None,
            "self_restart_forbidden": False, "reasons": [], "recommended_strategy": "manual_service_upgrade",
            "recommended_steps": ["Run manual upgrade when idle."],
        }):
            out_json = io.StringIO()
            with redirect_stdout(out_json):
                rc = legatus.main([
                    "upgrade-audit",
                    "--tag", self.pins["v2"]["tag"],
                    "--from", str(self.repo),
                    "--state-dir", str(missing_state),
                    "--config", str(self.cfg_path),
                    "--json", "--strict",
                ])
            self.assertEqual(rc, 0)
            parsed = json.loads(out_json.getvalue())
            self.assertTrue(parsed["read_only"])
            self.assertEqual(parsed["status"], "ready_manual")

            out_text = io.StringIO()
            with redirect_stdout(out_text):
                rc_txt = legatus.main([
                    "upgrade-audit",
                    "--tag", self.pins["v2"]["tag"],
                    "--from", str(self.repo),
                    "--state-dir", str(missing_state),
                    "--config", str(self.cfg_path),
                ])
            self.assertEqual(rc_txt, 0)
            self.assertIn("STATUS: ready_manual", out_text.getvalue())
            self.assertIn("self_restart_forbidden=false", out_text.getvalue())

            # --strict exits 1 when blocked (missing tag).
            out_blk = io.StringIO()
            with redirect_stdout(out_blk):
                rc_blk = legatus.main([
                    "upgrade-audit",
                    "--tag", "live-20990101-missing",
                    "--from", str(self.repo),
                    "--state-dir", str(missing_state),
                    "--config", str(self.cfg_path),
                    "--strict",
                ])
            self.assertEqual(rc_blk, 1)

        # Invalid tag syntax rejected cleanly.
        with patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(legatus.main(["upgrade-audit", "--tag", "../escape"]), 1)

        # Strictly read-only: nonexistent state directory was never created.
        self.assertFalse(missing_state.exists())


if __name__ == "__main__":
    unittest.main()
