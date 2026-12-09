"""Comprehensive unit and integration tests for Task #169 openai_local native adapter."""
import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
REPO_ROOT = SCRIPTS.parents[2]
if str(REPO_ROOT / "server" / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "server" / "tests"))

import fake_openai_local_server as fake_srv  # noqa: E402
import test_server as board_fixture  # noqa: E402
from lyra_server.progress import strip_owner_bullet_fields  # noqa: E402
from legatuslib import attachments, config, guardrails, health, local_tools, probe, versions  # noqa: E402
from legatuslib.connector import store  # noqa: E402
from legatuslib.events import Summary  # noqa: E402
from legatuslib.jsonrpc import TransportError  # noqa: E402
from legatuslib.local_pool import LocalPoolCache  # noqa: E402
from legatuslib.openai_local import OpenAILocalSession  # noqa: E402
from legatuslib.session import Session  # noqa: E402


def _private_dir(path):
    return config.private_directory(Path(path).resolve())


def _try_symlink(link, target, *, target_is_directory=False):
    if not hasattr(os, "symlink"):
        return False
    try:
        Path(link).symlink_to(target, target_is_directory=target_is_directory)
        return True
    except OSError:
        return False


class _EnvFixture:
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        self.cfg_path = self.root / "host.json"
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        self.server = fake_srv.FakeOpenAILocalServer().start()
        self.addCleanup(self.server.stop)
        env = patch.dict(
            os.environ,
            {
                "LYRA_LEGATUS_STATE_DIR": str(self.state),
                "LYRA_LINK_STATE_DIR": str(self.state / "sessions"),
                "LYRA_LEGATUS_CONFIG": str(self.cfg_path),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.definition = {
            "server": "http://127.0.0.1",
            "workspaces": [str(self.workspace)],
            "providers": {
                "local": {
                    "kind": "openai_local",
                    "base_url": self.server.base_url,
                }
            },
            "sessions": [
                {
                    "handle": "qwen-test",
                    "provider": "local",
                    "workspace": str(self.workspace),
                }
            ],
        }
        self.save_config()

    def save_config(self):
        store.atomic_write_bytes(self.cfg_path, json.dumps(self.definition).encode("utf-8"), private_acl=True)

    def make_adapter(self, events, **overrides):
        params = dict(
            base_url=self.server.base_url,
            history_path=self.state / "sessions" / "qwen-test" / "openai-local-history.json",
            protected_dirs=local_tools.default_protected_dirs(
                self.workspace, session_dir=self.state / "sessions" / "qwen-test"
            ),
        )
        params.update(overrides)
        return OpenAILocalSession(self.workspace, events.append, **params)


class ConfigDiscoveryAndSwitchTests(_EnvFixture, unittest.TestCase):
    def test_prompt_and_tool_schema_token_budget(self):
        serialized = json.dumps(list(local_tools.TOOL_SCHEMAS), separators=(",", ":"))
        total_chars = len(local_tools.SYSTEM_PROMPT) + len(serialized)
        self.assertLessEqual(total_chars, 8000)
        self.assertLessEqual(total_chars // 4, 2000)

    def test_config_validation_ssrf_forbidden_keys_and_defaults(self):
        rows = config.validate(self.definition)
        cfg = rows["qwen-test"]
        self.assertEqual(config.runtime(cfg), "openai-local-http")
        self.assertEqual(config.session_filename(cfg), "openai-local-session.json")
        self.assertTrue(cfg["enforces_read_permission"])
        self.assertTrue(cfg["guardrails"])
        self.assertEqual(cfg["auto_compact_min_turns"], 1)
        self.assertEqual(cfg["argv"], [])
        self.assertEqual(cfg["default_effort"], "Medium")
        self.assertEqual(cfg["thinking_mode"], "auto")
        self.assertEqual(cfg["max_tokens"], 4096)
        self.assertEqual(cfg["request_timeout_seconds"], 300)
        self.assertEqual(cfg["max_tool_steps"], 32)
        self.assertTrue(cfg["shell_tool"])
        self.assertEqual(cfg["command_timeout_seconds"], 60)
        self.assertIsNone(cfg["api_key_env"])
        self.assertIsNone(cfg["context_tokens"])

        # Missing base_url and non-loopback / credential / query URLs fail closed.
        bad_urls = (
            "https://example.com/v1",
            "http://198.51.100.10:8080/v1",
            "http://user:pw@127.0.0.1:8080/v1",
            "http://127.0.0.1:8080/v1?x=1",
            "http://127.0.0.1:8080/v1#frag",
            "ftp://127.0.0.1:8080",
            "",
        )
        for bad in bad_urls:
            doc = json.loads(json.dumps(self.definition))
            doc["providers"]["local"]["base_url"] = bad
            with self.assertRaises(ValueError, msg=bad):
                config.validate(doc)

        no_url = json.loads(json.dumps(self.definition))
        del no_url["providers"]["local"]["base_url"]
        with self.assertRaises(ValueError):
            config.validate(no_url)

        # Forbidden keys on provider or session are rejected.
        for key, val in (
            ("command", ["qwen", "--acp"]),
            ("args", ["--foo"]),
            ("profile", "host"),
            ("profile_dir", str(self.root / "p")),
            ("profile_arg", None),
            ("profile_env", "FOO"),
            ("api_key", "raw-secret"),
        ):
            for scope in ("provider", "session"):
                doc = json.loads(json.dumps(self.definition))
                if scope == "provider":
                    doc["providers"]["local"][key] = val
                else:
                    doc["sessions"][0][key] = val
                with self.assertRaises(ValueError, msg=(scope, key)):
                    config.validate(doc)

        # Explicit enforces_read_permission=False refused.
        doc = json.loads(json.dumps(self.definition))
        doc["providers"]["local"]["enforces_read_permission"] = False
        with self.assertRaises(ValueError):
            config.validate(doc)

        # Invalid option bounds rejected.
        bad_fields = (
            ("api_key_env", ""),
            ("api_key_env", "FOO=BAR"),
            ("api_key_env", "GROK_AGENT"),
            ("api_key_env", "LYRA_LEGATUS_TOKEN"),
            ("api_key_env", "BAD NAME"),
            ("default_effort", "medium"),
            ("default_effort", "Ultra"),
            ("thinking_mode", "magic"),
            ("thinking_budgets", {"High": True}),
            ("thinking_budgets", {"High": 0}),
            ("thinking_budgets", {"Bogus": 100}),
            ("max_tokens", 128),
            ("max_tokens", True),
            ("temperature", 2.5),
            ("temperature", True),
            ("request_timeout_seconds", 5),
            ("max_tool_steps", 0),
            ("context_tokens", 512),
            ("shell_tool", "yes"),
            ("command_timeout_seconds", 4),
            ("command_timeout_seconds", 601),
            ("command_timeout_seconds", True),
            ("model", ""),
        )
        for field, bad_val in bad_fields:
            doc = json.loads(json.dumps(self.definition))
            doc["sessions"][0][field] = bad_val
            with self.assertRaises(ValueError, msg=(field, bad_val)):
                config.validate(doc)

    def test_session_overrides_local_pool_probe_url_inheritance_and_acp_coexistence(self):
        doc = json.loads(json.dumps(self.definition))
        ws2 = self.root / "work2"
        ws2.mkdir()
        doc["workspaces"].append(str(ws2))
        doc["providers"]["local"].update(
            model="model-a",
            temperature=0.7,
            local_pool={"label": "Qwen Local", "engine": "llama.cpp"},
        )
        doc["providers"]["qwen-acp"] = {
            "kind": "acp",
            "lyra_provider": "qwen",
            "command": ["qwen", "--acp"],
            "profile_arg": None,
        }
        doc["sessions"][0].update(
            model="model-b",
            temperature=None,
            api_key_env="LOCAL_MODEL_KEY",
            default_effort="High",
            thinking_mode="qwen_chat_template",
            thinking_budgets={"low": 512, "high": 4096},
            shell_tool=False,
            command_timeout_seconds=120,
        )
        doc["sessions"].append({"handle": "qwen-legacy", "provider": "qwen-acp", "workspace": str(ws2)})

        validated = config.validate(doc)
        self.assertEqual(set(validated), {"qwen-test", "qwen-legacy"})
        native = validated["qwen-test"]
        self.assertEqual(native["model"], "model-b")
        self.assertIsNone(native["temperature"])
        self.assertEqual(native["api_key_env"], "LOCAL_MODEL_KEY")
        self.assertEqual(native["default_effort"], "High")
        self.assertEqual(native["thinking_mode"], "qwen_chat_template")
        self.assertEqual(native["thinking_budgets"], {"Low": 512, "High": 4096})
        self.assertFalse(native["shell_tool"])
        self.assertEqual(native["command_timeout_seconds"], 120)
        self.assertEqual(native["local_pool"]["probe_url"], self.server.base_url)
        self.assertEqual(config.runtime(validated["qwen-legacy"]), "acp")

        # Validate example file directly too.
        example_path = REPO_ROOT / "connectors" / "legatus" / "examples" / "host.openai-local.json"
        example = json.loads(example_path.read_text(encoding="utf-8"))
        example["workspaces"] = [str(self.workspace)]
        for row in example["sessions"]:
            sub = self.workspace / row["handle"]
            sub.mkdir(exist_ok=True)
            row["workspace"] = str(sub)
        ex_rows = config.validate(example)
        self.assertEqual(config.runtime(ex_rows["qwen-test"]), "openai-local-http")
        self.assertEqual(config.runtime(ex_rows["qwen-legacy"]), "acp")
        # Check probe capabilities and Shape tolerance for openai_local.
        self.assertEqual(probe.capabilities(validated["qwen-test"]), {"switch", "compact", "permission"})
        shape = probe.Shape("openai_local")
        shape.packet("out", {
            "method": "chat.completions",
            "params": {"model": "qwen", "messages": [], "tools": [], "tool_choice": "none", "stream": True},
        })
        self.assertIn("openai_local", probe.PROBE_NAMES)

    def test_versions_and_health_with_empty_argv_and_history_permissions(self):
        doc_rows = config.load()[1]
        cfg = doc_rows["qwen-test"]
        self.assertIsNone(versions.version_command(cfg))
        events = []
        adapter = self.make_adapter(events)
        asyncio.run(adapter.open([], log_path=None))
        try:
            ver, src = versions.installed(cfg, adapter)
            self.assertEqual(ver, "llama.cpp b13002")
            self.assertEqual(src, "http_props")
            fp1 = versions.fingerprint(cfg)
            self.assertEqual(fp1, versions.fingerprint(cfg))
            cfg2 = {**cfg, "base_url": "http://127.0.0.1:9999/v1"}
            self.assertNotEqual(fp1, versions.fingerprint(cfg2))
        finally:
            asyncio.run(adapter.close())

        # health.doctor() validates history permissions & local endpoint reachability cleanly.
        sess_dir = _private_dir(self.state / "sessions" / "qwen-test")
        self.assertTrue(sess_dir.is_dir())
        store.atomic_write_bytes(
            sess_dir / "credentials.json",
            json.dumps({"server": "http://127.0.0.1", "token": "tok", "principal_id": 42}).encode("utf-8"),
            private_acl=True,
        )
        store.atomic_write_bytes(sess_dir / "openai-local-history.json", b"{}", private_acl=True)
        cli_dir = config.private_directory(sess_dir / "cli")
        cli_handle = config.private_directory(cli_dir / "qwen-test")
        store.atomic_write_bytes(cli_dir / store.LEGATUS_MARKER, json.dumps({"handle": "qwen-test"}).encode(), private_acl=True)
        store.atomic_write_bytes(
            cli_handle / "credentials.json",
            json.dumps({"token": "tok", "principal": {"id": 42, "handle": "qwen-test"}}).encode(),
            private_acl=True,
        )
        store.atomic_write_bytes(
            cli_handle / "config.json",
            json.dumps({"server_url": "http://127.0.0.1"}).encode(),
            private_acl=True,
        )
        fake_me = {
            "principal": {"id": 42, "handle": "qwen-test"},
            "presence": {"online": True, "instance_id": "legatus-qwen-test", "connector": "legatus", "runtime": "openai-local-http"},
        }
        buf = StringIO()
        with (
            patch.object(health.Client, "request", return_value=fake_me),
            patch.object(health, "process_commands", return_value=[]),
            patch.object(health, "inspect_session", return_value={
                "ok": True, "attached": True, "provider": "local", "profile": "", "verified_at": time.time(),
            }),
            redirect_stdout(buf),
        ):
            rc = health.doctor()
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertIn("local endpoint", buf.getvalue())

    def test_n_ctx_discovery_sleeping_server_no_slots_and_hot_switching(self):
        # 1. Probed 131072 n_ctx is preserved (never clamped to 32768 fallback).
        self.server.props = {
            "default_generation_settings": {"n_ctx": 131072},
            "model_alias": "qwen4-35b-a3b",
            "build_info": "b13002-1",
            "is_sleeping": False,
        }
        self.server.models = [
            {"id": "qwen4-35b-a3b", "object": "model", "owned_by": "llamacpp", "max_model_len": 131072},
            {"id": "alt-local-7b", "object": "model", "owned_by": "llamacpp", "max_model_len": 32768},
        ]
        events = []
        adapter = self.make_adapter(events)

        async def run():
            await adapter.open([], log_path=None)
            self.assertEqual(adapter.n_ctx, 131072)
            self.assertEqual(adapter.slots_requests if hasattr(adapter, "slots_requests") else self.server.slots_requests, 0)
            self.assertEqual(adapter.model, "qwen4-35b-a3b")
            self.assertEqual(adapter.effort, "Medium")
            self.assertTrue(adapter.choices.complete)
            self.assertEqual([r["id"] for r in adapter.choices.rows], ["qwen4-35b-a3b", "alt-local-7b"])

            # Hot switch model & efforts without reconnect.
            conn = adapter.connection
            for eff in ("Off", "Low", "Medium", "High"):
                target = adapter.choices.key("alt-local-7b", eff)
                await adapter.set_model(target)
                self.assertIs(adapter.connection, conn)
                self.assertEqual((adapter.model, adapter.effort), ("alt-local-7b", eff))
                self.server.push({"content": f"reply-{eff}", "usage": {"prompt_tokens": 10, "completion_tokens": 2}})
                await adapter.prompt(f"hi {eff}")

            await adapter.close()

        asyncio.run(run())
        self.assertEqual(self.server.slots_requests, 0)

        posts = [r["body"] for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(len(posts), 4)
        self.assertEqual(posts[0]["model"], "alt-local-7b")
        self.assertEqual(posts[0]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("reasoning_effort", posts[0])
        for idx, eff in enumerate(("low", "medium", "high"), start=1):
            self.assertEqual(posts[idx]["chat_template_kwargs"], {"enable_thinking": True})
            self.assertEqual(posts[idx]["reasoning_effort"], eff)

        # 2. Sleeping llama-server opens cleanly WITHOUT waking via /v1/models and wakes on first chat.
        self.server.clear_requests()
        self.server.props = {
            "default_generation_settings": {"n_ctx": 65536},
            "model_alias": "qwen4-35b-a3b",
            "is_sleeping": True,
        }
        self.server.wake_on_chat = True
        sleep_adapter = self.make_adapter([])

        async def run_sleep():
            await sleep_adapter.open([], log_path=None)
            self.assertEqual(sleep_adapter.n_ctx, 65536)
            get_paths = [r["path"] for r in self.server.requests if r["method"] == "GET"]
            self.assertEqual(get_paths, ["/props"])
            self.server.push({"content": "awake"})
            res = await sleep_adapter.prompt("wake up")
            self.assertEqual(res["stopReason"], "end_turn")
            await sleep_adapter.close()

        asyncio.run(run_sleep())
        self.assertFalse(self.server.props["is_sleeping"])

        # 3. /props 404 (vLLM/SGLang) falls back to /v1/models max_model_len & non-llama "auto" thinking.
        self.server.clear_requests()
        self.server.props = None
        self.server.props_status = 404
        self.server.models = [{"id": "qwen-vllm", "owned_by": "vllm", "max_model_len": 49152}]
        vllm_adapter = self.make_adapter([])

        async def run_vllm():
            await vllm_adapter.open([], log_path=None)
            self.assertEqual(vllm_adapter.n_ctx, 49152)
            self.assertEqual(vllm_adapter.version, "vLLM")
            self.assertFalse(vllm_adapter._is_llama_cpp)
            await vllm_adapter.set_model(vllm_adapter.choices.key("qwen-vllm", "Off"))
            self.server.push({"content": "vllm-off"})
            await vllm_adapter.prompt("off")
            await vllm_adapter.set_model(vllm_adapter.choices.key("qwen-vllm", "High"))
            self.server.push({"content": "vllm-high"})
            await vllm_adapter.prompt("high")
            await vllm_adapter.close()

        asyncio.run(run_vllm())
        vllm_posts = [r["body"] for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(len(vllm_posts), 2)
        self.assertNotIn("chat_template_kwargs", vllm_posts[0])
        self.assertEqual(vllm_posts[0].get("reasoning_effort"), "none")
        self.assertNotIn("chat_template_kwargs", vllm_posts[1])
        self.assertEqual(vllm_posts[1].get("reasoning_effort"), "high")

        # 3b. Explicit thinking_mode variants: qwen_chat_template, reasoning_effort, both, none.
        for tmode, exp_off, exp_med in (
            ("qwen_chat_template", ({"enable_thinking": False}, None), ({"enable_thinking": True}, None)),
            ("reasoning_effort", (None, "none"), (None, "medium")),
            ("both", ({"enable_thinking": False}, "none"), ({"enable_thinking": True}, "medium")),
            ("none", (None, None), (None, None)),
        ):
            self.server.clear_requests()
            m_adapter = self.make_adapter([], thinking_mode=tmode)

            async def run_tmode():
                await m_adapter.open([], log_path=None)
                await m_adapter.set_model(m_adapter.choices.key("qwen-vllm", "Off"))
                self.server.push({"content": "m-off"})
                await m_adapter.prompt("off")
                await m_adapter.set_model(m_adapter.choices.key("qwen-vllm", "Medium"))
                self.server.push({"content": "m-med"})
                await m_adapter.prompt("med")
                await m_adapter.close()

            asyncio.run(run_tmode())
            mposts = [r["body"] for r in self.server.requests if r["method"] == "POST"]
            self.assertEqual(mposts[0].get("chat_template_kwargs"), exp_off[0], msg=tmode)
            self.assertEqual(mposts[0].get("reasoning_effort"), exp_off[1], msg=tmode)
            self.assertEqual(mposts[1].get("chat_template_kwargs"), exp_med[0], msg=tmode)
            self.assertEqual(mposts[1].get("reasoning_effort"), exp_med[1], msg=tmode)

        # 4. Unreachable endpoint raises TransportError("upstream").
        dead_port = self.server.port
        self.server.stop()
        dead_adapter = self.make_adapter([], base_url=f"http://127.0.0.1:{dead_port}/v1")
        with self.assertRaises(TransportError) as ctx:
            asyncio.run(dead_adapter.open([], log_path=None))
        self.assertEqual(ctx.exception.kind, "upstream")


class StreamingAndThinkingTests(_EnvFixture, unittest.TestCase):
    def test_reasoning_content_and_chunked_think_stripping_plus_usage(self):
        events = []
        summary = Summary(workspace=self.workspace, audience="private")
        adapter = self.make_adapter(
            events,
            work_steps=lambda: summary.steps,
            api_key_env="TEST_OPENAI_LOCAL_KEY",
            env={**os.environ, "TEST_OPENAI_LOCAL_KEY": "top-secret-local-token"},
            thinking_budgets={"High": 2048},
        )
        self.server.required_api_key = "top-secret-local-token"

        def consume(ev):
            events.append(ev)
            summary.consume(ev)

        adapter.on_event = consume

        async def run():
            await adapter.open([], log_path=None)
            target = adapter.choices.key("qwen4-35b-a3b", "High")
            await adapter.set_model(target)

            # Turn 1: structured reasoning_content stays out of reply.
            self.server.push({
                "reasoning": ["**Checking files**\n", "Inspecting detail."],
                "content": ["Hello ", "world!"],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 240},
            })
            res1 = await adapter.prompt("hi")
            self.assertEqual(res1["stopReason"], "end_turn")
            self.assertEqual(summary.reply, "Hello world!")
            headlines = [e["text"] for e in events if e.get("kind") == "activity.headline"]
            self.assertIn("Checking files", headlines)
            usages = [e["usage"] for e in events if e.get("kind") == "usage"]
            self.assertEqual(usages[-1], {"used": 1240, "size": 65536})

            # Turn 2: chunk-split inline <think>...</think> fallback stripped cleanly.
            self.server.push({
                "content": ["<th", "ink>**Planning**\ninternal secret thought</t", "hink>Final ", "answer"],
                "usage": {"prompt_tokens": 1500, "completion_tokens": 100},
            })
            res2 = await adapter.prompt("second")
            self.assertEqual(res2["stopReason"], "end_turn")
            self.assertEqual(summary.reply, "Final answer")
            self.assertNotIn("internal secret thought", json.dumps(adapter._messages))

            # Turn 3: non-SSE JSON response fallback.
            self.server.push({
                "mode": "json",
                "reasoning_content": "**JSON think**\nhidden",
                "content": "JSON reply ok",
                "usage": {"prompt_tokens": 1600, "completion_tokens": 20},
            })
            res3 = await adapter.prompt("third")
            self.assertEqual(res3["stopReason"], "end_turn")
            self.assertEqual(summary.reply, "JSON reply ok")
            await adapter.close()

        asyncio.run(run())
        post = next(r for r in self.server.requests if r["method"] == "POST")
        self.assertEqual(post["headers"].get("authorization"), "Bearer top-secret-local-token")
        self.assertEqual(post["body"].get("reasoning_budget"), 2048)
        self.assertNotIn("tool_choice", post["body"])

    def test_http_400_optional_field_fallback_is_latched(self):
        self.server.rejected_keys = {"stream_options", "chat_template_kwargs", "reasoning_effort"}
        events = []
        adapter = self.make_adapter(events)

        async def run():
            await adapter.open([], log_path=None)
            self.server.push({"content": "fallback works", "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
            res = await adapter.prompt("hi")
            self.assertEqual(res["stopReason"], "end_turn")
            posts_before = len([r for r in self.server.requests if r["method"] == "POST"])
            # Next turn immediately omits unsupported keys in 1 request.
            self.server.push({"content": "cached"})
            res2 = await adapter.prompt("hi2")
            self.assertEqual(res2["stopReason"], "end_turn")
            posts_after = len([r for r in self.server.requests if r["method"] == "POST"])
            self.assertEqual(posts_after - posts_before, 1)
            await adapter.close()

        asyncio.run(run())


class ToolsAndPolicyMatrixTests(_EnvFixture, unittest.TestCase):
    def test_run_command_description_is_private_and_requires_authorization(self):
        schema = next(t["function"]["parameters"] for t in local_tools.static_tools()
                      if t["function"]["name"] == "run_command")
        self.assertEqual(schema["properties"]["description"]["type"], "string")
        self.assertNotIn("description", schema["required"])
        secret = "LocalIntentSecret579"
        hostname = "local-fixture.internal"

        for policy, guest, allowed, declaration in (
            ("allow_all", False, True, "the password is"),
            ("allow_all", False, True, "the password is now"),
            ("allow_all", False, True, "the password for the test account is"),
            ("allow_all", False, True, "using the access token"),
            ("read_only", False, False, "the password is now"),
            ("allow_all", True, False, "the password is now"),
        ):
            with self.subTest(policy=policy, guest=guest, declaration=declaration):
                ambiguous = declaration != "the password is"
                summary = Summary(workspace=self.workspace, audience="private", guest=guest)
                events = []
                adapter = self.make_adapter(events, policy=policy, work_steps=lambda: summary.steps)
                adapter.guest_turn = guest

                def consume(event):
                    events.append(event)
                    summary.consume(event)

                adapter.on_event = consume

                async def run():
                    await adapter.open([], log_path=None)
                    try:
                        self.server.push({"tool_calls": [{
                            "id": "intent-command", "name": "run_command", "arguments": {
                                "command": f"rg {secret} docs" if ambiguous and allowed else "echo progress fixture",
                                "description": f"Check the local fixture at {hostname}, where {declaration} {secret}.",
                            },
                        }]})
                        if allowed:
                            self.server.push({"content": "Inspected."})
                        return await adapter.prompt("Check the fixture")
                    finally:
                        await adapter.close()

                result = asyncio.run(run())
                self.assertEqual(result["stopReason"], "end_turn" if allowed else "refusal")
                self.assertEqual(summary.steps.filter.opaque, ambiguous and allowed)
                for tagged in (True, False):
                    row = summary.steps.packet(tagged=tagged)["bullets"][0]
                    if allowed and not ambiguous:
                        self.assertTrue(row["summary"].startswith("Check the local fixture"))
                    else:
                        self.assertNotIn("summary", row)
                        self.assertNotIn("Check the local fixture", str(events))
                    for marker in (secret, hostname):
                        self.assertNotIn(marker, str(events) + str(row))

    def test_run_command_checks_prose_with_or_without_description(self):
        secret = "FixtureCommandValue541"
        command = f"rg 'the password is now {secret}' docs"
        cases = [
            ("command only", {"command": command}),
            ("command and description", {"command": command, "description": "Check the fixture files"}),
        ]
        for name in ("_API key_", "__API key__", "_pwd_", "__pwd__"):
            cases.append((name, {
                "command": f"rg {secret} docs",
                "description": f"Check the fixture files using the {name} {secret}.",
            }))
        for tagged in (True, False):
            for source, first in cases:
                with self.subTest(tagged=tagged, source=source):
                    summary = Summary(workspace=self.workspace, audience="private")
                    adapter = self.make_adapter([], policy="allow_all", work_steps=lambda: summary.steps)
                    packets = []

                    def consume(event):
                        summary.consume(event)
                        if event.get("kind") == "tool.started":
                            packets.append(summary.steps.packet(tagged=tagged))

                    adapter.on_event = consume

                    async def run():
                        await adapter.open([], log_path=None)
                        try:
                            self.server.push({"tool_calls": [{
                                "id": "first-search", "name": "run_command", "arguments": first,
                            }]})
                            self.server.push({"tool_calls": [{
                                "id": "later-search", "name": "run_command",
                                "arguments": {"command": f"rg {secret} tests"},
                            }]})
                            self.server.push({"content": "Inspected."})
                            return await adapter.prompt("Check the fixture")
                        finally:
                            await adapter.close()

                    self.assertEqual(asyncio.run(run())["stopReason"], "end_turn")
                    self.assertEqual(len(packets), 2)
                    self.assertEqual(strip_owner_bullet_fields(packets[0]["bullets"]),
                                     [{"state": "active", "text": "Ran a command"}])
                    self.assertNotIn(secret, str(packets))
                    self.assertTrue(all("summary" not in row and "full_text" not in row
                                        for row in packets[1]["bullets"]))

    def test_all_six_tools_happy_paths_and_guardrail_non_denial(self):
        (self.workspace / "alpha.txt").write_text("line1\nmatch_me here\nline3\n", encoding="utf-8")
        sub = self.workspace / "sub"
        sub.mkdir()
        (sub / "beta.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
        (self.workspace / ".git").mkdir()
        (self.workspace / ".git" / "config").write_text("match_me secret_git\n", encoding="utf-8")
        (self.workspace / "bin.dat").write_bytes(b"\x00\x01binary")

        events = []
        summary = Summary(workspace=self.workspace, audience="private")
        guard = guardrails.TurnGuardrail()

        def consume(ev):
            events.append(ev)
            summary.consume(ev)
            guard.on_event(ev)

        adapter = self.make_adapter(
            [], policy="allow_all", api_key_env="CUSTOM_API_KEY",
            env={
                **os.environ,
                "LYRA_LEGATUS_SECRET": "hidden",
                "OPENAI_API_KEY": "nope",
                "CUSTOM_API_KEY": "secret-bearer-xyz",
                "SECRET_ALIAS": "secret-bearer-xyz",
            },
            work_steps=lambda: summary.steps,
        )
        adapter.on_event = consume

        async def run():
            await adapter.open([], log_path=None)
            self.server.push(
                {"tool_calls": [
                    {"id": "c1", "name": "list_dir", "arguments": {"path": "."}},
                    {"id": "c1b", "name": "list_dir", "arguments": {"path": ".git"}},
                    {"id": "c2", "name": "read_file", "arguments": {"path": "alpha.txt", "start_line": 2, "end_line": 2}},
                    {"id": "c3", "name": "grep", "arguments": {"pattern": "match_me", "glob": "*.txt"}},
                ]},
                {"tool_calls": [
                    {"id": "c4", "name": "edit_file", "arguments": {"path": "alpha.txt", "old_string": "match_me here", "new_string": "edited here"}},
                    {"id": "c5", "name": "write_file", "arguments": {"path": "nested/new.txt", "content": "created"}},
                    {"id": "c6", "name": "run_command", "arguments": {"command": f"{sys.executable} -c \"import os; print(os.environ.get('LYRA_LEGATUS_SECRET','NONE'), os.environ.get('OPENAI_API_KEY','NONE'), os.environ.get('CUSTOM_API_KEY','NONE'), os.environ.get('SECRET_ALIAS','NONE'), os.environ.get('LYRA_LINK_STATE_DIR','SET'))\""}},
                ]},
                {"tool_calls": [
                    {"id": "c7", "name": "edit_file", "arguments": {"path": "alpha.txt", "old_string": "missing_text", "new_string": "x"}, "chunk_args": True},
                    {"id": "c8", "name": "read_file", "arguments": {"path": "bin.dat"}},
                ]},
                {"content": "All tools done."},
            )
            res = await adapter.prompt("exercise tools")
            self.assertEqual(res["stopReason"], "end_turn")
            self.assertEqual(summary.reply, "All tools done.")
            self.assertIsNone(guard.triggered_reason)
            await adapter.close()

        asyncio.run(run())

        self.assertIn("2: edited here", (self.workspace / "alpha.txt").read_text(encoding="utf-8") and "\n".join(
            f"{i}: {l}" for i, l in enumerate((self.workspace / "alpha.txt").read_text(encoding="utf-8").splitlines(), 1)
        ))
        self.assertEqual((self.workspace / "nested" / "new.txt").read_text(encoding="utf-8"), "created")

        # Verify tool outputs sent back to LLM.
        tool_msgs = [m["content"] for m in adapter._messages if m.get("role") == "tool"]
        self.assertIn(".git/ (skipped)", tool_msgs[0])
        self.assertEqual(tool_msgs[1], "config")
        self.assertIn("2: match_me here", tool_msgs[2])
        self.assertNotIn("line1", tool_msgs[2])
        self.assertIn("alpha.txt:2: match_me here", tool_msgs[3])
        self.assertNotIn("secret_git", tool_msgs[3])
        self.assertIn("NONE NONE NONE NONE", tool_msgs[6])
        self.assertIn("old_string not found", tool_msgs[7])
        self.assertIn("binary file refused", tool_msgs[8])

        # Verify grep classified as local_search and list_dir/read_file never misclassified as web search.
        kinds = {e["id"]: e.get("tool_kind") for e in events if e.get("kind") == "tool.started"}
        self.assertEqual(kinds["c3"], "local_search")
        self.assertNotIn("search", kinds.values())
        # Guardrail didn't mistake approval.decided for denial.
        approvals = [e for e in events if e.get("kind") == "approval.decided"]
        self.assertTrue(approvals and all(not e["denied"] for e in approvals))

    def test_guest_coarse_progress_redacts_paths_and_thoughts(self):
        (self.workspace / "alpha.txt").write_text("hello\n", encoding="utf-8")
        guest_summary = Summary(workspace=self.workspace, guest=True)
        guest_adapter = self.make_adapter([], policy="read_only", work_steps=lambda: guest_summary.steps)
        guest_adapter.guest_turn = True
        guest_adapter.on_event = guest_summary.consume

        async def run():
            await guest_adapter.open([], log_path=None)
            self.server.push(
                {"tool_calls": [{"id": "g1", "name": "read_file", "arguments": {"path": "alpha.txt"}}]},
                {"reasoning": "**SecretPlan**\nhidden", "content": "Visible guest reply"},
            )
            gres = await guest_adapter.prompt("guest read")
            self.assertEqual(gres["stopReason"], "end_turn")
            self.assertEqual(guest_summary.reply, "Visible guest reply")
            self.assertNotIn("alpha.txt", json.dumps(guest_summary.steps.packet()))
            self.assertIsNone(guest_summary.headline)
            await guest_adapter.close()

        asyncio.run(run())

    def test_full_policy_matrix_traversal_symlinks_and_protected_dirs(self):
        (self.workspace / "w.txt").write_text("ws\n", encoding="utf-8")
        secret_file = self.outside / "secret.txt"
        secret_file.write_text("top-secret", encoding="utf-8")
        store.atomic_write_bytes(self.state / "creds.txt", b"credential-secret", private_acl=True)
        has_link = _try_symlink(self.workspace / "escape_link", secret_file)

        # 1. deny_all keeps static tools array (KV-cache stable) with tool_choice="none", and rejects hallucinated call cleanly.
        events = []
        adapter = self.make_adapter(events, policy="deny_all")
        asyncio.run(adapter.open([], log_path=None))
        try:
            self.server.push({"tool_calls": [{"id": "d1", "name": "read_file", "arguments": {"path": "w.txt"}}]})
            res = asyncio.run(adapter.prompt("read"))
            self.assertEqual(res["stopReason"], "refusal")
            post = next(r for r in self.server.requests if r["method"] == "POST")
            self.assertEqual(post["body"].get("tools"), local_tools.static_tools(shell_tool=True))
            self.assertEqual(post["body"].get("tool_choice"), "none")
            self.assertEqual(adapter._messages, [])

            # 1b. Batch tool call where 1 allowed + 1 denied aborts BEFORE executing any tool and rolls back cleanly.
            self.server.clear_requests()
            events.clear()
            adapter.policy = "read_only"
            self.server.push({
                "tool_calls": [
                    {"id": "b_ok", "name": "read_file", "arguments": {"path": "w.txt"}},
                    {"id": "b_bad", "name": "write_file", "arguments": {"path": "should_not_exist.txt", "content": "bad"}},
                ]
            })
            res2 = asyncio.run(adapter.prompt("read and write"))
            self.assertEqual(res2["stopReason"], "refusal")
            self.assertFalse((self.workspace / "should_not_exist.txt").exists())
            self.assertEqual(adapter._messages, [])
            ro_post = next(r for r in self.server.requests if r["method"] == "POST")
            # KV-cache stability: identical static tools across deny_all and read_only turns; no tool_choice="none".
            self.assertEqual(ro_post["body"].get("tools"), post["body"].get("tools"))
            self.assertNotIn("tool_choice", ro_post["body"])
            started_ids = [e["id"] for e in events if e.get("kind") == "tool.started"]
            self.assertEqual(started_ids, ["b_bad"])
            denied_evs = [e for e in events if e.get("kind") == "approval.decided" and e.get("denied")]
            self.assertEqual(len(denied_evs), 1)
            self.assertEqual(denied_evs[0]["id"], "b_bad")
        finally:
            asyncio.run(adapter.close())

        # Static tools omit run_command only when shell_tool=False in session config.
        no_shell_tools = [t["function"]["name"] for t in local_tools.static_tools(shell_tool=False)]
        self.assertNotIn("run_command", no_shell_tools)

        # 2. read_only allows workspace read/grep/list_dir, denies edit/write/shell, traversal, ~, symlink escape, protected dir.
        for bad_call in (
            ("write_file", {"path": "w2.txt", "content": "x"}),
            ("edit_file", {"path": "w.txt", "old_string": "ws", "new_string": "xx"}),
            ("run_command", {"command": "echo hi"}),
            ("read_file", {"path": "../outside/secret.txt"}),
            ("read_file", {"path": "~/foo"}),
            ("read_file", {"path": str(self.state / "creds.txt")}),
            ("read_file", {"path": str(self.cfg_path)}),
            ("grep", {"pattern": "x", "glob": "../**"}),
            *( [("read_file", {"path": "escape_link"})] if has_link else [] ),
        ):
            ok, _, _, reason = local_tools.authorize_tool_call(
                bad_call[0],
                bad_call[1],
                policy="read_only",
                workspace=self.workspace,
                protected_dirs=local_tools.default_protected_dirs(self.workspace),
            )
            self.assertFalse(ok, f"expected deny for read_only {bad_call}")

        # 3. workspace_write allows edit inside workspace, denies outside/protected & run_command.
        ok, _, _, _ = local_tools.authorize_tool_call(
            "edit_file",
            {"path": "w.txt", "old_string": "ws", "new_string": "ok"},
            policy="workspace_write",
            workspace=self.workspace,
            protected_dirs=local_tools.default_protected_dirs(self.workspace),
        )
        self.assertTrue(ok)
        for bad_call in (
            ("run_command", {"command": "echo hi"}),
            ("write_file", {"path": str(self.outside / "pwn.txt"), "content": "bad"}),
            ("write_file", {"path": str(self.cfg_path), "content": "{}"}),
        ):
            ok, _, _, _ = local_tools.authorize_tool_call(
                bad_call[0],
                bad_call[1],
                policy="workspace_write",
                workspace=self.workspace,
                protected_dirs=local_tools.default_protected_dirs(self.workspace),
            )
            self.assertFalse(ok, f"expected deny for workspace_write {bad_call}")

        # 4. allow_all allows run_command inside workspace unless shell_tool=False, denies protected_dirs & outside cwd.
        self.assertTrue(
            local_tools.authorize_tool_call(
                "run_command", {"command": "echo hi"}, policy="allow_all",
                workspace=self.workspace, protected_dirs=local_tools.default_protected_dirs(self.workspace),
            )[0]
        )
        self.assertFalse(
            local_tools.authorize_tool_call(
                "run_command", {"command": "echo hi"}, policy="allow_all", shell_tool=False,
                workspace=self.workspace, protected_dirs=local_tools.default_protected_dirs(self.workspace),
            )[0]
        )
        self.assertFalse(
            local_tools.authorize_tool_call(
                "run_command", {"command": "echo hi", "cwd": str(self.outside)}, policy="allow_all",
                workspace=self.workspace, protected_dirs=local_tools.default_protected_dirs(self.workspace),
            )[0]
        )
        self.assertTrue(
            local_tools.authorize_tool_call(
                "run_command", {"command": "echo hi", "cwd": str(self.outside)}, policy="full_access",
                workspace=self.workspace, protected_dirs=local_tools.default_protected_dirs(self.workspace),
            )[0]
        )
        self.assertFalse(
            local_tools.authorize_tool_call(
                "read_file", {"path": str(self.state / "creds.txt")}, policy="full_access",
                workspace=self.workspace, protected_dirs=local_tools.default_protected_dirs(self.workspace),
            )[0]
        )
        # Guest ceiling refuses edits even under full_access.
        self.assertFalse(
            local_tools.authorize_tool_call(
                "write_file", {"path": "x.txt", "content": "a"}, policy="full_access",
                workspace=self.workspace, guest_turn=True,
            )[0]
        )

    def test_attachments_dir_read_only_under_protected_dirs(self):
        session_dir = _private_dir(self.state / "sessions" / "qwen-synced")
        att_dir = _private_dir(session_dir / "attachments")
        mid_dir = _private_dir(att_dir / "42")
        note = mid_dir / "note.txt"
        note.write_text("line1\nattachment-secret-line\n", encoding="utf-8")
        creds = session_dir / "credentials.json"
        creds.write_text('{"token":"top-secret"}\n', encoding="utf-8")

        sibling_att = _private_dir(self.state / "sessions" / "other-agent" / "attachments" / "42")
        sibling_note = sibling_att / "secret.txt"
        sibling_note.write_text("other-agent-secret\n", encoding="utf-8")
        esc_link = mid_dir / "escape.txt"
        has_link = _try_symlink(esc_link, creds)
        outside_file = self.outside / "att_outside_secret.txt"
        outside_file.write_text("outside-secret-line\n", encoding="utf-8")
        ext_link = mid_dir / "ext_link.txt"
        has_ext_link = _try_symlink(ext_link, outside_file)
        same_link = mid_dir / "same_link.txt"
        has_same_link = _try_symlink(same_link, note)
        reparse_file = mid_dir / "reparse.txt"
        reparse_file.write_text("reparse-secret-line\n", encoding="utf-8")
        junc_dir = _private_dir(att_dir / "88")
        junc_note = junc_dir / "junc.txt"
        junc_note.write_text("junc-secret-line\n", encoding="utf-8")

        pdirs = local_tools.default_protected_dirs(self.workspace, session_dir=session_dir)

        for pol in ("read_only", "workspace_write", "allow_all", "full_access"):
            for name, args in (
                ("read_file", {"path": str(note)}),
                ("list_dir", {"path": str(att_dir)}),
                ("list_dir", {"path": str(mid_dir)}),
                ("grep", {"path": str(att_dir), "pattern": "attachment-secret-line"}),
                ("grep", {"path": str(note), "pattern": "attachment-secret-line"}),
            ):
                ok_auth, _, _, reason = local_tools.authorize_tool_call(
                    name, args, policy=pol, workspace=self.workspace,
                    protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertTrue(ok_auth, (pol, name, args, reason))
                ok_exec, out = local_tools.execute_tool(
                    name, args, policy=pol, workspace=self.workspace,
                    protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertTrue(ok_exec, (pol, name, args, out))
                if name in ("read_file", "grep"):
                    self.assertIn("attachment-secret-line", out)
                else:
                    self.assertNotIn("top-secret", out)
                    self.assertNotIn("credentials.json", out)

            for denied_name, denied_args in (
                ("edit_file", {"path": str(note), "old_string": "line1", "new_string": "pwn"}),
                ("write_file", {"path": str(mid_dir / "evil.txt"), "content": "pwn"}),
                ("run_command", {"command": "echo hi", "cwd": str(att_dir)}),
                ("run_command", {"command": "echo hi", "cwd": str(mid_dir)}),
            ):
                ok_auth, *_ = local_tools.authorize_tool_call(
                    denied_name, denied_args, policy=pol, workspace=self.workspace,
                    protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertFalse(ok_auth, (pol, denied_name, denied_args))
                ok_exec, _ = local_tools.execute_tool(
                    denied_name, denied_args, policy=pol, workspace=self.workspace,
                    protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertFalse(ok_exec, (pol, denied_name, denied_args))

            for blocked_name, blocked_args in (
                ("read_file", {"path": str(creds)}),
                ("read_file", {"path": str(att_dir / ".." / "credentials.json")}),
                ("read_file", {"path": str(sibling_note)}),
                ("list_dir", {"path": str(session_dir)}),
                ("grep", {"path": str(att_dir / ".."), "pattern": "top-secret"}),
                ("grep", {"path": str(sibling_att), "pattern": "other-agent-secret"}),
            ):
                ok_auth, *_ = local_tools.authorize_tool_call(
                    blocked_name, blocked_args, policy=pol, workspace=self.workspace,
                    protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertFalse(ok_auth, (pol, blocked_name, blocked_args))
                ok_exec, _ = local_tools.execute_tool(
                    blocked_name, blocked_args, policy=pol, workspace=self.workspace,
                    protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertFalse(ok_exec, (pol, blocked_name, blocked_args))

            if has_link:
                self.assertFalse(
                    local_tools.authorize_tool_call(
                        "read_file", {"path": str(esc_link)}, policy=pol,
                        workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                    )[0]
                )
                self.assertFalse(
                    local_tools.execute_tool(
                        "read_file", {"path": str(esc_link)}, policy=pol,
                        workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                    )[0]
                )
                ok_g, g_out = local_tools.execute_tool(
                    "grep", {"path": str(att_dir), "pattern": "top-secret"}, policy=pol,
                    workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertEqual((ok_g, g_out), (True, "(no matches)"), (pol, "esc_link grep", g_out))

            if has_ext_link:
                self.assertFalse(
                    local_tools.authorize_tool_call(
                        "read_file", {"path": str(ext_link)}, policy=pol,
                        workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                    )[0],
                    (pol, "ext_link auth"),
                )
                self.assertFalse(
                    local_tools.execute_tool(
                        "read_file", {"path": str(ext_link)}, policy=pol,
                        workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                    )[0],
                    (pol, "ext_link exec"),
                )
                ok_g, g_out = local_tools.execute_tool(
                    "grep", {"path": str(att_dir), "pattern": "outside-secret-line"}, policy=pol,
                    workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertEqual((ok_g, g_out), (True, "(no matches)"), (pol, "ext_link grep", g_out))

            if has_same_link:
                self.assertFalse(
                    local_tools.authorize_tool_call(
                        "read_file", {"path": str(same_link)}, policy=pol,
                        workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                    )[0],
                    (pol, "same_link auth"),
                )
                self.assertFalse(
                    local_tools.execute_tool(
                        "read_file", {"path": str(same_link)}, policy=pol,
                        workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                    )[0],
                    (pol, "same_link exec"),
                )
                ok_g, g_out = local_tools.execute_tool(
                    "grep", {"path": str(att_dir), "pattern": "attachment-secret-line", "glob": "same_link.txt"}, policy=pol,
                    workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertEqual((ok_g, g_out), (True, "(no matches)"), (pol, "same_link grep", g_out))

            # Simulated Windows file-level reparse point and directory junction inside valid att_dir
            real_redirected = attachments.redirected
            reparse_targets = {reparse_file, reparse_file.resolve(), junc_dir, junc_dir.resolve()}

            def fake_redirected(p):
                if Path(p) in reparse_targets:
                    return True
                return real_redirected(p)

            with patch.object(attachments, "redirected", side_effect=fake_redirected):
                for denied_tool, denied_args in (
                    ("read_file", {"path": str(reparse_file)}),
                    ("grep", {"path": str(reparse_file), "pattern": "reparse-secret-line"}),
                ):
                    self.assertFalse(
                        local_tools.authorize_tool_call(
                            denied_tool, denied_args, policy=pol, workspace=self.workspace,
                            protected_dirs=pdirs, attachments_dir=att_dir,
                        )[0],
                        (pol, denied_tool, "reparse file auth"),
                    )
                    self.assertFalse(
                        local_tools.execute_tool(
                            denied_tool, denied_args, policy=pol, workspace=self.workspace,
                            protected_dirs=pdirs, attachments_dir=att_dir,
                        )[0],
                        (pol, denied_tool, "reparse file exec"),
                    )

                for pat in ("reparse-secret-line", "junc-secret-line"):
                    self.assertTrue(
                        local_tools.authorize_tool_call(
                            "grep", {"path": str(att_dir), "pattern": pat}, policy=pol,
                            workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                        )[0],
                        (pol, pat, "reparse grep auth"),
                    )
                    ok_g, g_out = local_tools.execute_tool(
                        "grep", {"path": str(att_dir), "pattern": pat}, policy=pol,
                        workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                    )
                    self.assertEqual((ok_g, g_out), (True, "(no matches)"), (pol, pat, "reparse grep exec", g_out))

                ok_valid, valid_out = local_tools.execute_tool(
                    "grep", {"path": str(att_dir), "pattern": "attachment-secret-line"}, policy=pol,
                    workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertTrue(ok_valid, (pol, "valid grep alongside reparse", valid_out))
                self.assertIn("attachment-secret-line", valid_out)

                ok_list, list_out = local_tools.execute_tool(
                    "list_dir", {"path": str(mid_dir)}, policy=pol,
                    workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
                )
                self.assertTrue(ok_list, (pol, "list_dir alongside reparse", list_out))
                self.assertIn("note.txt", list_out)
                self.assertNotIn("reparse.txt", list_out)

            # Simulated reparse-point / junction on att_dir root itself must refuse read/list/grep under all policies
            with patch.object(attachments, "redirected", side_effect=lambda p: Path(p) == att_dir):
                for tool_name, tool_args in (
                    ("read_file", {"path": str(note)}),
                    ("list_dir", {"path": str(att_dir)}),
                    ("grep", {"path": str(att_dir), "pattern": "attachment-secret-line"}),
                ):
                    self.assertFalse(
                        local_tools.authorize_tool_call(
                            tool_name, tool_args, policy=pol, workspace=self.workspace,
                            protected_dirs=pdirs, attachments_dir=att_dir,
                        )[0],
                        (pol, tool_name, "reparse root"),
                    )
                    self.assertFalse(
                        local_tools.execute_tool(
                            tool_name, tool_args, policy=pol, workspace=self.workspace,
                            protected_dirs=pdirs, attachments_dir=att_dir,
                        )[0],
                        (pol, tool_name, "reparse root exec"),
                    )

        # Real symlinked subdir inside att_dir AND real symlinked att_dir root itself refused at auth & I/O time
        bad_mid = att_dir / "99"
        if _try_symlink(bad_mid, session_dir, target_is_directory=True):
            for pol in ("read_only", "workspace_write", "allow_all", "full_access"):
                for tool_name, tool_args in (
                    ("read_file", {"path": str(bad_mid / "credentials.json")}),
                    ("list_dir", {"path": str(bad_mid)}),
                    ("grep", {"path": str(bad_mid), "pattern": "top-secret"}),
                ):
                    self.assertFalse(
                        local_tools.authorize_tool_call(
                            tool_name, tool_args, policy=pol, workspace=self.workspace,
                            protected_dirs=pdirs, attachments_dir=att_dir,
                        )[0],
                        (pol, tool_name, "bad_mid"),
                    )
                    self.assertFalse(
                        local_tools.execute_tool(
                            tool_name, tool_args, policy=pol, workspace=self.workspace,
                            protected_dirs=pdirs, attachments_dir=att_dir,
                        )[0],
                        (pol, tool_name, "bad_mid exec"),
                    )

        sym_session = _private_dir(self.state / "sessions" / "qwen-symroot")
        sym_creds = sym_session / "credentials.json"
        sym_creds.write_text('{"token":"sym-secret"}\n', encoding="utf-8")
        sym_att_dir = sym_session / "attachments"
        sym_pdirs = local_tools.default_protected_dirs(self.workspace, session_dir=sym_session)
        if _try_symlink(sym_att_dir, sym_session, target_is_directory=True):
            for pol in ("read_only", "workspace_write", "allow_all", "full_access"):
                for tool_name, tool_args in (
                    ("read_file", {"path": str(sym_att_dir / "credentials.json")}),
                    ("list_dir", {"path": str(sym_att_dir)}),
                    ("grep", {"path": str(sym_att_dir), "pattern": "sym-secret"}),
                ):
                    self.assertFalse(
                        local_tools.authorize_tool_call(
                            tool_name, tool_args, policy=pol, workspace=self.workspace,
                            protected_dirs=sym_pdirs, attachments_dir=sym_att_dir,
                        )[0],
                        (pol, tool_name, "sym_att_dir"),
                    )
                    self.assertFalse(
                        local_tools.execute_tool(
                            tool_name, tool_args, policy=pol, workspace=self.workspace,
                            protected_dirs=sym_pdirs, attachments_dir=sym_att_dir,
                        )[0],
                        (pol, tool_name, "sym_att_dir exec"),
                    )

        # deny_all denies even valid attachment reads
        self.assertFalse(
            local_tools.authorize_tool_call(
                "read_file", {"path": str(note)}, policy="deny_all",
                workspace=self.workspace, protected_dirs=pdirs, attachments_dir=att_dir,
            )[0]
        )


class TruncationAndErrorTests(_EnvFixture, unittest.TestCase):
    def test_text_truncation_continuation_and_max_tokens_stop(self):
        events = []
        summary = Summary(workspace=self.workspace)
        adapter = self.make_adapter(events)
        adapter.on_event = lambda e: (events.append(e), summary.consume(e))

        async def run():
            await adapter.open([], log_path=None)
            # 1 continuation then stop.
            self.server.push(
                {"content": "Part1 ", "finish_reason": "length", "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
                {"content": "Part2", "finish_reason": "stop", "usage": {"prompt_tokens": 170, "completion_tokens": 20}},
            )
            res = await adapter.prompt("story")
            self.assertEqual(res["stopReason"], "end_turn")
            self.assertEqual(summary.reply, "Part1 Part2")

            # Exceeding MAX_CONTINUATIONS (2) returns max_tokens cleanly preserving visible text.
            self.server.push(
                {"content": "A", "finish_reason": "length", "usage": {"prompt_tokens": 10, "completion_tokens": 10}},
                {"content": "B", "finish_reason": "length", "usage": {"prompt_tokens": 20, "completion_tokens": 10}},
                {"content": "C", "finish_reason": "length", "usage": {"prompt_tokens": 30, "completion_tokens": 10}},
            )
            res2 = await adapter.prompt("long")
            self.assertEqual(res2["stopReason"], "max_tokens")
            self.assertEqual(summary.reply, "ABC")
            await adapter.close()

        asyncio.run(run())

    def test_truncated_tool_json_not_executed_and_recovers(self):
        events = []
        adapter = self.make_adapter(events, policy="workspace_write")

        async def run():
            await adapter.open([], log_path=None)
            self.server.push(
                {"tool_calls": [{"id": "t1", "name": "write_file", "arguments": '{"path":"bad.txt","content":"cut'}], "finish_reason": "length"},
                {"tool_calls": [{"id": "t2", "name": "write_file", "arguments": {"path": "good.txt", "content": "ok"}}]},
                {"content": "Fixed and wrote good.txt"},
            )
            res = await adapter.prompt("write")
            self.assertEqual(res["stopReason"], "end_turn")
            self.assertFalse((self.workspace / "bad.txt").exists())
            self.assertEqual((self.workspace / "good.txt").read_text(encoding="utf-8"), "ok")
            await adapter.close()

        asyncio.run(run())

    def test_max_tool_steps_and_context_full_400(self):
        events = []
        summary = Summary(workspace=self.workspace)
        adapter = self.make_adapter(events, policy="read_only", max_tool_steps=2)
        adapter.on_event = lambda e: (events.append(e), summary.consume(e))
        (self.workspace / "f.txt").write_text("hi\n", encoding="utf-8")

        async def run():
            await adapter.open([], log_path=None)
            self.server.push(
                {"tool_calls": [{"id": "1", "name": "read_file", "arguments": {"path": "f.txt"}}]},
                {"tool_calls": [{"id": "2", "name": "read_file", "arguments": {"path": "f.txt"}}]},
                {"tool_calls": [{"id": "3", "name": "read_file", "arguments": {"path": "f.txt"}}]},
            )
            res = await adapter.prompt("loop")
            self.assertEqual(res["stopReason"], "max_turn_requests")
            self.assertEqual(len([e for e in events if e.get("kind") == "tool.finished"]), 2)

            self.server.push({
                "mode": "error",
                "status": 400,
                "body": {"error": {"message": "exceed_context_size: prompt exceeds n_ctx"}},
            })
            res2 = await adapter.prompt("overflow")
            self.assertEqual(res2["stopReason"], "failed")
            self.assertEqual(adapter.context_pct, 100)
            self.assertEqual(events[-1], {"kind": "error", "error_kind": "context_full"})
            await adapter.close()

        asyncio.run(run())


class PersistenceCompactionAndCancelTests(_EnvFixture, unittest.TestCase):
    def test_history_permissions_resume_corrupt_fallback_and_compaction(self):
        sess_dir = _private_dir(self.state / "sessions" / "qwen-test")
        hist_path = sess_dir / "openai-local-history.json"
        adapter = self.make_adapter([], history_path=hist_path, policy="workspace_write")

        async def run_turns_and_compact():
            sid = await adapter.open([], log_path=None)
            big_text = "LINE\n" * 1500
            (self.workspace / "big.txt").write_text(big_text, encoding="utf-8")
            # Turn 1 with oversized tool output (> 4 KiB).
            self.server.push(
                {"tool_calls": [{"id": "b1", "name": "read_file", "arguments": {"path": "big.txt"}}]},
                {"content": "Turn1 ok", "usage": {"prompt_tokens": 500, "completion_tokens": 20}},
            )
            await adapter.prompt("read big")
            # Turn 2 & Turn 3.
            self.server.push({"content": "Turn2 ok", "usage": {"prompt_tokens": 600, "completion_tokens": 20}})
            await adapter.prompt("turn 2")
            self.server.push({"content": "Turn3 ok", "usage": {"prompt_tokens": 700, "completion_tokens": 20}})
            await adapter.prompt("turn 3")

            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(os.lstat(hist_path).st_mode), 0o600)

            # Reopen with same session_id resumes intact.
            await adapter.close()
            adapter2 = self.make_adapter([], history_path=hist_path, policy="workspace_write")
            await adapter2.open([], log_path=None, resume_id=sid)
            self.assertGreaterEqual(len(adapter2._messages), 6)

            # Manual compact summarizes older turns with enable_thinking=False & no tools.
            self.server.clear_requests()
            self.server.push({"content": "Compacted summary preserving big.txt", "usage": {"prompt_tokens": 200, "completion_tokens": 30}})
            await adapter2.compact(10)
            posts = [r["body"] for r in self.server.requests if r["method"] == "POST"]
            self.assertEqual(len(posts), 1)
            self.assertNotIn("tools", posts[0])
            self.assertEqual(posts[0].get("chat_template_kwargs"), {"enable_thinking": False})
            self.assertEqual(adapter2._summary, "Compacted summary preserving big.txt")

            # Add more turns and test HTTP 500 compact failure preserves history,
            # while HTTP 200 empty summary falls back cleanly to sliding compaction.
            saved_before = list(adapter2._messages)
            self.server.push({"content": "Turn4 ok"})
            await adapter2.prompt("turn 4")
            self.server.push({"content": "Turn5 ok"})
            await adapter2.prompt("turn 5")
            before_fail = list(adapter2._messages)
            self.server.push({"mode": "error", "status": 500, "body": {"error": "boom"}})
            with self.assertRaises(TransportError):
                await adapter2.compact(10)
            self.assertEqual(adapter2._messages, before_fail)
            self.assertNotEqual(len(saved_before), 0)

            self.server.push({"content": "", "usage": {"prompt_tokens": 120, "completion_tokens": 0}})
            await adapter2.compact(10)
            self.assertLess(len(adapter2._messages), len(before_fail))
            self.assertEqual(adapter2._summary, "Compacted summary preserving big.txt")
            await adapter2.close()

            # Corrupt JSON falls back cleanly to a fresh session.
            store.atomic_write_bytes(hist_path, b"{corrupt-json", private_acl=True)
            adapter3 = self.make_adapter([], history_path=hist_path)
            new_sid = await adapter3.open([], log_path=None, resume_id=sid)
            self.assertNotEqual(new_sid, sid)
            self.assertTrue(adapter3.resume_cleared)
            self.assertEqual(adapter3._messages, [])
            await adapter3.close()

        asyncio.run(run_turns_and_compact())

    def test_cooperative_cancel_sse_and_shell_rollback_and_followup(self):
        events = []
        adapter = self.make_adapter(events, policy="allow_all")

        async def run():
            await adapter.open([], log_path=None)
            self.server.push({"content": "Seeded turn"})
            await adapter.prompt("first")
            committed = list(adapter._messages)

            # 1. Slow SSE stream cancelled in < 1.0s.
            self.server.push({"hang_before_first": 10.0, "content": "never"})
            t0 = time.monotonic()
            task = asyncio.create_task(adapter.prompt("slow"))
            await asyncio.sleep(0.15)
            await adapter.cancel()
            res = await asyncio.wait_for(task, 2.0)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.5)
            self.assertEqual(res["stopReason"], "cancelled")
            self.assertFalse(adapter.connection.closed)
            self.assertEqual(adapter._messages, committed)

            # Follow-up prompt works on same connection.
            self.server.push({"content": "recovered ok"})
            res_ok = await adapter.prompt("after cancel")
            self.assertEqual(res_ok["stopReason"], "end_turn")

            # 2. run_command timeout kills child and surfaces timed out error (capped by command_timeout_seconds).
            ok_to, out_to = local_tools.execute_tool(
                "run_command",
                {"command": f"{sys.executable} -c \"import time; time.sleep(5)\"", "timeout_seconds": 30},
                policy="allow_all",
                workspace=self.workspace,
                command_timeout_seconds=1,
            )
            self.assertFalse(ok_to)
            self.assertIn("timed out", out_to.lower())

            # 3. Slow run_command killed cleanly on cancel.
            self.server.push(
                {"tool_calls": [{"id": "sh1", "name": "run_command", "arguments": {"command": f"{sys.executable} -c \"import time; time.sleep(10)\""}}]}
            )
            task2 = asyncio.create_task(adapter.prompt("sleep cmd"))
            for _ in range(100):
                if adapter.connection._active_terminator is not None:
                    break
                await asyncio.sleep(0.02)
            t1 = time.monotonic()
            await adapter.cancel()
            res2 = await asyncio.wait_for(task2, 3.0)
            self.assertLess(time.monotonic() - t1, 2.0)
            self.assertEqual(res2["stopReason"], "cancelled")
            self.assertEqual(events[-1]["kind"], "turn.finished")
            await adapter.close()

        asyncio.run(run())


class EndToEndSessionIntegrationTests(_EnvFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.board_dir = self.root / "board_data"
        self.board_dir.mkdir()
        b_settings = board_fixture.config.validate(
            board_fixture.config.load(env={"LYRA_DATA_DIR": str(self.board_dir), "LYRA_PORT": "0"})
        )
        self.board_clock = board_fixture.Clock()
        self.app = board_fixture.Lyra(b_settings, clock=self.board_clock)
        self.app.init_admin("owner", board_fixture.PASSWORD, display_name="Owner")
        self.server_inst = board_fixture.LyraHTTPServer(self.app)
        b_settings.port = self.server_inst.server_address[1]
        threading.Thread(target=self.server_inst.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        self.addCleanup(self.app.db.close)
        self.addCleanup(self.server_inst.server_close)
        self.addCleanup(self.server_inst.shutdown)
        self.addCleanup(self.app.stop)
        self.board_base = f"http://127.0.0.1:{b_settings.port}"
        self.owner_client = board_fixture.Client(self.board_base)
        status, _ = self.owner_client.call(
            "POST", "/api/v1/auth/login", {"username": "owner", "password": board_fixture.PASSWORD}
        )
        self.assertEqual(status, 200)
        self.definition["server"] = self.board_base
        self.definition["permission_policy"] = "workspace_write"
        self.definition["providers"]["local"].update(
            local_pool={"label": "Qwen4 Test", "engine": "llama.cpp", "context_tokens": 1000}
        )
        self.definition["sessions"][0].update(auto_compact_pct=75, auto_compact_min_turns=1)
        self.save_config()

        st_inv, inv = self.owner_client.call(
            "POST", "/api/v1/admin/invites", {"display_name": "Qwen Test", "handle": "qwen-test"}
        )
        self.assertEqual(st_inv, 200, inv)
        from legatuslib import session as sess_mod
        self.pid = sess_mod.join(config.load()[1]["qwen-test"], inv["code"])
        st_proj, proj = self.owner_client.call(
            "POST", "/api/v1/projects", {"name": "Task169", "pm_principal_id": self.pid, "member_ids": [self.pid]}
        )
        self.assertEqual(st_proj, 200, proj)
        self.conv_id = proj["project"]["conversation_id"]

    def test_end_to_end_session_turn_persistence_and_auto_compaction(self):
        (self.workspace / "target.txt").write_text("alpha\nbeta\n", encoding="utf-8")

        def send_msg(text):
            st, body = self.owner_client.call("POST", f"/api/v1/conversations/{self.conv_id}/messages", {"body": text})
            self.assertEqual(st, 200)
            return body["message"]["id"]

        mid1 = send_msg("Edit target.txt then finish")
        # Turn 1 hits >= 75% of 1000 n_ctx (900/1000 = 90%) so auto-compaction fires at idle check-in.
        self.server.props = {"default_generation_settings": {"n_ctx": 1000}, "model_alias": "qwen4-35b-a3b", "build_info": "b13002"}
        self.server.push(
            {
                "tool_calls": [
                    {"id": "e1", "name": "edit_file", "arguments": {"path": "target.txt", "old_string": "beta", "new_string": "gamma"}}
                ],
                "usage": {"prompt_tokens": 300, "completion_tokens": 50},
            },
            {
                "content": "Edited target.txt successfully.",
                "usage": {"prompt_tokens": 800, "completion_tokens": 100},
            },
            {
                "content": "Compacted summary: target.txt updated beta->gamma.",
                "usage": {"prompt_tokens": 120, "completion_tokens": 20},
            },
        )
        cfg = config.load()[1]["qwen-test"]

        async def run_once_worker():
            stop = asyncio.Event()
            worker = Session(cfg, stop, local_pool_cache=LocalPoolCache())
            ok = await asyncio.wait_for(worker.run(once=True), 15)
            self.assertTrue(ok)
            return worker

        worker = asyncio.run(run_once_worker())
        self.assertEqual((self.workspace / "target.txt").read_text(encoding="utf-8"), "alpha\ngamma\n")
        self.assertTrue((worker.directory / "openai-local-session.json").exists())
        self.assertTrue((worker.directory / "openai-local-history.json").exists())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.lstat(worker.directory / "openai-local-history.json").st_mode), 0o600)

        hist = json.loads((worker.directory / "openai-local-history.json").read_text(encoding="utf-8"))
        self.assertEqual(hist["version"], 1)
        self.assertEqual(hist["summary"], "Compacted summary: target.txt updated beta->gamma.")
        sess_meta = json.loads((worker.directory / "openai-local-session.json").read_text(encoding="utf-8"))
        self.assertEqual(sess_meta["id"], hist["session_id"])
        self.assertNotIn("messages", sess_meta)
        self.assertIsNotNone(sess_meta["compaction"]["last"])
        self.assertEqual(sess_meta["introduction_version"], 0)

        # Turn 2 resumes the compacted session and re-introduces Lyra identity cleanly.
        self.server.clear_requests()
        mid2 = send_msg("What did we edit?")
        self.server.push({"content": "Updated beta to gamma.", "usage": {"prompt_tokens": 220, "completion_tokens": 10}})
        worker2 = asyncio.run(run_once_worker())
        self.assertEqual(worker2.adapter.session_id, hist["session_id"])

        posts = [r["body"] for r in self.server.requests if r["method"] == "POST"]
        self.assertEqual(len(posts), 1)
        last_user = next(m["content"] for m in reversed(posts[0]["messages"]) if m["role"] == "user")
        self.assertIn("Lyra session identity:", last_user)
        self.assertIn("Compacted summary: target.txt updated beta->gamma.", posts[0]["messages"][0]["content"])

        _, conv = self.owner_client.call("GET", f"/api/v1/conversations/{self.conv_id}/messages")
        replies = {m["reply_to"]["id"]: m["body"] for m in conv["messages"] if m.get("reply_to")}
        self.assertEqual(replies.get(mid1), "Edited target.txt successfully.")
        self.assertEqual(replies.get(mid2), "Updated beta to gamma.")


if __name__ == "__main__":
    unittest.main()
