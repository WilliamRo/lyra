"""Tests for Task #301 Batch 2: manifest-gated idle Legatus auto-upgrade."""
import asyncio
from contextlib import redirect_stdout
import hmac
import io
import json
import os
from pathlib import Path
import plistlib
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import legatus
from legatuslib import auto_upgrade, config, host, identity, release, service
from legatuslib.connector import store
from legatuslib.session import Session
from test_legatus_host import Isolated


def _stage_full_sources(repo_root):
    scripts = Path(legatus.__file__).resolve().parent
    staged = repo_root / "connectors"
    for component, library in (("legatus", "legatuslib"), ("lyra-link", "lyralib")):
        dest_scripts = staged / component / "scripts"
        dest_scripts.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            scripts.parents[1] / component / "scripts" / library,
            dest_scripts / library,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    shutil.copyfile(scripts / "legatus.py", staged / "legatus" / "scripts" / "legatus.py")
    shutil.copyfile(scripts.parents[1] / "lyra-link" / "scripts" / "lyra_link.py",
                    staged / "lyra-link" / "scripts" / "lyra_link.py")
    (staged / "legatus" / release.MANAGER_FILE.split("/", 2)[-1]).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(scripts.parent / "RELEASE_PROTOCOL", staged / "legatus" / "RELEASE_PROTOCOL")
    manager = repo_root / release.MANAGER_FILE
    manager.parent.mkdir(parents=True, exist_ok=True)
    if not manager.exists():
        manager.write_text("# release manager fixture\n", encoding="utf-8")


def _git(repo, *args):
    env = {
        **os.environ,
        **config.noninteractive_git_env(),
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@lyra.invalid",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@lyra.invalid",
    }
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        text=True,
        env=env,
        stderr=subprocess.PIPE,
    ).strip()


def _release_answer(
    *,
    tag="live-20261213-2",
    root_tree="b" * 40,
    legatus_tree="c" * 40,
    epoch=2,
    seat_epoch=1,
    min_protocol=1,
    eligible=True,
    drift="behind",
    required=False,
    feature=1,
):
    return {
        "ok": True,
        "features": {"legatus_release": feature},
        "legatus_release": {
            "eligible": eligible,
            "drift": drift,
            "target_tag": tag,
            "root_tree": root_tree,
            "legatus_tree": legatus_tree,
            "legatus_epoch": epoch,
            "seat_epoch": seat_epoch,
            "min_protocol": min_protocol,
            "required": required,
        },
    }


def _make_fake_session_worker(cfg, stop, state_dir, handle="agy-test"):
    config.private_directory(state_dir)
    store.atomic_write_bytes(
        store.creds_path(handle),
        json.dumps({"server": cfg["server"], "principal_id": 7, "token": "tok"}).encode(),
        private_acl=True,
    )
    worker = Session(cfg, stop)
    return worker


class ConfigSchemaTests(Isolated, unittest.TestCase):
    def test_defaults_and_full_validation(self):
        cfg = config.auto_upgrade_config({})
        self.assertEqual(cfg, {
            "enabled": False,
            "source": None,
            "fetch": True,
            "remote": "origin",
            "fetch_timeout_seconds": 60,
            "quiet_seconds": 120,
            "check_interval_seconds": 300,
            "jitter_seconds": 60,
            "max_backoff_seconds": 3600,
            "probation_seconds": 180,
            "restart_mode": "service",
            "service_name": None,
            "systemd_scope": "user",
        })
        src = self.root / "clone"
        src.mkdir()
        self.definition["auto_upgrade"] = {
            "enabled": True,
            "source": str(src),
            "fetch": False,
            "remote": "upstream_2",
            "fetch_timeout_seconds": 10,
            "quiet_seconds": 30,
            "check_interval_seconds": 60,
            "jitter_seconds": 0,
            "max_backoff_seconds": 300,
            "probation_seconds": 30,
            "restart_mode": "stage_only",
            "service_name": "org.lyra.legatus.alt",
            "systemd_scope": "system",
        }
        self.save_config()
        config.load()
        self.assertEqual(config.auto_upgrade_config(self.definition)["systemd_scope"], "system")
        self.assertEqual(config.auto_upgrade_config({"auto_upgrade": {}})["systemd_scope"], "user")

    def test_invalid_settings_rejected(self):
        src = self.root / "clone"
        src.mkdir()
        synced = self.root / "Dropbox" / "repo"
        synced.mkdir(parents=True)

        bad_configs = [
            ("not_dict", "auto_upgrade must be an object"),
            ({"enabled": True}, "source is required"),
            ({"enabled": 1}, "enabled must be a boolean"),
            ({"fetch": "yes"}, "fetch must be a boolean"),
            ({"unknown_flag": True}, "unknown auto_upgrade setting"),
            ({"source": str(synced)}, "non-synced directory"),
            ({"remote": "-origin"}, "remote must be"),
            ({"remote": "--upload-pack=evil"}, "remote must be"),
            ({"service_name": "-bad"}, "service_name must be"),
            ({"service_name": "bad/name"}, "service_name must be"),
            ({"service_name": "bad name"}, "service_name must be"),
            ({"systemd_scope": "global"}, "systemd_scope must be"),
            ({"systemd_scope": None}, "systemd_scope must be"),
            ({"systemd_scope": True}, "systemd_scope must be"),
            ({"fetch_timeout_seconds": 9}, "fetch_timeout_seconds"),
            ({"fetch_timeout_seconds": True}, "fetch_timeout_seconds"),
            ({"quiet_seconds": 3601}, "quiet_seconds"),
            ({"check_interval_seconds": 59}, "check_interval_seconds"),
            ({"jitter_seconds": -1}, "jitter_seconds"),
            ({"max_backoff_seconds": 600, "check_interval_seconds": 900}, "at least check_interval_seconds"),
            ({"probation_seconds": 29}, "probation_seconds"),
            ({"restart_mode": "reboot"}, "restart_mode"),
        ]
        for raw_au, regex in bad_configs:
            with self.subTest(raw_au=raw_au):
                self.definition["auto_upgrade"] = raw_au
                self.save_config()
                with self.assertRaisesRegex(ValueError, regex):
                    config.load()


class EvaluateAndCheckinTests(Isolated, unittest.TestCase):
    def _running(self, proto=1):
        return {"tag": "live-20261213-1", "legatus_tree": "a" * 40, "protocol": proto}

    def _active_pin(self):
        return {"tag": "live-20261213-1", "tree": "d" * 40, "legatus_tree": "a" * 40}

    def test_evaluate_target_enforces_strict_feature_pin_and_epoch_rules(self):
        st = auto_upgrade.default_state()
        run = self._running()
        pin = self._active_pin()

        # Non-int bool True or "1" or 0 must fail feature_off.
        for bad_feat in (True, False, "1", 0, 2, None):
            t, reason = auto_upgrade.evaluate_target(_release_answer(feature=bad_feat), run, pin, st)
            self.assertIsNone(t)
            self.assertEqual(reason, "feature_off")

        # Unmanaged checkout
        for bad_run in (None, {"tag": "x", "legatus_tree": "bad", "protocol": 1}, {"tag": "x", "legatus_tree": "a" * 40, "protocol": 0}):
            t, reason = auto_upgrade.evaluate_target(_release_answer(), bad_run, pin, st)
            self.assertIsNone(t)
            self.assertEqual(reason, "unmanaged_checkout")

        # Invalid tags and hashes
        for bad_tag in ("main", "v2", "live-2026-1", "../escape", "live-20261213-bad/tag"):
            t, reason = auto_upgrade.evaluate_target(_release_answer(tag=bad_tag), run, pin, st)
            self.assertIsNone(t)
            self.assertEqual(reason, "invalid_target")

        t, reason = auto_upgrade.evaluate_target(_release_answer(epoch=1, seat_epoch=1), run, pin, st)
        self.assertIsNone(t)
        self.assertEqual(reason, "invalid_target")

        # Current check
        t, reason = auto_upgrade.evaluate_target(_release_answer(legatus_tree="a" * 40), run, pin, st)
        self.assertEqual((t, reason), (None, "current"))

        # High-water check
        st["max_activated_epoch"] = 2
        t, reason = auto_upgrade.evaluate_target(_release_answer(epoch=2), run, pin, st)
        self.assertEqual((t, reason), (None, "high_water"))

        # Blocked & paused checks
        st["max_activated_epoch"] = 0
        st["paused"] = True
        self.assertEqual(auto_upgrade.evaluate_target(_release_answer(), run, pin, st), (None, "paused"))
        st["paused"] = False
        st["blocked_targets"][auto_upgrade.target_key("live-20261213-2", "b" * 40)] = {"reason": "test"}
        self.assertEqual(auto_upgrade.evaluate_target(_release_answer(), run, pin, st), (None, "blocked"))

        # Valid behind target passes
        st["blocked_targets"] = {}
        t, reason = auto_upgrade.evaluate_target(_release_answer(required=True), run, pin, st)
        self.assertIsNone(reason)
        self.assertEqual(t["target_tag"], "live-20261213-2")
        self.assertTrue(t["required"])

    def test_on_checkin_high_water_only_writes_when_enabled(self):
        cfg_off = config.auto_upgrade_config({})
        coord_off = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_off, {}, self._running(),
        )
        coord_off.on_checkin(_release_answer(drift="current", epoch=5))
        self.assertFalse(auto_upgrade.state_path(self.state).exists())

        # Boolean True feature must be ignored even when enabled.
        src = self.root / "src"
        src.mkdir()
        cfg_on = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(src)}})
        coord_on = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_on, {}, self._running(),
        )
        coord_on.on_checkin(_release_answer(drift="current", epoch=5, feature=True))
        self.assertFalse(auto_upgrade.state_path(self.state).exists())

        # Valid int feature == 1 and drift == "current" advances monotonic high-water epoch.
        coord_on.on_checkin(_release_answer(drift="current", epoch=5, feature=1))
        self.assertEqual(auto_upgrade.load_state(self.state)["max_activated_epoch"], 5)
        # Never regresses downward.
        coord_on.on_checkin(_release_answer(drift="current", epoch=3, feature=1))
        self.assertEqual(auto_upgrade.load_state(self.state)["max_activated_epoch"], 5)


class GitAndStagingTests(Isolated, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.origin = self.root / "origin.git"
        self.builder = self.root / "builder"
        subprocess.run(["git", "init", "--bare", "-b", "main", "-q", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.builder)], check=True)
        _stage_full_sources(self.builder)
        self.v1_tag = "live-20261213-1"
        self.v1_tree, self.v1_leg = self._commit_tag(self.builder, self.v1_tag, version_label="v1", proto="2")
        _git(self.builder, "push", "-q", "origin", "HEAD:refs/heads/main", f"refs/tags/{self.v1_tag}")

        self.clone = self.root / "host-src"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True)

        # Install v1 as active managed release in self.state.
        res = self.cli("install", "--from", str(self.clone), "--tag", self.v1_tag, "--tree", self.v1_tree)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.running = {"tag": self.v1_tag, "legatus_tree": self.v1_leg, "protocol": 2}

    def _commit_tag(self, repo, tag, *, version_label, proto="2"):
        marker = repo / "connectors" / "legatus" / "scripts" / "legatuslib" / "__init__.py"
        marker.write_text(f'RELEASE_LABEL = "{version_label}"\n', encoding="utf-8")
        (repo / "connectors" / "legatus" / "RELEASE_PROTOCOL").write_text(f"{proto}\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", tag)
        _git(repo, "tag", tag)
        root_tree = _git(repo, "rev-parse", f"refs/tags/{tag}^{{tree}}")
        leg_tree = _git(repo, "rev-parse", f"refs/tags/{tag}:connectors/legatus")
        return root_tree, leg_tree

    def test_single_tag_fetch_stage_only_mismatch_and_backoff(self):
        # Publish v2 + an unrelated branch and unrelated tag on origin ONLY.
        v2_tag = "live-20261213-2"
        v2_tree, v2_leg = self._commit_tag(self.builder, v2_tag, version_label="v2", proto="2")
        _git(self.builder, "branch", "unrelated-branch")
        _git(self.builder, "tag", "live-20261213-999")
        _git(self.builder, "push", "-q", "origin", f"refs/tags/{v2_tag}", "refs/tags/live-20261213-999",
             "refs/heads/unrelated-branch")

        # Verify v2 tag is not yet in clone.
        with self.assertRaises(subprocess.CalledProcessError):
            _git(self.clone, "rev-parse", "--verify", f"refs/tags/{v2_tag}")

        cfg = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(self.clone), "restart_mode": "stage_only"}})
        target = {
            "target_tag": v2_tag,
            "root_tree": v2_tree,
            "legatus_tree": v2_leg,
            "legatus_epoch": 2,
            "seat_epoch": 1,
            "min_protocol": 2,
            "required": False,
        }
        kind, reason, pin = auto_upgrade.prepare_target(self.state, cfg, target, self.running)
        self.assertEqual((kind, reason), ("staged", "staged"))
        self.assertEqual((pin["tag"], pin["tree"], pin["legatus_tree"]), (v2_tag, v2_tree, v2_leg))
        # Ensure unrelated refs on origin were NOT fetched!
        for missing_ref in ("refs/tags/live-20261213-999", "refs/remotes/origin/unrelated-branch"):
            with self.assertRaises(subprocess.CalledProcessError):
                _git(self.clone, "rev-parse", "--verify", missing_ref)
        # Active release stays v1.
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], self.v1_tag)

        # stage_only coordinator holds at "staged" even when idle.
        clock_val = [100.0]
        wall_val = [1000.0]
        coord = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg, {}, self.running,
            service_managed=True, clock=lambda: clock_val[0], wall_clock=lambda: wall_val[0],
        )
        coord.on_checkin(_release_answer(tag=v2_tag, root_tree=v2_tree, legatus_tree=v2_leg, epoch=2, min_protocol=2))

        async def drive():
            await coord.tick()
            if coord._stage_future is not None:
                await coord._stage_future
            await coord.tick()
            await coord.tick()
            return coord.snapshot()

        with patch.object(auto_upgrade, "spawn_detached_switcher") as spawner:
            snap = asyncio.run(drive())
        spawner.assert_not_called()
        self.assertEqual(snap["status"], "staged")
        self.assertEqual(snap["blocker"], "stage_only")
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], self.v1_tag)

    def test_fetch_false_backoff_and_wrong_local_tag_never_overwritten(self):
        v2_tag = "live-20261213-2"
        v2_tree, v2_leg = self._commit_tag(self.builder, v2_tag, version_label="v2", proto="2")
        _git(self.builder, "push", "-q", "origin", f"refs/tags/{v2_tag}")

        # fetch=False with tag absent locally -> transient + backoff, NO blocked target.
        cfg_nofetch = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(self.clone), "fetch": False}})
        t_v2 = {"target_tag": v2_tag, "root_tree": v2_tree, "legatus_tree": v2_leg,
                "legatus_epoch": 2, "seat_epoch": 1, "min_protocol": 1, "required": False}
        self.assertEqual(auto_upgrade.prepare_target(self.state, cfg_nofetch, t_v2, self.running),
                         ("transient", "tag_not_local", None))

        # Local tag pointing to wrong tree must trip blocked WITHOUT overwriting local tag.
        _git(self.clone, "tag", "live-20261213-wrong", f"refs/tags/{self.v1_tag}")
        before_wrong = _git(self.clone, "rev-parse", "refs/tags/live-20261213-wrong^{tree}")
        cfg_fetch = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(self.clone), "fetch": True}})
        t_wrong = dict(t_v2, target_tag="live-20261213-wrong")
        kind, reason, _ = auto_upgrade.prepare_target(self.state, cfg_fetch, t_wrong, self.running)
        self.assertEqual((kind, reason), ("blocked", "local_tag_tree_mismatch"))
        self.assertEqual(_git(self.clone, "rev-parse", "refs/tags/live-20261213-wrong^{tree}"), before_wrong)

        # Protocol lower than min_protocol -> blocked.
        _git(self.clone, "fetch", "--no-tags", "origin", f"refs/tags/{v2_tag}:refs/tags/{v2_tag}")
        t_bad_proto = dict(t_v2, min_protocol=9)
        self.assertEqual(auto_upgrade.prepare_target(self.state, cfg_fetch, t_bad_proto, self.running),
                         ("blocked", "protocol_floor_mismatch", None))

        # manage.lock contention -> transient, not blocked.
        with host.exclusive(self.state / "manage.lock"):
            self.assertEqual(auto_upgrade.prepare_target(self.state, cfg_nofetch, t_v2, self.running),
                             ("transient", "manage_lock_busy", None))

    def test_coordinator_transient_fetch_exponential_backoff(self):
        cfg = config.auto_upgrade_config({"auto_upgrade": {
            "enabled": True,
            "source": str(self.clone),
            "fetch": False,
            "check_interval_seconds": 300,
            "max_backoff_seconds": 900,
        }})
        now_m = [10.0]
        now_w = [1000.0]
        coord = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg, {}, self.running,
            service_managed=True, clock=lambda: now_m[0], wall_clock=lambda: now_w[0],
        )
        coord.on_checkin(_release_answer(tag="live-20261213-missing", epoch=9))

        async def run_ticks():
            # Tick 1 launches prepare_target; await the executor future, then finalize it on Tick 2.
            await coord.tick()
            fut = coord._stage_future
            self.assertIsNotNone(fut)
            await fut
            await coord.tick()
            st = auto_upgrade.load_state(self.state)
            self.assertEqual(st["fetch_backoff"]["failures"], 1)
            self.assertAlmostEqual(st["fetch_backoff"]["next_attempt_at"], 1300.0)
            self.assertEqual(st["blocked_targets"], {})
            self.assertFalse(st["paused"])
            # Before next_attempt_at, tick stays in backoff and starts no new future.
            now_w[0] = 1200.0
            await coord.tick()
            self.assertIsNone(coord._stage_future)
            self.assertEqual(coord.snapshot()["status"], "backoff:tag_not_local")

        asyncio.run(run_ticks())


class IdleBarrierAndClaimPauseTests(Isolated, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.definition["sessions"] = [
            {"handle": "alpha", "provider": "agy", "workspace": str(self.workspace)},
            {"handle": "beta", "provider": "agy", "workspace": str(self.workspace)},
        ]
        self.save_config()

    def test_session_and_host_idle_blockers(self):
        async def exercise():
            stop = asyncio.Event()
            _, rows = config.load()
            alpha = _make_fake_session_worker(rows["alpha"], stop, self.state, "alpha")
            beta = _make_fake_session_worker(rows["beta"], stop, self.state, "beta")
            sessions = {"alpha": alpha, "beta": beta}
            alpha.save(phase="idle")
            beta.save(phase="idle")
            self.assertIsNone(auto_upgrade.host_idle_blocker(self.state, sessions))

            # Offline / board unavailable / incompatible without recovery still count as idle.
            for ok_phase in ("offline", "board unavailable", "incompatible"):
                alpha.save(phase=ok_phase)
                self.assertIsNone(auto_upgrade.host_idle_blocker(self.state, sessions))
            alpha.save(phase="idle")

            # Active/working/steer/recovery/outbox/locks/canaries all block.
            checks = [
                (lambda: setattr(alpha, "active_mid", 10), lambda: setattr(alpha, "active_mid", None), "alpha:active_turn"),
                (lambda: setattr(alpha, "active_batch_ids", [10]), lambda: setattr(alpha, "active_batch_ids", []), "alpha:active_turn"),
                (lambda: setattr(alpha, "turn_active", True), lambda: setattr(alpha, "turn_active", False), "alpha:active_turn"),
                (lambda: alpha.save(phase="working"), lambda: alpha.save(phase="idle"), "alpha:phase_working"),
                (lambda: setattr(alpha, "_steer_keep_busy", True), lambda: setattr(alpha, "_steer_keep_busy", False), "alpha:steer_busy"),
                (lambda: setattr(alpha, "_in_prepare_claim", True), lambda: setattr(alpha, "_in_prepare_claim", False), "alpha:prepare_claim"),
                (lambda: setattr(alpha, "_claim_in_flight", True), lambda: setattr(alpha, "_claim_in_flight", False), "alpha:claim_in_flight"),
                (lambda: setattr(alpha, "selection_pending", True), lambda: setattr(alpha, "selection_pending", False), "alpha:model_switch"),
                (lambda: setattr(alpha.compaction, "running", True), lambda: setattr(alpha.compaction, "running", False), "alpha:compaction_busy"),
                (lambda: alpha.close_after_working.update({11: True}), lambda: alpha.close_after_working.clear(), "alpha:progress_in_flight"),
                (lambda: setattr(alpha, "_attachment_transfer_in_flight", True), lambda: setattr(alpha, "_attachment_transfer_in_flight", False), "alpha:attachment_transfer"),
                (lambda: setattr(alpha, "_memory_sync_in_flight", True), lambda: setattr(alpha, "_memory_sync_in_flight", False), "alpha:memory_sync"),
                (lambda: alpha._recovered_hooks.append({"id": 1}), lambda: alpha._recovered_hooks.clear(), "alpha:pending_recovery"),
                (
                    lambda: (alpha.cfg.__setitem__("report_local_activity", True),
                             setattr(alpha.adapter, "local_activity", lambda: {"kind": "busy", "summary": "Busy", "since": 1.0})),
                    lambda: (alpha.cfg.__setitem__("report_local_activity", False),
                             delattr(alpha.adapter, "local_activity")),
                    "alpha:local_activity",
                ),
            ]
            for setup_fn, clear_fn, expected in checks:
                setup_fn()
                try:
                    self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), expected)
                finally:
                    clear_fn()

            # Usage outbox pending blocks even if features.usage_ledger is currently off.
            alpha._usage_ledger_on = True
            alpha.usage_outbox.add("t1", [{"model": "m", "input_tokens": 1}], message_id=1)
            self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), "alpha:usage_outbox_pending")
            alpha._usage_ledger_on = False
            self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), "alpha:usage_outbox_pending")
            alpha.usage_outbox.path.unlink(missing_ok=True)

            # Open canary & locks block.
            cdir = self.state / "canaries"
            cdir.mkdir()
            cfile = cdir / "c1.json"
            cfile.write_text(json.dumps({"open": True}), encoding="utf-8")
            self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), "canary_open")
            cfile.unlink()
            with host.exclusive(self.state / "canary.lock"):
                self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), "canary_lock_busy")
            with host.exclusive(self.state / "manage.lock"):
                self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), "manage_lock_busy")

            # Restart / drain block.
            alpha.restart_requested.set()
            self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), "alpha:restarting")
            alpha.restart_requested.clear()
            stop.set()
            self.assertEqual(auto_upgrade.host_idle_blocker(self.state, sessions), "alpha:draining")

        asyncio.run(exercise())

    def test_step_pauses_claims_and_multisession_race_disarms_immediately(self):
        src = self.root / "src"
        src.mkdir()
        config.private_directory(self.state)
        config.private_directory(self.state / "release")
        v2_tag = "live-20261213-2"
        v2_tree, v2_leg = "b" * 40, "c" * 40
        rel_dir = self.state / "release" / v2_tag
        rel_dir.mkdir(parents=True)
        release.write_pointers(self.state, {
            "active": {"tag": "live-20261213-1", "tree": "d" * 40, "legatus_tree": "a" * 40},
            "activation": "act-1",
        })
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "staged": {"tag": v2_tag, "tree": v2_tree, "legatus_tree": v2_leg, "epoch": 2, "staged_at": 100.0},
        })

        async def run_test():
            stop = asyncio.Event()
            pause = asyncio.Event()
            _, rows = config.load()
            alpha = _make_fake_session_worker(rows["alpha"], stop, self.state, "alpha")
            beta = _make_fake_session_worker(rows["beta"], stop, self.state, "beta")
            alpha._claim_paused = pause
            beta._claim_paused = pause
            alpha.save(phase="idle")
            beta.save(phase="idle")

            # Step must refuse claiming while claim_paused is set.
            pause.set()
            with patch.object(alpha, "ready_for_turn", return_value=True), \
                 patch.object(alpha.client, "claim") as claim_fn:
                self.assertFalse(await alpha.step(once=False))
            claim_fn.assert_not_called()
            pause.clear()

            # Required release shortens quiet window to min(quiet_seconds, 120), plus jitter, without bypassing barrier.
            cfg = config.auto_upgrade_config({"auto_upgrade": {
                "enabled": True, "source": str(src), "quiet_seconds": 600, "jitter_seconds": 10,
            }})
            now_m = [0.0]
            coord = auto_upgrade.AutoUpgradeCoordinator(
                self.state, self.cfg, cfg, {"alpha": alpha, "beta": beta},
                {"tag": "live-20261213-1", "legatus_tree": "a" * 40, "protocol": 2},
                service_managed=True, claim_paused=pause, stop_event=stop,
                clock=lambda: now_m[0], wall_clock=lambda: 1000.0,
            )
            jitter = auto_upgrade.deterministic_jitter(coord._host_id, v2_tag, 10)
            self.assertLessEqual(jitter, 10)
            self.assertEqual(jitter, auto_upgrade.deterministic_jitter(coord._host_id, v2_tag, 10))
            coord.on_checkin(_release_answer(tag=v2_tag, root_tree=v2_tree, legatus_tree=v2_leg, epoch=2, required=True))

            with patch.object(service, "service_owns_pid", return_value=(True, "org.lyra.legatus")), \
                 patch.object(auto_upgrade, "spawn_detached_switcher", return_value=(True, "helper")) as spawner:
                # 1) Start quiet timer at 0.0 -> still quiet_window before 120 + jitter.
                await coord.tick()
                self.assertEqual(coord.snapshot()["status"], "quiet_window")
                self.assertFalse(pause.is_set())
                now_m[0] = 119.0 + jitter
                await coord.tick()
                self.assertEqual(coord.snapshot()["status"], "quiet_window")

                # 2) Pass quiet barrier while alpha still has _claim_in_flight -> pauses claim & drains.
                alpha._claim_in_flight = True
                now_m[0] = 121.0 + jitter
                await coord.tick()
                self.assertTrue(pause.is_set())
                self.assertEqual(coord.snapshot()["status"], "draining_claim")
                spawner.assert_not_called()

                # 3) CRITICAL RACE CHECK: beta turns active BEFORE alpha's claim returns -> must disarm immediately!
                beta.active_mid = 888
                now_m[0] += 0.5
                await coord.tick()
                self.assertFalse(pause.is_set())
                self.assertEqual(coord.snapshot()["status"], "waiting_idle:beta:active_turn")
                spawner.assert_not_called()

                # 4) Idle again -> quiet restarts; also verify 5s claim_poll_timeout.
                alpha._claim_in_flight = False
                beta.active_mid = None
                await coord.tick()  # resets quiet start at now_m
                now_m[0] += 121.0 + jitter
                alpha._claim_in_flight = True
                await coord.tick()
                self.assertTrue(pause.is_set())
                now_m[0] += auto_upgrade.CLAIM_INFLIGHT_WAIT_SECONDS + 0.5
                await coord.tick()
                self.assertFalse(pause.is_set())
                self.assertEqual(coord.snapshot()["blocker"], "claim_poll_timeout")

                # 5) Clean handoff spawns detached switcher once, and 30s safety timer clears pause if host stays alive.
                alpha._claim_in_flight = False
                await coord.tick()
                now_m[0] += 121.0 + jitter
                await coord.tick()
                self.assertTrue(pause.is_set())
                self.assertEqual(coord.snapshot()["status"], "switching")
                spawner.assert_called_once()
                # Switching state does not re-spawn on subsequent ticks.
                now_m[0] += 2.0
                await coord.tick()
                spawner.assert_called_once()
                now_m[0] += auto_upgrade.CLAIM_PAUSE_SAFETY_SECONDS + 1.0
                await coord.tick()
                self.assertFalse(pause.is_set())
                self.assertEqual(coord.snapshot()["blocker"], "safety_timeout")

        asyncio.run(run_test())


    def test_claim_pause_lifecycle_helper_lock_supersede_and_authorization(self):
        src = self.root / "src"
        src.mkdir()
        config.private_directory(self.state)
        config.private_directory(self.state / "release")
        v2_tag, v2_tree, v2_leg = "live-20261213-2", "b" * 40, "c" * 40
        v3_tag, v3_tree, v3_leg = "live-20261213-3", "e" * 40, "f" * 40
        (self.state / "release" / v2_tag).mkdir(parents=True)
        release.write_pointers(self.state, {
            "active": {"tag": "live-20261213-1", "tree": "d" * 40, "legatus_tree": "a" * 40},
            "activation": "act-1",
        })
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "staged": {"tag": v2_tag, "tree": v2_tree, "legatus_tree": v2_leg, "epoch": 2, "staged_at": 100.0},
        })

        async def run_cases():
            stop = asyncio.Event()
            pause = asyncio.Event()
            now_m = [0.0]
            now_w = [1000.0]
            _, rows = config.load()
            alpha = _make_fake_session_worker(rows["alpha"], stop, self.state, "alpha")
            alpha.save(phase="idle")
            cfg = config.auto_upgrade_config({"auto_upgrade": {
                "enabled": True, "source": str(src), "quiet_seconds": 30, "jitter_seconds": 0, "fetch": False,
            }})
            coord = auto_upgrade.AutoUpgradeCoordinator(
                self.state, self.cfg, cfg, {"alpha": alpha},
                {"tag": "live-20261213-1", "legatus_tree": "a" * 40, "protocol": 2},
                service_managed=True, claim_paused=pause, stop_event=stop,
                clock=lambda: now_m[0], wall_clock=lambda: now_w[0],
            )
            coord._serving = {"activation": "act-1", "tree": "d" * 40, "pid": os.getpid()}
            coord.on_checkin(_release_answer(tag=v2_tag, root_tree=v2_tree, legatus_tree=v2_leg, epoch=2))

            with patch.object(service, "service_owns_pid", return_value=(True, "org.lyra.legatus")), \
                 patch.object(auto_upgrade, "spawn_detached_switcher", return_value=(True, "helper")) as spawner:
                await coord.tick()
                now_m[0] = 31.0
                await coord.tick()
                self.assertTrue(pause.is_set())
                self.assertEqual(coord.snapshot()["status"], "switching")
                tok = coord.snapshot()["switch_token"]
                self.assertTrue(tok)
                self.assertEqual(spawner.call_args.kwargs["expected_activation"], "act-1")
                self.assertEqual(spawner.call_args.kwargs["switch_token"], tok)

                # Helper acquiring manage.lock during "switching" must NOT reopen claims!
                with host.exclusive(self.state / "manage.lock"):
                    now_m[0] = 33.0
                    await coord.tick()
                    self.assertTrue(pause.is_set())
                    self.assertEqual(coord.snapshot()["status"], "switching")

                # 30s ceiling fires even if target is in fetch_backoff after supersede during drain.
                coord._release_claim_pause()
                now_m[0] = 40.0
                await coord.tick()
                now_m[0] = 71.0
                alpha._claim_in_flight = True
                await coord.tick()
                self.assertEqual(coord.snapshot()["status"], "draining_claim")
                self.assertTrue(pause.is_set())
                # Supersede target to unstaged v3 during draining_claim -> immediately disarms claims!
                coord.on_checkin(_release_answer(tag=v3_tag, root_tree=v3_tree, legatus_tree=v3_leg, epoch=3))
                await coord.tick()
                self.assertFalse(pause.is_set())
                self.assertEqual(coord.snapshot()["status"], "staging")
                if coord._stage_future is not None:
                    await coord._stage_future
                await coord.tick()
                self.assertEqual(coord.snapshot()["status"], "backoff:tag_not_local")

                # Force-arm pause while stuck in fetch_backoff -> 30s ceiling still clears after 30s (< 44s).
                pause.set()
                coord._claim_paused_at = now_m[0]
                now_m[0] += auto_upgrade.CLAIM_PAUSE_SAFETY_SECONDS + 14.0
                await coord.tick()
                self.assertFalse(pause.is_set())
                self.assertEqual(coord.snapshot()["blocker"], "safety_timeout")

        asyncio.run(run_cases())

        # Helper authorization revalidation under real manage.lock aborts without mutating pointers or blocking target.
        shutil.rmtree(self.state / "release" / v2_tag)
        (self.state / "release" / "active.json").unlink()
        repo = self.root / "auth-repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _stage_full_sources(repo)
        (repo / "connectors" / "legatus" / "RELEASE_PROTOCOL").write_text("2\n", encoding="utf-8")
        marker = repo / "connectors/legatus/scripts/legatuslib/__init__.py"
        base_init = marker.read_text(encoding="utf-8")
        marker.write_text(base_init + '# v1\n', encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "v1")
        _git(repo, "tag", "live-20261213-1")
        v1_tree = _git(repo, "rev-parse", "refs/tags/live-20261213-1^{tree}")
        marker.write_text(base_init + '# v2\n', encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "v2")
        _git(repo, "tag", v2_tag)
        rtree = _git(repo, "rev-parse", f"refs/tags/{v2_tag}^{{tree}}")
        ltree = _git(repo, "rev-parse", f"refs/tags/{v2_tag}:connectors/legatus")
        self.cli("install", "--from", str(repo), "--tag", "live-20261213-1", "--tree", v1_tree)
        base_pointers = release.read_pointers(self.state)
        act1 = base_pointers["activation"]
        base_live = {
            "ok": True, "status": "switching", "claim_paused": True,
            "switch_target": f"{v2_tag}:{rtree}", "switch_token": "tok-good",
            "running_activation": act1, "idle_blocker": None,
        }
        for mutate, exc_type, regex in (
            (lambda: ("act-stale", "tok-good", base_live), ValueError, "activation changed"),
            (lambda: (act1, "tok-wrong", base_live), auto_upgrade._SwitchAborted, "authorization token"),
            (lambda: (act1, "tok-good", {**base_live, "status": "staged"}), auto_upgrade._SwitchAborted, "cancelled"),
            (lambda: (act1, "tok-good", {**base_live, "idle_blocker": "alpha:active_turn"}), auto_upgrade._SwitchAborted, "became busy"),
        ):
            exp_act, tok, live_reply = mutate()
            with patch.object(host, "request", return_value=live_reply), \
                 patch.object(release, "finish_restart") as fin, \
                 patch.object(release, "write_pointers", wraps=release.write_pointers) as wp, \
                 patch.object(release, "exclusive", wraps=release.exclusive) as excl:
                with self.assertRaisesRegex(exc_type, regex):
                    auto_upgrade.apply_auto_upgrade(
                        state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                        tag=v2_tag, root_tree=rtree, legatus_tree=ltree, epoch=2,
                        expected_activation=exp_act, switch_token=tok,
                    )
                wp.assert_not_called()
                fin.assert_not_called()
                self.assertEqual(excl.call_count, 1)

        release.write_pointers(self.state, {
            **base_pointers, "before_restart": base_pointers, "rolling_back": False, "was_serving": False,
        })
        try:
            with patch.object(host, "request", return_value=base_live), \
                 patch.object(release, "finish_restart") as fin, \
                 patch.object(release, "write_pointers", wraps=release.write_pointers) as wp, \
                 patch.object(release, "exclusive", wraps=release.exclusive) as excl:
                with self.assertRaisesRegex(ValueError, "active release restart already in progress"):
                    auto_upgrade.apply_auto_upgrade(
                        state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                        tag=v2_tag, root_tree=rtree, legatus_tree=ltree, epoch=2,
                        expected_activation=act1, switch_token="tok-good",
                    )
                wp.assert_not_called()
                fin.assert_not_called()
                self.assertEqual(excl.call_count, 1)
        finally:
            release.write_pointers(self.state, base_pointers)

        st = auto_upgrade.load_state(self.state)
        self.assertIsNone(st["upgrade_attempt"])
        self.assertEqual(st["blocked_targets"], {})
        self.assertEqual(st["consecutive_failures"], 0)

    def test_real_control_socket_switch_authorization_and_attempt_ownership(self):
        config.private_directory(self.state)
        config.private_directory(self.state / "release")
        repo = self.root / "sock-repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _stage_full_sources(repo)
        (repo / "connectors" / "legatus" / "RELEASE_PROTOCOL").write_text("2\n", encoding="utf-8")
        marker = repo / "connectors/legatus/scripts/legatuslib/__init__.py"
        base_init = marker.read_text(encoding="utf-8")

        def make_tag(tag, suffix):
            marker.write_text(f"{base_init}# {suffix}\n", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", tag)
            _git(repo, "tag", tag)
            return _git(repo, "rev-parse", f"refs/tags/{tag}^{{tree}}"), _git(repo, "rev-parse", f"refs/tags/{tag}:connectors/legatus")

        v1_tree, v1_leg = make_tag("live-20261213-1", "v1")
        v2_tree, v2_leg = make_tag("live-20261213-2", "v2")
        v3_tree, v3_leg = make_tag("live-20261213-3", "v3")
        self.cli("install", "--from", str(repo), "--tag", "live-20261213-1", "--tree", v1_tree)
        release.stage(repo, "live-20261213-2", v2_tree, self.state / "release")

        async def run_socket_cases():
            stop = asyncio.Event()
            pause = asyncio.Event()
            now_m = [0.0]
            now_w = [1000.0]
            _, rows = config.load()
            alpha = _make_fake_session_worker(rows["alpha"], stop, self.state, "alpha")
            alpha.save(phase="idle")
            cfg = config.auto_upgrade_config({"auto_upgrade": {
                "enabled": True, "source": str(repo), "quiet_seconds": 30, "jitter_seconds": 0, "fetch": False,
            }})
            coord = auto_upgrade.AutoUpgradeCoordinator(
                self.state, self.cfg, cfg, {"alpha": alpha},
                {"tag": "live-20261213-1", "legatus_tree": v1_leg, "protocol": 2},
                service_managed=True, claim_paused=pause, stop_event=stop,
                clock=lambda: now_m[0], wall_clock=lambda: now_w[0],
            )
            base_act = release.read_pointers(self.state)["activation"]
            coord._serving = {"activation": base_act, "tree": v1_tree, "pid": os.getpid()}
            token = secrets.token_urlsafe(32) if os.name == "nt" else ""
            ctl_path = self.state / ("control.json" if os.name == "nt" else "control.sock")

            async def handle_ctl(reader, writer):
                try:
                    line = await asyncio.wait_for(reader.readline(), timeout=2)
                    data = json.loads(line)
                    if isinstance(data, dict) and hmac.compare_digest(str(data.get("token", "")), token) and data.get("command") == "auto-upgrade":
                        payload = {"ok": True, **coord.snapshot()}
                    else:
                        payload = {"ok": False}
                    writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                    await writer.drain()
                finally:
                    writer.close()

            if os.name == "nt":
                server = await asyncio.start_server(handle_ctl, "127.0.0.1", 0, limit=4096)
                endpoint = {"port": server.sockets[0].getsockname()[1], "token": token}
                store.atomic_write_bytes(ctl_path, json.dumps(endpoint).encode("utf-8"), private_acl=True)
            else:
                ctl_path.unlink(missing_ok=True)
                server = await asyncio.start_unix_server(handle_ctl, str(ctl_path), limit=4096)
                ctl_path.chmod(0o600)

            try:
                async def arm_window():
                    if coord._stage_future is not None:
                        await coord._stage_future
                        coord._stage_future = None
                        coord._stage_target = None
                    coord._last_prepare_mono = None
                    pause.clear()
                    coord._release_claim_pause()
                    auto_upgrade.save_state(self.state, {
                        **auto_upgrade.default_state(),
                        "staged": {"tag": "live-20261213-2", "tree": v2_tree, "legatus_tree": v2_leg, "epoch": 2, "staged_at": 100.0},
                    })
                    coord.on_checkin(_release_answer(tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2))
                    with patch.object(service, "service_owns_pid", return_value=(True, "org.lyra.legatus")), \
                         patch.object(auto_upgrade, "spawn_detached_switcher", return_value=(True, "helper")):
                        await coord.tick()
                        now_m[0] += 31.0
                        await coord.tick()
                    snap = coord.snapshot()
                    self.assertTrue(snap["switch_authorized"])
                    return snap["switch_token"]

                # 1. Target superseded while manage.lock is held -> real socket denies immediately and tick releases pause.
                tok = await arm_window()
                coord.on_checkin(_release_answer(tag="live-20261213-3", root_tree=v3_tree, legatus_tree=v3_leg, epoch=3))
                with patch.object(release, "restart_service") as rst:
                    with self.assertRaisesRegex(auto_upgrade._SwitchAborted, "target_superseded|superseded"):
                        await asyncio.to_thread(
                            auto_upgrade.apply_auto_upgrade,
                            state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                            tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                            expected_activation=base_act, switch_token=tok,
                        )
                    rst.assert_not_called()
                with host.exclusive(self.state / "manage.lock"):
                    await coord.tick()
                self.assertFalse(pause.is_set())
                self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-1")
                self.assertEqual(auto_upgrade.load_state(self.state)["blocked_targets"], {})

                # 2. Feature withdrawn without extra tick -> real socket denies immediately and tick releases pause under lock.
                tok = await arm_window()
                coord.on_checkin(_release_answer(tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2, feature=0))
                with patch.object(release, "restart_service") as rst:
                    with self.assertRaisesRegex(auto_upgrade._SwitchAborted, "feature_off"):
                        await asyncio.to_thread(
                            auto_upgrade.apply_auto_upgrade,
                            state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                            tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                            expected_activation=base_act, switch_token=tok,
                        )
                    rst.assert_not_called()
                with host.exclusive(self.state / "manage.lock"):
                    await coord.tick()
                self.assertFalse(pause.is_set())
                self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-1")
                self.assertEqual(auto_upgrade.load_state(self.state)["blocked_targets"], {})

                # 3. Pause expired without extra tick -> real socket denies via monotonic deadline.
                tok = await arm_window()
                now_m[0] += auto_upgrade.CLAIM_PAUSE_SAFETY_SECONDS + 1.0
                with patch.object(release, "restart_service") as rst:
                    with self.assertRaisesRegex(auto_upgrade._SwitchAborted, "safety_timeout"):
                        await asyncio.to_thread(
                            auto_upgrade.apply_auto_upgrade,
                            state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                            tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                            expected_activation=base_act, switch_token=tok,
                        )
                    rst.assert_not_called()
                self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-1")
                self.assertEqual(auto_upgrade.load_state(self.state)["blocked_targets"], {})

                # 4. Original target unchanged -> real socket authorizes, release.change restarts once and arms attempt_id.
                tok = await arm_window()
                with patch.object(release, "restart_service") as rst:
                    await asyncio.to_thread(
                        auto_upgrade.apply_auto_upgrade,
                        state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                        tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                        expected_activation=base_act, switch_token=tok,
                    )
                    rst.assert_called_once()
                self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-2")
                armed_state = auto_upgrade.load_state(self.state)
                self.assertTrue(armed_state["upgrade_attempt"]["attempt_id"])
                self.assertEqual(armed_state["upgrade_attempt"]["tag"], "live-20261213-2")

                # Finding 2: aborted second helper MUST NOT erase existing same-target probation attempt (with or without attempt_id).
                v1_pin = release.verify_at(self.state / "release" / "live-20261213-1",
                                           json.loads((self.state / "release" / "live-20261213-1" / "pin.json").read_text(encoding="utf-8")))
                release.write_pointers(self.state, {"active": v1_pin, "previous": None, "activation": "act-live"})
                for sample_attempt in (
                    {
                        "attempt_id": "owner-attempt-1",
                        "tag": "live-20261213-2",
                        "root_tree": v2_tree,
                        "legatus_tree": v2_leg,
                        "epoch": 2,
                        "boot_count": 1,
                        "started_at": 100.0,
                        "checked_in": False,
                    },
                    {
                        "tag": "live-20261213-2",
                        "root_tree": v2_tree,
                        "legatus_tree": v2_leg,
                        "epoch": 2,
                        "boot_count": 1,
                        "started_at": 100.0,
                        "checked_in": False,
                    },
                ):
                    auto_upgrade.save_state(self.state, {**auto_upgrade.default_state(), "upgrade_attempt": dict(sample_attempt)})
                    with host.exclusive(self.state / "manage.lock"):
                        with self.assertRaisesRegex(ValueError, "already holds the lock"):
                            await asyncio.to_thread(
                                auto_upgrade.apply_auto_upgrade,
                                state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                                tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                                expected_activation="act-live", switch_token="tok-any",
                            )
                    self.assertEqual(auto_upgrade.load_state(self.state)["upgrade_attempt"], sample_attempt)

                    with self.assertRaises(auto_upgrade._SwitchAborted):
                        await asyncio.to_thread(
                            auto_upgrade.apply_auto_upgrade,
                            state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                            tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                            expected_activation="act-live", switch_token="tok-wrong",
                        )
                    self.assertEqual(auto_upgrade.load_state(self.state)["upgrade_attempt"], sample_attempt)

                    with self.assertRaisesRegex(ValueError, "activation changed"):
                        await asyncio.to_thread(
                            auto_upgrade.apply_auto_upgrade,
                            state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                            tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                            expected_activation="act-stale", switch_token="tok-any",
                        )
                    self.assertEqual(auto_upgrade.load_state(self.state)["upgrade_attempt"], sample_attempt)

                id_attempt = {
                    "attempt_id": "owner-attempt-1",
                    "tag": "live-20261213-2",
                    "root_tree": v2_tree,
                    "legatus_tree": v2_leg,
                    "epoch": 2,
                    "boot_count": 1,
                    "started_at": 100.0,
                    "checked_in": False,
                }
                auto_upgrade.save_state(self.state, {**auto_upgrade.default_state(), "upgrade_attempt": dict(id_attempt)})
                with patch.object(release, "stage", side_effect=RuntimeError("boom")):
                    with self.assertRaises(RuntimeError):
                        await asyncio.to_thread(
                            auto_upgrade.apply_auto_upgrade,
                            state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                            tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                            expected_activation="act-live", switch_token="tok-any",
                        )
                after_err = auto_upgrade.load_state(self.state)
                self.assertEqual(after_err["upgrade_attempt"], id_attempt)
                self.assertEqual(after_err["blocked_targets"], {})
            finally:
                if coord._stage_future is not None:
                    await coord._stage_future
                server.close()
                await server.wait_closed()
                ctl_path.unlink(missing_ok=True)

        asyncio.run(run_socket_cases())


class ServiceOwnershipAndHelpersTests(Isolated, unittest.TestCase):
    def test_linux_helper_runs_as_caller_with_explicit_target_scope(self):
        target = _release_answer()["legatus_release"]
        name = "lyra-legatus-alt.service"
        cfg = config.auto_upgrade_config({"auto_upgrade": {"source": str(self.root)}})
        with patch("sys.platform", "linux"), patch.object(os, "geteuid", create=True) as uid, \
                patch.object(shutil, "which", return_value="/usr/bin/systemd-run"), \
                patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0)) as run:
            for scope, caller, manager in (("user", 0, ["--user"]), ("system", 1001, ["--user"]), ("system", 0, [])):
                uid.return_value = caller
                cfg["systemd_scope"] = scope
                ok, unit = auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg, target, service_name=name)
                self.assertTrue(ok)
                argv = run.call_args.args[0]
                start = argv.index("--") + 1
                self.assertEqual(argv[:start], ["systemd-run", *manager, f"--unit={unit}", "--collect", "--"])
                self.assertEqual(argv[start], sys.executable)
                self.assertEqual(argv[argv.index("--systemd-scope") + 1], scope)
                self.assertEqual(argv[argv.index("--service-name") + 1], name)
                self.assertNotIn("sudo", argv)
            run.return_value = subprocess.CompletedProcess([], 1)
            self.assertEqual(auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg, target),
                             (False, "systemd_run_failed"))

    def test_system_scope_coordinator_forwards_to_both_service_checks_and_helper(self):
        cfg = config.auto_upgrade_config({"auto_upgrade": {
            "source": str(self.root), "enabled": True, "systemd_scope": "system", "service_name": "alt.service",
        }})
        coord = auto_upgrade.AutoUpgradeCoordinator(self.state, self.cfg, cfg, {}, {}, service_managed=True)
        target = _release_answer()["legatus_release"]

        async def drive():
            await coord._check_service_owns_pid(1)
            await coord._check_service_owns_pid(2, force=True)
            await coord._spawn_switcher(target, "key", {"activation": "before"})

        with patch.object(service, "service_owns_pid", return_value=(True, "alt.service")) as owns, \
                patch.object(auto_upgrade, "spawn_detached_switcher", return_value=(True, "helper")) as spawn, \
                patch.object(service, "systemd_warnings", side_effect=AssertionError("no probes in live snapshots")):
            asyncio.run(drive())
            coord.snapshot()
        self.assertEqual(owns.call_count, 2)
        spawn.assert_called_once()
        for c in owns.call_args_list + spawn.call_args_list:
            self.assertEqual((c.kwargs["service_name"], c.kwargs["systemd_scope"]), ("alt.service", "system"))

    def test_system_diagnostics_are_read_only_and_never_restart(self):
        raw = {"enabled": True, "source": str(self.root), "systemd_scope": "system", "service_name": "alt.service"}
        self.definition["auto_upgrade"] = raw
        self.save_config()
        with patch("sys.platform", "linux"), patch.object(os, "geteuid", return_value=1001, create=True) as uid, \
                patch.object(shutil, "which", return_value=None) as which, \
                patch.object(auto_upgrade, "_run_git", return_value=subprocess.CompletedProcess([], 0)), \
                patch.object(service, "execute") as run, patch.object(host, "request", return_value=None):
            def doctor():
                return auto_upgrade.doctor_check(self.state, self.definition)[2]

            missing = " ".join(doctor())
            self.assertIn("systemd-run", missing)
            self.assertIn("systemctl", missing)
            run.assert_not_called()
            which.side_effect = lambda cmd: "/usr/bin/" + cmd
            run.return_value = subprocess.CompletedProcess([], 1)
            warnings = doctor()
            self.assertIn("sudo", warnings[0])
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(legatus.main(["upgrade", "--status"]), 0)
            parsed = json.loads(out.getvalue())
            self.assertEqual(parsed["systemd_scope"], "system")
            self.assertEqual(parsed["warnings"], warnings)
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertEqual(doctor(), [])
            for failure in (FileNotFoundError(), subprocess.TimeoutExpired("sudo", 10)):
                run.side_effect = failure
                self.assertIn("sudo", doctor()[0])
            self.assertEqual(run.call_count, 5)
            for c in run.call_args_list:
                self.assertEqual(c.args[0], ["sudo", "-n", "-k", "-l", "--", "systemctl", "restart", "--", "alt.service"])
            run.reset_mock()
            uid.return_value = 0
            self.assertEqual(doctor(), [])
            uid.return_value = 1001
            raw["restart_mode"] = "stage_only"
            self.assertEqual(doctor(), [])
            raw["restart_mode"] = "service"
            for platform in ("darwin", "win32"):
                with patch("sys.platform", platform):
                    self.assertEqual(doctor(), [])
            run.assert_not_called()
        self.assertFalse(auto_upgrade.state_path(self.state).exists())

    def test_cross_platform_service_owns_pid_checks(self):
        # Linux handles reversed MainPID / ActiveState key-value output.
        ok_linux = subprocess.CompletedProcess([], 0, b"MainPID=5150\nActiveState=active\n", b"")
        with patch("sys.platform", "linux"), patch.object(service, "execute", return_value=ok_linux) as ex:
            self.assertEqual(service.service_owns_pid(5150, service_name="lyra-alt.service"), (True, "lyra-alt.service"))
            self.assertNotIn("--value", ex.call_args.args[0])
        mismatch_linux = subprocess.CompletedProcess([], 0, b"ActiveState=active\nMainPID=99\n", b"")
        with patch("sys.platform", "linux"), patch.object(service, "execute", return_value=mismatch_linux):
            self.assertEqual(service.service_owns_pid(5150), (False, "service_pid_mismatch"))

        # macOS parses only depth-1 state and pid.
        mac_out = (
            "gui/501/org.lyra.legatus = {\n"
            "\tcoalition = {\n"
            "\t\tstate = unknown\n"
            "\t\tpid = 1\n"
            "\t}\n"
            "\tstate = running\n"
            "\tpid = 777\n"
            "}\n"
        ).encode()
        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
             patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0, mac_out, b"")):
            self.assertEqual(service.service_owns_pid(777), (True, "org.lyra.legatus"))
            self.assertEqual(service.service_owns_pid(778), (False, "service_pid_mismatch"))

        # Windows validates structured JSON ownership, exact paths, SID, and Schedule ancestor.
        root_s = r"C:\lyra\state"
        cfg_s = r"C:\lyra\host.json"
        script_s = root_s + r"\legatus.py"
        good_args = subprocess.list2cmdline(["-B", script_s, "run", "--service-paths", root_s, cfg_s])
        good_cmd = subprocess.list2cmdline([r"C:\Python311\pythonw.exe", "-B", script_s, "run", "--service-paths", root_s, cfg_s])
        sid = "S-1-5-21-9"

        def win_payload(**overrides):
            base = {
                "state": "Running",
                "user_id": sid,
                "task_exe": r"C:\Python311\pythonw.exe",
                "task_args": good_args,
                "proc_cmd": good_cmd,
                "owner_sid": sid,
                "sched_pid": 400,
                "parent_pid": 400,
                "parent_name": "svchost.exe",
                "grandparent_pid": 1,
            }
            base.update(overrides)
            return subprocess.CompletedProcess([], 0, json.dumps(base).encode(), b"")

        sibling_args = subprocess.list2cmdline(["-B", r"C:\lyra\state-2\legatus.py", "run", "--service-paths", r"C:\lyra\state-2", cfg_s + ".alt"])
        sibling_cmd = subprocess.list2cmdline([r"C:\Python311\pythonw.exe", "-B", r"C:\lyra\state-2\legatus.py", "run", "--service-paths", r"C:\lyra\state-2", cfg_s + ".alt"])
        quoted_space_args = subprocess.list2cmdline(["-B", script_s, "run", "--service-paths", root_s + "/", cfg_s])
        dup_paths_cmd = subprocess.list2cmdline([r"C:\Python311\pythonw.exe", "-B", script_s, "run", "--service-paths", root_s, cfg_s, "--service-paths", r"C:\other", cfg_s])

        with patch("sys.platform", "win32"), patch.object(service, "windows_name", return_value=("Lyra-Legatus-" + sid, sid)):
            with patch.object(service, "execute", return_value=win_payload()):
                self.assertEqual(service.service_owns_pid(101, root=root_s, settings=cfg_s), (True, "Lyra-Legatus-" + sid))
            # Wrapper pyw.exe with grandparent Schedule PID is accepted.
            with patch.object(service, "execute", return_value=win_payload(parent_pid=500, parent_name="pyw.exe", grandparent_pid=400)):
                self.assertEqual(service.service_owns_pid(101, root=root_s, settings=cfg_s), (True, "Lyra-Legatus-" + sid))
            # Trailing slash / mixed case normalizes cleanly.
            with patch.object(service, "execute", return_value=win_payload(task_args=quoted_space_args)):
                self.assertEqual(service.service_owns_pid(101, root=root_s, settings=cfg_s), (True, "Lyra-Legatus-" + sid))
            # Sibling prefix state-2 / host.json.alt MUST fail closed.
            with patch.object(service, "execute", return_value=win_payload(task_args=sibling_args, proc_cmd=sibling_cmd)):
                self.assertEqual(service.service_owns_pid(101, root=root_s, settings=cfg_s), (False, "service_path_mismatch"))
            with patch.object(service, "execute", return_value=win_payload(proc_cmd=sibling_cmd)):
                self.assertEqual(service.service_owns_pid(101, root=root_s, settings=cfg_s), (False, "service_pid_mismatch"))
            # Duplicate conflicting --service-paths, wrong parent PID, wrong SID, or empty proc_cmd MUST fail closed.
            for kwargs in (
                {"proc_cmd": dup_paths_cmd},
                {"proc_cmd": ""},
                {"parent_pid": 999, "grandparent_pid": 888, "parent_name": "powershell.exe"},
                {"owner_sid": "S-1-5-21-9999"},
                {"user_id": "S-1-5-21-9999"},
            ):
                with patch.object(service, "execute", return_value=win_payload(**kwargs)):
                    self.assertEqual(service.service_owns_pid(101, root=root_s, settings=cfg_s), (False, "service_pid_mismatch"))
            # CommandLineToArgvW corner cases with spaces & trailing backslash before closing quote.
            self.assertEqual(
                service._split_windows_cmdline(r'"C:\dir with spaces\\" -B "C:\my root\legatus.py" run'),
                ["C:\\dir with spaces\\", "-B", "C:\\my root\\legatus.py", "run"],
            )

    def test_spawn_and_cleanup_helpers_all_platforms_and_throttle(self):
        src = self.root / "src"
        src.mkdir()
        cfg = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(src), "service_name": "org.lyra.legatus.alt"}})
        target = {"target_tag": "live-20261213-2", "root_tree": "b" * 40, "legatus_tree": "c" * 40, "legatus_epoch": 2}

        # macOS helper spawn creates LaunchAgents dir & 0600 plist, and cleanup deletes it.
        mac_state = {"loaded": True}
        seen = []

        def fake_mac_exec(cmd, check=True, timeout=30):
            seen.append(cmd)
            if cmd == ["launchctl", "print", "gui/501"]:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd == ["launchctl", "print", "gui/501/org.lyra.legatus.alt.upgrade"]:
                return subprocess.CompletedProcess(cmd, 0 if mac_state["loaded"] else 113, b"", b"")
            if cmd == ["launchctl", "bootout", "gui/501/org.lyra.legatus.alt.upgrade"]:
                mac_state["loaded"] = False
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd[:2] == ["launchctl", "bootstrap"]:
                mac_state["loaded"] = True
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            raise AssertionError(f"unexpected launchctl call: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
             patch.object(service, "execute", side_effect=fake_mac_exec):
            ok, detail = auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg, target, service_name="org.lyra.legatus.alt")
            self.assertEqual((ok, detail), (True, "org.lyra.legatus.alt.upgrade"))
            plist_path = self.root / "Library/LaunchAgents/org.lyra.legatus.alt.upgrade.plist"
            self.assertTrue(plist_path.is_file())
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(plist_path.stat().st_mode), 0o600)
            loaded = plistlib.loads(plist_path.read_bytes())
            self.assertIn("_apply-auto-upgrade", loaded["ProgramArguments"])
            self.assertEqual(loaded["Label"], "org.lyra.legatus.alt.upgrade")
            auto_upgrade.cleanup_stale_helpers(self.state, service_name="org.lyra.legatus.alt", force=True)
            self.assertFalse(plist_path.exists())
            self.assertIn(["launchctl", "bootout", "gui/501/org.lyra.legatus.alt.upgrade"], seen)

        # macOS active running helper is NEVER unlinked or booted out!
        running_plist_out = b"gui/501/org.lyra.legatus.alt.upgrade = {\n\tstate = running\n}\n"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        plist_path.write_bytes(b"running-plist")
        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
             patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0, running_plist_out, b"")) as ex:
            self.assertFalse(auto_upgrade.cleanup_stale_helpers(self.state, service_name="org.lyra.legatus.alt", force=True))
            self.assertTrue(plist_path.is_file())
            self.assertEqual([c.args[0] for c in ex.call_args_list], [["launchctl", "print", "gui/501/org.lyra.legatus.alt.upgrade"]])
        plist_path.unlink(missing_ok=True)

        # macOS missing gui/<uid> domain degrades cleanly.
        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
             patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 1, b"", b"")):
            self.assertEqual(auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg, target),
                             (False, "launchd_domain_unavailable"))

        # Linux systemd-run & missing systemd-run.
        with patch("sys.platform", "linux"), patch.object(shutil, "which", return_value="/usr/bin/systemd-run"), \
             patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as ex:
            ok, unit = auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg, target)
            self.assertTrue(ok)
            self.assertTrue(unit.startswith("lyra-legatus-upgrade-"))
            self.assertIn("--collect", ex.call_args.args[0])
        with patch("sys.platform", "linux"), patch.object(shutil, "which", return_value=None):
            self.assertEqual(auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg, target),
                             (False, "systemd_run_unavailable"))

        # Windows scheduled task XML + drain scaling + per-service task name + running-task guard.
        self.definition["drain_seconds"] = 900
        self.save_config()
        xml_bytes = service.windows_upgrade_task_xml(
            ["pythonw.exe", "legatus.py", "_apply-auto-upgrade"], "S-1-5-21-9", execution_limit_seconds=1980,
        )
        root_xml = ET.fromstring(xml_bytes)
        self.assertEqual(root_xml.find(".//{*}LogonType").text, "InteractiveToken")
        self.assertEqual(root_xml.find(".//{*}RunLevel").text, "LeastPrivilege")
        self.assertEqual(root_xml.find(".//{*}ExecutionTimeLimit").text, "PT1980S")
        cfg_default = {**cfg, "service_name": None}
        with patch("sys.platform", "win32"), \
             patch.object(service, "windows_name", return_value=("Lyra-Legatus-S-1-5-21-9", "S-1-5-21-9")), \
             patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0, b"Ready\r\n", b"")) as ex:
            ok, name = auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg_default, target)
            self.assertEqual((ok, name), (True, "Lyra-Legatus-Upgrade-S-1-5-21-9"))
            ok2, name2 = auto_upgrade.spawn_detached_switcher(self.state, self.cfg, cfg, target, service_name="org.lyra.legatus.alt")
            self.assertTrue(ok2)
            self.assertNotEqual(name2, name)
            self.assertTrue(name2.startswith("Lyra-Legatus-Upgrade-S-1-5-21-9-"))
            self.assertTrue(auto_upgrade.cleanup_stale_helpers(self.state, service_name="org.lyra.legatus.alt", force=True))
            cmds = [c.args[0] for c in ex.call_args_list]
            self.assertTrue(any(c[:2] == ["schtasks.exe", "/Create"] and name2 in c for c in cmds))
            self.assertTrue(any(c[:2] == ["schtasks.exe", "/Run"] and name2 in c for c in cmds))
            self.assertTrue(any(c[0] == "powershell.exe" and "Get-ScheduledTask" in c[-1] and name2 in c[-1] for c in cmds))
            self.assertTrue(any(c[:2] == ["schtasks.exe", "/Delete"] and name2 in c for c in cmds))

        # Running Windows helper task is never deleted during startup cleanup (locale-independent .State).
        with patch("sys.platform", "win32"), \
             patch.object(service, "windows_name", return_value=("Lyra-Legatus-S-1-5-21-9", "S-1-5-21-9")), \
             patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0, b"Running\r\n", b"")) as ex:
            self.assertFalse(auto_upgrade.cleanup_stale_helpers(self.state, force=True))
            self.assertEqual(ex.call_args_list[0].args[0][0], "powershell.exe")
            self.assertIn("Get-ScheduledTask", ex.call_args_list[0].args[0][-1])
            self.assertFalse(any(c.args[0][:2] == ["schtasks.exe", "/Delete"] for c in ex.call_args_list))

        # Coordinator degrades to staged when unmanaged or sibling PID mismatches, and caches PID check for 15s.
        config.private_directory(self.state)
        config.private_directory(self.state / "release")
        v2_tag = "live-20261213-2"
        (self.state / "release" / v2_tag).mkdir(parents=True)
        release.write_pointers(self.state, {
            "active": {"tag": "live-20261213-1", "tree": "d" * 40, "legatus_tree": "a" * 40},
            "activation": "act-1",
        })
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "staged": {"tag": v2_tag, "tree": "b" * 40, "legatus_tree": "c" * 40, "epoch": 2, "staged_at": 100.0},
        })
        now_m = [0.0]
        coord = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(src), "quiet_seconds": 30}}),
            {}, {"tag": "live-20261213-1", "legatus_tree": "a" * 40, "protocol": 2},
            service_managed=True, clock=lambda: now_m[0], wall_clock=lambda: 1000.0,
        )
        coord.on_checkin(_release_answer(tag=v2_tag, epoch=2))
        with patch.object(service, "service_owns_pid", return_value=(False, "service_pid_mismatch")) as own_fn:
            async def drive():
                for dt in (0.0, 2.0, 5.0, 16.0):
                    now_m[0] = dt
                    await coord.tick()
            asyncio.run(drive())
        # Called at t=0 (uncached) and t=16 (>=15s elapsed), skipped at t=2 and t=5.
        self.assertEqual(own_fn.call_count, 2)
        self.assertEqual(coord.snapshot()["status"], "staged")
        self.assertEqual(coord.snapshot()["blocker"], "service_pid_mismatch")


class RollbackWatchdogProbationAndCliTests(Isolated, unittest.TestCase):
    def _setup_managed_repo(self):
        repo = self.root / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _stage_full_sources(repo)

        def make_tag(tag, label):
            marker = repo / "connectors" / "legatus" / "scripts" / "legatuslib" / "__init__.py"
            marker.write_text(f'RELEASE_LABEL = "{label}"\n', encoding="utf-8")
            (repo / "connectors" / "legatus" / "RELEASE_PROTOCOL").write_text("2\n", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", tag)
            _git(repo, "tag", tag)
            return _git(repo, "rev-parse", f"refs/tags/{tag}^{{tree}}"), _git(repo, "rev-parse", f"refs/tags/{tag}:connectors/legatus")

        v1_tree, v1_leg = make_tag("live-20261213-1", "v1")
        v2_tree, v2_leg = make_tag("live-20261213-2", "v2")
        v3_tree, v3_leg = make_tag("live-20261213-3", "v3")
        self.cli("install", "--from", str(repo), "--tag", "live-20261213-1", "--tree", v1_tree)
        rel_dir = self.state / "release"
        p2 = release.stage(repo, "live-20261213-2", v2_tree, rel_dir)
        p3 = release.stage(repo, "live-20261213-3", v3_tree, rel_dir)
        return repo, (v1_tree, v1_leg), (p2["tree"], p2["legatus_tree"]), (p3["tree"], p3["legatus_tree"])

    def test_system_helper_cli_probation_and_failed_restart_recovery(self):
        repo, _, (tree, leg), (next_tree, next_leg) = self._setup_managed_repo()
        name = "lyra-legatus-alt.service"
        cfg = config.auto_upgrade_config({"auto_upgrade": {
            "enabled": True, "source": str(repo), "systemd_scope": "system", "service_name": name,
        }})
        tag = "live-20261213-2"
        answer = _release_answer(tag=tag, root_tree=tree, legatus_tree=leg)
        base = release.read_pointers(self.state)
        active = base["activation"]
        auth = {"ok": True, "status": "switching", "claim_paused": True, "switch_authorized": True,
                "running_activation": active, "switch_target": auto_upgrade.target_key(tag, tree),
                "switch_token": "fixture"}
        with patch("sys.platform", "linux"), patch.object(os, "geteuid", return_value=1001, create=True), \
                patch.object(shutil, "which", return_value="/usr/bin/systemd-run"), \
                patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0)) as run:
            ok, _ = auto_upgrade.spawn_detached_switcher(
                self.state, self.cfg, cfg, answer["legatus_release"], service_name=name,
                expected_activation=active, switch_token="fixture",
            )
            self.assertTrue(ok)
            argv = run.call_args.args[0]
            apply_args = argv[argv.index("_apply-auto-upgrade"):]
            with patch.object(host, "request", return_value=auth), \
                    patch.object(release, "is_serving", side_effect=[True, False, True]):
                self.assertEqual(legatus.main(apply_args), 0)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.args[0], ["sudo", "-n", "systemctl", "restart", "--", name])

        pointers = release.read_pointers(self.state)
        self.assertEqual(pointers["previous"], base["active"])
        self.assertEqual(pointers["active"]["tree"], tree)
        self.assertNotIn("before_restart", pointers)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE((self.state / "release/active.json").stat().st_mode), 0o600)
        coord = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg, {}, {"tag": tag, "legatus_tree": leg, "protocol": 2},
            service_managed=True, clock=lambda: 0.0,
        )
        coord.on_serving({"pid": os.getpid(), "activation": pointers["activation"], "tree": tree})
        coord.on_checkin(_release_answer(tag=tag, root_tree=tree, legatus_tree=leg, drift="current"))
        state, pending = coord._probation_tick(auto_upgrade.load_state(self.state), cfg["probation_seconds"])
        self.assertFalse(pending)
        self.assertIsNone(state["upgrade_attempt"])
        self.assertEqual(state["max_activated_epoch"], 2)

        # Root system unit. A failed forward restart must restore and restart the same system unit.
        with patch("sys.platform", "linux"), patch.object(os, "geteuid", return_value=0, create=True), \
                patch.object(release, "is_serving", side_effect=[True, False, True]), \
                patch.object(service, "execute", side_effect=[subprocess.CompletedProcess([], 1),
                                                              subprocess.CompletedProcess([], 0)]) as run:
            with self.assertRaisesRegex(ValueError, "system unit restart failed"):
                auto_upgrade.apply_auto_upgrade(
                    state_dir=str(self.state), config_path=str(self.cfg), source=str(repo), tag="live-20261213-3",
                    root_tree=next_tree, legatus_tree=next_leg, epoch=3, service_name=name, systemd_scope="system",
                )
            self.assertEqual([c.args[0] for c in run.call_args_list], [["systemctl", "restart", "--", name]] * 2)
        self.assertEqual(release.read_pointers(self.state), pointers)
        state = auto_upgrade.load_state(self.state)
        self.assertEqual(state["max_activated_epoch"], 2)
        self.assertIn(auto_upgrade.target_key("live-20261213-3", next_tree), state["blocked_targets"])

    def test_launcher_watchdog_restores_on_crash_and_timeout(self):
        repo, (v1_tree, _), (v2_tree, _), (v3_tree, _) = self._setup_managed_repo()
        launcher = self.state / "legatus.py"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        # Case A: Disabled host (no auto-upgrade.json) crashes before serving -> restores active.json WITHOUT creating auto-upgrade.json.
        base_pin = release.read_pointers(self.state)
        v2_script = self.state / "release" / "live-20261213-2" / "connectors/legatus/scripts/legatus.py"
        v2_script.chmod(0o600)
        v2_script.write_text("import sys\nsys.exit(2)\n", encoding="utf-8")
        v2_script.chmod(0o555)
        release.write_pointers(self.state, {
            "active": {"tag": "live-20261213-2", "tree": v2_tree, "legatus_tree": _git(repo, "rev-parse", "refs/tags/live-20261213-2:connectors/legatus")},
            "previous": base_pin["active"],
            "activation": "act-disabled-crash",
            "before_restart": base_pin,
            "rolling_back": False,
            "was_serving": False,
        })
        res = subprocess.run([sys.executable, "-B", str(launcher), "run"], capture_output=True, text=True, timeout=15, creationflags=flags)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-1")
        self.assertFalse(auto_upgrade.state_path(self.state).exists())

        # Case B: Auto-upgrade startup crash restores active.json and blocks target (consecutive_failures == 1).
        auto_upgrade.save_state(self.state, auto_upgrade.default_state())
        release.write_pointers(self.state, {
            "active": {"tag": "live-20261213-2", "tree": v2_tree, "legatus_tree": _git(repo, "rev-parse", "refs/tags/live-20261213-2:connectors/legatus")},
            "previous": base_pin["active"],
            "activation": "act-crash-1",
            "before_restart": base_pin,
            "rolling_back": False,
            "was_serving": True,
        })
        res = subprocess.run([sys.executable, "-B", str(launcher), "run"], capture_output=True, text=True, timeout=15, creationflags=flags)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-1")
        st = auto_upgrade.load_state(self.state)
        self.assertIn(f"live-20261213-2:{v2_tree}", st["blocked_targets"])
        self.assertEqual(st["blocked_targets"][f"live-20261213-2:{v2_tree}"]["reason"], "startup_crash:SystemExit")
        self.assertEqual(st["consecutive_failures"], 1)
        self.assertFalse(st["paused"])

        # Case C: Startup hang triggers watchdog timeout, restores active.json, hits failure #2 -> pauses circuit breaker!
        v3_script = self.state / "release" / "live-20261213-3" / "connectors/legatus/scripts/legatus.py"
        v3_script.chmod(0o600)
        v3_script.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")
        v3_script.chmod(0o555)
        release.write_pointers(self.state, {
            "active": {"tag": "live-20261213-3", "tree": v3_tree, "legatus_tree": _git(repo, "rev-parse", "refs/tags/live-20261213-3:connectors/legatus")},
            "previous": base_pin["active"],
            "activation": "act-timeout-2",
            "before_restart": base_pin,
            "rolling_back": False,
            "was_serving": True,
        })
        env = {**os.environ, "LYRA_LEGATUS_WATCHDOG_SECONDS": "0.4"}
        started = time.monotonic()
        res2 = subprocess.run([sys.executable, "-B", str(launcher), "run"], env=env, capture_output=True, text=True, timeout=15, creationflags=flags)
        elapsed = time.monotonic() - started
        self.assertNotEqual(res2.returncode, 0)
        self.assertLess(elapsed, 6.0)
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-1")
        st2 = auto_upgrade.load_state(self.state)
        self.assertEqual(st2["blocked_targets"][f"live-20261213-3:{v3_tree}"]["reason"], "startup_timeout")
        self.assertEqual(st2["consecutive_failures"], 2)
        self.assertTrue(st2["paused"])

        # CLI --clear-blocked clears blocks & unpauses.
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(legatus.main(["upgrade", "--clear-blocked"]), 0)
        self.assertIn("Cleared 2 blocked", out.getvalue())
        st3 = auto_upgrade.load_state(self.state)
        self.assertEqual(st3["blocked_targets"], {})
        self.assertFalse(st3["paused"])
        self.assertEqual(st3["consecutive_failures"], 0)

    def test_apply_lock_contention_vs_switch_failure_and_manual_rollback(self):
        repo, (v1_tree, _), (v2_tree, v2_leg), (v3_tree, v3_leg) = self._setup_managed_repo()
        # Lock contention does NOT block target or increment failures.
        with patch.object(release, "change", side_effect=ValueError("another host operation already holds the lock")):
            with self.assertRaisesRegex(ValueError, "already holds the lock"):
                auto_upgrade.apply_auto_upgrade(
                    state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                    tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                )
        st = auto_upgrade.load_state(self.state)
        self.assertEqual(st["blocked_targets"], {})
        self.assertEqual(st["consecutive_failures"], 0)
        self.assertIsNone(st["upgrade_attempt"])

        # Real switch failure records block & increments consecutive_failures to pause at 2.
        with patch.object(release, "change", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                auto_upgrade.apply_auto_upgrade(
                    state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                    tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                )
            with self.assertRaises(RuntimeError):
                auto_upgrade.apply_auto_upgrade(
                    state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                    tag="live-20261213-3", root_tree=v3_tree, legatus_tree=v3_leg, epoch=3,
                )
        st = auto_upgrade.load_state(self.state)
        self.assertTrue(st["paused"])
        self.assertEqual(st["consecutive_failures"], 2)
        self.assertEqual(st["blocked_targets"][f"live-20261213-2:{v2_tree}"]["reason"], "switch_failed:RuntimeError")

        # Manual upgrade --rollback blocks rolled-back target without incrementing consecutive_failures.
        legatus.main(["upgrade", "--clear-blocked"])
        base_pin = release.read_pointers(self.state)
        release.write_pointers(self.state, {
            "active": {"tag": "live-20261213-2", "tree": v2_tree, "legatus_tree": v2_leg},
            "previous": base_pin["active"],
            "activation": "act-manual",
        })
        release.change(self.state, upgrade=True, rollback=True, restart=Mock())
        st = auto_upgrade.load_state(self.state)
        self.assertIn(f"live-20261213-2:{v2_tree}", st["blocked_targets"])
        self.assertEqual(st["blocked_targets"][f"live-20261213-2:{v2_tree}"]["reason"], "manual_rollback")
        self.assertEqual(st["consecutive_failures"], 0)

    def test_darwin_spawn_helper_waits_for_stale_bootout_and_handles_failures(self):
        src = self.root / "src"
        src.mkdir(exist_ok=True)
        cfg = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(src),
                                                            "service_name": "org.lyra.legatus.alt"}})
        target = {"target_tag": "live-20261213-2", "root_tree": "b" * 40,
                  "legatus_tree": "c" * 40, "legatus_epoch": 2}
        helper_target = "gui/501/org.lyra.legatus.alt.upgrade"
        plist_path = self.root / "Library/LaunchAgents/org.lyra.legatus.alt.upgrade.plist"

        # Stale helper loaded: waits 3 teardown polls before writing plist and bootstrapping.
        clock = [500.0]
        sleeps = []
        cmds = []
        loaded = [True]
        polls_left = [0]

        def fake_sleep(secs):
            sleeps.append(round(secs, 4))
            clock[0] += secs

        def wait_execute(cmd, check=True, timeout=30):
            cmds.append(cmd)
            if cmd == ["launchctl", "print", "gui/501"]:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd == ["launchctl", "print", helper_target]:
                self.assertFalse(plist_path.exists())
                code = 0 if loaded[0] else 113
                if loaded[0] and polls_left[0] > 0:
                    polls_left[0] -= 1
                    if polls_left[0] == 0:
                        loaded[0] = False
                return subprocess.CompletedProcess(cmd, code, b"", b"")
            if cmd == ["launchctl", "bootout", helper_target]:
                polls_left[0] = 3
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd[:2] == ["launchctl", "bootstrap"]:
                self.assertFalse(loaded[0])
                self.assertTrue(plist_path.is_file())
                loaded[0] = True
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            raise AssertionError(f"unexpected launchctl call: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "execute", side_effect=wait_execute), \
                patch.object(service.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(service.time, "sleep", side_effect=fake_sleep):
            ok, detail = auto_upgrade.spawn_detached_switcher(
                self.state, self.cfg, cfg, target, service_name="org.lyra.legatus.alt"
            )
        self.assertEqual((ok, detail), (True, "org.lyra.legatus.alt.upgrade"))
        self.assertEqual(sleeps, [0.2, 0.2, 0.2])
        self.assertEqual(cmds[-1][:2], ["launchctl", "bootstrap"])
        plist_path.unlink(missing_ok=True)

        # Non-transient bootstrap error unlinks the newly written plist and degrades cleanly.
        def fail_boot_execute(cmd, check=True, timeout=30):
            if cmd == ["launchctl", "print", "gui/501"]:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd == ["launchctl", "print", helper_target]:
                return subprocess.CompletedProcess(cmd, 113, b"", b"")
            if cmd[:2] == ["launchctl", "bootstrap"]:
                return subprocess.CompletedProcess(cmd, 125, b"", b"Domain does not support specified action")
            raise AssertionError(f"unexpected launchctl call: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "execute", side_effect=fail_boot_execute):
            res = auto_upgrade.spawn_detached_switcher(
                self.state, self.cfg, cfg, target, service_name="org.lyra.legatus.alt"
            )
        self.assertEqual(res, (False, "launchd_bootstrap_failed"))
        self.assertFalse(plist_path.exists())

        # Teardown timeout degrades cleanly and does not clobber an existing plist.
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        plist_path.write_bytes(b"existing-helper-plist")
        clock_t = [600.0]

        def stuck_execute(cmd, check=True, timeout=30):
            if cmd in (["launchctl", "print", "gui/501"], ["launchctl", "print", helper_target],
                       ["launchctl", "bootout", helper_target]):
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            raise AssertionError(f"unexpected launchctl call: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "execute", side_effect=stuck_execute), \
                patch.object(service.time, "monotonic", side_effect=lambda: clock_t[0]), \
                patch.object(service.time, "sleep", side_effect=lambda s: clock_t.__setitem__(0, clock_t[0] + s)):
            res_t = auto_upgrade.spawn_detached_switcher(
                self.state, self.cfg, cfg, target, service_name="org.lyra.legatus.alt"
            )
        self.assertEqual(res_t, (False, "launchd_bootstrap_failed"))
        self.assertEqual(plist_path.read_bytes(), b"existing-helper-plist")
        plist_path.unlink(missing_ok=True)

    def test_darwin_spawn_helper_plist_cleanup_permission_error_releases_claim_pause(self):
        src = self.root / "src"
        src.mkdir(exist_ok=True)
        config.private_directory(self.state)
        config.private_directory(self.state / "release")
        v2_tag, v2_tree, v2_leg = "live-20261213-2", "b" * 40, "c" * 40
        (self.state / "release" / v2_tag).mkdir(parents=True, exist_ok=True)
        cfg = config.auto_upgrade_config({"auto_upgrade": {
            "enabled": True, "source": str(src), "service_name": "org.lyra.legatus.alt",
        }})
        target = {"target_tag": v2_tag, "root_tree": v2_tree, "legatus_tree": v2_leg, "legatus_epoch": 2}
        tkey = auto_upgrade.target_key(v2_tag, v2_tree)
        pointers = {"active": {"tag": "live-20261213-1", "tree": "a" * 40, "legatus_tree": "d" * 40}, "activation": "act-1"}
        helper_target = "gui/501/org.lyra.legatus.alt.upgrade"
        plist_path = self.root / "Library/LaunchAgents/org.lyra.legatus.alt.upgrade.plist"

        def fail_boot_execute(cmd, check=True, timeout=30):
            if cmd == ["launchctl", "print", "gui/501"]:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd == ["launchctl", "print", helper_target]:
                return subprocess.CompletedProcess(cmd, 113, b"", b"")
            if cmd[:2] == ["launchctl", "bootstrap"]:
                return subprocess.CompletedProcess(cmd, 125, b"", b"Domain does not support specified action")
            raise AssertionError(f"unexpected launchctl call: {cmd}")

        real_unlink = Path.unlink
        unlink_errors = [0]

        def fail_plist_unlink(self_path, missing_ok=False):
            if self_path == plist_path:
                unlink_errors[0] += 1
                raise PermissionError("denied")
            return real_unlink(self_path, missing_ok=missing_ok)

        stop = asyncio.Event()
        pause = asyncio.Event()
        coord = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg, {}, {"tag": "live-20261213-1", "legatus_tree": "d" * 40, "protocol": 2},
            service_managed=True, claim_paused=pause, stop_event=stop,
            clock=lambda: 100.0, wall_clock=lambda: 1000.0,
        )
        coord._status = "draining_claim"
        coord._claim_paused_at = 99.0
        coord._claim_paused_target = tkey
        pause.set()

        try:
            with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                    patch.object(service, "execute", side_effect=fail_boot_execute), \
                    patch.object(Path, "unlink", fail_plist_unlink):
                asyncio.run(coord._spawn_switcher(target, tkey, pointers))
            self.assertEqual(unlink_errors[0], 1)
            self.assertTrue(plist_path.is_file())
            self.assertFalse(pause.is_set())
            snap = coord.snapshot()
            self.assertEqual(snap["status"], "staged")
            self.assertEqual(snap["blocker"], "launchd_bootstrap_failed")
        finally:
            plist_path.unlink(missing_ok=True)

    def test_apply_records_called_process_error_rc_in_switch_failed_reason(self):
        repo, _, (v2_tree, v2_leg), (v3_tree, v3_leg) = self._setup_managed_repo()
        err37 = subprocess.CalledProcessError(37, ["launchctl", "bootstrap"], stderr=b"Operation already in progress")
        with patch.object(release, "change", side_effect=err37):
            with self.assertRaises(subprocess.CalledProcessError):
                auto_upgrade.apply_auto_upgrade(
                    state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                    tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2,
                )
        st = auto_upgrade.load_state(self.state)
        self.assertEqual(
            st["blocked_targets"][f"live-20261213-2:{v2_tree}"]["reason"],
            "switch_failed:CalledProcessError:rc=37",
        )

        legatus.main(["upgrade", "--clear-blocked"])

        def raise_chained(*_args, **_kwargs):
            try:
                raise subprocess.CalledProcessError(37, ["launchctl", "bootstrap"])
            except subprocess.CalledProcessError as exc:
                raise ValueError("restart failed (errno 37); previous pointer restored, recovery failed (timeout)") from exc

        with patch.object(release, "change", side_effect=raise_chained):
            with self.assertRaises(ValueError):
                auto_upgrade.apply_auto_upgrade(
                    state_dir=str(self.state), config_path=str(self.cfg), source=str(repo),
                    tag="live-20261213-3", root_tree=v3_tree, legatus_tree=v3_leg, epoch=3,
                )
        st2 = auto_upgrade.load_state(self.state)
        self.assertEqual(
            st2["blocked_targets"][f"live-20261213-3:{v3_tree}"]["reason"],
            "switch_failed:ValueError:rc=37",
        )

    def test_probation_success_pruning_and_crash_loop(self):
        repo, (v1_tree, v1_leg), (v2_tree, v2_leg), (v3_tree, v3_leg) = self._setup_managed_repo()
        # Promote active=v3, previous=v2, leave sealed v1 as oldest release eligible for pruning.
        rel_dir = self.state / "release"
        v1_pin = json.loads((rel_dir / "live-20261213-1" / "pin.json").read_text(encoding="utf-8"))
        v2_pin = json.loads((rel_dir / "live-20261213-2" / "pin.json").read_text(encoding="utf-8"))
        v3_pin = json.loads((rel_dir / "live-20261213-3" / "pin.json").read_text(encoding="utf-8"))
        release.write_pointers(self.state, {
            "active": v3_pin,
            "previous": v2_pin,
            "activation": "act-prob",
            "before_restart": {"active": v2_pin, "previous": v1_pin, "activation": "act-old"},
            "rolling_back": False,
            "was_serving": True,
        })
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "consecutive_failures": 1,
            "upgrade_attempt": {
                "tag": "live-20261213-3", "root_tree": v3_tree, "legatus_tree": v3_leg,
                "epoch": 5, "from_tag": "live-20261213-2", "from_tree": v2_tree,
                "boot_count": 0, "started_at": None, "checked_in": False,
            },
        })
        # Seal v1 readonly (0o444 file + 0o555 dir) to verify _rmtree_sealed handles Windows & POSIX read-only trees.
        sealed_dir = self.state / "release" / "live-20261213-1"
        if os.name != "nt":
            sealed_dir.chmod(0o700)
        sealed_file = sealed_dir / "sealed-readonly.txt"
        sealed_file.write_text("ro", encoding="utf-8")
        sealed_file.chmod(0o444)
        if os.name != "nt":
            sealed_dir.chmod(0o555)

        cfg = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(repo), "probation_seconds": 60}})
        now_m = [100.0]
        stop = threading.Event()
        coord = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg, {}, {"tag": "live-20261213-3", "legatus_tree": v3_leg, "protocol": 2},
            service_managed=True, stop_event=stop, clock=lambda: now_m[0], wall_clock=lambda: 2000.0,
        )
        serving = {"pid": os.getpid(), "activation": "act-prob", "tree": v3_tree}
        identity.private_json(self.state / "serving.json", serving)
        # on_serving MUST NOT call release.is_serving() synchronously on its own blocked loop.
        with patch.object(release, "is_serving", side_effect=AssertionError("must not poll own socket in on_serving")):
            coord.on_serving(serving)
        # before_restart finalized, previous preserved, boot_count=1.
        self.assertNotIn("before_restart", release.read_pointers(self.state))
        self.assertEqual(auto_upgrade.load_state(self.state)["upgrade_attempt"]["boot_count"], 1)

        # Past probation_seconds without check-in -> stays in probation.
        now_m[0] = 170.0
        asyncio.run(coord.tick())
        self.assertEqual(coord.snapshot()["status"], "probation")

        # Check-in completes probation, advances max_activated_epoch, resets failures, prunes v1, keeps v2 & v3.
        coord.on_checkin(_release_answer(tag="live-20261213-3", root_tree=v3_tree, legatus_tree=v3_leg, epoch=5, drift="current"))
        asyncio.run(coord.tick())
        st = auto_upgrade.load_state(self.state)
        self.assertEqual(st["max_activated_epoch"], 5)
        self.assertEqual(st["consecutive_failures"], 0)
        self.assertIsNone(st["upgrade_attempt"])
        self.assertEqual(st["last_upgrade"]["outcome"], "activated")
        self.assertFalse((self.state / "release" / "live-20261213-1").exists())
        self.assertTrue((self.state / "release" / "live-20261213-2").exists())
        self.assertTrue((self.state / "release" / "live-20261213-3").exists())

        # Boot #2 with manage.lock held preserves rollback_pending recovery intent instead of losing it!
        auto_upgrade.save_state(self.state, {
            **st,
            "upgrade_attempt": {
                "tag": "live-20261213-3", "root_tree": v3_tree, "legatus_tree": v3_leg,
                "epoch": 6, "from_tag": "live-20261213-2", "from_tree": v2_tree,
                "boot_count": 1, "started_at": 1990.0, "checked_in": False,
            },
        })
        with host.exclusive(self.state / "manage.lock"):
            coord_locked = auto_upgrade.AutoUpgradeCoordinator(
                self.state, self.cfg, cfg, {}, {"tag": "live-20261213-3", "legatus_tree": v3_leg, "protocol": 2},
                service_managed=True, stop_event=stop, clock=lambda: 100.0, wall_clock=lambda: 2004.0,
            )
            coord_locked.on_serving(serving)
        self.assertTrue(coord_locked.rollback_exit_requested)
        self.assertEqual(coord_locked.snapshot()["status"], "probation_rollback_pending")
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-3")
        st_pend = auto_upgrade.load_state(self.state)
        self.assertIsNotNone(st_pend["upgrade_attempt"])
        self.assertTrue(st_pend["upgrade_attempt"]["rollback_pending"])
        self.assertEqual(st_pend["blocked_targets"], {})

        # Boot #3 (lock released) completes rollback to v2 and blocks v3!
        stop3 = threading.Event()
        coord2 = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg, {}, {"tag": "live-20261213-3", "legatus_tree": v3_leg, "protocol": 2},
            service_managed=True, stop_event=stop3, clock=lambda: 100.0, wall_clock=lambda: 2005.0,
        )
        coord2.on_serving(serving)
        self.assertTrue(coord2.rollback_exit_requested)
        self.assertTrue(stop3.is_set())
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-2")
        st_crash = auto_upgrade.load_state(self.state)
        self.assertEqual(st_crash["blocked_targets"][f"live-20261213-3:{v3_tree}"]["reason"], "probation_crash_loop")
        self.assertEqual(st_crash["consecutive_failures"], 1)

    def test_interrupted_manual_rollback_service_name_and_locked_pruning(self):
        repo, (v1_tree, _v1_leg), (v2_tree, v2_leg), (v3_tree, v3_leg) = self._setup_managed_repo()
        v1_pin = release.read_pointers(self.state)["active"]
        rel_dir = self.state / "release"
        v2_pin = json.loads((rel_dir / "live-20261213-2" / "pin.json").read_text(encoding="utf-8"))
        v3_pin = json.loads((rel_dir / "live-20261213-3" / "pin.json").read_text(encoding="utf-8"))
        # Resuming an interrupted manual rollback must block the FAILED v2 release, NOT the restored v1 release!
        release.write_pointers(self.state, {
            "active": v1_pin,
            "previous": v2_pin,
            "activation": "act-rb-int",
            "before_restart": {"active": v2_pin, "previous": v1_pin, "activation": "act-v2"},
            "rolling_back": True,
            "was_serving": True,
        })
        release.change(self.state, upgrade=True, rollback=True, restart=Mock(), service_name="org.lyra.legatus.alt")
        st = auto_upgrade.load_state(self.state)
        self.assertIn(f"live-20261213-2:{v2_tree}", st["blocked_targets"])
        self.assertNotIn(f"live-20261213-1:{v1_tree}", st["blocked_targets"])

        # Manual rollback must target the same service and systemd manager as automatic activation.
        self.definition["auto_upgrade"] = {
            "enabled": True, "source": str(repo), "service_name": "alt.service", "systemd_scope": "system",
        }
        self.save_config()
        with patch.object(release, "change", return_value=v1_pin) as chg:
            legatus.main(["upgrade", "--rollback"])
            self.assertEqual(chg.call_args.kwargs["service_name"], "alt.service")
            self.assertEqual(chg.call_args.kwargs["systemd_scope"], "system")

        # Probation pruning computes protected tags strictly under manage.lock (preserves staged/before_restart tags).
        d2 = rel_dir / "live-20261213-2"
        if os.name != "nt":
            d2.chmod(0o700)
        ro_file = d2 / "readonly.txt"
        ro_file.write_text("ro", encoding="utf-8")
        ro_file.chmod(0o444)
        if os.name != "nt":
            d2.chmod(0o555)
        release.write_pointers(self.state, {
            "active": v3_pin,
            "previous": v1_pin,
            "activation": "act-p",
        })
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "staged": {"tag": "live-20261213-2", "tree": v2_tree, "legatus_tree": v2_leg, "epoch": 9},
            "upgrade_attempt": {
                "tag": "live-20261213-3", "root_tree": v3_tree, "legatus_tree": v3_leg,
                "epoch": 5, "boot_count": 1, "started_at": 1.0, "checked_in": True,
            },
        })
        cfg = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(repo), "probation_seconds": 30}})
        coord = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg, {}, {"tag": "live-20261213-3", "legatus_tree": v3_leg, "protocol": 2},
            service_managed=True, clock=lambda: 200.0, wall_clock=lambda: 2000.0,
        )
        coord._serving = {"pid": os.getpid(), "activation": "act-p", "tree": v3_tree}
        coord._probation_started_mono = 100.0
        asyncio.run(coord.tick())
        # v2 was in state["staged"] inside the lock, so it MUST NOT be deleted!
        self.assertTrue((self.state / "release" / "live-20261213-2").exists())
        # Remove staged pointer and verify _rmtree_sealed removes read-only 0o444 file cleanly!
        auto_upgrade.prune_old_releases(self.state, {"live-20261213-1", "live-20261213-3"})
        self.assertFalse((self.state / "release" / "live-20261213-2").exists())

    def test_host_run_loopback_finalizes_before_restart_nonblocking(self):
        repo, (v1_tree, v1_leg), (v2_tree, v2_leg), _ = self._setup_managed_repo()
        store.atomic_write_bytes(
            store.creds_path("agy-test"),
            json.dumps({"server": self.definition["server"], "principal_id": 7, "token": "tok"}).encode(),
            private_acl=True,
        )
        v2_pin = {"tag": "live-20261213-2", "tree": v2_tree, "legatus_tree": v2_leg}
        v1_pin = {"tag": "live-20261213-1", "tree": v1_tree, "legatus_tree": v1_leg}
        release.write_pointers(self.state, {
            "active": v2_pin,
            "previous": v1_pin,
            "activation": "act-loop",
            "before_restart": {"active": v1_pin, "previous": None, "activation": "act-old"},
            "rolling_back": False,
            "was_serving": True,
        })
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "upgrade_attempt": {
                "tag": "live-20261213-2", "root_tree": v2_tree, "legatus_tree": v2_leg,
                "epoch": 2, "boot_count": 0, "started_at": None, "checked_in": False,
            },
        })
        self.definition["auto_upgrade"] = {"enabled": True, "source": str(repo)}
        self.save_config()
        _, rows = config.load()

        # Verify real socket identify + auto-upgrade query works during host.run without deadlock.
        observed = {}

        async def fake_session_run(_self, once):
            observed["identify"] = await asyncio.to_thread(host.request, self.state, "identify")
            observed["auto_upgrade"] = await asyncio.to_thread(host.request, self.state, "auto-upgrade")
            return True

        with patch("legatuslib.release.running_release", return_value={"tag": "live-20261213-2", "legatus_tree": v2_leg, "protocol": 2}), \
             patch("legatuslib.release.announce_serving", return_value={"pid": os.getpid(), "activation": "act-loop", "tree": v2_tree}), \
             patch("legatuslib.release.is_serving", side_effect=AssertionError("must not call release.is_serving on startup")), \
             patch("legatuslib.session.Session.run", fake_session_run):
            ok = asyncio.run(host.run(self.state, rows, once=True, selection=("live-20261213-2", v2_tree, "act-loop")))
        self.assertTrue(ok)
        self.assertEqual(observed["identify"], {"ok": True, "pid": os.getpid(), "activation": "act-loop", "tree": v2_tree})
        self.assertTrue(observed["auto_upgrade"]["ok"])
        self.assertEqual(observed["auto_upgrade"]["running_activation"], "act-loop")
        ptrs = release.read_pointers(self.state)
        self.assertNotIn("before_restart", ptrs)
        self.assertEqual(ptrs["active"]["tag"], "live-20261213-2")
        self.assertEqual(ptrs["previous"]["tag"], "live-20261213-1")

    def test_status_and_strictly_readonly_doctor_check(self):
        repo, (v1_tree, _), _, _ = self._setup_managed_repo()
        self.definition["auto_upgrade"] = {
            "enabled": True,
            "source": str(repo),
            "restart_mode": "stage_only",
            "service_name": "org.lyra.legatus.alt",
        }
        self.save_config()
        auto_upgrade.record_blocked(self.state, "live-20261213-2", "b" * 40, reason="pin_mismatch", epoch=2, now=1.0)

        # --status outputs valid JSON.
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(legatus.main(["upgrade", "--status"]), 0)
        parsed = json.loads(out.getvalue())
        self.assertTrue(parsed["enabled"])
        self.assertEqual(parsed["restart_mode"], "stage_only")
        self.assertEqual(parsed["active"]["tag"], "live-20261213-1")
        self.assertEqual(parsed["consecutive_failures"], 1)

        # doctor_check is strictly read-only on enabled & blocked/paused state and fails cleanly on bad source.
        def snapshot():
            return {
                p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
                for p in self.root.rglob("*") if p.is_file() and ".git" not in p.parts
            }

        before = snapshot()
        status, detail, warnings = auto_upgrade.doctor_check(self.state, self.definition)
        self.assertEqual(snapshot(), before)
        self.assertEqual(status, "ok")
        self.assertIn("enabled (stage_only", detail)
        self.assertIn("service=org.lyra.legatus.alt", detail)
        self.assertTrue(any("blocked=live-20261213-2" in w for w in warnings))

        bad_def = {**self.definition, "auto_upgrade": {"enabled": True, "source": str(self.root / "missing-repo")}}
        with self.assertRaisesRegex(ValueError, "does not exist"):
            auto_upgrade.doctor_check(self.state, bad_def)
        self.assertEqual(snapshot(), before)

    def test_interrupted_rollback_blocks_once_and_missing_previous_handling(self):
        repo, (v1_tree, v1_leg), (v2_tree, v2_leg), (v3_tree, v3_leg) = self._setup_managed_repo()
        rel_dir = self.state / "release"
        v1_pin = json.loads((rel_dir / "live-20261213-1" / "pin.json").read_text(encoding="utf-8"))
        v2_pin = json.loads((rel_dir / "live-20261213-2" / "pin.json").read_text(encoding="utf-8"))
        v3_pin = json.loads((rel_dir / "live-20261213-3" / "pin.json").read_text(encoding="utf-8"))
        run_v1 = {"tag": "live-20261213-1", "legatus_tree": v1_leg, "protocol": 2}
        run_v2 = {"tag": "live-20261213-2", "legatus_tree": v2_leg, "protocol": 2}
        run_v3 = {"tag": "live-20261213-3", "legatus_tree": v3_leg, "protocol": 2}

        # 3A-1: Manual rollback interrupted after pointer write; v1 startup finalization works with NO auto-upgrade.json.
        cfg_off = config.auto_upgrade_config({"auto_upgrade": {"enabled": False}})
        auto_upgrade.state_path(self.state).unlink(missing_ok=True)
        release.write_pointers(self.state, {
            "active": v1_pin,
            "previous": v2_pin,
            "activation": "act-m1",
            "before_restart": {"active": v2_pin, "previous": v1_pin, "activation": "act-v2"},
            "rolling_back": True,
            "was_serving": True,
        })
        coord_v1 = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_off, {}, run_v1,
            service_managed=True, clock=lambda: 10.0, wall_clock=lambda: 1000.0,
        )
        coord_v1.on_serving({"pid": os.getpid(), "activation": "act-m1", "tree": v1_tree})
        self.assertNotIn("before_restart", release.read_pointers(self.state))
        st_m1 = auto_upgrade.load_state(self.state)
        self.assertEqual(st_m1["blocked_targets"][f"live-20261213-2:{v2_tree}"]["reason"], "manual_rollback")
        self.assertEqual(st_m1["consecutive_failures"], 0)
        self.assertEqual(
            auto_upgrade.evaluate_target(
                _release_answer(tag="live-20261213-2", root_tree=v2_tree, legatus_tree=v2_leg, epoch=2),
                run_v1, v1_pin, st_m1,
            ),
            (None, "blocked"),
        )

        # 3A-2: Lock held on on_serving defers manual rollback finalization to tick() even with enabled=False.
        auto_upgrade.state_path(self.state).unlink(missing_ok=True)
        release.write_pointers(self.state, {
            "active": v1_pin,
            "previous": v2_pin,
            "activation": "act-m2",
            "before_restart": {"active": v2_pin, "previous": v1_pin, "activation": "act-v2"},
            "rolling_back": True,
            "was_serving": True,
        })
        coord_m2 = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_off, {}, run_v1,
            service_managed=True, clock=lambda: 10.0, wall_clock=lambda: 1001.0,
        )
        with host.exclusive(self.state / "manage.lock"):
            coord_m2.on_serving({"pid": os.getpid(), "activation": "act-m2", "tree": v1_tree})
        self.assertIn("before_restart", release.read_pointers(self.state))
        asyncio.run(coord_m2.tick())
        self.assertNotIn("before_restart", release.read_pointers(self.state))
        st_m2 = auto_upgrade.load_state(self.state)
        self.assertEqual(st_m2["blocked_targets"][f"live-20261213-2:{v2_tree}"]["reason"], "manual_rollback")
        self.assertEqual(st_m2["consecutive_failures"], 0)

        # 3B: Probation rollback interrupted immediately after restoring previous pointer -> next boot records block ONCE.
        cfg_on = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(repo), "probation_seconds": 60}})
        release.write_pointers(self.state, {"active": v3_pin, "previous": v2_pin, "activation": "act-p3"})
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "upgrade_attempt": {
                "attempt_id": "prob-aid-3",
                "tag": "live-20261213-3", "root_tree": v3_tree, "legatus_tree": v3_leg,
                "epoch": 5, "from_tag": "live-20261213-2", "from_tree": v2_tree,
                "boot_count": 1, "started_at": 1990.0, "checked_in": False,
            },
        })
        coord_p3 = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_on, {}, run_v3,
            service_managed=True, clock=lambda: 100.0, wall_clock=lambda: 2000.0,
        )
        with patch.object(coord_p3, "_record_probation_block_once", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                coord_p3.on_serving({"pid": os.getpid(), "activation": "act-p3", "tree": v3_tree})
        restored_ptrs = release.read_pointers(self.state)
        self.assertEqual(restored_ptrs["active"]["tag"], "live-20261213-2")
        st_interrupted = auto_upgrade.load_state(self.state)
        self.assertTrue(st_interrupted["upgrade_attempt"]["rollback_pending"])
        self.assertEqual(st_interrupted["blocked_targets"], {})

        coord_v2 = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_on, {}, run_v2,
            service_managed=True, clock=lambda: 110.0, wall_clock=lambda: 2010.0,
        )
        coord_v2.on_serving({"pid": os.getpid(), "activation": restored_ptrs["activation"], "tree": v2_tree})
        st_after_v2 = auto_upgrade.load_state(self.state)
        self.assertEqual(st_after_v2["blocked_targets"][f"live-20261213-3:{v3_tree}"]["reason"], "probation_crash_loop")
        self.assertEqual(st_after_v2["consecutive_failures"], 1)
        self.assertIsNone(st_after_v2["upgrade_attempt"])
        self.assertEqual(
            auto_upgrade.evaluate_target(
                _release_answer(tag="live-20261213-3", root_tree=v3_tree, legatus_tree=v3_leg, epoch=5),
                run_v2, v2_pin, st_after_v2,
            ),
            (None, "blocked"),
        )
        # Re-running on_serving / tick must not double-count failures.
        coord_v2.on_serving({"pid": os.getpid(), "activation": restored_ptrs["activation"], "tree": v2_tree})
        asyncio.run(coord_v2.tick())
        self.assertEqual(auto_upgrade.load_state(self.state)["consecutive_failures"], 1)

        # 3C: Missing previous pointer during probation crash loop -> probation_rollback_unavailable (never probation_rolled_back).
        release.write_pointers(self.state, {"active": v3_pin, "previous": None, "activation": "act-noprev"})
        auto_upgrade.save_state(self.state, {
            **auto_upgrade.default_state(),
            "upgrade_attempt": {
                "attempt_id": "prob-aid-noprev",
                "tag": "live-20261213-3", "root_tree": v3_tree, "legatus_tree": v3_leg,
                "epoch": 6, "boot_count": 1, "started_at": 2100.0, "checked_in": False,
            },
        })
        stop_np = threading.Event()
        coord_np = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_on, {}, run_v3,
            service_managed=True, stop_event=stop_np, clock=lambda: 200.0, wall_clock=lambda: 2200.0,
        )
        coord_np.on_serving({"pid": os.getpid(), "activation": "act-noprev", "tree": v3_tree})
        snap_np = coord_np.snapshot()
        self.assertEqual(snap_np["status"], "probation_rollback_unavailable")
        self.assertEqual(snap_np["blocker"], "no_previous_release")
        self.assertFalse(coord_np.rollback_exit_requested)
        self.assertFalse(stop_np.is_set())
        self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-3")
        st_np = auto_upgrade.load_state(self.state)
        self.assertEqual(st_np["blocked_targets"][f"live-20261213-3:{v3_tree}"]["reason"], "probation_crash_loop")
        self.assertEqual(st_np["consecutive_failures"], 1)
        self.assertTrue(st_np["paused"])
        self.assertEqual(st_np["pause_reason"], "probation_rollback_unavailable")
        self.assertIsNone(st_np["upgrade_attempt"])
        asyncio.run(coord_np.tick())
        self.assertEqual(coord_np.snapshot()["status"], "probation_rollback_unavailable")
        self.assertEqual(auto_upgrade.load_state(self.state)["consecutive_failures"], 1)

    def test_finalize_before_restart_skips_lock_when_cleared_and_rechecks_when_pending(self):
        repo, (v1_tree, v1_leg), (v2_tree, v2_leg), _ = self._setup_managed_repo()
        rel_dir = self.state / "release"
        v1_pin = json.loads((rel_dir / "live-20261213-1" / "pin.json").read_text(encoding="utf-8"))
        v2_pin = json.loads((rel_dir / "live-20261213-2" / "pin.json").read_text(encoding="utf-8"))
        cfg_off = config.auto_upgrade_config({"auto_upgrade": {"enabled": False}})
        run_v1 = {"tag": "live-20261213-1", "legatus_tree": v1_leg, "protocol": 2}
        serving = {"pid": os.getpid(), "activation": "act-fin-1", "tree": v1_tree}

        # Case A: manage.lock held during on_serving defers finalization; external completion clears before_restart -> tick skips lock.
        release.write_pointers(self.state, {
            "active": v1_pin,
            "previous": v2_pin,
            "activation": "act-fin-1",
            "before_restart": {"active": v2_pin, "previous": v1_pin, "activation": "act-v2"},
            "rolling_back": False,
            "was_serving": True,
        })
        coord_a = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_off, {}, run_v1,
            service_managed=True, clock=lambda: 10.0, wall_clock=lambda: 1000.0,
        )
        with host.exclusive(self.state / "manage.lock"):
            coord_a.on_serving(serving)
        self.assertTrue(coord_a._finalize_pending)
        release.write_pointers(self.state, {"active": v1_pin, "previous": v2_pin, "activation": "act-fin-1"})
        with patch.object(host, "exclusive", side_effect=AssertionError("must not acquire manage.lock when already finalized")):
            asyncio.run(coord_a.tick())
        self.assertFalse(coord_a._finalize_pending)

        # Case B: pending finalization superseded by a newer activation's before_restart -> tick skips lock and leaves new before_restart intact.
        release.write_pointers(self.state, {
            "active": v1_pin,
            "previous": v2_pin,
            "activation": "act-fin-1",
            "before_restart": {"active": v2_pin, "previous": v1_pin, "activation": "act-v2"},
            "rolling_back": False,
            "was_serving": True,
        })
        coord_b = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_off, {}, run_v1,
            service_managed=True, clock=lambda: 20.0, wall_clock=lambda: 1010.0,
        )
        with host.exclusive(self.state / "manage.lock"):
            coord_b.on_serving(serving)
        self.assertTrue(coord_b._finalize_pending)
        new_pending = {
            "active": v2_pin,
            "previous": v1_pin,
            "activation": "act-fin-next",
            "before_restart": {"active": v1_pin, "previous": v2_pin, "activation": "act-fin-1"},
            "rolling_back": True,
            "was_serving": True,
        }
        release.write_pointers(self.state, new_pending)
        with patch.object(host, "exclusive", side_effect=AssertionError("must not acquire manage.lock for mismatched before_restart")):
            asyncio.run(coord_b.tick())
        self.assertFalse(coord_b._finalize_pending)
        self.assertEqual(release.read_pointers(self.state), new_pending)

        # Case C: genuinely pending matching before_restart (rolling_back=True) retries under manage.lock and verifies inside the lock.
        auto_upgrade.state_path(self.state).unlink(missing_ok=True)
        release.write_pointers(self.state, {
            "active": v1_pin,
            "previous": v2_pin,
            "activation": "act-fin-c",
            "before_restart": {"active": v2_pin, "previous": v1_pin, "activation": "act-v2"},
            "rolling_back": True,
            "was_serving": True,
        })
        coord_c = auto_upgrade.AutoUpgradeCoordinator(
            self.state, self.cfg, cfg_off, {}, run_v1,
            service_managed=True, clock=lambda: 30.0, wall_clock=lambda: 1020.0,
        )
        with host.exclusive(self.state / "manage.lock"):
            coord_c.on_serving({"pid": os.getpid(), "activation": "act-fin-c", "tree": v1_tree})
        self.assertTrue(coord_c._finalize_pending)
        real_read = release.read_pointers
        checked_under_lock = []

        def checked_read(root_path):
            with self.assertRaisesRegex(ValueError, "another host operation already holds the lock"):
                with host.exclusive(self.state / "manage.lock"):
                    pass
            checked_under_lock.append(True)
            return real_read(root_path)

        with patch.object(release, "read_pointers", side_effect=checked_read):
            asyncio.run(coord_c.tick())
        self.assertEqual(len(checked_under_lock), 1)
        self.assertFalse(coord_c._finalize_pending)
        self.assertNotIn("before_restart", real_read(self.state))
        st_c = auto_upgrade.load_state(self.state)
        self.assertEqual(st_c["blocked_targets"][f"live-20261213-2:{v2_tree}"]["reason"], "manual_rollback")

    def test_probation_rollback_verifies_predecessor_and_payload_under_lock(self):
        repo, (v1_tree, v1_leg), (v2_tree, v2_leg), (v3_tree, v3_leg) = self._setup_managed_repo()
        rel_dir = self.state / "release"
        v1_pin = json.loads((rel_dir / "live-20261213-1" / "pin.json").read_text(encoding="utf-8"))
        v2_pin = json.loads((rel_dir / "live-20261213-2" / "pin.json").read_text(encoding="utf-8"))
        v3_pin = json.loads((rel_dir / "live-20261213-3" / "pin.json").read_text(encoding="utf-8"))
        run_v3 = {"tag": "live-20261213-3", "legatus_tree": v3_leg, "protocol": 2}
        cfg_on = config.auto_upgrade_config({"auto_upgrade": {"enabled": True, "source": str(repo), "probation_seconds": 60}})

        def run_crash_case(previous_pin, *, activation, epoch, now_wall):
            release.write_pointers(self.state, {"active": v3_pin, "previous": previous_pin, "activation": activation})
            auto_upgrade.save_state(self.state, {
                **auto_upgrade.default_state(),
                "upgrade_attempt": {
                    "attempt_id": f"aid-{activation}",
                    "tag": "live-20261213-3",
                    "root_tree": v3_tree,
                    "legatus_tree": v3_leg,
                    "epoch": epoch,
                    "from_tag": "live-20261213-2",
                    "from_tree": v2_tree,
                    "boot_count": 1,
                    "started_at": now_wall - 10.0,
                    "checked_in": False,
                },
            })
            stop_ev = threading.Event()
            coord = auto_upgrade.AutoUpgradeCoordinator(
                self.state, self.cfg, cfg_on, {}, run_v3,
                service_managed=True, stop_event=stop_ev, clock=lambda: 100.0, wall_clock=lambda: now_wall,
            )
            coord.on_serving({"pid": os.getpid(), "activation": activation, "tree": v3_tree})
            return coord, stop_ev

        def assert_unavailable(coord, stop_ev):
            snap = coord.snapshot()
            self.assertEqual(snap["status"], "probation_rollback_unavailable")
            self.assertEqual(snap["blocker"], "no_previous_release")
            self.assertFalse(coord.rollback_exit_requested)
            self.assertFalse(stop_ev.is_set())
            self.assertEqual(release.read_pointers(self.state)["active"]["tag"], "live-20261213-3")
            st = auto_upgrade.load_state(self.state)
            self.assertTrue(st["paused"])
            self.assertEqual(st["pause_reason"], "probation_rollback_unavailable")
            self.assertEqual(st["blocked_targets"][f"live-20261213-3:{v3_tree}"]["reason"], "probation_crash_loop")
            self.assertEqual(st["consecutive_failures"], 1)
            self.assertIsNone(st["upgrade_attempt"])

        # Case 1: Valid v1 release that does not match recorded predecessor (from_tag/from_tree == v2).
        coord_wrong, stop_wrong = run_crash_case(v1_pin, activation="act-wrong", epoch=10, now_wall=2000.0)
        assert_unavailable(coord_wrong, stop_wrong)

        # Case 2: Matching v2 pointer whose installed payload on disk was tampered with.
        v2_entry = rel_dir / "live-20261213-2" / "connectors" / "legatus" / "scripts" / "legatus.py"
        v2_scripts = v2_entry.parent
        orig_entry_mode = v2_entry.stat().st_mode
        orig_dir_mode = v2_scripts.stat().st_mode
        orig_bytes = v2_entry.read_bytes()
        try:
            if os.name != "nt":
                v2_scripts.chmod(0o700)
            v2_entry.chmod(0o600)
            v2_entry.write_bytes(orig_bytes + b"\n# tampered\n")
            coord_tamper, stop_tamper = run_crash_case(v2_pin, activation="act-tamper", epoch=11, now_wall=2010.0)
            assert_unavailable(coord_tamper, stop_tamper)
        finally:
            v2_entry.write_bytes(orig_bytes)
            v2_entry.chmod(stat.S_IMODE(orig_entry_mode))
            if os.name != "nt":
                v2_scripts.chmod(stat.S_IMODE(orig_dir_mode))

        # Case 3: Matching v2 pointer whose release directory is missing on disk -> unavailable (not pending shutdown).
        auto_upgrade._rmtree_sealed(rel_dir / "live-20261213-2")
        try:
            coord_missing, stop_missing = run_crash_case(v2_pin, activation="act-missing", epoch=12, now_wall=2020.0)
            assert_unavailable(coord_missing, stop_missing)
        finally:
            release.stage(repo, "live-20261213-2", v2_tree, rel_dir)

        # Case 4: Intact, matching v2 predecessor -> verified under manage.lock and rolled back cleanly.
        real_verify = release.verify_at
        verify_calls = []

        def verify_under_lock(path, pin):
            with self.assertRaisesRegex(ValueError, "another host operation already holds the lock"):
                with host.exclusive(self.state / "manage.lock"):
                    pass
            verify_calls.append((Path(path), pin["tag"]))
            return real_verify(path, pin)

        with patch.object(release, "verify_at", side_effect=verify_under_lock):
            coord_ok, stop_ok = run_crash_case(v2_pin, activation="act-ok", epoch=13, now_wall=2030.0)
        self.assertEqual(len(verify_calls), 1)
        self.assertEqual(verify_calls[0][1], "live-20261213-2")
        self.assertEqual(coord_ok.snapshot()["status"], "probation_rolled_back")
        self.assertTrue(coord_ok.rollback_exit_requested)
        self.assertTrue(stop_ok.is_set())
        ptrs_ok = release.read_pointers(self.state)
        self.assertEqual(ptrs_ok["active"], v2_pin)
        self.assertIsNone(ptrs_ok["previous"])
        st_ok = auto_upgrade.load_state(self.state)
        self.assertEqual(st_ok["blocked_targets"][f"live-20261213-3:{v3_tree}"]["reason"], "probation_crash_loop")
        self.assertEqual(st_ok["consecutive_failures"], 1)
        self.assertIsNone(st_ok["upgrade_attempt"])


if __name__ == "__main__":
    unittest.main()
