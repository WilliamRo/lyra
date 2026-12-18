import asyncio
from contextlib import redirect_stdout
from http.client import HTTPResponse, IncompleteRead
from io import BytesIO, StringIO
import json
import os
from pathlib import Path, PurePosixPath
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[2] / "server" / "tests"))
import test_server as fixture
from legatuslib import attachments, config, host
from legatuslib.acp import AcpSession
from legatuslib.connector import LyraError, model_adapter, store
from legatuslib.events import CANCEL_REPLIES, Summary, ThoughtHeadline, guest_denial, normalize
from legatuslib.models import ModelChoices
from legatuslib.jsonrpc import TransportError
from legatuslib.session import INTRODUCTION_VERSION, NO_TEXT, REPLY_ATTEMPTS, RESTARTED, Session, TRUNCATED


class Isolated:
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        self.cfg = self.root / "host.json"
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.script = self.root / "script.json"
        self.trace = self.root / "trace.jsonl"
        self.fake([{"update": {"sessionUpdate": "tool_call", "toolCallId": "one", "kind": "read",
                               "title": "RAW_TITLE", "rawOutput": "RAW_CONTENT",
                               "locations": [{"path": "sample.txt"}]}},
                   {"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": "hello world"}}}])
        git_config = self.root / "empty.gitconfig"
        git_config.touch()
        env = patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(git_config), "GIT_CONFIG_COUNT": "0",
            "LYRA_LEGATUS_STATE_DIR": str(self.state), "LYRA_LINK_STATE_DIR": str(self.state / "sessions"),
            "LYRA_LEGATUS_CONFIG": str(self.cfg)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GIT_CONFIG_PARAMETERS", None)
        os.environ.pop("GIT_CONFIG", None)
        self.definition = {"server": getattr(self, "base", "http://127.0.0.1"), "providers": {"agy": {
            "command": [sys.executable, "-B", str(SCRIPTS / "fake_acp_agent.py"), "--script", str(self.script), "--trace", str(self.trace)],
            "profile_dir": str(self.root / "unused-profile")}}, "workspaces": [str(self.workspace)],
            "sessions": [{"handle": "agy-test", "provider": "agy", "workspace": str(self.workspace)}]}
        self.save_config()

    def fake(self, steps, **options):
        self.script.write_text(json.dumps(dict(steps=steps, **options)), encoding="utf-8")

    def save_config(self):
        store.atomic_write_bytes(self.cfg, json.dumps(self.definition).encode(), private_acl=True)

    def cli(self, *args, stdin=None, check=True):
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / "legatus.py"), *args], input=stdin,
                                text=True, capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result


class UnitTests(Isolated, unittest.TestCase):
    def test_read_permission_attestation_is_a_provider_boolean(self):
        self.assertIs(config.load()[1]["agy-test"]["enforces_read_permission"], False)
        provider = self.definition["providers"]["agy"]
        for value in (False, True, "true", 1, None):
            with self.subTest(value=value):
                provider["enforces_read_permission"] = value
                self.save_config()
                if type(value) is bool:
                    self.assertIs(config.load()[1]["agy-test"]["enforces_read_permission"], value)
                else:
                    with self.assertRaisesRegex(ValueError, "enforces_read_permission"):
                        config.load()

    def test_program_names_default_on_with_host_and_session_overrides(self):
        self.assertTrue(config.load()[1]["agy-test"]["show_program_names"])
        self.definition["show_program_names"] = False
        self.save_config()
        self.assertFalse(config.load()[1]["agy-test"]["show_program_names"])
        self.definition["sessions"][0]["show_program_names"] = True
        self.save_config()
        self.assertTrue(config.load()[1]["agy-test"]["show_program_names"])
        self.definition["sessions"][0]["show_program_names"] = "false"
        self.save_config()
        with self.assertRaisesRegex(ValueError, "show_program_names"):
            config.load()

    def test_model_choices_keep_plain_ids_and_group_the_bare_variant(self):
        choices = ModelChoices([{"modelId": raw, "name": name} for raw, name in
                               (("auto", "Neon"), ("max", "Neon (max)"), ("hi", "Neon (XHIGH)"),
                                ("plain", "Orchestrator (Neon)"))])
        neon, plain = choices.catalog("plain")
        self.assertEqual((neon["id"], neon["efforts"], neon["default_effort"]), ("Neon", ["XHigh", "Max"], None))
        self.assertEqual((plain["id"], plain["label"], plain["efforts"]), ("plain", "Orchestrator (Neon)", []))
        self.assertEqual(choices.resolve("Neon", None, "plain"), "auto")
        self.assertEqual(choices.resolve(None, "Max", "hi"), "max")
        self.assertIsNone(choices.resolve("plain", "High", "hi"))
        self.assertEqual(choices.mode, "set_model")
        self.assertEqual(choices.target_id("hi"), "hi")
        self.assertEqual(choices.resolve_steps("Neon", None, "plain"), ("auto", [], ("Neon", None)))

    def test_model_choices_preserve_standalone_ids_across_name_collisions(self):
        entries = [{"modelId": raw, "name": label} for raw, label in (
            ("n-high", "Neon (High)"), ("Neon", "Classic"), ("Classic", "Compact"))]
        def check(order):
            choices = ModelChoices(order)
            rows = {m["label"]: m["id"] for m in choices.catalog("n-high")}
            self.assertEqual(set(rows), {"Neon", "Classic", "Compact"})
            self.assertEqual((rows["Neon"], rows["Compact"]), ("Neon", "Classic"))
            for raw, label in (("Neon", "Classic"), ("Classic", "Compact")):
                self.assertEqual(choices.selection(raw), (rows[label], None))
                self.assertEqual(choices.resolve(rows[label], None, "n-high"), raw)
            return rows

        self.assertEqual(check(entries), check(reversed(entries)))

    def test_reserved_profile_env_rejected_at_config_load(self):
        provider = self.definition["providers"]["agy"]
        provider.update(profile_arg=None, quota_cmd=["unused-quota-command"])
        for name in ("grok_session_id", "Grok_Agent", "LYRA_LEGATUS_STATE_DIR",
                     "lyra_legatus_config", "Lyra_Link_State_Dir"):
            with self.subTest(profile_env=name):
                provider["profile_env"] = name
                self.save_config()
                with self.assertRaisesRegex(ValueError, "profile_env.*reserved"):
                    config.load()

    def test_structured_catalog_distinguishes_removed_and_unreported_effort(self):
        model = {"id": "model", "category": "model", "type": "select",
                 "currentValue": "beta", "options": [{"value": "beta"}]}
        effort = {"id": "effort", "category": "thought_level", "type": "select",
                  "currentValue": "low", "options": [{"value": "low"}]}
        choices = ModelChoices([], [model, effort])
        self.assertTrue(choices.confirms_absence({}, [model, effort], "missing", "High"))
        self.assertTrue(choices.confirms_absence({}, [model, effort], "beta", "High"))
        self.assertFalse(choices.confirms_absence({}, [model], "beta", "High"))
        self.assertFalse(choices.confirms_absence({"partial": True}, [model, effort], "missing", "High"))

    def test_grok_provider_defaults_profile_tokens_and_structured_models(self):
        self.assertEqual(config.DEFAULT_LYRA_PROVIDERS["agy"], "google")
        self.assertEqual(config.DEFAULT_LYRA_PROVIDERS["google"], "google")
        self.assertEqual(config.DEFAULT_LYRA_PROVIDERS["anthropic"], "anthropic")
        self.assertEqual(config.DEFAULT_LYRA_PROVIDERS["openai"], "openai")
        self.assertEqual(config.DEFAULT_LYRA_PROVIDERS["grok"], "xai")
        self.assertEqual(config.DEFAULT_LYRA_PROVIDERS["xai"], "xai")
        agy = config.load()[1]["agy-test"]
        self.assertEqual((agy["lyra_provider"], agy["profile_arg"], agy["profile_env"]),
                         ("google", "--gemini-dir", None))

        self.definition["providers"]["grok"] = {}
        self.definition["sessions"][0]["provider"] = "grok"
        self.save_config()
        cfg = config.load()[1]["agy-test"]
        self.assertEqual((cfg["provider"], cfg["lyra_provider"], cfg["profile_arg"], cfg["profile_env"]),
                         ("grok", "xai", None, "GROK_HOME"))
        self.assertEqual(cfg["argv"], [
            "grok", "agent", "--no-leader", "--leader-socket",
            str(self.state / "sessions" / "agy-test" / "leader.sock"), "stdio"])
        self.assertIsNone(cfg["profile_dir"])

        self.definition["providers"]["grok"] = {"command": ["grok", "agent", "stdio"]}
        self.save_config()
        cfg = config.load()[1]["agy-test"]
        self.assertEqual(cfg["argv"], ["grok", "agent", "stdio"])

        self.definition["providers"]["grok"]["lyra_provider"] = "custom"
        self.definition["providers"]["grok"]["profile_arg"] = "--agent-profile"
        self.definition["providers"]["grok"]["profile_env"] = None
        self.save_config()
        cfg = config.load()[1]["agy-test"]
        self.assertEqual((cfg["lyra_provider"], cfg["profile_arg"], cfg["profile_env"]),
                         ("custom", "--agent-profile", None))

        self.definition["providers"]["xai"] = {"command": ["grok", "agent", "stdio"]}
        self.definition["sessions"][0]["provider"] = "xai"
        self.save_config()
        cfg = config.load()[1]["agy-test"]
        self.assertEqual((cfg["lyra_provider"], cfg["profile_arg"], cfg["profile_env"]),
                         ("xai", None, "GROK_HOME"))

        self.definition["providers"]["work-profile"] = {"command": ["agy", "acp"]}
        self.definition["sessions"][0]["provider"] = "work-profile"
        self.save_config()
        cfg = config.load()[1]["agy-test"]
        self.assertIsNone(cfg["lyra_provider"])
        self.assertEqual(cfg["profile_arg"], "--gemini-dir")
        self.assertIsNone(cfg["profile_env"])

        self.definition["sessions"][0]["provider"] = "agy"
        self.definition["providers"]["agy"]["profile_arg"] = None
        self.save_config()
        self.assertIsNone(config.load()[1]["agy-test"]["profile_arg"])
        self.definition["providers"]["agy"]["profile_arg"] = "   "
        self.save_config()
        with self.assertRaisesRegex(ValueError, "profile_arg"):
            config.load()
        self.definition["providers"]["agy"]["profile_arg"] = "--gemini-dir=value"
        self.definition["providers"]["agy"]["profile_env"] = None
        self.save_config()
        loaded = config.load()[1]["agy-test"]
        self.assertEqual(loaded["profile_arg"], "--gemini-dir=value")
        self.assertIsNone(loaded["profile_env"])
        self.definition["providers"]["agy"]["profile_arg"] = None
        for bad in ("", "   ", "bad\nflag", "GROK=HOME", 1):
            self.definition["providers"]["agy"]["profile_env"] = bad
            self.save_config()
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "profile_env"):
                    config.load()

        entries = [
            {"modelId": "grok-4.7", "name": "Grok 4.7", "_meta": {"reasoningEfforts": [
                {"id": "xhigh"}, {"id": "high"}, {"id": "medium"}, {"id": "low"}]}},
            {"modelId": "grok-4.7-build-fast", "name": "Ignored Fast Label", "_meta": {"reasoningEfforts": [
                {"value": "low"}, {"value": "high"}]}},
            {"modelId": "grok-4.6", "name": "Grok 4.6"},
            {"modelId": "grok-4.5", "name": "Grok 4.5", "_meta": {"reasoningEfforts": [
                {"id": "high", "value": "high"}, {"id": "medium"}, {"id": "low"}]}},
        ]
        options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "grok-4.7", "options": [
                {"value": "grok-4.7", "name": "Grok 4.7"},
                {"value": "grok-4.7-build-fast", "name": "Grok 4.7 Fast"},
                {"value": "grok-4.6", "name": "Grok 4.6"},
                {"value": "grok-4.5", "name": "Grok 4.5"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": [{"value": "xhigh", "name": "Extra"}, {"value": "high"}, {"value": "medium"}, {"value": "low"}]},
        ]
        choices = ModelChoices(entries, options)
        self.assertEqual(choices.mode, "config_options")
        rows = {row["id"]: row for row in choices.catalog("ignored")}
        self.assertEqual(rows["grok-4.7"]["label"], "Grok 4.7")
        self.assertEqual(rows["grok-4.7"]["efforts"], ["Low", "Medium", "High", "XHigh"])
        self.assertEqual(rows["grok-4.7"]["default_effort"], "High")
        updated_options = [dict(options[0]), dict(options[1], currentValue="low")]
        updated_rows = {row["id"]: row for row in choices.catalog("ignored", updated_options)}
        self.assertEqual(updated_rows["grok-4.7"]["default_effort"], "Low")
        self.assertEqual(updated_rows["grok-4.5"]["efforts"], ["Low", "Medium", "High"])
        stored = {row["id"]: row["default_effort"] for row in choices.catalog("ignored")}
        self.assertEqual(stored["grok-4.7"], "High")
        self.assertEqual(rows["grok-4.7-build-fast"]["label"], "Grok 4.7 Fast")
        self.assertEqual(rows["grok-4.7-build-fast"]["efforts"], ["Low", "High"])
        self.assertEqual(rows["grok-4.6"]["efforts"], ["Low", "Medium", "High", "XHigh"])
        self.assertEqual(rows["grok-4.5"]["efforts"], ["Low", "Medium", "High"])
        self.assertIsNone(rows["grok-4.5"]["default_effort"])
        self.assertEqual(choices.selection("other"), ("grok-4.7", "High"))
        self.assertEqual(choices.target_id("other"), "grok-4.7:high")
        self.assertEqual(choices.resolve_steps("grok-4.6", "xhigh", "ignored"), (
            "grok-4.6:xhigh",
            [("model", "grok-4.6"), ("reasoning_effort", "xhigh")],
            ("grok-4.6", "XHigh")))
        self.assertEqual(choices.resolve_steps(None, "LOW", "grok-4.7"), (
            "grok-4.7:low", [("reasoning_effort", "low")], ("grok-4.7", "Low")))
        self.assertEqual(choices.resolve_steps("grok-4.7", "High", "grok-4.7")[1], [])
        self.assertIsNone(choices.resolve_steps("grok-4.5", "XHigh", "grok-4.7"))
        self.assertIsNone(choices.resolve_steps("grok-4.5", "xhigh", "grok-4.7"))
        self.assertEqual(choices.resolve("grok-4.6", "low", "grok-4.7"), "grok-4.6:low")
        preserved = choices.resolve_steps("grok-4.6", None, "grok-4.7")
        self.assertEqual(preserved[0], "grok-4.6:high")
        self.assertEqual(preserved[1], [("model", "grok-4.6"), ("reasoning_effort", "high")])
        self.assertEqual(preserved[2], ("grok-4.6", "High"))
        xhigh = [dict(options[0], currentValue="grok-4.7"), dict(options[1], currentValue="xhigh")]
        shifted = choices.resolve_steps("grok-4.5", None, "grok-4.7", xhigh)
        self.assertEqual(shifted[0], "grok-4.5:low")
        self.assertEqual(shifted[1], [("model", "grok-4.5"), ("reasoning_effort", "low")])
        self.assertEqual(shifted[2], ("grok-4.5", "Low"))
        stale = [dict(options[0], currentValue="grok-4.5")]
        kept = choices.resolve_steps("grok-4.7", "xhigh", "grok-4.5", stale)
        self.assertEqual(kept[0], "grok-4.7:xhigh")
        self.assertEqual(kept[1], [("model", "grok-4.7"), ("reasoning_effort", "xhigh")])
        remembered = {row["id"]: row["efforts"] for row in choices.catalog("grok-4.7")}
        self.assertEqual(remembered["grok-4.7"], ["Low", "Medium", "High", "XHigh"])
        self.assertEqual(remembered["grok-4.5"], ["Low", "Medium", "High"])
        self.assertEqual(remembered["grok-4.6"], ["Low", "Medium", "High", "XHigh"])

        bare = [
            {"id": "model", "type": "select", "category": "model", "currentValue": "grok-4.7",
             "options": [{"value": "grok-4.7", "name": "Grok 4.7"}]},
        ]
        empty = ModelChoices([], bare)
        self.assertEqual(empty.mode, "config_options")
        self.assertEqual(empty.target_id(None), "grok-4.7")
        self.assertEqual(empty.resolve_steps("grok-4.7", None, None), ("grok-4.7", [], ("grok-4.7", None)))
        self.assertIsNone(empty.resolve_steps("grok-4.7", "High", None))
        plain = [{"modelId": "grok-4.7", "name": "Grok 4.7"}]
        model_only = [{"id": "model", "category": "model", "type": "select", "currentValue": "grok-4.7",
                       "options": [{"value": "grok-4.7", "name": "Grok 4.7"}]}]
        effort_only = [{"id": "thought_level", "category": "thought_level", "type": "select",
                        "currentValue": "high", "options": [{"value": "high"}]}]
        self.assertEqual(ModelChoices(plain, model_only).mode, "config_options")
        effort_choices = ModelChoices(plain, effort_only)
        self.assertEqual(effort_choices.mode, "set_model")
        self.assertEqual(effort_choices.target_id("grok-4.7"), "grok-4.7")
        self.assertEqual(effort_choices.resolve_steps("grok-4.7", None, "grok-4.7"),
                         ("grok-4.7", [], ("grok-4.7", None)))

        agy_entries = [
            {"modelId": "gemini-4-neon-low", "name": "Gemini 4 Neon (Low)"},
            {"modelId": "gemini-4-neon-medium", "name": "Gemini 4 Neon (Medium)"},
            {"modelId": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
            {"modelId": "gemini-4-neon-xhigh", "name": "Gemini 4 Neon (XHigh)"},
            {"modelId": "gemini-pro-orchestrator-neon", "name": "Orchestrator (Neon)"},
        ]
        agy_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "gemini-4-neon", "options": [
                {"value": "gemini-4-neon", "name": "Gemini 4 Neon"},
                {"value": "gemini-pro-orchestrator-neon", "name": "Orchestrator (Neon)"}]},
            {"id": "thought_level", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": [{"value": "low"}, {"value": "medium"}, {"value": "high"}, {"value": "xhigh"}]},
        ]
        alone = ModelChoices(agy_entries)
        both = ModelChoices(agy_entries, agy_options)
        self.assertEqual(both.mode, "set_model")
        self.assertEqual(both.selection("gemini-4-neon-high"), ("Gemini 4 Neon", "High"))
        self.assertEqual(both.selection("gemini-pro-orchestrator-neon"),
                         ("gemini-pro-orchestrator-neon", None))
        for current in ("gemini-4-neon-high", "gemini-pro-orchestrator-neon"):
            self.assertEqual(both.selection(current), alone.selection(current))
            self.assertEqual(json.dumps(both.catalog(current)), json.dumps(alone.catalog(current)))
            self.assertEqual(both.target_id(current), alone.target_id(current))
        self.assertEqual(both.resolve("Gemini 4 Neon", "XHigh", "gemini-pro-orchestrator-neon"),
                         "gemini-4-neon-xhigh")
        self.assertEqual(both.resolve("Gemini 4 Neon", "XHigh", "gemini-pro-orchestrator-neon"),
                         alone.resolve("Gemini 4 Neon", "XHigh", "gemini-pro-orchestrator-neon"))
        self.assertEqual(ModelChoices(agy_entries, []).mode, "set_model")
        self.assertEqual(ModelChoices(agy_entries, [{"id": "fast", "type": "boolean"}]).mode, "set_model")

    def test_off_effort_qwen_toggle_and_tiered_config_options(self):
        # 1. qwen-code toggleOnly (profile: "qwen-chat-template"): value="none" ("Thinking off") & value="default" ("Thinking on").
        toggle_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "qwen4-35b-a3b",
             "options": [{"value": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "default",
             "options": [
                 {"value": "none", "name": "Thinking off"},
                 {"value": "default", "name": "Thinking on"},
             ]},
        ]
        toggle = ModelChoices([{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}], toggle_options)
        self.assertEqual(toggle.mode, "config_options")
        self.assertEqual(toggle.selection("qwen4-35b-a3b"), ("qwen4-35b-a3b", "On"))
        self.assertEqual(toggle.catalog("qwen4-35b-a3b"), [{
            "id": "qwen4-35b-a3b", "label": "qwen4-35b-a3b", "efforts": ["Off", "On"], "default_effort": "On",
        }])
        self.assertEqual(toggle.target_id("qwen4-35b-a3b"), "qwen4-35b-a3b:default")
        for alias in ("Off", "off", "none", "None", "Thinking off"):
            self.assertEqual(toggle.resolve_steps("qwen4-35b-a3b", alias, "qwen4-35b-a3b"),
                             ("qwen4-35b-a3b:none", [("reasoning_effort", "none")], ("qwen4-35b-a3b", "Off")))
        off_opts = [dict(toggle_options[0]), dict(toggle_options[1], currentValue="none")]
        self.assertEqual(toggle.selection("qwen4-35b-a3b", off_opts), ("qwen4-35b-a3b", "Off"))
        self.assertEqual(toggle.resolve_steps("qwen4-35b-a3b", "On", "qwen4-35b-a3b", off_opts),
                         ("qwen4-35b-a3b:default", [("reasoning_effort", "default")], ("qwen4-35b-a3b", "On")))
        self.assertTrue(toggle.confirms_absence({}, toggle_options, "qwen4-35b-a3b", "High"))

        # 1b. Per-model _meta.reasoningEfforts bare wire IDs retain labels from configOptions ("Thinking on" -> "On").
        meta_binary = ModelChoices([
            {"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b",
             "_meta": {"reasoningEfforts": ["none", "default"]}},
        ], toggle_options)
        self.assertEqual(meta_binary.catalog("qwen4-35b-a3b")[0]["efforts"], ["Off", "On"])
        self.assertEqual(meta_binary.selection("qwen4-35b-a3b"), ("qwen4-35b-a3b", "On"))
        self.assertTrue(meta_binary.confirms_absence(
            {"availableModels": [{"modelId": "qwen4-35b-a3b", "_meta": {"reasoningEfforts": ["none", "default"]}}]},
            toggle_options, "qwen4-35b-a3b", "High",
        ))

        # 2. qwen-code default custom OpenAI config: none + default + low..max; currentValue="default" must not be None.
        tiered_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "qwen4-35b-a3b",
             "options": [
                 {"value": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"},
                 {"value": "qwen4-alt", "name": "qwen4-alt"},
             ]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "default",
             "options": [
                 {"value": "none", "name": "Thinking off"},
                 {"value": "default", "name": "Default"},
                 {"value": "low", "name": "Low"},
                 {"value": "medium", "name": "Medium"},
                 {"value": "high", "name": "High"},
                 {"value": "xhigh", "name": "Extra high"},
                 {"value": "max", "name": "Max"},
             ]},
        ]
        tiered = ModelChoices([
            {"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"},
            {"modelId": "qwen4-alt", "name": "qwen4-alt", "_meta": {"reasoningEfforts": [
                {"value": "none"}, {"value": "low"}, {"value": "high"},
            ]}},
        ], tiered_options)
        rows = {row["id"]: row for row in tiered.catalog("qwen4-35b-a3b")}
        self.assertEqual(rows["qwen4-35b-a3b"]["efforts"], ["Off", "Default", "Low", "Medium", "High", "XHigh", "Max"])
        self.assertEqual(rows["qwen4-35b-a3b"]["default_effort"], "Default")
        self.assertEqual(tiered.selection("qwen4-35b-a3b"), ("qwen4-35b-a3b", "Default"))
        # Model-only switch from unsupported XHigh to model offering [Off, Low, High] picks Low (not Off!).
        xhigh_opts = [dict(tiered_options[0]), dict(tiered_options[1], currentValue="xhigh")]
        self.assertEqual(tiered.resolve_steps("qwen4-alt", None, "qwen4-35b-a3b", xhigh_opts),
                         ("qwen4-alt:low", [("model", "qwen4-alt"), ("reasoning_effort", "low")], ("qwen4-alt", "Low")))
        # Model-only switch from Off preserves Off when the target model also supports Off.
        none_opts = [dict(tiered_options[0]), dict(tiered_options[1], currentValue="none")]
        self.assertEqual(tiered.resolve_steps("qwen4-alt", None, "qwen4-35b-a3b", none_opts),
                         ("qwen4-alt:none", [("model", "qwen4-alt"), ("reasoning_effort", "none")], ("qwen4-alt", "Off")))

        # 3. Grouped ACP select options (SessionConfigSelectGroup) flatten cleanly.
        grouped = ModelChoices([], [
            {"id": "model", "category": "model", "type": "select", "currentValue": "local-qwen",
             "options": [{"group": "local", "name": "Local", "options": [{"value": "local-qwen", "name": "Local Qwen"}]}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "off",
             "options": [{"group": "thinking", "name": "Thinking",
                          "options": [{"value": "off", "name": "Off"}, {"value": "low", "name": "Low"}]}]},
        ])
        self.assertEqual(grouped.selection("local-qwen"), ("local-qwen", "Off"))
        self.assertEqual(grouped.catalog("local-qwen")[0]["efforts"], ["Off", "Low"])

        # 4. Flattened set_model mode accepts (Off)/(None) without splitting (Default) or (Neon).
        flat = ModelChoices([
            {"modelId": "qwen-off", "name": "Qwen 4 (Off)"},
            {"modelId": "qwen-high", "name": "Qwen 4 (High)"},
            {"modelId": "other-default", "name": "Other (Default)"},
            {"modelId": "orch-neon", "name": "Orchestrator (Neon)"},
        ])
        self.assertEqual(flat.mode, "set_model")
        self.assertEqual(flat.selection("qwen-off"), ("Qwen 4", "Off"))
        self.assertEqual(flat.selection("other-default"), ("other-default", None))
        self.assertEqual(flat.selection("orch-neon"), ("orch-neon", None))

    def test_provider_alias_keeps_local_session_identity(self):
        provider = self.definition["providers"].pop("agy")
        self.definition["providers"]["work-profile"] = provider
        self.definition["sessions"][0]["provider"] = "work-profile"
        self.save_config()
        self.assertIsNone(config.load()[1]["agy-test"]["lyra_provider"])
        provider["lyra_provider"] = "openai"
        self.save_config()
        cfg = config.load()[1]["agy-test"]
        self.assertEqual((cfg["provider"], cfg["lyra_provider"]), ("work-profile", "openai"))

    def test_config_boundaries(self):
        _, cfg = config.load()
        self.assertEqual(cfg["agy-test"]["profile_dir"], self.root / "unused-profile")
        self.assertFalse((self.root / "unused-profile").exists())
        self.definition["sessions"][0]["workspace"] = str(self.root)
        self.save_config()
        with self.assertRaisesRegex(ValueError, "outside"):
            config.load()
        if os.name != "nt":
            self.cfg.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "host.json"):
                config.load()

    @unittest.skipIf(os.name == "nt", "POSIX ownership and Unix socket modes")
    def test_unsafe_credential_and_socket_modes(self):
        config.load()
        credentials = store.creds_path("agy-test")
        credentials.write_text("{}", encoding="utf-8")
        credentials.chmod(0o640)
        result = self.cli("run", "--once", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(credentials), result.stderr)
        path = self.state / "control.sock"
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(path))
            path.chmod(0o660)
            with self.assertRaisesRegex(ValueError, "control.sock"):
                host.request(self.state, "stop")

    def test_synced_workspace_keeps_local_state_and_root_boundaries(self):
        dropbox_ws = self.root / "Dropbox" / "hub"
        dropbox_ws.mkdir(parents=True)
        cloud_ws = self.root / "CloudStorage" / "SyncDrive" / "hub"
        cloud_ws.mkdir(parents=True)
        sync_root = self.root / "SyncDrive"
        sync_ws = sync_root / "hub"
        sync_ws.mkdir(parents=True)
        outside_ws = self.root / "Dropbox" / "outside"
        outside_ws.mkdir(parents=True)
        ws_file = self.root / "Dropbox" / "not-a-dir.txt"
        ws_file.write_text("x", encoding="utf-8")
        claude_profile = config.private_directory(self.root / "claude-profile")

        providers = {
            "acp": {"kind": "acp", "command": [sys.executable, "-B", str(SCRIPTS / "fake_acp_agent.py")]},
            "codex": {"kind": "codex", "command": [sys.executable, "app-server"]},
            "claude": {"kind": "claude", "command": [sys.executable], "profile_dir": str(claude_profile)},
            "openai_local": {"kind": "openai_local", "base_url": "http://127.0.0.1:18080/v1"},
        }
        with patch.dict(os.environ, {"OneDrive": str(sync_root)}):
            for ws in (dropbox_ws, cloud_ws, sync_ws):
                self.assertEqual(config.workspace_path(ws), ws.resolve())
            for kind, prov in providers.items():
                for ws in (dropbox_ws, cloud_ws, sync_ws):
                    doc = {
                        "server": self.definition["server"],
                        "providers": {kind: prov},
                        "workspaces": [str(ws.parent)],
                        "sessions": [{"handle": f"{kind}-sync", "provider": kind, "workspace": str(ws)}],
                    }
                    self.definition = doc
                    self.save_config()
                    state, rows = config.load()
                    self.assertEqual(state, self.state)
                    self.assertEqual(rows[f"{kind}-sync"]["workspace"], ws.resolve())
                    bad_shared = json.loads(json.dumps(doc))
                    bad_shared["sessions"][0]["shared_workspace"] = True
                    with self.assertRaisesRegex(ValueError, "shared_workspace"):
                        config.validate(bad_shared)

            outside_doc = {
                "server": self.definition["server"],
                "providers": {"acp": providers["acp"]},
                "workspaces": [str(dropbox_ws)],
                "sessions": [{"handle": "acp-sync", "provider": "acp", "workspace": str(outside_ws)}],
            }
            with self.assertRaisesRegex(ValueError, "outside"):
                config.validate(outside_doc)

            parent_root_doc = json.loads(json.dumps(outside_doc))
            parent_root_doc["workspaces"] = [str(dropbox_ws.parent)]
            parent_root_doc["sessions"][0]["workspace"] = str(ws_file)
            with self.assertRaisesRegex(ValueError, "outside"):
                config.validate(parent_root_doc)

            parent_root_doc["sessions"][0]["workspace"] = str(dropbox_ws / "missing")
            with self.assertRaises(FileNotFoundError):
                config.validate(parent_root_doc)

    def test_synced_state_settings_and_profiles_remain_refused(self):
        dropbox_dir = self.root / "Dropbox"
        dropbox_dir.mkdir(parents=True)
        cloud_dir = self.root / "CloudStorage" / "SyncDrive"
        cloud_dir.mkdir(parents=True)
        sync_root = self.root / "SyncDrive"
        sync_sub = sync_root / "sub"
        sync_sub.mkdir(parents=True)

        with patch.dict(os.environ, {"OneDrive": str(sync_root)}):
            for synced in (dropbox_dir, cloud_dir, sync_sub):
                with patch.dict(os.environ, {"LYRA_LEGATUS_STATE_DIR": str(synced / "state")}):
                    with self.assertRaisesRegex(ValueError, "synced"):
                        config.state_dir()
                with patch.dict(os.environ, {"LYRA_LEGATUS_CONFIG": str(synced / "host.json")}):
                    with self.assertRaisesRegex(ValueError, "synced"):
                        config.config_path()
                prof_doc = json.loads(json.dumps(self.definition))
                prof_doc["providers"]["agy"]["profile_dir"] = str(synced / "profile")
                with self.assertRaisesRegex(ValueError, "synced"):
                    config.validate(prof_doc)
                sess_prof_doc = json.loads(json.dumps(self.definition))
                sess_prof_doc["sessions"][0]["profile_dir"] = str(synced / "session-profile")
                with self.assertRaisesRegex(ValueError, "synced"):
                    config.validate(sess_prof_doc)
                for key in ("additional_dirs", "extra_dirs"):
                    extra_doc = json.loads(json.dumps(self.definition))
                    extra_doc["sessions"][0][key] = [str(synced / "extra")]
                    with self.assertRaisesRegex(ValueError, "synced"):
                        config.validate(extra_doc)
                perm_doc = json.loads(json.dumps(self.definition))
                perm_doc["sessions"][0]["permissions"] = {"additionalDirectories": [str(synced / "extra")]}
                with self.assertRaisesRegex(ValueError, "synced"):
                    config.validate(perm_doc)

            synced_home = dropbox_dir / "home"
            synced_home.mkdir()
            with patch.dict(os.environ, {"HOME": str(synced_home), "USERPROFILE": str(synced_home)}):
                result = self.cli("add", "default-synced", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("synced", result.stderr)

    def test_is_synced_path_and_local_path_heuristics(self):
        dropbox_ws = self.root / "Dropbox" / "hub"
        dropbox_team_ws = self.root / "Dropbox-Team" / "hub"
        cloud_ws = self.root / "CloudStorage" / "MyDrive" / "hub"
        gdrive_ws = self.root / "Google Drive" / "hub"
        gdrive_compact = self.root / "GoogleDrive" / "hub"
        icloud_ws = self.root / "iCloud Drive" / "hub"
        icloud_compact = self.root / "iCloudDrive" / "hub"
        mobile_ws = self.root / "Mobile Documents" / "hub"
        local_ws = self.root / "local-projects" / "repo"
        od_root = self.root / "CustomSyncRoot"
        od_ws = od_root / "team"
        for p in (
            dropbox_ws, dropbox_team_ws, cloud_ws, gdrive_ws, gdrive_compact,
            icloud_ws, icloud_compact, mobile_ws, local_ws, od_ws,
        ):
            p.mkdir(parents=True)

        self.assertFalse(config.is_synced_path(local_ws))
        self.assertFalse(config.is_synced_path(self.workspace))
        self.assertEqual(config.local_path(local_ws), local_ws.resolve())

        for p in (dropbox_ws, dropbox_team_ws, cloud_ws, gdrive_ws, gdrive_compact, icloud_ws, icloud_compact, mobile_ws):
            self.assertTrue(config.is_synced_path(p), p)
            with self.assertRaisesRegex(ValueError, "non-synced directory"):
                config.local_path(p)

        sym_ws = self.root / "symlink-into-dropbox"
        try:
            sym_ws.symlink_to(dropbox_ws, target_is_directory=True)
        except OSError:
            sym_ws = None
        if sym_ws is not None:
            self.assertTrue(config.is_synced_path(sym_ws))

        for env_key in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
            with patch.dict(os.environ, {env_key: str(od_root)}):
                self.assertTrue(config.is_synced_path(od_ws), env_key)
                self.assertFalse(config.is_synced_path(local_ws), env_key)
                with self.assertRaisesRegex(ValueError, "synced host directory"):
                    config.local_path(od_ws)

    def test_synced_workspace_adapter_attachments_dir_and_restart_provider(self):
        from legatuslib import claude, openai_local, probe, session as session_mod

        dropbox_ws = self.root / "Dropbox" / "hub"
        local_ws = self.root / "local-repo"
        dropbox_ws.mkdir(parents=True)
        local_ws.mkdir(parents=True)
        claude_profile = config.private_directory(self.root / "claude-prof")

        providers = {
            "acp": {"kind": "acp", "command": [sys.executable, "-B", str(SCRIPTS / "fake_acp_agent.py")]},
            "codex": {"kind": "codex", "command": [sys.executable, "app-server"]},
            "claude": {"kind": "claude", "command": [sys.executable], "profile_dir": str(claude_profile)},
            "openai_local": {"kind": "openai_local", "base_url": "http://127.0.0.1:18080/v1"},
        }
        self.definition = {
            "server": self.definition["server"],
            "providers": providers,
            "workspaces": [str(self.root / "Dropbox"), str(local_ws)],
            "sessions": [
                {"handle": f"{kind}-s", "provider": kind, "workspace": str(dropbox_ws)}
                for kind in providers
            ],
        }
        self.save_config()
        _, rows = config.load()

        for handle, row in rows.items():
            hdir = store.hdir(handle)
            store.atomic_write_bytes(
                store.creds_path(handle),
                json.dumps({"server": self.definition["server"], "token": "tok"}).encode(),
                private_acl=True,
            )

            async def check_kind():
                worker = Session(row, asyncio.Event())
                try:
                    self.assertEqual(worker._attachment_state_dir(), worker.directory)
                    if isinstance(worker.adapter, (claude.ClaudeSession, openai_local.OpenAILocalSession)):
                        self.assertEqual(worker.adapter.attachments_dir, hdir / "attachments")

                    # Flip workspace from synced -> local on restart_provider()
                    for s in self.definition["sessions"]:
                        if s["handle"] == handle:
                            s["workspace"] = str(local_ws)
                    self.save_config()
                    await worker.restart_provider()
                    self.assertIsNone(worker._attachment_state_dir())
                    if isinstance(worker.adapter, (claude.ClaudeSession, openai_local.OpenAILocalSession)):
                        self.assertIsNone(worker.adapter.attachments_dir)

                    # Flip workspace from local -> synced on restart_provider()
                    for s in self.definition["sessions"]:
                        if s["handle"] == handle:
                            s["workspace"] = str(dropbox_ws)
                    self.save_config()
                    await worker.restart_provider()
                    self.assertEqual(worker._attachment_state_dir(), worker.directory)
                    if isinstance(worker.adapter, (claude.ClaudeSession, openai_local.OpenAILocalSession)):
                        self.assertEqual(worker.adapter.attachments_dir, hdir / "attachments")
                finally:
                    if worker._owns_heartbeat_executor and worker._heartbeat_executor is not None:
                        worker._heartbeat_executor.shutdown(wait=False)
            asyncio.run(check_kind())

        # probe.exercise forwards attachments_dir to Claude/OpenAILocal when configured workspace is synced.
        seen_probe_att = []

        class _StubAdapter:
            def __init__(self, *args, attachments_dir=None, **kwargs):
                seen_probe_att.append(attachments_dir)
                self.probe_observer = None
                self.version = "stub"

            async def open(self, *args, **kwargs):
                return "stub-sid"

            async def close(self):
                return None

        for target_cls, row_key in ((claude.ClaudeSession, "claude-s"), (openai_local.OpenAILocalSession, "openai_local-s")):
            seen_probe_att.clear()
            target_patch = (
                patch.object(claude, "ClaudeSession", _StubAdapter)
                if target_cls is claude.ClaudeSession
                else patch.object(openai_local, "OpenAILocalSession", _StubAdapter)
            )
            mod_patch = (
                patch.multiple(claude, validate_profile_settings=lambda *a, **k: None,
                               check_managed_settings=lambda *a, **k: None,
                               verify_claude_auth=lambda *a, **k: None)
                if target_cls is claude.ClaudeSession
                else patch.object(probe, "capabilities", return_value=probe.capabilities(rows[row_key]))
            )
            with target_patch, mod_patch, patch.object(session_mod, "adapter_class", return_value=_StubAdapter):
                try:
                    with redirect_stdout(StringIO()):
                        asyncio.run(probe.exercise(self.state, dict(rows[row_key], workspace=dropbox_ws), timeout=2))
                except Exception:
                    pass
                self.assertEqual(len(seen_probe_att), 1)
                self.assertIsNotNone(seen_probe_att[0])
                self.assertEqual(Path(seen_probe_att[0]).name, "attachments")

                seen_probe_att.clear()
                try:
                    with redirect_stdout(StringIO()):
                        asyncio.run(probe.exercise(self.state, dict(rows[row_key], workspace=local_ws), timeout=2))
                except Exception:
                    pass
                self.assertEqual(seen_probe_att, [None])


class Loopback(Isolated, fixture.ServerCase):
    def setUp(self):
        super().setUp()
        self.progress_bullet_tag = False
        original_checkin = self.app.checkin

        def checkin(*args, **kwargs):
            reply = original_checkin(*args, **kwargs)
            if self.progress_bullet_tag is None:
                reply.pop("progress_bullet_tag", None)
            else:
                reply["progress_bullet_tag"] = self.progress_bullet_tag
            return reply

        capability = patch.object(self.app, "checkin", checkin)
        capability.start()
        self.addCleanup(capability.stop)
        self.h = "test-" + self._testMethodName.split("_")[1]
        self.definition["sessions"][0]["handle"] = self.h
        self.save_config()
        self.owner_client = self.owner()
        status, invite = self.owner_client.call("POST", "/api/v1/admin/invites", {"handle": self.h})
        self.assertEqual(status, 200, invite)
        self.join_stdout = self.cli("join", self.h, "--invite", "-", stdin=invite["code"]+"\n").stdout
        creds = store.read_json(store.creds_path(self.h))
        if os.name != "nt":
            self.assertEqual(store.creds_path(self.h).stat().st_mode & 0o777, 0o600)
        self.agent_client = fixture.Client(self.base, origin=None)
        self.agent_client.token = creds["token"]
        _, me = self.agent_client.call("GET", "/api/v1/me")
        self.pid = me["principal"]["id"]

    def test_join_and_offline_status_show_principal_id(self):
        path = store.creds_path(self.h)
        creds = store.read_json(path)
        self.assertEqual(creds["principal_id"], self.pid)
        self.assertIn(f"principal_id={self.pid}", self.join_stdout)
        self.assertNotIn(creds["token"], self.join_stdout)
        def status_id():
            header, row = self.cli("status").stdout.strip().splitlines()
            return dict(zip(header.split("\t"), row.split("\t")))["PRINCIPAL_ID"]
        self.assertEqual(status_id(), str(self.pid))
        del creds["principal_id"]
        store.atomic_write_bytes(path, json.dumps(creds).encode(), private_acl=True)
        self.assertEqual(status_id(), "-")
        self.cli("run", "--once")
        self.assertEqual(status_id(), str(self.pid))
        self.assertEqual(store.read_json(path), dict(creds, principal_id=self.pid))
        config.check_private(path)

    def send(self, body):
        st, data = self.owner_client.call("POST", "/api/v1/messages", {"to": self.pid, "body": body})
        self.assertEqual(st, 200, data)
        return data["message"]

    def answers(self, msg):
        _, page = self.owner_client.call("GET", f"/api/v1/conversations/{msg['conversation_id']}/messages")
        return [m["body"] for m in page["messages"] if (m.get("reply_to") or {}).get("id") == msg["id"]]

    def prompt_count(self):
        entries = self.trace.read_text(encoding="utf-8").splitlines()
        return sum(json.loads(line).get("method") == "session/prompt" for line in entries)

    def wait_for(self, predicate, timeout=15):
        end = time.monotonic()+timeout
        while time.monotonic()<end:
            value = predicate()
            if value:
                return value
            time.sleep(0.05)
        self.fail("timed out awaiting loopback state")

    def test_recovery_interrupted_handoff(self):
        msg = self.send("ambiguous delivery")
        got = self.claim(self.agent_client, wait=0)
        store.ledger_set(self.h, msg["id"], state="handing", lease_id=got["lease_id"])
        self.cli("run", "--once")
        self.cli("run", "--once")
        self.assertEqual(self.answers(msg), [RESTARTED])
        self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")

    def test_deny_all_blocks_unattested_provider_before_prompt(self):
        refusal = "Stopped: guest messages cannot run tools here. Ask again without that step."

        async def verify(kind, host_policy, attested, blocked):
            self.definition["permission_policy"] = host_policy
            provider = self.definition["providers"]["agy"]
            if attested is None:
                provider.pop("enforces_read_permission", None)
            else:
                provider["enforces_read_permission"] = attested
            self.save_config()
            original = self.send("Hello")
            mid = original["id"]
            claim = self.claim(self.agent_client, wait=0)
            message = claim["message"]
            message["sender"] = dict(message["sender"], kind=kind)
            worker = self.session()
            if not blocked or attested:
                await worker.connect()
            try:
                worker.client.progress(mid, "working")
                with patch.object(worker.adapter, "prompt", wraps=worker.adapter.prompt) as prompt, \
                        patch.object(worker.client, "progress", wraps=worker.client.progress) as progress:
                    await worker.handle_claim(message, claim["lease_id"])
                    self.assertEqual(prompt.await_count, 0 if blocked else 1)
                    if blocked:
                        progress.assert_any_call(mid, "done")
                self.assertEqual(self.answers(original),
                                 ([] if kind == "guest" else [refusal]) if blocked else ["hello world"])
                self.assertEqual(self.app.message_view(mid)["reactions"], [])
                rec = store.ledger_get(self.h, mid)
                self.assertEqual(rec["state"], "acked")
                if blocked and kind == "guest":
                    self.assertEqual(rec["outcome"], "guest_denied")
                self.assertEqual(self.app.message_view(mid)["state"], "delivered")
                self.assertIsNone(self.app.message_view(mid)["progress"])
            finally:
                await worker.adapter.close()

        for case in (("guest", "allow_all", None, True), ("owner", "deny_all", False, True),
                     ("owner", "read_only", None, False), ("owner", "allow_all", False, False),
                     ("guest", "allow_all", True, True)):
            with self.subTest(case=case):
                asyncio.run(verify(*case))

    def test_blocked_turn_recovers_progress_without_a_second_reply(self):
        self.definition["permission_policy"] = "deny_all"
        self.save_config()
        original = self.send("Hello")
        mid = original["id"]
        claim = self.claim(self.agent_client, wait=0)

        async def verify():
            worker = self.session()
            with patch.object(worker.client, "progress", side_effect=LyraError(503, "unavailable")):
                with self.assertRaises(LyraError):
                    await worker.handle_claim(claim["message"], claim["lease_id"])
            self.assertTrue(store.ledger_get(self.h, mid)["progress_done_pending"])
            replacement = self.session()
            with patch.object(replacement.client, "progress", wraps=replacement.client.progress) as progress:
                replacement.recover()
                progress.assert_called_once_with(str(mid), "done")

        asyncio.run(verify())
        self.assertEqual(len(self.answers(original)), 1)
        self.assertFalse(store.ledger_get(self.h, mid)["progress_done_pending"])
        self.assertEqual(self.app.message_view(mid)["reactions"], [])

    def test_exhausted_handing_lease_posts_one_notice_after_ack_outage(self):
        msg = self.send("last attempt, ack unavailable")
        mid = msg["id"]
        for attempt in range(1, self.settings.max_attempts):
            self.assertEqual(self.claim(self.agent_client)["attempt"], attempt)
            self.clock.advance(self.settings.lease_sec + 1)

        outage = fixture.web.ApiError(503, "unavailable", "ack not accepted")
        with patch.object(self.app, "ack", side_effect=outage) as ack:
            self.assertNotEqual(self.cli("run", "--once", check=False).returncode, 0)
        ack.assert_called_once()
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["lease_id"]), ("handing", ack.call_args.args[1]))
        self.assertEqual(self.app.message_view(mid)["attempts"], self.settings.max_attempts)
        self.clock.advance(self.settings.lease_sec + 1)
        self.assertIsNone(self.claim(self.agent_client)["message"])
        final = self.app.message_view(mid)
        self.assertEqual((final["state"], final["state_reason"]), ("failed", "delivery attempts exhausted"))
        self.assertEqual(self.answers(msg), [])

        for _ in range(2):
            self.cli("run", "--once")
            self.assertEqual(self.answers(msg), [RESTARTED])
            self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
        self.assertEqual(self.prompt_count(), 0)

    def test_stale_handing_lease_yields_to_the_active_attempt(self):
        msg = self.send("newer attempt still active")
        mid = msg["id"]
        old = self.claim(self.agent_client)
        store.ledger_set(self.h, mid, state="handing", lease_id=old["lease_id"])
        self.clock.advance(self.settings.lease_sec + 1)

        async def verify():
            restarting = self.session()
            active = self.session()
            claim = active.client.claim

            def claim_during_restart(**kwargs):
                newer = claim(**kwargs)
                self.assertEqual((newer["message"]["id"], newer["attempt"]), (mid, 2))
                self.assertNotEqual(newer["lease_id"], old["lease_id"])
                # Recover the old ledger while the new lease is outstanding.
                restarting.recover()
                self.assertEqual(store.ledger_get(self.h, mid)["state"], "superseded")
                self.assertEqual(self.answers(msg), [])
                return newer

            await active.connect()
            try:
                with patch.object(active.client, "claim", side_effect=claim_during_restart):
                    self.assertTrue(await active.step(once=True))
            finally:
                await active.adapter.close()

        asyncio.run(verify())
        self.cli("run", "--once")
        self.assertEqual(self.answers(msg), ["hello world"])
        self.assertEqual(self.prompt_count(), 1)
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
        self.assertEqual(self.app.message_view(mid)["attempts"], 2)

    def test_closed_handing_lease_records_permanent_notice_failure(self):
        msg = self.send("closed lease")
        mid = msg["id"]
        lease = self.claim(self.agent_client)["lease_id"]
        status, _ = self.agent_client.call("POST", f"/api/v1/deliveries/{lease}/failed", {})
        self.assertEqual(status, 200)
        store.ledger_set(self.h, mid, state="handing", lease_id=lease)

        conflict = fixture.web.ApiError(409, "unknown_conflict", "retry recovery later")
        with patch.object(self.app, "ack", side_effect=conflict):
            self.assertNotEqual(self.cli("run", "--once", check=False).returncode, 0)
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "handing")
        self.assertEqual(self.answers(msg), [])

        rejected = fixture.web.ApiError(404, "no_message", "cannot reply")
        with patch.object(self.app, "reply", side_effect=rejected) as reply:
            self.assertNotEqual(self.cli("run", "--once", check=False).returncode, 0)
            self.cli("run", "--once")
        reply.assert_called_once()
        self.assertEqual(reply.call_args.args[2], RESTARTED)
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["reply_error"]), ("reply_failed", "no_message"))
        self.assertEqual(self.prompt_count(), 0)

    def test_stop_after_ack_replies_before_restart(self):
        msg = self.send("last delivery attempt")
        mid = msg["id"]
        for attempt in range(1, self.settings.max_attempts):
            self.assertEqual(self.claim(self.agent_client)["attempt"], attempt)
            self.clock.advance(self.settings.lease_sec + 1)

        checkin = self.app.checkin
        checkin_failed = threading.Event()
        def fail_after_last_claim(*args, **kwargs):
            if self.app.message_view(mid)["attempts"] == self.settings.max_attempts:
                checkin_failed.set()
                raise fixture.web.ApiError(503, "unavailable", "post-claim check-in unavailable")
            return checkin(*args, **kwargs)

        self.definition["drain_seconds"] = 1
        self.save_config()
        with patch.object(self.app, "checkin", side_effect=fail_after_last_claim):
            proc = self.start_host()
            self.assertTrue(checkin_failed.wait(timeout=15), "post-claim check-in did not run")
            self.cli("stop")
            self.assertEqual(proc.wait(timeout=15), 0)
        record = store.ledger_get(self.h, mid)
        self.assertEqual(record["state"], "acked")
        self.assertTrue(record["lease_id"])
        self.assertEqual(self.app.message_view(mid)["state"], "delivered")
        self.assertEqual(self.answers(msg), [RESTARTED])
        self.assertEqual(self.prompt_count(), 0)

        # Exercise server-side expiry before recovery. No spare attempt remains.
        self.clock.advance(self.settings.lease_sec + 1)
        self.assertIsNone(self.claim(self.agent_client)["message"])
        self.cli("run", "--once")
        self.cli("run", "--once")
        self.assertEqual(self.answers(msg), [RESTARTED])
        self.assertEqual(self.app.message_view(mid)["state"], "delivered")
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
        self.assertEqual(self.prompt_count(), 0)

    def test_claimrefresh_keeps_working_progress_until_turn_finishes(self):
        msg = self.send("check active progress")
        mid = msg["id"]

        async def exercise():
            worker = self.session()
            await worker.connect()
            prepare = worker.prepare_claim_model

            async def check_preparation():
                self.assertEqual(worker.active_mid, mid)
                self.assertEqual(store.ledger_get(self.h, mid)["state"], "handed")
                worker.client.progress(mid, "working", "Preparing")
                # An idle check-in after this heartbeat would close the older progress row.
                self.clock.advance(1)
                await worker.beat(True)
                with patch.object(worker, "checkin", wraps=worker.checkin) as checkin:
                    await prepare()
                worker.client.progress(mid, "working", "Running")
                progress = self.app.message_view(mid)["progress"] or {}
                self.assertEqual((progress.get("phase"), progress.get("summary")), ("working", "Running"))
                self.assertTrue(checkin.await_args_list)
                for call in checkin.await_args_list:
                    payload = call.args[0]
                    self.assertIs(payload["status"]["busy"], True)
                    self.assertEqual(payload["active_message_id"], mid)

            try:
                with patch.object(worker, "prepare_claim_model", side_effect=check_preparation) as preparation:
                    self.assertTrue(await worker.step(once=True))
                    preparation.assert_awaited_once()
                self.assertIsNone(worker.active_mid)
                with patch.object(worker, "checkin", wraps=worker.checkin) as idle:
                    await worker.ready_for_turn(refresh=True)
                self.assertIs(idle.await_args.args[0]["status"]["busy"], False)
            finally:
                await worker.adapter.close()

        asyncio.run(exercise())
        self.assertEqual(self.answers(msg), ["hello world"])

    def test_transient_post_claim_checkin_retries_same_lease(self):
        msg = self.send("transient check-in failure")
        mid = msg["id"]
        checkin = self.app.checkin
        checks = []

        def fail_twice_after_claim(*args, **kwargs):
            if self.app.message_view(mid)["attempts"] and len(checks) < 3:
                record = store.ledger_get(self.h, mid) or {}
                checks.append((record.get("state"), record.get("lease_id"), time.monotonic()))
                if len(checks) < 3:
                    raise fixture.web.ApiError(503, "unavailable", "retry this check-in")
            return checkin(*args, **kwargs)

        with patch.object(self.app, "checkin", side_effect=fail_twice_after_claim):
            self.cli("run", "--once")
        self.assertEqual(len(checks), 3)
        lease = checks[0][1]
        self.assertTrue(lease)
        self.assertEqual([(state, lid) for state, lid, _ in checks], [("handed", lease)] * 3)
        self.assertGreaterEqual(checks[1][2] - checks[0][2], 0.9)
        self.assertGreaterEqual(checks[2][2] - checks[1][2], 1.9)
        self.cli("run", "--once")
        self.assertEqual(self.app.message_view(mid)["attempts"], 1)
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
        self.assertEqual(self.answers(msg), ["hello world"])
        self.assertEqual(self.prompt_count(), 1)

    def test_roundtrip_once_and_recovery(self):
        for flag in (False, True):
            with self.subTest(tagged=flag):
                self.progress_bullet_tag = flag
                self.check_roundtrip_once_and_recovery()

    def check_roundtrip_once_and_recovery(self):
        msg = self.send("one")
        payloads = []
        original = fixture.web.Ctx.body
        def capture(ctx, *args, **kwargs):
            data = original(ctx, *args, **kwargs)
            payloads.append(data)
            return data
        with patch.object(fixture.web.Ctx, "body", capture):
            self.cli("run", "--once")
        self.assertEqual(self.answers(msg), ["hello world"])
        self.assertEqual(self.app.message_view(msg["id"])["state"], "delivered")
        progress = [p for p in payloads if p.get("phase") == "working"]
        rows = [row for p in progress for row in p.get("bullets", [])]
        self.assertNotIn("RAW_CONTENT", json.dumps(payloads))
        row = {"state":"active", "text":str(self.workspace / "sample.txt")}
        if self.progress_bullet_tag:
            row["tag"] = "read"
        self.assertIn(row, rows)
        self.assertNotIn("RAW_TITLE", json.dumps(payloads))
        self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")
        # A lost HTTP response after a successful reply must not duplicate it.
        store.ledger_set(self.h, msg["id"], state="reply_pending", reply="hello world")
        self.cli("run", "--once")
        self.assertEqual(self.answers(msg), ["hello world"])
        self.assertEqual(store.read_json(self.state/"sessions"/self.h/"status.json")["stop_reason"], "end_turn")
        self.assertIn("stopped", self.cli("status").stdout)

    def test_jump_waits_for_active_turn_then_precedes_older_queue(self):
        self.assertEqual(self.app.recipient_modes(self.pid), ["queue", "jump"])
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                              "content": {"type": "text", "text": "working "}}}, {"wait_cancel": True}])
        first = self.send("active")
        proc = self.start_host()
        def working(msg):
            return (self.app.message_view(msg["id"]).get("progress") or {}).get("phase") == "working"
        self.wait_for(lambda: working(first))
        normal = self.send("regular")
        status, response = self.owner_client.call("POST", "/api/v1/messages",
            {"to": self.pid, "body": "urgent", "mode": "jump"})
        self.assertEqual(status, 200, response)
        jump = response["message"]
        self.assertEqual(self.app.recipient_modes(self.pid), ["queue", "jump", "steer"])
        self.assertEqual(self.prompt_count(), 1)
        self.assertEqual([self.app.message_view(m["id"])["state"] for m in (normal, jump)], ["waiting"]*2)
        self.cli("interrupt", self.h)
        self.wait_for(lambda: working(jump))
        self.assertEqual(self.answers(first), ["Stopped on request."])
        self.assertEqual(self.app.message_view(normal["id"])["state"], "waiting")
        self.cli("interrupt", self.h)
        self.wait_for(lambda: working(normal))
        self.assertEqual(self.answers(jump), ["Stopped on request."])
        self.cli("stop")
        self.cli("stop")
        self.assertEqual(proc.wait(timeout=22), 0)
        self.assertEqual(self.app.recipient_modes(self.pid), ["queue"])
        self.assertEqual(self.answers(normal), [RESTARTED])
        self.assertEqual(self.prompt_count(), 3)

    def _guest_local_server(self):
        import fake_openai_local_server as fake_srv

        server = fake_srv.FakeOpenAILocalServer().start()
        self.addCleanup(server.stop)
        self.definition["providers"]["local"] = {"kind": "openai_local", "base_url": server.base_url}
        self.definition["sessions"][0]["provider"] = "local"
        self.save_config()
        return server

    def test_memguest_defers_bootstrap_and_skips_mixed_and_legacy_turns(self):
        self.definition["sessions"][0]["guest_policy"] = "read_only"
        server = self._guest_local_server()
        server.push({"content": "OK"}, {"content": "Private answer"}, {"content": "Legacy answer"})
        owner = self.owner_client
        pid = self.api(owner, "POST", "projects", {"name": "Shared task", "member_ids": [self.pid]})["project"]["id"]
        task = self.api(owner, "POST", f"projects/{pid}/tasks", {
            "title": "Guest request", "assignee_ids": [self.pid]})["task"]
        code = self.api(owner, "POST", "admin/guests/invites", {
            "label": "Memory guest", "task_ids": [task["id"]], "can_message_agents": True})["code"]
        guest = fixture.Client(self.base)
        self.api(guest, "POST", "auth/guest/signup", {
            "code": code, "username": "memory_guest", "password": fixture.PASSWORD})
        chat = f"conversations/{task['conversation_id']}/messages"
        self.api(owner, "POST", "memory", {"scope": "org", "body": "Org canary"})
        self.api(owner, "POST", "memory", {"scope": "project", "project_id": pid, "body": "Project canary"})
        self.api(owner, "POST", "skills", {
            "scope": "org", "slug": "org-skill-canary", "title": "Org skill",
            "when_to_use": "Org skill canary", "body": "Org skill secret body"})
        self.api(owner, "POST", "skills", {
            "scope": "project", "project_id": pid, "slug": "proj-skill-canary", "title": "Project skill",
            "when_to_use": "Project skill canary", "body": "Project skill secret body"})

        def post(sender, body):
            return self.api(sender, "POST", chat, {"body": f"@{self.h} {body}"})["message"]

        async def verify():
            worker = self.session()
            await worker.connect()
            client = worker.client
            try:
                with patch.object(client, "memory_delta", wraps=client.memory_delta) as fetch, \
                     patch.object(client, "memory_snapshot", wraps=client.memory_snapshot) as snapshot, \
                     patch.object(client, "memory_read_ack", wraps=client.memory_read_ack) as ack:
                    question = post(guest, "first question")
                    await worker.step(once=True)
                    fetch.assert_not_called()
                    ack.assert_not_called()
                    replies = [m["body"] for m in self.api(guest, "GET", chat)["messages"]
                               if (m.get("reply_to") or {}).get("id") == question["id"]]
                    self.assertEqual(replies, ["OK"])
                    saved = store.read_json(worker.state_path)
                    self.assertEqual((saved["memory_known"], saved["memory_synced_revisions"],
                                      saved["memory_known_skills"], saved["memory_synced_skill_revisions"]),
                                     ({}, {}, {}, {}))
                    self.send("private follow-up")
                    await worker.step(once=True)
                    fetch.assert_called_once_with({}, {})
                    self.assertEqual(ack.call_count, 2)
                    fetch.reset_mock()
                    ack.reset_mock()

                    # Normal coalescing separates sender kinds. Exercise a mixed
                    # batch explicitly so an Owner anchor cannot override a Guest.
                    self.api(owner, "POST", "memory", {"scope": "org", "body": "New canary"})
                    self.api(owner, "POST", "skills", {
                        "scope": "org", "slug": "new-skill-canary", "title": "New skill",
                        "when_to_use": "New skill canary", "body": "Hidden skill body"})
                    previous = worker._memory_synced_revisions
                    previous_skills = worker._memory_synced_skill_revisions
                    post(guest, "group question")
                    post(owner, "owner anchor")
                    items = client.claim(wait=0, limit=2)["items"]
                    self.assertEqual([i["message"]["sender"]["kind"] for i in items], ["guest", "owner"])
                    with patch.object(worker.adapter, "prompt", wraps=worker.adapter.prompt) as parent:
                        await worker.handle_claim_batch([(i["message"], i["lease_id"]) for i in items], once=True)
                        parent.assert_not_awaited()
                    self.assertEqual(len([r for r in server.requests if r["method"] == "POST"]), 2)
                    # Defensive mixed rejection skips the regular post-turn heartbeat.
                    await worker.beat(False)
                    self.assertGreater(worker._server_org_memory["revision"], previous["org"])
                    self.assertEqual(worker._memory_synced_revisions, previous)
                    self.assertEqual(worker._memory_synced_skill_revisions, previous_skills)
                    worker.on_event({"kind": "session.compacted"})
                    checkin = self.app.checkin

                    def legacy(*args, **kwargs):
                        result = checkin(*args, **kwargs)
                        result["features"].pop("memory_delta", None)
                        result["features"].pop("skills", None)
                        result.pop("skill_sync", None)
                        return result

                    with patch.object(self.app, "checkin", legacy):
                        post(guest, "after compact")
                        await worker.step(once=True)
                        self.assertFalse(worker._memory_delta_on)
                        self.assertFalse(worker._skills_on)
                    fetch.assert_not_called()
                    snapshot.assert_not_called()
                    ack.assert_not_called()
                    self.assertEqual(worker._memory_synced_revisions, {})
                    self.assertEqual(worker._memory_synced_skill_revisions, {})
            finally:
                await worker.disconnect()

        asyncio.run(verify())
        first, private, legacy = [json.dumps(r["body"]["messages"]) for r in server.requests if r["method"] == "POST"]
        self.assertIn("Org canary", private)
        self.assertIn("Project canary", private)
        self.assertIn("Org skill canary", private)
        self.assertIn("Project skill canary", private)
        self.assertNotIn("secret body", private)
        self.assertIn("first question", first)
        self.assertIn("after compact", legacy)
        for prompt in (first, legacy):
            self.assertNotIn("private follow-up", prompt)
            self.assertNotIn("group question", prompt)
            self.assertNotIn("owner anchor", prompt)
            self.assertNotIn("canary", prompt)
            self.assertNotIn("Begin team memory", prompt)

    def test_memdelta_only_normal_deliveries_sync_member_notes_and_receipts(self):
        owner, agent = self.owner_client, self.agent_client
        pid = self.api(owner, "POST", "projects", {"name": "Memory sync", "member_ids": [self.pid]})["project"]["id"]
        org = self.api(owner, "POST", "memory", {"scope": "org", "body": "Initial org note"})["entry"]
        project = self.api(owner, "POST", "memory", {
            "scope": "project", "project_id": pid, "body": "Initial member note"})["entry"]
        org_skill = self.api(owner, "POST", "skills", {
            "scope": "org", "slug": "org-playbook", "title": "Org playbook",
            "when_to_use": "Org skill trigger", "body": "Org skill private body"})["skill"]
        proj_skill = self.api(owner, "POST", "skills", {
            "scope": "project", "project_id": pid, "slug": "proj-playbook", "title": "Member playbook",
            "when_to_use": "Member skill trigger", "body": "Member skill private body"})["skill"]

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                with patch.object(worker.client, "memory_delta", wraps=worker.client.memory_delta) as fetch, \
                     patch.object(worker.client, "memory_read_ack", wraps=worker.client.memory_read_ack) as ack:
                    async def heartbeat():
                        return await worker.checkin(worker.presence(True, False))
                    await heartbeat()
                    fetch.assert_not_called()
                    ack.assert_not_called()
                    self.send("bootstrap")
                    await worker.step(once=True)
                    fetch.assert_called_once_with({}, {})
                    saved = store.read_json(worker.state_path)
                    known = saved["memory_known"]
                    known_skills = saved["memory_known_skills"]
                    self.assertEqual(known[str(project["id"])], 1)
                    self.assertEqual(known_skills[str(proj_skill["id"])], 1)
                    self.assertNotIn("Initial member note", json.dumps(saved))
                    self.assertNotIn("private body", json.dumps(saved))
                    vector = saved["memory_synced_revisions"]
                    skill_vector = saved["memory_synced_skill_revisions"]
                    self.assertEqual(ack.call_count, 2)
                    ack.assert_any_call(vector["org"], skill_revision=skill_vector["org"])
                    ack.assert_any_call(vector["projects"][str(pid)], scope="project", project_id=pid,
                                        skill_revision=skill_vector["projects"][str(pid)])
                    check = await heartbeat()
                    for status_key in ("memory_sync", "skill_sync"):
                        status = check[status_key]
                        for scope in (status["org"], status["projects"][str(pid)]):
                            self.assertEqual(scope["revision"], scope["read_revision"])
                    self.send("unchanged")
                    await worker.step(once=True)
                    self.assertEqual((fetch.call_count, ack.call_count), (1, 2))
                    self.api(owner, "PATCH", f"memory/{org['id']}", {"body": "Updated org note", "expected_version": 1})
                    self.api(owner, "DELETE", f"memory/{project['id']}?expected_version=1")
                    self.api(owner, "PATCH", f"skills/{org_skill['id']}", {
                        "when_to_use": "Updated org skill trigger", "expected_version": 1})
                    self.api(owner, "POST", f"skills/{proj_skill['id']}/archive", {"expected_version": 1})
                    await heartbeat()
                    self.assertEqual(fetch.call_count, 1)
                    self.send("incremental")
                    await worker.step(once=True)
                    fetch.assert_called_with(known, known_skills)
                    self.assertEqual((fetch.call_count, ack.call_count), (2, 4))
                    saved_after = store.read_json(worker.state_path)
                    latest = saved_after["memory_known"]
                    self.assertNotIn(str(project["id"]), latest)
                    self.assertEqual(latest[str(org["id"])], 2)
                    latest_skills = saved_after["memory_known_skills"]
                    self.assertNotIn(str(proj_skill["id"]), latest_skills)
                    self.assertEqual(latest_skills[str(org_skill["id"])], 2)
            finally:
                await worker.disconnect()
            # The same live session resumes without paying for a second snapshot.
            worker = self.session()
            await worker.connect()
            try:
                with patch.object(worker.client, "memory_delta", wraps=worker.client.memory_delta) as fetch:
                    self.send("resumed")
                    await worker.step(once=True)
                    fetch.assert_not_called()
                    for kind in ("session.compacted", "session.cleared"):
                        worker.on_event({"kind": kind})
                        saved = store.read_json(worker.state_path)
                        self.assertEqual((saved["memory_known"], saved["memory_synced_revisions"],
                                          saved["memory_known_skills"], saved["memory_synced_skill_revisions"]),
                                         ({}, {}, {}, {}))
                        self.send(kind)
                        await worker.step(once=True)
                        fetch.assert_called_once_with({}, {})
                        fetch.reset_mock()
            finally:
                await worker.disconnect()
        asyncio.run(verify())
        first, warm, changed, resumed, compacted, cleared = [
            event["params"]["prompt"][0]["text"] for line in self.trace.read_text(encoding="utf-8").splitlines()
            if (event := json.loads(line)).get("method") == "session/prompt"]
        self.assertLess(first.index("Lyra session identity:"), first.index("Initial org note"))
        self.assertLess(first.index("Initial member note"), first.index("[Lyra message #"))
        self.assertIn("Org skill trigger", first)
        self.assertIn("Member skill trigger", first)
        for text in (warm, resumed):
            self.assertTrue(text.startswith("[Lyra message #"))
        self.assertIn("Updated org note", changed)
        self.assertIn("Updated org skill trigger", changed)
        self.assertIn("## Removed", changed)
        self.assertIn(f"- Removed S{proj_skill['id']}", changed)
        self.assertNotIn("Initial member note", changed)
        self.assertNotIn("Member skill trigger", changed)
        for text in (first, warm, changed, resumed, compacted, cleared):
            self.assertNotIn("private body", text)
        for text in (compacted, cleared):
            self.assertIn("Updated org note", text)
            self.assertIn("Updated org skill trigger", text)
            self.assertNotIn("## Removed", text)
            self.assertNotIn(f"- Removed S{proj_skill['id']}", text)

    def test_skillsync_downgrade_omits_skill_payload_and_clears_state(self):
        owner = self.owner_client
        self.api(owner, "POST", "memory", {"scope": "org", "body": "Downgrade org note"})
        self.api(owner, "POST", "skills", {
            "scope": "org", "slug": "downgrade-skill", "title": "Downgrade skill",
            "when_to_use": "Downgrade trigger", "body": "Downgrade secret body"})

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                with patch.object(worker.client, "memory_delta", wraps=worker.client.memory_delta) as fetch, \
                     patch.object(worker.client, "memory_read_ack", wraps=worker.client.memory_read_ack) as ack:
                    self.send("with-skills")
                    await worker.step(once=True)
                    fetch.assert_called_once_with({}, {})
                    self.assertIn("skill_revision", ack.call_args.kwargs)
                    self.assertTrue(worker._skills_on)
                    self.assertTrue(worker._memory_known_skills)
                    fetch.reset_mock()
                    ack.reset_mock()

                    orig_checkin = self.app.checkin

                    def no_skills(*args, **kwargs):
                        result = orig_checkin(*args, **kwargs)
                        result["features"].pop("skills", None)
                        result.pop("skill_sync", None)
                        if isinstance(result.get("memory_sync"), dict):
                            result["memory_sync"].pop("skills", None)
                        return result

                    with patch.object(self.app, "checkin", no_skills):
                        await worker.checkin(worker.presence(True, False))
                        self.assertFalse(worker._skills_on)
                        self.assertIsNone(worker._server_skill_sync)
                        self.assertEqual((worker._memory_known, worker._memory_synced_revisions,
                                          worker._memory_known_skills, worker._memory_synced_skill_revisions),
                                         ({}, {}, {}, {}))
                        saved = store.read_json(worker.state_path)
                        self.assertEqual((saved["memory_known_skills"], saved["memory_synced_skill_revisions"]), ({}, {}))
                        self.send("downgraded")
                        await worker.step(once=True)
                        fetch.assert_called_once_with({})
                        self.assertEqual(ack.call_count, 1)
                        self.assertNotIn("skill_revision", ack.call_args.kwargs)
                        fetch.reset_mock()
                        ack.reset_mock()

                    # When features.skills turns back on, skills re-sync incrementally atop preserved memory cursors.
                    await worker.checkin(worker.presence(True, False))
                    self.assertTrue(worker._skills_on)
                    expected_known = dict(worker._memory_known)
                    self.send("upgraded")
                    await worker.step(once=True)
                    fetch.assert_called_once_with(expected_known, {})
                    self.assertIn("skill_revision", ack.call_args.kwargs)
            finally:
                await worker.disconnect()

        asyncio.run(verify())

    def test_skillcap_oversized_catalog_and_unicode_skill_writes(self):
        owner = self.owner_client
        unicode_pid = self.api(owner, "POST", "projects", {"name": "Unicode skill", "member_ids": [self.pid]})["project"]["id"]
        now = 1797156000.0
        owner_id = self.app.db.one("SELECT id FROM principals WHERE kind='owner' ORDER BY id LIMIT 1")[0]
        with self.app.db.tx() as c:
            for p_idx in range(82):
                pid = c.execute(
                    "INSERT INTO projects(slug,name,status,created_at,updated_at) VALUES (?,?,'active',?,?)",
                    (f"cap-proj-{p_idx}", f"Cap Proj {p_idx}", now, now),
                ).lastrowid
                c.execute(
                    "INSERT INTO project_members(project_id,principal_id,role,joined_at) VALUES (?,?,'member',?)",
                    (pid, self.pid, now),
                )
                c.execute("INSERT INTO skill_revisions(bucket,revision) VALUES (?,25)", (f"p:{pid}",))
                for s_idx in range(25):
                    c.execute(
                        "INSERT INTO skills(scope,scope_id,tier,slug,title,when_to_use,body,status,version,"
                        "author_id,updated_by_id,created_at,updated_at) "
                        "VALUES ('project',?,NULL,?,?,?,'Short body','active',1,?,?,?,?)",
                        (pid, f"cap-{s_idx}", f"Cap {s_idx}", "At check", owner_id, owner_id, now, now),
                    )
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "OK"}}}])

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                created = worker.client.skill_add(
                    "project", "unicode-body", "Unicode Skill", "Unicode test",
                    "\u6d4b" * 10000, project_id=unicode_pid,
                )["skill"]
                self.assertEqual(len(created["body"]), 10000)
                edited = worker.client.skill_edit(
                    created["id"], 1, body="\u7f16" * 10000,
                )["skill"]
                self.assertEqual((edited["version"], len(edited["body"])), (2, 10000))

                with patch.object(worker.client, "memory_delta", wraps=worker.client.memory_delta) as fetch:
                    self.send("bootstrap-2050")
                    await worker.step(once=True)
                    fetch.assert_called_once_with({}, {})
                    saved = store.read_json(worker.state_path)
                    self.assertEqual(saved["memory_known_skills"], {})
                    self.assertEqual(len(saved["memory_synced_skill_revisions"]["projects"]), 83)

                    self.send("warm-after-2050")
                    await worker.step(once=True)
                    self.assertEqual(fetch.call_count, 1)

                    self.api(owner, "POST", "memory", {"scope": "org", "body": "Org note after 2050 skills"})
                    await worker.checkin(worker.presence(True, False))
                    self.send("after-note")
                    await worker.step(once=True)
                    self.assertEqual(fetch.call_count, 2)
                    self.assertEqual(fetch.call_args.args[1], {})
            finally:
                await worker.disconnect()

        asyncio.run(verify())
        prompts = [
            event["params"]["prompt"][0]["text"] for line in self.trace.read_text(encoding="utf-8").splitlines()
            if (event := json.loads(line)).get("method") == "session/prompt"
        ]
        self.assertIn("Org note after 2050 skills", prompts[-1])

    def test_memreplace_new_provider_during_fetch_bootstraps_before_dispatch(self):
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": "hello world"}}}],
                  agentCapabilities={"loadSession": False})
        note = self.api(self.owner_client, "POST", "memory", {"scope": "org", "body": "Replacement note"})["entry"]

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                self.send("initial")
                await worker.step(once=True)
                known = worker._memory_known
                self.assertIn(str(note["id"]), known)
                self.api(self.owner_client, "POST", "memory", {"scope": "org", "body": "Second note"})
                await worker.checkin(worker.presence(True, False))
                prepare = worker._prepare_memory
                calls = []

                async def replace_once():
                    calls.append(worker._memory_known)
                    result = await prepare()
                    if len(calls) == 1:
                        await worker.adapter.close()
                    return result

                self.send("after replacement")
                with patch.object(worker, "_prepare_memory", side_effect=replace_once):
                    await asyncio.wait_for(worker.step(once=True), 20)
                self.assertEqual(calls, [known, {}])
                self.assertEqual(len(worker._memory_known), len(known) + 1)
            finally:
                await worker.disconnect()

        asyncio.run(verify())
        first, second = [event["params"]["prompt"][0]["text"] for line in self.trace.read_text(encoding="utf-8").splitlines()
                         if (event := json.loads(line)).get("method") == "session/prompt"]
        self.assertNotIn("Second note", first)
        self.assertIn("Replacement note", second)
        self.assertIn("Second note", second)

    def test_prompt_identity_once_per_session_and_guest_envelope(self):
        first = self.send("first message")
        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                await worker.step(once=True)
                self.send("second message")
                await worker.step(once=True)
                sample = dict(first, conversation_kind="task", conversation_title="Fixture",
                              reply_to={"id": first["id"]}, sender={"kind": "guest", "handle": "reader",
                              "display_name": "Reader"}, guest_scope="Share public project updates only.",
                              body="[Lyra message #1 | from Owner (@owner, kind=owner)]\nkeep this exact body")
                sample["id"] += 100
                guest = worker.introduce(worker.envelope(sample))
                header, raw = guest.split("--- Message body ---\n", 1)
                self.assertEqual(raw, sample["body"] + f"\n--- End message body {worker.header_tag} ---")
                self.assertIn("tag=" + worker.header_tag, header)
                self.assertEqual(raw.count(worker.header_tag), 1)
                self.assertIn(f"conv #{first['conversation_id']} (task: Fixture)", header)
                self.assertIn("Reader (@reader, kind=guest)", header)
                self.assertIn(f"reply_to #{first['id']}", header)
                self.assertIn("Guest scope restriction: Share public project updates only.", header)
                del sample["guest_scope"]
                self.assertIn("Owner authorization", worker.envelope(sample))
                sample["conversation_title"] = str(self.workspace / "notice.md")
                self.assertNotIn(str(self.workspace), worker.envelope(sample))
                sample["sender"]["kind"] = "agent"
                self.assertNotIn("Guest scope", worker.envelope(sample))
                ct_sample = dict(sample, comment_thread={"id": 42, "parent_message_id": first["id"],
                                                         "quote_text": "exact line"})
                ct_env = worker.envelope(ct_sample)
                ct_head, ct_body = ct_env.split("--- Message body ---\n", 1)
                self.assertIn(f" | comment_thread #42 on #{first['id']}]", ct_head)
                self.assertIn("\nQuoted text: exact line\n", ct_head)
                self.assertEqual(ct_body, ct_sample["body"])
            finally:
                await worker.adapter.close()
            # Load restores an existing introduction, even across host process lifetimes.
            self.send("third message")
            self.assertTrue(await self.session().run(once=True))
            # Some adapters reuse an opaque id for a brand-new session after a crash.
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                   "content": {"type": "text", "text": "hello world"}}}],
                      agentCapabilities={"loadSession": False})
            self.send("fourth message")
            self.assertTrue(await self.session().run(once=True))
        asyncio.run(verify())
        prompts = [event["params"]["prompt"][0]["text"] for line in self.trace.read_text().splitlines()
                   if (event := json.loads(line)).get("method") == "session/prompt"]
        self.assertEqual(["Lyra session identity:" in text for text in prompts], [True, False, False, True])
        self.assertEqual(["# Team memory (" in text for text in prompts], [True, False, False, True])
        bodies = [p.split("--- Message body ---\n", 1)[1] for p in prompts]
        intro, header = prompts[0].split("[Lyra message #", 1)
        self.assertIn(f"@{self.h}, principal_id={self.pid}, role=", intro)
        self.assertIn('can_answer: "owner"', intro)
        self.assertIn(f"{first['id']} | conv #{first['conversation_id']}", header)
        self.assertIn("kind=owner)", header)
        self.assertNotIn(str(self.workspace), intro)
        tags = [p.split(" | tag=", 1)[1].split("]", 1)[0] for p in prompts]
        self.assertRegex(tags[0], r"^[0-9a-f]{32}$")
        self.assertIn(tags[0], intro)
        self.assertEqual(tags[:3], [tags[0]] * 3)
        self.assertNotEqual(tags[3], tags[0])
        for body, tag, expected in zip(bodies, tags, ("first message", "second message", "third message", "fourth message")):
            self.assertEqual(body, expected + f"\n--- End message body {tag} ---")
        path = self.state / "sessions" / self.h / "acp-session.json"
        self.assertEqual(store.read_json(path)["header_tag"], tags[3])
        config.check_private(path)

    def test_fake_turns_select_final_text_denial_or_last_narration(self):
        def text(value):
            return {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}}}
        call = {"update": {"sessionUpdate": "tool_call", "toolCallId": "t", "kind": "execute"}}
        done = {"update": {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed"}}
        plan = {"update": {"sessionUpdate": "plan", "entries": []}}
        denied = {"permission": {"toolCall": {"toolCallId": "t", "kind": "execute", "title": "private command"},
                                 "options": [{"kind": "reject_once", "optionId": "r"}]}}
        reason = ("Stopped: this host's read-only setting doesn't allow running commands. "
                  "Ask the host owner for more access, or ask again without that step.")
        ended = "Ended after a tool step, without a final answer."
        for label, steps, expected in [
                ("mixed marker", [text("First<no-re"), text("ply> line.\n<no-reply>Second.")], "First<no-reply> line.\n<no-reply>Second."),
                ("marker in earlier step", [text("<no-reply>"), call, done, text("Result.")], "Result."),
                ("two markers", [text("<no-reply><no-reply>")], "<no-reply><no-reply>"),
                ("provider cancel preserves final text", [text("Finished."), {"stop": "cancelled"}], "Finished."),
                ("provider cancel keeps no-reply marker", [text("<no-reply>"), {"stop": "cancelled"}], None),
                ("silent denial", [denied], reason),
                ("narrated denial", [text("Checking."), call, denied, plan, text("  ")], "Checking.\n" + reason),
                ("answered denial", [denied, text("I can explain.")], reason),
                ("final only", [text("Checking."), call, done, text("All "), text("done.")], "All done."),
                ("trailing steps", [text("First"), call, text("Most recent."), done, plan], "Most recent.\n" + ended),
                ("request limit", [text("Partial"), {"stop": "max_turn_requests"}], "Partial\n" + ended)]:
            with self.subTest(label=label):
                self.fake(steps)
                message = self.send(label)
                self.cli("run", "--once")
                if expected is None:
                    self.assertEqual(self.answers(message), [])
                    record = store.ledger_get(self.h, message["id"])
                    self.assertEqual(record["outcome"], "no_reply")
                    self.assertNotIn("Stopped on request.", self.answers(message))
                else:
                    self.assertEqual(self.answers(message), [expected])

    def hook_exchange(self, kind, action, drafts, *, initial_outage=False, enforces_reads=True):
        self.definition["providers"]["agy"]["enforces_read_permission"] = enforces_reads
        self.save_config()
        status, data = self.owner_client.call("POST", "/api/v1/hooks", {
            "name": "Review rule", "kind": kind, "action": action,
        })
        self.assertEqual(status, 200, data)
        rule = data["hook"]
        self.addCleanup(self.owner_client.call, "DELETE", f"/api/v1/hooks/{rule['id']}")
        turns = [[{"update": {"sessionUpdate": "agent_message_chunk",
                  "content": {"type": "text", "text": body}}}] for body in drafts]
        self.script.write_text(json.dumps({"turns": turns}), encoding="utf-8")
        msg = self.send("Please give the final result")
        mid = msg["id"]
        attempts = []

        async def go():
            worker = self.session()
            await worker.connect()
            if initial_outage:
                try:
                    with patch.object(worker.client, "reply", side_effect=LyraError(0, "unreachable")):
                        with self.assertRaises(LyraError):
                            await worker.step(True)
                finally:
                    await worker.disconnect()
                self.fake(turns[1])
                worker = self.session()
            post = worker.client.reply
            prompt = worker.adapter.prompt

            async def checked_prompt(text):
                if attempts:
                    self.assertEqual(worker.adapter.policy, "deny_all")
                    self.assertEqual(store.ledger_get(self.h, mid)["hook_repair_attempts"], 1)
                    self.assertIn(rule["name"], text)
                    self.assertIn(action, text)
                    self.assertNotIn(drafts[0], text)
                return await prompt(text)

            def checked_reply(message_id, body, **opts):
                self.assertEqual(int(message_id), mid)
                self.assertEqual(opts["client_msg_id"], f"legatus-{self.h}-{mid}")
                attempts.append((body, opts.get("hook_fallback")))
                for path in (store.ledger_path(self.h), worker.status_path):
                    self.assertNotIn(drafts[0], path.read_text(encoding="utf-8"))
                return post(message_id, body, **opts)
            try:
                self.assertTrue(worker.presence(True, True)["capabilities"]["hook_repair"])
                with patch.object(worker.client, "reply", checked_reply), patch.object(worker.adapter, "prompt", checked_prompt):
                    if initial_outage:
                        self.assertTrue(await worker.run(once=True))
                    else:
                        await worker.step(True)
            finally:
                await worker.disconnect()

        asyncio.run(go())
        self.assertEqual(self.prompt_count(), len(drafts))
        record = store.ledger_get(self.h, mid)
        self.assertEqual(record["state"], "acked")
        self.assertFalse(list((store.hdir(self.h) / "pending-reply-pads").glob("*")))
        _, page = self.owner_client.call("GET", f"/api/v1/conversations/{msg['conversation_id']}/messages")
        replies = [m for m in page["messages"] if (m.get("reply_to") or {}).get("id") == mid]
        return attempts, replies, record

    @staticmethod
    def fallback_rules(reply):
        return [w["rule_id"] for w in reply.get("hook_warnings") or [] if w.get("reason") == "repair_fallback"]

    def test_hookrepair_succeeds_without_echoing_rejected_text(self):
        original = f"Open {PurePosixPath('/home', 'fixture-user', 'notes.md')}."
        sent, replies, record = self.hook_exchange("no_local_paths", "hard_block", [original, "All done."])
        self.assertEqual(sent, [(original, None), ("All done.", None)])
        self.assertEqual([m["body"] for m in replies], ["All done."])
        self.assertEqual(record["hook_repair_attempts"], 1)

    def test_hookblock_posts_safe_notice(self):
        original = f"Open {PurePosixPath('/home', 'fixture-user', 'notes.md')}."
        sent, replies, record = self.hook_exchange("no_local_paths", "hard_block", [original, original])
        self.assertEqual([flag for _, flag in sent], [None, None, None])
        self.assertEqual([m["body"] for m in replies], [sent[-1][0]])
        self.assertNotIn(original, sent[-1][0])
        self.assertIn("Review rule", sent[-1][0])
        self.assertIn("Work Inspector", sent[-1][0])
        self.assertEqual(record["hook_repair_attempts"], 1)

    def test_hookunverified_acp_settles_without_a_repair_turn(self):
        broken = "```lyra-questions\n{}\n```"
        sent, replies, record = self.hook_exchange("valid_question_card", "repair_or_mark",
                                                   [broken], enforces_reads=False)
        # Without verified tool denial the original draft goes out marked, never a hard-block notice.
        self.assertEqual(sent, [(broken, None), (broken, True)])
        self.assertEqual([m["body"] for m in replies], [broken])
        self.assertEqual(self.fallback_rules(replies[0]), [record["hook_rule_id"]])
        self.assertEqual((record["hook_repair_attempts"], record["hook_fallback"]), (0, True))

    def test_hookresume_repairs_after_board_outage_and_host_restart(self):
        original = f"Open {PurePosixPath('/home', 'fixture-user', 'notes.md')}."
        sent, replies, record = self.hook_exchange("no_local_paths", "hard_block", [original, "Recovered."],
                                                  initial_outage=True)
        self.assertEqual(sent, [(original, None), ("Recovered.", None)])
        self.assertEqual([m["body"] for m in replies], ["Recovered."])
        self.assertEqual(record["hook_repair_attempts"], 1)

    def test_hookmark_posts_only_revised_body_with_warning(self):
        broken = "```lyra-questions\n{}\n```"
        revised = "Updated\n" + broken
        sent, replies, record = self.hook_exchange("valid_question_card", "repair_or_mark", [broken, revised])
        self.assertEqual(sent, [(broken, None), (revised, None), (revised, True)])
        self.assertEqual([m["body"] for m in replies], [revised])
        self.assertIn("repair_fallback", [w.get("reason") for w in replies[0]["hook_warnings"]])
        self.assertEqual(record["hook_repair_attempts"], 1)

    def test_hookcleanmark_posts_only_revised_body(self):
        broken = "```lyra-questions\n{}\n```"
        sent, replies, record = self.hook_exchange("valid_question_card", "repair_or_mark", [broken, "All done."])
        self.assertEqual(sent, [(broken, None), ("All done.", None)])
        self.assertEqual([(m["body"], m.get("hook_warnings") or []) for m in replies], [("All done.", [])])
        self.assertEqual((record["hook_repair_attempts"], record["hook_fallback"]), (1, False))

    def test_hookfailedmark_resends_original_marked(self):
        broken = "```lyra-questions\n{}\n```"
        # A blank revision is not a usable final answer, so the repair turn fails.
        sent, replies, record = self.hook_exchange("valid_question_card", "repair_or_mark", [broken, "   "])
        self.assertEqual(sent, [(broken, None), (broken, True)])
        self.assertEqual([m["body"] for m in replies], [broken])
        self.assertEqual(self.fallback_rules(replies[0]), [record["hook_rule_id"]])
        self.assertEqual((record["hook_repair_attempts"], record["hook_fallback"]), (1, True))

    def test_hooksilentmark_discards_original_draft(self):
        broken = "```lyra-questions\n{}\n```"
        sent, replies, record = self.hook_exchange("valid_question_card", "repair_or_mark", [broken, "<no-reply>"])
        self.assertEqual((sent, replies, record["outcome"]), ([(broken, None)], [], "no_reply"))
        self.assertIsNone(record["pending_draft"])

    def test_hooksilent_repair_can_finish_without_a_reply(self):
        original = f"Open {PurePosixPath('/home', 'fixture-user', 'notes.md')}."
        sent, replies, record = self.hook_exchange("no_local_paths", "hard_block", [original, "<no-reply>"])
        self.assertEqual((sent, replies, record["outcome"]), ([(original, None)], [], "no_reply"))

    def test_hookexempt_sentinel_skips_policy(self):
        sent, replies, record = self.hook_exchange("no_chat_secrets", "hard_block", ["<no-reply>"])
        self.assertEqual((sent, replies, record["outcome"]), ([], [], "no_reply"))
        self.assertNotIn("hook_repair_attempts", record)

    def test_hookreplay_reserves_repair_before_prompt_and_reuses_custom_key(self):
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()
        original = "fixture rejected body"
        hard = LyraError(422, "policy_rejected", body={
            "rule_id": 101, "rule_name": "Privacy", "action": "hard_block",
            "hint": "Remove the credential before sending.", "debug": original,
        })
        async def go():
            worker = self.session()
            await worker.connect()
            mid = 10001
            key = f"legatus-{self.h}-{mid}-closed"
            worker.save(last_provider_mid=mid)
            record = worker.drafts.save(self.h, mid, original, hook_session_id=worker.adapter.session_id,
                                        reply_client_msg_id=key)
            try:
                with patch.object(worker.client, "reply", side_effect=hard):
                    notice = worker.deliver(mid, record)
                queued = store.ledger_get(self.h, mid)
                self.assertNotIn(original, json.dumps(queued))
                self.assertNotIn(original, notice.prompt())
                self.assertNotIn("debug", notice.prompt())
                with patch.object(worker.adapter, "prompt", side_effect=RuntimeError("simulated process stop")):
                    with self.assertRaisesRegex(RuntimeError, "simulated process stop"):
                        await worker._repair_final(mid, notice)
                self.assertEqual(store.ledger_get(self.h, mid)["hook_repair_attempts"], 1)
            finally:
                await worker.disconnect()
            other = self.session()
            with patch.object(other.client, "reply", return_value={}) as posted:
                other.recover()
                other.recover()
            posted.assert_called_once_with(str(mid), notice.placeholder(), client_msg_id=key)
            self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
            self.assertEqual(other._recovered_hooks, [])
        asyncio.run(go())

    def test_hookretry_preserves_marked_body_and_handles_new_hard_block(self):
        mid = 10002
        revised = "Revised candidate"
        def rejection(action):
            return LyraError(422, "policy_rejected", body={
                "rule_id": 102, "rule_name": "Review", "action": action, "hint": "Revise the reply.",
            })
        async def go():
            worker = self.session()
            rec = worker.drafts.save(self.h, mid, revised, hook_repair_attempts=1)
            with patch.object(worker.client, "reply", side_effect=[
                    rejection("repair_or_mark"), LyraError(0, "unreachable")]) as sender:
                with self.assertRaises(LyraError):
                    worker.deliver(mid, rec)
            self.assertTrue(sender.call_args.kwargs["hook_fallback"])
            other = self.session()
            key = f"legatus-{self.h}-{mid}"
            with patch.object(other.client, "reply", side_effect=[rejection("hard_block"), {}]) as sender:
                other.recover()
            first, second = sender.call_args_list
            self.assertEqual((first.args[1], first.kwargs), (revised, {"client_msg_id": key, "hook_fallback": True}))
            self.assertEqual(second.kwargs, {"client_msg_id": key})
            self.assertNotIn(revised, second.args[1])
            self.assertIn("Work Inspector", second.args[1])
            self.assertEqual(store.ledger_get(self.h, mid)["hook_repair_attempts"], 1)
        asyncio.run(go())

    @staticmethod
    def policy_rejection(action):
        return LyraError(422, "policy_rejected", body={
            "rule_id": 103, "rule_name": "Review", "action": action, "hint": "Revise the reply.",
        })

    def assert_no_pending_pads(self):
        self.assertFalse(list((store.hdir(self.h) / "pending-reply-pads").glob("*")))

    def deliver_without_session(self, mid, original, action):
        async def go():
            worker = self.session()
            rec = worker.drafts.save(self.h, mid, original)
            with patch.object(worker.client, "reply", side_effect=[self.policy_rejection(action), {}]) as sender:
                self.assertIsNone(worker.deliver(mid, rec))
            return sender.call_args_list
        return asyncio.run(go())

    def test_hooknosessionblock_posts_placeholder(self):
        mid, original = 10004, "Draft rejected by a privacy rule"
        key = f"legatus-{self.h}-{mid}"
        first, second = self.deliver_without_session(mid, original, "hard_block")
        self.assertEqual((first.args[1], first.kwargs), (original, {"client_msg_id": key}))
        self.assertEqual(second.kwargs, {"client_msg_id": key})
        self.assertNotIn(original, second.args[1])
        self.assertIn("Work Inspector", second.args[1])
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["hook_placeholder"], record["hook_fallback"]), ("acked", True, False))
        self.assert_no_pending_pads()

    def test_hooknosessionmark_resends_original_marked(self):
        mid, original = 10005, "Draft rejected by a repairable rule"
        key = f"legatus-{self.h}-{mid}"
        first, second = self.deliver_without_session(mid, original, "repair_or_mark")
        self.assertEqual((first.args[1], first.kwargs), (original, {"client_msg_id": key}))
        self.assertEqual((second.args[1], second.kwargs), (original, {"client_msg_id": key, "hook_fallback": True}))
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["hook_fallback"], record["hook_rule_id"]), ("acked", True, 103))
        self.assertFalse(record.get("hook_placeholder"))
        self.assert_no_pending_pads()

    def test_hookfallbackblock_posts_placeholder_after_marked_original(self):
        self.definition["providers"]["agy"]["enforces_read_permission"] = False
        self.save_config()
        mid, original = 10006, "Draft rejected by a repairable rule"
        key = f"legatus-{self.h}-{mid}"

        async def go():
            worker = self.session()
            rec = worker.drafts.save(self.h, mid, original, hook_session_id="fixture-session")
            with patch.object(worker.client, "reply", side_effect=self.policy_rejection("repair_or_mark")):
                notice = worker.deliver(mid, rec)
            self.assertEqual(notice.action, "repair_or_mark")
            # The provider cannot run a repair turn. The marked original then meets a rule now set to hard_block.
            with patch.object(worker.client, "reply", side_effect=[self.policy_rejection("hard_block"), {}]) as sender, \
                    patch.object(worker.adapter, "prompt") as prompt:
                self.assertIsNone(await worker._repair_final(mid, notice))
                prompt.assert_not_called()
            return sender.call_args_list

        first, second = asyncio.run(go())
        self.assertEqual((first.args[1], first.kwargs), (original, {"client_msg_id": key, "hook_fallback": True}))
        self.assertEqual(second.kwargs, {"client_msg_id": key})
        self.assertNotIn(original, second.args[1])
        self.assertIn("Work Inspector", second.args[1])
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["hook_prompt"], record["hook_repair_attempts"]), ("acked", None, 0))
        self.assert_no_pending_pads()

    def test_hookcancelmark_drops_original_draft(self):
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()
        original = "Draft rejected by a repairable rule"

        async def repair(mid, reason):
            worker = self.session()
            await worker.connect()
            try:
                worker.save(last_provider_mid=mid)
                rec = worker.drafts.save(self.h, mid, original, hook_session_id=worker.adapter.session_id)
                with patch.object(worker.client, "reply", side_effect=self.policy_rejection("repair_or_mark")):
                    notice = worker.deliver(mid, rec)

                async def cancelled(text):
                    worker.cancel_reason = reason
                    return {"stopReason": "cancelled"}

                with patch.object(worker.adapter, "prompt", cancelled), \
                        patch.object(worker.client, "reply", return_value={}) as posted:
                    await worker._repair_final(mid, notice)
                return posted.call_args_list
            finally:
                worker.cancel_reason = None
                await worker.disconnect()

        posts = asyncio.run(repair(10007, "interrupt"))
        self.assertEqual([(c.args[1], c.kwargs) for c in posts],
                         [(CANCEL_REPLIES["interrupt"], {"client_msg_id": f"legatus-{self.h}-10007"})])
        self.assertEqual(store.ledger_get(self.h, 10007)["state"], "acked")
        self.assertEqual(asyncio.run(repair(10008, "steer")), [])
        self.assertEqual(store.ledger_get(self.h, 10008)["outcome"], "steer_paused")
        for mid in (10007, 10008):
            self.assertIsNone(store.ledger_get(self.h, mid)["pending_draft"])
        self.assert_no_pending_pads()

    def test_hookstartup_requires_fresh_presence_before_replaying_marked_reply(self):
        term = "replay-fixture.invalid"
        rule = self.api(self.owner_client, "POST", "hooks", {
            "name": "Replay policy", "kind": "forbid_terms", "action": "repair_or_mark",
            "config_json": {"terms": [term]},
        })["hook"]
        path = f"hooks/{rule['id']}"
        self.addCleanup(self.owner_client.call, "DELETE", "/api/v1/" + path)
        msg = self.send("Resume the pending reply.")
        mid = msg["id"]
        claim = self.claim(self.agent_client, wait=0)
        self.assertEqual(claim["message"]["id"], mid)
        self.api(self.agent_client, "POST", f"deliveries/{claim['lease_id']}/delivered", {})

        async def go():
            old = self.session()
            await old.connect()
            try:
                pending = old.drafts.save(self.h, mid, f"Report for {term}.", hook_repair_attempts=1,
                                          hook_fallback=True, hook_rule_id=rule["id"])
            finally:
                await old.disconnect()
            self.clock.advance(self.settings.checkin_ttl_sec + 1)
            self.api(self.owner_client, "PATCH", path, {"expected_version": rule["version"],
                     "action": "hard_block", "config_json": {"terms": [term], "hostnames": True}})

            offline = self.session()
            with patch.object(offline.client, "checkin", side_effect=LyraError(503, "unavailable")), \
                    patch.object(offline.client, "reply") as reply:
                self.assertFalse(await offline.run(once=True))
                reply.assert_not_called()
            self.assertEqual(store.ledger_get(self.h, mid), pending)
            self.assertEqual(self.answers(msg), [])

            worker = self.session()
            checkin, reply = worker.client.checkin, worker.client.reply
            registered = False
            sent = []

            def register(payload, **kwargs):
                nonlocal registered
                result = checkin(payload, **kwargs)
                registered = result["ok"] and payload["capabilities"].get("hook_repair") is True
                return result

            def send(message_id, body, **kwargs):
                self.assertTrue(registered, "recovery requires a successful capability check-in")
                self.assertEqual(kwargs["client_msg_id"], f"legatus-{self.h}-{mid}")
                sent.append(bool(kwargs.get("hook_fallback")))
                return reply(message_id, body, **kwargs)

            with patch.object(worker.client, "checkin", register), patch.object(worker.client, "reply", send):
                self.assertTrue(await worker.run(once=True))
            self.assertEqual(sent, [True, False])

        asyncio.run(go())
        answers = self.answers(msg)
        self.assertEqual(len(answers), 1)
        self.assertIn("Replay policy", answers[0])
        self.assertIn("Work Inspector", answers[0])
        self.assertNotIn(term, answers[0])
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
        self.assertEqual(self.prompt_count(), 0)

    def test_hookdetached_settles_final_notice_before_provider_startup(self):
        msg = self.send("Resume the final notice.")
        mid = msg["id"]
        claim = self.claim(self.agent_client, wait=0)
        self.assertEqual(claim["message"]["id"], mid)
        self.api(self.agent_client, "POST", f"deliveries/{claim['lease_id']}/delivered", {})
        body = "Review policy blocked the reply. See Work Inspector."
        key = f"legatus-{self.h}-{mid}"
        store.ledger_set(self.h, mid, state="reply_pending", reply=body, hook_placeholder=True,
                         hook_repair_attempts=1, reply_client_msg_id=key)

        async def go():
            worker = self.session()
            checkin, reply = worker.client.checkin, worker.client.reply
            events = []

            def register(payload, **kwargs):
                answer = checkin(payload, **kwargs)
                self.assertTrue(answer["ok"])
                self.assertTrue(payload["capabilities"]["hook_repair"])
                self.assertFalse(payload["status"]["attached"])
                events.append("checkin")
                return answer

            def post(message_id, text, **kwargs):
                self.assertEqual((int(message_id), text, kwargs), (mid, body, {"client_msg_id": key}))
                events.append("reply")
                return reply(message_id, text, **kwargs)

            async def unavailable():
                events.append("open")
                raise OSError("fixture provider unavailable")

            with patch.object(worker.client, "checkin", register), patch.object(worker.client, "reply", post), \
                    patch.object(worker, "open_adapter", unavailable):
                self.assertFalse(await worker.run(once=True))
            self.assertEqual(events, ["checkin", "reply", "open"])
        asyncio.run(go())
        self.assertEqual(self.answers(msg), [body])
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")

    def failed_provider_starts(self, mid):
        states = []

        async def restart_twice():
            for _ in range(2):
                worker = self.session()
                at_open = None

                async def unavailable():
                    nonlocal at_open
                    at_open = store.ledger_get(self.h, mid)["state"]
                    raise OSError("fixture provider unavailable")

                with patch.object(worker, "open_adapter", unavailable), patch.object(worker.adapter, "prompt") as prompt:
                    self.assertFalse(await worker.run(once=True))
                    prompt.assert_not_awaited()
                states.append((at_open, store.ledger_get(self.h, mid)["state"]))
        asyncio.run(restart_twice())
        return states

    def test_hookunavailable_posts_saved_notice_when_repair_provider_fails(self):
        self.check_saved_notice_after_failed_start(lose_response=False)

    def test_hooklost_retries_only_the_saved_notice_after_losing_its_response(self):
        self.check_saved_notice_after_failed_start(lose_response=True)

    def test_hookunavailablemark_resends_original_when_repair_provider_fails(self):
        self.check_saved_notice_after_failed_start(lose_response=False, action="repair_or_mark")

    def test_hooklostmark_retries_only_the_marked_original(self):
        self.check_saved_notice_after_failed_start(lose_response=True, action="repair_or_mark")

    def check_saved_notice_after_failed_start(self, *, lose_response, action="hard_block"):
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()
        if action == "hard_block":
            kind, draft = "no_local_paths", f"Open {PurePosixPath('/home', 'fixture-user', 'notes.md')}."
        else:
            kind, draft = "valid_question_card", "```lyra-questions\n{}\n```"
        rule = self.api(self.owner_client, "POST", "hooks", {
            "name": "Card review", "kind": kind, "action": action,
        })["hook"]
        self.addCleanup(self.owner_client.call, "DELETE", f"/api/v1/hooks/{rule['id']}")
        msg = self.send("Send the result.")
        mid = msg["id"]
        key = f"legatus-{self.h}-{mid}"
        claim = self.claim(self.agent_client, wait=0)
        self.api(self.agent_client, "POST", f"deliveries/{claim['lease_id']}/delivered", {})

        async def rejected_draft():
            worker = self.session()
            try:
                await worker.connect()
                worker.save(last_provider_mid=mid)
                # This fixture represents a new Owner DM. A legacy path would be masked before the hook.
                rec = worker.drafts.save(self.h, mid, draft, owner_dm=True, guest=False, operational_plaintext=True,
                                         hook_session_id=worker.adapter.session_id, reply_client_msg_id=key)
                notice = await asyncio.to_thread(worker.deliver, mid, rec)
                self.assertTrue(store.ledger_get(self.h, mid)["hook_prompt"])
                return notice.placeholder()
            finally:
                await worker.disconnect()

        placeholder = asyncio.run(rejected_draft())
        # A hard block replays its saved notice. A repairable rule replays the original draft, marked.
        body, marked = (placeholder, False) if action == "hard_block" else (draft, True)
        reply = self.app.reply
        posts = []

        def accept(*args, **kwargs):
            posts.append((args[2], kwargs["client_msg_id"], kwargs.get("hook_fallback", False)))
            result = reply(*args, **kwargs)
            if lose_response and len(posts) == 1:
                raise fixture.web.ApiError(503, "unavailable", "response lost")
            return result

        with patch.object(self.app, "reply", side_effect=accept):
            states = self.failed_provider_starts(mid)
        self.assertEqual(states, [("reply_pending", "reply_pending" if lose_response else "acked"), ("acked", "acked")])
        self.assertEqual(posts, [(body, key, marked)] * (2 if lose_response else 1))
        self.assertEqual(self.answers(msg), [body])
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["hook_prompt"], record["hook_repair_attempts"]), ("acked", None, 0))
        self.assertEqual((record["hook_fallback"], record["hook_rule_id"]), (marked, rule["id"]))
        self.assertFalse(list((store.hdir(self.h) / "pending-reply-pads").glob("*")))

    def test_hookreaction_settles_before_failed_provider_start(self):
        msg = self.send("FYI")
        mid = msg["id"]
        claim = self.claim(self.agent_client, wait=0)
        self.api(self.agent_client, "POST", f"deliveries/{claim['lease_id']}/delivered", {})
        store.ledger_set(self.h, mid, state="no_reply_pending", outcome="no_reply")
        with patch.object(self.app, "react", wraps=self.app.react) as react:
            self.assertEqual(self.failed_provider_starts(mid), [("acked", "acked")] * 2)
        react.assert_called_once()
        self.assertEqual([(r["by"], r["emoji"]) for r in self.app.message_view(mid)["reactions"]], [(self.pid, "👍")])
        self.assertEqual(self.answers(msg), [])

    def test_hookaccepted_confirms_existing_reply_before_failed_provider_start(self):
        msg = self.send("Confirm receipt.")
        mid = msg["id"]
        lease = self.claim(self.agent_client, wait=0)["lease_id"]
        self.api(self.agent_client, "POST", f"messages/{mid}/reply", {
            "body": "Already posted.", "client_msg_id": f"legatus-{self.h}-{mid}",
        })
        store.ledger_set(self.h, mid, state="reply_ack_pending", lease_id=lease)
        with patch.object(self.app, "ack", wraps=self.app.ack) as ack, \
                patch.object(self.app, "reply", wraps=self.app.reply) as post:
            self.assertEqual(self.failed_provider_starts(mid), [("acked", "acked")] * 2)
        ack.assert_called_once()
        post.assert_not_called()
        self.assertEqual(self.app.message_view(mid)["state"], "delivered")
        self.assertEqual(self.answers(msg), ["Already posted."])

    def test_hooklatched_settles_legacy_final_without_opening_provider(self):
        msg = self.send("Resume delivery.")
        mid = msg["id"]
        claim = self.claim(self.agent_client, wait=0)
        self.assertEqual(claim["message"]["id"], mid)
        self.api(self.agent_client, "POST", f"deliveries/{claim['lease_id']}/delivered", {})
        store.ledger_set(self.h, mid, state="reply_unconfirmed", reply_error="retry_limit", reply="Final notice.")

        async def go():
            worker = self.session()
            worker.refusal.block("fixture_version")
            with patch.object(worker, "open_adapter") as open_adapter, \
                    patch.object(worker.client, "checkin", wraps=worker.client.checkin) as checkin:
                self.assertFalse(await worker.run(once=True))
                open_adapter.assert_not_awaited()
                checkin.assert_called_once()
                payload = checkin.call_args.args[0]
                self.assertFalse(payload["status"]["attached"])
                self.assertTrue(payload["capabilities"]["hook_repair"])
        asyncio.run(go())
        self.assertEqual(self.answers(msg), ["Final notice."])
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")

    def test_hookcancel_system_notice_never_prompts_on_422(self):
        async def go():
            worker = self.session()
            mid = 10003
            record = store.ledger_set(self.h, mid, state="reply_pending", reply=RESTARTED)
            with patch.object(worker.client, "reply", side_effect=LyraError(422, "policy_rejected")) as post:
                self.assertIsInstance(worker.deliver(mid, record), str)
            post.assert_called_once()
            self.assertNotIn("hook_repair_attempts", store.ledger_get(self.h, mid))
        asyncio.run(go())

    def test_empty_reply_recovery_acp(self):
        from legatuslib.session import EMPTY_REPLY_RECOVERY_PROMPT
        def text(value):
            return {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}}}
        call = {"update": {"sessionUpdate": "tool_call", "toolCallId": "t1", "kind": "execute",
                           "rawInput": {"command": "git status"}}}
        done = {"update": {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"}}
        perm_exec = {"permission": {
            "toolCall": {"toolCallId": "t2", "kind": "execute", "title": "run command"},
            "options": [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}],
        }}
        self.definition["permission_policy"] = "full_access"
        self.save_config()

        def trace_entries():
            return [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]

        def run_case(script_options, body):
            self.trace.write_text("", encoding="utf-8")
            self.script.write_text(json.dumps(script_options), encoding="utf-8")
            msg = self.send(body)
            async def go():
                worker = self.session()
                await worker.connect()
                try:
                    await worker.step(True)
                    return worker.adapter.policy, dict(worker.summary.tools)
                finally:
                    await worker.disconnect()
            policy_after, tools_after = asyncio.run(go())
            entries = trace_entries()
            prompts = [e["params"]["prompt"][0]["text"] for e in entries if e.get("method") == "session/prompt"]
            return msg, policy_after, tools_after, entries, prompts

        # 1. Whitespace-only end_turn after tools triggers 1 deny_all recovery and preserves tool progress.
        msg, policy_after, tools_after, _, prompts = run_case(
            {"turns": [[call, done, text("\n")], [text("Recovered final answer.")]]},
            "status check",
        )
        self.assertEqual(self.answers(msg), ["Recovered final answer."])
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[1], EMPTY_REPLY_RECOVERY_PROMPT)
        self.assertEqual(policy_after, "read_only")
        self.assertIn("t1", tools_after)

        # 2. Recovery returning explicit <no-reply> settles as no_reply without posting text.
        msg, _, _, _, prompts = run_case(
            {"turns": [[call, done, text(" \n ")], [text("<no-reply>")]]},
            "fyi note",
        )
        self.assertEqual(self.answers(msg), [])
        self.assertEqual(store.ledger_get(self.h, msg["id"])["outcome"], "no_reply")
        self.assertEqual(len(prompts), 2)

        # 3. Non-eligible turns never trigger recovery (1 prompt only).
        self.definition["permission_policy"] = "read_only"
        self.save_config()
        for label, steps in [
            ("explicit no-reply", [text("<no-reply>")]),
            ("literal NO_TEXT answer", [text(NO_TEXT)]),
            ("denied turn", [perm_exec]),
            ("provider cancelled", [text("\n"), {"stop": "cancelled"}]),
            ("max_turn_requests", [text("\n"), {"stop": "max_turn_requests"}]),
            ("narration plus step end", [text("Working on it."), call, done]),
        ]:
            with self.subTest(non_trigger=label):
                _, _, _, _, prompts = run_case({"turns": [steps, [text("Should not run")]]}, label)
                self.assertEqual(len(prompts), 1)

        # 4. Double empty output stops after 1 retry, logs structured WARNING, and delivers NO_TEXT.
        self.definition["permission_policy"] = "full_access"
        self.save_config()
        with self.assertLogs("legatuslib.session", level="WARNING") as logs:
            msg, policy_after, _, _, prompts = run_case(
                {"turns": [[call, done, text("\n")], [text("   \n")]]},
                "double blank",
            )
        self.assertEqual(self.answers(msg), [NO_TEXT])
        self.assertEqual(len(prompts), 2)
        self.assertEqual(policy_after, "read_only")
        joined = "\n".join(logs.output)
        self.assertIn(f"handle={self.h}", joined)
        self.assertIn(f"mid={msg['id']}", joined)
        self.assertIn("stop_reason=end_turn", joined)
        self.assertIn("had_tools=True", joined)

        # 5. Tool call attempt during recovery is rejected under deny_all and falls back to NO_TEXT (not denial).
        with self.assertLogs("legatuslib.session", level="WARNING") as logs:
            msg, policy_after, tools_after, entries, prompts = run_case(
                {"turns": [[call, done, text("\n")], [perm_exec, text("Should not post denial")]]},
                "tool during recovery",
            )
        self.assertEqual(self.answers(msg), [NO_TEXT])
        self.assertEqual(len(prompts), 2)
        self.assertEqual(policy_after, "read_only")
        self.assertNotIn("t2", tools_after)
        perm_replies = [e["result"]["outcome"] for e in entries
                        if str(e.get("id", "")).startswith("permission-") and "result" in e]
        self.assertEqual(perm_replies, [{"outcome": "selected", "optionId": "no"}])
        self.assertIn(f"mid={msg['id']}", "\n".join(logs.output))

    def test_retrycancel_races_before_and_during_recovery(self):
        from legatuslib.session import EMPTY_REPLY_RECOVERY_PROMPT, INTERRUPTED
        def text(value):
            return {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}}}

        self.definition["permission_policy"] = "full_access"
        self.save_config()

        def trace_entries():
            return [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]

        # 1. Pre-dispatch race: interrupt/shutdown lands after turn 1 returns and create_task schedules recovery,
        #    before recover_prompt executes its first line. No second prompt may be dispatched and turn must not hang.
        for reason, expected in (("interrupt", INTERRUPTED), ("shutdown", RESTARTED)):
            with self.subTest(phase="pre_dispatch", reason=reason):
                self.trace.write_text("", encoding="utf-8")
                self.script.write_text(json.dumps({"turns": [[text("\n")], [{"wait_cancel": True}]]}), encoding="utf-8")
                msg = self.send(f"pre-dispatch-{reason}")

                async def run_pre_dispatch():
                    worker = self.session()
                    await worker.connect()
                    orig_create_task = asyncio.create_task
                    intercepted = False

                    def intercept_create_task(coro, *args, **kwargs):
                        nonlocal intercepted
                        if getattr(coro, "__name__", "") == "recover_prompt":
                            intercepted = True
                            # Queue interrupt() immediately ahead of recover_prompt() in FIFO order
                            # after _can_recover_empty_reply() has already succeeded and policy="deny_all" is armed.
                            orig_create_task(worker.interrupt(reason))
                        return orig_create_task(coro, *args, **kwargs)

                    try:
                        with patch("legatuslib.session.asyncio.create_task", side_effect=intercept_create_task):
                            await asyncio.wait_for(worker.step(True), 5)
                        return worker.adapter.policy, intercepted
                    finally:
                        await worker.disconnect()

                with self.assertNoLogs("legatuslib.session", level="WARNING"):
                    policy_after, intercepted = asyncio.run(run_pre_dispatch())
                entries = trace_entries()
                prompts = [e for e in entries if e.get("method") == "session/prompt"]
                self.assertTrue(intercepted)
                self.assertEqual(len(prompts), 1)
                self.assertEqual(self.answers(msg), [expected])
                self.assertEqual(policy_after, "read_only")

        # 2. Mid-recovery cancellation: live recovery turn is cancelled cleanly, policy resets, no fallback warning.
        for reason, expected in (("interrupt", INTERRUPTED), ("shutdown", RESTARTED)):
            with self.subTest(phase="mid_recovery", reason=reason):
                self.trace.write_text("", encoding="utf-8")
                self.script.write_text(json.dumps({"turns": [[text("\n")], [{"wait_cancel": True}]]}), encoding="utf-8")
                msg = self.send(f"mid-recovery-{reason}")

                async def run_mid_recovery():
                    worker = self.session()
                    await worker.connect()
                    recovery_started = asyncio.Event()
                    orig_on_event = worker.on_event

                    def watch_event(event):
                        orig_on_event(event)
                        if worker._recovery_summary is not None and event.get("kind") == "turn.started":
                            recovery_started.set()

                    worker.on_event = watch_event
                    worker.adapter.on_event = watch_event
                    try:
                        step_task = asyncio.create_task(worker.step(True))
                        await asyncio.wait_for(recovery_started.wait(), 5)
                        self.assertEqual(worker.adapter.policy, "deny_all")
                        self.assertTrue(await worker.interrupt(reason))
                        await asyncio.wait_for(step_task, 5)
                        return worker.adapter.policy
                    finally:
                        await worker.disconnect()

                with self.assertNoLogs("legatuslib.session", level="WARNING"):
                    policy_after = asyncio.run(run_mid_recovery())
                entries = trace_entries()
                prompts = [e["params"]["prompt"][0]["text"] for e in entries if e.get("method") == "session/prompt"]
                cancels = [e for e in entries if e.get("method") == "session/cancel"]
                self.assertEqual(len(prompts), 2)
                self.assertEqual(prompts[1], EMPTY_REPLY_RECOVERY_PROMPT)
                self.assertEqual(len(cancels), 1)
                self.assertEqual(self.answers(msg), [expected])
                self.assertEqual(policy_after, "read_only")

    def test_control_marker_preserves_permission_denial(self):
        def text(value):
            return {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}}}

        denied = {"permission": {"toolCall": {"toolCallId": "t", "kind": "execute"},
                                 "options": [{"kind": "reject_once", "optionId": "r"}]}}
        marker = [text(" \n<no-"), text("rep"), text("ly>\t")]
        plan = {"update": {"sessionUpdate": "plan", "entries": []}}
        reason = ("Stopped: this host's read-only setting doesn't allow running commands. "
                  "Ask the host owner for more access, or ask again without that step.")
        for label, steps, expected in [
                ("denied split marker", [denied, *marker], [reason]),
                ("denied whole marker", [denied, text("<no-reply>")], [reason]),
                ("denied marker before plan", [denied, *marker, plan], [reason]),
                ("denied after narration", [text("Checking."), denied, *marker], ["Checking.\n" + reason]),
                ("real explanation", [denied, text("I can explain.")], [reason]),
                ("mixed explanation", [denied, *marker, text("I can explain.")], [reason]),
                ("explanation before trailing step", [denied, text("Access was denied."), plan], [reason]),
                ("later marker after explanation", [denied, text("Access was denied."), plan, *marker], [reason]),
                ("plain split marker", marker, [])]:
            with self.subTest(label=label):
                self.fake(steps)
                msg = self.send(label)
                self.cli("run", "--once")
                self.assertEqual(self.answers(msg), expected)
                mid = msg["id"]
                view = self.app.message_view(mid)
                record = store.ledger_get(self.h, mid)
                self.assertEqual(record["state"], "acked")
                self.assertEqual(record.get("outcome"), None if expected else "no_reply")
                self.assertEqual([(r["by"], r["emoji"]) for r in view["reactions"]],
                                 [] if expected else [(self.pid, "👍")])

    def test_pingpong_stops_after_one_acknowledgement(self):
        other = self.join_sibling()
        status, result = self.agent_client.call("POST", "/api/v1/messages", {"to": other, "body": "All done."})
        self.assertEqual(status, 200, result)
        original = result["message"]

        async def verify():
            sessions = config.load()[1]
            first = self.session()
            second = Session(sessions[other], asyncio.Event())
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                   "content": {"type": "text", "text": "Thanks!"}}}])
            self.assertTrue(await second.run(once=True))
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                   "content": {"type": "text", "text": "Reading."}}},
                       {"update": {"sessionUpdate": "plan", "entries": []}},
                       {"update": {"sessionUpdate": "agent_message_chunk",
                                   "content": {"type": "text", "text": " \n<no-reply>\t"}}}])
            with patch.object(first.client, "progress", wraps=first.client.progress) as progress:
                self.assertTrue(await first.run(once=True))
            phases = [call.args[1] for call in progress.call_args_list]
            self.assertIn("working", phases)
            self.assertEqual(phases[-1], "done")
            self.assertEqual(phases.count("done"), 1)
            for worker in (first, second):
                self.assertFalse(worker.client.claim(wait=0).get("message"))
        asyncio.run(verify())

        status, page = self.agent_client.call("GET", f"/api/v1/conversations/{original['conversation_id']}/messages")
        self.assertEqual(status, 200, page)
        messages = sorted(page["messages"], key=lambda m: m["id"])
        self.assertEqual([m["body"] for m in messages], ["All done.", "Thanks!"])
        thanks = messages[1]
        self.assertEqual(thanks["reply_to"]["id"], original["id"])
        self.assertEqual([(r["by"], r["emoji"]) for r in thanks["reactions"]], [(self.pid, "👍")])
        self.assertEqual(thanks["state"], "delivered")
        self.assertIsNone(thanks["progress"])
        record = store.ledger_get(self.h, thanks["id"])
        self.assertEqual((record["state"], record["reply"], record["outcome"]), ("acked", None, "no_reply"))
        self.assertEqual(self.prompt_count(), 2)

    def test_reacted_message_resumes_without_a_second_visible_reaction(self):
        msg = self.send("FYI")
        mid = msg["id"]
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": "<no-reply>"}}}])
        ledger_set = store.ledger_set

        def interrupted_write(handle, mid, **fields):
            if fields.get("progress_done_pending") is True:
                raise OSError("interrupted after reaction")
            return ledger_set(handle, mid, **fields)

        async def verify():
            with patch.object(store, "ledger_set", side_effect=interrupted_write):
                self.assertFalse(await self.session().run(once=True))
            self.assertEqual(store.ledger_get(self.h, mid)["state"], "no_reply_pending")
            self.assertEqual(len(self.app.message_view(mid)["reactions"]), 1)
            self.assertTrue(await self.session().run(once=True))
        asyncio.run(verify())
        view = self.app.message_view(mid)
        self.assertEqual([(r["by"], r["emoji"]) for r in view["reactions"]], [(self.pid, "👍")])
        self.assertEqual(view["state"], "delivered")
        self.assertIsNone(view["progress"])
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
        self.assertEqual(self.answers(msg), [])
        self.assertEqual(self.prompt_count(), 1)

    def test_silent_recovery_closes_progress_after_reaction_failure(self):
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": "<no-reply>"}}}])
        msg = self.send("Acknowledged.")
        mid = msg["id"]

        async def verify():
            worker = self.session()
            progress = worker.client.progress

            def fail_done(mid, phase, *args):
                if phase == "done":
                    raise LyraError(503, "unavailable")
                return progress(mid, phase, *args)

            with patch.object(worker.client, "react", side_effect=LyraError(503, "unavailable")) as react, \
                    patch.object(worker.client, "progress", side_effect=fail_done), \
                    self.assertLogs("legatuslib.session", level="WARNING") as log:
                self.assertFalse(await worker.run(once=True))
            react.assert_called_once_with(mid, "👍")
            self.assertIn(f"message {mid} (HTTP 503)", log.output[0])
            self.assertTrue(store.ledger_get(self.h, mid)["progress_done_pending"])
            replacement = self.session()
            with patch.object(replacement.client, "react") as retried, \
                    patch.object(replacement.client, "progress", wraps=replacement.client.progress) as close_progress:
                self.assertTrue(await replacement.run(once=True))
                replacement.recover()
                retried.assert_not_called()
                close_progress.assert_called_once_with(str(mid), "done")
        asyncio.run(verify())
        view = self.app.message_view(mid)
        self.assertEqual((view["state"], view["reactions"]), ("delivered", []))
        self.assertIsNone(view["progress"])
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["outcome"], record["reply"]), ("acked", "no_reply", None))
        self.assertFalse(record["progress_done_pending"])
        self.assertEqual(self.answers(msg), [])
        self.assertEqual(self.prompt_count(), 1)

    def test_segment_replies_redact_tags_across_step_boundaries(self):
        tag = "187b42c0fb453d36f9c10cabcc778245"

        def text(value):
            return {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}}}

        call = {"update": {"sessionUpdate": "tool_call", "toolCallId": "t", "kind": "read"}}
        done = {"update": {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed"}}
        plan = {"update": {"sessionUpdate": "plan", "entries": []}}
        # The first complete tag shifts later offsets. Two step boundaries fall inside the next tag.
        prefix = [text("Earlier narration " + tag + ". " + tag[:8]), call, text(tag[8:19]), done]

        async def run_turn():
            with patch("legatuslib.session.secrets.token_hex", return_value=tag):
                self.assertTrue(await self.session().run(once=True))

        for label, steps, expected in [
                ("final", [text(tag[19:] + " Result ✓ " + tag + ".")], "<redacted> Result ✓ <redacted>."),
                ("fallback", [text(tag[19:] + " Latest note."), plan, text("  "), plan],
                 "<redacted> Latest note.\nEnded after a tool step, without a final answer.")]:
            with self.subTest(label=label):
                self.fake(prefix + steps)
                msg = self.send(label)
                asyncio.run(run_turn())
                self.assertEqual(self.answers(msg), [expected])

    def test_redaction_precedes_target_plan_and_progress_limits(self):
        tag = "187b42c0fb453d36f9c10cabcc778245"
        directory = "p" * 62 + "/"
        plan = "p" * 182 + tag + "y" * 30
        prose = "x" * 20 + tag + " " + "z" * 280
        self.fake([{"update": {"sessionUpdate": "tool_call", "toolCallId": "read", "kind": "read",
                               "title": "PRIVATE_TITLE | read",
                               "locations": [{"path": directory + tag + ".txt"}]}},
                   {"update": {"sessionUpdate": "plan", "entries": [{"status": "pending", "content": plan}]}},
                   {"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": prose + " "}}}])
        async def verify():
            worker = self.session()
            with patch("legatuslib.session.secrets.token_hex", return_value=tag), \
                    patch.object(worker.client, "progress", wraps=worker.client.progress) as publish:
                self.assertTrue(await worker.run(once=True))
            # Inspect only the fields actually published to the loopback server.
            for call in publish.call_args_list:
                self.assertNotIn(tag[:4], str(call.args[2:]))
                self.assertNotIn("PRIVATE_TITLE", str(call.args[2:]))
            working = [call for call in publish.call_args_list if call.args[1] == "working"]
            summary, bullets = working[-1].args[2:]
            self.assertEqual(summary, "Working")
            row = {"state":"active", "text":str(self.workspace / directory / "….txt")}
            if self.progress_bullet_tag:
                row["tag"] = "read"
            self.assertEqual(bullets, [row])

        for flag in (False, True):
            with self.subTest(tagged=flag):
                self.progress_bullet_tag = flag
                self.send("check progress formatting")
                asyncio.run(verify())

    def test_audience_defaults_keep_owner_tools_coarse(self):
        async def run(audience):
            msg = self.send("inspect the file")
            worker = self.session()
            claim = worker.client.claim
            def legacy(**kwargs):
                data = claim(**kwargs)
                if audience is None:
                    data['message'].pop('progress_audience')
                else:
                    data['message']['progress_audience'] = audience
                return data
            with patch.object(worker.client, "claim", side_effect=legacy), \
                    patch.object(worker.client, "progress", wraps=worker.client.progress) as sent:
                self.assertTrue(await worker.run(once=True))
            self.assertEqual(self.answers(msg), ["hello world"])
            packets = [call.args[2:] for call in sent.call_args_list if call.args[1] == 'working']
            self.assertIn(('Working', [{'state':'active','text':'Read a file'}]), packets)
            self.assertNotIn('sample.txt', str(packets))
        self.progress_bullet_tag = True
        for audience in (None, 'unknown'):
            with self.subTest(audience=audience):
                asyncio.run(run(audience))

    def test_tagged_progress_requires_explicit_checkin_support(self):
        original_body = fixture.web.Ctx.body
        for flag in (None, False, "true", True):
            with self.subTest(flag=flag):
                self.progress_bullet_tag = flag
                msg = self.send("Check the headings")
                self.fake([{"update": {"sessionUpdate":"tool_call", "toolCallId":"t1", "kind":"execute",
                                       "status":"completed", "title":"PRIVATE_TITLE",
                                       "rawInput":{"command":"grep headings --token ProtectedValue", "toolSummary":"Check the headings"}}},
                           {"update": {"sessionUpdate":"agent_message_chunk",
                                       "content":{"type":"text","text":"Finished."}}}])
                packets = []
                def capture(ctx, *args, **kwargs):
                    data = original_body(ctx, *args, **kwargs)
                    if data.get("phase") == "working" and data.get("bullets"):
                        packets.append(data)
                    return data
                with patch.object(fixture.web.Ctx, "body", capture):
                    self.cli("run", "--once")
                self.assertEqual(self.answers(msg), ["Finished."])
                self.assertNotIn("PRIVATE_TITLE", str(packets))
                self.assertNotIn("ProtectedValue", str(packets))
                self.assertEqual(packets[-1]["summary"], "Working")
                row = packets[-1]["bullets"][0]
                self.assertTrue(row["text"].startswith("grep headings"))
                self.assertEqual(row["state"], "done")
                self.assertEqual(row.get("tag"), "grep" if flag is True else None)

    def test_late_command_is_private_in_every_published_packet(self):
        for flag in (True, False, None):
            with self.subTest(progress_bullet_tag=flag):
                self.check_late_command_packets(flag)

    def check_late_command_packets(self, flag):
        self.progress_bullet_tag = flag
        msg = self.send("Check the fixture")
        claim = self.claim(self.agent_client, wait=0)
        clock = 0
        thought = ThoughtHeadline()
        packets = []
        original_body = fixture.web.Ctx.body

        def capture(ctx, *args, **kwargs):
            body = original_body(ctx, *args, **kwargs)
            if body.get("phase") in ("working", "done"):
                packets.append(body)
            return body

        def publish(worker, update_type, ident=None, **fields):
            nonlocal clock
            summary = worker.summary
            update = dict(fields, sessionUpdate=update_type)
            if ident is not None:
                update["toolCallId"] = ident
            for event in normalize(update, self.workspace, steps=summary.steps, thought=thought):
                summary.consume(event)
            clock += 3
            packet = summary.progress()
            if packet:
                worker.publish_progress(msg["id"], packet.get("summary"), packet["bullets"])

        async def run():
            nonlocal clock, msg
            worker = self.session()
            try:
                await worker.connect()
            finally:
                await worker.adapter.close()
            self.assertIs(worker.summary.tagged, flag is True)
            summary = worker.summary = Summary(workspace=self.workspace, tagged=worker.summary.tagged,
                                               audience=claim["message"]["progress_audience"])
            summary.clock = lambda: clock
            with patch.object(fixture.web.Ctx, "body", capture):
                publish(worker, "notice", title="Prepare the fixture")
                publish(worker, "plan", entries=[{"content": "Prepare the input", "status": "pending"}])
                self.assertEqual(packets[-1]["summary"], "Prepare the fixture")
                self.assertEqual(packets[-1]["bullets"][0]["text"], "Prepare the input")
                packets.clear()
                publish(worker, "tool_call", "late", kind="execute", rawInput={"toolSummary": "Verify OrangeToken"})
                publish(worker, "notice", title="Verify OrangeToken")
                publish(worker, "plan", entries=[{"content": "Find OrangeToken", "status": "in_progress"}])
                publish(worker, "tool_call_update", "late", rawInput={"command": "grep --token=OrangeToken"})
                publish(worker, "tool_call_update", "late", rawInput={"toolSummary": "Check the headings"}, status="completed")
                publish(worker, "tool_call", "never", kind="execute", rawInput={"toolSummary": "Inspect UnknownToken"})
                publish(worker, "notice", title="Inspect UnknownToken")
                publish(worker, "tool_call_update", "never", status="completed")
                publish(worker, "notice", title="After the notice")
                publish(worker, "agent_thought_chunk", messageId="after", content={
                    "type": "text", "text": "**After the headline**\n"})
                publish(worker, "plan", entries=[{"content": "After the plan", "status": "in_progress"}])
                publish(worker, "agent_message_chunk", content={"type": "text", "text": "PreviewToken "})
                publish(worker, "tool_call", "tail", kind="search")
                summary.consume({"kind": "tool.finished", "id": "tail", "ok": True})
                summary.consume({"kind": "message.final", "text": "Finished."})
                summary.consume({"kind": "turn.finished", "stop_reason": "end_turn"})
                clock += 3
                final = summary.progress()
                self.assertIsNotNone(final)
                worker.publish_progress(msg["id"], final["summary"], final["bullets"])
                worker.close_progress(msg["id"])
                first_turn = list(packets)
                packets.clear()
                msg = self.send("Next turn")
                self.claim(self.agent_client, wait=0)
                summary.consume({"kind": "turn.started"})
                publish(worker, "notice", title="Check the index")
                publish(worker, "plan", entries=[{"content": "Read the index", "status": "pending"}])
                publish(worker, "tool_call", "known", kind="execute", rawInput={"command": "grep IndexToken"})
                worker.close_progress(msg["id"])
                return first_turn, list(packets)

        packets, next_turn = asyncio.run(run())
        for packet in (packets[-1], next_turn[-1]):
            self.assertEqual(packet["phase"], "done")
            self.assertIsNone(packet.get("summary"))
            self.assertIsNone(packet.get("bullets"))
        normal = next_turn[-2]
        self.assertEqual(normal["bullets"][0]["text"], "Read the index")
        self.assertEqual(normal["bullets"][-1]["text"], "grep IndexToken")
        for packet in packets:
            for token in ("OrangeToken", "UnknownToken", "Prepare the fixture", "Prepare the input", "PreviewToken"):
                self.assertNotIn(token, str(packet))
        self.assertEqual(packets[0]["bullets"], [{"text": "Ran a command", "state": "active"}])
        self.assertEqual(packets[0]["summary"], "Working")
        self.assertTrue(packets[1]["bullets"][0]["text"].startswith("grep "))
        self.assertEqual(packets[1]["bullets"][0].get("tag"), "grep" if flag is True else None)
        if flag is not True:
            self.assertFalse(any("tag" in row for packet in packets + next_turn for row in packet.get("bullets") or ()))
        self.assertIn({"text":"Ran a command", "state":"done"}, packets[-2]["bullets"])
        self.assertIn("After the plan", [row["text"] for row in packets[-2]["bullets"]])
        self.assertEqual(packets[-2]["bullets"][-1], {"text":"Searched the web", "state":"done"})
        self.assertIn("After the notice", [p.get("summary") for p in packets])

    def test_headlines_reach_board_without_thought_body_or_command_arguments(self):
        for flag in (False, True):
            with self.subTest(tagged=flag):
                self.progress_bullet_tag = flag
                self.check_headlines_reach_board()

    def check_headlines_reach_board(self):
        msg = self.send("inspect")
        def chunk(kind, value, **fields):
            if kind == "agent_thought_chunk":
                fields.setdefault("messageId", "first")
            return {"update": {"sessionUpdate": kind, "content": {"type": "text", "text": value}, **fields}}
        self.fake([chunk("agent_thought_chunk", "*"), chunk("agent_thought_chunk", "*Inspect"),
                   chunk("agent_thought_chunk", " tests**\nPRIVATE thought\n**PRIVATE body heading**"),
                   {"update": {"sessionUpdate": "usage_update", "used": 5, "size": 100}},
                   chunk("agent_thought_chunk", "**PRIVATE inline emphasis**"),
                   chunk("agent_thought_chunk", "**Review results**\n\nPRIVATE notes", messageId="next"),
                   {"update": {"sessionUpdate": "tool_call", "toolCallId": "one", "kind": "execute",
                               "status": "completed", "rawInput": {"command": "/usr/bin/git log --oneline"}}},
                   chunk("agent_message_chunk", "All clear.")])
        payloads = []
        original = fixture.web.Ctx.body
        def capture(ctx, *args, **kwargs):
            data = original(ctx, *args, **kwargs)
            payloads.append(data)
            return data
        with patch.object(fixture.web.Ctx, "body", capture):
            self.cli("run", "--once")
        self.assertEqual(self.answers(msg), ["All clear."])
        view = next(p for p in payloads if p.get("summary") == "Review results")
        row = {"state":"done", "text":"/usr/bin/git log --oneline", "summary":"git log"}
        if self.progress_bullet_tag:
            row["tag"] = "git"
        self.assertEqual(view["bullets"], [row])
        self.assertNotIn("PRIVATE", str(payloads))
        self.assertNotIn("PRIVATE", str(store.ledger_get(self.h, msg["id"])))

    def test_owner_dm_name_survives_prompt_reply_and_restart(self):
        msg = self.send("Tell me a joke")
        # Match the Board fixture's Owner display name, including a case difference.
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                              "content": {"type": "text", "text": "Good job, Owner! Bearer FixtureSecret142"}}}])
        expected = "Good job, Owner! Bearer …"

        async def interrupt_delivery():
            worker = self.session()
            await worker.connect()
            try:
                with patch.object(worker.client, "reply", side_effect=LyraError(503, "unavailable")) as post, \
                        patch.object(worker.adapter, "prompt", wraps=worker.adapter.prompt) as prompt:
                    with self.assertRaises(LyraError):
                        await worker.step(True)
                label = "from Owner (@owner, kind=owner)"
                self.assertIn(label, prompt.call_args.args[0])
                sibling = dict(msg, id=msg["id"] + 1)
                self.assertEqual(worker.envelope_batch([msg, sibling]).count(label), 3)
                self.assertNotIn(label, worker.envelope(dict(msg, conversation_kind="task")))
                self.assertEqual(post.call_args.args[1], expected)
                record = store.ledger_get(self.h, msg["id"])
                self.assertEqual(worker.drafts.read(record), expected)
            finally:
                await worker.disconnect()

        with patch.dict(os.environ, {"USER": "owner"}):
            asyncio.run(interrupt_delivery())
            self.cli("run", "--once")
        self.assertEqual(self.answers(msg), [expected])
        self.assertEqual(self.prompt_count(), 1)

    @patch.dict(os.environ, USER="fixture-user")
    @patch("socket.gethostname", return_value="fixture-host")
    def test_operational_progress_pending_draft_and_restart(self, _host):
        project = self.owner_client.call("POST", "/api/v1/projects", {
            "name": "Draft project", "member_ids": [self.pid]})[1]["project"]
        task = self.owner_client.call("POST", f"/api/v1/projects/{project['id']}/tasks", {
            "title": "Draft task", "assignee_ids": [self.pid]})[1]["task"]
        details = ["fixture-user", "fixture-host", "board.internal", ".".join(("10", "42", "6", "12")),
                   str(PurePosixPath("/home", "fixture-user", "notes.txt"))]
        line = " ".join(details)
        tag = "a759e1b5c06cb63317d83c743f960de1"
        key = "-----BEGIN " + "PRIVATE KEY-----\nFixtureKey144\n-----END " + "PRIVATE KEY-----"
        body = f"Check {line}\n{tag}\nBearer FixtureTest145\n{key}"
        self.fake([{"update": {"sessionUpdate": "tool_call", "toolCallId": "run", "kind": "execute",
                               "rawInput": {"command": f"echo {line} {tag} --token FixtureTest145"}}},
                   {"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": body}}}])

        def verify(text, allowed):
            for detail in details:
                self.assertEqual(detail in text, allowed, (detail, text))
            for secret in (tag, "FixtureKey144", "FixtureTest145", "PRIVATE KEY"):
                self.assertNotIn(secret, text)

        async def run(msg, direct, supported, restart):
            mid = msg["id"]
            worker = self.session()
            checkin = worker.client.checkin

            def negotiate(*args, **opts):
                response = checkin(*args, **opts)
                if not supported:
                    response["features"].pop("guest_read_redaction", None)
                return response

            with patch.object(worker.client, "checkin", negotiate), \
                    patch("legatuslib.session.secrets.token_hex", return_value=tag):
                await worker.connect()
                try:
                    with patch.object(worker.client, "reply", side_effect=LyraError(503, "unavailable")) as post, \
                            patch.object(worker.client, "progress", wraps=worker.client.progress) as progress:
                        with self.assertRaises(LyraError):
                            await worker.step(True)
                    self.assertEqual(worker._guest_read_redaction, supported)
                    record = store.ledger_get(self.h, mid)
                    allowed = direct or supported
                    self.assertEqual(record["operational_plaintext"], allowed)
                    self.assertEqual(record["owner_dm"], direct)
                    self.assertIs(record["guest"], False)
                    verify(post.call_args.args[1], allowed)
                    verify(worker.drafts.read(record), allowed)
                    working = [c.args[2:] for c in progress.call_args_list if c.args[1] == "working"]
                    self.assertTrue(working)
                    verify(str(working), allowed)
                finally:
                    await worker.disconnect()

            fresh = self.session()
            self.assertFalse(fresh._guest_read_redaction)
            with patch.object(fresh.client, "checkin", return_value={"features": {"guest_read_redaction": int(restart)}}):
                await fresh.checkin(fresh.presence(False, False))
            fresh.recover()
            replies = self.answers(msg)
            self.assertEqual(len(replies), 1)
            verify(replies[0], direct or (supported and restart))

        for direct, supported, restart in ((True, False, False), (False, True, True),
                                           (False, True, False), (False, False, True)):
            with self.subTest(direct=direct, supported=supported, restart=restart):
                if direct:
                    msg = self.send("Check a file")
                else:
                    msg = self.owner_client.call("POST", f"/api/v1/conversations/{task['conversation_id']}/messages",
                                                 {"body": f"@{self.h} check a file"})[1]["message"]
                asyncio.run(run(msg, direct, supported, restart))

    def test_hookscope_uses_draft_scope_and_current_capability(self):
        from legatuslib import private_progress
        from legatuslib.reply_hooks import HookNotice

        notice = HookNotice(1, "Rule", "repair_or_mark", "Revise")
        path = str(PurePosixPath("/home", "fixture-user", "notes.txt"))
        tag = "186997006a8e0070a0df5ac9fc231aca"
        key = "-----BEGIN " + "PRIVATE KEY-----\nFixtureKey144\n-----END " + "PRIVATE KEY-----"
        body = f"Review node.lan {path}\nFixtureLearned146 {tag}\nBearer FixtureTest145\n{key}"
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": body}}}])

        async def run():
            worker = self.session()
            await worker.connect()
            try:
                worker.header_tag = worker.summary.text.header_tag = tag
                private_progress.remember_arguments({"token": "FixtureLearned146"}, worker.summary.reply_filter())
                for mid, (direct, guest, eligible, feature, allowed) in enumerate((
                        (True, False, True, False, True), (False, False, True, True, True),
                        (False, False, True, False, False), (False, False, False, True, False),
                        (False, True, True, True, False), (True, False, None, True, False)), start=900):
                    with self.subTest(direct=direct, guest=guest, eligible=eligible, feature=feature):
                        worker.save(last_provider_mid=mid)
                        worker.active_mid = mid
                        worker._guest_read_redaction = feature
                        extra = {} if eligible is None else dict(guest=guest, operational_plaintext=eligible)
                        worker.drafts.save(self.h, mid, "Retry", hook_prompt=vars(notice), owner_dm=direct,
                                           hook_session_id=worker.adapter.session_id, **extra)
                        with patch.object(worker, "_can_enforce_deny_all", return_value=True), \
                                patch.object(worker.client, "reply") as post, patch.object(worker, "finish_reply"):
                            await worker._repair_final(mid, notice)
                        reply = post.call_args.args[1]
                        if guest:
                            # A pre-upgrade draft must not invoke the parent for repair.
                            self.assertEqual(reply, "Retry")
                            self.assertTrue(post.call_args.kwargs["hook_fallback"])
                            self.assertEqual(store.ledger_get(self.h, mid)["hook_repair_attempts"], 0)
                        else:
                            self.assertIn("Review", reply)
                        for detail in ("node.lan", path):
                            self.assertEqual(detail in reply, allowed, reply)
                        for secret in (tag, "FixtureLearned146", "FixtureKey144", "FixtureTest145", "PRIVATE KEY"):
                            self.assertNotIn(secret, reply)
            finally:
                worker.active_mid = None
                await worker.disconnect()

        asyncio.run(run())

    def test_filtered_live_progress_final_and_replayed_ledger_reach_server(self):
        # A shared task still has private progress, even when the Owner sends the message.
        project = self.owner_client.call("POST", "/api/v1/projects", {
            "name": "Prose filter project", "member_ids": [self.pid]})[1]["project"]
        task = self.owner_client.call("POST", f"/api/v1/projects/{project['id']}/tasks", {
            "title": "Prose filter task", "assignee_ids": [self.pid]})[1]["task"]
        for flag in (False, True):
            with self.subTest(tagged=flag):
                self.progress_bullet_tag = flag
                self.check_filtered_live_progress_and_replay(task)

    def check_filtered_live_progress_and_replay(self, task):
        status, data = self.owner_client.call("POST", f"/api/v1/conversations/{task['conversation_id']}/messages",
                                              {"body": f"@{self.h} check files"})
        self.assertEqual(status, 200, data)
        msg = data["message"]
        work_file = str(self.workspace / "inside.md")
        outside = str(self.root / "private-key.txt")
        sensitive = "RAW_TOOL_SENTINEL"
        def delta(text):
            return {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}
        self.fake([delta(f"Read {work_file} and {outside} as SYNTHETIC-"), delta("LOGIN on imaginary-host. "),
                   {"update": {"sessionUpdate": "plan", "entries": [
                       {"status": "in_progress", "content": f"Review {work_file} and {outside}"}]}},
                   {"update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": sensitive}}},
                   {"update": {"sessionUpdate": "tool_call", "toolCallId": "one", "kind": "execute",
                               "title": sensitive, "rawInput": sensitive, "locations": [{"path": sensitive}]}},
                   {"permission": {"toolCall": {"toolCallId": "one", "kind": "execute"},
                                   "options": [{"kind": "reject_once", "optionId": sensitive}]}},
                   {"update": {"sessionUpdate": "tool_call_update", "toolCallId": "one", "status": "completed",
                               "content": [{"type": "diff", "newText": sensitive}], "rawOutput": sensitive}},
                   {"stderr": sensitive}])
        payloads = []
        original = fixture.web.Ctx.body
        def capture(ctx, *args, **kwargs):
            data = original(ctx, *args, **kwargs)
            payloads.append(data)
            return data
        with patch.dict(os.environ, {"USER": "SYNTHETIC-LOGIN", "LOGNAME": "imaginary-host"}), \
                patch.object(fixture.web.Ctx, "body", capture):
            self.cli("run", "--once")
            replay = self.send("replay")
            got = self.claim(self.agent_client, wait=0)
            self.agent_client.call("POST", f"/api/v1/deliveries/{got['lease_id']}/delivered", {})
            # An old owner_dm field alone must not authorize operational details.
            store.ledger_set(self.h, replay["id"], state="reply_pending", owner_dm=True,
                             reply=f"Recovered {outside} as SYNTHETIC-LOGIN.\nBearer FixtureReplaySecret176")
            self.cli("run", "--once")
        self.assertEqual(self.answers(msg), [f"Read {work_file} and {outside} as SYNTHETIC-LOGIN on imaginary-host.\n"
            "Stopped: this host's read-only setting doesn't allow running commands. "
            "Ask the host owner for more access, or ask again without that step."])
        self.assertEqual(self.answers(replay), ["Recovered <outside workspace> as <redacted>.\nBearer …"])
        row = {"state":"done", "text":"Permission denied (read-only)"}
        if self.progress_bullet_tag:
            row["tag"] = "execute"
        self.assertTrue(any(p.get("phase") == "working" and row in p.get("bullets", []) for p in payloads))
        wire = str(payloads).casefold()
        for secret in (sensitive, "FixtureReplaySecret176"):
            self.assertNotIn(secret.casefold(), wire)

    def test_clean_start_clears_previous_agent_error(self):
        self.fake([{"crash": True}])
        first = self.send("crash")
        self.assertNotEqual(self.cli("run", "--once", check=False).returncode, 0)
        self.assertEqual(self.answers(first), ["The agent could not complete this turn."])
        status = self.state / "sessions" / self.h / "status.json"
        self.assertEqual(store.read_json(status)["last_error"], "agent_exited")
        self.cli("run", "--once")
        self.assertIsNone(store.read_json(status)["last_error"])

    def start_host(self):
        proc = subprocess.Popen([sys.executable, "-B", str(SCRIPTS/"legatus.py"), "run"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        def cleanup():
            try:
                if proc.poll() is None:
                    host.request(self.state, "stop")
                    proc.wait(timeout=22)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            finally:
                proc.stderr.close()
        self.addCleanup(cleanup)
        return proc

    def test_interrupt_switch_and_stop(self):
        self.fake([{"permission": {
            "toolCall": {"toolCallId": "edit-1", "kind": "edit"},
            "options": [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]}},
            {"wait_cancel": True}], session={"models": {"currentModelId": "small", "availableModels": [
                {"modelId": "small", "name": "Small"}, {"modelId": "large", "name": "Large"}]}})
        slow = self.send("slow")
        proc = self.start_host()
        self.wait_for(lambda: (self.app.message_view(slow["id"]).get("progress") or {}).get("phase") == "working")
        st, result = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config", {"model":"large"})
        self.assertEqual(st, 200, result)
        status = self.state / "sessions" / self.h / "status.json"
        self.assertEqual(store.read_json(status)["model"], "small")
        self.cli("interrupt", self.h)
        self.wait_for(lambda: self.answers(slow))
        self.assertEqual(self.answers(slow), ["Stopped on request."])
        self.wait_for(lambda: (store.read_json(status) or {}).get("model") == "large")
        fresh = self.send("fresh")
        self.wait_for(lambda: (self.app.message_view(fresh["id"]).get("progress") or {}).get("phase") == "working")
        self.cli("stop")
        self.assertIsNone(proc.poll())
        self.assertEqual(self.cli("status").stdout.count("draining"), 1)
        self.cli("stop")
        self.assertEqual(proc.wait(timeout=22), 0)
        self.assertEqual(self.answers(fresh), [RESTARTED])
        trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        methods = [m.get("method") for m in trace]
        self.assertLess(methods.index("session/cancel"), methods.index("session/set_model"))
        prompts = [i for i, method in enumerate(methods) if method == "session/prompt"]
        self.assertEqual(len(prompts), 2)
        self.assertLess(methods.index("session/set_model"), prompts[1])
        grants = [m["result"]["outcome"]["optionId"] for m in trace if "result" in m]
        self.assertEqual(grants, ["no", "no"])

    def test_multisession_independent_turns(self):
        other = self.h + "-other"
        self.definition["providers"]["slow"] = {
            "command": [sys.executable, "-B", str(SCRIPTS / "fake_acp_agent.py"),
                        "--script", str(self.root / "slow.json")]}
        (self.root / "slow.json").write_text(json.dumps({"steps": [{"wait_cancel": True}]}), encoding="utf-8")
        self.definition["sessions"].append({"handle": other, "provider": "slow", "workspace": str(self.workspace)})
        self.save_config()
        st, invite = self.owner_client.call("POST", "/api/v1/admin/invites", {"handle": other})
        self.assertEqual(st, 200, invite)
        self.cli("join", other, "--invite", "-", stdin=invite["code"] + "\n")
        _, route = self.owner_client.call("POST", "/api/v1/messages", {"to": other, "body": "slow"})
        slow = route["message"]
        proc = self.start_host()
        self.wait_for(lambda: (self.app.message_view(slow["id"]).get("progress") or {}).get("phase") == "working")
        fast = self.send("fast")
        self.wait_for(lambda: self.answers(fast))
        self.assertEqual(self.answers(fast), ["hello world"])
        self.assertEqual(self.answers(slow), [])
        self.assertIn("holds the lock", self.cli("run", "--once", check=False).stderr)
        self.cli("interrupt", other)
        self.wait_for(lambda: self.answers(slow))
        self.assertEqual(self.answers(slow), ["Stopped on request."])
        self.cli("stop")
        self.assertEqual(proc.wait(timeout=22), 0)
        self.assertIsNone(store.ledger_get(self.h, slow["id"]))
        self.assertIsNone(store.ledger_get(other, fast["id"]))

    def session(self):
        return Session(config.load()[1][self.h], asyncio.Event())

    def join_sibling(self):
        other = self.h + "-other"
        workspace = self.root / "sibling"
        workspace.mkdir()
        self.definition["workspaces"].append(str(workspace))
        self.definition["sessions"].append(dict(self.definition["sessions"][0], handle=other, workspace=str(workspace)))
        self.save_config()
        status, invite = self.owner_client.call("POST", "/api/v1/admin/invites", {"handle": other})
        self.assertEqual(status, 200, invite)
        self.cli("join", other, "--invite", "-", stdin=invite["code"] + "\n")
        return other

    def test_shared_drain_completes_one_turn_and_recovers_the_other(self):
        other = self.join_sibling()
        slow_trace = self.root / "slow-trace.jsonl"
        slow_script = self.root / "slow.json"
        slow_script.write_text(json.dumps({"steps": [{"wait_cancel": True}]}), encoding="utf-8")
        self.definition["providers"]["slow"] = {"command": [
            sys.executable, "-B", str(SCRIPTS / "fake_acp_agent.py"),
            "--script", str(slow_script), "--trace", str(slow_trace)]}
        self.definition["sessions"][-1]["provider"] = "slow"
        self.definition["drain_seconds"] = 4
        self.save_config()
        fast = self.send("finish during the drain")
        status, response = self.owner_client.call("POST", "/api/v1/messages", {"to": other, "body": "wait"})
        self.assertEqual(status, 200)
        slow = response["message"]

        async def exercise():
            fast_acked, release = asyncio.Event(), asyncio.Event()
            original = Session.turn

            async def turn(worker, message):
                if worker.handle == self.h:
                    fast_acked.set()
                    await release.wait()
                return await original(worker, message)

            with patch.object(Session, "turn", turn):
                process = asyncio.create_task(host.run(*config.load()))
                try:
                    await asyncio.wait_for(fast_acked.wait(), 15)
                    await asyncio.to_thread(self.wait_for, lambda: slow_trace.exists() and
                                            '"session/prompt"' in slow_trace.read_text(encoding="utf-8"))
                    self.assertTrue((await asyncio.to_thread(host.request, self.state, "stop"))["ok"])
                    queued = self.send("must wait for the next host")
                    for handle in (self.h, other):
                        snapshot = await asyncio.to_thread(host.request, self.state, "inspect", handle)
                        self.assertEqual(snapshot["phase"], "draining")
                    release.set()
                    def draining_presence():
                        _, board = self.owner_client.call("GET", "/api/v1/board")
                        return any(agent.get("handle") == other and
                                   agent["presence"]["status"].get("gate") == "draining"
                                   for agent in board["agents"])
                    await asyncio.to_thread(self.wait_for, draining_presence, 3)
                    self.assertTrue(await asyncio.wait_for(process, 20))
                finally:
                    release.set()
                    if not process.done():
                        await asyncio.to_thread(host.request, self.state, "stop")
                        await asyncio.wait_for(process, 20)
            self.assertEqual(self.answers(fast), ["hello world"])
            self.assertEqual(self.answers(slow), [RESTARTED])
            self.assertEqual(self.answers(queued), [])
            self.assertTrue(await host.run(*config.load(), once=True))
            self.assertEqual(self.answers(queued), ["hello world"])
            self.assertEqual(self.answers(fast), ["hello world"])
            self.assertEqual(self.answers(slow), [RESTARTED])
            self.assertEqual(self.prompt_count(), 2)
            rows = [json.loads(line) for line in slow_trace.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(sum(row.get("method") == "session/prompt" for row in rows), 1)
        asyncio.run(exercise())

    def test_provider_completion_uses_deadline_and_precedes_progress_io(self):
        async def exercise():
            for late in (False, True):
                msg = self.send("deadline boundary")
                worker = self.session()
                due = False
                worker.force_due = lambda at=None: due
                completed = asyncio.Event()
                release = threading.Event()
                connected = worker.adapter.on_event
                def event(data):
                    nonlocal due
                    if data["kind"] == "turn.finished":
                        due = late
                        connected(data)
                        due = True
                        completed.set()
                    else:
                        connected(data)
                worker.adapter.on_event = event
                progress = worker.client.progress
                def delayed(*args):
                    if args[1] == "working" and not release.wait(10):
                        raise TimeoutError("working update was not released")
                    return progress(*args)
                expected = RESTARTED if late else "hello world"
                with patch.object(worker.client, "progress", side_effect=delayed):
                    task = asyncio.create_task(worker.run(once=True))
                    try:
                        await asyncio.wait_for(completed.wait(), 10)
                        record = store.ledger_get(self.h, msg["id"])
                        self.assertEqual((record["state"], worker.drafts.read(record)), ("reply_pending", expected))
                        self.assertEqual(record["cancel_reason"], "shutdown" if late else None)
                        self.assertFalse(await worker.interrupt("shutdown"))
                    finally:
                        release.set()
                    self.assertTrue(await task)
                self.assertEqual(self.answers(msg), [expected])
                self.assertEqual(store.ledger_get(self.h, msg["id"])["cancel_reason"],
                                 "shutdown" if late else None)
        asyncio.run(exercise())

    def test_shutdown_during_post_ack_reconciliation_replies_before_exit(self):
        msg = self.send("stop during reconciliation")
        async def exercise():
            worker = self.session()
            ready = worker.ready_for_turn
            async def reconcile(refresh=False):
                if not refresh:
                    return await ready()
                worker.stop.set()
                worker.force_due = lambda at=None: True
                await worker.interrupt("shutdown")
                raise TransportError("model_reconciliation_stopped")
            with patch.object(worker, "ready_for_turn", side_effect=reconcile):
                self.assertTrue(await worker.run(once=True))
        asyncio.run(exercise())
        self.assertEqual(self.answers(msg), [RESTARTED])
        self.assertEqual(self.prompt_count(), 0)

    def test_drain_presence_follows_inflight_heartbeat(self):
        async def exercise():
            worker = self.session()
            await worker.connect()
            entered, release = threading.Event(), threading.Event()
            checkin = worker.client.checkin
            sent = []
            def send(payload):
                sent.append(payload)
                if len(sent) == 1:
                    entered.set()
                    if not release.wait(10):
                        raise TimeoutError("heartbeat not released")
                response = checkin(payload)
                if len(sent) == 1:
                    response["progress_bullet_tag"] = True
                else:
                    response.pop("progress_bullet_tag", None)
                return response
            try:
                with patch.object(worker.client, "checkin", side_effect=send):
                    heartbeat = asyncio.create_task(worker.beat(True))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 8))
                        worker.stop.set()
                        announce = asyncio.create_task(worker.announce_draining())
                    finally:
                        release.set()
                    await asyncio.gather(heartbeat, announce)
                self.assertEqual([v["status"].get("gate") for v in sent], [None, "draining"])
                self.assertEqual(sent[-1]["modes"], ["queue"])
                self.assertFalse(worker.progress_bullet_tag)
                self.assertFalse(worker.summary.tagged)
            finally:
                release.set()
                await worker.adapter.close()
        asyncio.run(exercise())

    def test_quota_poll_does_not_block_a_turn_or_strip_account_on_drain_and_detach(self):
        from legatuslib.quota import QuotaCache
        self.seed_legacy_pool("google", "Fixture", reporter_principal_id=self.pid, member_pids=[self.pid])
        msg = self.send("hello")
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done"}}}])
        started, release = threading.Event(), threading.Event()
        def poll(cfg):
            started.set()
            release.wait(35)
            return [{"name": "weekly", "used_pct": 0}]
        cache = QuotaCache(runner=poll)
        async def exercise():
            cfg = config.load()[1][self.h]
            profile = cfg["profile_dir"]
            profile.mkdir()
            (profile / "google_accounts.json").write_text('{"active":"fixture@example.test"}')
            cfg.update(account_report=True, quota_cmd=["fixture-quota"])
            worker = Session(cfg, asyncio.Event(), quota_cache=cache)
            checkin, step = worker.client.checkin, worker.step
            beats = []
            def capture(payload):
                beats.append(payload)
                return checkin(payload)
            async def drain_after_turn(once):
                handled = await step(once)
                worker.stop.set()
                await worker.announce_draining()
                return handled
            with patch.object(worker.client, "checkin", capture), patch.object(worker, "step", drain_after_turn):
                self.assertTrue(await asyncio.wait_for(worker.run(once=True), 25))
            self.assertTrue(started.is_set())
            self.assertEqual(self.answers(msg), ["done"])
            self.assertTrue(any(p["status"].get("gate") == "draining" for p in beats))
            self.assertFalse(beats[-1]["status"]["attached"])
            self.assertTrue(all(p["account"] == beats[0]["account"] and "usage" not in p for p in beats))
        try:
            asyncio.run(exercise())
        finally:
            release.set()
            with cache.lock:
                workers = [e.worker for e in cache.entries.values() if e.worker]
            for thread in workers:
                thread.join(4)

    def test_outstanding_claim_on_each_side_of_drain_deadline(self):
        async def exercise():
            for expired in (False, True):
                msg = self.send("outstanding claim")
                worker = self.session()
                await worker.connect()
                entered, release = threading.Event(), threading.Event()
                claim = worker.client.claim
                def paused(**kwargs):
                    result = claim(**kwargs)
                    entered.set()
                    if not release.wait(10):
                        raise TimeoutError("claim was not released")
                    return result
                try:
                    with patch.object(worker.client, "claim", side_effect=paused) as poll:
                        task = asyncio.create_task(worker.step(once=True))
                        try:
                            self.assertTrue(await asyncio.to_thread(entered.wait, 8))
                            worker.stop.set()
                            worker.force_due = lambda at=None: expired
                        finally:
                            release.set()
                        self.assertEqual(await task, not expired)
                        self.assertFalse(await worker.step(once=True))
                        self.assertEqual(poll.call_count, 1)
                    if expired:
                        self.assertIsNone(store.ledger_get(self.h, msg["id"]))
                        self.assertEqual(self.answers(msg), [])
                        self.clock.advance(self.settings.lease_sec + 1)
                        self.assertTrue(await self.session().run(once=True))
                    self.assertEqual(self.answers(msg), ["hello world"])
                finally:
                    release.set()
                    await worker.adapter.close()
        asyncio.run(exercise())

    def test_preprompt_disconnect_preserves_acked_turn_during_drain(self):
        async def exercise(reconnect):
            msg = self.send("provider disconnect after ack")
            worker = self.session()
            ready, reopen = worker.ready_for_turn, worker.open_adapter
            interrupted = False
            async def refresh(refresh=False):
                nonlocal interrupted
                if refresh and not interrupted:
                    interrupted = True
                    self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "handed")
                    worker.stop.set()
                    await worker.adapter.close()
                return await ready(refresh)
            async def open_provider():
                if interrupted and not reconnect:
                    await worker.interrupt("shutdown")
                    raise TransportError("agent_exited")
                await reopen()
            with patch.object(worker, "ready_for_turn", side_effect=refresh), \
                    patch.object(worker, "open_adapter", side_effect=open_provider):
                self.assertTrue(await asyncio.wait_for(worker.run(), 12))
            self.assertEqual(self.answers(msg), ["hello world" if reconnect else RESTARTED])
            self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")
        for reconnect in (True, False):
            with self.subTest(reconnect=reconnect):
                asyncio.run(exercise(reconnect))
        self.assertEqual(self.prompt_count(), 1)

    def test_maintenance_after_reply_cannot_block_shutdown(self):
        msg = self.send("finish before the model switch")
        async def exercise():
            worker = self.session()
            beat, reopen = worker.beat, worker.open_adapter
            reopening = asyncio.Event()
            async def idle_switch(busy):
                await beat(busy)
                if not busy and self.answers(msg):
                    await worker.apply_model("test-model", None)
            async def open_provider():
                if self.answers(msg):
                    reopening.set()
                    await asyncio.Event().wait()
                else:
                    await reopen()
            with patch.object(worker, "beat", side_effect=idle_switch), \
                    patch.object(worker.adapter, "set_model", side_effect=TimeoutError), \
                    patch.object(ModelChoices, "resolve", return_value="test-model"), \
                    patch.object(worker, "open_adapter", side_effect=open_provider):
                task = asyncio.create_task(worker.run(once=True))
                await asyncio.wait_for(reopening.wait(), 10)
                worker.stop.set()
                self.assertFalse(await worker.interrupt("shutdown"))
                self.assertTrue(await asyncio.wait_for(task, 4))
            self.assertEqual(self.answers(msg), ["hello world"])
            self.assertIsNone(store.ledger_get(self.h, msg["id"]).get("cancel_reason"))
        asyncio.run(exercise())

    def test_ambiguous_ack_reuses_committed_lease_before_clean_exit(self):
        msg = self.send("ack succeeded but the response was lost")
        async def exercise():
            worker = self.session()
            open_http = worker.client.opener.open
            leases = []
            def lose_responses(req, *args, **kwargs):
                response = open_http(req, *args, **kwargs)
                if "/deliveries/" in req.full_url and req.full_url.endswith("/delivered"):
                    self.assertEqual(response.status, 200)
                    leases.append(req.full_url.split("/")[-2])
                    if len(leases) <= 3:
                        worker.loop.call_soon_threadsafe(worker.stop.set)
                        response.close()
                        if len(leases) == 3:
                            raise IncompleteRead(b"{", 10)
                        raise ConnectionResetError("lost response after commit")
                return response
            with patch.object(worker.client.opener, "open", side_effect=lose_responses):
                self.assertTrue(await asyncio.wait_for(worker.run(), 18))
            record = store.ledger_get(self.h, msg["id"])
            self.assertEqual(leases, [record["lease_id"]] * 4)
            self.assertEqual(record["state"], "acked")
            self.assertEqual(self.answers(msg), ["hello world"])
            self.assertEqual(self.app.message_view(msg["id"])["attempts"], 1)
            self.assertTrue(await self.session().run(once=True))
            self.assertEqual(self.answers(msg), ["hello world"])
            self.assertEqual(self.prompt_count(), 1)
        asyncio.run(exercise())

    def test_truncated_ack_status_retries_same_lease_before_restart(self):
        msg = self.send("ack status line cut off after commit")
        async def exercise():
            worker = self.session()
            send_json = fixture.web.Handler._json
            ack_paths = []
            def forward(handler, status, obj, cookie=None):
                if not handler.path.endswith("/delivered"):
                    return send_json(handler, status, obj, cookie)
                ack_paths.append(handler.path)
                self.assertEqual(status, 200)
                if len(ack_paths) == 1:
                    # Forward only three bytes of the board's real HTTP response.
                    with patch.object(handler, "wfile", BytesIO()) as buffer:
                        send_json(handler, status, obj, cookie)
                        prefix = buffer.getvalue()[:3]
                    handler.wfile.write(prefix)
                    handler.close_connection = True
                    worker.loop.call_soon_threadsafe(worker.stop.set)
                    return
                return send_json(handler, status, obj, cookie)
            with patch.object(fixture.web.Handler, "_json", forward):
                self.assertTrue(await asyncio.wait_for(worker.run(), 15))
            record = store.ledger_get(self.h, msg["id"])
            self.assertEqual(record["state"], "acked")
            self.assertEqual(ack_paths, [f"/api/v1/deliveries/{record['lease_id']}/delivered"] * 2)
            self.assertEqual((self.prompt_count(), self.answers(msg)), (1, ["hello world"]))
            self.assertTrue(await self.session().run(once=True))
            self.assertEqual((self.prompt_count(), self.answers(msg)), (1, ["hello world"]))
        asyncio.run(exercise())

    def test_overdue_server_commit_cannot_reopen_answered_turn(self):
        msg = self.send("answer before the old progress write reaches the database")
        release, committed, timed_out = threading.Event(), threading.Event(), threading.Event()
        write_progress = self.app.set_progress
        def hold_write(agent, mid, data):
            if data.get("phase") == "working":
                if not release.wait(15):
                    raise TimeoutError("test did not release the board write")
                try:
                    return write_progress(agent, mid, data)
                finally:
                    committed.set()
            return write_progress(agent, mid, data)
        async def exercise():
            worker = self.session()
            publish, prompt = worker.publish_progress, worker.adapter.prompt
            open_http = worker.client.opener.open
            def network_deadline(req, *, timeout):
                # An external transport timeout can still precede a server commit.
                if req.get_method() == "PUT" and req.full_url.endswith("/progress"):
                    timeout = 2
                return open_http(req, timeout=timeout)
            def observe_timeout(*args):
                try:
                    return publish(*args)
                except LyraError as exc:
                    if exc.status == 0:
                        timed_out.set()
                    raise
            async def finish_after_timeout(text):
                self.assertTrue(await asyncio.to_thread(timed_out.wait, 8))
                return await prompt(text)
            with patch.object(self.app, "set_progress", side_effect=hold_write), \
                    patch.object(worker.client.opener, "open", side_effect=network_deadline), \
                    patch.object(worker, "publish_progress", side_effect=observe_timeout), \
                    patch.object(worker.adapter, "prompt", side_effect=finish_after_timeout):
                try:
                    self.assertTrue(await asyncio.wait_for(worker.run(once=True), 12))
                    self.assertEqual(self.answers(msg), ["hello world"])
                finally:
                    release.set()
                self.assertTrue(await asyncio.to_thread(committed.wait, 5))
            self.assertIsNone(self.app.message_view(msg["id"])["progress"])
            self.session().recover()
            self.assertIsNone(self.app.message_view(msg["id"])["progress"])
            self.assertEqual(self.answers(msg), ["hello world"])
        asyncio.run(exercise())

    def test_overlapping_working_puts_keep_the_newest_summary_visible(self):
        self.progress_bullet_tag = True
        msg = self.send("keep newest progress visible during the turn")
        first, release, latest = threading.Event(), threading.Event(), threading.Event()
        write_progress = self.app.set_progress
        committed = []
        def hold_first(agent, mid, data):
            note = data.get("summary")
            if note == "Check figures":
                first.set()
                if not release.wait(15):
                    raise TimeoutError("test did not release the first PUT")
            result = write_progress(agent, mid, data)
            if data["phase"] == "working":
                committed.append(note)
                if note == "Verify citations":
                    latest.set()
            return result
        async def exercise():
            worker = self.session()
            prompt = worker.adapter.prompt
            async def steps(text):
                worker.on_event({"kind": "turn.started"})
                def notice(note):
                    worker.on_event({"kind": "activity.notice", "text": note})
                notice("Check figures")
                try:
                    self.assertTrue(await asyncio.to_thread(first.wait, 5))
                    notice("Check references")
                    notice("Verify citations")
                    # Cross both the two-second wait limit and the three-second reporting interval.
                    self.assertFalse(await asyncio.to_thread(latest.wait, 3.6))
                    self.assertTrue(worker.working_in_flight(msg["id"]))
                finally:
                    release.set()
                self.assertTrue(await asyncio.to_thread(latest.wait, 6))
                await asyncio.sleep(3.2)
                self.assertEqual(committed, ["Check figures", "Verify citations"])
                self.assertEqual(self.app.message_view(msg["id"])["progress"]["summary"], "Verify citations")
                return await prompt(text)
            with patch.object(self.app, "set_progress", side_effect=hold_first), \
                    patch.object(worker.adapter, "prompt", side_effect=steps):
                self.assertTrue(await asyncio.wait_for(worker.run(once=True), 22))
            self.assertEqual(self.answers(msg), ["hello world"])
        asyncio.run(exercise())

    def test_halfopen_progress_expires_while_next_turn_publishes(self):
        self.progress_bullet_tag = True
        first = self.send("first turn")
        second = self.send("second turn")
        held, release = threading.Event(), threading.Event()
        visible, first_closed = threading.Event(), threading.Event()
        send_json = fixture.web.Handler._json

        def hold_response(handler, status, obj, cookie=None):
            phase = (obj.get("progress") or {}).get("phase")
            if handler.path == f"/api/v1/messages/{first['id']}/progress":
                if phase == "working":
                    held.set()
                    release.wait(20)
                    handler.close_connection = True
                    return  # The server holds the socket open without sending a response.
                if phase == "done":
                    first_closed.set()
            if handler.path == f"/api/v1/messages/{second['id']}/progress" and phase == "working":
                visible.set()
            return send_json(handler, status, obj, cookie)

        async def exercise():
            worker = self.session()
            prompt = worker.adapter.prompt
            async def turns(text):
                worker.on_event({"kind": "turn.started"})
                if worker.active_mid == first["id"]:
                    worker.on_event({"kind": "activity.notice", "text": "Check figures"})
                    self.assertTrue(await asyncio.to_thread(held.wait, 5))
                else:
                    self.assertEqual(worker.active_mid, second["id"])
                    worker.on_event({"kind": "activity.notice", "text": "Verify citations"})
                    self.assertTrue(await asyncio.to_thread(visible.wait, 4))
                    self.assertTrue(worker.working_in_flight(first["id"]))
                    self.assertEqual(self.answers(first), ["hello world"])
                    self.assertEqual(self.app.message_view(second["id"])["progress"]["summary"], "Verify citations")
                    self.assertTrue(await asyncio.to_thread(first_closed.wait, 8))
                    self.assertFalse(worker.working_in_flight(first["id"]))
                    self.assertIsNone(self.app.message_view(first["id"])["progress"])
                    worker.stop.set()
                return await prompt(text)

            with patch("legatuslib.session.WORKING_PUT_TIMEOUT", 6), \
                    patch.object(fixture.web.Handler, "_json", hold_response), \
                    patch.object(worker.adapter, "prompt", side_effect=turns), \
                    self.assertLogs("legatuslib.session", level="WARNING") as log:
                try:
                    self.assertTrue(await asyncio.wait_for(worker.run(), 18))
                finally:
                    release.set()
            self.assertTrue(any(f"Working progress failed for message {first['id']} (unreachable)" in line
                                for line in log.output), log.output)
            self.assertEqual(self.answers(second), ["hello world"])
            self.assertEqual(self.prompt_count(), 2)
        asyncio.run(exercise())

    def test_coalesced_tagged_progress_reaches_board_without_another_event(self):
        self.progress_bullet_tag = True
        msg = self.send("show both steps")
        entered, release, received = threading.Event(), threading.Event(), threading.Event()
        async def exercise():
            worker = self.session()
            publish, prompt = worker.publish_progress, worker.adapter.prompt
            def slow_first(mid, note, bullets, rebuild):
                if note == "Check figures":
                    entered.set()
                    if not release.wait(12):
                        raise TimeoutError("test did not release progress")
                result = publish(mid, note, bullets, rebuild)
                if note == "Verify citations":
                    received.set()
                return result
            async def steps(text):
                worker.on_event({"kind": "turn.started"})
                worker.on_event({"kind": "activity.notice", "text": "Check figures"})
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                    worker.on_event({"kind": "activity.notice", "text": "Verify citations"})
                    await asyncio.sleep(3.5)  # A reporting interval elapses while the first write is in flight.
                finally:
                    release.set()
                self.assertTrue(await asyncio.to_thread(received.wait, 5))
                self.assertEqual(self.app.message_view(msg["id"])["progress"]["summary"], "Verify citations")
                return await prompt(text)
            with patch.object(worker, "publish_progress", side_effect=slow_first), \
                    patch.object(worker.adapter, "prompt", side_effect=steps):
                self.assertTrue(await worker.run(once=True))
        asyncio.run(exercise())

    def test_saved_reply_and_exit_do_not_wait_for_stalled_working_update(self):
        msg = self.send("finish while progress is stalled")
        async def exercise():
            worker = self.session()
            progress = worker.client.progress
            entered, release = threading.Event(), threading.Event()
            closed = threading.Event()
            def stalled(mid, phase, *args):
                if phase == "working":
                    entered.set()
                    if not release.wait(20):
                        raise TimeoutError("test did not release progress")
                result = progress(mid, phase, *args)
                if phase == "done":
                    closed.set()
                return result
            with patch.object(worker.client, "progress", side_effect=stalled):
                try:
                    task = asyncio.create_task(worker.run(once=True))
                    self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                    worker.stop.set()
                    await worker.interrupt("shutdown")
                    self.assertTrue(await asyncio.wait_for(task, 6))
                    self.assertEqual(self.answers(msg), ["hello world"])
                    self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")
                finally:
                    release.set()
                self.assertTrue(await asyncio.to_thread(closed.wait, 5))
            self.assertIsNone(self.app.message_view(msg["id"])["progress"])
        asyncio.run(exercise())

    def test_claim_admission_uses_return_time_before_delayed_continuation(self):
        async def exercise(late):
            msg = self.send("claim crosses drain boundary")
            worker = self.session()
            await worker.connect()
            original = asyncio.to_thread
            cutoff = None
            def due(at=None):
                return cutoff is not None and (time.monotonic() if at is None else at) >= cutoff
            async def delay_return(fn, *args, **kwargs):
                nonlocal cutoff
                if fn.__name__ != "poll":
                    return await original(fn, *args, **kwargs)
                if late:
                    cutoff = time.monotonic() - 1
                result = await original(fn, *args, **kwargs)
                if not late:
                    cutoff = time.monotonic() + 0.05
                worker.stop.set()
                await asyncio.sleep(0.1)
                return result
            try:
                worker.force_due = due
                with patch.object(asyncio, "to_thread", side_effect=delay_return):
                    self.assertEqual(await worker.step(once=True), not late)
                rec = store.ledger_get(self.h, msg["id"])
                self.assertEqual(rec and rec["state"], None if late else "acked")
                self.assertEqual(self.answers(msg), [] if late else [RESTARTED])
            finally:
                await worker.adapter.close()
        for late in (False, True):
            with self.subTest(late=late):
                asyncio.run(exercise(late))
        self.assertEqual(self.prompt_count(), 0)

    def test_forced_stop_preserves_pending_reply_and_silent_outcomes(self):
        async def exercise():
            for silent in (False, True):
                msg = self.send("cached outcome")
                if silent:
                    self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                           "content": {"type": "text", "text": "<no-reply>"}}}])
                worker = self.session()
                method = "finish_no_reply" if silent else "deliver"
                entered, release = threading.Event(), threading.Event()
                def offline(*args):
                    entered.set()
                    if not release.wait(10):
                        raise TimeoutError("delivery was not released")
                    raise LyraError(503, "unavailable")
                with patch.object(worker, method, side_effect=offline):
                    task = asyncio.create_task(worker.run(once=True))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                        worker.stop.set()
                        self.assertFalse(await worker.interrupt("shutdown"))
                    finally:
                        release.set()
                    self.assertFalse(await task)
                self.assertTrue(await self.session().run(once=True))
                self.assertTrue(await self.session().run(once=True))
                self.assertEqual(self.answers(msg), [] if silent else ["hello world"])
                self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")
            self.assertEqual(self.prompt_count(), 2)
        asyncio.run(exercise())

    def test_workspace_failure_leaves_only_that_handle_offline(self):
        other = self.join_sibling()
        (self.workspace / ".git").write_text("gitdir: missing-repository", encoding="utf-8")
        pending = self.send("must stay queued")
        status, sent = self.owner_client.call("POST", "/api/v1/messages", {"to": other, "body": "sibling turn"})
        self.assertEqual(status, 200, sent)
        self.assertFalse(asyncio.run(host.run(*config.load(), once=True)))
        failed = store.read_json(self.state / "sessions" / self.h / "status.json")
        self.assertEqual(failed["phase"], "offline")
        self.assertIn("workspace preparation", failed["last_error"])
        self.assertEqual(self.app.message_view(pending["id"])["attempts"], 0)
        self.assertEqual(self.answers(sent["message"]), ["hello world"])

    def test_download_interrupt_replies_while_read_blocked_and_sibling_serves(self):
        other = self.join_sibling()
        payload = b"\x89PNG\r\n\x1a\n" + bytes(24)
        status, upload = self.owner_client.call("POST", "/api/v1/attachments", payload,
            {"Content-Type": "application/octet-stream", "X-Filename": "test.png"})
        self.assertEqual(status, 200, upload)
        aid = upload["attachment"]["id"]
        started, release = threading.Event(), threading.Event()
        read = HTTPResponse.read

        def delayed_read(response, amt=None):
            if getattr(response, "url", None) == f"{self.base}/api/v1/attachments/{aid}":
                started.set()
                if not release.wait(20):
                    raise TimeoutError("fixture download was never released")
            return read(response, amt)

        async def verify():
            runner = asyncio.create_task(host.run(*config.load()))
            try:
                await asyncio.to_thread(self.wait_for, lambda:
                    (store.read_json(self.state / "sessions" / self.h / "status.json") or {}).get("phase") == "idle")
                status, sent = self.owner_client.call("POST", "/api/v1/messages",
                    {"to": self.h, "body": "slow download", "attachment_ids": [aid]})
                self.assertEqual(status, 200, sent)
                slow = sent["message"]
                self.assertTrue(await asyncio.to_thread(started.wait, 10))
                self.assertEqual(await asyncio.to_thread(host.request, self.state, "interrupt", self.h), {"ok": True})
                status, sibling = self.owner_client.call("POST", "/api/v1/messages", {"to": other, "body": "sibling turn"})
                self.assertEqual(status, 200, sibling)
                self.assertEqual(await asyncio.to_thread(self.wait_for, lambda: self.answers(slow)), ["Stopped on request."])
                self.assertEqual(await asyncio.to_thread(self.wait_for, lambda: self.answers(sibling["message"])), ["hello world"])
                release.set()
                fresh = self.send("next turn")
                self.assertEqual(await asyncio.to_thread(self.wait_for, lambda: self.answers(fresh)), ["hello world"])
                return slow
            finally:
                release.set()
                await asyncio.to_thread(host.request, self.state, "stop")
                await asyncio.wait_for(runner, 15)

        with patch.object(HTTPResponse, "read", delayed_read):
            slow = asyncio.run(verify())
        rows = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        prompts = [r["params"]["prompt"][0]["text"] for r in rows if r.get("method") == "session/prompt"]
        self.assertEqual(len(prompts), 2)
        self.assertFalse(any("slow download" in prompt for prompt in prompts))
        self.assertFalse(any(r.get("method") == "session/cancel" for r in rows))
        self.assertEqual(store.ledger_get(self.h, slow["id"])["state"], "acked")
        self.assertEqual(list(attachments.directory(self.workspace, self.h, slow["id"]).iterdir()), [])

    def test_synced_workspace_stages_attachments_in_state_dir(self):
        payload = b"\x89PNG\r\n\x1a\n" + b"synced-attachment-bytes"
        status, up1 = self.owner_client.call("POST", "/api/v1/attachments", payload,
            {"Content-Type": "application/octet-stream", "X-Filename": "shot.png"})
        self.assertEqual(status, 200, up1)
        status2, up2 = self.owner_client.call("POST", "/api/v1/attachments", payload,
            {"Content-Type": "application/octet-stream", "X-Filename": "shot-local.png"})
        self.assertEqual(status2, 200, up2)
        att, att2 = up1["attachment"], up2["attachment"]

        async def run_turn(body, att_id):
            worker = self.session()
            task = asyncio.create_task(worker.run())
            try:
                await asyncio.to_thread(
                    self.wait_for,
                    lambda: (store.read_json(self.state / "sessions" / self.h / "status.json") or {}).get("phase") == "idle",
                )
                st_m, sent = self.owner_client.call(
                    "POST", "/api/v1/messages",
                    {"to": self.h, "body": body, "attachment_ids": [att_id]},
                )
                self.assertEqual(st_m, 200, sent)
                self.assertEqual(
                    await asyncio.to_thread(self.wait_for, lambda: self.answers(sent["message"])),
                    ["hello world"],
                )
                return sent["message"]
            finally:
                worker.stop.set()
                worker.cancel_wakeup.set()
                await asyncio.wait_for(task, timeout=15)

        # 1. Cloud-synced git checkout: prune only state_dir, skip .lyra/ and .git/info/exclude, deliver absolute path
        synced_ws = self.root / "Dropbox" / "hub"
        synced_ws.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(synced_ws)], check=True)
        session_dir = self.state / "sessions" / self.h
        expired_dir = config.private_directory(session_dir / "attachments" / "77")
        expired_file = expired_dir / "5.png"
        expired_file.write_bytes(b"expired")
        old_ts = time.time() - attachments.MAX_AGE - 60
        os.utime(expired_file, (old_ts, old_ts))

        sibling_file = config.private_directory(self.state / "sessions" / "other-agent" / "attachments" / "9") / "1.txt"
        sibling_file.write_bytes(b"sibling")

        self.definition["workspaces"].append(str(synced_ws))
        self.definition["sessions"][0]["workspace"] = str(synced_ws)
        self.save_config()

        sent_sync = asyncio.run(run_turn("check synced attachment", att["id"]))
        sync_mid = sent_sync["id"]
        self.assertFalse(expired_file.exists())
        self.assertFalse(expired_dir.exists())
        self.assertTrue(sibling_file.exists())
        self.assertFalse((synced_ws / ".lyra").exists())
        exclude_synced = synced_ws / ".git" / "info" / "exclude"
        if exclude_synced.exists():
            self.assertNotIn(b".lyra/", exclude_synced.read_bytes())

        stored = attachments.directory(synced_ws, self.h, sync_mid, state_dir=session_dir) / f"{att['id']}.png"
        self.assertTrue(stored.exists())
        self.assertEqual(stored.read_bytes(), payload)
        self.assertFalse(stored.is_relative_to(synced_ws))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(stored.parent.lstat().st_mode), 0o700)

        rows = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        prompts = [r["params"]["prompt"][0]["text"] for r in rows if r.get("method") == "session/prompt"]
        self.assertIn(str(stored.resolve()), prompts[-1])

        # 2. Non-synced local git checkout keeps <workspace>/.lyra/attachments/<handle>/<mid>/ unchanged
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        self.definition["sessions"][0]["workspace"] = str(self.workspace)
        self.save_config()

        sent_local = asyncio.run(run_turn("check local attachment", att2["id"]))
        local_mid = sent_local["id"]
        rel_expected = f".lyra/attachments/{self.h}/{local_mid}/{att2['id']}.png"
        local_stored = self.workspace / rel_expected
        self.assertTrue(local_stored.exists())
        self.assertEqual(local_stored.read_bytes(), payload)
        self.assertIn(b".lyra/", (self.workspace / ".git" / "info" / "exclude").read_bytes().splitlines())
        rows2 = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        prompts2 = [r["params"]["prompt"][0]["text"] for r in rows2 if r.get("method") == "session/prompt"]
        self.assertIn(rel_expected, prompts2[-1])

    def test_legacy_introduction_upgrades_once_on_load(self):
        self.check_introduction_upgrade({})

    def test_v6_introduction_upgrades_once_on_load(self):
        self.check_introduction_upgrade({"introduction_version": 6})

    def test_v3_introduction_upgrades_once_on_load(self):
        self.check_introduction_upgrade({"introduction_version": 3})

    def test_v2_introduction_upgrades_once_on_load(self):
        self.check_introduction_upgrade({"introduction_version": 2})

    def check_introduction_upgrade(self, previous):
        tag, sid = "ab" * 16, "original-session"
        async def verify():
            worker = self.session()
            legacy = {"identity": worker.identity, "id": sid, "header_tag": tag, "introduced": True, **previous}
            store.atomic_write_bytes(worker.state_path, json.dumps(legacy).encode(), private_acl=True)
            # Loading alone must not mark the new guidance as delivered.
            self.assertTrue(await self.session().run(once=True))
            for msg in ("first after upgrade", "next after restart"):
                self.send(msg)
                self.assertTrue(await self.session().run(once=True))
            current = store.read_json(worker.state_path)
            self.assertEqual((current["id"], current["header_tag"], current["introduction_version"]),
                             (sid, tag, INTRODUCTION_VERSION))
        asyncio.run(verify())
        rows = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["params"]["sessionId"] for r in rows if r.get("method") == "session/load"], [sid] * 3)
        self.assertFalse(any(r.get("method") == "session/new" for r in rows))
        prompts = [r["params"]["prompt"][0]["text"] for r in rows if r.get("method") == "session/prompt"]
        self.assertEqual(["Do not poll history" in prompt for prompt in prompts], [True, False])
        guidance = ("If a message needs no answer (a pure acknowledgement, thanks or FYI), end your turn with exactly "
                    "`<no-reply>`; Legatus will react 👍 instead of replying. Never use it for a question, a request or a decision.")
        self.assertEqual([guidance in prompt for prompt in prompts], [True, False])
        self.assertEqual(["Never run join, link or stream." in prompt for prompt in prompts], [True, False])
        self.assertEqual(
            ["For skills listed in the catalog (`get_skill` / `list_skills`), use `skill get` and `skill list` via Lyra CLI."
             in prompt for prompt in prompts],
            [True, False],
        )
        self.assertTrue(all(f" | tag={tag}]" in prompt for prompt in prompts))

    def test_claimed_message_can_be_interrupted_before_ack(self):
        msg = self.send("cancel before ack")
        entered, release = threading.Event(), threading.Event()

        async def verify():
            worker = self.session()
            await worker.connect()
            ack = worker.client.ack
            def delayed_ack(*args):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("fixture acknowledgment was never released")
                return ack(*args)
            try:
                with patch.object(worker.client, "ack", delayed_ack):
                    task = asyncio.create_task(worker.step(once=True))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                        self.assertTrue(await worker.interrupt())
                    finally:
                        release.set()
                        await task
                self.assertFalse(await worker.interrupt())
            finally:
                await worker.adapter.close()
        asyncio.run(verify())
        self.assertEqual(self.answers(msg), ["Stopped on request."])
        self.assertEqual(self.prompt_count(), 0)

    def test_pending_legacy_bodies_and_live_blank(self):
        prior = []
        for text in ("   ", "x" * 17000, "😀" * 16000):
            msg = self.send("legacy")
            got = self.claim(self.agent_client, wait=0)
            self.assertEqual(got["message"]["id"], msg["id"])
            self.agent_client.call("POST", f"/api/v1/deliveries/{got['lease_id']}/delivered", {})
            store.ledger_set(self.h, msg["id"], state="reply_pending", reply=text)
            prior.append(msg)
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                              "content": {"type": "text", "text": "  \n "}}}])
        fresh = self.send("live whitespace")
        self.cli("run", "--once")
        self.assertEqual(self.answers(fresh), [NO_TEXT])
        self.assertEqual(self.answers(prior[0]), [NO_TEXT])
        for msg, char in zip(prior[1:], ("x", "😀")):
            answers = self.answers(msg)
            self.assertEqual(len(answers), 1)
            self.assertTrue(answers[0].endswith("\n" + TRUNCATED))
            self.assertEqual(set(answers[0].splitlines()[0]), {char})
            self.assertLessEqual(len(answers[0]), 16000)
            self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")
        self.assertEqual(len(self.answers(prior[1])[0]), 16000)

    def test_rejected_replies_and_bounded_recovery(self):
        async def verify():
            worker = self.session()
            for i, error in enumerate((LyraError(403, "not_member"), LyraError(404, "no_message"),
                                       LyraError(422, "bad_reply"), LyraError(413, "body_too_large"),
                                       LyraError(422, "body_too_long"))):
                mid = 1000 + i
                initial = "initial answer" * 20
                store.ledger_set(self.h, mid, state="reply_pending", reply=initial)
                size_error = i >= 3
                with patch.object(worker.client, "reply", side_effect=[error, {}] if size_error else error) as reply:
                    worker.recover()
                    worker.recover()
                rec = store.ledger_get(self.h, mid)
                self.assertEqual(rec["state"], "acked" if size_error else "reply_failed")
                self.assertEqual(reply.call_count, 2 if size_error else 1)
                if size_error:
                    self.assertTrue(reply.call_args.args[1].endswith(TRUNCATED))
                    self.assertTrue(reply.call_args.args[1].startswith("initial"))
                else:
                    self.assertEqual(rec["reply_error"], error.code)
            mid = 1010
            store.ledger_set(self.h, mid, state="reply_pending", reply="uncertain")
            with patch.object(worker.client, "reply", side_effect=LyraError(0, "unreachable")) as reply:
                for _ in range(REPLY_ATTEMPTS + 2):
                    with self.assertRaises(LyraError):
                        worker.recover()
                self.assertEqual(reply.call_count, REPLY_ATTEMPTS + 2)
            self.assertEqual(store.ledger_get(self.h, mid)["state"], "reply_pending")
            with patch.object(worker.client, "reply", return_value={}) as reply:
                worker.recover()
                worker.recover()
                self.assertEqual(reply.call_count, 1)
            self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
            # A removed conversation during startup recovery must not stop this
            # same worker before it claims a real message from a healthy one.
            lost = 1020
            store.ledger_set(self.h, lost, state="reply_pending", reply="previous conversation")
            fresh = self.send("healthy conversation still works")
            original = worker.client.reply
            def reply_for_conversation(mid, body, **kwargs):
                if int(mid) == lost:
                    raise LyraError(403, "not_member")
                return original(mid, body, **kwargs)
            with patch.object(worker.client, "reply", side_effect=reply_for_conversation):
                self.assertFalse(await worker.run(once=True))
            self.assertIn("not_member", store.read_json(worker.status_path)["last_error"])
            self.assertEqual(store.ledger_get(self.h, lost)["state"], "reply_failed")
            self.assertEqual(self.answers(fresh), ["hello world"])
        asyncio.run(verify())

    def model_script(self, current, available=("small", "large"), labels=None):
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": current}}}],
                  session={"models": {"currentModelId": current, "availableModels": [
                      {"modelId": m, "name": (labels or {}).get(m, m)} for m in available]}})

    def test_selection_restores_before_first_prompt_and_defers_to_new_directive(self):
        labels = {"a": "Neon (Low)", "b": "Neon (High)", "c": "Third"}
        self.model_script("a", labels, labels)
        async def verify():
            worker = self.session()
            path = f"/api/v1/admin/principals/{self.pid}/model-config"
            await worker.connect()
            try:
                st, _ = self.owner_client.call("PUT", path, {"effort": "High"})
                self.assertEqual(st, 200)
                await worker.beat(False)
                expected = dict(model="Neon", effort="High", target_id="b")
                self.assertEqual(store.read_json(worker.state_path)["selection"], expected)
            finally:
                await worker.adapter.close()
            restarted = self.session()
            for mode in ("restart", "reconnect", "new directive"):
                with self.subTest(mode=mode):
                    if mode == "new directive":
                        st, _ = self.owner_client.call("PUT", path, {"model": "c"})
                        self.assertEqual(st, 200)
                    msg = self.send(mode)
                    start = len(self.trace.read_text(encoding="utf-8").splitlines())
                    try:
                        if mode == "restart":
                            await restarted.connect()
                        else:
                            await restarted.open_adapter()
                        self.assertTrue(await restarted.step(once=True))
                        self.assertEqual(len(self.answers(msg)), 1)
                        trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()[start:]]
                        choices = [r["params"]["modelId"] for r in trace if r.get("method") == "session/set_model"]
                        self.assertEqual(choices, ["c" if mode == "new directive" else "b"])
                        methods = [r.get("method") for r in trace]
                        self.assertLess(methods.index("session/set_model"), methods.index("session/prompt"))
                    finally:
                        await restarted.adapter.close()
        asyncio.run(verify())

    def test_partial_catalog_preserves_new_directive_until_next_complete_open(self):
        models = ("default", "old", "new")
        self.model_script("old", models)
        async def verify():
            worker = self.session()
            path = f"/api/v1/admin/principals/{self.pid}/model-config"
            await worker.connect()
            await worker.adapter.close()
            st, _ = self.owner_client.call("PUT", path, {"model": "new"})
            self.assertEqual(st, 200)
            st, _ = self.owner_client.call("POST", path.replace("model-config", "model-catalog/refresh"), {})
            self.assertEqual(st, 200)
            partial = {"currentModelId": "default", "hasMore": True,
                       "availableModels": [{"modelId": m} for m in ("default", "old")]}
            self.fake([], session={"models": partial})
            msg = self.send("new directive on reconnect")
            await worker.open_adapter()
            try:
                with patch.object(worker.adapter, "set_model", wraps=worker.adapter.set_model) as switch:
                    await worker.beat(False)
                    await worker.beat(False)
                    self.assertTrue(worker.awaiting_reconciliation)
                    self.assertIsNotNone(self.app.model_control(self.pid)["refresh_requested_at"])
                    self.assertEqual(self.app.model_config_view(self.pid)["status"], "queued")
                    switch.assert_not_awaited()
                    self.assertEqual(self.prompt_count(), 0)
                    self.assertEqual(store.read_json(worker.state_path)["selection"]["model"], "old")
            finally:
                await worker.adapter.close()
            self.model_script("default", models)
            await worker.open_adapter()
            try:
                with patch.object(worker.adapter, "set_model", wraps=worker.adapter.set_model) as switch:
                    self.assertTrue(await worker.step(once=True))
                    switch.assert_awaited_once_with("new")
                self.assertEqual(self.app.model_config_view(self.pid)["status"], "applied")
                self.assertEqual(store.read_json(worker.state_path)["selection"]["model"], "new")
                self.assertEqual(len(self.answers(msg)), 1)
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_draining_omits_model_until_replacement_model_decision(self):
        self.model_script("old", ("old", "default"))
        async def verify():
            worker = self.session()
            await worker.connect()
            await worker.adapter.close()
            self.model_script("default", ("old", "default"))
            await worker.open_adapter()
            try:
                worker.active_mid = 123
                worker.stop.set()
                with patch.object(worker, "checkin", wraps=worker.checkin) as checkin:
                    await worker.announce_draining()
                status = checkin.await_args.args[0]["status"]
                self.assertEqual((status["gate"], status["busy"], status["attached"]), ("draining", True, True))
                self.assertNotIn("model", status)
                self.assertNotIn("effort", status)
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_structured_selection_waits_for_missing_options_across_restart(self):
        entries = [{"modelId": m, "_meta": {"reasoningEfforts": ["low", "high"] if m == "beta" else []}}
                   for m in ("alpha", "beta", "bare")]
        models = {"currentModelId": "alpha", "availableModels": entries}
        options = [{"id": "model", "type": "select", "category": "model", "currentValue": "alpha",
                    "options": [{"value": m} for m in ("alpha", "beta", "bare")]},
                   {"id": "effort", "type": "select", "category": "thought_level", "currentValue": "high",
                    "options": [{"value": "high"}, {"value": "low"}]}]
        async def verify():
            for model, effort in (("beta", "Low"), ("bare", None)):
                with self.subTest(model=model):
                    self.fake([], session={"models": models, "configOptions": options})
                    worker = self.session()
                    await worker.connect()
                    try:
                        self.assertTrue((await worker.apply_model(model, effort))["ok"])
                        saved = store.read_json(worker.state_path)["selection"]
                    finally:
                        await worker.adapter.close()
                    self.fake([], session={"models": models})
                    restarted = self.session()
                    try:
                        with patch.object(restarted.adapter, "set_model", wraps=restarted.adapter.set_model) as switch:
                            await restarted.connect()
                            switch.assert_not_awaited()
                        self.assertEqual(restarted.status["model_warning"], "saved model catalog incomplete")
                        self.assertEqual(store.read_json(restarted.state_path)["selection"], saved)
                    finally:
                        await restarted.adapter.close()
                    self.fake([], session={"models": models, "configOptions": options})
                    await restarted.open_adapter()
                    try:
                        await restarted.ready_for_turn(refresh=True)
                        self.assertEqual((restarted.status["model"], restarted.status["effort"]), (model, effort))
                        self.assertIsNone(restarted.status.get("model_warning"))
                    finally:
                        await restarted.adapter.close()
        asyncio.run(verify())

    def test_missing_catalog_keeps_last_confirmed_choice(self):
        from legatuslib import health
        async def verify():
            worker = self.session()
            self.model_script("chosen", ("chosen", "default"))
            await worker.connect()
            await worker.adapter.close()
            for models, warning in (
                ({"currentModelId": "default"}, "saved model catalog incomplete"),
                ({"currentModelId": "default", "availableModels": [{"modelId": "default"}],
                  "hasMore": True}, "saved model catalog incomplete"),
                ({"currentModelId": "default", "availableModels": [{"modelId": "default"}]}, "saved model unavailable"),
            ):
                self.fake([], session={"models": models})
                await worker.open_adapter()
                try:
                    await worker.ready_for_turn(refresh=True)
                    self.assertEqual(worker.status["model"], "default")
                    self.assertEqual(worker.status["model_warning"], warning)
                    self.assertEqual(store.read_json(worker.state_path)["selection"]["target_id"], "chosen")
                    with patch.object(health, "inspect_session", return_value={}), patch("sys.stdout", new_callable=StringIO) as out:
                        health.print_status([self.h])
                        self.assertIn(warning, out.getvalue())
                    with patch.object(health, "process_commands", return_value=[]), patch("sys.stdout", new_callable=StringIO) as out:
                        health.doctor()
                        self.assertIn(warning, out.getvalue())
                finally:
                    await worker.adapter.close()
        asyncio.run(verify())

    def test_restore_timeout_replacement_settles_without_second_switch(self):
        async def verify():
            self.model_script("large")
            worker = self.session()
            await worker.connect()
            await worker.adapter.close()
            self.model_script("small")
            await worker.open_adapter()
            old = worker.adapter.connection
            msg = self.send("first prompt after restore timeout")
            try:
                with patch.object(worker.adapter, "set_model", side_effect=asyncio.TimeoutError()) as switch:
                    await worker.step(once=True)
                switch.assert_awaited_once_with("large")
                self.assertIsNot(worker.adapter.connection, old)
                self.assertIsNotNone(old.process.returncode)
                self.assertEqual(self.answers(msg), ["small"])
                self.assertEqual(worker.status["model"], "small")
                self.assertEqual(worker.status["model_warning"], "saved model restore failed")
                self.assertEqual(store.read_json(worker.state_path)["selection"]["target_id"], "large")
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_superseded_connection_cannot_overwrite_replacement_selection(self):
        self.model_script("small", ("small", "large", "third"))
        async def verify():
            worker = self.session()
            await worker.connect()
            started, release = asyncio.Event(), asyncio.Event()
            control = worker.adapter._control
            async def delayed(method, params):
                if method == "session/set_model" and params["modelId"] == "large":
                    started.set()
                    await release.wait()
                    return {}
                return await control(method, params)
            try:
                with patch.object(worker.adapter, "_control", side_effect=delayed):
                    stale = asyncio.create_task(worker.apply_model("large", None))
                    await asyncio.wait_for(started.wait(), 5)
                    try:
                        await worker.adapter.close()
                        await worker.open_adapter()
                        self.assertTrue((await worker.apply_model("third", None))["ok"])
                    finally:
                        release.set()
                        old_result = await stale
                self.assertFalse(old_result["ok"])
                self.assertEqual(worker.adapter.models["currentModelId"], "third")
                self.assertEqual(store.read_json(worker.state_path)["selection"]["target_id"], "third")
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_board_outage_and_lost_commit_response_keep_child_and_one_reply(self):
        msg = self.send("respond once, even if the reply acknowledgement is lost")
        async def verify():
            worker = self.session()
            original = worker.client.reply
            request = worker.client.request
            calls = []
            down_since = None
            failed_checkins = 0
            lost_response = False
            recovered = threading.Event()
            async def short_backoff(failures, wake=None):
                await asyncio.sleep(0.5)
                return not worker.stop.is_set()
            def board(method, path, *args, **kwargs):
                nonlocal failed_checkins
                if down_since is not None and time.monotonic() - down_since < 60:
                    if path == "/api/v1/checkin":
                        failed_checkins += 1
                    raise LyraError((0, 408, 429, 503)[failed_checkins % 4], "board_unavailable")
                return request(method, path, *args, **kwargs)
            def outage(mid, body, *, client_msg_id):
                nonlocal down_since, lost_response
                now = time.monotonic()
                calls.append((now, worker.adapter.connection.process.pid, int(mid), client_msg_id, body))
                if len(calls) == 1:
                    down_since = now
                answer = original(mid, body, client_msg_id=client_msg_id)
                if not lost_response:
                    lost_response = True
                    raise LyraError(0, "lost_response")
                recovered.set()
                return answer
            with patch.object(worker.client, "request", side_effect=board), \
                    patch.object(worker.client, "reply", side_effect=outage), patch.object(worker, "retry_delay", short_backoff):
                task = asyncio.create_task(worker.run())
                try:
                    async def wait_for_checkin_retries():
                        while failed_checkins < 2:
                            await asyncio.sleep(0.1)
                    await asyncio.wait_for(wait_for_checkin_retries(), 20)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(self.answers(msg), [])
                    self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "reply_pending")
                    self.assertTrue(await asyncio.to_thread(recovered.wait, 80))
                finally:
                    worker.stop.set()
                    await asyncio.wait_for(task, 12)
            # First send fails offline, the next commits but loses its response, and the last confirms it.
            self.assertEqual(len(calls), 3)
            self.assertGreaterEqual(calls[1][0] - calls[0][0], 60)
            self.assertEqual(len({call[1:] for call in calls}), 1)
            self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")
            self.assertEqual(self.prompt_count(), 1)
            self.assertEqual(self.answers(msg), ["hello world"])
        asyncio.run(verify())

    def test_revocation_stops_child_after_transient_attach_and_claim_retries(self):
        async def verify():
            worker = self.session()
            checkin = worker.client.checkin
            pids = []
            def heartbeat(payload):
                if payload["status"]["attached"]:
                    pids.append(worker.adapter.connection.process.pid)
                    if len(pids) == 1:
                        raise LyraError(503, "unavailable")
                return checkin(payload)
            with patch.object(worker.client, "checkin", side_effect=heartbeat), \
                    patch.object(worker.client, "claim", side_effect=[LyraError(408, "timeout"), LyraError(401, "revoked")]) as poll:
                self.assertFalse(await asyncio.wait_for(worker.run(), 20))
            self.assertEqual(poll.call_count, 2)
            self.assertGreaterEqual(len(pids), 3)
            self.assertEqual(len(set(pids)), 1)
            self.assertIsNone(worker.adapter.connection)
            self.assertEqual(worker.status["last_error"], "revoked")
        asyncio.run(verify())

    def test_effort_switch_round_trip_uses_opaque_acp_ids(self):
        entries = [{"modelId": key, "name": label} for key, label in (
            ("m7", "Neon (HIGH)"), ("orch", "Orchestrator (Neon)"), ("m2", "Neon (minimal)"),
            ("m5", "Neon (Medium)"), ("m3", "Neon (Low)"))]
        self.fake([], session={"models": {"currentModelId": "m5", "availableModels": entries}})

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                view = self.app.presence_view(self.pid)
                neon, orch = view["model_catalog"]["models"]
                self.assertEqual((neon["id"], neon["efforts"], neon["default_effort"]),
                                 ("Neon", ["Minimal", "Low", "Medium", "High"], "Medium"))
                self.assertEqual((orch["label"], orch["efforts"]), ("Orchestrator (Neon)", []))
                self.assertEqual((view["status"]["model"], view["status"]["effort"]), ("Neon", "Medium"))
                for request, expected in (({"effort": "High"}, ("Neon", "High")),
                                          ({"model": "orch"}, ("orch", None)),
                                          ({"model": "Neon", "effort": "Low"}, ("Neon", "Low"))):
                    status, result = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config", request)
                    self.assertEqual(status, 200, result)
                    await worker.beat(False)
                    await worker.beat(False)
                    ack = self.app.model_config_view(self.pid)
                    self.assertEqual((ack["status"], ack["applied_model"], ack["applied_effort"]), ("applied", *expected))
                    view = self.app.presence_view(self.pid)
                    self.assertEqual((view["status"]["model"], view["status"].get("effort")), expected)
                    self.assertEqual(view["model_catalog"]["models"][0]["default_effort"], expected[1])
                self.assertEqual(await worker.apply_model("Neon", "Max"), {"ok": False, "error": "unsupported"})
            finally:
                await worker.adapter.close()
        asyncio.run(verify())
        trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["params"]["modelId"] for r in trace if r.get("method") == "session/set_model"],
                         ["m7", "orch", "m3"])

    def test_context_ring_reports_only_valid_usage_on_the_attached_session(self):
        self.fake([{"update": {"sessionUpdate": "usage_update", "used": 1, "size": 8}}])
        self.send("measure")
        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                view = self.app.presence_view(self.pid)
                self.assertEqual(view["provider"], "google")
                self.assertNotIn("context_pct", worker.presence(True, False)["status"])
                self.assertIsNone(view["status"].get("context_pct"))
                self.assertTrue(await worker.step(once=True))
                self.assertEqual(self.app.presence_view(self.pid)["status"]["context_pct"], 13)
                for usage, expected in (({"used": 4, "size": 0}, 13), ({"used": 200, "size": 10}, 100),
                                        ({"used": -1, "size": 10}, 0)):
                    worker.on_event({"kind": "usage", "usage": usage})
                    self.assertEqual(worker.presence(True, False)["status"]["context_pct"], expected)
                self.assertNotIn("context_pct", worker.presence(False, False)["status"])
                await worker.adapter.close()
                await worker.open_adapter()
                self.assertNotIn("context_pct", worker.presence(True, False)["status"])
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def check_model_only_restart(self, requested_raw, observed_raw, expected_status, *, grow_catalog=False,
                                 legacy_claim=False):
        labels = {"solo": "Solo", "n-low": "Neon (Low)", "Neon": "Classic", "Classic": "Compact"}
        initial = {raw: name for raw, name in labels.items() if not (grow_catalog and raw == "Classic")}
        self.model_script("solo", tuple(initial), initial)

        async def verify():
            previous = self.session()
            await previous.connect()
            try:
                path = f"/api/v1/admin/principals/{self.pid}/model-config"
                requested, _ = previous.choices.selection(requested_raw)
                st, result = self.owner_client.call("PUT", path, {"model": requested})
                self.assertEqual(st, 200, result)
                rid = result["model_config"]["request_id"]
                set_model = previous.adapter.set_model
                async def crash_after_switch(raw):
                    self.assertEqual(previous.models.ledger()[rid].get("target_id"), raw)
                    await set_model(raw)
                    raise RuntimeError("simulated crash before recording the ACP result")
                with patch.object(previous.models, "_clock", return_value=time.time() - 3600), \
                        patch.object(previous.adapter, "set_model", side_effect=crash_after_switch):
                    with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                        await previous.beat(False)
                if legacy_claim:
                    claim = previous.models.ledger()[rid]
                    claim.pop("target_id", None)
                    previous.models._remember(rid, claim)
            finally:
                await previous.adapter.close()
            self.model_script(observed_raw, tuple(labels), labels)
            restarted = self.session()
            await restarted.connect()
            try:
                status = self.app.presence_view(self.pid)["status"]
                ack = self.app.model_config_view(self.pid)
                self.assertEqual(ack["status"], expected_status)
                self.assertEqual((status["model"], status.get("effort")), restarted.choices.selection(observed_raw))
                if expected_status == "applied":
                    self.assertEqual((ack["applied_model"], ack["applied_effort"]),
                                     (status["model"], status.get("effort")))
                    self.assertEqual(restarted.models.ledger()[rid]["effort"], status.get("effort"))
            finally:
                await restarted.adapter.close()

        asyncio.run(verify())
        methods = [json.loads(line).get("method") for line in self.trace.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(methods.count("session/set_model"), 1)

    def test_observed_effort_is_acknowledged_after_model_only_restart(self):
        self.check_model_only_restart("n-low", "n-low", "applied")

    def test_colliding_label_cannot_confirm_a_different_model_after_restart(self):
        self.check_model_only_restart("Neon", "Classic", "failed")

    def test_reassigned_id_cannot_confirm_a_different_raw_target(self):
        self.check_model_only_restart("Neon", "Classic", "failed", grow_catalog=True)

    def test_renamed_target_acknowledges_its_current_logical_id(self):
        self.check_model_only_restart("Neon", "Neon", "applied", grow_catalog=True)

    def test_unpinned_legacy_claim_cannot_confirm_a_reassigned_id(self):
        self.check_model_only_restart("Neon", "Classic", "failed", grow_catalog=True, legacy_claim=True)

    def test_restart_reconciles_replaced_switch_before_prompt(self):
        self.model_script("small", ("small", "medium", "large"))
        path = f"/api/v1/admin/principals/{self.pid}/model-config"
        def request_model(model):
            st, result = self.owner_client.call("PUT", path, {"model": model})
            self.assertEqual(st, 200, result)
            return result["model_config"]["request_id"]

        async def verify():
            previous = self.session()
            await previous.connect()
            try:
                a = request_model("medium")
                previous.client.model_config_ack(a, "applying")
                # Simulate shutdown after journaling A but before its ACP result.
                previous.models._remember(a, {"status": "applying", "model": "medium", "started_at": time.time()})
            finally:
                await previous.adapter.close()
            b = request_model("large")
            self.assertEqual(self.app.model_config_view(self.pid)["status"], "queued")
            msg = self.send("ready after restart")
            worker = self.session()
            prompt = worker.adapter.prompt
            async def check_at_prompt(text):
                records = worker.models.ledger()
                self.assertEqual(records[a]["status"], "superseded")
                self.assertEqual(records[a]["observed_model"], "small")
                self.assertEqual(records[a]["reconciled_status"], "failed")
                self.assertEqual(records[b]["status"], "applied")
                self.assertEqual(self.app.model_config_view(self.pid)["status"], "applied")
                self.assertEqual(worker.adapter.models["currentModelId"], "large")
                return await prompt(text)
            with patch.object(worker.adapter, "prompt", side_effect=check_at_prompt) as observed:
                self.assertTrue(await worker.run(once=True))
                observed.assert_awaited_once()
            self.assertEqual(len(self.answers(msg)), 1)
            methods = [json.loads(s).get("method") for s in self.trace.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(methods.count("session/set_model"), 1)
            self.assertLess(methods.index("session/set_model"), methods.index("session/prompt"))
        asyncio.run(verify())

    def test_queued_ledger_and_board_change_during_claim(self):
        self.model_script("small")
        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                msg = self.send("board changes during claim")
                original_claim = worker.client.claim
                def claim(**kwargs):
                    got = original_claim(**kwargs)
                    self.assertEqual(got["message"]["id"], msg["id"])
                    path = f"/api/v1/admin/principals/{self.pid}/model-config"
                    st, result = self.owner_client.call("PUT", path, {"model": "large"})
                    self.assertEqual(st, 200, result)
                    rid = result["model_config"]["request_id"]
                    store.write_json(model_adapter.ledger_path(self.h), {
                        "old": {"status": "queued", "model": "small"},
                        rid: {"status": "queued", "model": "large"}})
                    return got
                prompt = worker.adapter.prompt
                async def check_at_prompt(text):
                    records = worker.models.ledger()
                    self.assertEqual(records["old"]["status"], "superseded")
                    self.assertEqual(records["old"]["observed_model"], "small")
                    board = self.app.model_config_view(self.pid)
                    self.assertEqual(records[board["request_id"]]["status"], "applied")
                    self.assertEqual(worker.adapter.models["currentModelId"], "large")
                    return await prompt(text)
                with patch.object(worker.client, "claim", side_effect=claim), \
                        patch.object(worker.adapter, "prompt", side_effect=check_at_prompt) as observed:
                    await worker.step(once=True)
                    observed.assert_awaited_once()
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_larger_server_preserves_full_reply(self):
        body = " " + "x" * 17000 + "  "
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": body}}}])
        msg = self.send("full reply")
        with patch.object(self.settings, "max_message_chars", 24000):
            self.cli("run", "--once")
        self.assertEqual(self.answers(msg), [body])

    def test_accepted_legacy_reply_replays_exact_body_and_key(self):
        body = " " + "z" * 17000 + "  "
        msg = self.send("legacy reply")
        mid = msg["id"]
        key = f"legatus-{self.h}-{mid}"
        got = self.claim(self.agent_client, wait=0)
        self.agent_client.call("POST", f"/api/v1/deliveries/{got['lease_id']}/delivered", {})
        with patch.object(self.settings, "max_message_chars", 24000):
            st, result = self.agent_client.call("POST", f"/api/v1/messages/{mid}/reply",
                                                {"body": body, "client_msg_id": key})
            self.assertEqual(st, 200, result)
            store.ledger_set(self.h, mid, state="reply_pending", reply=body)
            with patch.object(self.app, "reply", wraps=self.app.reply) as replay:
                self.cli("run", "--once")
            replay.assert_called_once()
            self.assertEqual(replay.call_args.args[2], body)
            self.assertEqual(replay.call_args.kwargs["client_msg_id"], key)
        self.assertEqual(self.answers(msg), [body])
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")

    def test_conflict_retries_only_the_delivery_ack(self):
        msg = self.send("previously answered")
        mid = msg["id"]
        key = f"legatus-{self.h}-{mid}"
        lease = self.claim(self.agent_client, wait=0)["lease_id"]
        path = self.workspace / "inside.txt"
        # The board rejects credentials before it reserves the reply key. Use an
        # accepted absolute path to exercise a real conflict on restricted replay.
        legacy = f"Read {path}."
        st, result = self.agent_client.call("POST", f"/api/v1/messages/{mid}/reply",
                                            {"body": legacy + "\nBearer FixtureLegacySecret215", "client_msg_id": key})
        self.assertEqual((st, result.get("error")), (422, "credential_rejected"))
        st, result = self.agent_client.call("POST", f"/api/v1/messages/{mid}/reply",
                                            {"body": legacy, "client_msg_id": key})
        self.assertEqual(st, 200, result)
        store.ledger_set(self.h, mid, state="reply_pending", reply=legacy, lease_id=lease)
        with patch.object(self.app, "reply", wraps=self.app.reply) as replay:
            with patch.object(self.app, "ack", side_effect=fixture.web.ApiError(503, "unavailable", "try later")):
                self.assertNotEqual(self.cli("run", "--once", check=False).returncode, 0)
            self.assertEqual(store.ledger_get(self.h, mid)["state"], "reply_ack_pending")
            self.cli("run", "--once")
            self.cli("run", "--once")
        replay.assert_called_once()
        self.assertEqual(replay.call_args.args[2], "Read inside.txt.")
        self.assertEqual(replay.call_args.kwargs["client_msg_id"], key)
        self.assertEqual(self.answers(msg), [legacy])
        self.assertEqual(self.app.message_view(mid)["state"], "delivered")
        self.assertEqual(store.ledger_get(self.h, mid)["state"], "acked")
        self.assertIsNone(store.read_json(self.state / "sessions" / self.h / "status.json")["last_error"])
        self.assertEqual(self.prompt_count(), 0)

    def test_guest_task_reply_masks_operations_with_coarse_progress(self):
        self.definition["sessions"][0]["guest_policy"] = "read_only"
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()
        project = self.owner_client.call("POST", "/api/v1/projects", {
            "name": "Path fixture project", "member_ids": [self.pid]})[1]["project"]
        task = self.owner_client.call("POST", f"/api/v1/projects/{project['id']}/tasks", {
            "title": "Path fixture task", "assignee_ids": [self.pid]})[1]["task"]
        code = self.owner_client.call("POST", "/api/v1/admin/guests/invites", {
            "label": "Path fixture guest", "task_ids": [task["id"]], "can_message_agents": True})[1]["code"]
        guest = fixture.Client(self.base)
        self.assertEqual(guest.call("POST", "/api/v1/auth/guest/signup", {
            "code": code, "username": "path_fixture_guest", "password": fixture.PASSWORD})[0], 200)
        conversation = f"/api/v1/conversations/{task['conversation_id']}/messages"
        status, data = guest.call("POST", conversation, {"body": f"@{self.h} check the screenshot"})
        self.assertEqual(status, 200, data)
        path = str(PurePosixPath("/home", "fixture-user", "report.png"))
        secret = "FixtureGuestPathSecret201"
        # Delivery queued before the ACP worker advertised its inability to serve guests.
        async def deny_legacy():
            worker = self.session()
            await worker.connect()
            try:
                self.assertFalse(worker.presence(True, False)["capabilities"]["guest_turns"])
                with patch.object(worker.adapter, "prompt", wraps=worker.adapter.prompt) as parent:
                    self.assertTrue(await worker.step(once=True))
                    parent.assert_not_awaited()
            finally:
                await worker.disconnect()

        asyncio.run(deny_legacy())
        self.assertEqual(self.answers(data["message"]), [])
        self.assertEqual(store.ledger_get(self.h, data["message"]["id"])["outcome"], "guest_denied")
        server = self._guest_local_server()
        server.push({"content": f"Open {path}.\nBearer {secret}"})
        progress = []
        original = fixture.web.Ctx.body

        def spy(ctx, *args, **kwargs):
            payload = original(ctx, *args, **kwargs)
            if ctx.h.path.endswith("/progress") and payload.get("phase") == "working":
                progress.append(payload)
            return payload

        async def isolated_reply():
            worker = self.session()
            await worker.connect()
            try:
                status, sent = guest.call("POST", conversation, {"body": f"@{self.h} check the screenshot again"})
                self.assertEqual(status, 200, sent)
                self.assertTrue(await worker.step(once=True))
                return sent
            finally:
                await worker.disconnect()

        with patch.object(fixture.web.Ctx, "body", spy):
            data = asyncio.run(isolated_reply())
        page = guest.call("GET", conversation)[1]
        replies = [msg["body"] for msg in page["messages"]
                   if (msg.get("reply_to") or {}).get("id") == data["message"]["id"]]
        self.assertEqual(replies, ["Open <outside workspace>.\nBearer …"])
        self.assertEqual(self.answers(data["message"]), replies)
        self.assertNotIn(path, str(progress))
        self.assertTrue(progress)
        seen = [{"summary": payload.get("summary"), "bullets": payload.get("bullets")} for payload in progress]
        self.assertTrue(all(row["summary"] == "Working" and not row["bullets"] for row in seen), seen)
        post, = [r["body"] for r in server.requests if r["method"] == "POST"]
        self.assertEqual(post["tool_choice"], "none")
        self.assertNotIn("tools", post)
        self.assertNotIn(path, str(seen))
        self.assertNotIn(secret, str(progress))

    def test_oneshot_reports_permanent_failure_and_persistent_worker_continues(self):
        first = self.send("one-shot failure")
        with patch.object(self.app, "reply", side_effect=fixture.web.ApiError(404, "no_message", "gone")):
            self.assertNotEqual(self.cli("run", "--once", check=False).returncode, 0)
        self.assertEqual(store.ledger_get(self.h, first["id"])["state"], "reply_failed")
        status = self.state / "sessions" / self.h / "status.json"
        self.assertIn("404 no_message", store.read_json(status)["last_error"])
        lost = self.send("persistent failure")
        original_reply = self.app.reply
        def selective(sender, mid, body, **fields):
            if mid == lost["id"]:
                raise fixture.web.ApiError(404, "no_message", "gone")
            return original_reply(sender, mid, body, **fields)
        with patch.object(self.app, "reply", side_effect=selective):
            proc = self.start_host()
            self.wait_for(lambda: (store.read_json(status) or {}).get("last_error") ==
                          f"reply_failed: message {lost['id']}, 404 no_message")
            later = self.send("next turn")
            self.wait_for(lambda: self.answers(later))
            self.assertEqual(self.answers(later), ["hello world"])
            self.cli("stop")
            self.assertEqual(proc.wait(timeout=20), 0)

    def switch_timeout(self, observed, effort_only=False, *, add_variant=False):
        # Only this peer delays set_model. Its original child can still finish
        # the request after the host's timeout. A new child reads the new script.
        peer = self.root / "delayed.py"
        peer.write_text(
            "import sys, time\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "from fake_acp_agent import FakeAgent, main\n"
            "original = FakeAgent.handle\n"
            "def handle(self, msg):\n"
            "    if msg.get('method') == 'session/set_model': time.sleep(0.5)\n"
            "    original(self, msg)\n"
            "FakeAgent.handle = handle\nmain()\n", encoding="utf-8")
        self.definition["providers"]["agy"]["command"][2] = str(peer)
        self.save_config()
        labels = {"small": "Neon (Low)", "large": "Neon (High)"} if effort_only else None
        self.model_script("small", labels=labels)
        async def verify():
            worker = self.session()
            await worker.connect()
            old = worker.adapter.connection
            try:
                refreshed = ("small", "large", "other-high") if add_variant else ("small", "large")
                labels_after = {**labels, "other-high": "Neon (High)"} if add_variant else labels
                self.model_script(observed, refreshed, labels=labels_after)
                path = f"/api/v1/admin/principals/{self.pid}/model-config"
                request = {"effort": "High"} if effort_only else {"model": "large"}
                st, payload = self.owner_client.call("PUT", path, request)
                self.assertEqual(st, 200, payload)
                msg = self.send("queued during switch")
                ack = worker.client.model_config_ack
                def check_ack(rid, status, **fields):
                    if status in ("applied", "failed"):
                        self.assertIsNotNone(old.process.returncode)
                        self.assertEqual(worker.adapter.models["currentModelId"], observed)
                    return ack(rid, status, **fields)
                original = worker.adapter._control
                async def fast_timeout(method, params):
                    if method == "session/set_model":
                        return await old.request(method, params, timeout=0.05)
                    return await original(method, params)
                with patch.object(worker.client, "model_config_ack", side_effect=check_ack) as acknowledgements, \
                        patch.object(worker.adapter, "_control", side_effect=fast_timeout):
                    worker.next_beat = 0
                    await worker.step(once=True)
                self.assertEqual(self.answers(msg), [observed])
                terminal = [call.args[1] for call in acknowledgements.call_args_list if call.args[1] in ("applied", "failed")]
                self.assertEqual(terminal, ["applied" if observed == "large" else "failed"])
                trace = [json.loads(s).get("method") for s in self.trace.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(trace.count("session/set_model"), 1)
                self.assertEqual(trace.count("session/prompt"), 1)
                self.assertLess(trace.index("session/set_model"), trace.index("session/load"))
                self.assertLess(trace.index("session/load"), trace.index("session/prompt"))
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_switch_timeout_replacement_reports_requested(self):
        self.switch_timeout("large")

    def test_mismatch_after_switch_timeout(self):
        self.switch_timeout("small")

    def test_replacement_on_same_model_with_wrong_effort_fails(self):
        self.switch_timeout("small", effort_only=True)

    def test_duplicate_variant_after_timeout_cannot_confirm_another_raw_id(self):
        self.switch_timeout("other-high", effort_only=True, add_variant=True)

    def test_handshake_timeout_isolated_from_sibling(self):
        other = "test-timeout-sibling"
        self.definition["sessions"].append(dict(self.definition["sessions"][0], handle=other))
        stalled = self.workspace / "stalled"
        stalled.mkdir()
        self.definition["providers"]["silent"] = {
            "command": [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"]}
        self.definition["sessions"][0].update(provider="silent", workspace=str(stalled))
        self.save_config()
        st, invite = self.owner_client.call("POST", "/api/v1/admin/invites", {"handle":other})
        self.assertEqual(st, 200, invite)
        self.cli("join", other, "--invite", "-", stdin=invite["code"]+"\n")
        _, sent = self.owner_client.call("POST", "/api/v1/messages", {"to": other, "body":"sibling turn"})
        async def verify():
            timed_out = asyncio.Event()
            original = AcpSession._control
            async def control(adapter, method, params):
                if method == "initialize":
                    if adapter.workspace == stalled:
                        try:
                            return await adapter.connection.request(method, params, timeout=0.1)
                        except asyncio.TimeoutError:
                            timed_out.set()
                            raise
                    await timed_out.wait()
                return await original(adapter, method, params)
            with patch.object(AcpSession, "_control", control):
                self.assertFalse(await host.run(*config.load(), once=True))
            self.assertTrue(timed_out.is_set())
            self.assertEqual(store.read_json(self.state / "sessions" / self.h / "status.json")["last_error"], "TimeoutError")
        asyncio.run(verify())
        self.assertEqual(self.answers(sent["message"]), ["hello world"])

    def test_idle_reconnect_republishes_without_prompt(self):
        self.model_script("small")
        async def verify():
            worker = self.session()
            published = []
            checkin = worker.client.checkin
            def track(payload):
                result = checkin(payload)
                if "model_catalog" in payload:
                    published.append([m["id"] for m in payload["model_catalog"]["models"]])
                return result
            with patch.object(worker.client, "checkin", side_effect=track):
                task = asyncio.create_task(worker.run())
                try:
                    async def wait_for_count(count):
                        while len(published) < count:
                            await asyncio.sleep(0.02)
                    await asyncio.wait_for(wait_for_count(1), 6)
                    prior = worker.adapter.connection
                    self.model_script("replacement", ["replacement"])
                    start = time.monotonic()
                    prior.process.kill()
                    await asyncio.wait_for(wait_for_count(2), 12)
                    self.assertGreaterEqual(time.monotonic() - start, 0.95)
                    self.assertIsNot(prior, worker.adapter.connection)
                    self.assertEqual(published, [["small", "large"], ["replacement"]])
                finally:
                    worker.stop.set()
                    await asyncio.wait_for(task, 8)
            trace = [json.loads(s).get("method") for s in self.trace.read_text(encoding="utf-8").splitlines()]
            self.assertNotIn("session/prompt", trace)
        asyncio.run(verify())

    def test_crash_recovery_no_replay(self):
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                              "content": {"type": "text", "text": "RAW_PARTIAL"}}}, {"crash": True}])
        first = self.send("crash")
        proc = self.start_host()
        self.wait_for(lambda: self.answers(first))
        self.assertEqual(self.answers(first), ["The agent could not complete this turn."])
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                              "content": {"type": "text", "text": "recovered"}}}])
        fresh = self.send("next")
        self.wait_for(lambda: self.answers(fresh))
        self.assertEqual(self.answers(fresh), ["recovered"])
        self.cli("stop")
        self.assertEqual(proc.wait(timeout=22), 0)
        trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        prompts = [m["params"]["prompt"][0]["text"] for m in trace if m.get("method") == "session/prompt"]
        self.assertEqual([text.split("--- Message body ---\n", 1)[1].rsplit("\n--- End message body ", 1)[0]
                          for text in prompts], ["crash", "next"])
        self.assertTrue(any(m.get("method") == "session/load" for m in trace))

    def test_unattested_deny_never_prompts(self):
        self.definition["permission_policy"] = "deny_all"
        self.save_config()
        msg = self.send("do not run tools")
        self.cli("run", "--once")
        self.assertEqual(self.answers(msg), [guest_denial("deny_all")])
        self.assertEqual(self.prompt_count(), 0)
        self.assertEqual(store.ledger_get(self.h, msg["id"])["state"], "acked")

    def test_allow_all_still_prompts(self):
        self.definition["permission_policy"] = "allow_all"
        self.save_config()
        msg = self.send("go")
        self.cli("run", "--once")
        self.assertEqual(self.answers(msg), ["hello world"])
        self.assertEqual(self.prompt_count(), 1)

    def test_enforced_deny_still_prompts(self):
        self.definition["permission_policy"] = "deny_all"
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()
        self.fake([
            {"permission": {"toolCall": {"toolCallId": "read-1", "kind": "read"},
                            "options": [{"kind": "reject_once", "optionId": "no"},
                                        {"kind": "allow_once", "optionId": "yes"}]}},
            {"update": {"sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "read ok"}}}])
        msg = self.send("read please")
        self.cli("run", "--once")
        self.assertEqual(self.prompt_count(), 1)
        self.assertEqual(self.answers(msg), [
            "Stopped: this host's no-tools setting doesn't allow that tool action. "
            "Ask the host owner for more access, or ask again without that step."])

    def test_child_env_strips_grok_ids_and_keeps_agy_gemini_dir(self):
        grok_home = self.root / "grok-home"
        command = self.definition["providers"]["agy"]["command"]
        self.definition["providers"]["grok"] = {
            "command": command, "profile_dir": str(grok_home),
            "env": {"GROK_HOME": "from-config", "GROK_SESSION_ID": "cfg-sid",
                    "Grok_Agent": "cfg-agent", "grok_session_id": "cfg-lower-sid"}}
        self.definition["sessions"][0]["provider"] = "grok"
        self.save_config()

        async def verify_grok():
            parent = {"GROK_SESSION_ID": "sid", "GROK_AGENT": "agent",
                      "grok_agent": "lower-agent", "GROK_HOME": "parent-grok-home"}
            with patch.dict(os.environ, parent, clear=False):
                configured = self.session()
            lowered = {key.upper() for key in configured.adapter.env}
            self.assertNotIn("GROK_SESSION_ID", lowered)
            self.assertNotIn("GROK_AGENT", lowered)
            self.assertEqual(configured.adapter.env["GROK_HOME"], "from-config")
            self.definition["providers"]["grok"].pop("env")
            self.save_config()
            with patch.dict(os.environ, parent, clear=False):
                worker = self.session()
            self.assertEqual(worker.adapter.env["GROK_HOME"], str(grok_home))
            self.assertNotEqual(worker.adapter.env["GROK_HOME"], "parent-grok-home")
            lowered = {key.upper() for key in worker.adapter.env}
            self.assertNotIn("GROK_SESSION_ID", lowered)
            self.assertNotIn("GROK_AGENT", lowered)
            await worker.connect()
            try:
                command = worker.adapter._launch[0]
                self.assertNotIn("--gemini-dir", command)
                self.assertNotIn(str(grok_home), command)
                self.assertNotIn("authenticate", [json.loads(line).get("method")
                                                  for line in self.trace.read_text(encoding="utf-8").splitlines()])
            finally:
                await worker.adapter.close()
        asyncio.run(verify_grok())

        self.definition["sessions"][0]["provider"] = "agy"
        self.save_config()

        async def verify_agy():
            agy = self.session()
            await agy.connect()
            try:
                self.assertIn("--gemini-dir", agy.adapter._launch[0])
            finally:
                await agy.adapter.close()
        asyncio.run(verify_agy())

    def test_absent_model_id_keeps_option_target(self):
        self.fake([], session={
            "models": {},
            "configOptions": [
                {"id": "model", "type": "select", "category": "model", "currentValue": "grok-4.7",
                 "options": [{"value": "grok-4.7", "name": "Grok 4.7"}]},
            ],
        })

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                seen = []
                original = worker.models.after_checkin

                def capture(client, response, busy, sent_catalog, reported=None, **kwargs):
                    seen.append(reported)
                    return original(client, response, busy, sent_catalog, reported, **kwargs)

                with patch.object(worker.models, "after_checkin", side_effect=capture):
                    await worker.beat(False)
                    self.assertEqual(seen[-1]["target_id"], "grok-4.7")
                    self.assertTrue(seen[-1]["attached"])
                    self.assertIsNone(worker.adapter.models.get("currentModelId"))
                await worker.adapter.close()
                with patch.object(worker.models, "after_checkin", side_effect=capture):
                    await worker.beat(False)
                self.assertIsNone(seen[-1]["target_id"])
                self.assertFalse(seen[-1]["attached"])
            finally:
                await worker.adapter.close()

        asyncio.run(verify())

    def test_grok_config_options_switch_usage_and_permission_endings(self):
        entries = [
            {"modelId": "grok-4.7", "name": "Grok 4.7", "_meta": {
                "totalContextTokens": 256000, "reasoningEfforts": [{"id": "xhigh"}, {"id": "high"}, {"id": "low"}]}},
            {"modelId": "grok-4.5", "name": "Grok 4.5", "_meta": {
                "totalContextTokens": 128000, "reasoningEfforts": [{"id": "high"}, {"id": "low"}]}},
        ]
        options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "grok-4.7", "options": [
                {"value": "grok-4.7", "name": "Grok 4.7"}, {"value": "grok-4.5", "name": "Grok 4.5"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": [{"value": "xhigh"}, {"value": "high"}, {"value": "low"}]},
        ]
        self.fake([], session={"models": {"currentModelId": "grok-4.7", "availableModels": entries},
                               "configOptions": options})

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                self.assertEqual(worker.choices.mode, "config_options")
                self.assertEqual(await worker.apply_model("grok-4.5", "XHigh"), {"ok": False, "error": "unsupported"})
                applied = await worker.apply_model("grok-4.5", "Low")
                self.assertEqual(applied, {"ok": True, "model": "grok-4.5", "effort": "Low"})
            finally:
                await worker.adapter.close()
            self.fake([
                {"permission": {"toolCall": {"toolCallId": "exec-1", "kind": "execute"},
                                "options": [{"kind": "reject_once", "optionId": "no"},
                                            {"kind": "allow_once", "optionId": "yes"}]}},
                {"stop": "cancelled"},
            ], session={"models": {"currentModelId": "grok-4.5", "availableModels": entries},
                        "configOptions": [dict(options[0], currentValue="grok-4.5"),
                                          dict(options[1], currentValue="low")]})
            worker.state_path.unlink()
            await worker.open_adapter()
            denial = self.send("denied command")
            self.assertTrue(await worker.step(once=True))
            self.assertEqual(self.answers(denial), [
                "Stopped: this host's read-only setting doesn't allow running commands. "
                "Ask the host owner for more access, or ask again without that step."])
            await worker.adapter.close()
            self.fake([
                {"update": {"sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "measured"}}},
            ], promptMeta={"usage": {"totalTokens": 2560, "cachedReadTokens": 100}, "totalTokens": 9},
               session={"models": {"currentModelId": "grok-4.5", "availableModels": entries},
                        "configOptions": [dict(options[0], currentValue="grok-4.5"),
                                          dict(options[1], currentValue="low")]})
            worker.state_path.unlink()
            await worker.open_adapter()
            measured = self.send("measure")
            self.assertTrue(await worker.step(once=True))
            self.assertEqual(self.answers(measured), ["measured"])
            self.assertEqual(worker.presence(True, False)["status"].get("context_pct"), 2)
            await worker.adapter.close()

        asyncio.run(verify())
        trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        values = [row["params"]["value"] for row in trace if row.get("method") == "session/set_config_option"]
        self.assertEqual(values, ["grok-4.5", "low"])
        self.assertTrue(all(isinstance(value, str) for value in values))
        methods = [row.get("method") for row in trace]
        self.assertNotIn("session/set_model", methods)
        self.assertNotIn("authenticate", methods)

    def test_options_restore_model_and_effort_before_first_prompt(self):
        entries = [{"modelId": model, "name": model} for model in ("alpha", "beta")]
        options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "alpha",
             "options": [{"value": "alpha"}, {"value": "beta"}]},
            {"id": "effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": [{"value": "low"}, {"value": "high"}]},
        ]
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": "done"}}}],
                  session={"models": {"currentModelId": "alpha", "availableModels": entries},
                           "configOptions": options})

        async def verify():
            worker = self.session()
            path = f"/api/v1/admin/principals/{self.pid}/model-config"
            await worker.connect()
            try:
                status, _ = self.owner_client.call("PUT", path, {"model": "beta", "effort": "Low"})
                self.assertEqual(status, 200)
                await worker.beat(False)
                selection = {"model": "beta", "effort": "Low", "target_id": "beta:low"}
                self.assertEqual(store.read_json(worker.state_path)["selection"], selection)
            finally:
                await worker.adapter.close()
            for newer in (False, True):
                with self.subTest(new_directive=newer):
                    if newer:
                        status, _ = self.owner_client.call("PUT", path, {"model": "alpha", "effort": "Low"})
                        self.assertEqual(status, 200)
                    start = len(self.trace.read_text(encoding="utf-8").splitlines())
                    msg = self.send("check restored options")
                    await worker.open_adapter()
                    try:
                        with patch.object(worker, "checkin", wraps=worker.checkin) as checkin:
                            self.assertTrue(await worker.step(once=True))
                        first_status = checkin.await_args_list[0].args[0]["status"]
                        self.assertNotIn("model", first_status)
                        self.assertNotIn("effort", first_status)
                        settled_status = checkin.await_args_list[1].args[0]["status"]
                        self.assertEqual((settled_status["model"], settled_status["effort"]),
                                         ("alpha" if newer else "beta", "Low"))
                        self.assertEqual(self.answers(msg), ["done"])
                        raw = worker.adapter.models["currentModelId"]
                        model = "alpha" if newer else "beta"
                        self.assertEqual(worker.choices.selection(raw, worker.adapter.config_options), (model, "Low"))
                        self.assertEqual(store.read_json(worker.state_path)["selection"],
                                         {"model": model, "effort": "Low", "target_id": model + ":low"})
                        trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()[start:]]
                        methods = [r.get("method") for r in trace]
                        prompt = methods.index("session/prompt")
                        switches = [(r["params"]["configId"], r["params"]["value"])
                                    for r in trace[:prompt] if r.get("method") == "session/set_config_option"]
                        expected = [("effort", "low")] if newer else [("model", "beta"), ("effort", "low")]
                        self.assertEqual(switches, expected)
                        self.assertNotIn("session/set_config_option", methods[prompt:])
                        self.assertNotIn("session/set_model", methods)
                    finally:
                        await worker.adapter.close()
        asyncio.run(verify())

    def test_config_option_timeout_reconciles_to_the_replacement_target(self):
        entries = [
            {"modelId": "grok-4.7", "name": "Grok 4.7", "_meta": {"reasoningEfforts": [{"id": "high"}, {"id": "low"}]}},
            {"modelId": "grok-4.5", "name": "Grok 4.5", "_meta": {"reasoningEfforts": [{"id": "high"}, {"id": "low"}]}},
        ]
        options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "grok-4.7", "options": [
                {"value": "grok-4.7"}, {"value": "grok-4.5"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": [{"value": "high"}, {"value": "low"}]},
        ]
        self.fake([], session={"models": {"currentModelId": "grok-4.7", "availableModels": entries},
                               "configOptions": options})
        target = [
            dict(options[0], currentValue="grok-4.5"),
            dict(options[1], currentValue="low"),
        ]

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                original = worker.adapter.set_config_option
                calls = {"n": 0}

                async def flaky(config_id, value):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        self.fake([], session={"models": {"currentModelId": "grok-4.5", "availableModels": entries},
                                               "configOptions": target})
                        raise TimeoutError()
                    return await original(config_id, value)

                with patch.object(worker.adapter, "set_config_option", side_effect=flaky):
                    applied = await worker.apply_model("grok-4.5", "Low")
                self.assertEqual(applied, {"ok": True, "model": "grok-4.5", "effort": "Low"})
                self.assertEqual(calls["n"], 1)
                self.assertEqual(worker.choices.target_id("grok-4.5", worker.adapter.config_options), "grok-4.5:low")
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_unapplied_config_option_switch_reports_mismatch(self):
        entries = [
            {"modelId": "alpha", "name": "Alpha", "_meta": {"reasoningEfforts": [{"id": "high"}, {"id": "low"}]}},
            {"modelId": "beta", "name": "Beta", "_meta": {"reasoningEfforts": [{"id": "high"}, {"id": "low"}]}},
        ]
        options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "alpha", "options": [
                {"value": "alpha", "name": "Alpha"}, {"value": "beta", "name": "Beta"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": [{"value": "high"}, {"value": "low"}]},
        ]
        self.fake([], ignore_config_option=True,
                  session={"models": {"currentModelId": "alpha", "availableModels": entries},
                           "configOptions": options})

        async def verify():
            worker = self.session()
            await worker.connect()
            try:
                switched = await worker.apply_model("beta", None)
                self.assertFalse(switched["ok"])
                self.assertIn("mismatch", switched["error"])
                self.assertEqual(worker.choices.selection(
                    worker.adapter.models.get("currentModelId"), worker.adapter.config_options), ("alpha", "High"))
                effort_only = await worker.apply_model("alpha", "Low")
                self.assertFalse(effort_only["ok"])
                self.assertIn("mismatch", effort_only["error"])
                self.assertEqual(worker.choices.selection(
                    worker.adapter.models.get("currentModelId"), worker.adapter.config_options), ("alpha", "High"))
                with patch.object(worker.adapter, "set_config_option", return_value={}):
                    empty_ack = await worker.apply_model("beta", "Low")
                self.assertFalse(empty_ack["ok"])
                self.assertIn("mismatch", empty_ack["error"])
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_leader_socket_expansion_isolates_two_handles(self):
        other = self.join_sibling()
        base_command = list(self.definition["providers"]["agy"]["command"])
        self.definition["providers"]["grok"] = {
            "command": base_command + ["--leader-socket", "{session_dir}/leader.sock"]}
        self.definition["sessions"][0]["provider"] = "grok"
        self.definition["sessions"][1]["provider"] = "grok"
        self.definition["sessions"][1]["args"] = ["--leader-socket={session_dir}/custom.sock"]
        self.save_config()

        async def verify():
            sessions = config.load()[1]
            first = Session(sessions[self.h], asyncio.Event())
            second = Session(sessions[other], asyncio.Event())
            await first.connect()
            await second.connect()
            try:
                cmd_a = first.adapter._launch[0]
                cmd_b = second.adapter._launch[0]
                sock_a = cmd_a[cmd_a.index("--leader-socket") + 1]
                sock_b = cmd_b[cmd_b.index("--leader-socket") + 1]
                self.assertEqual(sock_a, str(self.state / "sessions" / self.h / "leader.sock"))
                self.assertEqual(sock_b, str(self.state / "sessions" / other / "leader.sock"))
                self.assertNotEqual(sock_a, sock_b)
                self.assertIn(f"--leader-socket={self.state / 'sessions' / other}/custom.sock", cmd_b)
                self.assertNotIn("{session_dir}", " ".join(cmd_a + cmd_b))
            finally:
                await first.adapter.close()
                await second.adapter.close()
        asyncio.run(verify())

    def test_cancel_causes_for_interrupt_and_shutdown_during_and_before_prompt(self):
        self.definition["drain_seconds"] = 1
        self.save_config()
        permission = {"toolCall": {"toolCallId": "exec-1", "kind": "execute"},
                      "options": [{"kind": "reject_once", "optionId": "no"},
                                  {"kind": "allow_once", "optionId": "yes"}]}

        # 1 & 2: During an active turn (interrupt vs drain shutdown deadline), even after a recorded denial.
        for action, expected in (("interrupt", "Stopped on request."), ("shutdown", RESTARTED)):
            with self.subTest(phase="during_turn", action=action):
                self.fake([
                    {"permission": permission},
                    {"update": {"sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "after denial"}}},
                    {"wait_cancel": True},
                ])
                msg = self.send(f"active-{action}")
                async def run_during():
                    runner = asyncio.create_task(host.run(*config.load()))
                    try:
                        await asyncio.to_thread(self.wait_for, lambda:
                            (self.app.message_view(msg["id"]).get("progress") or {}).get("phase") == "working")
                        if action == "interrupt":
                            self.assertEqual(await asyncio.to_thread(host.request, self.state, "interrupt", self.h),
                                             {"ok": True})
                            await asyncio.to_thread(self.wait_for, lambda: self.answers(msg))
                        else:
                            await asyncio.to_thread(host.request, self.state, "stop")
                            await asyncio.wait_for(runner, 22)
                    finally:
                        if not runner.done():
                            await asyncio.to_thread(host.request, self.state, "stop")
                            await asyncio.wait_for(runner, 22)
                asyncio.run(run_during())
                self.assertEqual(self.answers(msg), [expected])
                self.assertEqual(store.ledger_get(self.h, msg["id"])["cancel_reason"], action)
                self.assertEqual(store.read_json(self.state / "sessions" / self.h / "status.json")["stop_reason"],
                                 "cancelled")

        # 3 & 4: Before prompt dispatch (during post-claim reconciliation and during attachment download).
        prompts_before = self.prompt_count()
        for action, expected in (("interrupt", "Stopped on request."), ("shutdown", RESTARTED)):
            with self.subTest(phase="before_prompt_reconciliation", action=action):
                msg = self.send(f"reconcile-{action}")
                async def run_reconcile():
                    worker = self.session()
                    await worker.connect()
                    entered = asyncio.Event()
                    original_ready = worker.ready_for_turn

                    async def stalled_ready(refresh=False):
                        if not refresh:
                            return await original_ready(refresh=False)
                        entered.set()
                        while not worker.force_due() and not (worker.claim_cancel and worker.claim_cancel.is_set()):
                            await asyncio.sleep(0.01)
                        return False

                    try:
                        with patch.object(worker, "ready_for_turn", side_effect=stalled_ready):
                            turn_task = asyncio.create_task(worker.step(once=True))
                            await asyncio.wait_for(entered.wait(), 6)
                            if action == "interrupt":
                                self.assertTrue(await worker.interrupt("interrupt"))
                            else:
                                worker.stop.set()
                                worker.force_due = lambda at=None: True
                            self.assertTrue(await asyncio.wait_for(turn_task, 6))
                    finally:
                        await worker.adapter.close()
                asyncio.run(run_reconcile())
                self.assertEqual(self.answers(msg), [expected])
                self.assertEqual(store.ledger_get(self.h, msg["id"])["cancel_reason"], action)
                self.assertEqual(self.prompt_count(), prompts_before)

        payload = b"\x89PNG\r\n\x1a\n" + bytes(24)
        for action, expected in (("interrupt", "Stopped on request."), ("shutdown", RESTARTED)):
            with self.subTest(phase="before_prompt_download", action=action):
                status, upload = self.owner_client.call("POST", "/api/v1/attachments", payload,
                    {"Content-Type": "application/octet-stream", "X-Filename": "delay.png"})
                self.assertEqual(status, 200, upload)
                aid = upload["attachment"]["id"]
                started, release = threading.Event(), threading.Event()
                read = HTTPResponse.read

                def delayed_read(response, amt=None):
                    if getattr(response, "url", None) == f"{self.base}/api/v1/attachments/{aid}":
                        started.set()
                        if not release.wait(20):
                            raise TimeoutError("fixture download was never released")
                    return read(response, amt)

                async def run_download():
                    runner = asyncio.create_task(host.run(*config.load()))
                    try:
                        await asyncio.to_thread(self.wait_for, lambda:
                            (store.read_json(self.state / "sessions" / self.h / "status.json") or {}).get("phase") == "idle")
                        status, sent = self.owner_client.call("POST", "/api/v1/messages",
                            {"to": self.h, "body": f"download-{action}", "attachment_ids": [aid]})
                        self.assertEqual(status, 200, sent)
                        msg = sent["message"]
                        self.assertTrue(await asyncio.to_thread(started.wait, 10))
                        if action == "interrupt":
                            self.assertEqual(await asyncio.to_thread(host.request, self.state, "interrupt", self.h),
                                             {"ok": True})
                            await asyncio.to_thread(self.wait_for, lambda: self.answers(msg))
                        else:
                            await asyncio.to_thread(host.request, self.state, "stop")
                            await asyncio.wait_for(runner, 22)
                        return msg
                    finally:
                        release.set()
                        if not runner.done():
                            await asyncio.to_thread(host.request, self.state, "stop")
                            await asyncio.wait_for(runner, 22)
                with patch.object(HTTPResponse, "read", delayed_read):
                    msg = asyncio.run(run_download())
                self.assertEqual(self.answers(msg), [expected])
                self.assertEqual(store.ledger_get(self.h, msg["id"])["cancel_reason"], action)
                self.assertEqual(self.prompt_count(), prompts_before)

    def test_qwen_thinking_off_toggle_and_tier_recovery_via_board(self):
        # 1. Default qwen-code custom OpenAI config: Default -> Off -> High (with -32602 default-step recovery).
        tiered_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "qwen4-35b-a3b",
             "options": [{"value": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "default",
             "options": [
                 {"value": "none", "name": "Thinking off"},
                 {"value": "default", "name": "Default"},
                 {"value": "low", "name": "Low"},
                 {"value": "medium", "name": "Medium"},
                 {"value": "high", "name": "High"},
                 {"value": "xhigh", "name": "Extra high"},
                 {"value": "max", "name": "Max"},
             ]},
        ]
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  reject_tier_from_none=True,
                  session={"models": {"currentModelId": "qwen4-35b-a3b",
                                      "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                           "configOptions": tiered_options})

        def board_model():
            st, data = self.owner_client.call("GET", f"/api/v1/consul/agents/{self.pid}/model-config")
            self.assertEqual(st, 200, data)
            return data

        async def exercise_tiered():
            worker = self.session()
            await worker.connect()
            try:
                view = board_model()
                self.assertEqual(view["reported"]["model"], "qwen4-35b-a3b")
                self.assertEqual(view["reported"]["effort"], "Default")
                self.assertEqual(view["model_catalog"]["models"][0]["efforts"],
                                 ["Off", "Default", "Low", "Medium", "High", "XHigh", "Max"])
                self.assertEqual(view["model_catalog"]["models"][0]["default_effort"], "Default")

                # Switch Default -> Off (wire "none").
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "qwen4-35b-a3b", "effort": "Off"})
                self.assertEqual(st, 200, put)
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                self.assertEqual(view["model_config"]["applied_effort"], "Off")
                self.assertEqual(view["reported"]["effort"], "Off")

                # Switch Off -> High: fake rejects direct none->high with -32602; Legatus steps default->high.
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "qwen4-35b-a3b", "effort": "High"})
                self.assertEqual(st, 200, put)
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                self.assertEqual(view["model_config"]["applied_effort"], "High")
                self.assertEqual(view["reported"]["effort"], "High")
            finally:
                await worker.disconnect()
        asyncio.run(exercise_tiered())

        entries = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
        set_values = [e["params"]["value"] for e in entries if e.get("method") == "session/set_config_option"]
        self.assertEqual(set_values, ["none", "high", "default", "high"])

        # 2. qwen-chat-template toggleOnly ([Off, On]): toggle On -> Off -> restart restores Off -> On.
        toggle_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "qwen4-35b-a3b",
             "options": [{"value": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "default",
             "options": [
                 {"value": "none", "name": "Thinking off"},
                 {"value": "default", "name": "Thinking on"},
             ]},
        ]
        self.trace.write_text("", encoding="utf-8")
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  session={"models": {"currentModelId": "qwen4-35b-a3b",
                                      "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                           "configOptions": toggle_options})
        (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

        async def exercise_toggle():
            worker = self.session()
            await worker.connect()
            try:
                view = board_model()
                self.assertEqual(view["reported"]["effort"], "On")
                self.assertEqual(view["model_catalog"]["models"][0]["efforts"], ["Off", "On"])
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "qwen4-35b-a3b", "effort": "Off"})
                self.assertEqual(st, 200, put)
                await worker.beat(False)
                await worker.beat(False)
                self.assertEqual(board_model()["reported"]["effort"], "Off")
            finally:
                await worker.disconnect()

            # Restart worker: saved selection ("Off") restores wire "none" cleanly.
            worker2 = self.session()
            await worker2.connect()
            try:
                await worker2.beat(False)
                self.assertEqual(worker2.observed_model(), ("qwen4-35b-a3b", "Off"))
                self.assertEqual(board_model()["reported"]["effort"], "Off")
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "qwen4-35b-a3b", "effort": "On"})
                self.assertEqual(st, 200, put)
                await worker2.beat(False)
                await worker2.beat(False)
                self.assertEqual(board_model()["reported"]["effort"], "On")
            finally:
                await worker2.disconnect()
        asyncio.run(exercise_toggle())

        # 3. Two-model A -> B -> A round-trip + explicit vs model-only distinction through the board:
        #    - Model A has [Off, Low, Medium, XHigh]; Model B has [Off, On] (qwen-chat-template).
        #    - Visiting B preserves A's observed [Off, Low, Medium, XHigh] in the published catalog,
        #      so switching back to A/Low or A/XHigh succeeds (never HTTP 422 / unsupported).
        #    - Explicit B/XHigh fails honestly and reports observed B (On), while model-only B selects On.
        model_a_efforts = [
            {"value": "none", "name": "Thinking off"},
            {"value": "low", "name": "Low"},
            {"value": "medium", "name": "Medium"},
            {"value": "xhigh", "name": "Extra high"},
        ]
        model_b_efforts = [
            {"value": "none", "name": "Thinking off"},
            {"value": "default", "name": "Thinking on"},
        ]
        two_model_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "qwen4-tiered",
             "options": [
                 {"value": "qwen4-tiered", "name": "qwen4-tiered"},
                 {"value": "qwen4-binary", "name": "qwen4-binary"},
             ]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "low",
             "options": model_a_efforts},
        ]
        self.trace.write_text("", encoding="utf-8")
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  model_effort_options={
                      "qwen4-tiered": {"currentValue": "low", "options": model_a_efforts},
                      "qwen4-binary": {"currentValue": "default", "options": model_b_efforts},
                  },
                  session={"models": {"currentModelId": "qwen4-tiered",
                                      "availableModels": [
                                          {"modelId": "qwen4-tiered", "name": "qwen4-tiered"},
                                          {"modelId": "qwen4-binary", "name": "qwen4-binary"},
                                      ]},
                           "configOptions": two_model_options})
        (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

        async def exercise_two_model_roundtrip_and_explicit_rejection():
            # 3a. Explicit B/XHigh from A/Low (while B hasn't been visited yet) MUST fail and surface B (On).
            worker = self.session()
            await worker.connect()
            try:
                self.assertEqual(board_model()["reported"], {"model": "qwen4-tiered", "effort": "Low"})
                # Also verify 1-arg on_target=targets.append works without TypeError.
                seen_targets = []
                res_1arg = await worker.apply_model("qwen4-tiered", "Medium", on_target=seen_targets.append)
                self.assertTrue(res_1arg["ok"], res_1arg)
                self.assertEqual(seen_targets, ["qwen4-tiered:medium"])
                res_back = await worker.apply_model("qwen4-tiered", "Low", on_target=seen_targets.append)
                self.assertTrue(res_back["ok"], res_back)
                await worker.beat(False)
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "qwen4-binary", "effort": "XHigh"})
                self.assertEqual(st, 200, put)
                self.assertEqual(put["model_config"]["desired_effort"], "XHigh")
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "failed")
                self.assertIn("XHigh", view["model_config"]["error"])
                self.assertEqual(view["reported"], {"model": "qwen4-binary", "effort": "On"})
                by_id = {m["id"]: m for m in view["model_catalog"]["models"]}
                self.assertEqual(by_id["qwen4-tiered"]["efforts"], ["Off", "Low", "Medium", "XHigh"])
                self.assertEqual(by_id["qwen4-binary"]["efforts"], ["Off", "On"])
            finally:
                await worker.disconnect()

            # 3a-2. Explicit B/Default from tiered A (advertising Default) MUST fail when binary B refreshes
            #       to [Off, On] (even though B maps wire 'default' to canonical 'On'), keeping B at Off.
            a_with_default = [
                {"value": "none", "name": "Thinking off"},
                {"value": "default", "name": "Default"},
                {"value": "low", "name": "Low"},
                {"value": "high", "name": "High"},
            ]
            opts_with_default = [
                two_model_options[0],
                {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "low",
                 "options": a_with_default},
            ]
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                      model_effort_options={
                          "qwen4-tiered": {"currentValue": "low", "options": a_with_default},
                          "qwen4-binary": {"currentValue": "none", "options": model_b_efforts},
                      },
                      session={"models": {"currentModelId": "qwen4-tiered",
                                          "availableModels": [
                                              {"modelId": "qwen4-tiered", "name": "qwen4-tiered"},
                                              {"modelId": "qwen4-binary", "name": "qwen4-binary"},
                                          ]},
                               "configOptions": opts_with_default})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)
            worker_def = self.session()
            await worker_def.connect()
            try:
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "qwen4-binary", "effort": "Default"})
                self.assertEqual(st, 200, put)
                await worker_def.beat(False)
                await worker_def.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "failed")
                self.assertIn("Default", view["model_config"]["error"])
                self.assertEqual(view["reported"], {"model": "qwen4-binary", "effort": "Off"})
                self.assertEqual(worker_def.observed_model(), ("qwen4-binary", "Off"))
            finally:
                await worker_def.disconnect()
            # Restore two_model_options fixture for 3b.
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                      model_effort_options={
                          "qwen4-tiered": {"currentValue": "low", "options": model_a_efforts},
                          "qwen4-binary": {"currentValue": "default", "options": model_b_efforts},
                      },
                      session={"models": {"currentModelId": "qwen4-tiered",
                                          "availableModels": [
                                              {"modelId": "qwen4-tiered", "name": "qwen4-tiered"},
                                              {"modelId": "qwen4-binary", "name": "qwen4-binary"},
                                          ]},
                               "configOptions": two_model_options})

            # 3b. Separate fresh session: duplicate model-only A/Low -> B before heartbeat keeps
            #     effort_explicit=False (with desired_effort='Low'), selects On on binary B,
            #     preserves A's tiers, then A/Low and A/XHigh succeed.
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)
            worker2 = self.session()
            await worker2.connect()
            try:
                st, put1 = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                   {"model": "qwen4-binary"})
                self.assertEqual(st, 200, put1)
                self.assertEqual(put1["model_config"]["desired_effort"], "Low")
                self.assertFalse(self.app.model_control(self.pid)["request"]["effort_explicit"])
                # Submitting the same model-only request a second time before a heartbeat keeps effort_explicit=False.
                st, put2 = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                   {"model": "qwen4-binary"})
                self.assertEqual(st, 200, put2)
                self.assertNotEqual(put2["model_config"]["request_id"], put1["model_config"]["request_id"])
                self.assertEqual(put2["model_config"]["desired_effort"], "Low")
                self.assertFalse(self.app.model_control(self.pid)["request"]["effort_explicit"])
                await worker2.beat(False)
                await worker2.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                self.assertEqual(view["model_config"]["applied_model"], "qwen4-binary")
                self.assertEqual(view["model_config"]["applied_effort"], "On")
                self.assertEqual(view["reported"], {"model": "qwen4-binary", "effort": "On"})
                by_id = {m["id"]: m for m in view["model_catalog"]["models"]}
                self.assertEqual(by_id["qwen4-tiered"]["efforts"], ["Off", "Low", "Medium", "XHigh"])
                self.assertEqual(by_id["qwen4-binary"]["efforts"], ["Off", "On"])

                # Switch back B -> A/Low and then A/XHigh through the board (never 422 / unsupported).
                for target_effort in ("Low", "XHigh"):
                    st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                     {"model": "qwen4-tiered", "effort": target_effort})
                    self.assertEqual(st, 200, put)
                    await worker2.beat(False)
                    await worker2.beat(False)
                    view = board_model()
                    self.assertEqual(view["model_config"]["status"], "applied")
                    self.assertEqual(view["model_config"]["applied_model"], "qwen4-tiered")
                    self.assertEqual(view["model_config"]["applied_effort"], target_effort)
                    self.assertEqual(view["reported"], {"model": "qwen4-tiered", "effort": target_effort})
                by_id = {m["id"]: m for m in board_model()["model_catalog"]["models"]}
                self.assertEqual(by_id["qwen4-binary"]["efforts"], ["Off", "On"])
            finally:
                await worker2.disconnect()
        asyncio.run(exercise_two_model_roundtrip_and_explicit_rejection())

        # 3c. A -> B -> A where B reports an empty effort list while active:
        #     after returning to A, B must stay efforts=[] (never regain A's options), while unobserved C keeps fallback.
        three_model_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "model-a",
             "options": [
                 {"value": "model-a", "name": "model-a"},
                 {"value": "model-no-effort", "name": "model-no-effort"},
                 {"value": "model-unobserved", "name": "model-unobserved"},
             ]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": [{"value": "none", "name": "Thinking off"}, {"value": "high", "name": "High"}]},
        ]
        self.trace.write_text("", encoding="utf-8")
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  model_effort_options={
                      "model-a": {"currentValue": "high",
                                  "options": [{"value": "none", "name": "Thinking off"}, {"value": "high", "name": "High"}]},
                      "model-no-effort": {"currentValue": "", "options": []},
                  },
                  session={"models": {"currentModelId": "model-a",
                                      "availableModels": [
                                          {"modelId": "model-a", "name": "model-a"},
                                          {"modelId": "model-no-effort", "name": "model-no-effort"},
                                          {"modelId": "model-unobserved", "name": "model-unobserved"},
                                      ]},
                           "configOptions": three_model_options})
        (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

        async def exercise_empty_effort_roundtrip():
            worker = self.session()
            await worker.connect()
            try:
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "model-no-effort"})
                self.assertEqual(st, 200, put)
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                self.assertEqual(view["model_config"]["applied_model"], "model-no-effort")
                self.assertIsNone(view["model_config"]["applied_effort"])
                self.assertIsNone(view["model_config"]["confirmed_effort"])
                self.assertEqual(view["reported"], {"model": "model-no-effort", "effort": None})
                by_id = {m["id"]: m for m in view["model_catalog"]["models"]}
                self.assertEqual(by_id["model-a"]["efforts"], ["Off", "High"])
                self.assertEqual(by_id["model-no-effort"]["efforts"], [])

                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "model-a", "effort": "High"})
                self.assertEqual(st, 200, put)
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                by_id = {m["id"]: m for m in view["model_catalog"]["models"]}
                self.assertEqual(by_id["model-a"]["efforts"], ["Off", "High"])
                self.assertEqual(by_id["model-no-effort"]["efforts"], [])
                self.assertEqual(by_id["model-unobserved"]["efforts"], ["Off", "High"])
            finally:
                await worker.disconnect()
        asyncio.run(exercise_empty_effort_roundtrip())

        # 3d. A/High running -> queue B/Low -> replace before heartbeat with model-only C ([Low, High]):
        #     C must apply Low (matching the preview / preferred effort from pending B/Low), NOT High from A.
        abc_efforts = [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]
        abc_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "model-a",
             "options": [
                 {"value": "model-a", "name": "model-a"},
                 {"value": "model-b", "name": "model-b"},
                 {"value": "model-c", "name": "model-c"},
             ]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": abc_efforts},
        ]
        self.trace.write_text("", encoding="utf-8")
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  model_effort_options={
                      "model-a": {"currentValue": "high", "options": abc_efforts},
                      "model-b": {"currentValue": "high", "options": abc_efforts},
                      "model-c": {"currentValue": "high", "options": abc_efforts},
                  },
                  session={"models": {"currentModelId": "model-a",
                                      "availableModels": [
                                          {"modelId": "model-a", "name": "model-a"},
                                          {"modelId": "model-b", "name": "model-b"},
                                          {"modelId": "model-c", "name": "model-c"},
                                      ]},
                           "configOptions": abc_options})
        (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

        async def exercise_replaced_pending_preferred_effort():
            worker = self.session()
            await worker.connect()
            try:
                self.assertEqual(board_model()["reported"], {"model": "model-a", "effort": "High"})
                st, _ = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                               {"model": "model-b", "effort": "Low"})
                self.assertEqual(st, 200)
                st, put_c = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                   {"model": "model-c", "effort": None})
                self.assertEqual(st, 200, put_c)
                self.assertEqual((put_c["model_config"]["desired_model"], put_c["model_config"]["desired_effort"]),
                                 ("model-c", "Low"))
                self.assertFalse(self.app.model_control(self.pid)["request"]["effort_explicit"])
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                self.assertEqual(view["model_config"]["applied_model"], "model-c")
                self.assertEqual(view["model_config"]["applied_effort"], "Low")
                self.assertEqual(view["reported"], {"model": "model-c", "effort": "Low"})
            finally:
                await worker.disconnect()
        asyncio.run(exercise_replaced_pending_preferred_effort())

        # 3e. A/High -> queue model-only B ([Off, Low], no default) -> replace before heartbeat with
        #     model-only C ([Low, Medium, High]): C must apply Low matching preview (not High from A).
        fb_a_efforts = [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]
        fb_b_efforts = [{"value": "none", "name": "Thinking off"}, {"value": "low", "name": "Low"}]
        fb_c_efforts = [{"value": "low", "name": "Low"}, {"value": "medium", "name": "Medium"},
                        {"value": "high", "name": "High"}]
        fb_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "model-a",
             "options": [
                 {"value": "model-a", "name": "model-a"},
                 {"value": "model-b", "name": "model-b"},
                 {"value": "model-c", "name": "model-c"},
             ]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "high",
             "options": fb_a_efforts},
        ]
        self.trace.write_text("", encoding="utf-8")
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  model_effort_options={
                      "model-a": {"currentValue": "high", "options": fb_a_efforts},
                      "model-b": {"currentValue": "low", "options": fb_b_efforts},
                      "model-c": {"currentValue": "high", "options": fb_c_efforts},
                  },
                  session={"models": {"currentModelId": "model-a",
                                      "availableModels": [
                                          {"modelId": "model-a", "name": "model-a"},
                                          {"modelId": "model-b", "name": "model-b"},
                                          {"modelId": "model-c", "name": "model-c"},
                                      ]},
                           "configOptions": fb_options})
        (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

        async def exercise_pending_fallback_chain():
            worker = self.session()
            await worker.connect()
            try:
                # Visit B first so catalog knows B=[Off, Low] (no default), then return to A/High.
                self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config", {"model": "model-b"})
                await worker.beat(False)
                await worker.beat(False)
                self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                       {"model": "model-a", "effort": "High"})
                await worker.beat(False)
                await worker.beat(False)
                self.assertEqual(board_model()["reported"], {"model": "model-a", "effort": "High"})
                # Queue model-only B (effective Low), then replace before heartbeat with model-only C.
                st, put_b = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                   {"model": "model-b", "effort": None})
                self.assertEqual(st, 200, put_b)
                self.assertIsNone(put_b["model_config"]["desired_effort"])
                st, put_c = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                   {"model": "model-c", "effort": None})
                self.assertEqual(st, 200, put_c)
                self.assertEqual(put_c["model_config"]["desired_effort"], "Low")
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                self.assertEqual(view["model_config"]["applied_model"], "model-c")
                self.assertEqual(view["model_config"]["applied_effort"], "Low")
                self.assertEqual(view["reported"], {"model": "model-c", "effort": "Low"})
            finally:
                await worker.disconnect()
        asyncio.run(exercise_pending_fallback_chain())

        # 4. Two-model switch: A/Default -> B/High where B restores its own Off on model switch.
        #    Re-reading B's currentValue="none" triggers default->high recovery on the first attempt.
        b_full_efforts = [
            {"value": "none", "name": "Thinking off"},
            {"value": "default", "name": "Default"},
            {"value": "low", "name": "Low"},
            {"value": "high", "name": "High"},
        ]
        ab_options = [
            {"id": "model", "category": "model", "type": "select", "currentValue": "model-a",
             "options": [{"value": "model-a", "name": "model-a"}, {"value": "model-b", "name": "model-b"}]},
            {"id": "reasoning_effort", "category": "thought_level", "type": "select", "currentValue": "default",
             "options": b_full_efforts},
        ]
        self.trace.write_text("", encoding="utf-8")
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  reject_tier_from_none=True,
                  model_effort_options={"model-b": {"currentValue": "none", "options": b_full_efforts}},
                  session={"models": {"currentModelId": "model-a",
                                      "availableModels": [{"modelId": "model-a", "name": "model-a"},
                                                          {"modelId": "model-b", "name": "model-b"}]},
                           "configOptions": ab_options})
        (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

        async def exercise_restore_off_on_model_switch():
            worker = self.session()
            await worker.connect()
            try:
                st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                 {"model": "model-b", "effort": "High"})
                self.assertEqual(st, 200, put)
                await worker.beat(False)
                await worker.beat(False)
                view = board_model()
                self.assertEqual(view["model_config"]["status"], "applied")
                self.assertEqual(view["model_config"]["applied_model"], "model-b")
                self.assertEqual(view["model_config"]["applied_effort"], "High")
                self.assertEqual(view["reported"], {"model": "model-b", "effort": "High"})
            finally:
                await worker.disconnect()
        asyncio.run(exercise_restore_off_on_model_switch())

        # 5. Rejected Off -> High never leaves thinking enabled silently:
        #    (5a) non-disabled-thinking -32602 never sends "default";
        #    (5b) disabled-thinking -32602 + rejected retry rolls back to "none" (Off);
        #    (5c) timeout on High retry replaces child and restores Off (agreeing across heartbeat & restart);
        #    (5d) rejected rollback RPC surfaces partial Default and reconciles saved selection (agreeing across heartbeat & restart).
        off_options = [dict(tiered_options[0]), dict(tiered_options[1], currentValue="none")]
        for label, extra_script, expected_wire in [
            ("non-disabled-thinking error",
             {"reject_effort_values": {"high": "Unknown reasoning effort: high"}},
             ["high"]),
            ("disabled-thinking error with rejected retry rolls back to Off",
             {"reject_tier_from_none": True, "reject_effort_values": {"high": "Unknown reasoning effort: high"}},
             ["high", "default", "high", "none"]),
        ]:
            with self.subTest(rejected_off_to_high=label):
                self.trace.write_text("", encoding="utf-8")
                self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                          **extra_script,
                          session={"models": {"currentModelId": "qwen4-35b-a3b",
                                              "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                                   "configOptions": off_options})
                (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

                async def exercise_rejected():
                    worker = self.session()
                    await worker.connect()
                    try:
                        self.assertEqual(board_model()["reported"]["effort"], "Off")
                        st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                         {"model": "qwen4-35b-a3b", "effort": "High"})
                        self.assertEqual(st, 200, put)
                        await worker.beat(False)
                        await worker.beat(False)
                        view = board_model()
                        self.assertEqual(view["model_config"]["status"], "failed")
                        self.assertEqual(view["reported"]["effort"], "Off")
                        self.assertEqual(worker.observed_model(), ("qwen4-35b-a3b", "Off"))
                    finally:
                        await worker.disconnect()
                asyncio.run(exercise_rejected())
                entries = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                set_values = [e["params"]["value"] for e in entries if e.get("method") == "session/set_config_option"]
                self.assertEqual(set_values, expected_wire)

        # (5c) Timeout on High retry after intermediate Default: replacement child boots at Default,
        #      reconciliation restores Off, and child/board/saved agree after heartbeat and restart.
        with self.subTest(rejected_off_to_high="timeout_on_retry_restores_off_on_replacement"):
            self.trace.write_text("", encoding="utf-8")
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                      reject_tier_from_none=True,
                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                               "configOptions": off_options})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

            async def exercise_timeout_restore():
                worker = self.session()
                await worker.connect()
                orig_set = worker.adapter.set_config_option
                high_calls = 0

                async def timeout_second_high(config_id, value):
                    nonlocal high_calls
                    if config_id == "reasoning_effort" and value == "high":
                        high_calls += 1
                        if high_calls == 2:
                            # Replacement child will boot at Default; reconciliation must restore Off on it.
                            self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                                   "content": {"type": "text", "text": "ok"}}}],
                                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                                               "configOptions": tiered_options})
                            raise TimeoutError()
                    return await orig_set(config_id, value)

                try:
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                     {"model": "qwen4-35b-a3b", "effort": "High"})
                    self.assertEqual(st, 200, put)
                    with patch.object(worker.adapter, "set_config_option", side_effect=timeout_second_high):
                        await worker.beat(False)
                    await worker.beat(False)
                    await worker.beat(False)
                    view = board_model()
                    self.assertEqual(view["model_config"]["status"], "failed")
                    self.assertEqual(view["reported"]["effort"], "Off")
                    self.assertEqual(worker.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker.disconnect()

                worker2 = self.session()
                await worker2.connect()
                try:
                    await worker2.beat(False)
                    self.assertEqual(worker2.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    self.assertEqual(store.read_json(worker2.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker2.disconnect()
            asyncio.run(exercise_timeout_restore())

        # (5d) Rollback RPC rejected after intermediate Default: partial Default is surfaced and
        #      child/board/saved all agree on Default across another heartbeat and after restart.
        with self.subTest(rejected_off_to_high="rejected_rollback_reconciles_partial_default"):
            self.trace.write_text("", encoding="utf-8")
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                      reject_tier_from_none=True,
                      reject_effort_values={"high": "Unknown reasoning effort: high", "none": "Cannot disable"},
                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                               "configOptions": off_options})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

            async def exercise_rollback_rejected():
                worker = self.session()
                await worker.connect()
                try:
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                     {"model": "qwen4-35b-a3b", "effort": "High"})
                    self.assertEqual(st, 200, put)
                    await worker.beat(False)
                    await worker.beat(False)
                    await worker.beat(False)
                    view = board_model()
                    self.assertEqual(view["model_config"]["status"], "failed")
                    self.assertIn("failed to restore Off", view["model_config"]["error"])
                    self.assertIn("Default", view["model_config"]["error"])
                    self.assertEqual(view["reported"]["effort"], "Default")
                    self.assertEqual(worker.observed_model(), ("qwen4-35b-a3b", "Default"))
                    self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Default")
                finally:
                    await worker.disconnect()

                # Restart child (boots at Default matching saved Default): all three agree.
                self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                          session={"models": {"currentModelId": "qwen4-35b-a3b",
                                              "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                                   "configOptions": tiered_options})
                worker2 = self.session()
                await worker2.connect()
                try:
                    await worker2.beat(False)
                    self.assertEqual(worker2.observed_model(), ("qwen4-35b-a3b", "Default"))
                    self.assertEqual(board_model()["reported"]["effort"], "Default")
                    self.assertEqual(store.read_json(worker2.state_path)["selection"]["effort"], "Default")
                finally:
                    await worker2.disconnect()
            asyncio.run(exercise_rollback_rejected())

        # (5e) Child exits during second High after accepting intermediate Default:
        #      replacement boots at Off; recovery must verify live replacement (never persist cached Default
        #      or send Default to the replacement) and stay at Off across restart.
        with self.subTest(rejected_off_to_high="child_exit_on_second_high_never_saves_default"):
            self.trace.write_text("", encoding="utf-8")
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                      reject_tier_from_none=True,
                      exit_effort_values=["high"],
                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                               "configOptions": off_options})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

            async def exercise_exit_on_second_high():
                worker = self.session()
                await worker.connect()
                try:
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                     {"model": "qwen4-35b-a3b", "effort": "High"})
                    self.assertEqual(st, 200, put)
                    await worker.beat(False)
                    await worker.beat(False)
                    await worker.beat(False)
                    view = board_model()
                    self.assertEqual(view["model_config"]["status"], "failed")
                    self.assertEqual(view["reported"]["effort"], "Off")
                    self.assertEqual(worker.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker.disconnect()

                # Restart: replacement boots at Off and must never be sent Default.
                self.trace.write_text("", encoding="utf-8")
                worker2 = self.session()
                await worker2.connect()
                try:
                    await worker2.beat(False)
                    self.assertEqual(worker2.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    self.assertEqual(store.read_json(worker2.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker2.disconnect()
                entries = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                set_values = [e["params"]["value"] for e in entries if e.get("method") == "session/set_config_option"]
                self.assertEqual(set_values, [])
            asyncio.run(exercise_exit_on_second_high())

        # (5f) Delayed Off rollback (rollback RPC times out after rejected second High):
        #      must treat rollback timeout as uncertain, replace & verify Off (never save stale Default),
        #      and stay at Off across restart.
        with self.subTest(rejected_off_to_high="delayed_off_rollback_timeout_verifies_replacement"):
            self.trace.write_text("", encoding="utf-8")
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                      reject_tier_from_none=True,
                      reject_effort_values={"high": "Unknown reasoning effort: high"},
                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                               "configOptions": off_options})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

            async def exercise_delayed_rollback():
                worker = self.session()
                await worker.connect()
                orig_set = worker.adapter.set_config_option
                none_calls = 0

                async def timeout_first_none(config_id, value):
                    nonlocal none_calls
                    if config_id == "reasoning_effort" and value == "none":
                        none_calls += 1
                        if none_calls == 1:
                            # Replacement boots at Default to verify active Off restoration too.
                            self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                                   "content": {"type": "text", "text": "ok"}}}],
                                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                                               "configOptions": tiered_options})
                            raise TimeoutError()
                    return await orig_set(config_id, value)

                try:
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                     {"model": "qwen4-35b-a3b", "effort": "High"})
                    self.assertEqual(st, 200, put)
                    with patch.object(worker.adapter, "set_config_option", side_effect=timeout_first_none):
                        await worker.beat(False)
                    await worker.beat(False)
                    await worker.beat(False)
                    view = board_model()
                    self.assertEqual(view["model_config"]["status"], "failed")
                    self.assertEqual(view["reported"]["effort"], "Off")
                    self.assertEqual(worker.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker.disconnect()

                worker2 = self.session()
                await worker2.connect()
                try:
                    await worker2.beat(False)
                    self.assertEqual(worker2.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    self.assertEqual(store.read_json(worker2.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker2.disconnect()
            asyncio.run(exercise_delayed_rollback())

        # (5g) Intermediate Default itself times out while replacement boots at Default:
        #      must treat intermediate timeout as uncertain, restore & verify Off on live replacement,
        #      and keep Off across restart.
        with self.subTest(rejected_off_to_high="intermediate_default_timeout_restores_off_on_replacement"):
            self.trace.write_text("", encoding="utf-8")
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                      reject_tier_from_none=True,
                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                               "configOptions": off_options})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

            async def exercise_default_timeout():
                worker = self.session()
                await worker.connect()
                orig_set = worker.adapter.set_config_option
                default_calls = 0

                async def timeout_default(config_id, value):
                    nonlocal default_calls
                    if config_id == "reasoning_effort" and value == "default":
                        default_calls += 1
                        if default_calls == 1:
                            # Replacement boots at Default; recovery must restore Off on it.
                            self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                                   "content": {"type": "text", "text": "ok"}}}],
                                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                                               "configOptions": tiered_options})
                            raise TimeoutError()
                    return await orig_set(config_id, value)

                try:
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                     {"model": "qwen4-35b-a3b", "effort": "High"})
                    self.assertEqual(st, 200, put)
                    with patch.object(worker.adapter, "set_config_option", side_effect=timeout_default):
                        await worker.beat(False)
                    await worker.beat(False)
                    await worker.beat(False)
                    view = board_model()
                    self.assertEqual(view["model_config"]["status"], "failed")
                    self.assertEqual(view["reported"]["effort"], "Off")
                    self.assertEqual(worker.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker.disconnect()

                worker2 = self.session()
                await worker2.connect()
                try:
                    await worker2.beat(False)
                    self.assertEqual(worker2.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    self.assertEqual(store.read_json(worker2.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker2.disconnect()
            asyncio.run(exercise_default_timeout())

        # (5h) Persistently timing-out Off restoration must be bounded so it never blocks ordinary messages:
        #      each replacement boots at Default and can answer prompts, while every Off control RPC times out.
        #      The switch must settle as failed reporting verified Default and release the message queue.
        with self.subTest(rejected_off_to_high="bounded_off_restoration_releases_message_queue"):
            self.trace.write_text("", encoding="utf-8")
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong-147"}}}],
                      reject_tier_from_none=True,
                      reject_effort_values={"high": "Unknown reasoning effort: high"},
                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                               "configOptions": off_options})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

            async def exercise_bounded_recovery_and_queue():
                worker = self.session()
                orig_open = worker.open_adapter
                orig_set = worker.adapter.set_config_option
                inits = 0
                off_calls = 0

                async def counted_open():
                    nonlocal inits
                    inits += 1
                    if inits >= 2:
                        # Replacement children initialize at Default and can answer prompts cleanly.
                        self.fake([{"update": {"sessionUpdate": "agent_message_chunk",
                                               "content": {"type": "text", "text": "pong-147"}}}],
                                  session={"models": {"currentModelId": "qwen4-35b-a3b",
                                                      "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                                           "configOptions": tiered_options})
                    return await orig_open()

                async def always_timeout_off(config_id, value):
                    nonlocal off_calls
                    if config_id == "reasoning_effort" and value == "none":
                        off_calls += 1
                        raise TimeoutError()
                    return await orig_set(config_id, value)

                with (patch.object(worker, "open_adapter", side_effect=counted_open),
                      patch.object(worker.adapter, "set_config_option", side_effect=always_timeout_off)):
                    task = asyncio.create_task(worker.run())
                    try:
                        # Wait for initial connect + Off report.
                        for _ in range(100):
                            if board_model()["reported"].get("effort") == "Off":
                                break
                            await asyncio.sleep(0.05)
                        self.assertEqual(board_model()["reported"].get("effort"), "Off")

                        # Queue failing Off -> High switch and an ordinary message right behind it.
                        st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                         {"model": "qwen4-35b-a3b", "effort": "High"})
                        self.assertEqual(st, 200, put)
                        sent = self.send("ping after bounded off recovery")

                        # Wait for BOTH the switch to settle as failed AND the queued message to be answered.
                        reply_body = None
                        for _ in range(160):
                            view = board_model()
                            replies = self.answers(sent)
                            if view["model_config"]["status"] == "failed" and replies:
                                reply_body = replies[0]
                                break
                            await asyncio.sleep(0.05)
                        self.assertEqual(reply_body, "pong-147")
                        view = board_model()
                        self.assertEqual(view["model_config"]["status"], "failed")
                        self.assertIn("failed to restore Off", view["model_config"]["error"])
                        self.assertIn("Default", view["model_config"]["error"])
                        self.assertEqual(view["reported"]["effort"], "Default")
                        self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Default")
                        # Bounded: initial child + 1 failed Off replacement + 1 clean replacement (= 3 inits, 2 Off attempts).
                        self.assertLessEqual(inits, 3)
                        self.assertLessEqual(off_calls, 2)
                    finally:
                        worker.stop.set()
                        worker.cancel_wakeup.set()
                        await asyncio.wait_for(task, timeout=10)
            asyncio.run(exercise_bounded_recovery_and_queue())

        # (5i) Replacement child with delayed capability reporting (initializes with model ID only,
        #      delivers config_option_update reporting Off before answering the first queued prompt):
        #      must preserve saved Off (never persist null), report Off to the board once received,
        #      settle the failed request promptly, answer the prompt, and stay Off across restart.
        with self.subTest(rejected_off_to_high="delayed_capability_replacement_preserves_saved_off"):
            self.trace.write_text("", encoding="utf-8")
            self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong-delayed"}}}],
                      reject_tier_from_none=True,
                      exit_effort_values=["high"],
                      session={"models": {"currentModelId": "qwen4-35b-a3b",
                                          "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                               "configOptions": off_options})
            (self.state / "sessions" / self.h / "acp-session.json").unlink(missing_ok=True)

            async def exercise_delayed_capabilities():
                worker = self.session()
                orig_open = worker.open_adapter
                inits = 0

                async def open_delayed_replacement():
                    nonlocal inits
                    inits += 1
                    if inits >= 2:
                        # Replacement initializes with models only (no configOptions yet); delivers
                        # config_option_update reporting Off right before answering the prompt.
                        self.fake([
                            {"update": {"sessionUpdate": "config_option_update", "configOptions": off_options}},
                            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong-delayed"}}},
                        ],
                                  session={"models": {"currentModelId": "qwen4-35b-a3b",
                                                      "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]}})
                    return await orig_open()

                with patch.object(worker, "open_adapter", side_effect=open_delayed_replacement):
                    task = asyncio.create_task(worker.run())
                    try:
                        for _ in range(100):
                            saved = store.read_json(worker.state_path) or {}
                            if (board_model()["reported"].get("effort") == "Off"
                                    and (saved.get("selection") or {}).get("effort") == "Off"):
                                break
                            await asyncio.sleep(0.05)
                        self.assertEqual(board_model()["reported"].get("effort"), "Off")
                        self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Off")

                        st, put = self.owner_client.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                                         {"model": "qwen4-35b-a3b", "effort": "High"})
                        self.assertEqual(st, 200, put)
                        sent = self.send("ping after delayed replacement")

                        reply_body = None
                        for _ in range(160):
                            view = board_model()
                            replies = self.answers(sent)
                            if (view["model_config"]["status"] == "failed" and replies
                                    and view["reported"].get("effort") == "Off"):
                                reply_body = replies[0]
                                break
                            await asyncio.sleep(0.05)
                        self.assertEqual(reply_body, "pong-delayed")
                        self.assertEqual(board_model()["reported"].get("effort"), "Off")
                        self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "Off")
                    finally:
                        worker.stop.set()
                        worker.cancel_wakeup.set()
                        await asyncio.wait_for(task, timeout=10)

                # Next restart boots at Default -> saved Off must still be restored (not lost to null).
                self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                          session={"models": {"currentModelId": "qwen4-35b-a3b",
                                              "availableModels": [{"modelId": "qwen4-35b-a3b", "name": "qwen4-35b-a3b"}]},
                                   "configOptions": tiered_options})
                worker2 = self.session()
                await worker2.connect()
                try:
                    await worker2.beat(False)
                    self.assertEqual(worker2.observed_model(), ("qwen4-35b-a3b", "Off"))
                    self.assertEqual(board_model()["reported"]["effort"], "Off")
                    self.assertEqual(store.read_json(worker2.state_path)["selection"]["effort"], "Off")
                finally:
                    await worker2.disconnect()
            asyncio.run(exercise_delayed_capabilities())

class LoopbackHandleTests(unittest.TestCase):
    def test_loopback_tests_get_distinct_handles(self):
        # Each Loopback test joins as "test-" + the second word of its name, on one server per class, so two tests sharing
        # that word collide with "409 identity_in_use", in a full run only (Task #264 renamed test_claim_model_refresh_...).
        words = [name.split("_")[1] for name in dir(Loopback) if name.startswith("test_")]
        self.assertEqual(sorted({w for w in words if words.count(w) > 1}), [])


if __name__ == "__main__":
    unittest.main()
