"""Section 23 acceptance tests: real subprocesses, durable state, HTTP retries and simulated clocks."""
import asyncio
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from legatuslib import config, probe, versions, watch, canary
from legatuslib.acp import AcpSession
from legatuslib.codex import CodexSession, required_field
from legatuslib.connector import Client, store
from legatuslib.session import Session
from legatuslib.jsonrpc import TransportError
from test_legatus_host import fixture

SCRIPTS = Path(__file__).resolve().parent
FAKE = SCRIPTS / "fake_probe_provider.py"
PRIVATE_DIRECTORY = config.private_directory


class Private(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        # Keep tests fast without weakening production ACLs; the subprocess tests below
        # exercise the real CLI and private directories separately.
        def directory(path):
            path.mkdir(parents=True, mode=0o700, exist_ok=True)
            return path
        p = patch.object(config, "private_directory", side_effect=directory)
        p.start()
        self.addCleanup(p.stop)
        self.cfg = {"argv": [sys.executable, str(FAKE)], "provider": "probe-test", "kind": "acp",
                    "workspace": self.root, "env": {}, "profile_arg": None,
                    "version_cmd": [sys.executable, str(FAKE), "--version"]}
        self.now = 100000
        self.clock = lambda: self.now

    def run_record(self, shape=None, complete=True, version="1.2.3"):
        run_id = "20261205T123456000000Z-" + __import__("uuid").uuid4().hex[:8]
        steps = {s: "ok" if s in probe.REQUIRED else "unsupported" for s in probe.STEPS}
        if not complete:
            steps["reply"] = "timeout"
        return probe.finish(self.root, self.cfg["provider"], run_id, version, steps, shape or probe.Shape(), "acp")


class VersionTests(Private):
    def test_doctor_rechecks_stale_saved_version_after_binary_change(self):
        from legatuslib import health
        doc = {"server": "http://127.0.0.1", "providers": {"probe-test": {}}, "sessions": []}
        cfg = {**self.cfg, "handle": "qa", "permission_policy": "read_only"}
        saved = {"provider_version": "1.2.3", "version_source": "agentInfo", "provider_fingerprint": "old-binary"}
        versions.write(self.root / "sessions" / "qa" / "status.json", saved)
        versions.write(self.root / "versions" / "probe-test.json", {"accepted": "1.2.3"})
        output = StringIO()
        with redirect_stdout(output), patch.object(health.service, "paths", return_value=(self.root, self.root / "host.json")), \
                patch.object(config, "settings_json", return_value=doc), patch.object(config, "validate", return_value={"qa": cfg}), \
                patch.object(health, "release_pin", return_value="test"), patch.object(health, "running_release", return_value="test"), \
                patch.object(health, "private_path"), patch.object(health.layout, "check", return_value={}), \
                patch.object(health, "process_commands", return_value=[]), patch.object(health, "inspect_session", return_value=saved), \
                patch.object(health, "private_json", return_value={}), patch.object(health, "marker_check"), \
                patch.object(health, "presence_check"), patch.object(health, "profile_check"), patch.object(config, "check_private"), \
                patch.object(health.service, "environment", return_value={}), \
                patch.object(versions, "fingerprint", return_value="new-binary"), patch.object(versions, "installed", return_value=("2.0.0", "version_cmd")):
            self.assertEqual(health.doctor(), 0)
        self.assertIn("installed=2.0.0 accepted=1.2.3", output.getvalue())
        self.assertIn("installed differs from accepted", output.getvalue())

    def test_doctor_warnings_and_incompatible_text(self):
        from legatuslib import health
        doc = {"providers": {"probe-test": {}}, "sessions": []}
        cfg = {**self.cfg, "handle": "qa", "permission_policy": "read_only"}
        observed = {"phase": "incompatible", "last_error": "unsupported_protocol:2", "provider_version": "1.2.3"}
        for accepted in (None, "0.1.0"):
            versions.write(self.root / "versions" / "probe-test.json", {"accepted": accepted})
            output = StringIO()
            with redirect_stdout(output), patch.object(health.service, "paths", return_value=(self.root, self.root / "host.json")), \
                    patch.object(config, "settings_json", return_value=doc), patch.object(config, "validate", return_value={"qa": cfg}), \
                    patch.object(health, "release_pin", return_value="test"), patch.object(health, "running_release", return_value="test"), \
                    patch.object(health, "private_path"), patch.object(health.layout, "check", return_value={}), \
                    patch.object(health, "process_commands", return_value=[]), patch.object(health, "inspect_session", return_value=observed), \
                    patch.object(health, "private_json", return_value={}), patch.object(health, "marker_check"), \
                    patch.object(health, "presence_check"), patch.object(health, "profile_check"), patch.object(config, "check_private"), \
                    patch.object(health.service, "environment", return_value={}):
                self.assertEqual(health.doctor(), 1)
            self.assertIn("WARN\tprobe-test\tversions", output.getvalue())
            self.assertIn("provider speaks ACP protocol 2; Legatus supports 1", output.getvalue())

    def test_sources_and_launcher(self):
        self.assertEqual(versions.installed(self.cfg, Mock(version="1.5.25")), ("1.5.25", "agentInfo"))
        self.assertEqual(versions.installed({**self.cfg, "kind": "codex"}, Mock(version="0.171.0-alpha.13.2")),
                         ("0.171.0-alpha.13.2", "userAgent"))
        with patch.object(versions.importlib.metadata, "version", return_value="0.2.3"):
            self.assertEqual(versions.installed({**self.cfg, "package": "fixture"}), ("0.2.3", "package"))
            self.assertEqual(versions.sdk_check("fixture", 0), "0.2.3")
            with self.assertRaisesRegex(versions.Incompatible, "sdk_major:0"):
                versions.sdk_check("fixture", 1)
        node = {**self.cfg, "argv": ["node", "cli.js"], "version_cmd": None}
        self.assertEqual(versions.installed(node), ("unknown", "unknown"))
        self.assertIn("installed version unknown", versions.warnings("unknown", None))

    def test_command_parsing_and_failure(self):
        for banner, expected in (("agy 1.5.25", "1.5.25"), ("codex-cli 0.171.0-alpha.13.2", "0.171.0-alpha.13.2"),
                                 ("grok 1.0.104 (build 3f2a)", "1.0.104"), ("v2.0.1+build.7", "2.0.1+build.7"),
                                 ("Welcome back!", "unknown"), ("", "unknown"), ("x" * 4096 + "2.3.4", "unknown")):
            self.assertEqual(versions.command_token([sys.executable, "-c", "print(" + repr(banner) + ")"], self.cfg), expected)
        self.assertEqual(versions.command_token([sys.executable, "-c", "print('1.2.3');raise SystemExit(1)"], self.cfg), "unknown")
        self.assertEqual(versions.command_token([sys.executable, "-c", "import time;time.sleep(2)"], self.cfg, timeout=.02), "unknown")

    def test_latch_hour_script_change_and_explicit_restart(self):
        script = self.root / "cli.js"
        script.write_text("old")
        cfg = {**self.cfg, "argv": [sys.executable, str(script)]}
        latch = versions.Refusal(self.root / "incompatible.json", cfg, self.clock)
        latch.block("unsupported_protocol:2")
        starts = 0
        for _ in range(60):
            self.now += 60
            starts += latch.ready()
        self.assertEqual(starts, 0)
        script.write_text("replacement")
        self.now += 600
        self.assertTrue(latch.ready())
        latch.block("unsupported_protocol:2")
        self.assertTrue(latch.ready(explicit=True))
        latch.block("unsupported_protocol:2")
        self.assertFalse(latch.ready())

    def test_required_codex_fields(self):
        for path, typ in (("thread.id", str), ("turn.id", str), ("data", list)):
            for value in ({}, {path.split(".")[0]: None}, {"thread": {"id": 3}}, {"turn": {"id": []}}):
                with self.assertRaisesRegex(versions.Incompatible, "codex_field:" + path):
                    required_field(value, path, typ)


class ShapeTests(Private):
    def test_grok_completed_query_path_and_provider_alias_capabilities(self):
        shape = probe.Shape()
        shape.packet("in", {"method": "session/update", "params": {"update": {
            "sessionUpdate": "tool_call_update", "rawOutput": {"action": {"type": "search", "query": probe.MARKERS["M_QUERY"]}}}}})
        path = "in/session/update.params.update.rawOutput.action.query"
        self.assertEqual(shape.data()["paths"][path]["markers"], ["M_QUERY"])
        self.assertIn("fetch", probe.capabilities({"provider": "work-profile", "kind": "codex"}))
        self.assertIn("fetch", probe.capabilities({"provider": "work-profile", "lyra_provider": "xai"}))
        self.assertNotIn("fetch", probe.capabilities({"provider": "work-profile", "lyra_provider": "google"}))

    def test_canonical_mixed_lists_numbers_and_missing(self):
        first = probe.Shape("codex")
        first.walk({"data": [1, 1.0, "secret", None, True], "query": None}, "root")
        second = probe.Shape("codex")
        second.walk({"query": None, "data": [True, None, "different", 1.0, 1]}, "root")
        self.assertEqual(versions.canonical(first.data()), versions.canonical(second.data()))
        paths = first.data()["paths"]
        self.assertEqual(paths["root.data"]["types"], ["list<bool|float|int|null|str>"])
        self.assertEqual(paths["root.query"]["types"], ["null"])
        self.assertNotIn("root.url", paths)

    def test_unknown_names_wildcards_and_moved_markers(self):
        first = probe.Shape()
        sentinel = "SECRET_sentinel_948"
        first.packet("in", {"method": sentinel, "params": {sentinel: sentinel, "headers": {sentinel: sentinel},
                                                            "query": probe.MARKERS["M_QUERY"]}})
        self.assertNotIn(sentinel, versions.canonical(first.data()).decode())
        self.assertIn("in/?.params.headers.*", first.data()["paths"])
        second = probe.Shape()
        second.packet("in", {"method": sentinel, "params": {sentinel: sentinel, "headers": {sentinel: sentinel},
                                                             "url": probe.MARKERS["M_QUERY"]}})
        steps = {s: "ok" for s in probe.STEPS}
        diff = probe.changes({"shape": first.data(), "steps": steps}, {"shape": second.data(), "steps": steps}, "acp")
        self.assertTrue(diff)
        self.assertTrue(all(d["class"] == "breaking" for d in diff))

    def test_bootstrap_accept_incomplete_mismatch_digest_and_crash(self):
        provider = self.cfg["provider"]
        run, _, code = self.run_record()
        self.assertEqual(code, 2)
        probe.accept(self.root, provider, run["run_id"], "1.2.3")
        pointer = versions.accepted(self.root, provider)
        self.assertEqual(probe.baseline(self.root, provider), run)
        repeat, _, code = self.run_record()
        self.assertEqual(code, 0)
        incomplete, _, code = self.run_record(complete=False)
        self.assertEqual(code, 3)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            probe.accept(self.root, provider, incomplete["run_id"], "1.2.3")
        with self.assertRaisesRegex(ValueError, "differs"):
            probe.accept(self.root, provider, repeat["run_id"], "4.5.6")
        self.assertEqual(versions.accepted(self.root, provider), pointer)
        changed = probe.Shape()
        changed.walk({"query": 1}, "root")
        newer, _, _ = self.run_record(changed)
        real_write = versions.write
        def interrupted(path, value):
            if path.parent.name == "versions":
                raise KeyboardInterrupt
            real_write(path, value)
        with patch.object(versions, "write", side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
            probe.accept(self.root, provider, newer["run_id"], "1.2.3")
        self.assertEqual(versions.accepted(self.root, provider), pointer)
        self.assertEqual(probe.baseline(self.root, provider), run)
        run["version"] = "forged"
        versions.write(probe.run_path(self.root, provider, run["run_id"]), run)
        with self.assertRaisesRegex(ValueError, "digest"):
            probe.accept(self.root, provider, run["run_id"], "forged")

    def test_canary_pins_exact_run_and_retention(self):
        first, _, _ = self.run_record()
        second, _, _ = self.run_record()
        provider = self.cfg["provider"]
        versions.write(canary.path(self.root, provider), {"open": True, "run_id": first["run_id"],
                       "digest": first["digest"], "phase": "running"})
        with self.assertRaisesRegex(ValueError, "pinned"):
            probe.accept(self.root, provider, second["run_id"], "1.2.3")
        with self.assertRaisesRegex(ValueError, "pass and roll"):
            probe.accept(self.root, provider, first["run_id"], "1.2.3")
        record = store.read_json(canary.path(self.root, provider))
        record["phase"] = "rolled"
        versions.write(canary.path(self.root, provider), record)
        probe.accept(self.root, provider, first["run_id"], "1.2.3", "reviewed additive fields")
        self.assertFalse(store.read_json(canary.path(self.root, provider))["open"])


class ProbeProcessTests(Private):
    def test_complete_codex_probe_supports_item_and_action_queries(self):
        for query_shape in ("item", "action", "answer_only", "unknown_action"):
            with self.subTest(query_shape=query_shape):
                cfg = {**self.cfg, "provider": "probe-test-" + query_shape, "kind": "codex", "version_cmd": None,
                       "argv": [sys.executable, "-B", str(SCRIPTS / "fake_codex_app_server.py")],
                       "env": {"LEGATUS_TEST_CODEX": json.dumps({"probe": True, "probe_query_shape": query_shape})}}
                output = StringIO()
                with redirect_stdout(output), redirect_stderr(StringIO()):
                    code = asyncio.run(probe.exercise(self.root, cfg, timeout=3))
                printed = json.loads(output.getvalue())
                if query_shape in ("answer_only", "unknown_action"):
                    self.assertEqual(code, 3)
                    self.assertEqual(printed["steps"]["search"], "failed")
                    continue
                self.assertEqual(code, 2, printed)
                self.assertTrue(printed["complete"])
                self.assertEqual(printed["steps"]["permission_settings_isolated"], "unsupported", printed)
                self.assertEqual(printed["steps"]["usage"], "unsupported", printed)
                self.assertTrue(
                    all(
                        outcome == "ok"
                        for name, outcome in printed["steps"].items()
                        if name not in ("permission_settings_isolated", "usage")
                    ),
                    printed,
                )
                run = store.read_json(probe.run_path(self.root, cfg["provider"], printed["run_id"]))
                suffix = ".query" if query_shape == "item" else ".action.query"
                self.assertEqual(run["shape"]["paths"]["in/item/completed.params.item" + suffix]["markers"], ["M_QUERY"])
                self.assertEqual(probe.command(self.root, cfg, accept_id=printed["run_id"]), 0)
                repeat_output = StringIO()
                with redirect_stdout(repeat_output), redirect_stderr(StringIO()):
                    repeat_code = asyncio.run(probe.exercise(self.root, cfg, timeout=3))
                repeat = json.loads(repeat_output.getvalue())
                self.assertEqual(repeat_code, 0, repeat)
                self.assertTrue(repeat["complete"])
                self.assertEqual(repeat["steps"]["search"], "ok")
                self.assertEqual(repeat["diff"], [])

    def test_cancelled_repeat_retains_baseline_and_cleans_crash_leftovers(self):
        provider = self.cfg["provider"]
        first, _, _ = self.run_record()
        probe.accept(self.root, provider, first["run_id"], "1.2.3")
        pointer = versions.accepted(self.root, provider)
        stale = self.root / "probes" / "tmp" / "abandoned"
        stale.mkdir(parents=True)
        (stale / "Sentinel_private_key").write_text("Sentinel_private_key")
        async def cancel():
            task = asyncio.create_task(probe.exercise(self.root, {**self.cfg, "env": {"PROBE_FAULT": "timeout",
                         "PROBE_SENTINEL": "Sentinel_private_key"}}, timeout=120))
            await asyncio.sleep(.15)
            task.cancel()
            return await task
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(asyncio.run(cancel()), 3)
        self.assertEqual(versions.accepted(self.root, provider), pointer)
        self.assertEqual(probe.baseline(self.root, provider), first)
        self.assertFalse(stale.exists())
        self.assertNotIn("Sentinel_private_key", stdout.getvalue() + stderr.getvalue())
        self.assertEqual(list((self.root / "probes" / "tmp").iterdir()), [])

    def test_real_cli_probe_accept_status_doctor_and_redirects(self):
        private = PRIVATE_DIRECTORY(self.root / "private")
        settings = private / "host.json"
        doc = {"server": "http://127.0.0.1", "providers": {"probe-test": {
            "command": self.cfg["argv"], "version_cmd": self.cfg["version_cmd"], "profile_arg": None}},
            "workspaces": [str(self.root)], "sessions": [{"handle": "qa", "provider": "probe-test", "workspace": str(self.root)}]}
        store.atomic_write_bytes(settings, json.dumps(doc).encode(), private_acl=True)
        env = {**os.environ, "LYRA_LEGATUS_STATE_DIR": str(private / "state"), "LYRA_LEGATUS_CONFIG": str(settings),
               "PROBE_SENTINEL": "CLI_Secret_Sentinel_947"}
        def cli(*args):
            return subprocess.run([sys.executable, "-B", str(SCRIPTS / "legatus.py"), *args],
                                  env=env, capture_output=True, timeout=45)
        first = cli("probe", "probe-test")
        self.assertEqual(first.returncode, 2, first.stderr)
        run_id = json.loads(first.stdout)["run_id"]
        accepted = cli("probe", "probe-test", "--accept", run_id)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        status = cli("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn(b"VERSION", status.stdout)
        redirected = cli("probe", "probe-test", "--show-unknown")
        self.assertEqual((redirected.returncode, redirected.stdout, redirected.stderr), (4, b"", b""))
        for file in private.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"CLI_Secret_Sentinel_947", file.read_bytes())

    def test_required_timeout_is_incomplete(self):
        cfg = {**self.cfg, "env": {"PROBE_FAULT": "timeout"}}
        stdout = StringIO()
        with redirect_stdout(stdout):
            result = asyncio.run(probe.exercise(self.root, cfg, timeout=.05))
        self.assertEqual(result, 3)
        self.assertIn("timeout", json.loads(stdout.getvalue())["steps"].values())

    def test_success_and_interrupted_outputs_are_redacted(self):
        for fault in (None, "interrupt"):
            cfg = {**self.cfg, "env": {"PROBE_SENTINEL": "Sentinel_SeCrEt_X948", **({"PROBE_FAULT": fault} if fault else {})}}
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = asyncio.run(probe.exercise(self.root, cfg, timeout=3))
            self.assertEqual(code, 3 if fault else 2, stdout.getvalue())
            text = stdout.getvalue() + stderr.getvalue()
            for file in (self.root / "probes").rglob("*"):
                if file.is_file():
                    text += file.read_text()
            if not fault:
                run = json.loads(stdout.getvalue())
                probe.accept(self.root, cfg["provider"], run["run_id"], "1.2.3")
            for file in self.root.rglob("*.json"):
                text += file.read_text()
            self.assertNotIn("Sentinel_SeCrEt_X948", text)
            self.assertEqual(list((self.root / "probes" / "tmp").iterdir()), [])

    def test_redirected_unknown_output_is_silent(self):
        for stdout_tty, stderr_tty in ((False, True), (True, False), (False, False)):
            stdout, stderr = StringIO(), StringIO()
            stdout.isatty = lambda: stdout_tty
            stderr.isatty = lambda: stderr_tty
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(probe.command(self.root, self.cfg, show_unknown=True), 4)
            self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")

    def test_acp_protocol_refusal_and_version(self):
        async def exercise():
            agent = AcpSession(self.root, lambda e: None, env={**os.environ, "PROBE_FAULT": "protocol"})
            with self.assertRaisesRegex(versions.Incompatible, "unsupported_protocol:2"):
                await agent.open(self.cfg["argv"], log_path=None, profile_arg=None)
            self.assertIsNone(agent.connection)
            agent = AcpSession(self.root, lambda e: None)
            try:
                await agent.open(self.cfg["argv"], log_path=None, profile_arg=None)
                self.assertEqual(agent.version, "1.2.3")
            finally:
                await agent.close()
        asyncio.run(exercise())

    def test_native_codex_missing_fields_and_optional_user_agent(self):
        argv = [sys.executable, "-B", str(SCRIPTS / "fake_codex_app_server.py")]
        async def exercise():
            for script, error, resume in (({"missing_thread": "thread/start"}, "thread.id", None),
                                           ({"missing_thread": "thread/resume"}, "thread.id", "old"),
                                           ({"missing_turn": True}, "turn.id", None),
                                           ({"catalog": "malformed"}, "data", None)):
                agent = CodexSession(self.root, lambda e: None, env={**os.environ, "LEGATUS_TEST_CODEX": json.dumps(script)})
                try:
                    if error == "thread.id":
                        with self.assertRaisesRegex(versions.Incompatible, "codex_field:" + error):
                            await agent.open(argv, log_path=None, resume_id=resume)
                    else:
                        await agent.open(argv, log_path=None)
                        await agent._catalog_task
                        if error == "data":
                            self.assertEqual(agent.incompatible, "codex_field:data")
                        with self.assertRaisesRegex(versions.Incompatible, "codex_field:" + error):
                            await agent.prompt("synthetic")
                finally:
                    await agent.close()
            agent = CodexSession(self.root, lambda e: None, env={**os.environ, "LEGATUS_TEST_CODEX": '{"missing_user_agent":true}'})
            try:
                await agent.open(argv, log_path=None)
                self.assertIsNone(agent.version)
                await agent.prompt("synthetic")
            finally:
                await agent.close()
        asyncio.run(exercise())


class WatchTests(Private):
    def setUp(self):
        super().setUp()
        self.doc = {"providers": {"probe-test": {"latest_cmd": ["latest"]}}, "watch_handle": "qa", "watch_to": "owner"}
        self.configs = {"qa": self.cfg}
        self.latest = "2.0.0"
        self.sent = []
        self.watch_logs = []
        self.lookup = lambda *args: self.latest
        versions.write(self.root / "versions" / "probe-test.json", {"accepted": "1.2.3"})

    def run_watch(self, send=None):
        logs = StringIO()
        try:
            with redirect_stdout(logs), redirect_stderr(logs):
                return watch.run(self.root, self.doc, self.configs, send=send or (lambda o: self.sent.append(o)), clock=self.clock, lookup=self.lookup)
        finally:
            self.watch_logs.extend(logs.getvalue().splitlines())

    def test_changes_reopen_prune_and_dual_conditions(self):
        for version in ("2.0.0", "3.0.0", "2.0.0", "2.0.0"):
            self.latest = version
            self.run_watch()
        self.assertEqual([o["version"] for o in self.sent], ["2.0.0", "3.0.0", "2.0.0"])
        self.latest = "1.2.3"
        self.run_watch()
        self.now += 31 * 86400
        self.run_watch()
        self.assertEqual(store.read_json(self.root / "watch-state.json")["occurrences"], [])
        self.latest = "2.0.0"
        self.run_watch()
        self.assertEqual(len({o["client_msg_id"] for o in self.sent}), 4)
        versions.write(self.root / "versions" / "probe-test.json", {"accepted": "0.1.0"})
        self.latest = "1.2.3"
        self.run_watch()
        self.assertEqual(self.sent[-1]["condition"], "probe-test:unaccepted_install")

    def test_offline_backlog_failed_lookup_and_overlap(self):
        def offline(o):
            raise OSError("offline")
        self.assertEqual(self.run_watch(offline), 1)
        self.latest = "3.0.0"
        self.assertEqual(self.run_watch(offline), 1)
        before = (self.root / "watch-state.json").read_bytes()
        self.latest = "unknown"
        self.assertEqual(self.run_watch(), 1)
        self.assertEqual((self.root / "watch-state.json").read_bytes(), before)
        self.assertEqual(self.sent, [])
        self.latest = "3.0.0"
        def overlap(o):
            self.assertEqual(self.run_watch(), 0)
            self.sent.append(o)
        self.run_watch(overlap)
        self.assertEqual([o["version"] for o in self.sent], ["2.0.0", "3.0.0"])
        self.assertCountEqual(self.watch_logs, ["watch: notification pending"] * 2 + ["watch: version lookup failed"] +
                              ["watch: another run holds the lock"] * 2)


class WatchServerTests(Private, fixture.ServerCase):
    def test_crash_after_real_server_accept_reuses_id(self):
        owner = self.owner()
        agent = self.agent(owner, "watch-s23")
        client = Client(self.base, agent.token)
        doc = {"providers": {"probe-test": {"latest_cmd": ["latest"]}}, "watch_handle": "qa", "watch_to": "owner"}
        versions.write(self.root / "versions" / "probe-test.json", {"accepted": "1.2.3"})
        responses = []
        def send(o):
            response = client.send(o["recipient"], o["body"], client_msg_id=o["client_msg_id"])
            responses.append(response)
            if len(responses) == 1:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            watch.run(self.root, doc, {"qa": self.cfg}, send=send, lookup=lambda *a: "2.0.0")
        watch.run(self.root, doc, {"qa": self.cfg}, send=send, lookup=lambda *a: "2.0.0")
        self.assertEqual(responses[0]["message"]["id"], responses[1]["message"]["id"])
        self.assertTrue(responses[1]["duplicate"])


class RuntimeRefusalTests(Private, fixture.ServerCase):
    def test_session_stays_incompatible_and_one_restart_is_authorized(self):
        agent = self.agent(self.owner(), "runtime-s23")
        state = self.root / "state"
        doc = {"server": self.base, "providers": {"probe-test": {"command": self.cfg["argv"],
                "version_cmd": self.cfg["version_cmd"], "profile_arg": None, "env": {"PROBE_FAULT": "protocol"}}},
               "workspaces": [str(self.root)], "sessions": [{"handle": agent.handle, "provider": "probe-test", "workspace": str(self.root)}]}
        env = {"LYRA_LINK_STATE_DIR": str(state / "sessions"), "LYRA_LEGATUS_STATE_DIR": str(state)}
        with patch.dict(os.environ, env):
            directory = state / "sessions" / agent.handle
            directory.mkdir(parents=True)
            store.atomic_write_bytes(directory / "credentials.json", json.dumps({"server": self.base, "token": agent.token,
                                      "principal_id": agent.pid}).encode(), private_acl=True)
            row = config.validate(doc)[agent.handle]
            async def exercise():
                stop = asyncio.Event()
                worker = Session(row, stop)
                versions.write(canary.path(state, row["provider"]), {"open": True, "phase": "starting", "session": agent.handle,
                               "provider": row["provider"], "started_at": time.time(), "turns": 0})
                with patch("legatuslib.identity.prepare_cli"), patch("legatuslib.attachments.prepare_workspace"):
                    self.assertFalse(await worker.run(once=True))
                self.assertEqual(worker.status["phase"], "incompatible")
                self.assertEqual(worker.status["last_error"], "unsupported_protocol:2")
                self.assertEqual(store.read_json(canary.path(state, row["provider"]))["phase"], "rollback")
                self.assertEqual(store.read_json(canary.path(state, row["provider"]))["reason"], "failed turn or adapter exception")
                stop.set()
                worker.save(phase="incompatible")
                self.assertEqual(worker.status["phase"], "incompatible")
                fresh = Session(row, asyncio.Event())
                with patch.object(fresh.adapter, "open", wraps=fresh.adapter.open) as starts, \
                        patch("legatuslib.attachments.prepare_workspace"), patch("legatuslib.identity.prepare_cli"), \
                        patch.object(config, "read_host", return_value=doc):
                    self.assertFalse(await fresh.run(once=True))
                    starts.assert_not_awaited()
                    fresh.request_restart()
                    with patch.object(fresh.client, "claim") as claims:
                        self.assertFalse(await fresh.step(True))
                        claims.assert_not_called()
                    self.assertFalse(await fresh.run(once=True))
                    self.assertEqual(starts.await_count, 1)
                    self.assertEqual(fresh.status["phase"], "incompatible")
                    self.assertFalse(await fresh.run(once=True))
                    self.assertEqual(starts.await_count, 1)
            asyncio.run(exercise())


class CanaryTests(Private):
    def test_startup_failure_restores_previous_command_and_closes_without_accepting(self):
        provider = self.cfg["provider"]
        previous = [sys.executable, str(FAKE)]
        candidate = [sys.executable, "-B", str(FAKE)]
        doc = {"server": "http://127.0.0.1", "providers": {provider: {"command": previous,
               "version_cmd": self.cfg["version_cmd"], "profile_arg": None, "canary_session": "qa"}},
               "workspaces": [str(self.root)], "sessions": [{"handle": "qa", "provider": provider, "workspace": str(self.root)}]}
        for failure in ("incompatible", "adapter_exception"):
            with self.subTest(failure=failure):
                canary.path(self.root, provider).unlink(missing_ok=True)
                holder = [json.loads(json.dumps(doc))]
                run, _, _ = self.run_record()
                pointer = versions.accepted(self.root, provider)
                canary.start(self.root, holder[0], provider, run["run_id"], candidate, clock=self.clock)
                worker = Mock(directory=self.root / "sessions" / "qa", argv=previous,
                              restart_requested=threading.Event(), status={"phase": "idle"})
                def request(token):
                    worker.token = token
                    worker.restart_requested.set()
                worker.request_restart.side_effect = request
                with patch.object(config, "read_host", side_effect=lambda: holder[0]), \
                        patch("legatuslib.manage.save", side_effect=lambda value: holder.__setitem__(0, value)), redirect_stdout(StringIO()):
                    canary.tick(self.root, {"qa": worker}, clock=self.clock)
                    self.assertTrue(worker.restart_requested.is_set())
                    worker.argv = candidate
                    worker.status = {"phase": "incompatible" if failure == "incompatible" else "offline", "restart_token": worker.token}
                    worker.restart_requested.clear()
                    if failure == "adapter_exception":
                        canary.outcome(self.root, provider, "qa", failed=True, clock=self.clock)
                    canary.tick(self.root, {"qa": worker}, clock=self.clock)
                    self.assertTrue(worker.restart_requested.is_set())
                    self.assertNotIn("command", holder[0]["sessions"][0])
                    worker.argv = previous
                    worker.status = {"phase": "idle", "restart_token": worker.token}
                    worker.restart_requested.clear()
                    canary.tick(self.root, {"qa": worker}, clock=self.clock)
                closed = store.read_json(canary.path(self.root, provider))
                self.assertFalse(closed["open"])
                self.assertEqual(closed["phase"], "rolled_back")
                self.assertEqual(versions.accepted(self.root, provider), pointer)

    def test_repeated_delivery_does_not_count_twice_and_late_third_turn_cannot_pass(self):
        provider = self.cfg["provider"]
        record = {"open": True, "phase": "running", "session": "qa", "provider": provider,
                  "started_at": self.now, "turns": 0}
        versions.write(canary.path(self.root, provider), record)
        for turn in (1, 1, 2):
            canary.outcome(self.root, provider, "qa", turn_id=turn, clock=self.clock)
        self.assertEqual(store.read_json(canary.path(self.root, provider))["turns"], 2)
        self.now += 86401
        canary.outcome(self.root, provider, "qa", turn_id=3, clock=self.clock)
        result = store.read_json(canary.path(self.root, provider))
        self.assertEqual(result["phase"], "rollback")
        self.assertEqual(result["turns"], 2)

    def test_drain_roll_accept_and_both_rollbacks_close(self):
        provider = self.cfg["provider"]
        previous = [sys.executable, str(FAKE)]
        candidate = [sys.executable, "-B", str(FAKE)]
        doc = {"server": "http://127.0.0.1", "providers": {provider: {"command": previous,
                "version_cmd": self.cfg["version_cmd"], "profile_arg": None, "canary_session": "qa"}},
               "workspaces": [str(self.root)], "sessions": [{"handle": "qa", "provider": provider, "workspace": str(self.root)},
                                                            {"handle": "qb", "provider": provider, "workspace": str(self.root)}]}
        class Worker:
            def __init__(worker, handle):
                worker.directory = self.root / "sessions" / handle
                worker.argv = list(previous)
                worker.restart_requested = threading.Event()
                worker.status = {"phase": "idle"}
                worker.restarts = 0
            def request_restart(worker, token=None):
                worker.token = token
                worker.restarts += 1
                worker.restart_requested.set()
        workers = {h: Worker(h) for h in ("qa", "qb")}
        holder = [doc]
        def saved(value):
            holder[0] = value
        def drain():
            for row in holder[0]["sessions"]:
                worker = workers[row["handle"]]
                if worker.restart_requested.is_set():
                    worker.argv = row.get("command", holder[0]["providers"][provider]["command"])
                    worker.status["restart_token"] = worker.token
                    worker.restart_requested.clear()
        logs = StringIO()
        with patch.object(config, "read_host", side_effect=lambda: holder[0]), patch("legatuslib.manage.save", side_effect=saved), \
                redirect_stdout(logs), redirect_stderr(logs):
            for outcome in ("pass", "failed", "timeout"):
                for worker in workers.values():
                    worker.argv = list(previous)
                    worker.restart_requested.clear()
                holder[0]["sessions"] = [{k: v for k, v in row.items() if k != "command"} for row in doc["sessions"]]
                run, _, _ = self.run_record()
                record = canary.start(self.root, holder[0], provider, run["run_id"], candidate, clock=self.clock)
                canary.tick(self.root, workers, clock=self.clock)
                self.assertTrue(workers["qa"].restart_requested.is_set())
                self.assertFalse(workers["qb"].restart_requested.is_set())
                drain()
                canary.tick(self.root, workers, clock=self.clock)
                self.assertEqual(store.read_json(canary.path(self.root, provider))["phase"], "running")
                if outcome == "pass":
                    for _ in range(3):
                        canary.outcome(self.root, provider, "qa", clock=self.clock)
                    canary.roll(self.root, provider)
                    canary.tick(self.root, workers, clock=self.clock)
                    self.assertTrue(workers["qb"].restart_requested.is_set())
                    drain()
                    canary.tick(self.root, workers, clock=self.clock)
                    self.assertEqual(store.read_json(canary.path(self.root, provider))["phase"], "rolled")
                    probe.accept(self.root, provider, run["run_id"], "1.2.3", "gate reviewed")
                    self.assertEqual(versions.accepted(self.root, provider)["run_id"], run["run_id"])
                else:
                    pointer = versions.accepted(self.root, provider)
                    if outcome == "failed":
                        canary.outcome(self.root, provider, "qa", failed=True, clock=self.clock)
                    else:
                        self.now += 86400
                    canary.tick(self.root, workers, clock=self.clock)
                    self.assertTrue(workers["qa"].restart_requested.is_set())
                    drain()
                    canary.tick(self.root, workers, clock=self.clock)
                    closed = store.read_json(canary.path(self.root, provider))
                    self.assertFalse(closed["open"])
                    self.assertEqual(closed["phase"], "rolled_back")
                    self.assertEqual(workers["qa"].argv, previous)
                    self.assertEqual(versions.accepted(self.root, provider), pointer)
        self.assertEqual(logs.getvalue().splitlines(), ["canary rolled back; report the outcome in the task chat"] * 2)

    def test_simulated_pass_failure_timeout(self):
        provider = self.cfg["provider"]
        for outcome in ("pass", "failed", "timeout"):
            record = {"open": True, "phase": "running", "session": "qa", "provider": provider,
                      "started_at": self.now, "turns": 0, "run_id": "pinned", "digest": "sha"}
            versions.write(canary.path(self.root, provider), record)
            if outcome == "pass":
                for _ in range(3):
                    canary.outcome(self.root, provider, "qa", clock=self.clock)
                result = store.read_json(canary.path(self.root, provider))
                self.assertEqual(result["phase"], "passed")
            elif outcome == "failed":
                canary.outcome(self.root, provider, "qa", failed=True, clock=self.clock)
                result = store.read_json(canary.path(self.root, provider))
                self.assertEqual(result["phase"], "rollback")
            else:
                self.now += 86400
                canary.decide(record, self.now)
                self.assertEqual(record["phase"], "rollback")


class ClaudeProbeTests(Private):
    def _setup_claude(self, script_env=None):
        if os.name == "nt":
            wrapper = self.root / "claude-wrap.cmd"
            body = f'@echo off\r\n"{sys.executable}" -B -u "{SCRIPTS / "fake_claude_cli.py"}" %*\r\n'
            wrapper.write_bytes(body.encode("utf-8"))
        else:
            wrapper = self.root / "claude-wrap.sh"
            wrapper.write_text(
                f"#!/bin/sh\nexec {json.dumps(sys.executable)} -B -u {json.dumps(str(SCRIPTS / 'fake_claude_cli.py'))} \"$@\"\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o700)
        profile = PRIVATE_DIRECTORY(self.root / "claude-profile")
        store.atomic_write_bytes(
            profile / ".claude.json",
            json.dumps({
                "oauthAccount": {
                    "accountUuid": "acc-probe-1",
                    "organizationUuid": "org-probe-1",
                    "emailAddress": "private-probe@example.test",
                }
            }).encode("utf-8"),
            private_acl=True,
        )
        work = self.root / "claude-work"
        work.mkdir(exist_ok=True)
        cfg = {
            "provider": "claude-test",
            "kind": "claude",
            "lyra_provider": "anthropic",
            "argv": [str(wrapper)],
            "workspace": work,
            "profile_dir": profile,
            "profile_arg": None,
            "profile_env": "CLAUDE_CONFIG_DIR",
            "version_cmd": None,
            "env": {"LEGATUS_TEST_CLAUDE": json.dumps(script_env or {})},
        }
        return cfg, profile, work, wrapper

    def _isolated_managed_check(self):
        from legatuslib import claude as claude_mod
        real_check = claude_mod.check_managed_settings
        def wrapper(profile_dir=None, *, user_home=None, _override_root=None, _platform=None):
            if _override_root is not None:
                return real_check(profile_dir, user_home=user_home, _override_root=_override_root, _platform=_platform)
            return real_check(profile_dir, user_home=user_home, _platform="isolated-test")
        return patch.object(claude_mod, "check_managed_settings", side_effect=wrapper)

    def test_claude_version_cmd_and_protocol(self):
        from legatuslib.claude import ClaudeSession
        cfg, _, _, wrapper = self._setup_claude()
        self.assertEqual(versions.version_command(cfg), [str(wrapper), "--version"])
        self.assertEqual(config.runtime(cfg), "claude-stream-json")
        self.assertEqual(versions.installed(cfg, Mock(version=None)), ("2.1.284", "version_cmd"))
        self.assertEqual(ClaudeSession.runtime, "claude-stream-json")

    def test_claude_shape_canonical_paths_and_control_breaking_diff(self):
        shape_a = probe.Shape("claude")
        shape_b = probe.Shape("claude")
        packets = [
            ("out", {"type": "control_request", "request_id": "req_1", "request": {"subtype": "initialize"}}),
            ("in", {"type": "control_response", "response": {"subtype": "success", "request_id": "req_1",
                                                              "response": {"hooks_applied": True, "hook_on_failure_supported": True}}}),
            ("in", {"type": "control_request", "request_id": "c1", "request": {
                "subtype": "hook_callback", "callback_id": "legatus_policy",
                "input": {"tool_name": "Read", "tool_input": {"file_path": "a.txt"}},
            }}),
            ("out", {"type": "control_response", "response": {"subtype": "error", "request_id": "c1", "error": "SECRET_ERR"}}),
            ("in", {"type": "system", "subtype": "init", "session_id": "s1"}),
            ("in", {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"post_tokens": 1200}}),
            ("in", {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": "hi"}], "usage": {"input_tokens": 5}}}),
            ("in", {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": False}]}}),
            ("in", {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "h"}}}),
            ("in", {"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.2}}),
            ("in", {"type": "result", "subtype": "success", "is_error": False, "session_id": "s1",
                    "errors": ["SECRET_ERR_LIST"], "modelUsage": {"claude-opus-4-6": {"contextWindow": 200000}}}),
        ]
        for direction, pkt in packets:
            shape_a.packet(direction, pkt)
            shape_b.packet(direction, pkt)
        data_a = shape_a.data()
        for expected_path in (
            "out/control_request/initialize",
            "in/control_response/initialize",
            "in/control_request/hook_callback",
            "out/control_response/hook_callback",
            "in/system/init",
            "in/system/compact_boundary",
            "in/assistant",
            "in/user",
            "in/stream_event",
            "in/rate_limit_event",
            "in/result",
            "in/result.modelUsage.*.contextWindow",
        ):
            self.assertIn(expected_path, data_a["paths"])
        self.assertNotIn("SECRET_ERR", json.dumps(data_a))
        self.assertNotIn("SECRET_ERR_LIST", json.dumps(data_a))
        self.assertIn({"code": -1, "class": "control_error"}, data_a["errors"])

        # Any shape change on control_request/ or control_response/ (even additive/unknown key) is breaking.
        shape_b.packet("in", {"type": "control_request", "request_id": "c2", "request": {
            "subtype": "hook_callback", "callback_id": "legatus_policy", "extraUnseenKey": 1,
            "input": {"tool_name": "Read", "tool_input": {"file_path": "a.txt"}},
        }})
        steps = {s: "ok" for s in probe.STEPS}
        diff = probe.changes({"shape": data_a, "steps": steps}, {"shape": shape_b.data(), "steps": steps}, "claude")
        self.assertTrue(diff)
        self.assertTrue(any(d["class"] == "breaking" and "control_request/" in d["path"] for d in diff), diff)

    def test_claude_field_refusals(self):
        from legatuslib.claude import ClaudeSession
        cases = [
            ({"omit_init_models": True}, "claude_field:initialize.models"),
            ({"omit_init_commands": True}, "claude_field:initialize.commands"),
            ({"omit_system_init_session_id": True}, "claude_field:system:init.session_id"),
            ({"retype_result_subtype": True}, "claude_field:result.subtype"),
            ({"retype_result_is_error": True}, "claude_field:result.is_error"),
            ({"missing_result_session_id": True}, "claude_field:result.session_id"),
        ]
        for script_env, expected_kind in cases:
            with self.subTest(expected_kind=expected_kind):
                cfg, profile, work, _ = self._setup_claude(script_env=script_env)
                if expected_kind.startswith("claude_field:result.") or expected_kind.startswith("claude_field:system:"):
                    mut_map = {
                        "omit_system_init_session_id": {"omit_system_init_session_id": True},
                        "retype_result_subtype": {"probe_mutate": "retype_result_subtype"},
                        "retype_result_is_error": {"probe_mutate": "retype_result_is_error"},
                        "missing_result_session_id": {"probe_mutate": "missing_result_session_id"},
                    }
                    key = next(iter(script_env))
                    cfg["env"] = {"LEGATUS_TEST_CLAUDE": json.dumps(mut_map[key])}
                env = config.provider_environment(cfg)
                adapter = ClaudeSession(work, lambda _e: None, env=env)
                async def run_case():
                    with self._isolated_managed_check():
                        try:
                            await adapter.open(cfg["argv"], log_path=None, profile_dir=profile, resume_id=None)
                            await adapter.prompt("hi")
                        finally:
                            await adapter.close()
                with self.assertRaises(versions.Incompatible) as ctx:
                    asyncio.run(run_case())
                self.assertEqual(ctx.exception.kind, expected_kind)

    def test_complete_claude_probe_accept_repeat_and_mutations(self):
        cfg, _, _, _ = self._setup_claude()
        cfg["env"]["PROBE_SENTINEL"] = "CLAUDE_PROBE_SECRET_771"
        out1, err1 = StringIO(), StringIO()
        with self._isolated_managed_check(), \
                redirect_stdout(out1), redirect_stderr(err1):
            code = asyncio.run(probe.exercise(self.root, cfg, timeout=5))
        self.assertNotIn("CLAUDE_PROBE_SECRET_771", out1.getvalue() + err1.getvalue())
        printed = json.loads(out1.getvalue())
        self.assertEqual(code, 2, printed)
        self.assertTrue(printed["complete"], printed)
        self.assertEqual(printed["version"], "2.1.284")
        self.assertEqual(printed["steps"]["permission_settings_isolated"], "ok", printed["steps"])
        self.assertEqual(printed["steps"]["usage"], "ok", printed["steps"])
        self.assertEqual(printed["usage_metrics"], ["5-hour window", "Weekly window"])
        self.assertTrue(all(v == "ok" for v in printed["steps"].values()), printed["steps"])
        run_file = probe.run_path(self.root, cfg["provider"], printed["run_id"])
        run_data = store.read_json(run_file)
        self.assertEqual(run_data["steps"]["permission_settings_isolated"], "ok")
        self.assertEqual(run_data["steps"]["usage"], "ok")
        self.assertEqual(run_data["usage_metrics"], ["5-hour window", "Weekly window"])
        for req_path in ("out/control_request/initialize", "in/control_response/initialize",
                         "out/control_request/get_usage",
                         "in/control_request/hook_callback", "out/control_response/hook_callback",
                         "in/control_request/can_use_tool", "out/control_response/can_use_tool",
                         "in/system/init", "in/system/compact_boundary", "in/assistant", "in/user",
                         "in/stream_event", "in/result", "in/result.modelUsage.*.contextWindow"):
            self.assertIn(req_path, run_data["shape"]["paths"])
        self.assertNotIn("in/control_response/get_usage", run_data["shape"]["paths"])
        raw_run = run_file.read_text(encoding="utf-8")
        for forbidden in (
            "CLAUDE_PROBE_SECRET_771", "rate_limits_available", "five_hour", "seven_day",
            "model_scoped", "utilization_precise", "resets_at", "behaviors", "extra_usage",
        ):
            self.assertNotIn(forbidden, raw_run)
        self.assertEqual(list((self.root / "probes" / "tmp").iterdir()), [])
        self.assertEqual(probe.command(self.root, cfg, accept_id=printed["run_id"]), 0)

        out2 = StringIO()
        ecfg = {**cfg, "env": {
            "LEGATUS_TEST_CLAUDE": json.dumps({"get_usage_extra_fields": {"newExperimentalField": {"x": 1}}}),
            "PROBE_SENTINEL": "CLAUDE_PROBE_SECRET_771",
        }}
        with self._isolated_managed_check(), redirect_stdout(out2), redirect_stderr(StringIO()):
            code2 = asyncio.run(probe.exercise(self.root, ecfg, timeout=5))
        rep2 = json.loads(out2.getvalue())
        self.assertEqual(code2, 0, rep2)
        self.assertEqual(rep2["diff"], [])

        for mut in ("rename_tool_name", "rename_tool_input", "rename_callback_id", "rename_post_tokens", "add_control_field"):
            with self.subTest(mutation=mut):
                mcfg = {**cfg, "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"probe_mutate": mut})}}
                mout = StringIO()
                with self._isolated_managed_check(), redirect_stdout(mout), redirect_stderr(StringIO()):
                    mcode = asyncio.run(probe.exercise(self.root, mcfg, timeout=5))
                mprinted = json.loads(mout.getvalue())
                self.assertEqual(mcode, 1, mprinted)
                self.assertTrue(any(d["class"] == "breaking" for d in mprinted["diff"]), mprinted["diff"])

    def test_claude_probe_refuses_managed_settings_and_team_plan(self):
        cfg, profile, _, _ = self._setup_claude()
        (profile / "remote-settings.json").write_text('{"hooks": {}}', encoding="utf-8")
        with self._isolated_managed_check(), self.assertRaises(versions.Incompatible) as ctx:
            asyncio.run(probe.exercise(self.root, cfg, timeout=5))
        self.assertEqual(ctx.exception.kind, "claude_managed_settings")
        (profile / "remote-settings.json").unlink()

        for plan in ("team", "enterprise"):
            with self.subTest(plan=plan):
                tcfg = {**cfg, "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"auth_subscription_type": plan})}}
                with self._isolated_managed_check(), \
                        self.assertRaises(versions.Incompatible) as ctx2:
                    asyncio.run(probe.exercise(self.root, tcfg, timeout=5))
                self.assertEqual(ctx2.exception.kind, "claude_managed_eligible")

    def test_claude_probe_usage_uncorrelated_precedence_and_no_v1_watch(self):
        # 1. John's negative test: mismatched control_response request_id + get_usage sentinels never enter shape/--show-unknown.
        cfg, _, _, _ = self._setup_claude()
        uncorr_cfg = {**cfg, "provider": "claude-uncorr", "env": {
            "LEGATUS_TEST_CLAUDE": json.dumps({"get_usage_uncorrelated": True}),
            "PROBE_SENTINEL": "UNCORR_SECRET_999",
        }}
        uout, uerr = StringIO(), StringIO()
        with self._isolated_managed_check(), \
                patch.object(sys.stdout, "isatty", return_value=True), \
                patch.object(sys.stderr, "isatty", return_value=True), \
                redirect_stdout(uout), redirect_stderr(uerr):
            ucode = asyncio.run(probe.exercise(self.root, uncorr_cfg, show_unknown=True, timeout=5))
        self.assertEqual(ucode, 2, uout.getvalue())
        self.assertNotIn("UNCORR_SECRET_999", uout.getvalue() + uerr.getvalue())
        self.assertNotIn("uncorrelatedKey", uout.getvalue())
        uprint = json.loads(uout.getvalue().splitlines()[0])
        self.assertEqual(uprint["usage_metrics"], ["5-hour window", "Weekly window"])
        urun = store.read_json(probe.run_path(self.root, uncorr_cfg["provider"], uprint["run_id"]))
        self.assertNotIn("UNCORR_SECRET_999", json.dumps(urun))
        self.assertNotIn("uncorrelatedKey", json.dumps(urun))

        # Verify unit-level Shape._packet_claude drops uncorrelated control_response payload,
        # arbitrary subtype values, and extra top-level keys directly.
        sh = probe.Shape("claude")
        sh.packet("in", {
            "type": "control_response",
            "extraTopKey": "TOP_KEY_LEAK",
            "response": {
                "subtype": "SUBTYPE_SENTINEL",
                "request_id": "req_unknown_42",
                "response": {"secretKey": "LEAK_VAL", "nested": {"x": 1}},
                "error": "RAW_ERR_LEAK",
            },
        })
        sh_data = sh.data()
        for leak in ("secretKey", "LEAK_VAL", "RAW_ERR_LEAK", "SUBTYPE_SENTINEL", "extraTopKey", "TOP_KEY_LEAK"):
            self.assertNotIn(leak, json.dumps(sh.unknown))
            self.assertNotIn(leak, json.dumps(sh_data))
        self.assertFalse(any("secretKey" in p or "nested" in p or "extraTopKey" in p for p in sh_data["paths"]), sh_data["paths"])

        # Completed / duplicate request_id correlations are consumed once and fail closed.
        sh2 = probe.Shape("claude")
        sh2.packet("out", {"type": "control_request", "request_id": "req_1", "request": {"subtype": "initialize"}})
        sh2.packet("in", {"type": "control_response", "response": {
            "subtype": "success", "request_id": "req_1", "response": {"hooks_applied": True},
        }})
        sh2.packet("out", {"type": "control_request", "request_id": "req_2", "request": {"subtype": "get_usage"}})
        sh2.packet("in", {"type": "control_response", "response": {
            "subtype": "success",
            "request_id": "req_1",
            "response": {
                "rate_limits_available": True,
                "session": {"sentinel": "REUSED_INIT_SECRET"},
                "behaviors": {"tips": ["REUSED_BEHAVIOR"]},
                "extra_usage": {"sentinel": "REUSED_EXTRA"},
            },
        }})
        sh2.packet("in", {"type": "control_response", "response": {
            "subtype": "success", "request_id": "req_2", "response": {"rate_limits_available": True},
        }})
        sh2.packet("in", {"type": "control_response", "response": {
            "subtype": "success", "request_id": "req_2", "response": {"dupRespKey": "DUP_RESP_SECRET"},
        }})
        sh2.packet("out", {"type": "control_request", "request_id": "req_1", "request": {"subtype": "initialize"}})
        sh2.packet("in", {"type": "control_response", "response": {
            "subtype": "success", "request_id": "req_1", "response": {"dupReqKey": "DUP_REQ_SECRET"},
        }})
        sh2.packet("out", {"type": "control_request", "request_id": "req_3", "request": {"subtype": "initialize"}})
        sh2.packet("out", {"type": "control_request", "request_id": "req_3", "request": {"subtype": "initialize"}})
        sh2.packet("in", {"type": "control_response", "response": {
            "subtype": "success", "request_id": "req_3", "response": {"pendingDupKey": "PENDING_DUP_SECRET"},
        }})
        sh2_data = sh2.data()
        for leak in (
            "REUSED_INIT_SECRET", "REUSED_BEHAVIOR", "REUSED_EXTRA", "session", "behaviors", "extra_usage",
            "dupRespKey", "DUP_RESP_SECRET", "dupReqKey", "DUP_REQ_SECRET", "pendingDupKey", "PENDING_DUP_SECRET",
        ):
            self.assertNotIn(leak, json.dumps(sh2.unknown))
            self.assertNotIn(leak, json.dumps(sh2_data))
        self.assertIn("in/control_response/initialize.response.response.hooks_applied", sh2_data["paths"])
        self.assertNotIn("in/control_response/initialize.response.response.session", sh2_data["paths"])

        # End-to-end probe: get_usage response reusing completed initialize request_id never leaks into run/--show-unknown.
        reuse_cfg = {**cfg, "provider": "claude-reuse", "env": {
            "LEGATUS_TEST_CLAUDE": json.dumps({"get_usage_reuse_init_id": True}),
            "PROBE_SENTINEL": "REUSED_INIT_PROBE_SECRET",
        }}
        rout, rerr = StringIO(), StringIO()
        with self._isolated_managed_check(), \
                patch.object(sys.stdout, "isatty", return_value=True), \
                patch.object(sys.stderr, "isatty", return_value=True), \
                redirect_stdout(rout), redirect_stderr(rerr):
            rcode = asyncio.run(probe.exercise(self.root, reuse_cfg, show_unknown=True, timeout=5))
        self.assertEqual(rcode, 2, rout.getvalue())
        rprint = json.loads(rout.getvalue().splitlines()[0])
        self.assertEqual(rprint["usage_metrics"], ["5-hour window", "Weekly window"])
        rrun = store.read_json(probe.run_path(self.root, reuse_cfg["provider"], rprint["run_id"]))
        combined_reuse = rout.getvalue() + rerr.getvalue() + json.dumps(rrun)
        for leak in (
            "REUSED_INIT_PROBE_SECRET", "sess-internal", "keep-idle", "extra-internal",
            "behaviors", "extra_usage", "model_scoped", "rate_limits_available", "utilization_precise",
        ):
            self.assertNotIn(leak, combined_reuse)
        self.assertFalse(
            any(".session" in p and "session_id" not in p for p in rrun["shape"]["paths"]),
            rrun["shape"]["paths"],
        )

        # 2. Precedence: unavailable / malformed / transient error / timeout -> failed or timeout, complete=False, exit 3, un-acceptable.
        from legatuslib import claude as claude_mod
        bad_cases = [
            ("unavailable", {"get_usage_unavailable": True}, "failed", None),
            ("malformed_bool", {"get_usage_response": {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": True}}}}, "failed", None),
            ("malformed_bad_iso", {"get_usage_response": {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": 10, "resets_at": "2026-12-07T12:00:00"}}}}, "failed", None),
            ("overflow_int", {"get_usage_response": {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": 10**400}}}}, "failed", None),
            ("transient_error", {"get_usage_error": "RAW_CONTROL_ERR_SENTINEL"}, "failed", None),
            ("timeout", {"hang_get_usage": True}, "timeout", 0.25),
        ]
        for label, sc, exp_step, usage_to in bad_cases:
            with self.subTest(bad=label):
                bcfg = {**cfg, "provider": "claude-bad-" + label, "env": {"LEGATUS_TEST_CLAUDE": json.dumps(sc)}}
                bout = StringIO()
                cm_to = (
                    patch.object(claude_mod, "USAGE_POLL_TIMEOUT", usage_to)
                    if usage_to is not None
                    else patch.object(claude_mod, "USAGE_POLL_TIMEOUT", 10)
                )
                with self._isolated_managed_check(), cm_to, redirect_stdout(bout), redirect_stderr(StringIO()):
                    bcode = asyncio.run(probe.exercise(self.root, bcfg, timeout=5))
                bprint = json.loads(bout.getvalue())
                self.assertEqual(bcode, 3, (label, bprint))
                self.assertFalse(bprint["complete"], bprint)
                self.assertEqual(bprint["steps"]["usage"], exp_step, bprint["steps"])
                with self.assertRaises(ValueError):
                    probe.command(self.root, bcfg, accept_id=bprint["run_id"])
                if label == "transient_error":
                    brun = store.read_json(probe.run_path(self.root, bcfg["provider"], bprint["run_id"]))
                    self.assertNotIn("RAW_CONTROL_ERR_SENTINEL", json.dumps(brun))

        # 3. Standalone unsupported -> complete=True, exit 2 (can accept); accepted ok -> unsupported -> breaking exit 1.
        solo_cfg = {**cfg, "provider": "claude-solo-unsup", "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"get_usage_unsupported": True})}}
        sout = StringIO()
        with self._isolated_managed_check(), redirect_stdout(sout), redirect_stderr(StringIO()):
            scode = asyncio.run(probe.exercise(self.root, solo_cfg, timeout=5))
        sprint = json.loads(sout.getvalue())
        self.assertEqual(scode, 2, sprint)
        self.assertTrue(sprint["complete"], sprint)
        self.assertEqual(sprint["steps"]["usage"], "unsupported", sprint["steps"])
        self.assertNotIn("usage_metrics", sprint)
        self.assertEqual(probe.command(self.root, solo_cfg, accept_id=sprint["run_id"]), 0)

        # Baseline ok -> unsupported -> breaking diff exit 1, and watch.run emits zero v1 usage_unsupported alerts.
        ok_cfg = {**cfg, "provider": "claude-reg"}
        o1 = StringIO()
        with self._isolated_managed_check(), redirect_stdout(o1), redirect_stderr(StringIO()):
            self.assertEqual(asyncio.run(probe.exercise(self.root, ok_cfg, timeout=5)), 2)
        op1 = json.loads(o1.getvalue())
        self.assertEqual(probe.command(self.root, ok_cfg, accept_id=op1["run_id"]), 0)

        ucfg = {**ok_cfg, "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"probe_mutate": "unsupported_usage"})}}
        o2 = StringIO()
        with self._isolated_managed_check(), redirect_stdout(o2), redirect_stderr(StringIO()):
            ucode2 = asyncio.run(probe.exercise(self.root, ucfg, timeout=5))
        up2 = json.loads(o2.getvalue())
        self.assertEqual(ucode2, 1, up2)
        self.assertTrue(up2["complete"], up2)
        self.assertEqual(up2["steps"]["usage"], "unsupported")
        self.assertTrue(
            any(d["path"] == "step/usage" and d["class"] == "breaking" for d in up2["diff"]),
            up2["diff"],
        )

        # No new v1 watch condition when a live status reports pool_reporting.quota == "unsupported".
        from legatuslib import watch
        sess_dir = self.root / "sessions" / "c1"
        store.write_json(sess_dir / "status.json", {
            "phase": "idle",
            "provider_fingerprint": versions.fingerprint(ok_cfg),
            "pool_reporting": {"account": "verified", "quota": "unsupported"},
        })
        doc = {
            "server": "http://127.0.0.1:9999",
            "watch_handle": "c1",
            "watch_to": "owner",
            "providers": {"claude-reg": {
                "command": ok_cfg["argv"],
                "latest_cmd": [sys.executable, "-c", "print('2.1.284')"],
            }},
        }
        sent = []
        with patch.object(versions, "current", return_value=("2.1.284", "version_cmd")):
            rc = watch.run(self.root, doc, {"c1": {**ok_cfg, "handle": "c1"}},
                           send=lambda occ: sent.append(occ),
                           lookup=lambda _argv, _c: "2.1.284")
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
