"""Unit and loopback tests for Task #369 Part B read-only host.json snapshots."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from legatuslib import config, host as host_mod, host_config_snapshot as snap, policy, session as session_mod
from legatuslib.claude import ClaudeSession
from legatuslib.connector import LyraError, store
from legatuslib.host_metrics import HostMetricsCache
from legatuslib.openai_local import OpenAILocalSession
from legatuslib.session import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "server" / "tests"))
import test_server as fixture


EXPECTED_HOST_SHARED_KEYS = frozenset({
    "permission_policy",
    "teammate_policy",
    "guest_policy",
    "teammate_unrestricted",
    "full_access_senders",
    "auto_upgrade_enabled",
    "restart_mode",
    "max_turn_seconds",
    "guardrail_enabled",
    "drain_seconds",
    "compact_timeout_seconds",
    "auto_compact_min_turns",
    "watchdog_triage",
    "watchdog_triage_seconds",
    "watchdog_triage_timeout_seconds",
    "watchdog_silence",
    "watchdog_silence_alert_seconds",
    "watchdog_silence_cancel_seconds",
    "coalesce_limit",
    "report_local_activity",
    "workspaces_count",
})


def _base_doc(root, *, workspace=None, profile_dir=None, extra_host=None, extra_provider=None, extra_session=None):
    ws_root = root / "ws-root"
    ws_root.mkdir(parents=True, exist_ok=True)
    ws = workspace or (ws_root / "secret-project-alpha")
    ws.mkdir(parents=True, exist_ok=True)
    prof = profile_dir or (root / "claude-profile")
    config.private_directory(prof)
    provider = {
        "kind": "claude",
        "command": ["/opt/secret-home/bin/claude"],
        "profile_dir": str(prof),
        "env": {"ANTHROPIC_API_KEY": "placeholder-api-key-value"},
    }
    if extra_provider:
        provider.update(extra_provider)
    session = {
        "handle": "alpha",
        "provider": "claude",
        "workspace": str(ws),
        "env": {"MY_SECRET_TOKEN": "tok-super-secret-value"},
    }
    if extra_session:
        session.update(extra_session)
    doc = {
        "server": "https://lyra.example",
        "workspaces": [str(ws_root)],
        "providers": {"claude": provider},
        "sessions": [session],
    }
    if extra_host:
        doc.update(extra_host)
    return doc, ws, prof


class HostConfigSanitizerTests(unittest.TestCase):
    def test_command_basename_allowlist_and_custom_fallback(self):
        cases = [
            (["/opt/demo/.local/bin/claude"], "claude", "claude"),
            ([r"C:\opt\demo\bin\codex.exe", "app-server"], "codex", "codex"),
            (["/opt/venv/bin/python3.12", "-m", "agent"], "acp", "python3"),
            (["/opt/venv/bin/python2.7", "run.py"], "acp", "python"),
            (["/usr/local/bin/deepseek-harness-acp"], "acp", "deepseek-harness-acp"),
            (["/opt/demo/custom-wrapper-secret"], "acp", "Custom"),
            (["/opt/demo/user@host-bin"], "acp", "Custom"),
            (["relative/../weird"], "acp", "Custom"),
            (["   "], "acp", "Custom"),
            (["/opt/bin/claude"], "openai_local", None),
            ([], "acp", None),
        ]
        for argv, kind, expected in cases:
            with self.subTest(argv=argv, kind=kind):
                out = snap.sanitize_command_basename(argv, kind)
                self.assertEqual(out, expected)
                if out is not None:
                    self.assertNotIn("/", out)
                    self.assertNotIn("\\", out)
                    self.assertNotIn("@", out)

    def test_model_allowlist_and_custom_unknown_fallback(self):
        cases = [
            (None, "Unknown"),
            ("", "Unknown"),
            ("   ", "Unknown"),
            ("opus", "opus"),
            ("claude-opus-5-5", "claude-opus-5-5"),
            ("claude-sonnet-4-6", "claude-sonnet-4-6"),
            ("gpt-5.4", "gpt-5.4"),
            ("o3-mini", "o3-mini"),
            ("gemini-2.5-pro", "gemini-2.5-pro"),
            ("grok-4.7-build-fast", "grok-4.7-build-fast"),
            ("qwen4", "qwen4"),
            ("Qwen4-35B-A3B", "Qwen4-35B-A3B"),
            ("qwen3-coder-30b", "qwen3-coder-30b"),
            ("deepseek-chat", "deepseek-chat"),
            ("kimi-k2", "kimi-k2"),
            ("kimi-k2-0905-preview", "kimi-k2-0905-preview"),
            ("kimi-for-coding", "kimi-for-coding"),
            ("llama-3.3-70b-instruct", "llama-3.3-70b-instruct"),
            ("claude-fable-5-2", "claude-fable-5-2"),
            ("claude-opus-4-20250514", "claude-opus-4-20250514"),
            ("gpt-5.3-codex-spark", "gpt-5.3-codex-spark"),
            ("gpt-6.2-astra", "gpt-6.2-astra"),
            ("gemini-4-neon-xhigh", "gemini-4-neon-xhigh"),
            ("command-r-plus", "command-r-plus"),
            ("Neon", "Neon"),
            ("qwen4-seminar-blue", "Custom"),
            ("qwen4-project-indigo", "Custom"),
            ("gpt-5-secret-host", "Custom"),
            ("gpt-5.4.internal", "Custom"),
            ("gemini-flash-worker-agy", "Custom"),
            ("claude", "Custom"),
            ("org-secret/claude-opus-5-5", "Custom"),
            ("alice@example.com", "Custom"),
            ("gpt-5:latest", "Custom"),
            ("gpt-5..evil", "Custom"),
            ("internal-codename-xyz", "Custom"),
            ("claude-" + "a" * 70, "Custom"),
            ("claude-\u2603", "Custom"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                out = snap.sanitize_model(raw)
                self.assertEqual(out, expected)
                self.assertNotIn("/", out)
                self.assertNotIn("\\", out)
                self.assertNotIn("@", out)
                self.assertNotIn(":", out)

    def test_provider_effort_cli_version_and_senders(self):
        self.assertEqual(snap.sanitize_provider({"lyra_provider": "Anthropic"}), "anthropic")
        self.assertEqual(snap.sanitize_provider({"lyra_provider": "my-private-gw"}), "Custom")
        self.assertEqual(snap.sanitize_provider({"lyra_provider": "", "provider": ""}), "Unknown")
        self.assertEqual(snap.sanitize_provider_kind("claude"), "claude")
        self.assertEqual(snap.sanitize_provider_kind("mystery"), "Unknown")
        self.assertEqual(snap.sanitize_effort("xhigh"), "XHigh")
        self.assertIsNone(snap.sanitize_effort("ultra-secret"))
        self.assertEqual(snap.sanitize_cli_version("2.1.4"), "2.1.4")
        self.assertEqual(snap.sanitize_cli_version("0.174.0-alpha.17"), "0.174.0-alpha.17")
        self.assertEqual(snap.sanitize_cli_version("openai-local-1"), "openai-local-1")
        self.assertIsNone(snap.sanitize_cli_version("unknown"))
        self.assertIsNone(snap.sanitize_cli_version("1.0/secret@host"))
        self.assertEqual(snap.sanitize_full_access_senders(["agent", "dario", "owner", "owner"]), ["owner", "agent"])
        self.assertEqual(snap.sanitize_full_access_senders(["dario"]), ["owner"])


class HostConfigProvenanceAndPrivacyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.old_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "LYRA_LEGATUS_STATE_DIR", "LYRA_LEGATUS_CONFIG")}
        os.environ["HOME"] = str(self.home)
        os.environ["USERPROFILE"] = str(self.home)
        os.environ["LYRA_LEGATUS_STATE_DIR"] = str(self.root / "state")
        os.environ["LYRA_LEGATUS_CONFIG"] = str(self.root / "host.json")
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_policy_provenance_guest_host_only_and_turn_policy_parity(self):
        self.assertIs(session_mod.turn_policy, policy.turn_policy)
        doc, _, _ = _base_doc(
            self.root,
            extra_host={
                "permission_policy": "full_access",
                "guest_policy": "read_only",
                "teammate_unrestricted": True,
                "full_access_senders": ["owner", "agent"],
            },
            extra_provider={"allow_bypass": True},
            extra_session={
                "teammate_policy": "full_access",
                # Ignored for guest_policy because config.py keeps guest_policy host-only.
                "guest_policy": "allow_all",
            },
        )
        cfg = config.validate(doc)["alpha"]
        snapshot, fp, host_fp = snap.HostConfigTracker(cfg).build(
            attached=True,
            model="claude-opus-5-5",
            effort="xhigh",
            cli_version="2.1.4",
            auto_compact_pct=85,
            guest_turns=True,
            guest_backend="claude",
            guest_widget_actions=True,
            guest_quarantined=False,
            enforces_read_permission=True,
            protected_dirs_count=3,
            allowed_read_roots_count=5,
        )
        self.assertEqual(snapshot["format_version"], 1)
        self.assertEqual(snapshot["policies"], {
            "permission_policy": {"value": "full_access", "source": "host"},
            "teammate_policy": {"value": "full_access", "source": "session"},
            "guest_policy": {"value": "read_only", "source": "host"},
            "allow_bypass": {"value": True, "source": "provider"},
            "teammate_unrestricted": {"value": True, "source": "host"},
            "shell_tool": {"value": None, "source": "default"},
            "full_access_senders": {"value": ["owner", "agent"], "source": "host"},
        })
        self.assertIs(type(snapshot["policies"]["allow_bypass"]["value"]), bool)
        self.assertEqual(snapshot["effective_permissions"], {
            "owner": session_mod.turn_policy(cfg, "owner"),
            "agent": session_mod.turn_policy(cfg, "agent"),
            "system": session_mod.turn_policy(cfg, "system"),
            "guest": session_mod.turn_policy(cfg, "guest"),
        })
        self.assertEqual(snapshot["effective_permissions"]["agent"], "full_access")
        self.assertEqual(snapshot["effective_permissions"]["system"], "workspace_write")
        self.assertEqual(snapshot["effective_permissions"]["guest"], "read_only")
        self.assertEqual(snapshot["guest_isolation"], {
            "guest_turns": True,
            "guest_tool_mode": "none",
            "guest_backend": "claude",
            "guest_widget_actions": True,
            "guest_quarantined": False,
            "enforces_read_permission": True,
        })
        self.assertEqual(snapshot["runtime"], {
            "provider": "anthropic",
            "provider_kind": "claude",
            "command_basename": "claude",
            "cli_version": "2.1.4",
            "model": "claude-opus-5-5",
            "effort": "XHigh",
            "attached": True,
        })
        self.assertEqual(snapshot["workspace"], {
            "configured": True,
            "shared": False,
            "protected_dirs_count": 3,
            "allowed_read_roots_count": 5,
        })
        self.assertEqual(len(fp), 8)
        self.assertEqual(len(host_fp), 8)
        self.assertEqual(snapshot["fingerprint"], fp)
        self.assertEqual(snapshot["host_fingerprint"], host_fp)

        encoded = snap.canonical_bytes(snapshot)
        self.assertLessEqual(len(encoded), snap.MAX_SNAPSHOT_BYTES)
        blob = encoded.decode("utf-8")
        for forbidden in (
            "secret-project-alpha",
            str(self.root),
            "placeholder-api-key-value",
            "tok-super-secret-value",
            "/opt/secret-home/bin/claude",
            "alpha",
            '"env"',
            '"argv"',
        ):
            self.assertNotIn(forbidden, blob)

    def test_defaults_openai_local_shell_tool_and_codex_ceiling(self):
        ws = self.root / "local-ws"
        ws.mkdir()
        local_doc = {
            "server": "https://lyra.example",
            "workspaces": [str(self.root)],
            "providers": {
                "local": {
                    "kind": "openai_local",
                    "base_url": "http://127.0.0.1:8080/v1",
                    "shell_tool": False,
                    "request_timeout_seconds": 120,
                },
                "codex": {
                    "kind": "codex",
                    "command": [sys.executable, "app-server"],
                },
            },
            "sessions": [
                {"handle": "loc", "provider": "local", "workspace": str(ws), "shell_tool": True},
                {"handle": "cdx", "provider": "codex", "workspace": str(ws), "permission_policy": "allow_all"},
            ],
        }
        validated = config.validate(local_doc)
        loc_snap, _, _ = snap.HostConfigTracker(validated["loc"]).build(
            attached=True,
            model="qwen3-coder-30b",
            effort="medium",
            cli_version="openai-local-1",
            guest_turns=True,
            guest_backend="openai_local",
            guest_widget_actions=True,
            guest_quarantined=False,
            enforces_read_permission=True,
        )
        self.assertEqual(loc_snap["policies"]["guest_policy"], {"value": "deny_all", "source": "default"})
        self.assertEqual(loc_snap["policies"]["shell_tool"], {"value": True, "source": "session"})
        self.assertEqual(loc_snap["runtime"]["command_basename"], None)
        self.assertEqual(loc_snap["operations"]["request_timeout_seconds"], 120)
        self.assertTrue(loc_snap["workspace"]["shared"])

        cdx_snap, _, _ = snap.HostConfigTracker(validated["cdx"]).build(
            attached=False, model=None, effort=None, guest_turns=False, guest_backend="none",
        )
        self.assertEqual(cdx_snap["effective_permissions"]["owner"], "allow_all")
        self.assertEqual(cdx_snap["effective_permissions"]["agent"], "workspace_write")
        self.assertEqual(cdx_snap["effective_permissions"]["system"], "workspace_write")
        self.assertEqual(cdx_snap["effective_permissions"]["guest"], "deny_all")
        self.assertTrue(cdx_snap["workspace"]["shared"])

    def test_workspace_guard_counts_hide_paths(self):
        ws = self.root / "guard-ws"
        ws.mkdir()
        prof = self.root / "guard-prof"
        config.private_directory(prof)
        att = self.root / "state" / "sessions" / "a" / "attachments"
        config.private_directory(att)
        host_adapter = ClaudeSession(ws, lambda _e: None, host_mode=True, attachments_dir=att)
        p_cnt, r_cnt = snap.workspace_guard_counts(host_adapter)
        self.assertEqual(p_cnt, 2)
        self.assertGreaterEqual(r_cnt, 5)

        iso_adapter = ClaudeSession(
            ws, lambda _e: None, host_mode=False, protected_dirs=(prof,),
            state_protected_dirs=(self.root / "host.json", self.root / "state"),
        )
        ip_cnt, ir_cnt = snap.workspace_guard_counts(iso_adapter)
        self.assertEqual(ip_cnt, 3)
        self.assertEqual(ir_cnt, 0)

        local_adapter = OpenAILocalSession(
            ws, lambda _e: None, base_url="http://127.0.0.1:8080/v1",
            protected_dirs=(self.root / "host.json", self.root / "state"),
        )
        lp_cnt, lr_cnt = snap.workspace_guard_counts(local_adapter)
        self.assertEqual(lp_cnt, 2)
        self.assertEqual(lr_cnt, 0)

    def test_fingerprint_vs_host_fingerprint_and_changed_since_load(self):
        doc, ws, prof = _base_doc(self.root)
        ws2 = ws.parent / "second-ws"
        ws2.mkdir()
        doc["sessions"].append({
            "handle": "beta",
            "provider": "claude",
            "workspace": str(ws2),
            "permission_policy": "deny_all",
        })
        cfg_file = self.root / "host.json"
        store.atomic_write_bytes(cfg_file, json.dumps(doc).encode(), private_acl=True)
        raw, path, st, loaded_at = config.read_host_with_stat(cfg_file)
        sessions = config.validate(raw, config_file=path, config_stat=st, loaded_at=loaded_at)
        ta = snap.HostConfigTracker(sessions["alpha"])
        tb = snap.HostConfigTracker(sessions["beta"])
        sa, fpa, hfpa = ta.build(attached=True, model="claude-opus-5-5", effort="high")
        sb, fpb, hfpb = tb.build(attached=False, model="claude-sonnet-4-6", effort="low")
        self.assertNotEqual(fpa, fpb)
        self.assertEqual(hfpa, hfpb)
        self.assertEqual(sa["loaded_at"], loaded_at)
        self.assertFalse(sa["changed_since_load"])

        # Corrupting host.json on disk updates stat() without reading contents and flips changed_since_load.
        time.sleep(0.01)
        store.atomic_write_bytes(cfg_file, b"{not json", private_acl=True)
        self.assertTrue(ta.changed_since_load())
        sa_changed, fpa_changed, hfpa_changed = ta.build(attached=True, model="claude-opus-5-5", effort="high")
        self.assertTrue(sa_changed["changed_since_load"])
        self.assertNotEqual(fpa_changed, fpa)
        self.assertEqual(hfpa_changed, hfpa)

        # Updating a shared host-level setting changes host_fingerprint.
        doc["guest_policy"] = "read_only"
        store.atomic_write_bytes(cfg_file, json.dumps(doc).encode(), private_acl=True)
        raw2, path2, st2, loaded2 = config.read_host_with_stat(cfg_file)
        sessions2 = config.validate(raw2, config_file=path2, config_stat=st2, loaded_at=loaded2)
        _, _, hfpa2 = snap.HostConfigTracker(sessions2["alpha"]).build(attached=True, model="claude-opus-5-5", effort="high")
        self.assertNotEqual(hfpa2, hfpa)

    def test_size_cap_rejects_oversized_snapshot(self):
        doc, _, _ = _base_doc(self.root)
        cfg = config.validate(doc)["alpha"]
        tracker = snap.HostConfigTracker(cfg)
        with patch.object(snap, "MAX_SNAPSHOT_BYTES", 128):
            with self.assertRaisesRegex(ValueError, "4096 bytes"):
                tracker.build(attached=True, model="claude-opus-5-5", effort="high")

    def test_max_turn_seconds_above_seven_days_preserved_and_fingerprinted(self):
        doc_unset, _, _ = _base_doc(self.root)
        cfg_unset = config.validate(doc_unset)["alpha"]
        tr_unset = snap.HostConfigTracker(cfg_unset)
        sn_unset, fp_unset, hfp_unset = tr_unset.build(attached=True, model="claude-opus-5-5", effort="high")

        doc_long, _, _ = _base_doc(self.root, extra_host={"max_turn_seconds": 691200})
        cfg_long = config.validate(doc_long)["alpha"]
        tr_long = snap.HostConfigTracker(cfg_long)
        sn_long, fp_long, hfp_long = tr_long.build(attached=True, model="claude-opus-5-5", effort="high")

        self.assertIsNone(sn_unset["operations"]["max_turn_seconds"])
        self.assertEqual(sn_long["operations"]["max_turn_seconds"], 691200)
        self.assertEqual(tr_long._host_shared["max_turn_seconds"], 691200)
        self.assertNotEqual(fp_long, fp_unset)
        self.assertNotEqual(hfp_long, hfp_unset)
        self.assertIsNone(snap._min_int(59, 60))
        self.assertIsNone(snap._min_int(True, 60))

    def test_read_host_with_stat_atomic_replacement_reports_drift(self):
        doc_ro, _, _ = _base_doc(self.root, extra_host={"permission_policy": "read_only"})
        doc_ww = {**doc_ro, "permission_policy": "workspace_write"}
        cfg_file = self.root / "host.json"
        store.atomic_write_bytes(cfg_file, json.dumps(doc_ro).encode(), private_acl=True)

        real_loads = json.loads
        swapped = {"done": False}

        def swap_before_loads(raw, *args, **kwargs):
            if not swapped["done"]:
                swapped["done"] = True
                time.sleep(0.01)
                store.atomic_write_bytes(cfg_file, json.dumps(doc_ww).encode(), private_acl=True)
            return real_loads(raw, *args, **kwargs)

        with patch.object(config.json, "loads", side_effect=swap_before_loads):
            raw, path, st, loaded_at = config.read_host_with_stat(cfg_file)
        sessions = config.validate(raw, config_file=path, config_stat=st, loaded_at=loaded_at)
        self.assertEqual(sessions["alpha"]["permission_policy"], "read_only")
        self.assertEqual(config.settings_json(cfg_file)["permission_policy"], "workspace_write")
        tracker = snap.HostConfigTracker(sessions["alpha"])
        self.assertTrue(tracker.changed_since_load())
        sn, _, _ = tracker.build(attached=True, model="claude-opus-5-5", effort="high")
        self.assertTrue(sn["changed_since_load"])

        if os.name != "nt":
            store.atomic_write_bytes(cfg_file, json.dumps(doc_ro).encode(), private_acl=True)
            real_fstat = os.fstat
            fd_swapped = {"done": False}

            def swap_while_open(fd):
                info = real_fstat(fd)
                if not fd_swapped["done"]:
                    fd_swapped["done"] = True
                    time.sleep(0.01)
                    store.atomic_write_bytes(cfg_file, json.dumps(doc_ww).encode(), private_acl=True)
                return info

            with patch.object(config.os, "fstat", side_effect=swap_while_open):
                raw_fd, path_fd, st_fd, loaded_fd = config.read_host_with_stat(cfg_file)
            sessions_fd = config.validate(raw_fd, config_file=path_fd, config_stat=st_fd, loaded_at=loaded_fd)
            self.assertEqual(sessions_fd["alpha"]["permission_policy"], "read_only")
            self.assertTrue(snap.HostConfigTracker(sessions_fd["alpha"]).changed_since_load())

        store.atomic_write_bytes(cfg_file, json.dumps(doc_ro).encode(), private_acl=True)
        real_settings_json = config.settings_json

        def monkeypatched_settings(target):
            data = real_settings_json(target)
            time.sleep(0.01)
            store.atomic_write_bytes(cfg_file, json.dumps(doc_ww).encode(), private_acl=True)
            return data

        with patch.object(config, "settings_json", side_effect=monkeypatched_settings):
            raw_mp, path_mp, st_mp, loaded_mp = config.read_host_with_stat(cfg_file)
        sessions_mp = config.validate(raw_mp, config_file=path_mp, config_stat=st_mp, loaded_at=loaded_mp)
        self.assertEqual(sessions_mp["alpha"]["permission_policy"], "read_only")
        self.assertTrue(snap.HostConfigTracker(sessions_mp["alpha"]).changed_since_load())

    def test_host_shared_21_key_allowlist_fingerprint_and_session_override_isolation(self):
        self.assertEqual(len(EXPECTED_HOST_SHARED_KEYS), 21)
        upgrade_src = self.root / "upgrade-repo-secret"
        upgrade_src.mkdir()
        ws2 = self.root / "ws-root-two-secret"
        ws2.mkdir()
        doc, _, _ = _base_doc(
            self.root,
            extra_host={
                "permission_policy": "workspace_write",
                "teammate_policy": "read_only",
                "guest_policy": "deny_all",
                "teammate_unrestricted": False,
                "full_access_senders": ["owner"],
                "auto_upgrade": {"enabled": True, "source": str(upgrade_src), "restart_mode": "stage_only"},
                "max_turn_seconds": 7200,
                "guardrails": True,
                "drain_seconds": 15,
                "compact_timeout_seconds": 180,
                "auto_compact_min_turns": 4,
                "watchdog_triage": True,
                "watchdog_triage_seconds": 120,
                "watchdog_triage_timeout_seconds": 45,
                "watchdog_silence": False,
                "watchdog_silence_alert_seconds": 600,
                "watchdog_silence_cancel_seconds": 1200,
                "coalesce_limit": 5,
                "report_local_activity": True,
            },
            extra_provider={"command": [sys.executable]},
            extra_session={
                "permission_policy": "full_access",
                "teammate_policy": "full_access",
                "teammate_unrestricted": True,
                "full_access_senders": ["owner", "agent"],
                "max_turn_seconds": 900,
                "guardrails": False,
            },
        )
        doc["workspaces"].append(str(ws2))
        cfg = config.validate(doc)["alpha"]
        tracker = snap.HostConfigTracker(cfg)
        snapshot, fp, host_fp = tracker.build(attached=True, model="claude-opus-5-5", effort="high")

        shared = snapshot["host_shared"]
        self.assertEqual(set(shared.keys()), EXPECTED_HOST_SHARED_KEYS)
        # Host-level shared values remain readable even when session overrides every overridable policy/op.
        self.assertEqual(snapshot["policies"]["permission_policy"], {"value": "full_access", "source": "session"})
        self.assertEqual(snapshot["policies"]["teammate_policy"], {"value": "full_access", "source": "session"})
        self.assertEqual(snapshot["policies"]["teammate_unrestricted"], {"value": True, "source": "session"})
        self.assertEqual(snapshot["policies"]["full_access_senders"], {"value": ["owner", "agent"], "source": "session"})
        self.assertEqual(shared, {
            "permission_policy": "workspace_write",
            "teammate_policy": "read_only",
            "guest_policy": "deny_all",
            "teammate_unrestricted": False,
            "full_access_senders": ["owner"],
            "auto_upgrade_enabled": True,
            "restart_mode": "stage_only",
            "max_turn_seconds": 7200,
            "guardrail_enabled": True,
            "drain_seconds": 15,
            "compact_timeout_seconds": 180,
            "auto_compact_min_turns": 4,
            "watchdog_triage": True,
            "watchdog_triage_seconds": 120,
            "watchdog_triage_timeout_seconds": 45,
            "watchdog_silence": False,
            "watchdog_silence_alert_seconds": 600,
            "watchdog_silence_cancel_seconds": 1200,
            "coalesce_limit": 5,
            "report_local_activity": True,
            "workspaces_count": 2,
        })
        self.assertEqual(snap.short_fingerprint(shared), host_fp)
        self.assertEqual(snapshot["host_fingerprint"], host_fp)
        unsigned = {k: v for k, v in snapshot.items() if k not in ("fingerprint", "host_fingerprint")}
        self.assertEqual(snap.short_fingerprint(unsigned), fp)
        self.assertEqual(snapshot["fingerprint"], fp)

        # Deep-copy guard: mutating returned host_shared does not alter tracker state.
        shared["full_access_senders"].append("agent")
        snapshot2, _, host_fp2 = tracker.build(attached=True, model="claude-opus-5-5", effort="high")
        self.assertEqual(snapshot2["host_shared"]["full_access_senders"], ["owner"])
        self.assertEqual(host_fp2, host_fp)

        encoded = snap.canonical_bytes(snapshot2)
        self.assertLessEqual(len(encoded), snap.MAX_SNAPSHOT_BYTES)
        blob = encoded.decode("utf-8")
        for forbidden in (
            str(self.root),
            "upgrade-repo-secret",
            "ws-root-two-secret",
            "secret-project-alpha",
            "placeholder-api-key-value",
            "tok-super-secret-value",
            sys.executable,
            '"env"',
            '"argv"',
        ):
            self.assertNotIn(forbidden, blob)

        # Fallback path without host_shared_config still emits the exact 21 keys and matching fingerprint.
        meta_no_shared = {k: v for k, v in cfg["_host_config_meta"].items() if k != "host_shared_config"}
        fallback_cfg = {**cfg, "_host_config_meta": meta_no_shared}
        fb_snap, _, fb_hfp = snap.HostConfigTracker(fallback_cfg).build(attached=False)
        self.assertEqual(set(fb_snap["host_shared"].keys()), EXPECTED_HOST_SHARED_KEYS)
        self.assertEqual(snap.short_fingerprint(fb_snap["host_shared"]), fb_hfp)
        self.assertLessEqual(len(snap.canonical_bytes(fb_snap)), snap.MAX_SNAPSHOT_BYTES)


class SessionHostConfigTransportTests(fixture.ServerCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.workspace = self.root / "work-secret-name"
        self.workspace.mkdir()
        self.state = self.root / "state"
        self.config_path = self.root / "host.json"
        self.old_env = {k: os.environ.get(k) for k in ("LYRA_LEGATUS_STATE_DIR", "LYRA_LEGATUS_CONFIG")}
        os.environ["LYRA_LEGATUS_STATE_DIR"] = str(self.state)
        os.environ["LYRA_LEGATUS_CONFIG"] = str(self.config_path)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _join_fresh(self, handles, *, extra_host=None):
        owner = self.owner()
        doc = {
            "server": self.base,
            "workspaces": [str(self.workspace)],
            "providers": {"agy": {"command": [sys.executable, "-c", "pass"]}},
            "sessions": [{"handle": h, "provider": "agy", "workspace": str(self.workspace)} for h in handles],
        }
        if extra_host:
            doc.update(extra_host)
        store.atomic_write_bytes(self.config_path, json.dumps(doc).encode(), private_acl=True)
        _, configs = config.load(migrate=True)
        pids = {}
        for h in handles:
            status, invite = owner.call("POST", "/api/v1/admin/invites", {"handle": h})
            self.assertEqual(status, 200, invite)
            pids[h] = session_mod.join(configs[h], invite["code"])
        return owner, pids, configs, doc

    def test_startup_steady_state_resend_needed_and_failure_resilience(self):
        _, _, configs, doc = self._join_fresh(["cfg-seat"])
        sent = []
        replies = [
            LyraError(503, "unavailable", "retry"),
            {"ok": True},
            {"ok": True, "host_config_needed": True},
            {"ok": True},
            {"ok": True},
        ]

        def fake_checkin(payload, timeout=None):
            sent.append(dict(payload))
            res = replies.pop(0)
            if isinstance(res, Exception):
                raise res
            return res

        cache = HostMetricsCache(sampler=lambda: {})

        async def exercise():
            w = Session(configs["cfg-seat"], asyncio.Event(), metrics_cache=cache)
            w.client.checkin = fake_checkin
            # 1. Startup failed check-in keeps full host_config pending.
            with self.assertRaises(LyraError):
                await w.checkin(w.presence(False, False))
            self.assertIn("host_config", sent[0])
            self.assertEqual(len(sent[0]["host_config_fingerprint"]), 8)
            self.assertEqual(len(sent[0]["host_config_host_fingerprint"]), 8)

            # 2. Retry still sends full host_config.
            await w.checkin(w.presence(False, False))
            self.assertIn("host_config", sent[1])
            fp = sent[1]["host_config_fingerprint"]

            # 3. Steady-state omits host_config, sends fingerprints only; server sets host_config_needed: true.
            await w.checkin(w.presence(False, False))
            self.assertNotIn("host_config", sent[2])
            self.assertEqual(sent[2]["host_config_fingerprint"], fp)
            self.assertEqual(sent[2]["host_config_host_fingerprint"], sent[1]["host_config_host_fingerprint"])

            # 4. host_config_needed: true triggers full resend even with unchanged fingerprint.
            await w.checkin(w.presence(False, False))
            self.assertIn("host_config", sent[3])
            self.assertEqual(sent[3]["host_config_fingerprint"], fp)

            # 5. Next steady-state returns to fingerprints only.
            await w.checkin(w.presence(False, False))
            self.assertNotIn("host_config", sent[4])
            self.assertEqual(sent[4]["host_config_fingerprint"], fp)

            # 6. File edit changes changed_since_load + fingerprint -> triggers full resend automatically.
            replies.append({"ok": True})
            time.sleep(0.01)
            doc["guest_policy"] = "read_only"
            store.atomic_write_bytes(self.config_path, json.dumps(doc).encode(), private_acl=True)
            await w.checkin(w.presence(False, False))
            self.assertIn("host_config", sent[5])
            self.assertTrue(sent[5]["host_config"]["changed_since_load"])
            self.assertNotEqual(sent[5]["host_config_fingerprint"], fp)

            # 7. Unexpected snapshot failure warns and never breaks heartbeat payloads.
            replies.append({"ok": True})
            with patch.object(w._host_config, "build", side_effect=RuntimeError("boom")):
                with self.assertLogs("legatuslib.session", level="WARNING"):
                    pres = w.presence(False, False)
                    await w.checkin(pres)
            self.assertNotIn("host_config", pres)
            self.assertEqual(pres["instance_id"], "legatus-cfg-seat")

        asyncio.run(exercise())

    def test_guest_quarantine_flag_and_live_pre_v53_loopback_checkin(self):
        owner, pids, configs, _ = self._join_fresh(["loop-seat"])
        cache = HostMetricsCache(sampler=lambda: {})

        async def exercise():
            w = Session(configs["loop-seat"], asyncio.Event(), metrics_cache=cache)
            first = w.presence(True, False)
            self.assertIn("host_config", first)
            self.assertFalse(first["host_config"]["guest_isolation"]["guest_quarantined"])
            self.assertNotIn("work-secret-name", json.dumps(first["host_config"]))
            ans1 = await w.checkin(first)
            self.assertTrue(ans1.get("ok"))

            second = w.presence(True, False)
            self.assertNotIn("host_config", second)
            self.assertEqual(second["host_config_fingerprint"], first["host_config_fingerprint"])
            ans2 = await w.checkin(second)
            self.assertTrue(ans2.get("ok"))

            # Creating the quarantine lock flips guest_quarantined and triggers a full resend.
            store.atomic_write_bytes(w.guest_lock, b"{}", private_acl=True)
            w._guest_locked = True
            third = w.presence(True, False)
            self.assertIn("host_config", third)
            self.assertTrue(third["host_config"]["guest_isolation"]["guest_quarantined"])
            self.assertFalse(third["host_config"]["guest_isolation"]["guest_turns"])
            self.assertFalse(third["host_config"]["guest_isolation"]["guest_widget_actions"])
            ans3 = await w.checkin(third)
            self.assertTrue(ans3.get("ok"))

        asyncio.run(exercise())
        view = self.app.presence_view(pids["loop-seat"])
        self.assertTrue(view["online"])
        self.assertNotIn("host_config", view)
        status, board = owner.call("GET", "/api/v1/board")
        self.assertEqual(status, 200, board)
        self.assertNotIn("work-secret-name", json.dumps(board))
        board_json = json.dumps(board)
        self.assertNotIn('"host_config"', board_json)
        self.assertNotIn('"host_shared"', board_json)
        self.assertNotIn('"host_summary"', board_json)
        self.assertNotIn('"host_fingerprint"', board_json)

    def test_host_run_backfills_config_stat_for_changed_since_load(self):
        _, _, configs, doc = self._join_fresh(["host-stat"])
        meta = dict(configs["host-stat"]["_host_config_meta"], config_file=None, config_stat=None)
        untracked = {**configs["host-stat"], "_host_config_meta": meta}
        captured = []

        class FakeSession:
            def __init__(self, cfg, stop, **_kwargs):
                captured.append(cfg)
                self.cfg = cfg
                self.status = {}

            async def run(self, once=False):
                return True

            def save(self, **_fields):
                pass

            async def interrupt(self, _reason="interrupt"):
                return True

            async def announce_draining(self):
                pass

        with patch.object(host_mod, "Session", FakeSession), \
             patch("legatuslib.release.running_release", return_value=None), \
             patch("legatuslib.release.announce_serving", return_value={"ok": True}):
            ok = asyncio.run(host_mod.run(self.state, {"host-stat": untracked}, once=True))
        self.assertTrue(ok)
        self.assertEqual(len(captured), 1)
        tracker = snap.HostConfigTracker(captured[0])
        self.assertFalse(tracker.changed_since_load())
        time.sleep(0.01)
        doc["guest_policy"] = "read_only"
        store.atomic_write_bytes(self.config_path, json.dumps(doc).encode(), private_acl=True)
        self.assertTrue(tracker.changed_since_load())

    def test_checkin_model_redaction_configured_and_local_props_discovery(self):
        owner = self.owner()
        doc = {
            "server": self.base,
            "workspaces": [str(self.workspace)],
            "providers": {
                "local_cfg": {
                    "kind": "openai_local",
                    "base_url": "http://127.0.0.1:8080/v1",
                    "model": "qwen4-seminar-blue",
                },
                "local_disc": {
                    "kind": "openai_local",
                    "base_url": "http://127.0.0.1:8081/v1",
                },
            },
            "sessions": [
                {"handle": "cfg-mod", "provider": "local_cfg", "workspace": str(self.workspace)},
                {"handle": "disc-mod", "provider": "local_disc", "workspace": str(self.workspace)},
            ],
        }
        store.atomic_write_bytes(self.config_path, json.dumps(doc).encode(), private_acl=True)
        _, configs = config.load(migrate=True)
        for handle in ("cfg-mod", "disc-mod"):
            status, invite = owner.call("POST", "/api/v1/admin/invites", {"handle": handle})
            self.assertEqual(status, 200, invite)
            session_mod.join(configs[handle], invite["code"])

        cache = HostMetricsCache(sampler=lambda: {})

        async def exercise():
            # 1. Configured unknown suffix model is sanitized to Custom at the check-in boundary.
            w_cfg = Session(configs["cfg-mod"], asyncio.Event(), metrics_cache=cache)
            pres_cfg = w_cfg.presence(True, False)
            self.assertEqual(pres_cfg["host_config"]["runtime"]["model"], "Custom")
            self.assertNotIn("qwen4-seminar-blue", json.dumps(pres_cfg["host_config"]))

            # 2. Local /props.model_path filename discovery with unknown suffix -> Custom.
            w_disc = Session(configs["disc-mod"], asyncio.Event(), metrics_cache=cache)

            def fake_get_unknown(_root, path, timeout=None):
                if path == "/props":
                    return {"model_path": "/opt/models/qwen4-project-indigo-Q4_K_M.gguf"}, {}, 200
                return {"data": []}, {}, 200

            with patch.object(w_disc.adapter, "_http_get_json_sync", side_effect=fake_get_unknown):
                info_unknown = w_disc.adapter._discover_sync()
            w_disc.adapter._apply_discovery(info_unknown, initial=True)
            self.assertEqual(w_disc.adapter.model, "qwen4-project-indigo")
            pres_disc = w_disc.presence(True, False)
            self.assertEqual(pres_disc["host_config"]["runtime"]["model"], "Custom")
            self.assertNotIn("qwen4-project-indigo", json.dumps(pres_disc["host_config"]))

            # 3. Recognized local /props.model_path filename remains intact.
            def fake_get_known(_root, path, timeout=None):
                if path == "/props":
                    return {"model_path": "/opt/models/Qwen4-35B-A3B-Q4_K_M.gguf"}, {}, 200
                return {"data": []}, {}, 200

            with patch.object(w_disc.adapter, "_http_get_json_sync", side_effect=fake_get_known):
                info_known = w_disc.adapter._discover_sync()
            w_disc.adapter._apply_discovery(info_known, initial=True)
            self.assertEqual(w_disc.adapter.model, "Qwen4-35B-A3B")
            pres_known = w_disc.presence(True, False)
            self.assertEqual(pres_known["host_config"]["runtime"]["model"], "Qwen4-35B-A3B")

        asyncio.run(exercise())

    def test_checkin_advertises_host_config_v1_capability_and_host_shared(self):
        _, _, configs, _ = self._join_fresh(["cap-seat"])
        sent = []
        cache = HostMetricsCache(sampler=lambda: {})

        def fake_checkin(payload, timeout=None):
            sent.append(dict(payload))
            return {"ok": True}

        async def exercise():
            w = Session(configs["cap-seat"], asyncio.Event(), metrics_cache=cache)
            w.client.checkin = fake_checkin

            first = w.presence(True, False)
            self.assertIs(first["capabilities"]["host_config_v1"], True)
            self.assertIn("host_config", first)
            shared = first["host_config"]["host_shared"]
            self.assertEqual(set(shared.keys()), EXPECTED_HOST_SHARED_KEYS)
            self.assertEqual(snap.short_fingerprint(shared), first["host_config_host_fingerprint"])
            self.assertEqual(first["host_config"]["host_fingerprint"], first["host_config_host_fingerprint"])
            encoded = snap.canonical_bytes(first["host_config"])
            self.assertLessEqual(len(encoded), snap.MAX_SNAPSHOT_BYTES)
            blob = encoded.decode("utf-8")
            for forbidden in ("work-secret-name", str(self.root), sys.executable, '"env"', '"argv"'):
                self.assertNotIn(forbidden, blob)
            await w.checkin(first)

            # Steady-state heartbeat omits host_config while still advertising host_config_v1.
            second = w.presence(True, False)
            self.assertIs(second["capabilities"]["host_config_v1"], True)
            self.assertNotIn("host_config", second)
            await w.checkin(second)

            # Snapshot builder failure still preserves host_config_v1 on presence payloads.
            with patch.object(w._host_config, "build", side_effect=RuntimeError("boom")):
                with self.assertLogs("legatuslib.session", level="WARNING"):
                    third = w.presence(False, False)
            self.assertIs(third["capabilities"]["host_config_v1"], True)
            self.assertNotIn("host_config", third)

        asyncio.run(exercise())
        self.assertEqual(len(sent), 2)


if __name__ == "__main__":
    unittest.main()
