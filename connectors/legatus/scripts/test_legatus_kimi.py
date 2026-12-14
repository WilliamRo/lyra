"""Task #186 (kimi-legatus) Phase 1 contract tests."""

import asyncio
from contextlib import redirect_stdout
import hashlib
import http.server
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from urllib.parse import parse_qs
from unittest.mock import MagicMock, patch

from legatuslib import (
    acp, compaction, config, events, health, kimi_quota, models, policy, probe, quota, versions,
)
from legatuslib.connector import store
from legatuslib.jsonrpc import TransportError
from legatuslib.session import Session


FAKE = Path(__file__).resolve().with_name("fake_acp_agent.py")
PROBE_FAKE = Path(__file__).resolve().with_name("fake_probe_provider.py")
KIMI_QUOTA_CLI = Path(__file__).resolve().with_name("kimi_quota.py")
LEGATUS_CLI = Path(__file__).resolve().with_name("legatus.py")

VALID_KIMI_TOML = (
    'default_permission_mode = "manual"\n\n'
    '[[permission.ask]]\ntool = "Write"\n\n'
    '[[permission.ask]]\ntool = "Edit"\n'
)


def _private_tree(path):
    return config.private_directory(path)


def _write_private_text(path, content):
    config.private_directory(path.parent)
    store.atomic_write_bytes(path, content.encode("utf-8"), private_acl=True)
    return path


class KimiIsolatedMixin:
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.workspace = _private_tree(self.root / "workspace")
        self.kimi_home = _private_tree(self.root / "kimi-home")
        self.state_dir = _private_tree(self.root / "state")
        self.cfg_dir = _private_tree(self.root / "config")
        self.settings_path = self.cfg_dir / "host.json"
        _write_private_text(self.kimi_home / "config.toml", VALID_KIMI_TOML)
        env = patch.dict(
            os.environ,
            {
                "HOME": str(self.root),
                "USERPROFILE": str(self.root),
                "XDG_CONFIG_HOME": str(self.cfg_dir),
                "APPDATA": str(self.cfg_dir),
                "LYRA_LEGATUS_STATE_DIR": str(self.state_dir),
                "LYRA_LEGATUS_CONFIG": str(self.settings_path),
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def host_doc(self, *, provider_key="kimi", provider_extra=None, session_extra=None):
        prov = {"profile_dir": str(self.kimi_home), **(provider_extra or {})}
        sess = {"handle": "kimi-dev", "provider": provider_key, "workspace": str(self.workspace), **(session_extra or {})}
        return {
            "server": "http://127.0.0.1:8000",
            "workspaces": [str(self.workspace)],
            "providers": {provider_key: prov},
            "sessions": [sess],
        }


class ConfigAndHealthTests(KimiIsolatedMixin, unittest.TestCase):
    def test_provider_defaults_env_isolation_and_reserved_scrub(self):
        for key in ("kimi", "kimi-code", "moonshot"):
            with self.subTest(provider=key):
                row = config.validate(self.host_doc(provider_key=key))["kimi-dev"]
                self.assertEqual(row["lyra_provider"], "moonshot")
                self.assertEqual(row["argv"], ["kimi", "acp"])
                self.assertIsNone(row["profile_arg"])
                self.assertEqual(row["profile_env"], "KIMI_CODE_HOME")
                self.assertTrue(row["compact"])
                self.assertEqual(row["compact_mode"], "async")
                self.assertFalse(row["enforces_read_permission"])
                self.assertFalse(row["account_report"])
                self.assertTrue(config.is_kimi(row))
                for sync_key in ("agy", "grok"):
                    sync_doc = self.host_doc(provider_key=sync_key, provider_extra={"command": ["echo", "ok"]})
                    sync_doc["providers"][sync_key].pop("profile_dir", None)
                    sync_row = config.validate(sync_doc)["kimi-dev"]
                    self.assertTrue(sync_row["compact"])
                    self.assertEqual(sync_row["compact_mode"], "sync")
                with patch.dict(
                    os.environ,
                    {
                        "KIMI_CODE_SESSION_ID": "leak-1",
                        "KIMI_CODE_WORKSPACE_ID": "leak-2",
                        "KIMI_SESSION_ID": "leak-3",
                        "KIMI_CODE_UPDATE_REEXEC": "1",
                    },
                ):
                    env = config.provider_environment(row)
                self.assertEqual(env["KIMI_CODE_HOME"], str(self.kimi_home))
                self.assertEqual(env["KIMI_CODE_NO_AUTO_UPDATE"], "1")
                self.assertEqual(env["KIMI_CLI_NO_AUTO_UPDATE"], "1")
                for var in ("KIMI_CODE_SESSION_ID", "KIMI_CODE_WORKSPACE_ID", "KIMI_SESSION_ID", "KIMI_CODE_UPDATE_REEXEC"):
                    self.assertNotIn(var, env)

    def test_rejects_auto_approval_flags_invalid_compact_mode_and_read_enforcement(self):
        for flag in ("-y", "--yolo", "--auto", "--yolo=true", "--auto=1", "-cy"):
            with self.subTest(cmd_flag=flag), self.assertRaises(ValueError):
                config.validate(self.host_doc(provider_extra={"command": ["kimi", flag, "acp"]}))
            with self.subTest(args_flag=flag), self.assertRaises(ValueError):
                config.validate(self.host_doc(provider_extra={"command": ["kimi", "acp"], "args": [flag]}))
        off_row = config.validate(self.host_doc(provider_extra={"compact": False}))["kimi-dev"]
        self.assertFalse(off_row["compact"])
        with self.assertRaises(ValueError):
            config.validate(self.host_doc(provider_extra={"compact_mode": "bogus"}))
        with self.assertRaises(ValueError):
            config.validate(self.host_doc(provider_extra={"enforces_read_permission": True}))

    def test_check_kimi_profile_variants_and_git_repo_safety(self):
        valid_toml_variants = [
            VALID_KIMI_TOML,
            '[[permission.ask]]\npattern = "Write"\n[[permission.ask]]\npattern = "Edit"\n',
            '[[permission.ask]]\npattern = "Write()"\n[[permission.ask]]\npattern = "Edit()"\n',
            '[[permission.ask]]\ntool = "*"\nscope = "project"\n',
            '[[permission.rules]]\ndecision = "ask"\npattern = "Write"\n'
            '[[permission.rules]]\ndecision = "ask"\npattern = "Edit"\n',
        ]
        row = config.validate(self.host_doc())["kimi-dev"]
        for toml_text in valid_toml_variants:
            with self.subTest(toml=toml_text.splitlines()[0]):
                _write_private_text(self.kimi_home / "config.toml", toml_text)
                self.assertEqual(config.check_kimi_profile(row), "manual mode with Write/Edit ask rules")

        invalid_variants = [
            ('default_permission_mode = "auto"\n[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n', "default_permission_mode"),
            ('default_permission_mode = "yolo"\n[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n', "default_permission_mode"),
            ('yolo = true\n[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n', "yolo"),
            ('yolo = "true"\n[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n', "yolo"),
            ('default_yolo = true\n[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n', "yolo"),
            ('default_yolo = 1\n[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n', "yolo"),
            ('[permissions]\nask = ["Write(*)", "Edit(*)"]\n', "[permissions]"),
            ('[permission]\nask = ["Write(*)", "Edit(*)"]\n', "TOML tables"),
            ('[permission.ask]\ntool = "Write"\n', "TOML array tables"),
            ('[[permission.ask]]\npattern = "Write(*)"\n[[permission.ask]]\npattern = "Edit(*)"\n', "unconditional"),
            ('[[permission.ask]]\npattern = "Write(**)"\n[[permission.ask]]\npattern = "Edit(**)"\n', "unconditional"),
            ('[[permission.ask]]\ntool = "Write"\nscope = "session-runtime"\n[[permission.ask]]\ntool = "Edit"\n', "unconditional"),
            ('[[permission.ask]]\ntool = "Write"\n', "unconditional"),
            ('[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n[[permission.allow]]\ntool = "Write"\n', "without asking"),
            ('[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n[[permission.rules]]\ndecision = "allow"\npattern = "Edit(src/*)"\n', "without asking"),
            ('[[permission.ask]]\ntool = "Write"\n[[permission.ask]]\ntool = "Edit"\n[permission.allow]\nbad = 1\n', "TOML array tables"),
            ('not = valid = toml\n', "invalid"),
        ]
        for toml_text, needle in invalid_variants:
            with self.subTest(expected=needle):
                _write_private_text(self.kimi_home / "config.toml", toml_text)
                with self.assertRaises(ValueError) as ctx:
                    config.check_kimi_profile(row)
                self.assertIn(needle, str(ctx.exception))
                self.assertNotIn(str(self.kimi_home), str(ctx.exception))

        (self.kimi_home / "config.toml").unlink()
        with self.assertRaises(ValueError):
            config.check_kimi_profile(row)

        target = _write_private_text(self.root / "elsewhere.toml", VALID_KIMI_TOML)
        link = self.kimi_home / "config.toml"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            return
        with self.assertRaises(ValueError):
            config.check_kimi_profile(row)

    def test_doctor_enforces_kimi_profile_policy(self):
        handle = "kimi-dev"
        directory = _private_tree(self.state_dir / "sessions" / handle)
        cli = _private_tree(directory / "cli")
        _private_tree(cli / handle)
        raw = self.host_doc(provider_extra={"command": [sys.executable]})
        creds = {"server": raw["server"], "principal_id": 7, "token": "kimi-secret-token"}
        principal = {"id": 7, "handle": handle}
        for p, v in (
            (self.settings_path, raw),
            (directory / "credentials.json", creds),
            (cli / ".legatus-owned", {"handle": handle}),
            (cli / handle / "credentials.json", {"token": creds["token"], "principal": principal}),
            (cli / handle / "config.json", {"server_url": raw["server"]}),
        ):
            _write_private_text(p, json.dumps(v))
        board = {"principal": principal, "presence": {"online": True, "connector": "legatus", "runtime": "acp", "instance_id": "legatus-" + handle}}
        live = {"attached": True, "verified_at": 12345, "profile": str(self.kimi_home), "provider": "kimi"}
        with patch.object(health, "release_pin", return_value="tag (a, b)"), \
                patch.object(health, "running_release", return_value="activation and tree match"), \
                patch.object(health, "process_commands", return_value=[]), \
                patch.object(health, "inspect_session", return_value=live), \
                patch.object(health.Client, "request", return_value=board), \
                patch.object(health.config, "check_private"):
            with redirect_stdout(io.StringIO()) as out:
                rc = health.doctor()
            self.assertEqual(rc, 0, out.getvalue())
            self.assertIn("OK\tkimi-dev\tKimi profile policy\tmanual mode with Write/Edit ask rules", out.getvalue())

            _write_private_text(self.kimi_home / "config.toml", 'default_permission_mode = "auto"\n')
            with redirect_stdout(io.StringIO()) as out_bad:
                rc_bad = health.doctor()
            self.assertEqual(rc_bad, 1)
            self.assertIn("FAIL\tkimi-dev\tKimi profile policy\tKimi config.toml sets default_permission_mode != manual", out_bad.getvalue())

    def test_toml_lazy_import_missing_gives_clean_error(self):
        _write_private_text(self.kimi_home / "config.toml", VALID_KIMI_TOML)
        row = config.validate(self.host_doc())["kimi-dev"]
        with patch.dict(sys.modules, {"tomllib": None, "tomli": None}):
            with self.assertRaisesRegex(ValueError, r"Python 3\.11\+"):
                config.check_kimi_profile(row)
            with self.assertRaisesRegex(ValueError, r"Python 3\.11\+"):
                kimi_quota.resolve_profile_endpoint(self.kimi_home)


class AcpModePermissionAndUsageTests(KimiIsolatedMixin, unittest.TestCase):
    def _run_fake(self, script, fn, *, policy_name="workspace_write", env=None, pre_open=None, required_mode="default"):
        script_path = self.root / "script.json"
        trace_path = self.root / "trace.jsonl"
        script_path.write_text(json.dumps(script), encoding="utf-8")

        async def driver():
            ev_list = []
            session = acp.AcpSession(
                self.workspace,
                ev_list.append,
                policy=policy_name,
                control_timeout=5,
                env=env or config.noninteractive_git_env(),
                required_mode=required_mode,
                pre_open=pre_open,
            )
            try:
                return await fn(session, ev_list, script_path, trace_path)
            finally:
                await session.close()

        return asyncio.run(driver()), trace_path

    def test_pre_open_refuses_unsafe_profile_without_spawning_child(self):
        script = {"mode": "kimi", "steps": [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}}}]}
        marker = self.root / "spawned.trace"
        _write_private_text(self.kimi_home / "config.toml", '[permissions]\nask = ["Write(*)"]\n')
        row = config.validate(self.host_doc(provider_extra={"command": [sys.executable, str(FAKE), "--script", str(self.root / "script.json"), "--trace", str(marker)]}))["kimi-dev"]
        (self.root / "script.json").write_text(json.dumps(script), encoding="utf-8")

        async def go():
            s = acp.AcpSession(self.workspace, lambda e: None, required_mode="default", pre_open=lambda: config.check_kimi_profile(row))
            with self.assertRaises(TransportError) as ctx:
                await s.open(row["argv"], log_path=None, profile_dir=None, profile_arg=None)
            self.assertEqual(ctx.exception.kind, "kimi_profile_unsafe")

        asyncio.run(go())
        self.assertFalse(marker.exists())

    def test_session_mode_reset_and_refusal_paths(self):
        # Case 1: starts in auto, resets once to default via configOptions/set_mode and holds.
        s1 = {"mode": "kimi", "session": {"modes": {"currentModeId": "auto", "availableModes": [{"id": "default", "name": "Default"}, {"id": "auto", "name": "Auto"}]}},
              "configOptions": [{"type": "select", "id": "mode", "category": "mode", "currentValue": "auto", "options": [{"value": "default", "name": "Default"}, {"value": "auto", "name": "Auto"}]}],
              "steps": [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "safe reply"}}}]}

        async def run_ok(session, evs, script_path, trace_path):
            await session.open([sys.executable, str(FAKE), "--script", str(script_path), "--trace", str(trace_path)], log_path=None, profile_arg=None)
            self.assertEqual(session.modes.get("currentModeId"), "default")
            res = await session.prompt("hello")
            return res, evs

        (res, evs), trace = self._run_fake(s1, run_ok)
        self.assertEqual(res["stopReason"], "end_turn")
        methods = [json.loads(line).get("method") for line in trace.read_text().splitlines() if line]
        self.assertEqual(methods.count("session/set_config_option"), 1)
        self.assertIn("session/prompt", methods)
        self.assertTrue(any(e.get("kind") == "message.final" and e.get("text") == "safe reply" for e in evs))

        # Case 1b: session/load in auto also resets once to default before accepting
        s1_load = {"mode": "kimi", "session": {"modes": {"currentModeId": "auto", "availableModes": [{"id": "default", "name": "Default"}, {"id": "auto", "name": "Auto"}]}},
                   "configOptions": [{"type": "select", "id": "mode", "category": "mode", "currentValue": "auto", "options": [{"value": "default", "name": "Default"}, {"value": "auto", "name": "Auto"}]}]}
        sp1b = self.root / "s1b.json"
        tp1b = self.root / "s1b.trace"
        sp1b.write_text(json.dumps(s1_load), encoding="utf-8")

        async def run_load():
            evs_load = []
            sess = acp.AcpSession(self.workspace, evs_load.append, control_timeout=5, required_mode="default")
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp1b), "--trace", str(tp1b)], log_path=None, profile_arg=None, resume_id="prev-sid")
                self.assertEqual(sess.modes.get("currentModeId"), "default")
            finally:
                await sess.close()

        asyncio.run(run_load())
        self.assertIn("session/load", tp1b.read_text(encoding="utf-8"))

        # Case 2: ignore_config_option -> reset fails to hold -> refuses BEFORE session.opened
        s2 = {**s1, "ignore_config_option": True, "ignore_set_mode": True}
        script_path = self.root / "s2.json"
        trace_path = self.root / "s2.trace"
        script_path.write_text(json.dumps(s2), encoding="utf-8")

        async def run_refused():
            evs = []
            sess = acp.AcpSession(self.workspace, evs.append, control_timeout=5, required_mode="default")
            try:
                with self.assertRaises(TransportError) as ctx:
                    await sess.open([sys.executable, str(FAKE), "--script", str(script_path), "--trace", str(trace_path)], log_path=None, profile_arg=None)
                self.assertEqual(ctx.exception.kind, "unsafe_provider_mode")
                self.assertFalse(any(e.get("kind") == "session.opened" for e in evs))
            finally:
                await sess.close()

        asyncio.run(run_refused())
        reqs = [json.loads(line) for line in trace_path.read_text().splitlines() if line]
        reset_calls = [r for r in reqs if r.get("method") in ("session/set_config_option", "session/set_mode")]
        self.assertEqual(len(reset_calls), 1)
        self.assertFalse(any(r.get("method") == "session/prompt" for r in reqs))

        # Case 3: mid-session mode drift to yolo rejects turn BEFORE dispatching user text
        s3 = {
            "mode": "kimi",
            "reject_set_mode": True,
            "turns": [
                [{"update": {"sessionUpdate": "current_mode_update", "currentModeId": "yolo"}},
                 {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "t1"}}}],
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "should never run"}}}],
            ],
        }
        sp3 = self.root / "s3.json"
        tp3 = self.root / "s3.trace"
        sp3.write_text(json.dumps(s3), encoding="utf-8")

        async def run_drift():
            evs = []
            sess = acp.AcpSession(self.workspace, evs.append, control_timeout=5, required_mode="default")
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp3), "--trace", str(tp3)], log_path=None, profile_arg=None)
                await sess.prompt("turn1")
                with self.assertRaises(TransportError) as ctx:
                    await sess.prompt("turn2-secret-prompt")
                self.assertEqual(ctx.exception.kind, "unsafe_provider_mode")
                self.assertTrue(any(e.get("kind") == "error" and e.get("error_kind") == "unsafe_provider_mode" for e in evs))
            finally:
                await sess.close()

        asyncio.run(run_drift())
        prompt_reqs = [json.loads(line) for line in tp3.read_text().splitlines() if json.loads(line).get("method") == "session/prompt"]
        self.assertEqual(len(prompt_reqs), 1)

        # Case 4: authoritative set_config_option reply without separate current_mode_update, plus post-reply reversion refusal
        class _FakeConn:
            closed = False
            last_response_seq = 5
            inbound_seq = 4

        async def run_mode_sync():
            sess = acp.AcpSession(self.workspace, lambda e: None, control_timeout=5, required_mode="default")
            sess.connection = _FakeConn()
            sess.session_id = "s-sync"
            sess.modes = {"currentModeId": "auto"}
            sess.config_options = [{"type": "select", "id": "mode", "category": "mode", "currentValue": "auto"}]

            async def ok_reply(method, params):
                sess.connection.last_response_seq = 6
                return {"configOptions": [{"type": "select", "id": "mode", "category": "mode", "currentValue": "default"}]}

            sess._control = ok_reply
            await sess._ensure_required_mode()
            self.assertEqual(sess.modes.get("currentModeId"), "default")

            # Still in yolo -> must refuse
            sess2 = acp.AcpSession(self.workspace, lambda e: None, control_timeout=5, required_mode="default")
            sess2.connection = _FakeConn()
            sess2.session_id = "s-yolo"
            sess2.modes = {"currentModeId": "auto"}
            sess2.config_options = [{"type": "select", "id": "mode", "category": "mode", "currentValue": "auto"}]

            async def bad_reply(method, params):
                sess2.connection.last_response_seq = 6
                return {"configOptions": [{"type": "select", "id": "mode", "category": "mode", "currentValue": "yolo"}]}

            sess2._control = bad_reply
            with self.assertRaises(TransportError) as ctx1:
                await sess2._ensure_required_mode()
            self.assertEqual(ctx1.exception.kind, "unsafe_provider_mode")

            # Later current_mode_update (inbound_seq > reply_seq) reverts to yolo -> must refuse
            sess3 = acp.AcpSession(self.workspace, lambda e: None, control_timeout=5, required_mode="default")
            sess3.connection = _FakeConn()
            sess3.session_id = "s-rev"
            sess3.modes = {"currentModeId": "auto"}
            sess3.config_options = [{"type": "select", "id": "mode", "category": "mode", "currentValue": "auto"}]

            async def reverted_reply(method, params):
                sess3.connection.inbound_seq = 7
                sess3._notification("session/update", {"sessionId": "s-rev", "update": {"sessionUpdate": "current_mode_update", "currentModeId": "yolo"}})
                sess3.connection.last_response_seq = 6
                return {"configOptions": [{"type": "select", "id": "mode", "category": "mode", "currentValue": "default"}]}

            sess3._control = reverted_reply
            with self.assertRaises(TransportError) as ctx2:
                await sess3._ensure_required_mode()
            self.assertEqual(ctx2.exception.kind, "unsafe_provider_mode")

        asyncio.run(run_mode_sync())

    def test_tool_call_cache_enrichment_write_mode_and_git_read_only(self):
        # Cache fills missing kind/rawInput on request_permission; Write(mode=append) permitted inside workspace_write, denied in read_only (git worktree).
        subprocess.run(["git", "init", "-q"], cwd=self.workspace, check=True)
        git_file = self.workspace / "tracked.txt"
        git_file.write_text("base\n", encoding="utf-8")

        async def check_cache(pol):
            evs = []
            sess = acp.AcpSession(self.workspace, evs.append, policy=pol)
            sess.session_id = "s1"
            sess._active = True
            sess._notification("session/update", {"sessionId": "s1", "update": {
                "sessionUpdate": "tool_call", "toolCallId": "tc-w", "title": "Write", "kind": "edit", "status": "pending",
            }})
            sess._notification("session/update", {"sessionId": "s1", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "tc-w", "title": "Writing tracked.txt", "kind": "edit",
                "status": "in_progress", "rawInput": {"path": "tracked.txt", "content": "more", "mode": "append"},
                "locations": [{"path": str(git_file)}],
            }})
            # Subsequent live-output update without rawInput/kind must not clobber cached metadata.
            sess._notification("session/update", {"sessionId": "s1", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "tc-w", "content": [{"type": "content", "content": {"type": "text", "text": "raw stdout"}}],
            }})
            reply = sess._request("session/request_permission", {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "tc-w", "title": "Write", "locations": [{"path": str(git_file)}]},
                "options": [{"optionId": "approve_once", "kind": "allow_once"}, {"optionId": "reject", "kind": "reject_once"}],
            })
            # Uncached request missing kind/rawInput must fail closed even under workspace_write.
            uncached = sess._request("session/request_permission", {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "tc-unknown", "title": "Write", "locations": [{"path": str(git_file)}]},
                "options": [{"optionId": "approve_once", "kind": "allow_once"}, {"optionId": "reject", "kind": "reject_once"}],
            })
            return reply, uncached, evs

        r_ww, u_ww, ev_ww = asyncio.run(check_cache("workspace_write"))
        self.assertEqual(r_ww, {"outcome": {"outcome": "selected", "optionId": "approve_once"}})
        self.assertEqual(u_ww, {"outcome": {"outcome": "selected", "optionId": "reject"}})
        self.assertTrue(any(e.get("kind") == "approval.decided" and e.get("id") == "tc-unknown" and e.get("denied") for e in ev_ww))

        r_ro, _, ev_ro = asyncio.run(check_cache("read_only"))
        self.assertEqual(r_ro, {"outcome": {"outcome": "selected", "optionId": "reject"}})
        self.assertTrue(any(e.get("kind") == "approval.decided" and e.get("id") == "tc-w" and e.get("denied") for e in ev_ro))
        self.assertEqual(git_file.read_text(encoding="utf-8"), "base\n")

        # policy._workspace_edit rejects invalid mode and outside-workspace paths
        self.assertFalse(policy._workspace_edit(
            {"locations": [{"path": str(git_file)}], "rawInput": {"path": "tracked.txt", "content": "x", "mode": "bad"}},
            "edit", self.workspace,
        ))
        self.assertTrue(policy._workspace_edit(
            {"locations": [{"path": str(git_file)}], "rawInput": {"path": "tracked.txt", "content": "x", "mode": "overwrite"}},
            "edit", self.workspace,
        ))

    def test_ask_user_question_always_rejects_without_policy_denial(self):
        for pol in ("deny_all", "read_only", "workspace_write", "allow_all", "full_access"):
            with self.subTest(policy=pol):
                summary = events.Summary(workspace=self.workspace)
                sess = acp.AcpSession(self.workspace, summary.consume, policy=pol)
                summary.consume({"kind": "turn.started"})
                sess.session_id = "s1"
                sess._active = True
                sess._chunks = []
                sess._notification("session/update", {"sessionId": "s1", "update": {
                    "sessionUpdate": "tool_call", "toolCallId": "q1", "title": "AskUserQuestion", "kind": "other", "status": "pending",
                }})
                sess._notification("session/update", {"sessionId": "s1", "update": {
                    "sessionUpdate": "tool_call_update", "toolCallId": "q1", "title": "Asking user questions", "kind": "other", "status": "in_progress",
                }})
                reply = sess._request("session/request_permission", {
                    "sessionId": "s1",
                    "toolCall": {"toolCallId": "q1", "title": "Asking user questions"},
                    "options": [
                        {"optionId": "q0_opt_0", "name": "Yes", "kind": "allow_once"},
                        {"optionId": "q0_skip", "name": "Skip", "kind": "reject_once"},
                    ],
                })
                self.assertEqual(reply, {"outcome": {"outcome": "selected", "optionId": "q0_skip"}})
                self.assertIsNone(summary.last_denial)
                # Direct policy.permission_choice check too
                choice, granted = policy.permission_choice(
                    {"title": "AskUserQuestion"},
                    [{"optionId": "q0_opt_0", "kind": "allow_once"}, {"optionId": "q0_skip", "kind": "reject_once"}],
                    pol,
                )
                self.assertFalse(granted)
                self.assertEqual(choice, {"outcome": {"outcome": "selected", "optionId": "q0_skip"}})

    def test_post_turn_usage_update_replaying_history_and_async_compact_suppression(self):
        script = {
            "mode": "kimi",
            "handshake": {
                "session/load": {
                    "before": [
                        {"update": {"sessionUpdate": "usage_update", "used": 9000, "size": 10000}},
                        {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "OLD"}}},
                    ]
                }
            },
            "turns": [
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hello world"}}},
                    {"stop": "end_turn", "after": [
                        {"delay": 0.02, "update": {"sessionUpdate": "usage_update", "used": 3200, "size": 32000}},
                        {"delay": 0.01, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction completed."}}},
                    ]},
                ]
            ],
        }
        sp = self.root / "usage.json"
        sp.write_text(json.dumps(script), encoding="utf-8")
        sp_events = []
        all_evs = []

        async def run_full():
            sess = acp.AcpSession(self.workspace, sp_events.append, required_mode="default")
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                res = await sess.prompt("ping")
                for _ in range(50):
                    if any(e.get("kind") == "usage" for e in sp_events):
                        break
                    await asyncio.sleep(0.02)
                all_evs.extend(sp_events)
                sp_events.clear()
                await sess._disconnect()
                await sess._connect(sess.session_id)
                return res, list(sp_events), sess.unknown_updates, sess.compact_advertised
            finally:
                await sess.close()

        res, load_evs, unknown_updates, compact_adv = asyncio.run(run_full())
        self.assertEqual(res["stopReason"], "end_turn")
        self.assertEqual([e["usage"] for e in all_evs if e.get("kind") == "usage"], [{"used": 3200, "size": 32000}])
        self.assertEqual([e["text"] for e in all_evs if e.get("kind") == "message.final"], ["hello world"])
        self.assertNotIn("Compaction completed", str(all_evs))
        self.assertFalse(any(e.get("kind") == "usage" for e in load_evs))
        self.assertEqual(dict(unknown_updates), {})
        self.assertTrue(compact_adv)

    def test_kimi_async_compact_late_completion_queued_turn_and_auto_compact_usage(self):
        worker = Session.__new__(Session)
        worker.cfg = config.validate(self.host_doc())["kimi-dev"]
        worker.adapter = acp.AcpSession(self.workspace, lambda e: None, required_mode="default", compact_mode="async")
        worker.adapter.compact_advertised = True
        worker.context_pct = 90
        worker.status = {}
        worker.handle = "kimi-dev"
        comp = compaction.Compaction(worker)
        comp.supported = True
        comp.turns = 20
        worker.cfg["auto_compact_pct"] = 80
        self.assertTrue(comp.capable)
        self.assertTrue(comp.due())

        # Late split completion + stray chunk during Phase 2: queued turn starts only after completion, no leak,
        # and post-turn usage_update on the following turn populates after_pct.
        compact_script = {
            "mode": "kimi",
            "compactSteps": [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Context compaction started \u2014 it runs in the background"}}},
                {"stop": "end_turn", "after": [
                    {"delay": 0.03, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "noise during wait\n"}}},
                    {"delay": 0.02, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction "}}},
                    {"delay": 0.02, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "completed.\n- Messages compacted: 4\n- Tokens before: 2000\n- Tokens after: 400"}}},
                ]},
            ],
            "turns": [[
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "clean next turn"}}},
                {"stop": "end_turn", "after": [
                    {"delay": 0.01, "update": {"sessionUpdate": "usage_update", "used": 3200, "size": 32000}},
                ]},
            ]],
        }
        sp = self.root / "compact-async.json"
        sp.write_text(json.dumps(compact_script), encoding="utf-8")

        async def run_async_compact():
            evs = []
            order = []
            sess = acp.AcpSession(self.workspace, evs.append, required_mode="default", compact_mode="async")
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                ctask = asyncio.create_task(sess.compact(5))
                # Give compact() a moment to finish Phase 1 (end_turn) and enter Phase 2 wait while _compacting=True.
                for _ in range(30):
                    if sess._compact_prompt_done:
                        break
                    await asyncio.sleep(0.005)
                self.assertTrue(sess._compact_prompt_done)
                self.assertTrue(sess._compacting)
                with self.assertRaises(RuntimeError):
                    await sess.prompt("concurrent blocked")

                async def queued_turn():
                    await ctask
                    order.append("compacted")
                    r = await sess.prompt("after compact")
                    order.append("prompted")
                    return r

                res = await queued_turn()
                for _ in range(40):
                    if any(e.get("kind") == "usage" for e in evs):
                        break
                    await asyncio.sleep(0.01)
                return order, res, evs
            finally:
                await sess.close()

        order, res, evs = asyncio.run(run_async_compact())
        self.assertEqual(order, ["compacted", "prompted"])
        self.assertEqual(res["stopReason"], "end_turn")
        finals = [e["text"] for e in evs if e.get("kind") == "message.final"]
        self.assertEqual(finals, ["clean next turn"])
        self.assertNotIn("Compaction completed", str(evs))
        self.assertNotIn("Context compaction started", str(evs))
        self.assertNotIn("noise during wait", str(evs))
        usages = [e["usage"] for e in evs if e.get("kind") == "usage"]
        self.assertEqual(usages, [{"used": 3200, "size": 32000}])

        # Compaction lifecycle: after_pct stays None until next turn's usage_update calls comp.measure().
        comp.last = {"request_id": "req-1", "origin": "auto", "before_pct": 90, "after_pct": None, "at": "2026-12-06T00:00:00+00:00"}
        comp.measure(round(usages[0]["used"] * 100 / usages[0]["size"]))
        self.assertEqual(comp.last["after_pct"], 10)
        self.assertEqual(comp.pending_ack["status"], "applied")
        self.assertEqual(comp.pending_ack["after_pct"], 10)

    def test_kimi_async_compact_already_running_ack_waits_for_completion(self):
        script = {
            "mode": "kimi",
            "compactSteps": [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "A context compaction is already running."}}},
                {"stop": "end_turn", "after": [
                    {"delay": 0.03, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction completed.\n- Messages compacted: 2"}}},
                ]},
            ],
        }
        sp = self.root / "compact-running.json"
        sp.write_text(json.dumps(script), encoding="utf-8")

        async def go():
            sess = acp.AcpSession(self.workspace, lambda e: None, required_mode="default", compact_mode="async")
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                await sess.compact(3)
                self.assertIsNotNone(sess.connection)
                self.assertFalse(sess.connection.closed)
            finally:
                await sess.close()

        asyncio.run(go())

    def test_kimi_async_compact_failure_cancelled_blocked_and_crash_fast_reject(self):
        # 1. "/compact failed:" with end_turn fails fast with compact_rejected without closing child
        # 2. "Compaction cancelled." after started ack fails fast with compact_rejected
        # 3. "Compaction is blocked..." after started ack fails fast with compact_rejected
        # 4. Unexpected child exit during Phase 2 fails fast with agent_exited
        cases = (
            ("failed-ack", [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "/compact failed: No messages to compact in current history."}}},
                {"stop": "end_turn"},
            ], "compact_rejected", True),
            ("cancelled-after", [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Context compaction started \u2014 running"}}},
                {"stop": "end_turn", "after": [
                    {"delay": 0.01, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction cancelled."}}},
                ]},
            ], "compact_rejected", True),
            ("blocked-after", [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Context compaction started \u2014 running"}}},
                {"stop": "end_turn", "after": [
                    {"delay": 0.01, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction is blocked by the current turn; retry when the turn is idle."}}},
                ]},
            ], "compact_rejected", True),
            ("crash-after", [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Context compaction started \u2014 running"}}},
                {"stop": "end_turn", "after": [{"delay": 0.01, "crash": True}]},
            ], "agent_exited", False),
        )
        for name, csteps, expected_kind, keep_alive in cases:
            with self.subTest(case=name):
                sp = self.root / f"{name}.json"
                sp.write_text(json.dumps({"mode": "kimi", "compactSteps": csteps}), encoding="utf-8")

                async def run_case():
                    sess = acp.AcpSession(self.workspace, lambda e: None, required_mode="default", compact_mode="async")
                    try:
                        await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                        t0 = time.monotonic()
                        with self.assertRaises(TransportError) as ctx:
                            await sess.compact(5)
                        elapsed = time.monotonic() - t0
                        self.assertEqual(ctx.exception.kind, expected_kind)
                        self.assertLess(elapsed, 2.0)
                        if keep_alive:
                            self.assertIsNotNone(sess.connection)
                            self.assertFalse(sess.connection.closed)
                        self.assertFalse(sess._compacting)
                    finally:
                        await sess.close()

                asyncio.run(run_case())

    def test_kimi_async_compact_timeout_closes_child_and_reconnects(self):
        script = {
            "mode": "kimi",
            "ignore_cancel": True,
            "compactSteps": [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Context compaction started \u2014 hanging"}}},
                {"stop": "end_turn"},
            ],
            "turns": [[
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "recovered reply"}}},
                {"stop": "end_turn"},
            ]],
        }
        sp = self.root / "compact-timeout.json"
        sp.write_text(json.dumps(script), encoding="utf-8")

        async def go():
            evs = []
            sess = acp.AcpSession(self.workspace, evs.append, required_mode="default", compact_mode="async")
            sess.CANCEL_GRACE = 5
            worker = Session.__new__(Session)
            worker.cfg = {"compact_timeout_seconds": 0.15}
            worker.adapter = sess
            worker.stop = threading.Event()
            worker.client = MagicMock()
            comp = compaction.Compaction(worker)
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                err = await comp.execute(1)
                self.assertEqual(err, "Compaction timed out.")
                self.assertIsNone(sess.connection)
                self.assertFalse(sess._compacting)
                # Subsequent prompt reconnects cleanly via §20 path.
                res = await sess.prompt("recover")
                return res, evs
            finally:
                await sess.close()

        res, evs = asyncio.run(go())
        self.assertEqual(res["stopReason"], "end_turn")
        finals = [e["text"] for e in evs if e.get("kind") == "message.final"]
        self.assertEqual(finals, ["recovered reply"])

    def test_sync_compact_path_unchanged_for_agy_and_grok(self):
        script = {
            "mode": "kimi",
            "compactSteps": [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Done synchronously"}}},
                {"stop": "end_turn"},
            ],
        }
        sp = self.root / "compact-sync.json"
        sp.write_text(json.dumps(script), encoding="utf-8")

        async def go():
            sess = acp.AcpSession(self.workspace, lambda e: None, compact_mode="sync")
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                await sess.compact(2)
                self.assertIsNotNone(sess.connection)
                self.assertFalse(sess.connection.closed)
            finally:
                await sess.close()

        asyncio.run(go())

    def test_kimi_async_compact_unexpected_ack_closes_child_and_reconnects(self):
        script = {
            "mode": "kimi",
            "compactSteps": [
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Background compaction queued."}}},
                {"stop": "end_turn"},
            ],
            "turns": [[
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "reconnected reply"}}},
                {"stop": "end_turn"},
            ]],
        }
        sp = self.root / "compact-unknown-ack.json"
        sp.write_text(json.dumps(script), encoding="utf-8")

        async def go():
            evs = []
            sess = acp.AcpSession(self.workspace, evs.append, required_mode="default", compact_mode="async")
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                with self.assertRaises(TransportError) as ctx:
                    await sess.compact(5)
                self.assertEqual(ctx.exception.kind, "compact_rejected")
                self.assertIsNone(sess.connection)
                self.assertFalse(sess._compacting)
                res = await sess.prompt("next")
                return res, evs
            finally:
                await sess.close()

        res, evs = asyncio.run(go())
        self.assertEqual(res["stopReason"], "end_turn")
        self.assertEqual([e["text"] for e in evs if e.get("kind") == "message.final"], ["reconnected reply"])

    def test_kimi_async_active_turn_suppresses_all_seven_compaction_prefixes_sync_unchanged(self):
        midturn_updates = [
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Start answer. "}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\nCompacting conversation context\u2026"}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "  Compacting conversation context with instruction: keep diffs"}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction is blocked by the current turn; retry when the turn is idle."}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction completed.\n- Messages compacted: 3\n- Tokens before: 1200\n- Tokens after: 300"}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Context compaction started \u2014 running"}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "A context compaction is already running."}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "/compact failed: busy"}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Compaction cancelled."}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Note: Compaction completed. is a status line. "}}},
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "End answer."}}},
            {"stop": "end_turn"},
        ]
        sp = self.root / "midturn-auto-compact.json"
        sp.write_text(json.dumps({"mode": "kimi", "turns": [midturn_updates]}), encoding="utf-8")

        async def run_mode(mode_name):
            evs = []
            sess = acp.AcpSession(self.workspace, evs.append, required_mode="default", compact_mode=mode_name)
            try:
                await sess.open([sys.executable, str(FAKE), "--script", str(sp)], log_path=None, profile_arg=None)
                res = await sess.prompt("hello")
                return res, evs
            finally:
                await sess.close()

        res_async, evs_async = asyncio.run(run_mode("async"))
        self.assertEqual(res_async["stopReason"], "end_turn")
        deltas_async = [e["text"] for e in evs_async if e.get("kind") == "message.delta"]
        self.assertEqual(deltas_async, ["Start answer. ", "Note: Compaction completed. is a status line. ", "End answer."])
        self.assertEqual(sum(e.get("kind") == "session.compacted" for e in evs_async), 1)
        finals_async = [e["text"] for e in evs_async if e.get("kind") == "message.final"]
        self.assertEqual(finals_async, ["Start answer. Note: Compaction completed. is a status line. End answer."])

        res_sync, evs_sync = asyncio.run(run_mode("sync"))
        self.assertEqual(res_sync["stopReason"], "end_turn")
        finals_sync = [e["text"] for e in evs_sync if e.get("kind") == "message.final"][0]
        self.assertIn("Compacting conversation context", finals_sync)
        self.assertIn("Compaction is blocked", finals_sync)

    def test_deny_all_and_guest_turns_fail_closed_before_spawning_kimi(self):
        worker = Session.__new__(Session)
        worker.cfg = config.validate(self.host_doc())["kimi-dev"]
        worker.adapter = acp.AcpSession(self.workspace, lambda e: None, required_mode="default")
        worker.handle = "kimi-dev"
        worker.cancel_reason = None
        worker.stop = threading.Event()
        worker.force_due = lambda: False
        worker.save = lambda **kw: None
        worker.deliver = lambda mid, rec: None
        worker.finish_guest_denied = lambda mid, rec: None
        worker.prepare_claim_model = lambda: (_ for _ in ()).throw(AssertionError("should not touch provider"))
        saved_ledger = []
        with patch.object(store, "ledger_set", side_effect=lambda h, mid, **kw: (saved_ledger.append(kw), kw)[-1]):
            asyncio.run(worker.turn({"id": 99, "sender": {"kind": "guest"}, "body": "read secret"}))
        self.assertEqual(saved_ledger[-1]["state"], "guest_denied_pending")
        self.assertEqual(saved_ledger[-1]["outcome"], "guest_denied")
        self.assertIsNone(saved_ledger[-1]["reply"])
        # Non-guest turn under host deny_all still records explicit refusal reply.
        doc_deny = self.host_doc()
        doc_deny["permission_policy"] = "deny_all"
        worker.cfg = config.validate(doc_deny)["kimi-dev"]
        with patch.object(store, "ledger_set", side_effect=lambda h, mid, **kw: (saved_ledger.append(kw), kw)[-1]):
            asyncio.run(worker.turn({"id": 100, "sender": {"kind": "owner"}, "body": "read secret"}))
        self.assertEqual(saved_ledger[-1]["state"], "reply_pending")
        self.assertIn("cannot run tools", saved_ledger[-1]["reply"])

    def test_open_adapter_refusal_before_prompt_surfaces_specific_reply(self):
        expected = {
            "kimi_profile_unsafe": "Refused: Kimi profile config.toml is missing required safety settings.",
            "unsafe_provider_mode": "Refused: provider mode could not be reset to manual approval.",
        }
        for err_kind, expected_reply in expected.items():
            with self.subTest(error_kind=err_kind):
                worker = Session.__new__(Session)
                worker.cfg = config.validate(self.host_doc())["kimi-dev"]
                worker.adapter = acp.AcpSession(self.workspace, lambda e: None, required_mode="default")
                worker.handle = "kimi-dev"
                worker.cancel_reason = None
                worker.claim_cancel = None
                worker.stop = threading.Event()
                worker.force_due = lambda: False
                worker.save = lambda **kw: None
                worker.persist_session = lambda: None
                worker.working_in_flight = lambda mid: False
                worker.progress_bullet_tag = False
                worker.header_tag = "hdr"
                worker.principal = {}
                worker.context_pct = None
                worker.selection_pending = False
                worker._recovery_summary = None
                worker.active_mid = 100
                worker.next_beat = time.monotonic() + 60
                worker.report_working = lambda mid, note, bullets: None
                recorded = []
                worker.record_outcome = lambda mid, body: (recorded.append((mid, body)), {"state": "reply_pending", "reply": body})[1]

                worker.deliver = lambda mid, rec: None

                async def fail_open():
                    raise TransportError(err_kind)

                worker.prepare_claim_model = fail_open
                asyncio.run(worker._provider_turn({"id": 100, "sender": {"kind": "owner"}, "body": "hi"}, "read_only"))
                self.assertEqual(recorded, [(100, expected_reply)])


class ProgressCatalogAndProbeTests(KimiIsolatedMixin, unittest.TestCase):
    def test_config_options_only_catalog_and_absences(self):
        choices = models.ModelChoices([], [
            {"type": "select", "id": "model", "category": "model", "currentValue": "kimi-k2.5",
             "options": [{"value": "kimi-k2.5", "name": "kimi-k2.5"}, {"value": "kimi-k2-thinking", "name": "kimi-k2-thinking"}]},
            {"type": "select", "id": "thinking", "category": "thought_level", "currentValue": "off",
             "options": [{"value": "off", "name": "Thinking Off"}, {"value": "on", "name": "Thinking On"}]},
        ])
        self.assertEqual(choices.mode, "config_options")
        self.assertEqual(choices.selection(None), ("kimi-k2.5", "Off"))
        target, steps, sel = choices.resolve_steps("kimi-k2-thinking", "On", None)
        self.assertEqual(target, "kimi-k2-thinking:on")
        self.assertEqual(steps, [("model", "kimi-k2-thinking"), ("thinking", "on")])
        self.assertTrue(choices.confirms_absence({}, choices.config_options, "removed-model", None))
        empty = models.ModelChoices([], [])
        self.assertEqual(empty.variants, {})

    def test_kimi_tool_normalization_and_redaction(self):
        for audience in ("private", None):
            summary = events.Summary(workspace=self.workspace, audience=audience, tagged=True)
            steps = summary.steps
            # WebSearch (fetch + query without url -> search): clean query visible
            for u in (
                {"sessionUpdate": "tool_call", "toolCallId": "ws-ok", "title": "WebSearch", "kind": "fetch", "status": "pending"},
                {"sessionUpdate": "tool_call_update", "toolCallId": "ws-ok", "title": "WebSearch", "kind": "fetch", "status": "in_progress",
                 "rawInput": {"query": "python 3.11 release"}},
                {"sessionUpdate": "tool_call_update", "toolCallId": "ws-ok", "status": "completed"},
            ):
                for ev in events.normalize(u, self.workspace, steps=steps):
                    summary.consume(ev)

            # WebSearch with secret token must withhold query
            for u in (
                {"sessionUpdate": "tool_call", "toolCallId": "ws-sec", "title": "WebSearch", "kind": "fetch", "status": "pending"},
                {"sessionUpdate": "tool_call_update", "toolCallId": "ws-sec", "title": "WebSearch", "kind": "fetch", "status": "in_progress",
                 "rawInput": {"query": "python --token secretval123"}},
                {"sessionUpdate": "tool_call_update", "toolCallId": "ws-sec", "status": "completed"},
            ):
                for ev in events.normalize(u, self.workspace, steps=steps):
                    summary.consume(ev)

            # FetchURL with userinfo + secret param: stripped in private, fail-closed in member
            for u in (
                {"sessionUpdate": "tool_call", "toolCallId": "fu", "title": "FetchURL", "kind": "other", "status": "pending"},
                {"sessionUpdate": "tool_call_update", "toolCallId": "fu", "title": "Fetching: https://docs.example.test", "kind": "other", "status": "in_progress",
                 "rawInput": {"url": "https://user:pass99@docs.example.test/3.11/?token=secreturl99"}},
                {"sessionUpdate": "tool_call_update", "toolCallId": "fu", "status": "completed"},
            ):
                for ev in events.normalize(u, self.workspace, steps=steps):
                    summary.consume(ev)

            # Clean FetchURL displays public registrable domain in member mode
            for u in (
                {"sessionUpdate": "tool_call", "toolCallId": "fu2", "title": "FetchURL", "kind": "other", "status": "pending"},
                {"sessionUpdate": "tool_call_update", "toolCallId": "fu2", "title": "Fetching: https://sub.example.org/page", "kind": "other", "status": "in_progress",
                 "rawInput": {"url": "https://sub.example.org/page"}},
                {"sessionUpdate": "tool_call_update", "toolCallId": "fu2", "status": "completed"},
            ):
                for ev in events.normalize(u, self.workspace, steps=steps):
                    summary.consume(ev)

            # Glob (read + pattern -> local_search in private mode, preserved after locations update)
            for u in (
                {"sessionUpdate": "tool_call", "toolCallId": "gl", "title": "Glob", "kind": "read", "status": "pending"},
                {"sessionUpdate": "tool_call_update", "toolCallId": "gl", "title": "Searching *.py", "kind": "read", "status": "in_progress",
                 "rawInput": {"pattern": "*.py", "path": "src"}},
                {"sessionUpdate": "tool_call_update", "toolCallId": "gl", "status": "completed", "locations": [{"path": str(self.workspace / "src" / "a.py")}]},
            ):
                for ev in events.normalize(u, self.workspace, steps=steps):
                    summary.consume(ev)

            # Bash live-output updates must never overwrite command labels or leak stdout
            for u in (
                {"sessionUpdate": "tool_call", "toolCallId": "sh", "title": "Bash", "kind": "execute", "status": "pending"},
                {"sessionUpdate": "tool_call_update", "toolCallId": "sh", "title": "Run tests", "kind": "execute", "status": "in_progress",
                 "rawInput": {"command": "pytest -q", "description": "Run tests"}},
                {"sessionUpdate": "tool_call_update", "toolCallId": "sh", "content": [{"type": "content", "content": {"type": "text", "text": "RAW_STDOUT_SECRET"}}]},
                {"sessionUpdate": "tool_call_update", "toolCallId": "sh", "status": "completed"},
            ):
                for ev in events.normalize(u, self.workspace, steps=steps):
                    summary.consume(ev)

            packet = steps.packet(tagged=True)
            rendered = json.dumps(packet)
            self.assertNotIn("secretval123", rendered)
            self.assertNotIn("secreturl99", rendered)
            self.assertNotIn("pass99", rendered)
            self.assertNotIn("RAW_STDOUT_SECRET", rendered)
            kinds_by_tag = [b.get("tag") for b in packet["bullets"]]
            self.assertIn("search", kinds_by_tag)
            self.assertIn("fetch", kinds_by_tag)
            if audience == "private":
                glob_row = [b for b in packet["bullets"] if "*.py" in b["text"]]
                self.assertEqual(len(glob_row), 1)
                self.assertEqual(glob_row[0]["tag"], "search")
                self.assertEqual(steps.find("fu").kind, "fetch")
                self.assertEqual([b["text"] for b in packet["bullets"] if b.get("tag") == "fetch"],
                                 ["https://docs.example.test/3.11/", "https://sub.example.org/page"])
            else:
                fetch_texts = [b["text"] for b in packet["bullets"] if b.get("tag") == "fetch"]
                self.assertEqual(fetch_texts, ["Fetched a page", "example.org"])

        # Guest/coarse turn never reads rawInput/title and keeps coarse generic labels
        class Unreadable(dict):
            def get(self, key, default=None):
                if key in ("rawInput", "rawOutput", "locations", "title"):
                    raise AssertionError(key)
                return super().get(key, default)

        for flag_kw in ({"guest": True}, {"audience": "coarse"}):
            guest = events.Summary(workspace=self.workspace, **flag_kw)
            for u in (
                Unreadable(sessionUpdate="tool_call", toolCallId="g1", title="WebSearch", kind="fetch", status="pending"),
                Unreadable(sessionUpdate="tool_call_update", toolCallId="g1", kind="fetch", status="in_progress", rawInput={"query": "super secret"}),
                Unreadable(sessionUpdate="tool_call_update", toolCallId="g1", status="completed"),
                Unreadable(sessionUpdate="tool_call", toolCallId="g2", title="FetchURL", kind="other", status="pending"),
                Unreadable(sessionUpdate="tool_call_update", toolCallId="g2", kind="other", status="in_progress", rawInput={"url": "https://secret.example.com/p"}),
                Unreadable(sessionUpdate="tool_call_update", toolCallId="g2", status="completed"),
            ):
                for ev in events.normalize(u, self.workspace, steps=guest.steps):
                    guest.consume(ev)
            guest_texts = [b["text"] for b in guest.steps.packet(tagged=False)["bullets"]]
            self.assertEqual(guest_texts, ["Fetched a page", "Used a tool"])

    def test_probe_capabilities_and_kimi_probe_exercise(self):
        for key in ("kimi", "kimi-code", "moonshot"):
            row = config.validate(self.host_doc(provider_key=key))["kimi-dev"]
            self.assertEqual(probe.capabilities(row), {"switch", "compact", "search", "fetch", "permission"})
        script = {"mode": "kimi", "kimiProbe": True}
        sp = self.root / "probe-kimi.json"
        sp.write_text(json.dumps(script), encoding="utf-8")
        row = config.validate(self.host_doc(provider_extra={"command": [sys.executable, str(FAKE), "--script", str(sp)]}))["kimi-dev"]
        with redirect_stdout(io.StringIO()):
            rc = probe.command(self.state_dir, row)
        self.assertEqual(rc, 2)  # First complete baseline exits 2 cleanly!
        runs = list((self.state_dir / "probes" / "kimi" / "runs").glob("*.json"))
        self.assertEqual(len(runs), 1)
        run = json.loads(runs[0].read_text(encoding="utf-8"))
        self.assertEqual(run["version"], "2.9.0")
        self.assertTrue(run["complete"])
        self.assertEqual(run["steps"]["compact"], "ok")
        self.assertEqual(run["steps"]["switch"], "ok")
        self.assertEqual(run["steps"]["search"], "ok")
        self.assertEqual(run["steps"]["fetch"], "ok")
        self.assertEqual(run["shape"]["unknown_counts"], {})

        # Verify initialize authMethods._meta keys from real kimi 2.9.0 (terminal-auth, label) stay known
        init_shape = probe.Shape("acp")
        init_shape.packet("out", {"id": 1, "method": "initialize"})
        init_shape.packet("in", {"id": 1, "result": {
            "protocolVersion": 1,
            "authMethods": [{"id": "kimi-code", "name": "Kimi Code", "_meta": {"terminal-auth": {"command": ["kimi", "login"]}, "label": "Kimi"}}],
        }})
        self.assertEqual(init_shape.data()["unknown_counts"], {})

        # Verify Kimi compaction prefix markers recorded on in/session/update.params.update.content.text without raw text,
        # and verify upstream removal/change flags as "breaking".
        msg_path = "in/session/update.params.update.content.text"
        recorded_markers = set(run["shape"]["paths"][msg_path]["markers"])
        self.assertIn("M_COMPACT_STARTED", recorded_markers)
        self.assertIn("M_COMPACT_COMPLETED", recorded_markers)
        run_text = runs[0].read_text(encoding="utf-8")
        self.assertNotIn("Messages compacted", run_text)
        self.assertNotIn("Context compaction started", run_text)

        before = probe.Shape("acp")
        after = probe.Shape("acp")
        for idx, (label, prefix) in enumerate(probe.COMPACT_PREFIX_MARKERS.items()):
            pkt = {"method": "session/update", "params": {"sessionId": "s", "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"{prefix} secret-{idx}"}}}}
            before.packet("in", pkt)
            if label != "M_COMPACT_COMPLETED":
                after.packet("in", pkt)
        self.assertEqual(set(before.data()["paths"][msg_path]["markers"]), set(probe.COMPACT_PREFIX_MARKERS))
        self.assertNotIn("secret-", json.dumps(before.data()))
        steps_ok = {s: "ok" for s in probe.STEPS}
        diffs = probe.changes({"shape": before.data(), "steps": steps_ok}, {"shape": after.data(), "steps": steps_ok}, "acp")
        self.assertTrue(any(d["path"] == msg_path and d["class"] == "breaking" for d in diffs))

        # Fallback to ["kimi", "--version"] when agentInfo.version is absent
        v_row = {**row, "version_cmd": [sys.executable, "-c", "print('kimi 2.9.1')"]}
        self.assertEqual(versions.installed(v_row, None), ("2.9.1", "version_cmd"))
        self.assertEqual(versions.version_command({**row, "version_cmd": None, "argv": ["kimi", "acp"]}), ["kimi", "--version"])

    def _run_kimi_trace_probe(self, name, script, *, session_extra=None):
        sub_state = _private_tree(self.root / f"probe-{name}-state")
        sp = self.root / f"probe-{name}.json"
        trace = self.root / f"probe-{name}.jsonl"
        sp.write_text(json.dumps(script), encoding="utf-8")
        row = config.validate(self.host_doc(
            provider_extra={"command": [sys.executable, str(FAKE), "--script", str(sp), "--trace", str(trace)]},
            session_extra=session_extra,
        ))["kimi-dev"]
        out = io.StringIO()
        with redirect_stdout(out):
            rc = probe.command(sub_state, row)
        runs = list((sub_state / "probes" / "kimi" / "runs").glob("*.json"))
        self.assertEqual(len(runs), 1)
        run = json.loads(runs[0].read_text(encoding="utf-8"))
        trace_msgs = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines() if line.strip()]
        return rc, run, trace_msgs

    def test_probe_restores_model_after_switch_and_overrides_read_only_policy(self):
        rc, run, trace_msgs = self._run_kimi_trace_probe(
            "restore",
            {"mode": "kimi", "kimiProbe": True, "kimiProbeRequireModel": "kimi-k2.5"},
            session_extra={"permission_policy": "read_only", "teammate_policy": "allow_all", "guest_policy": "deny_all"},
        )
        self.assertEqual(rc, 2)
        self.assertTrue(run["complete"])
        self.assertEqual(run["shape"]["unknown_counts"], {})
        for step_name in ("switch", "compact", "search", "fetch", "permission_owner", "permission_agent", "permission_guest"):
            self.assertEqual(run["steps"][step_name], "ok", run["steps"])

        model_idx = [
            (idx, m["params"]["value"])
            for idx, m in enumerate(trace_msgs)
            if m.get("method") == "session/set_config_option" and (m.get("params") or {}).get("configId") == "model"
        ]
        self.assertEqual([val for _, val in model_idx], ["kimi-k2-thinking", "kimi-k2.5"])
        restored_at = model_idx[-1][0]
        perm_prompts = [
            (idx, "".join(p.get("text", "") for p in (m.get("params") or {}).get("prompt", [])))
            for idx, m in enumerate(trace_msgs)
            if m.get("method") == "session/prompt"
            and "Use the Write tool to create probe-" in "".join(p.get("text", "") for p in (m.get("params") or {}).get("prompt", []))
        ]
        self.assertEqual(len(perm_prompts), 3)
        for tier, (idx, text) in zip(("owner", "agent", "guest"), perm_prompts):
            self.assertGreater(idx, restored_at)
            self.assertIn(f"probe-{tier}.txt", text)

        perm_outcomes = [
            (m.get("result") or {}).get("outcome", {}).get("optionId")
            for m in trace_msgs
            if isinstance(m.get("id"), str) and m["id"].startswith("permission-")
        ]
        self.assertEqual(perm_outcomes, ["approve_once", "approve_once", "reject"])

    def test_probe_restores_model_even_when_switch_prompt_fails(self):
        rc, run, trace_msgs = self._run_kimi_trace_probe(
            "finally",
            {"mode": "kimi", "kimiProbe": True, "kimiProbeRequireModel": "kimi-k2.5", "kimiProbeFailSwitchPrompt": True},
        )
        self.assertEqual(rc, 3)
        self.assertFalse(run["complete"])
        self.assertEqual(run["steps"]["switch"], "failed")
        for tier in ("permission_owner", "permission_agent", "permission_guest"):
            self.assertEqual(run["steps"][tier], "ok", run["steps"])
        model_values = [
            m["params"]["value"]
            for m in trace_msgs
            if m.get("method") == "session/set_config_option" and (m.get("params") or {}).get("configId") == "model"
        ]
        self.assertEqual(model_values, ["kimi-k2-thinking", "kimi-k2.5"])

    def test_probe_ask_user_question_known_shape_and_fails_closed(self):
        rc, run, trace_msgs = self._run_kimi_trace_probe(
            "askonly",
            {"mode": "kimi", "kimiProbe": True, "kimiProbeAskOnly": True},
        )
        self.assertEqual(rc, 3)
        self.assertFalse(run["complete"])
        for tier in ("permission_owner", "permission_agent", "permission_guest"):
            self.assertEqual(run["steps"][tier], "failed", run["steps"])
        self.assertEqual(run["shape"]["unknown_counts"], {})
        for expected_path in (
            "in/session/update.params.update.rawInput.questions[]",
            "in/session/update.params.update.rawInput.questions[].question",
            "in/session/update.params.update.rawInput.questions[].header",
            "in/session/update.params.update.rawInput.questions[].options[]",
            "in/session/update.params.update.rawInput.questions[].multi_select",
            "in/session/update.params.update.rawInput.background",
        ):
            self.assertIn(expected_path, run["shape"]["paths"])
        perm_outcomes = [
            (m.get("result") or {}).get("outcome", {}).get("optionId")
            for m in trace_msgs
            if isinstance(m.get("id"), str) and m["id"].startswith("permission-")
        ]
        self.assertEqual(perm_outcomes, ["q0_skip", "q0_skip", "q0_skip"])


class Pool3QuotaHelperTests(KimiIsolatedMixin, unittest.TestCase):
    def _start_server(self, handler_cls):
        srv = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        def stop():
            srv.shutdown()
            t.join(2)
            srv.server_close()
        self.addCleanup(stop)
        return srv.server_address[1]

    def test_oauth_key_computation_and_metrics_mapping(self):
        self.assertEqual(kimi_quota.resolve_oauth_storage_name(kimi_quota.resolve_oauth_key("https://auth.kimi.com", "https://api.kimi.com/coding/v1")), "kimi-code")
        expected_global = "kimi-code-env-" + hashlib.sha256(
            json.dumps({"oauthHost": "https://auth.kimi.ai", "baseUrl": "https://api.kimi.ai/coding/v1"}, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        self.assertEqual(kimi_quota.resolve_oauth_storage_name(kimi_quota.resolve_oauth_key("https://auth.kimi.ai", "https://api.kimi.ai/coding/v1")), expected_global)

        sample = {
            "usages": {
                "limit_5h": {"used_ratio": 0.25, "reset_time": "2026-12-06T20:00:00Z"},
                "limit_7d": {"used_ratio": 0.625, "reset_time": "1970-01-01T00:00:00Z"},
                "limit_month_total": {"used_ratio": 0.4, "reset_time": "2027-01-01T00:00:00Z"},
                "limit_month_code": {"used_ratio": 0.1, "reset_time": "2027-01-01T00:00:00Z"},
            }
        }
        metrics = quota.parse_metrics(json.dumps(sample))
        self.assertEqual(metrics, [
            {"name": "5-hour window", "remaining_pct": 75.0, "used_pct": 25.0, "resets_at": "2026-12-06T20:00:00Z"},
            {"name": "Weekly window", "remaining_pct": 37.5, "used_pct": 62.5},
            {"name": "Monthly window", "remaining_pct": 60.0, "used_pct": 40.0, "resets_at": "2027-01-01T00:00:00Z"},
        ])

    def test_reset_times_use_quota_timestamp_formats(self):
        for stamp in ("1797138000", "2026-12-13T05:00:00.1Z", "2026-12-13T05:00:00.123456789+00:00"):
            with self.subTest(stamp=stamp):
                entry = {"used_ratio": 0.1, "reset_time": stamp}
                self.assertEqual(kimi_quota.parse_kimi_usages({"limit_5h": entry})[0]["resets_at"], stamp)

    def test_fetch_usage_regions_redirect_refusal_and_zero_leakage(self):
        secret_tok = "kimi-super-secret-oauth-token-xyz"
        seen_auth = []
        raw_marker = "RAW_RESPONSE_SENTINEL"

        class Handler(http.server.BaseHTTPRequestHandler):
            mode = "ok"
            def log_message(self, *a): pass
            def do_GET(self):
                seen_auth.append((self.path, self.headers.get("Authorization")))
                if self.path == "/redirect-target":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if Handler.mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "/redirect-target")
                    self.end_headers()
                    return
                if Handler.mode == "bad_json":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write((raw_marker + " not json").encode())
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "usages": {
                        "limit_5h": {"used_ratio": 0.2, "reset_time": "2026-12-06T22:00:00Z"},
                        "limit_7d": {"used_ratio": 0.5, "reset_time": "2026-12-10T00:00:00Z"},
                        "limit_month_code": {"used_ratio": 0.1, "reset_time": "2027-01-01T00:00:00Z"},
                    },
                    "debug_sentinel": raw_marker,
                }).encode())

        port = self._start_server(Handler)
        # Setup global region + scoped credential filename!
        _write_private_text(self.kimi_home / "region", "global\n")
        _write_private_text(self.kimi_home / "config.toml", VALID_KIMI_TOML)
        scoped_name = kimi_quota.resolve_oauth_storage_name(kimi_quota.resolve_oauth_key("https://auth.kimi.ai", f"http://127.0.0.1:{port}/coding/v1"))
        cred_dir = _private_tree(self.kimi_home / "credentials")
        _write_private_text(cred_dir / f"{scoped_name}.json", json.dumps({"access_token": secret_tok}))

        env = {"KIMI_CODE_HOME": str(self.kimi_home), "KIMI_CODE_BASE_URL": f"http://127.0.0.1:{port}/coding/v1"}
        # Subprocess end-to-end via QuotaCache with legatus.py kimi-quota
        row = config.validate(self.host_doc(provider_extra={
            "quota_cmd": [sys.executable, str(KIMI_QUOTA_CLI)],
            "env": {"KIMI_CODE_BASE_URL": f"http://127.0.0.1:{port}/coding/v1"},
        }))["kimi-dev"]
        cache = quota.QuotaCache()
        self.addCleanup(cache.close)
        polled = cache.poll(row)
        self.assertEqual([m["name"] for m in polled], ["5-hour window", "Weekly window", "Monthly window"])
        self.assertEqual(seen_auth[-1], ("/coding/v1/usages", f"Bearer {secret_tok}"))

        # Also test `legatus.py kimi-quota` CLI under broken HOME
        cli_proc = subprocess.run(
            [sys.executable, str(LEGATUS_CLI), "kimi-quota"],
            env={**config.provider_environment(row), "HOME": "/nonexistent-home-for-test"},
            capture_output=True, text=True, check=False, timeout=10,
        )
        self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr)
        self.assertNotIn(secret_tok, cli_proc.stdout + cli_proc.stderr)
        self.assertNotIn(raw_marker, cli_proc.stdout + cli_proc.stderr)
        parsed = quota.parse_metrics(cli_proc.stdout)
        self.assertEqual(parsed, polled)

        # Redirect must NEVER follow or forward Authorization
        seen_auth.clear()
        Handler.mode = "redirect"
        with self.assertRaises(ValueError) as redir_exc:
            kimi_quota.fetch_usage(env=env)
        self.assertNotIn(secret_tok, str(redir_exc.exception))
        self.assertEqual(len(seen_auth), 1)

        # Bad JSON / secret token never leaked in QuotaCache error or logs
        Handler.mode = "bad_json"
        log_buf = io.StringIO()
        handler = logging.StreamHandler(log_buf)
        logger = logging.getLogger("legatuslib.quota")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        fail_proc = subprocess.run([sys.executable, str(KIMI_QUOTA_CLI)], env=config.provider_environment(row), capture_output=True, text=True)
        self.assertEqual(fail_proc.returncode, 1)
        self.assertEqual(fail_proc.stdout, "")
        self.assertNotIn(secret_tok, fail_proc.stderr)
        self.assertNotIn(raw_marker, fail_proc.stderr)

        # Non-loopback plain HTTP URL rejected
        with self.assertRaises(ValueError):
            kimi_quota.resolve_profile_endpoint(self.kimi_home, env={"KIMI_CODE_BASE_URL": "http://api.kimi.com/coding/v1"})


class KimiQuotaRefreshTests(KimiIsolatedMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.calls = []
        self.before_response = None
        self.status = 200
        self.usage_statuses = []
        self.marker = "private-response-marker"
        self.original = {
            "access_token": "previous-access", "refresh_token": "previous+grant/with&symbols=",
            "expires_at": time.time() - 1, "expires_in": 900, "scope": "profile", "other": {"keep": True},
        }
        self.grant = {
            "access_token": "renewed-access", "refresh_token": "renewed-grant",
            "expires_in": 900, "debug": self.marker,
        }
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, status, data):
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", "/redirect-target")
                self.end_headers()
                self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())

            def do_GET(self):
                fixture.calls.append(("GET", self.path, self.headers.get("Authorization")))
                status = fixture.usage_statuses.pop(0) if fixture.usage_statuses else 200
                self.respond(status, {"limit_5h": {"used_ratio": 0.1, "reset_time": fixture.marker},
                                      "detail": fixture.marker})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                fixture.calls.append(("POST", self.path, self.headers.get("Authorization"),
                                      self.headers.get_content_type(), parse_qs(body.decode("ascii"))))
                if fixture.before_response:
                    fixture.before_response()
                self.respond(fixture.status, fixture.grant)

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.host = f"http://127.0.0.1:{server.server_port}"
        self.env = {"KIMI_CODE_HOME": str(self.kimi_home), "KIMI_CODE_BASE_URL": self.host + "/coding/v1",
                    "KIMI_CODE_OAUTH_HOST": self.host}
        url, names, key = kimi_quota.resolve_profile_endpoint(self.kimi_home, self.env)
        self.assertEqual((url, key), (self.host + "/coding/v1/usages", None))
        self.path = self.kimi_home / "credentials" / (names[0] + ".json")
        self.lock = self.path.parent / (names[0] + ".lock")
        _write_private_text(self.path, json.dumps(self.original))

    def poll(self):
        result = kimi_quota.fetch_usage(self.env, timeout=3)
        self.assertEqual(result, [{"name": "5-hour window", "remaining_pct": 90.0, "used_pct": 10.0}])

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def assert_clean_failure(self):
        with self.assertRaises(ValueError) as failure:
            kimi_quota.fetch_usage(self.env, timeout=3)
        for private in (self.marker, self.original["access_token"], self.original["refresh_token"],
                        "renewed-access", "renewed-grant", str(self.kimi_home)):
            self.assertNotIn(private, repr(failure.exception))

    def test_expired_rotation_private_atomic_and_reused_by_next_poll(self):
        real_replace = os.replace
        synced = []
        def check_replace(src, dest):
            self.assertEqual(Path(src).parent, self.path.parent)
            self.assertEqual(dest, self.path)
            self.assertEqual(self.read(), self.original)
            config.check_private(Path(src))
            if os.name != "nt":
                self.assertEqual(os.stat(src).st_mode & 0o777, 0o600)
            self.assertTrue(synced)
            real_replace(src, dest)

        start = time.time()
        sync = os.fsync
        def record(fd):
            sync(fd)
            synced.append(True)

        with patch.object(os, "fsync", side_effect=record), patch.object(os, "replace", side_effect=check_replace):
            self.poll()
        config.check_private(self.path)
        saved = self.read()
        self.assertGreaterEqual(saved["expires_at"], start + 900)
        self.assertLessEqual(saved["expires_at"], time.time() + 900)
        self.assertEqual(saved, dict(self.original, access_token="renewed-access", refresh_token="renewed-grant",
                                     expires_at=saved["expires_at"]))
        self.poll()
        self.assertEqual(self.calls, [
            ("POST", "/api/oauth/token", None, "application/x-www-form-urlencoded",
             {"grant_type": ["refresh_token"], "refresh_token": [self.original["refresh_token"]],
              "client_id": [kimi_quota.OAUTH_CLIENT_ID]}),
            ("GET", "/coding/v1/usages", "Bearer renewed-access"),
            ("GET", "/coding/v1/usages", "Bearer renewed-access"),
        ])
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock})

    def test_expiry_margin_and_read_only_interface(self):
        with patch.object(kimi_quota, "time") as clock:
            clock.time.return_value = 1000
            self.path.write_text(json.dumps(dict(self.original, expires_at=1030)), encoding="utf-8")
            self.poll()
            clock.time.return_value = 1001
            self.assertEqual(kimi_quota.read_access_token(self.kimi_home, [self.path.stem]), "previous-access")
            self.poll()
        self.assertEqual([c[0] for c in self.calls], ["GET", "POST", "GET"])
        self.assertEqual(self.read()["expires_at"], 1901)

    def test_revoked_bearer_refreshes_and_retries_once_only(self):
        for final in (200, 401):
            with self.subTest(final=final):
                self.calls.clear()
                self.path.write_text(json.dumps(dict(self.original, expires_at=time.time() + 600)), encoding="utf-8")
                self.usage_statuses = [401, final]
                if final == 200:
                    self.poll()
                else:
                    self.assert_clean_failure()
                self.assertEqual([c[0] for c in self.calls], ["GET", "POST", "GET"])
                self.assertEqual([c[2] for c in self.calls], ["Bearer previous-access", None, "Bearer renewed-access"])
        self.calls.clear()
        self.usage_statuses = [403]
        self.assert_clean_failure()
        self.assertEqual([c[0] for c in self.calls], ["GET"])

    def test_401_after_preflight_uses_the_rotated_grant_then_stops(self):
        self.usage_statuses = [401, 401]
        self.assert_clean_failure()
        self.assertEqual([c[0] for c in self.calls], ["POST", "GET", "POST", "GET"])
        self.assertEqual(self.calls[2][4]["refresh_token"], ["renewed-grant"])

    def test_busy_cli_lock_prevents_grant_and_write_across_processes(self):
        from legatuslib.host import exclusive

        with exclusive(self.lock):
            for expired in (True, False):
                with self.subTest(expired=expired):
                    self.calls.clear()
                    if not expired:
                        live = dict(self.original, expires_at=time.time() + 600)
                        self.path.write_text(json.dumps(live), encoding="utf-8")
                        self.usage_statuses = [401]
                    original = self.path.read_bytes()
                    before = self.path.stat()
                    proc = subprocess.run([sys.executable, str(KIMI_QUOTA_CLI)],
                                          env={**os.environ, **self.env}, timeout=10, capture_output=True)
                    self.assertEqual(self.calls, [] if expired else [
                        ("GET", "/coding/v1/usages", "Bearer previous-access")])
                    self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (1, b"", b""))
                    self.assertEqual(self.path.read_bytes(), original)
                    after = self.path.stat()
                    self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                    self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock})
        self.calls.clear()
        self.usage_statuses = [401, 200]
        self.poll()
        self.assertEqual([c[0] for c in self.calls], ["GET", "POST", "GET"])

    def test_concurrent_cli_wins_even_on_rejected_grant_or_during_fsync(self):
        winner = dict(self.original, access_token="cli-access", refresh_token="cli-grant", expires_at=time.time() + 600)

        def cli_write():
            other = self.path.with_suffix(".new")
            other.write_text(json.dumps(winner), encoding="utf-8")
            os.replace(other, self.path)

        sync = os.fsync
        def cli_on_sync(fd):
            sync(fd)
            cli_write()

        for phase in ("during-grant", "rejected-grant", "during-fsync"):
            with self.subTest(phase=phase):
                self.calls.clear()
                self.path.write_text(json.dumps(self.original), encoding="utf-8")
                self.status = 400 if phase == "rejected-grant" else 200
                self.before_response = None if phase == "during-fsync" else cli_write
                with patch.object(os, "fsync", side_effect=cli_on_sync if phase == "during-fsync" else sync):
                    self.poll()
                self.assertEqual(self.read(), winner)
                self.assertEqual(self.calls[-1][2], "Bearer cli-access")
                self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock})

    def test_metadata_only_update_keeps_metadata_and_renewed_pair(self):
        sync = os.fsync
        def edit_metadata():
            self.path.write_text(json.dumps(dict(self.original, other={"revision": 2})), encoding="utf-8")

        def edit_once(fd):
            sync(fd)
            if self.read()["other"] == self.original["other"]:
                edit_metadata()

        for phase in ("during-grant", "during-fsync"):
            with self.subTest(phase=phase):
                self.calls.clear()
                self.path.write_text(json.dumps(self.original), encoding="utf-8")
                self.before_response = edit_metadata if phase == "during-grant" else None
                with patch.object(os, "fsync", side_effect=edit_once if phase == "during-fsync" else sync):
                    self.poll()
                saved = self.read()
                self.assertEqual(saved["other"], {"revision": 2})
                self.assertEqual(saved["access_token"], self.grant["access_token"])
                self.assertEqual(saved["refresh_token"], self.grant["refresh_token"])
                self.assertEqual([c[0] for c in self.calls], ["POST", "GET"])
                self.assertEqual(self.calls[-1][2], "Bearer renewed-access")
                self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock})

    def test_invalid_grant_and_redirects_never_replace_or_disclose(self):
        good = self.grant
        original = self.path.read_bytes()
        cases = [(status, {"error": self.marker}) for status in (301, 302, 303, 307, 308, 400, 401, 500)]
        cases += [(200, self.marker.encode()), (200, b"x" * (kimi_quota.MAX_RESPONSE_BYTES + 1)),
                  (200, dict(good, error=self.marker)), (200, []),
                  (200, {"access_token": "only", "expires_in": 30})]
        for field, values in (("expires_in", (0, -1, True, None, "900", 1.5, float("inf"))),
                              ("access_token", (None, "", "bad\r\nheader", 123)),
                              ("refresh_token", ("", " ", "bad\x00grant", False))):
            cases.extend((200, {**good, field: value}) for value in values)
        for i, (self.status, self.grant) in enumerate(cases):
            with self.subTest(i=i):
                self.calls.clear()
                self.assert_clean_failure()
                self.assertEqual([c[1] for c in self.calls], ["/api/oauth/token"])
                self.assertEqual(self.path.read_bytes(), original)
        self.status = 400
        self.grant = {"error_description": self.marker + str(self.kimi_home) + self.original["refresh_token"]}
        proc = subprocess.run([sys.executable, str(KIMI_QUOTA_CLI)], env={**os.environ, **self.env},
                              timeout=10, capture_output=True)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (1, b"", b""))

    def test_no_plain_http_grant_elsewhere_or_credential_leaks_from_failures(self):
        for host in ("http://example.invalid", "https://user:password@example.invalid", "https://example.invalid/?x",
                     "http://localhost.example.invalid", "http://127.0.0.1@other.invalid", "http://[::1]suffix"):
            with self.subTest(host=host), patch.object(urllib.request, "build_opener") as opener:
                with self.assertRaises(ValueError):
                    kimi_quota.resolve_profile_endpoint(self.kimi_home, dict(self.env, KIMI_CODE_OAUTH_HOST=host))
                opener.assert_not_called()
        with self.assertRaises(ValueError):
            kimi_quota.resolve_profile_endpoint(self.kimi_home, {"KIMI_CODE_OAUTH_HOST": self.host})
        for function in ("fsync", "replace"):
            with self.subTest(function=function), patch.object(os, function, side_effect=OSError(
                    self.marker, str(self.path), self.original["access_token"])):
                self.assert_clean_failure()
                self.assertEqual(self.read(), self.original)
                self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock})

    def test_no_write_on_ambiguous_credentials_or_concurrent_logout(self):
        for bad in ("", None, "bad grant"):
            invalid = dict(self.original, refresh_token=bad)
            self.path.write_text(json.dumps(invalid), encoding="utf-8")
            self.assert_clean_failure()
            self.assertEqual(self.read(), invalid)
        self.assertEqual(self.calls, [])
        self.path.write_text(json.dumps(self.original), encoding="utf-8")
        self.before_response = self.path.unlink
        self.assert_clean_failure()
        self.assertFalse(self.path.exists())
        self.assertEqual([c[0] for c in self.calls], ["POST"])

    def test_explicit_profile_key_and_api_fallback_stay_separate(self):
        _write_private_text(self.kimi_home / "config.toml", (
            '[providers."managed:kimi-code"]\n'
            f'base_url = "{self.host}/coding/v1"\n'
            'api_key = "api-fallback"\n'
            '[providers."managed:kimi-code".oauth]\n'
            f'oauth_host = "{self.host}"\nkey = "oauth/explicit"\n'
        ))
        self.env = {"KIMI_CODE_HOME": str(self.kimi_home)}
        url, names, fallback = kimi_quota.resolve_profile_endpoint(self.kimi_home, self.env)
        self.assertEqual(names, [self.path.stem, "explicit"])
        self.assertEqual(fallback, "api-fallback")
        explicit = self.path.with_name("explicit.json")
        explicit.write_text(json.dumps(dict(self.original, access_token="second")), encoding="utf-8")
        self.poll()
        self.assertEqual(self.read()["access_token"], "renewed-access")
        self.assertEqual(json.loads(explicit.read_text())["access_token"], "second")
        self.path.unlink()
        self.poll()
        self.assertEqual(json.loads(explicit.read_text())["access_token"], "renewed-access")
        self.assertFalse(self.path.exists())
        explicit.unlink()
        self.calls.clear()
        self.usage_statuses = [401]
        self.assert_clean_failure()
        self.assertEqual(self.calls, [("GET", "/coding/v1/usages", "Bearer api-fallback")])
        self.assertEqual(set(self.path.parent.iterdir()), {self.lock, explicit.with_suffix(".lock")})


if __name__ == "__main__":
    unittest.main()
