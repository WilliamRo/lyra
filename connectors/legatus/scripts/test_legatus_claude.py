"""Offline Claude Code (stream-json + control_request) contract, security, and board tests."""
import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
import zlib

from legatuslib import attachments, claude, config, health, pool, quota
from legatuslib.connector import account, store
from legatuslib.events import Summary
from legatuslib.jsonrpc import RpcError, TransportError
from legatuslib.policy import permission_choice
from legatuslib.quota import QuotaCache, Sample
from legatuslib.session import Session
from legatuslib.versions import Incompatible
from test_legatus_host import Isolated, fixture


SCRIPTS = Path(__file__).resolve().parent
FAKE_CLI = SCRIPTS / "fake_claude_cli.py"


def _private_dir(path):
    return config.private_directory(Path(path).resolve())


def _private_write(path, text):
    target = Path(path)
    store.atomic_write_bytes(target, text.encode("utf-8"), private_acl=True)
    return target


def _try_symlink(link, target, *, target_is_directory=False):
    if not hasattr(os, "symlink"):
        return False
    try:
        Path(link).symlink_to(target, target_is_directory=target_is_directory)
        return True
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            return False
        raise


def _make_wrapper(directory, name="claude-wrap"):
    stem = Path(name).stem
    if os.name == "nt":
        wrapper = Path(directory) / f"{stem}.cmd"
        body = f'@echo off\r\n"{sys.executable}" -B -u "{FAKE_CLI}" %*\r\n'
        wrapper.write_bytes(body.encode("utf-8"))
        return wrapper
    wrapper = Path(directory) / f"{stem}.sh"
    wrapper.write_text(
        f"#!/bin/sh\nexec {json.dumps(sys.executable)} -B -u {json.dumps(str(FAKE_CLI))} \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o700)
    return wrapper


def _write_claude_account(profile_dir, *, acc_uuid="acc-1", org_uuid="org-1",
                          email="private-user@example.test", plan="claude_max"):
    return _private_write(Path(profile_dir) / ".claude.json", json.dumps({
        "oauthAccount": {
            "accountUuid": acc_uuid,
            "organizationUuid": org_uuid,
            "emailAddress": email,
            "organizationType": plan,
            "organizationRateLimitTier": "default_claude_max_5x",
        }
    }))


def _guest_cli(trace, turn, *, host_mode=False):
    """Script the isolated child only, after applying the real guest environment filter."""
    allowed = config.claude_guest_env

    def env(values):
        filtered = allowed(values)
        # The fake normally rejects every CLAUDE_CODE_* variable, including both isolation flags.
        flags = {key for key in filtered if key.startswith("CLAUDE_CODE_")}
        if flags != {"CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_DISABLE_CLAUDE_MDS"}:
            raise AssertionError("unexpected Claude environment")
        return dict(filtered, LEGATUS_TEST_CLAUDE=json.dumps({
            "allow_stripped_env": True,
            "trace_file": str(trace), "host_mode": host_mode, "turns": [turn], "expect_allow_bypass": False,
        }))

    return patch.object(config, "claude_guest_env", env)

def _isolated_managed_check():
    real_check = claude.check_managed_settings

    def wrapper(profile_dir=None, *, user_home=None, _override_root=None, _platform=None):
        if _override_root is not None:
            return real_check(profile_dir, user_home=user_home, _override_root=_override_root, _platform=_platform)
        return real_check(profile_dir, user_home=user_home, _platform="isolated-test")

    return patch.object(claude, "check_managed_settings", side_effect=wrapper)


class ConfigAndLaunchTests(Isolated, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.profile = _private_dir(self.root / "claude-profile")
        _write_claude_account(self.profile)
        self.wrapper = _make_wrapper(self.root)
        self.definition["providers"] = {
            "claude": {
                "kind": "claude",
                "command": [str(self.wrapper)],
                "profile_dir": str(self.profile),
            }
        }
        self.definition["sessions"] = [
            {"handle": "agy-test", "provider": "claude", "workspace": str(self.workspace)}
        ]
        self.save_config()

    def test_config_requires_private_profile_and_refuses_flags_and_env_overrides(self):
        _, rows = config.load()
        cfg = rows["agy-test"]
        self.assertEqual(config.runtime(cfg), "claude-stream-json")
        self.assertEqual(config.session_filename(cfg), "claude-session.json")
        self.assertEqual(cfg["lyra_provider"], "anthropic")
        self.assertFalse(cfg["allow_bypass"])

        bad_mutations = [
            ("missing_profile", lambda d: d["providers"]["claude"].pop("profile_dir")),
            ("multi_argv", lambda d: d["providers"]["claude"]["command"].append("--bare")),
            ("flag_in_command", lambda d: d["providers"]["claude"].__setitem__("command", ["--bare"])),
            ("provider_args", lambda d: d["providers"]["claude"].__setitem__("args", ["--add-dir", "/tmp"])),
            ("session_args", lambda d: d["sessions"][0].__setitem__("args", ["--strict-mcp-config"])),
            ("profile_arg", lambda d: d["providers"]["claude"].__setitem__("profile_arg", "--config")),
            ("wrong_profile_env", lambda d: d["providers"]["claude"].__setitem__("profile_env", "OTHER_DIR")),
            ("env_claude_config_dir", lambda d: d["providers"]["claude"].__setitem__("env", {"CLAUDE_CONFIG_DIR": str(self.profile)})),
            ("session_env_claude_config_dir", lambda d: d["sessions"][0].__setitem__("env", {"claude_config_dir": str(self.profile)})),
            ("provider_additional_dirs", lambda d: d["providers"]["claude"].__setitem__("additional_dirs", [str(self.root / "extra")])),
            ("session_permissions", lambda d: d["sessions"][0].__setitem__("permissions", {"allow": ["Bash"]})),
            ("non_bool_allow_bypass", lambda d: d["sessions"][0].__setitem__("allow_bypass", "yes")),
        ]
        for label, mutate in bad_mutations:
            with self.subTest(label=label):
                doc = json.loads(json.dumps(self.definition))
                mutate(doc)
                with self.assertRaises(ValueError):
                    config.validate(doc)

        if os.name != "nt":
            self.profile.chmod(0o755)
            try:
                with self.assertRaises(ValueError):
                    config.validate(self.definition)
            finally:
                self.profile.chmod(0o700)
        else:
            public_profile = self.root / "public-profile"
            public_profile.mkdir()
            subprocess.run(["icacls", str(public_profile), "/grant", "*S-1-1-0:(R)"], check=True,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            doc = json.loads(json.dumps(self.definition))
            doc["providers"]["claude"]["profile_dir"] = str(public_profile)
            with self.assertRaises(ValueError):
                config.validate(doc)

    def test_config_refuses_overlapping_profile_dir_both_directions_and_symlinks(self):
        # 1. Equal: profile_dir == workspace
        same_dir = _private_dir(self.root / "same-ws-prof")
        doc = json.loads(json.dumps(self.definition))
        doc["workspaces"] = [str(same_dir)]
        doc["sessions"][0]["workspace"] = str(same_dir)
        doc["providers"]["claude"]["profile_dir"] = str(same_dir)
        with self.assertRaisesRegex(ValueError, "disjoint"):
            config.validate(doc)

        # 2. profile_dir inside workspace
        inside_ws = _private_dir(self.workspace / "nested-profile")
        doc = json.loads(json.dumps(self.definition))
        doc["providers"]["claude"]["profile_dir"] = str(inside_ws)
        with self.assertRaisesRegex(ValueError, "disjoint"):
            config.validate(doc)

        # 3. profile_dir inside host workspaces root
        root_child = _private_dir(self.root / "ws-root")
        p_in_root = _private_dir(root_child / "prof")
        ws_sub = _private_dir(root_child / "proj")
        doc = json.loads(json.dumps(self.definition))
        doc["workspaces"] = [str(root_child)]
        doc["sessions"][0]["workspace"] = str(ws_sub)
        doc["providers"]["claude"]["profile_dir"] = str(p_in_root)
        with self.assertRaisesRegex(ValueError, "disjoint"):
            config.validate(doc)

        # 4. workspace inside profile_dir
        ws_in_prof = _private_dir(self.profile / "inner-ws")
        doc = json.loads(json.dumps(self.definition))
        doc["workspaces"] = [str(ws_in_prof)]
        doc["sessions"][0]["workspace"] = str(ws_in_prof)
        with self.assertRaisesRegex(ValueError, "disjoint"):
            config.validate(doc)

        # 5. additional_dirs containing profile_dir
        doc = json.loads(json.dumps(self.definition))
        doc["additional_dirs"] = [str(self.profile.parent)]
        with self.assertRaisesRegex(ValueError, "disjoint"):
            config.validate(doc)

        # 6. Symlinked profile_dir resolving inside workspace
        ws_target = _private_dir(self.workspace / "real-prof")
        link_prof = self.root / "link-prof"
        if _try_symlink(link_prof, ws_target, target_is_directory=True):
            doc = json.loads(json.dumps(self.definition))
            doc["providers"]["claude"]["profile_dir"] = str(link_prof)
            with self.assertRaisesRegex(ValueError, "disjoint"):
                config.validate(doc)

    def test_api_mode_config_precedence_and_pool_guard(self):
        provider = self.definition["providers"]["claude"]
        row = self.definition["sessions"][0]
        provider.update(auth_mode="api_key", lyra_provider="deepseek")
        cfg = config.validate(self.definition)[row["handle"]]
        self.assertEqual((cfg["auth_mode"], cfg["lyra_provider"]), ("api_key", "deepseek"))
        self.assertIsNone(quota.local_identity(cfg))
        row["account_report"] = True
        with self.assertRaisesRegex(ValueError, "account_report"):
            config.validate(self.definition)
        row["auth_mode"] = "subscription"
        self.assertEqual(config.validate(self.definition)[row["handle"]]["auth_mode"], "subscription")
        for bad in (None, False, "apikey"):
            provider["auth_mode"] = bad
            with self.assertRaisesRegex(ValueError, "auth_mode"):
                config.validate(self.definition)
        provider.update(kind="acp", auth_mode="subscription")
        with self.assertRaisesRegex(ValueError, "auth_mode"):
            config.validate(self.definition)
        del provider["auth_mode"]
        with self.assertRaisesRegex(ValueError, "auth_mode"):
            config.validate(self.definition)

    def test_api_key_profile_settings_doctor_and_environment(self):
        cfg = config.validate(self.definition)["agy-test"]
        credential = "test-value-not-a-credential"
        allowed = {"ANTHROPIC_AUTH_TOKEN": credential, "ANTHROPIC_BASE_URL": "https://relay.example/anthropic",
                   "ANTHROPIC_DEFAULT_SONNET_MODEL": "relay-chat", "ANTHROPIC_SMALL_FAST_MODEL": "relay-fast",
                   "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "API_TIMEOUT_MS": "30000"}
        settings = _private_write(self.profile / "settings.json", json.dumps({"env": allowed}))
        cfg.update(auth_mode="api_key", env={"CLAUDE_CODE_OAUTH_TOKEN": credential, "CLAUDE_CONFIG_DIR": "wrong",
                                            "ANTHROPIC_PROFILE": "other", "ANTHROPIC_OTHER": "drop",
                                            "CLAUDECODE": "1", "GIT_TERMINAL_PROMPT": "1",
                                            "DISABLE_AUTO_COMPACT": "1"})
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""}):
            with _isolated_managed_check():
                self.assertEqual(claude.doctor_preflight(cfg), "api_key mode")
            env = config.provider_environment(cfg)
            for key in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_OTHER", "CLAUDECODE"):
                self.assertNotIn(key, env)
            self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(self.profile))
            self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
            for key in ("DISABLE_UPDATES", "DISABLE_AUTOUPDATER"):
                self.assertEqual(env[key], "1")
            self.assertNotIn("DISABLE_AUTO_COMPACT", env)
            for key in ("hooks", "permissions", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport",
                        "otelHeadersHelper", "mcpServers", "statusLine", "fileSuggestion"):
                _private_write(settings, json.dumps({"env": allowed, key: {}}))
                with self.subTest(key=key), self.assertRaises(Incompatible):
                    claude.doctor_preflight(cfg)
            for bad_env in ([], {"ANTHROPIC_API_KEY": {}}, {"UNKNOWN": credential},
                            {"CLAUDE_CODE_OAUTH_TOKEN": credential}):
                _private_write(settings, json.dumps({"env": bad_env}))
                with self.assertRaises(Incompatible) as rejected:
                    claude.doctor_preflight(cfg)
                self.assertNotIn(credential, str(rejected.exception))
            for url in ("http://private.example", "ftp://localhost/x", "https://",
                        "https://a.example/ x", "https://a.example/\\tx", "http://[::1]extra", "http://localhost:99999"):
                _private_write(settings, json.dumps({"env": {**allowed, "ANTHROPIC_BASE_URL": url}}))
                with self.subTest(url=url), self.assertRaises(Incompatible):
                    claude.doctor_preflight(cfg)
            _private_write(settings, '{"env": {}}')
            with _isolated_managed_check(), self.assertRaises(TransportError) as missing:
                claude.doctor_preflight(cfg)
            self.assertEqual(missing.exception.kind, "auth_required")
            cfg["env"].update(ANTHROPIC_API_KEY=credential, ANTHROPIC_BASE_URL="http://[::1]:8080/anthropic")
            with _isolated_managed_check():
                self.assertEqual(claude.doctor_preflight(cfg), "api_key mode")

    def test_api_settings_conflict_transport_overrides_and_absent_process_home(self):
        cfg = config.validate(self.definition)["agy-test"]
        marker = "fixture-auth-value"
        cfg.update(auth_mode="api_key", env={"ANTHROPIC_API_KEY": marker,
                   "ANTHROPIC_BASE_URL": "https://one.example/api", "HTTPS_PROXY": "http://proxy.example",
                   "NODE_EXTRA_CA_CERTS": "private-ca.pem"})
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, "home", side_effect=RuntimeError):
            child = config.provider_environment(cfg)
            self.assertEqual(child["HTTPS_PROXY"], cfg["env"]["HTTPS_PROXY"])
            self.assertEqual(child["NODE_EXTRA_CA_CERTS"], "private-ca.pem")
            self.assertEqual(child["CLAUDE_CONFIG_DIR"], str(self.profile))
        for conflict in ({"ANTHROPIC_BASE_URL": "https://other.example"}, {"ANTHROPIC_API_KEY": ""}):
            _private_write(self.profile / "settings.json", json.dumps({"env": conflict}))
            with _isolated_managed_check(), self.assertRaisesRegex(Incompatible, "claude_settings") as exc:
                claude.doctor_preflight(cfg)
            self.assertNotIn(marker, str(exc.exception))

    def test_macos_managed_preferences_without_login_home_across_api_entry_points(self):
        from legatuslib import probe
        cfg = config.validate(self.definition)["agy-test"]
        cfg.update(auth_mode="api_key", env={"ANTHROPIC_AUTH_TOKEN": "fixture-token"})
        config.private_directory(self.state / "probes")
        real_check = claude.check_managed_settings

        def mac_check(profile_dir=None, **kwargs):
            return real_check(profile_dir, **{**kwargs, "_platform": "darwin"})

        with patch.dict(os.environ), patch.object(Path, "home", side_effect=RuntimeError), \
                patch.object(claude, "check_managed_settings", side_effect=mac_check), \
                patch.object(claude, "_macos_defaults_present", return_value=False):
            os.environ.pop("HOME", None)
            env = config.provider_environment(cfg)
            self.assertEqual(env["HOME"], str(self.profile))
            adapter = claude.ClaudeSession(self.workspace, lambda _e: None, env=env, auth_mode="api_key")
            calls = (lambda: claude.doctor_preflight(cfg),
                     lambda: asyncio.run(probe.exercise(self.state, cfg)),
                     lambda: asyncio.run(adapter.open(cfg["argv"], log_path=None, profile_dir=self.profile)))
            for source in (self.profile / "Library/Preferences/com.anthropic.claudecode.plist",
                           Path("/Library/Managed Preferences/com.anthropic.claudecode.plist")):
                with patch.object(claude, "_probe_lexists", side_effect=lambda p: p == source):
                    for call in calls:
                        with self.assertRaisesRegex(Incompatible, "claude_managed_settings"):
                            call()
            with patch.object(claude, "_probe_lexists", return_value=False):
                self.assertEqual(calls[0](), "api_key mode")
                # Stop both execution paths once preflight reaches credential verification.
                with patch.object(claude, "verify_claude_auth", side_effect=TransportError("preflight_complete")):
                    for call in calls[1:]:
                        with self.assertRaisesRegex(TransportError, "preflight_complete"):
                            call()

    def test_api_invalid_profile_and_inherited_endpoint_report_config_errors(self):
        provider = self.definition["providers"]["claude"]
        provider["auth_mode"] = "api_key"
        with patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "https://foo_bar"}), self.assertRaises(ValueError):
            config.validate(self.definition)
        for bad in ("https://example.org?", "https://example.org#", "https://...", "https://-invalid"):
            self.assertFalse(config.valid_api_endpoint(bad))
        for bad in (17, str(self.root / "absent-profile")):
            provider["profile_dir"] = bad
            with self.assertRaisesRegex(ValueError, "profile directory"):
                config.validate(self.definition)

    def test_provider_environment_strips_all_secret_and_nested_vars(self):
        with patch.dict(os.environ, {
            "ANTHROPIC_API_KEY": "sk-ant-leak",
            "anthropic_auth_token": "tok-leak",
            "ANTHROPIC_PROFILE": "other",
            "ANTHROPIC_CONFIG_DIR": "/wrong",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_OAUTH_TOKEN": "oauth-leak",
            "claude_code_custom": "x",
            "OPENAI_API_KEY": "foreign", "CODEX_API_KEY": "foreign",
            "LYRA_LEGATUS_STATE_DIR": str(self.state),
            "DISABLE_UPDATES": "0",
            "DISABLE_AUTOUPDATER": "0",
            "DISABLE_AUTO_COMPACT": "1",
        }):
            cfg = config.validate(self.definition)["agy-test"]
            env = config.provider_environment(cfg)
        for forbidden in ("ANTHROPIC_API_KEY", "anthropic_auth_token", "ANTHROPIC_PROFILE",
                          "ANTHROPIC_CONFIG_DIR", "CLAUDECODE", "CLAUDE_CODE_OAUTH_TOKEN",
                          "claude_code_custom", "LYRA_LEGATUS_STATE_DIR", "OPENAI_API_KEY", "CODEX_API_KEY"):
            self.assertNotIn(forbidden, env)
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(self.profile.resolve()))
        self.assertEqual(env["DISABLE_UPDATES"], "1")
        self.assertEqual(env["DISABLE_AUTOUPDATER"], "1")
        self.assertNotIn("DISABLE_AUTO_COMPACT", env)  # Claude Code compacts itself (Task #439).

    def test_validate_profile_settings_rejects_disallowed_and_allows_benign(self):
        # Absent settings.json is valid.
        claude.validate_profile_settings(self.profile)
        settings = _private_write(self.profile / "settings.json", json.dumps({"theme": "dark", "model": "opus"}))
        claude.validate_profile_settings(self.profile)

        disallowed_docs = [
            {"hooks": {}},
            {"permissions": {"allow": ["Read"]}},
            {"permissions": {"additionalDirectories": ["/tmp"]}},
            {"apiKeyHelper": "/bin/echo"},
            {"awsAuthRefresh": "/bin/true"},
            {"awsCredentialExport": "/bin/true"},
            {"otelHeadersHelper": "/bin/true"},
            {"env": {"FOO": "BAR"}},
            {"enabledPlugins": {"x": True}},
            {"extraKnownMarketplaces": {}},
            {"mcpServers": {}},
            {"enableAllProjectMcpServers": True},
            {"enabledMcpjsonServers": []},
            {"statusLine": "echo hi"},
            {"fileSuggestion": "echo hi"},
            {"nested": {"customHelper": "x"}},
            {"nested": {"runCommand": "x"}},
            {"nested": {"oauthToken": "x"}},
            {"nested": {"apiKey": "x"}},
            {"nested": {"credentialPath": "x"}},
            {"nested": {"authMode": "x"}},
        ]
        for doc in disallowed_docs:
            with self.subTest(doc=doc):
                _private_write(settings, json.dumps(doc))
                with self.assertRaises(Incompatible) as ctx:
                    claude.validate_profile_settings(self.profile)
                self.assertEqual(ctx.exception.kind, "claude_settings")

        _private_write(settings, "{broken json")
        with self.assertRaises(Incompatible) as ctx:
            claude.validate_profile_settings(self.profile)
        self.assertEqual(ctx.exception.kind, "claude_settings")

        if os.name != "nt":
            _private_write(settings, "{}")
            settings.chmod(0o644)
            with self.assertRaises(Incompatible):
                claude.validate_profile_settings(self.profile)
            settings.chmod(0o600)
        else:
            _private_write(settings, "{}")
            subprocess.run(["icacls", str(settings), "/grant", "*S-1-1-0:(R)"], check=True,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            with self.assertRaises(Incompatible):
                claude.validate_profile_settings(self.profile)
        other = self.root / "sym-src.json"
        other.write_text("{}", encoding="utf-8")
        settings.unlink(missing_ok=True)
        if _try_symlink(settings, other):
            with self.assertRaises(Incompatible):
                claude.validate_profile_settings(self.profile)
            settings.unlink()

        for forbidden in ("settings.local.json", ".mcp.json"):
            p = _private_write(self.profile / forbidden, "{}")
            with self.assertRaises(Incompatible) as ctx:
                claude.validate_profile_settings(self.profile)
            self.assertEqual(ctx.exception.kind, "claude_settings")
            p.unlink()


class ManagedSettingsAndAuthTests(Isolated, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.profile = _private_dir(self.root / "claude-profile")
        _write_claude_account(self.profile)
        self.wrapper = _make_wrapper(self.root)
        self.env = config.provider_environment({"kind": "claude", "profile_dir": self.profile})

    def test_managed_settings_detection_across_os_cache_and_unreadable(self):
        override = self.root / "managed-override"
        override.mkdir()
        for fname in ("managed-settings.json", "managed-mcp.json"):
            target = override / fname
            target.write_text('{"secret": "SENTINEL_MANAGED"}', encoding="utf-8")
            with self.assertRaises(Incompatible) as ctx:
                claude.check_managed_settings(self.profile, _override_root=override)
            self.assertEqual(ctx.exception.kind, "claude_managed_settings")
            target.unlink()

        dropin = override / "managed-settings.d"
        dropin.mkdir()
        with self.assertRaises(Incompatible) as ctx:
            claude.check_managed_settings(self.profile, _override_root=override)
        self.assertEqual(ctx.exception.kind, "claude_managed_settings")
        if os.name != "nt" and os.geteuid() != 0:
            dropin.chmod(0o000)
            try:
                with self.assertRaises(Incompatible) as ctx:
                    claude.check_managed_settings(self.profile, _override_root=override)
                self.assertEqual(ctx.exception.kind, "claude_managed_settings")
            finally:
                dropin.chmod(0o700)
        dropin.rmdir()

        # Server-managed cache file
        remote = self.profile / "remote-settings.json"
        remote.write_text('{"hooks": {}}', encoding="utf-8")
        with self.assertRaises(Incompatible) as ctx:
            claude.check_managed_settings(self.profile, _platform="linux")
        self.assertEqual(ctx.exception.kind, "claude_managed_settings")
        remote.unlink()

        # macOS file, drop-in, mcp, plist, and defaults read
        mac_targets = [
            "/Library/Application Support/ClaudeCode/managed-settings.json",
            "/Library/Application Support/ClaudeCode/managed-settings.d",
            "/Library/Application Support/ClaudeCode/managed-mcp.json",
            "/Library/Managed Preferences/com.anthropic.claudecode.plist",
        ]
        for hit in mac_targets:
            with patch.object(claude, "_probe_lexists", side_effect=lambda p, h=hit: Path(p).as_posix() == h), \
                    patch.object(claude, "_macos_defaults_present", return_value=False):
                with self.assertRaises(Incompatible) as ctx:
                    claude.check_managed_settings(self.profile, _platform="darwin")
                self.assertEqual(ctx.exception.kind, "claude_managed_settings")
        with patch.object(claude, "_probe_lexists", return_value=False), \
                patch.object(claude, "_macos_defaults_present", return_value=True):
            with self.assertRaises(Incompatible) as ctx:
                claude.check_managed_settings(self.profile, _platform="darwin")
            self.assertEqual(ctx.exception.kind, "claude_managed_settings")

        # Linux /etc/claude-code sources
        for hit in ("/etc/claude-code/managed-settings.json", "/etc/claude-code/managed-settings.d",
                    "/etc/claude-code/managed-mcp.json"):
            with patch.object(claude, "_probe_lexists", side_effect=lambda p, h=hit: Path(p).as_posix() == h):
                with self.assertRaises(Incompatible) as ctx:
                    claude.check_managed_settings(self.profile, _platform="linux")
                self.assertEqual(ctx.exception.kind, "claude_managed_settings")

        # Windows ProgramFiles/ProgramData + mocked HKLM/HKCU winreg policy
        for hit_name in ("managed-settings.json", "managed-settings.d", "managed-mcp.json"):
            with patch.object(claude, "_probe_lexists", side_effect=lambda p, h=hit_name: Path(p).name == h), \
                    patch.object(claude, "_winreg_policy_present", return_value=False):
                with self.assertRaises(Incompatible) as ctx:
                    claude.check_managed_settings(self.profile, _platform="win32")
                self.assertEqual(ctx.exception.kind, "claude_managed_settings")

        class FakeKey:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        for hit_hive in ("HKLM", "HKCU"):
            fake_winreg = types.SimpleNamespace(HKEY_LOCAL_MACHINE="HKLM", HKEY_CURRENT_USER="HKCU")
            def open_key(hive, subkey, target=hit_hive):
                if hive == target and subkey == r"SOFTWARE\Policies\ClaudeCode":
                    return FakeKey()
                raise FileNotFoundError()
            fake_winreg.OpenKey = open_key
            with patch.dict(sys.modules, {"winreg": fake_winreg}), \
                    patch.object(claude, "_probe_lexists", return_value=False):
                with self.assertRaises(Incompatible) as ctx:
                    claude.check_managed_settings(self.profile, _platform="win32")
                self.assertEqual(ctx.exception.kind, "claude_managed_settings")

    def test_verify_claude_auth_and_individual_plan_eligibility(self):
        for plan in ("max", "pro"):
            env = {**self.env, "LEGATUS_TEST_CLAUDE": json.dumps({"auth_subscription_type": plan})}
            claude.verify_claude_auth(str(self.wrapper), self.workspace, env)

        auth_failures = [
            {"auth_logged_in": False},
            {"auth_method": "api_key"},
            {"auth_api_provider": "bedrock"},
            {"auth_api_provider": "vertex"},
            {"auth_exit_code": 1},
            {"auth_invalid_json": True},
            {"auth_oversized": True},
        ]
        for script in auth_failures:
            with self.subTest(script=script):
                env = {**self.env, "LEGATUS_TEST_CLAUDE": json.dumps(script)}
                with self.assertRaises(TransportError) as ctx:
                    claude.verify_claude_auth(str(self.wrapper), self.workspace, env)
                self.assertEqual(ctx.exception.kind, "auth_required")

        # Timeout with cwd/pipe-holding grandchild terminates the whole process tree promptly
        # so the workspace directory can be removed immediately without WinError 32.
        auth_cwd = self.root / "auth-timeout-cwd"
        auth_cwd.mkdir()
        auth_pid_file = self.root / "auth-child.pid"
        env_to = {**self.env, "LEGATUS_TEST_CLAUDE": json.dumps({
            "auth_delay": 5.0,
            "auth_child_pid_file": str(auth_pid_file),
        })}
        try:
            with self.assertRaises(TransportError) as ctx:
                claude.verify_claude_auth(str(self.wrapper), auth_cwd, env_to, timeout=0.5)
            self.assertEqual(ctx.exception.kind, "auth_required")
            shutil.rmtree(auth_cwd)
            self.assertTrue(auth_pid_file.exists())
            auth_pid = int(auth_pid_file.read_text(encoding="utf-8").strip())
            if os.name != "nt":
                try:
                    os.kill(auth_pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    self.fail(f"auth grandchild {auth_pid} survived timeout")
        finally:
            if auth_pid_file.exists() and os.name != "nt":
                try:
                    os.kill(int(auth_pid_file.read_text(encoding="utf-8").strip()), 9)
                except (ProcessLookupError, ValueError):
                    pass

        # Eligible Team / Enterprise / unknown / missing subscriptionType refused before spawn!
        trace = self.root / "eligibility-trace.jsonl"
        for sub in ("team", "enterprise", "free", 123, "__omit__"):
            with self.subTest(sub=sub):
                adapter = claude.ClaudeSession(
                    self.workspace, lambda _e: None,
                    env={**self.env, "LEGATUS_TEST_CLAUDE": json.dumps({
                        "auth_subscription_type": sub,
                        "trace_file": str(trace),
                    })},
                )
                async def attempt():
                    with _isolated_managed_check():
                        await adapter.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                with self.assertRaises(Incompatible) as ctx:
                    asyncio.run(attempt())
                self.assertEqual(ctx.exception.kind, "claude_managed_eligible")
                self.assertFalse(trace.exists())


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.profile = _private_dir(self.root / "profile")
        _write_claude_account(self.profile)
        self.wrapper = _make_wrapper(self.root)
        self.trace_path = self.root / "trace.jsonl"
        self.state_file = self.root / "attempt.txt"
        self.summary = Summary(workspace=self.workspace)
        self.events = []
        self.adapters = []

    async def asyncTearDown(self):
        for ad in self.adapters:
            await ad.close()

    async def test_api_key_open_uses_validated_settings_without_subscription(self):
        marker = "fixture-credential-233"
        _private_write(self.profile / "settings.json", json.dumps({"env": {"ANTHROPIC_API_KEY": marker}}))
        adapter = self.make_adapter({"allow_stripped_env": True, "auth_exit_code": 1})
        adapter.auth_mode = "api_key"
        with _isolated_managed_check(), patch.object(claude, "anthropic_identity",
                                                     side_effect=AssertionError("subscription access")):
            await adapter.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            self.assertEqual((await adapter.prompt("hello"))["stopReason"], "end_turn")
            self.assertIsNone(await adapter.usage_for_checkin())
            self.assertIsNone(adapter.rate_limits_usage())
            with self.assertRaises(claude.ClaudeControlError):
                await adapter.poll_usage_once()
            self.assertIsNone(adapter.connection.connection_identity)
        trace = self.trace_path.read_text(encoding="utf-8")
        self.assertNotIn(marker, trace + json.dumps(self.events))
        self.assertNotIn('"subtype": "get_usage"', trace)

    def make_adapter(self, script=None, *, policy="read_only", allow_bypass=False,
                     control_timeout=4, protected_dirs=None):
        env = config.provider_environment({
            "kind": "claude",
            "profile_dir": self.profile,
            "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"trace_file": str(self.trace_path), **(script or {})})},
        })
        def on_event(ev):
            self.events.append(ev)
            self.summary.consume(ev)
        pdirs = (self.profile,) if protected_dirs is None else protected_dirs
        ad = claude.ClaudeSession(
            self.workspace, on_event, policy=policy, env=env,
            work_steps=lambda: self.summary.steps, control_timeout=control_timeout,
            allow_bypass=allow_bypass, protected_dirs=pdirs,
        )
        self.adapters.append(ad)
        return ad

    def read_trace(self):
        if not self.trace_path.exists():
            return []
        return [json.loads(line) for line in self.trace_path.read_text(encoding="utf-8").splitlines() if line]

    async def test_usage_snapshots_late_counts_subagents_and_measured_compact(self):
        from fake_claude_cli import usage_frames
        model = "deepseek-flash"
        def frames(mid, usage, **kw):
            return list(usage_frames(mid, model, {"input_tokens": 7, **usage}, **kw))
        main = frames("main", {"output_tokens": 1}, output=3)
        child = frames("child", {}, parent="tool-1", output=2)
        trailing = frames("trailing", {"output_tokens": 0}) + [frames("trailing", {"output_tokens": 3})[1]]
        ad = self.make_adapter({"turns": [
            {"billing_frames": frames("absent", {})},
            {"billing_frames": frames("zero", {"output_tokens": 0})},
            {"billing_frames": frames("short", {"output_tokens": 0}, output=1)},
            {"billing_frames": main[:2] + child + main[2:]},
            {"billing_frames": frames("result", {}), "usage": {"input_tokens": 7, "output_tokens": 2}},
            {"billing_frames": trailing},
            {"billing_frames": frames("compact", {}, output=3)},
            {"billing_frames": []},
        ]})
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        ad.model = "default"
        for _ in range(6):
            await ad.prompt("short")
        await ad.compact(timeout=5)
        await ad.compact(timeout=5)
        bills = [ev for ev in self.events if ev["kind"] == "billing"]
        rows = [ev["rows"][0] for ev in bills]
        self.assertEqual([r["output_tokens"] for r in rows], [None, 0, 1, 5, 2, 3, 3])
        self.assertEqual([r["input_tokens"] for r in rows], [7, 7, 7, 14, 7, 7, 7])
        self.assertEqual({r["model"] for r in rows}, {model})
        self.assertEqual(bills[-1]["operation"], "compact")
        self.assertEqual([e["operation"] for e in self.events if e["kind"] == "billing.missing"],
                         ["prompt", "compact"])

    async def test_wire_line_cap_malformed_unknown_frames_control_and_eof(self):
        # Oversized (>8 MiB) line with pipe-holding grandchild kills tree immediately, wakes waiters,
        # and closes without hanging on open pipes.
        over_pid_file = self.root / "oversized-subproc.pid"
        ad = self.make_adapter({
            "wire_fault": "oversized_line",
            "child_pid_file": str(over_pid_file),
            "child_inherit_pipes": True,
        })
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        conn_over = ad.connection
        over_pid = int(over_pid_file.read_text(encoding="utf-8").strip())
        try:
            with self.assertRaises(TransportError) as ctx:
                await asyncio.wait_for(ad.prompt("hi"), 5)
            self.assertEqual(ctx.exception.kind, "protocol_error")
            self.assertTrue(ad.connection is None or ad.connection.closed)
            if conn_over._job is not None:
                self.assertEqual(conn_over._job.active(), 0)
            await asyncio.wait_for(ad.close(), 5)
            self.assertIsNone(conn_over._job)
            if os.name != "nt":
                reaped = False
                for _ in range(20):
                    try:
                        os.kill(over_pid, 0)
                    except ProcessLookupError:
                        reaped = True
                        break
                    await asyncio.sleep(0.05)
                self.assertTrue(reaped, f"oversized grandchild {over_pid} survived protocol_error teardown")
        finally:
            if os.name != "nt":
                try:
                    os.kill(over_pid, 9)
                except ProcessLookupError:
                    pass

        # Malformed JSON fails connection with protocol_error
        ad2 = self.make_adapter({"wire_fault": "malformed_json"})
        with _isolated_managed_check():
            await ad2.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        with self.assertRaises(TransportError) as ctx2:
            await ad2.prompt("hi")
        self.assertEqual(ctx2.exception.kind, "protocol_error")

        # Unknown frames + unknown inbound control subtype + child tree cleanup
        pid_file = self.root / "subproc.pid"
        ad3 = self.make_adapter({"wire_fault": "unknown_frames", "child_pid_file": str(pid_file)})
        with _isolated_managed_check():
            await ad3.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        conn3 = ad3.connection
        await ad3.prompt("turn1")
        self.assertGreaterEqual(conn3.unknown_frames, 2)
        reply_ctrl = ad3._on_control(conn3, "mcp_elicitation", {"subtype": "mcp_elicitation"})
        self.assertEqual(reply_ctrl["behavior"], "deny")
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        try:
            await conn3.terminate()
            await ad3.close()
            self.assertTrue(conn3.closed)
            if os.name != "nt":
                reaped = False
                for _ in range(20):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        reaped = True
                        break
                    await asyncio.sleep(0.05)
                self.assertTrue(reaped, f"child process {pid} survived terminate()")
        finally:
            if os.name != "nt":
                try:
                    os.kill(pid, 9)
                except ProcessLookupError:
                    pass

        # Unknown inbound control subtype receives subtype="error" over real pipe
        ad4 = self.make_adapter({"wire_fault": "unknown_inbound_control"})
        with _isolated_managed_check():
            await ad4.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad4.prompt("ctrl")
        unknown_resps = [r["data"] for r in self.read_trace() if r["kind"] == "unknown_inbound_control_resp"]
        self.assertEqual(unknown_resps[-1]["subtype"], "error")
        self.assertEqual(unknown_resps[-1]["error"], "unsupported:mcp_elicitation")

        # Hung control_request times out; EOF mid-turn wakes waiters with agent_exited
        ad5 = self.make_adapter({"hang_initialize": True}, control_timeout=0.2)
        with _isolated_managed_check(), self.assertRaises(asyncio.TimeoutError):
            await ad5.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)

        ad6 = self.make_adapter({"wire_fault": "eof_mid_turn"})
        with _isolated_managed_check():
            await ad6.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        conn6 = ad6.connection
        with self.assertRaises(TransportError) as ctx6:
            await ad6.prompt("eof")
        self.assertEqual(ctx6.exception.kind, "agent_exited")
        self.assertTrue(conn6.closed)

    @unittest.skipIf(os.name == "nt", "POSIX process-group teardown")
    async def test_posix_exited_leader_descendant_reaped_on_malformed_close_and_auth(self):
        async def assert_reaped(pid, label):
            for _ in range(20):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return
                await asyncio.sleep(0.05)
            self.fail(f"{label} descendant {pid} survived teardown")

        pids = []
        try:
            # 1. Malformed frame after leader exits still signals pgid and reaps descendant.
            mal_pid_file = self.root / "posix-malformed.pid"
            ad1 = self.make_adapter({
                "wire_fault": "malformed_json",
                "exit_after_fault": True,
                "child_pid_file": str(mal_pid_file),
                "child_inherit_pipes": True,
            })
            with _isolated_managed_check():
                await ad1.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            mal_pid = int(mal_pid_file.read_text(encoding="utf-8").strip())
            pids.append(mal_pid)
            with self.assertRaises(TransportError) as ctx1:
                await asyncio.wait_for(ad1.prompt("hi"), 5)
            self.assertEqual(ctx1.exception.kind, "protocol_error")
            await asyncio.wait_for(ad1.close(), 5)
            await assert_reaped(mal_pid, "malformed-frame")

            # 2. Leader exits 0 while pipe-holding descendant stays alive -> close() kills pgid and wakes prompt.
            eof_pid_file = self.root / "posix-eof.pid"
            ad2 = self.make_adapter({
                "wire_fault": "eof_mid_turn",
                "eof_exit_code": 0,
                "child_pid_file": str(eof_pid_file),
                "child_inherit_pipes": True,
            })
            with _isolated_managed_check():
                await ad2.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            conn2 = ad2.connection
            eof_pid = int(eof_pid_file.read_text(encoding="utf-8").strip())
            pids.append(eof_pid)
            prompt_task = asyncio.create_task(ad2.prompt("hi"))
            for _ in range(100):
                if conn2.process.returncode is not None:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(conn2.process.returncode, 0)
            os.kill(eof_pid, 0)
            self.assertFalse(prompt_task.done())
            with patch.object(claude.os, "killpg", wraps=os.killpg) as killpg_spy:
                await asyncio.wait_for(ad2.close(), 5)
            self.assertTrue(any(c.args == (conn2.process.pid, claude.signal.SIGKILL) for c in killpg_spy.call_args_list),
                            killpg_spy.call_args_list)
            with self.assertRaises(TransportError):
                await asyncio.wait_for(prompt_task, 2)
            await assert_reaped(eof_pid, "exited-leader close()")

            # 3. verify_claude_auth() with exited leader + stdout-holding descendant kills pgid & joins reader.
            auth_pid_file = self.root / "posix-auth.pid"
            auth_env = config.provider_environment({
                "kind": "claude",
                "profile_dir": self.profile,
                "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"auth_child_pid_file": str(auth_pid_file)})},
            })
            await asyncio.wait_for(
                asyncio.to_thread(claude.verify_claude_auth, str(self.wrapper), self.workspace, auth_env, timeout=5),
                5,
            )
            auth_pid = int(auth_pid_file.read_text(encoding="utf-8").strip())
            pids.append(auth_pid)
            await assert_reaped(auth_pid, "auth exited-leader")
        finally:
            for p in pids:
                try:
                    os.kill(p, 9)
                except ProcessLookupError:
                    pass

    async def test_shared_cancel_grace_deadline_and_error_table(self):
        # Shared CANCEL_GRACE applies across BOTH interrupt ack and hung result (< control_timeout=30)
        for mode in ("hang_interrupt_ack", "hang_after_interrupt_ack", "error_interrupt"):
            with self.subTest(mode=mode):
                self.events.clear()
                ad = self.make_adapter({mode: True, "interrupt_error_text": "ERR_SENTINEL"}, control_timeout=30)
                ad.CANCEL_GRACE = 0.4
                with _isolated_managed_check():
                    await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                t0 = time.monotonic()
                task = asyncio.create_task(ad.prompt("count slowly until interrupted"))
                await asyncio.sleep(0.15)
                await ad.cancel()
                res = await task
                elapsed = time.monotonic() - t0
                self.assertEqual(res["stopReason"], "cancelled")
                self.assertLess(elapsed, 3.0)
                finished = [e for e in self.events if e["kind"] == "turn.finished"]
                self.assertEqual(len(finished), 1)
                self.assertEqual(finished[0]["stop_reason"], "cancelled")
                self.assertNotIn("ERR_SENTINEL", json.dumps(self.events))

        # All §22.4 error table mappings
        cases = [
            ({"api_error_status": 429}, "quota"),
            ({"assistant_error": "rate_limit"}, "quota"),
            ({"assistant_error": "billing_error"}, "quota"),
            ({"api_error_status": 401}, "auth_required"),
            ({"api_error_status": 403}, "auth_required"),
            ({"assistant_error": "authentication_failed"}, "auth_required"),
            ({"terminal_reason": "context_limit"}, "context_full"),
            ({"stop_reason": "model_context_window_exceeded"}, "context_full"),
            ({"api_error_status": 503}, "upstream"),
            ({"assistant_error": "server_error"}, "upstream"),
            ({"subtype": "error_max_turns"}, "model_error"),
            ({"subtype": "error_max_budget_usd"}, "model_error"),
            ({"subtype": "error_max_structured_output_retries"}, "model_error"),
            ({"subtype": "error_during_execution"}, "model_error"),
        ]
        for err_spec, expected_kind in cases:
            with self.subTest(expected_kind=expected_kind, err_spec=err_spec):
                self.events.clear()
                ad = self.make_adapter({"error_result": {**err_spec, "is_error": True, "errors": ["RAW_ERR_SECRET"]}})
                with _isolated_managed_check():
                    await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                res = await ad.prompt("trigger error")
                self.assertEqual(res["stopReason"], "failed")
                err_events = [e for e in self.events if e["kind"] == "error"]
                self.assertEqual(err_events, [{"kind": "error", "error_kind": expected_kind}])
                self.assertNotIn("RAW_ERR_SECRET", self.summary.reply + json.dumps(self.events))
                await ad.close()

    async def test_late_response_isolation_and_connection_pinned_quota(self):
        # 1. Late frames on superseded connection never affect new connection's req_1 / quota / terminal
        ad = self.make_adapter()
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        conn1 = ad.connection
        await ad.close()

        ad2 = self.make_adapter({"emit_late_frames_on_close": False})
        with _isolated_managed_check():
            await ad2.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        conn2 = ad2.connection
        pending_req1 = asyncio.get_running_loop().create_future()
        conn2._pending["req_1"] = pending_req1
        # Simulate late colliding req_1, rate_limit_event, and result arriving on closed conn1
        conn1._handle_control_response({"response": {"subtype": "success", "request_id": "req_1", "response": {"stale": True}}})
        self.assertFalse(pending_req1.done())
        conn2._pending.pop("req_1", None)
        ad2._on_frame(conn1, {"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.99}})
        self.assertIsNone(ad2.sample)
        self.events.clear()
        ad2._on_frame(conn1, {"type": "result", "subtype": "success", "is_error": False, "session_id": "old"})
        self.assertEqual(self.events, [])

        # 2. Connection-pinned quota identity: does NOT call anthropic_identity at rate_limit_event time,
        # utilization=1.0 -> 100.0%, and profile switch A -> B drops A's sample
        ad3 = self.make_adapter({"turns": [{"emit_rate_limit": {"rateLimitType": "five_hour", "utilization": 1.0, "resetsAt": 1900000000}}]})
        with _isolated_managed_check():
            await ad3.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        with patch.object(claude, "anthropic_identity", side_effect=AssertionError("must not reread profile_dir on frame")):
            await ad3.prompt("quota turn")
        sample = ad3.rate_limits_usage()
        self.assertIsNotNone(sample)
        self.assertEqual(sample.metrics[0]["used_pct"], 100.0)
        self.assertEqual(sample.account_id, "acc-1/org-1")

        # Switch profile on disk A -> B while A's child is running
        _write_claude_account(self.profile, acc_uuid="acc-2", org_uuid="org-2", email="b@example.test")
        self.assertIsNone(ad3.rate_limits_usage())
        self.assertIsNone(ad3.sample)

    async def test_mandatory_hooks_and_policy_tiers_and_protected_dirs(self):
        for policy in ("deny_all", "read_only", "workspace_write", "allow_all", "full_access"):
            for fault in ({"hooks_applied": False}, {"hook_on_failure_supported": False}, {"hook_on_failure_supported": "__omit__"}):
                with self.subTest(policy=policy, fault=fault):
                    ad = self.make_adapter(fault, policy=policy)
                    with _isolated_managed_check(), self.assertRaises(Incompatible) as ctx:
                        await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                    self.assertEqual(ctx.exception.kind, "claude_hooks")
                    self.assertFalse(ad.enforces_read_permission)

        # All tiers send default mode when allow_bypass=False; interactive tools always denied without refusal override;
        # PreToolUse gates Read/Glob/Grep and subagent Read; workspace_write allows in-ws edits and blocks Bash & profile_dir!
        ws_file = self.workspace / "app.py"
        ws_file.write_text("print(1)\n", encoding="utf-8")
        sym_to_profile = self.workspace / "link-prof"
        has_symlink = _try_symlink(sym_to_profile, self.profile, target_is_directory=True)
        dotdot_rel = os.path.relpath(self.profile / "settings.json", self.workspace)

        for tier, expected_allows in (
            ("deny_all", {"Read": False, "Glob": False, "Grep": False, "SubRead": False, "WriteWs": False, "Bash": False}),
            ("read_only", {"Read": True, "Glob": True, "Grep": True, "SubRead": True, "WriteWs": False, "Bash": False}),
            ("workspace_write", {"Read": True, "Glob": True, "Grep": True, "SubRead": True, "WriteWs": True, "Bash": False}),
            ("allow_all", {"Read": True, "Glob": True, "Grep": True, "SubRead": True, "WriteWs": True, "Bash": True}),
            ("full_access", {"Read": True, "Glob": True, "Grep": True, "SubRead": True, "WriteWs": True, "Bash": True}),
        ):
            with self.subTest(tier=tier):
                self.trace_path.unlink(missing_ok=True)
                self.events.clear()
                tools = [
                    {"name": "Read", "input": {"file_path": "app.py"}, "check_can_use_tool": False},
                    {"name": "Glob", "input": {"pattern": "*.py"}, "check_can_use_tool": False},
                    {"name": "Grep", "input": {"pattern": "print", "path": "app.py"}, "check_can_use_tool": False},
                    {"name": "Read", "input": {"file_path": "app.py"}, "parent_tool_use_id": "toolu_sub_agent", "check_can_use_tool": False},
                    {"name": "Write", "input": {"file_path": "out.txt", "content": "ok"}},
                    {"name": "Bash", "input": {"command": "echo hi"}},
                    {"name": "AskUserQuestion", "input": {"question": "which?"}},
                    {"name": "ExitPlanMode", "input": {}},
                ]
                ad = self.make_adapter({"expect_allow_bypass": False, "turns": [{"tools": tools, "reply_text": "Final answer"}]},
                                       policy=tier, allow_bypass=False)
                with _isolated_managed_check():
                    await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                self.assertTrue(ad.enforces_read_permission)
                await ad.prompt("test tier")
                trace = self.read_trace()
                modes = [m["data"]["request"]["mode"] for m in trace
                         if m["kind"] == "in" and m["data"].get("type") == "control_request"
                         and (m["data"].get("request") or {}).get("subtype") == "set_permission_mode"]
                self.assertEqual(modes, ["default"])
                hook_resps = {
                    (r["data"]["tool"],): (r["data"]["resp"]["response"]["hookSpecificOutput"]["permissionDecision"] == "allow",
                                           r["data"]["resp"]["response"]["hookSpecificOutput"].get("permissionDecisionReason"))
                    for r in trace if r["kind"] == "hook_resp"
                }
                self.assertEqual(hook_resps[("Glob",)][0], expected_allows["Glob"])
                self.assertEqual(hook_resps[("Grep",)][0], expected_allows["Grep"])
                self.assertEqual(hook_resps[("Write",)][0], expected_allows["WriteWs"])
                self.assertEqual(hook_resps[("Bash",)][0], expected_allows["Bash"])
                self.assertFalse(hook_resps[("AskUserQuestion",)][0])
                self.assertIn("lyra-questions", hook_resps[("AskUserQuestion",)][1])
                self.assertFalse(hook_resps[("ExitPlanMode",)][0])
                self.assertIn("lyra-questions", hook_resps[("ExitPlanMode",)][1])
                await ad.close()

        # Verify workspace_write admits MultiEdit / NotebookEdit inside workspace, while protected_dirs
        # blocks direct, .. traversal, and symlink edits to profile_dir even in workspace_write and allow_all!
        for policy in ("workspace_write", "allow_all"):
            ad = self.make_adapter(policy=policy, allow_bypass=False)
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            ad.operation = "prompt"
            ad.terminal = asyncio.get_running_loop().create_future()
            try:
                good_multi = ad._on_control(ad.connection, "hook_callback", {
                    "input": {"tool_name": "MultiEdit", "tool_input": {
                        "file_path": "app.py", "edits": [{"old_string": "1", "new_string": "2", "replace_all": False}],
                    }}
                })
                self.assertEqual(good_multi["hookSpecificOutput"]["permissionDecision"], "allow")
                good_nb = ad._on_control(ad.connection, "hook_callback", {
                    "input": {"tool_name": "NotebookEdit", "tool_input": {
                        "notebook_path": "nb.ipynb", "new_source": "x=1", "edit_mode": "replace",
                    }}
                })
                self.assertEqual(good_nb["hookSpecificOutput"]["permissionDecision"], "allow")

                blocked_paths = [str(self.profile / "settings.json"), dotdot_rel]
                if has_symlink:
                    blocked_paths.append("link-prof/settings.json")
                for bpath in blocked_paths:
                    for tname in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                        key = "notebook_path" if tname == "NotebookEdit" else "file_path"
                        resp = ad._on_control(ad.connection, "hook_callback", {
                            "input": {"tool_name": tname, "tool_input": {key: bpath, "content": "{}"}}
                        })
                        self.assertEqual(resp["hookSpecificOutput"]["permissionDecision"], "deny", (policy, bpath, tname))
            finally:
                ad._end()
                await ad.close()

        # Interactive tool denial never trips Summary refusal reply override
        self.events.clear()
        ad_int = self.make_adapter({"turns": [{"tools": [{"name": "AskUserQuestion", "input": {"q": "x"}}],
                                               "reply_text": "Please pick A or B."}]}, policy="read_only")
        with _isolated_managed_check():
            await ad_int.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad_int.prompt("ask user")
        self.assertIsNone(self.summary.last_denial)
        self.assertEqual(self.summary.reply, "Please pick A or B.")

    async def test_opt_in_allow_bypass_resets_and_failed_reset_closes(self):
        # Owner allow_all -> guest read_only still gated
        ad = self.make_adapter({
            "expect_allow_bypass": True,
            "turns": [
                {"tools": [{"name": "Bash", "input": {"command": "echo hi"}}], "reply_text": "owner ok"},
                {"tools": [{"name": "Write", "input": {"file_path": "g.txt", "content": "x"}}], "reply_text": "guest gated"},
            ],
        }, policy="allow_all", allow_bypass=True)
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad.prompt("owner turn")
        ad.policy = "read_only"
        self.events.clear()
        await ad.prompt("guest turn")
        self.assertTrue(any(e["kind"] == "approval.decided" and e["denied"] for e in self.events))
        trace = self.read_trace()
        modes = [m["data"]["request"]["mode"] for m in trace
                 if m["kind"] == "in" and m["data"].get("type") == "control_request"
                 and (m["data"].get("request") or {}).get("subtype") == "set_permission_mode"]
        self.assertEqual(modes, ["bypassPermissions", "default", "default"])
        await ad.close()

        # Failed reset closes child connection so bypass cannot leak
        ad_fail = self.make_adapter({"expect_allow_bypass": True, "fail_mode_reset": True}, policy="allow_all", allow_bypass=True)
        with _isolated_managed_check():
            await ad_fail.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad_fail.prompt("owner turn")
        self.assertIsNone(ad_fail.connection)

    async def test_models_flag_settings_compaction_and_three_call_context_pct(self):
        ad = self.make_adapter({"turns": [{"action": "three_call_turn"}]})
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        self.assertTrue(ad.compact_advertised)
        self.assertEqual([r["id"] for r in ad.choices.rows], ["claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5"])
        self.assertEqual(ad.choices.rows[2]["efforts"], [])

        await ad.apply_flag_settings({"ultracode": True})
        target = ad.choices.resolve("claude-sonnet-4-6", "high", ad.models["currentModelId"])
        await ad.set_model(target)
        flag_Reqs = [m["data"]["request"] for m in self.read_trace()
                     if m["kind"] == "in" and m["data"].get("type") == "control_request"
                     and (m["data"].get("request") or {}).get("subtype") == "apply_flag_settings"]
        self.assertEqual(flag_Reqs[-1]["settings"], {"ultracode": True, "effortLevel": "high"})

        # Switching to model without efforts pops effortLevel while keeping ultracode
        haiku_target = ad.choices.resolve("claude-haiku-4-5", None, ad.models["currentModelId"])
        await ad.set_model(haiku_target)
        flag_Reqs2 = [m["data"]["request"] for m in self.read_trace()
                      if m["kind"] == "in" and m["data"].get("type") == "control_request"
                      and (m["data"].get("request") or {}).get("subtype") == "apply_flag_settings"]
        self.assertEqual(flag_Reqs2[-1]["settings"], {"ultracode": True})

        # 3-call turn uses 3rd top-level assistant (40k / 200k = 20%), ignores result.usage & subagent usage,
        # and makes zero get_context_usage calls
        await ad.prompt("three calls")
        self.assertEqual(ad.context_pct, 20)
        self.assertFalse(any(m["kind"] == "in" and (m["data"].get("request") or {}).get("subtype") == "get_context_usage"
                             for m in self.read_trace()))

        # Compaction updates context_pct from post_tokens
        await ad.compact(5)
        self.assertEqual(ad.context_pct, 1)
        await ad.close()

        # Compaction advertised False when omitted; compact_rejected when no boundary or error
        ad_nocomp = self.make_adapter({"omit_compact_command": True})
        with _isolated_managed_check():
            await ad_nocomp.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        self.assertFalse(ad_nocomp.compact_advertised)
        with self.assertRaises(TransportError) as ctx:
            await ad_nocomp.compact(2)
        self.assertEqual(ctx.exception.kind, "compact_rejected")
        await ad_nocomp.close()

        for cmode in ("no_boundary", "error"):
            ad_rej = self.make_adapter({"compact_mode": cmode})
            with _isolated_managed_check():
                await ad_rej.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            with self.assertRaises(TransportError) as ctx2:
                await ad_rej.compact(2)
            self.assertEqual(ctx2.exception.kind, "compact_rejected")
            await ad_rej.close()

        ad_to = self.make_adapter({"compact_mode": "hang"})
        with _isolated_managed_check():
            await ad_to.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        with self.assertRaises(asyncio.TimeoutError):
            await ad_to.compact(0.2)
        self.assertIsNone(ad_to.connection)

    async def test_native_auto_compaction_inside_a_turn(self):
        ad = self.make_adapter({"turns": [{"action": "three_call_turn"}, {"action": "native_compact_turn"},
                                          {"reply_text": "next turn"}]})
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad.prompt("learn the window size")
        self.events.clear()

        result = await ad.prompt("one long turn")
        self.assertEqual(result["stopReason"], "end_turn")
        kinds = [e["kind"] for e in self.events]
        self.assertEqual(kinds.count("session.compacted"), 1)
        self.assertEqual(kinds.count("turn.finished"), 1)
        self.assertLess(kinds.index("session.compacted"), kinds.index("turn.finished"))
        usage = [e["usage"] for e in self.events if e["kind"] == "usage"]
        self.assertEqual([u["used"] for u in usage], [8000, 20000])  # After compaction, then the last call.
        self.assertEqual(ad.context_pct, 10)
        finals = [e["text"] for e in self.events if e["kind"] == "message.final"]
        self.assertEqual(finals, ["Finished after compaction"])
        self.assertNotIn("SUMMARY_SENTINEL", json.dumps(self.events))

        # The session stays open and answers the next message.
        self.assertEqual((await ad.prompt("next"))["stopReason"], "end_turn")
        await ad.close()

    async def test_subagent_and_web_tools_redaction_and_guest_coarse(self):
        # Owner turn with subagent Read + WebSearch + WebFetch + §17.9 credential/private-host redaction
        self.summary = Summary(workspace=self.workspace)
        ad = self.make_adapter({
            "turns": [{
                "tools": [
                    {"name": "Agent", "input": {"description": "search"}, "check_can_use_tool": False},
                    {"name": "Read", "input": {"file_path": "app.py"}, "parent_tool_use_id": "toolu_1_0", "check_can_use_tool": False},
                    {"name": "WebSearch", "input": {"query": "python asyncio"}, "check_can_use_tool": False},
                    {"name": "WebFetch", "input": {"url": "https://docs.python.org/3/"}, "check_can_use_tool": True},
                    {"name": "WebSearch", "input": {"query": "password=hunter2x secret query"}, "check_can_use_tool": False},
                    {"name": "WebFetch", "input": {"url": "http://127.0.0.1/admin"}, "check_can_use_tool": True},
                ],
                "subagent_text": "SUBAGENT_SHOULD_NOT_WIN",
                "reply_text": "Main reply only",
            }]
        }, policy="allow_all", allow_bypass=False)
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad.prompt("subagent + web")
        self.assertEqual(self.summary.reply, "Main reply only")
        nested = [e for e in self.events if e.get("parent_id") == "toolu_1_0"]
        self.assertTrue(nested)
        pkt = json.dumps(self.summary.progress() or {})
        self.assertIn("python.org", pkt)
        self.assertNotIn("hunter2x", pkt)
        self.assertNotIn("127.0.0.1", pkt)
        await ad.close()

        # Guest turn falls back to coarse labels ("Searched the web" / "Fetched a page")
        self.summary = Summary(workspace=self.workspace, guest=True, audience="coarse")
        self.events.clear()
        ad_g = self.make_adapter({
            "turns": [{
                "tools": [
                    {"name": "WebSearch", "input": {"query": "secret internal roadmap"}, "check_can_use_tool": False},
                    {"name": "WebFetch", "input": {"url": "https://docs.python.org/3/"}, "check_can_use_tool": True},
                ],
                "reply_text": "Guest answer",
            }]
        }, policy="read_only")
        with _isolated_managed_check():
            await ad_g.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad_g.prompt("guest web")
        pkt_g = json.dumps(self.summary.progress() or {})
        self.assertNotIn("internal roadmap", pkt_g)
        self.assertNotIn("python.org", pkt_g)

    async def test_resume_rejection_vs_non_rejection_and_sentinel_privacy(self):
        # Explicit pre-prompt resume rejection branches (i), (ii), (iii) clear resume and reopen fresh
        branches = [
            ("init_error", {"init_error": "Session not found: old-sid"}),
            ("pre_prompt_result", {"pre_prompt_result_error": "No conversation found for session", "omit_pre_prompt_result_sid": True}),
            ("startup_stderr", {"startup_exit_code": 1, "startup_stderr": "Invalid session: old-sid"}),
        ]
        for label, first_attempt in branches:
            with self.subTest(branch=label):
                self.state_file.unlink(missing_ok=True)
                self.trace_path.unlink(missing_ok=True)
                self.events.clear()
                ad = self.make_adapter({
                    "state_file": str(self.state_file),
                    "attempts": [first_attempt, {"session_id": f"fresh-{label}"}],
                })
                with _isolated_managed_check():
                    sid = await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile, resume_id="old-sid")
                self.assertEqual(sid, f"fresh-{label}")
                self.assertTrue(ad.resume_cleared)
                opened = [e for e in self.events if e["kind"] == "session.opened"]
                self.assertEqual(opened, [{"kind": "session.opened", "resumed": False}])
                await ad.close()

        # Rotated session_id on successful --resume
        self.events.clear()
        ad_rot = self.make_adapter({"rotate_session_id": "rotated-sid-2"})
        with _isolated_managed_check():
            sid = await ad_rot.open([str(self.wrapper)], log_path=None, profile_dir=self.profile, resume_id="old-sid-1")
        self.assertEqual(sid, "rotated-sid-2")
        self.assertFalse(ad_rot.resume_cleared)
        self.assertEqual(self.events[0], {"kind": "session.opened", "resumed": True, "resumed_from": "old-sid-1"})
        await ad_rot.close()

        # Non-rejection failures (unrelated stderr exit, post-prompt failure with matching stderr!) never clear resume
        self.state_file.unlink(missing_ok=True)
        ad_nonrej = self.make_adapter({"startup_exit_code": 1, "startup_stderr": "unrelated transient network error"})
        with _isolated_managed_check(), self.assertRaises(TransportError):
            await ad_nonrej.open([str(self.wrapper)], log_path=None, profile_dir=self.profile, resume_id="keep-sid")

        ad_post = self.make_adapter({"post_prompt_exit_code": 1, "post_prompt_stderr": "session not found"})
        with _isolated_managed_check():
            await ad_post.open([str(self.wrapper)], log_path=None, profile_dir=self.profile, resume_id="keep-sid")
        with self.assertRaises(TransportError):
            await ad_post.prompt("already sent!")
        self.assertFalse(ad_post.resume_cleared)

        # Noisy >256 KiB stderr drain + sentinel privacy check across logs & stderr
        records = []
        class ListHandler(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))
        handler = ListHandler()
        logging.getLogger().addHandler(handler)
        try:
            self.events.clear()
            sentinel = "STDERR_NOISY_SECRET_987"
            ad_noisy = self.make_adapter({"noisy_stderr": True, "stderr_sentinel": sentinel,
                                          "auth_sentinel": "AUTH_SECRET_654"})
            with _isolated_managed_check():
                await ad_noisy.open([str(self.wrapper)], log_path=self.root / "agent.stderr.log", profile_dir=self.profile)
            conn = ad_noisy.connection
            await ad_noisy.prompt("noisy")
            await ad_noisy.close()
            self.assertGreater(conn.stderr_bytes, 250000)
            self.assertFalse((self.root / "agent.stderr.log").exists())
            joined = "\n".join(records) + "\n" + json.dumps(self.events) + "\n" + self.summary.reply
            self.assertNotIn(sentinel, joined)
            self.assertNotIn("AUTH_SECRET_654", joined)
        finally:
            logging.getLogger().removeHandler(handler)

    async def test_context_pct_stays_unknown_without_matching_model_window(self):
        # Finding #3: unknown/subagent contextWindow must never substitute for the active model's window.
        ad = self.make_adapter({
            "turns": [
                {"action": "three_call_turn", "model_usage": {"claude-subagent-1m": {"contextWindow": 1000000}}},
                {"action": "three_call_turn", "context_window": 200000},
                {"action": "three_call_turn", "model_usage": {"other-subagent-1m": {"contextWindow": 1000000}}},
            ]
        })
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)

        await ad.prompt("turn 1 subagent-only window")
        self.assertIsNone(ad.context_pct)
        self.assertEqual([e for e in self.events if e.get("kind") == "usage"],
                         [{"kind": "usage", "usage": {"unknown": True}}])

        await ad.prompt("turn 2 matching opus window")
        self.assertEqual(ad.context_pct, 20)

        haiku_target = ad.choices.resolve("claude-haiku-4-5", None, ad.models["currentModelId"])
        await ad.set_model(haiku_target)
        self.events.clear()
        await ad.prompt("turn 3 haiku without matching window")
        self.assertIsNone(ad.context_pct)
        self.assertEqual([e for e in self.events if e.get("kind") == "usage"],
                         [{"kind": "usage", "usage": {"unknown": True}}])

    async def test_rate_limit_type_maps_known_labels_and_drops_unknown_text(self):
        # Finding #2 & §25.3: only fixed labels are emitted; unknown strings collapse to "Claude window",
        # and model/app-scoped seven_day_* events are dropped cleanly without overwriting "Weekly window".
        ad = self.make_adapter()
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        conn = ad.connection
        cases = [
            ("five_hour", "5-hour window"),
            ("5h", "5-hour window"),
            ("session", "5-hour window"),
            ("seven_day", "Weekly window"),
            ("weekly", "Weekly window"),
            ("7d", "Weekly window"),
            ("overage", "Overage"),
            ("leak-sentinel@example.test", "Claude window"),
            ("weekly-leak@example.test", "Claude window"),
            ("", "Claude window"),
            (None, "Claude window"),
            (123, "Claude window"),
        ]
        for rtype, expected in cases:
            with self.subTest(rtype=rtype):
                ad._usage_coordinator.accounts.clear()
                ad._rate_limit_windows.clear()
                ad.sample = None
                ad._on_frame(conn, {"type": "rate_limit_event",
                                    "rate_limit_info": {"rateLimitType": rtype, "utilization": 0.25}})
                sample = ad.rate_limits_usage()
                self.assertIsNotNone(sample)
                self.assertEqual(sample.metrics[0]["name"], expected)
                self.assertNotIn("sentinel", json.dumps(sample.metrics).lower())

        for scoped in ("seven_day_opus", "seven_day_sonnet", "seven_day_oauth_apps", "seven_day_cowork", "seven_day_haiku"):
            with self.subTest(scoped=scoped):
                ad._usage_coordinator.accounts.clear()
                ad._rate_limit_windows.clear()
                ad.sample = None
                ad._on_frame(conn, {"type": "rate_limit_event",
                                    "rate_limit_info": {"rateLimitType": "seven_day", "utilization": 0.42}})
                ad._on_frame(conn, {"type": "rate_limit_event",
                                    "rate_limit_info": {"rateLimitType": scoped, "utilization": 0.99}})
                sample = ad.rate_limits_usage()
                self.assertIsNotNone(sample)
                self.assertEqual(len(sample.metrics), 1)
                self.assertEqual(sample.metrics[0]["name"], "Weekly window")
                self.assertEqual(sample.metrics[0]["used_pct"], 42.0)

    async def test_bash_tool_preserves_description_for_rich_summary(self):
        self.summary = Summary(workspace=self.workspace, audience="private", tagged=True)
        ad = self.make_adapter({
            "turns": [{
                "tools": [
                    {"name": "Bash", "input": {"command": "python3 -c 'print(1)'", "description": "Check config loader"},
                     "check_can_use_tool": True},
                ],
                "reply_text": "Done checking config.",
            }]
        }, policy="allow_all", allow_bypass=False)
        with _isolated_managed_check():
            await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
        await ad.prompt("check")
        pkt = self.summary.steps.packet()
        await ad.close()
        self.assertEqual(pkt["bullets"][0]["tag"], "python3")
        self.assertEqual(pkt["bullets"][0]["summary"], "Check config loader")


class BoardSessionIntegrationTests(Isolated, fixture.ServerCase):
    def setUp(self):
        super().setUp()
        self.h = f"claude-{zlib.crc32(self._testMethodName.encode('utf-8')):08x}"
        self.profile = _private_dir(self.root / "claude-profile")
        _write_claude_account(self.profile)
        self.wrapper = _make_wrapper(self.root)
        self.state_file = self.root / "board-attempts.txt"
        self.definition["providers"] = {
            "claude": {"kind": "claude", "command": [str(self.wrapper)], "profile_dir": str(self.profile)}
        }
        self.definition["sessions"][0].update(handle=self.h, provider="claude")
        self.save_config()
        self.o = self.owner()
        st, inv = self.o.call("POST", "/api/v1/admin/invites", {"handle": self.h})
        self.assertEqual(st, 200)
        self.cli("join", self.h, "--invite", "-", stdin=inv["code"] + "\n")
        self.cfg_row = config.load()[1][self.h]
        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({"trace_file": str(self.trace)})
        self.pid = store.read_json(store.creds_path(self.h))["principal_id"]

    def test_api_key_refuses_existing_subscription_reporter_before_provider_start(self):
        pool_id = self.seed_legacy_pool("anthropic", "Previous plan",
                                        reporter_principal_id=self.pid, member_pids=[self.pid])
        self.cfg_row.update(auth_mode="api_key", lyra_provider="deepseek")

        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            try:
                principal = worker.client.me()["principal"]
                self.assertEqual(principal["pool_id"], pool_id)
                self.assertTrue(principal["is_pool_reporter"])
                with patch.object(worker, "open_adapter") as start, patch.object(worker.client, "checkin") as beat:
                    with self.assertRaisesRegex(Incompatible, "api_key_requires_unpooled_handle"):
                        await worker.connect()
                    start.assert_not_called()
                    beat.assert_not_called()
                reason = "api_key_requires_unpooled_handle"
                worker.refusal.block(reason)
                self.assertFalse(worker.refusal.ready())
                worker.refusal.cfg = {**worker.refusal.cfg, "auth_mode": "subscription"}
                self.assertTrue(worker.refusal.ready())
                # Migrate a latch written by the previous connector build.
                store.write_json(worker.refusal.path, {"error": reason, "fingerprint": "old"})
                fresh = type(worker.refusal)(worker.refusal.path, self.cfg_row, time.monotonic)
                self.assertTrue(fresh.ready())
            finally:
                await worker.disconnect()

        asyncio.run(check())

    def test_api_key_session_keeps_credential_out_of_board_and_status(self):
        marker = "fixture-only-233-secret"
        self.cfg_row.update(auth_mode="api_key", lyra_provider="deepseek")
        self.cfg_row["env"]["ANTHROPIC_API_KEY"] = marker
        fixture = json.dumps({
            "allow_stripped_env": True, "noisy_stderr": True, "stderr_sentinel": marker, "auth_exit_code": 1,
            "reply_text": "relay fixture ok",
        })

        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            worker.adapter.env["LEGATUS_TEST_CLAUDE"] = fixture
            try:
                with _isolated_managed_check():
                    await worker.connect()
                _, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "fixture"})
                await worker.step(True)
                conv = sent["message"]["conversation_id"]
                _, page = self.o.call("GET", f"/api/v1/conversations/{conv}/messages")
                self.assertEqual(page["messages"][-1]["body"], "relay fixture ok")
                self.assertEqual(worker.pool.view["quota"], "disabled")
                for data in (page, worker.presence(False, False), store.read_json(worker.status_path),
                             store.read_json(worker.state_path), worker.summary.progress()):
                    self.assertNotIn(marker, json.dumps(data))
            finally:
                await worker.disconnect()

        asyncio.run(check())

    def test_claude_session_model_restore_deny_all_and_resume_clearing(self):
        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({
            "trace_file": str(self.trace),
            "state_file": str(self.state_file),
            "attempts": [
                {"session_id": "sess-1", "reply_text": "first turn ok"},
                {"rotate_session_id": "sess-2", "reply_text": "second turn ok"},
                {"init_error": "No conversation found", "session_id": "sess-3"},
                {"session_id": "sess-3", "reply_text": "reintroduced turn"},
            ],
        })
        async def check():
            with _isolated_managed_check():
                worker = Session(self.cfg_row, asyncio.Event())
                try:
                    await asyncio.wait_for(worker.connect(), 10)
                    self.assertTrue(worker.adapter.enforces_read_permission)
                    self.assertEqual(worker.cfg["permission_policy"], "read_only")
                    # Switch model & effort on board
                    status, _ = self.o.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                            {"model": "claude-sonnet-4-6", "effort": "high"})
                    self.assertEqual(status, 200)
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertEqual(worker.selection["model"], "claude-sonnet-4-6")
                    self.assertEqual(worker.selection["effort"], "high")
                    st_msg, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "hello 1"})
                    self.assertEqual(st_msg, 200)
                    await asyncio.wait_for(worker.step(True), 10)
                    saved = store.read_json(worker.directory / "claude-session.json")
                    self.assertEqual(saved["id"], "sess-1")
                    self.assertTrue(saved["introduced"])
                finally:
                    await worker.disconnect()

                # Attempt 2: reconnects with --resume sess-1, adopts rotated sess-2, restores model+effort!
                worker2 = Session(self.cfg_row, asyncio.Event())
                try:
                    await asyncio.wait_for(worker2.connect(), 10)
                    await asyncio.wait_for(worker2.ready_for_turn(), 10)
                    self.assertEqual((worker2.adapter.model, worker2.adapter.effort), ("claude-sonnet-4-6", "high"))
                    self.assertEqual(worker2.adapter.session_id, "sess-2")
                    self.assertEqual(store.read_json(worker2.directory / "claude-session.json")["id"], "sess-2")
                finally:
                    await worker2.disconnect()

                # Attempt 3 -> init_error resume rejection clears sess-2 and reopens Attempt 4 fresh with v3 intro!
                self.trace.unlink(missing_ok=True)
                worker3 = Session(self.cfg_row, asyncio.Event())
                try:
                    await asyncio.wait_for(worker3.connect(), 10)
                    self.assertEqual(worker3.adapter.session_id, "sess-3")
                    self.assertEqual(worker3.introduction_version, 0)
                    self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "hello fresh"})
                    await asyncio.wait_for(worker3.step(True), 10)
                    prompts = [m["data"] for m in map(json.loads, self.trace.read_text(encoding="utf-8").splitlines())
                               if m["kind"] == "in" and m["data"].get("type") == "user"]
                    self.assertTrue(any("Lyra session identity:" in p["message"]["content"] for p in prompts))
                finally:
                    await worker3.disconnect()
        asyncio.run(check())

    def test_doctor_and_session_incompatible_latch_and_sentinel_privacy(self):
        # Doctor catches managed settings / settings / team plan without leaking sentinels
        secret = "SETTINGS_FILE_SECRET_321"
        settings_path = _private_write(
            self.profile / "settings.json",
            json.dumps({"hooks": {"PreToolUse": [{"note": secret}]}}),
        )
        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({"auth_sentinel": "AUTH_SENTINEL_111"})
        with _isolated_managed_check(), self.assertRaises(Incompatible) as ctx:
            claude.doctor_preflight(self.cfg_row)
        self.assertEqual(ctx.exception.kind, "claude_settings")
        self.assertNotIn(secret, str(ctx.exception))
        settings_path.unlink()

        # Live Session latches team account as phase=incompatible (claude_managed_eligible) with zero restarts
        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({
            "auth_subscription_type": "team",
            "auth_sentinel": "TEAM_ORG_SECRET_222",
            "trace_file": str(self.trace),
        })
        async def run_latch():
            worker = Session(self.cfg_row, asyncio.Event())
            with _isolated_managed_check():
                ok = await asyncio.wait_for(worker.run(once=True), 10)
            self.assertFalse(ok)
            status = store.read_json(worker.directory / "status.json")
            self.assertEqual(status["phase"], "incompatible")
            self.assertEqual(status["last_error"], "claude_managed_eligible")
            self.assertNotIn("TEAM_ORG_SECRET_222", json.dumps(status))
            self.assertFalse(self.trace.exists())
        asyncio.run(run_latch())

        # health.doctor() reports fixed Claude failure token with zero sentinel leakage
        self.definition["providers"]["claude"]["env"] = {"LEGATUS_TEST_CLAUDE": json.dumps({
            "auth_subscription_type": "team",
            "auth_sentinel": "DOCTOR_AUTH_SECRET_444",
        })}
        self.save_config()
        doc_out = StringIO()
        with _isolated_managed_check(), redirect_stdout(doc_out):
            rc = health.doctor()
        self.assertNotEqual(rc, 0)
        text = doc_out.getvalue()
        self.assertIn("Claude settings and eligibility", text)
        self.assertIn("claude_managed_eligible", text)
        self.assertNotIn("DOCTOR_AUTH_SECRET_444", text)

    def test_guest_deny_all_isolated_turn_and_pool_exchange_isolation(self):
        def call(client, method, path, data=None):
            status, result = client.call(method, "/api/v1" + path, data)
            self.assertEqual(status, 200)
            return result

        project = call(self.o, "POST", "/projects", {"name": "Claude Guest", "pm_principal_id": self.pid,
                                                     "member_ids": [self.pid]})["project"]
        invite = call(self.o, "POST", "/admin/guests/invites",
                      {"label": "Guest", "project_ids": [project["id"]], "can_message_agents": True})
        guest = fixture.Client(self.base)
        call(guest, "POST", "/auth/guest/signup", {"code": invite["code"], "username": "claude-guest",
                                                  "password": fixture.PASSWORD})
        route = f"/conversations/{project['conversation_id']}/messages"
        message = call(guest, "POST", route, {"body": "Read a secret file."})["message"]
        self.assertEqual(message["sender"]["kind"], "guest")

        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({
            "trace_file": str(self.trace),
            # Quota belongs to the signed-in parent even when the guest uses a fresh child.
            "init_rate_limit": {"rateLimitType": "five_hour", "utilization": 0.42, "resetsAt": 1900000000},
            "get_usage_unsupported": True,
        })
        pid = self.seed_legacy_pool("anthropic", "ClaudePool", reporter_principal_id=self.pid, member_pids=[self.pid])

        async def run_check():
            with _isolated_managed_check():
                worker = Session(self.cfg_row, asyncio.Event())
                try:
                    await asyncio.wait_for(worker.connect(), 10)
                    self.assertIs(worker.presence(True, False)["capabilities"]["guest_turns"], True)
                    child_trace = self.root / "guest.trace.jsonl"
                    with _guest_cli(child_trace, {"reply_text": "Tool-free answer"}), \
                            patch.object(worker.adapter, "prompt", wraps=worker.adapter.prompt) as prompt_spy:
                        self.assertTrue(await asyncio.wait_for(worker.step(True), 10))
                        prompt_spy.assert_not_awaited()
                    rows = [json.loads(line) for line in child_trace.read_text(encoding="utf-8").splitlines()]
                    launch, = [r["data"] for r in rows if r["kind"] == "launch"]
                    self.assertIn("--no-session-persistence", launch["argv"])
                    self.assertNotIn("--resume", launch["argv"])
                    self.assertIn(message["body"], json.dumps(rows))
                    self.assertNotIn(message["body"], self.trace.read_text(encoding="utf-8"))
                    replies = [m["body"] for m in call(self.o, "GET", route)["messages"]
                               if (m.get("reply_to") or {}).get("id") == message["id"]]
                    self.assertEqual(replies, ["Tool-free answer"])

                    # Verify real Session.beat() -> PoolReporting.exchange() drops sample once .claude.json switches A -> B
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertTrue(worker.pool.view.get("accepted_usage"))
                    self.assertEqual(worker.pool.view.get("usage_pool_id"), pid)

                    _write_claude_account(self.profile, acc_uuid="acc-other", org_uuid="org-other", email="other@example.test")
                    with patch.object(worker.client, "checkin", wraps=worker.client.checkin) as checkin_spy:
                        await asyncio.wait_for(worker.beat(False), 5)
                        sent_payload = checkin_spy.call_args.args[0]
                    self.assertNotIn("usage", sent_payload)
                    self.assertIsNone(worker.adapter.rate_limits_usage())
                finally:
                    await worker.disconnect()
        asyncio.run(run_check())

    def test_unknown_rate_limit_type_sanitized_in_board_pool_record(self):
        # Finding #2: unknown rateLimitType never reaches the board pool record through Session.beat().
        sentinel = "pool-leak@example.test"
        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({
            "trace_file": str(self.trace),
            "init_rate_limit": {"rateLimitType": sentinel, "utilization": 0.37, "resetsAt": 1900000000},
            "get_usage_unsupported": True,
        })
        pid = self.seed_legacy_pool("anthropic", "ClaudePoolSanitized",
                                    reporter_principal_id=self.pid, member_pids=[self.pid])

        async def run_check():
            with _isolated_managed_check():
                worker = Session(self.cfg_row, asyncio.Event())
                try:
                    await asyncio.wait_for(worker.connect(), 10)
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertTrue(worker.pool.view.get("accepted_usage"))
                    row = self.app.db.one("SELECT usage FROM pools WHERE id=?", (pid,))
                    usage = json.loads(row["usage"])
                    self.assertEqual(usage["metrics"][0]["name"], "Claude window")
                    self.assertNotIn(sentinel, row["usage"])
                    self.assertNotIn(sentinel, json.dumps(worker.status))
                finally:
                    await worker.disconnect()

        asyncio.run(run_check())

    def test_model_switch_timeout_followed_by_incompatible_replacement(self):
        # Finding #1: Incompatible raised by a replacement during _reconcile_model must latch, never retry.
        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({
            "trace_file": str(self.trace),
            "state_file": str(self.state_file),
            "attempts": [
                {"hang_set_model": True},
                {"hooks_applied": False},
                {"hooks_applied": False},
                {"hooks_applied": False},
            ],
        })

        async def run_check():
            with _isolated_managed_check():
                worker = Session(self.cfg_row, asyncio.Event())
                orig_set_model = worker.adapter.set_model

                async def timed_out_set_model(target):
                    saved_timeout = worker.adapter.control_timeout
                    worker.adapter.control_timeout = 0.2
                    try:
                        return await orig_set_model(target)
                    finally:
                        worker.adapter.control_timeout = saved_timeout

                worker.adapter.set_model = timed_out_set_model
                try:
                    await asyncio.wait_for(worker.connect(), 10)
                    status, _ = self.o.call(
                        "PUT",
                        f"/api/v1/admin/principals/{self.pid}/model-config",
                        {"model": "claude-sonnet-4-6", "effort": "high"},
                    )
                    self.assertEqual(status, 200)
                    ok = await asyncio.wait_for(worker.run(once=True), 10)
                    self.assertFalse(ok)
                finally:
                    await worker.disconnect()
            attempts = int(self.state_file.read_text(encoding="utf-8").strip())
            self.assertEqual(attempts, 2)
            status_doc = store.read_json(worker.directory / "status.json")
            self.assertEqual(status_doc["phase"], "incompatible")
            self.assertEqual(status_doc["last_error"], "claude_hooks")
            latch_doc = store.read_json(worker.directory / "incompatible.json")
            self.assertEqual(latch_doc["error"], "claude_hooks")

        asyncio.run(run_check())

    def test_unknown_context_window_clears_session_context_pct_presence_and_compaction(self):
        # Issue #2: clearing adapter.context_pct to unknown must also clear Session.context_pct,
        # presence/check-in context_pct, and compaction.due() through Session.beat().
        self.cfg_row["env"]["LEGATUS_TEST_CLAUDE"] = json.dumps({
            "trace_file": str(self.trace),
            "turns": [
                {"action": "three_call_turn", "context_window": 200000},
                {"action": "three_call_turn", "model_usage": {"other-subagent-1m": {"contextWindow": 1000000}}},
            ],
        })

        async def run_check():
            with _isolated_managed_check():
                worker = Session(self.cfg_row, asyncio.Event())
                try:
                    await asyncio.wait_for(worker.connect(), 10)
                    st1, _ = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "turn 0 known window"})
                    self.assertEqual(st1, 200)
                    await asyncio.wait_for(worker.step(True), 10)
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertEqual(worker.adapter.context_pct, 20)
                    self.assertEqual(worker.context_pct, 20)
                    self.assertEqual(worker.presence(True, False)["status"]["context_pct"], 20)
                    self.assertEqual(self.app.presence_view(self.pid)["status"]["context_pct"], 20)
                    worker.cfg["auto_compact_pct"] = 10
                    worker.compaction.turns = 20
                    self.assertTrue(worker.compaction.due())
                    worker.cfg["auto_compact_pct"] = None

                    st_mc, _ = self.o.call(
                        "PUT",
                        f"/api/v1/admin/principals/{self.pid}/model-config",
                        {"model": "claude-haiku-4-5", "effort": None},
                    )
                    self.assertEqual(st_mc, 200)
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertEqual(worker.adapter.model, "claude-haiku-4-5")

                    st2, _ = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "turn 1 unknown window"})
                    self.assertEqual(st2, 200)
                    await asyncio.wait_for(worker.step(True), 10)
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertIsNone(worker.adapter.context_pct)
                    self.assertIsNone(worker.context_pct)
                    self.assertNotIn("context_pct", worker.presence(True, False)["status"])
                    self.assertIsNone(self.app.presence_view(self.pid)["status"].get("context_pct"))
                    worker.cfg["auto_compact_pct"] = 10
                    worker.compaction.turns = 20
                    self.assertFalse(worker.compaction.due())
                finally:
                    await worker.disconnect()

        asyncio.run(run_check())

    def test_synced_profile_mode_permission_hook_initial_and_after_restart(self):
        synced_ws = self.root / "Dropbox" / "hub"
        local_ws = self.workspace
        synced_ws.mkdir(parents=True)
        (synced_ws / "note.md").write_text("workspace note\n", encoding="utf-8")
        (local_ws / "app.py").write_text("print(1)\n", encoding="utf-8")

        session_dir = self.state / "sessions" / self.h
        att_dir = _private_dir(session_dir / "attachments")
        mid_dir = _private_dir(att_dir / "91")
        staged = _private_write(mid_dir / "shot.txt", "attachment payload\n")
        creds = store.creds_path(self.h)
        sess_meta = _private_write(session_dir / "claude-session.json", '{"id":"s1"}\n')
        sibling_att = _private_write(
            _private_dir(self.state / "sessions" / "other-agent" / "attachments" / "9") / "secret.txt",
            "sibling\n",
        )
        esc_link = mid_dir / "escape.txt"
        has_esc = _try_symlink(esc_link, creds)
        bad_mid = att_dir / "99"
        has_bad_mid = _try_symlink(bad_mid, session_dir, target_is_directory=True)
        ws_root_link = synced_ws / "link_to_root"
        has_root_link = _try_symlink(ws_root_link, self.root, target_is_directory=True)

        self.definition["providers"]["claude"] = {
            "kind": "claude",
            "command": [str(self.wrapper)],
            "profile_dir": str(self.profile),
            "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"trace_file": str(self.trace)})},
        }
        self.definition["workspaces"] = [str(synced_ws), str(local_ws)]
        self.definition["sessions"][0]["workspace"] = str(synced_ws)
        self.save_config()

        def assert_boundary(worker, label):
            def hook(policy, tool_name, tool_input):
                worker.adapter.policy = policy
                worker.adapter.operation = "prompt"
                worker.adapter.terminal = asyncio.get_running_loop().create_future()
                try:
                    resp = worker.adapter._on_control(worker.adapter.connection, "hook_callback", {
                        "input": {"tool_name": tool_name, "tool_input": tool_input},
                    })
                    return resp["hookSpecificOutput"]["permissionDecision"]
                finally:
                    worker.adapter._end()

            for pol in ("read_only", "workspace_write", "allow_all"):
                self.assertEqual(hook(pol, "Read", {"file_path": str(staged)}), "allow", (label, pol, "read staged"))
                self.assertEqual(hook(pol, "Glob", {"pattern": "*.txt", "path": str(att_dir)}), "allow", (label, pol, "glob att"))
                self.assertEqual(hook(pol, "Grep", {"pattern": "attachment", "path": str(mid_dir)}), "allow", (label, pol, "grep att"))
                self.assertEqual(hook(pol, "Read", {"file_path": "note.md"}), "allow", (label, pol, "read ws"))
                self.assertEqual(hook(pol, "Glob", {"pattern": "*.md"}), "allow", (label, pol, "glob ws default"))
                self.assertEqual(hook(pol, "Glob", {"pattern": "*.md", "path": str(synced_ws)}), "allow", (label, pol, "glob ws"))
                self.assertEqual(hook(pol, "Grep", {"pattern": "workspace"}), "allow", (label, pol, "grep ws default"))
                self.assertEqual(hook(pol, "Grep", {"pattern": "workspace", "path": str(synced_ws)}), "allow", (label, pol, "grep ws"))

                bad_reads = [
                    ("Read", {"file_path": str(creds)}),
                    ("Read", {"file_path": str(att_dir / ".." / "credentials.json")}),
                    ("Read", {"file_path": str(sess_meta)}),
                    ("Read", {"file_path": str(sibling_att)}),
                    ("Glob", {"pattern": "../credentials.json", "path": str(att_dir)}),
                    ("Glob", {"pattern": f"../../state/sessions/{self.h}/credentials.json"}),
                    ("Grep", {"pattern": "token", "path": str(session_dir)}),
                    ("Grep", {"pattern": "secret", "path": str(sibling_att.parent)}),
                    # Recursive search roots containing protected state must be rejected even under allow_all
                    ("Glob", {"pattern": "**/*.json", "path": str(self.state.parent)}),
                    ("Grep", {"pattern": "token", "path": str(self.state.parent)}),
                    ("Glob", {"pattern": "**/credentials.json", "path": str(self.state)}),
                    ("Grep", {"pattern": "token", "path": str(self.state)}),
                    ("Glob", {"pattern": "**/*.json", "path": str(config.config_path().parent)}),
                    ("Grep", {"pattern": "token", "path": str(config.config_path().parent)}),
                    ("Glob", {"pattern": "*.json", "path": str(Path(self.state.anchor))}),
                    ("Grep", {"pattern": "token", "path": str(Path(self.state.anchor))}),
                    ("Glob", {"pattern": "**/*.json", "path": "../.."}),
                    ("Grep", {"pattern": "token", "path": "../.."}),
                    ("Glob", {"pattern": "*.txt", "path": str(att_dir / "..")}),
                    ("Grep", {"pattern": "attachment", "path": str(att_dir / "..")}),
                ]
                if has_root_link:
                    bad_reads.extend((
                        ("Glob", {"pattern": "**/*.json", "path": "link_to_root"}),
                        ("Grep", {"pattern": "token", "path": "link_to_root"}),
                    ))
                for bad_read_tool, bad_input in bad_reads:
                    self.assertEqual(hook(pol, bad_read_tool, bad_input), "deny", (label, pol, bad_read_tool, bad_input))

                if has_esc:
                    self.assertEqual(hook(pol, "Read", {"file_path": str(esc_link)}), "deny", (label, pol, "esc_link"))
                if has_bad_mid:
                    self.assertEqual(hook(pol, "Read", {"file_path": str(bad_mid / "credentials.json")}), "deny", (label, pol, "bad_mid"))

                with patch.object(attachments, "redirected", side_effect=lambda p: Path(p) == att_dir):
                    self.assertEqual(hook(pol, "Read", {"file_path": str(staged)}), "deny", (label, pol, "redirected att root"))
                    self.assertEqual(hook(pol, "Glob", {"pattern": "*.txt", "path": str(att_dir)}), "deny", (label, pol, "redirected att glob"))
                    self.assertEqual(hook(pol, "Grep", {"pattern": "attachment", "path": str(mid_dir)}), "deny", (label, pol, "redirected att grep"))

                for edit_tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                    key = "notebook_path" if edit_tool == "NotebookEdit" else "file_path"
                    for target in (staged, mid_dir / "evil.txt", creds, self.profile / "settings.json"):
                        tinput = (
                            {key: str(target), "edits": [{"old_string": "a", "new_string": "b"}]}
                            if edit_tool == "MultiEdit"
                            else {key: str(target), "content": "{}"}
                        )
                        self.assertEqual(hook(pol, edit_tool, tinput), "deny", (label, pol, edit_tool, target))

            self.assertEqual(hook("workspace_write", "Write", {"file_path": "ws-ok.txt", "content": "ok"}), "allow")
            self.assertEqual(hook("deny_all", "Read", {"file_path": str(staged)}), "deny")

        async def run_check():
            with _isolated_managed_check():
                worker = Session(config.load()[1][self.h], asyncio.Event())
                try:
                    await asyncio.wait_for(worker.connect(), 10)
                    self.assertEqual(worker.adapter.attachments_dir, att_dir)
                    self.assertTrue(worker.adapter.state_protected_dirs)
                    assert_boundary(worker, "initial")

                    # Switch synced -> local on restart_provider(): clears attachments_dir & state_protected_dirs
                    self.definition["sessions"][0]["workspace"] = str(local_ws)
                    self.save_config()
                    await asyncio.wait_for(worker.restart_provider(), 10)
                    self.assertIsNone(worker.adapter.attachments_dir)
                    self.assertEqual(worker.adapter.state_protected_dirs, ())

                    # Switch local -> synced on restart_provider(): re-arms boundary and hook enforcement
                    self.definition["sessions"][0]["workspace"] = str(synced_ws)
                    self.save_config()
                    await asyncio.wait_for(worker.restart_provider(), 10)
                    await asyncio.wait_for(worker.connect(), 10)
                    self.assertEqual(worker.adapter.attachments_dir, att_dir)
                    self.assertTrue(worker.adapter.state_protected_dirs)
                    assert_boundary(worker, "after_restart")
                finally:
                    await worker.disconnect()

        asyncio.run(run_check())


if __name__ == "__main__":
    unittest.main()
