"""Unit and integration tests for Task #163 Phase 1 local-model guardrails."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from legatuslib import config, events, guardrails, identity
from legatuslib.acp import AcpSession
from legatuslib.connector import store
from legatuslib.local_pool import LocalPoolCache
from legatuslib.session import Session


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)
        return self.t


class SideChannelTests(unittest.TestCase):
    def test_normal_turns_have_no_deadline_even_at_high_pressure(self):
        clock = FakeClock()
        guard = guardrails.SideChannelGuardrail(clock)
        for state in (None, {"blocks": 0}, {"blocks": 1}, {"blocks": 0, "reserved": True}):
            clock.advance(86400)
            self.assertIsNone(guard.check(state, waiting=35, context_pct=99))
        self.assertIsNone(guard.since)

    def test_grace_runs_from_first_observed_signal(self):
        for signal in ({"blocks": 2}, {"blocks": 0, "side_channel_post_at": 123}):
            for waiting, pct, grace in ((3, 40, 60), (0, 84, 60), (0, None, 180)):
                clock = FakeClock()
                guard = guardrails.SideChannelGuardrail(clock)
                clock.advance(8000)
                self.assertIsNone(guard.check(signal, waiting=waiting, context_pct=pct))
                clock.advance(grace - 1)
                self.assertIsNone(guard.check(signal, waiting=waiting, context_pct=pct))
                clock.advance(1)
                self.assertEqual(guard.check(signal, waiting=waiting, context_pct=pct),
                                 "watchdog_sidechannel_loop")


class GuardrailCalibrationTests(unittest.TestCase):
    def test_effective_context_size_and_calibrated_pct(self):
        # Inflated Qwen4 1M window clamped to real 65536 llama-server slot -> 91% (not 6%).
        self.assertEqual(guardrails.effective_context_size(1_000_000, 65536), 65536)
        self.assertEqual(guardrails.calibrated_context_pct(59573, 1_000_000, 65536), 91)
        # Tighter ACP window is preserved via min().
        self.assertEqual(guardrails.effective_context_size(32768, 65536), 32768)
        self.assertEqual(guardrails.calibrated_context_pct(16384, 32768, 65536), 50)
        # Missing ACP size falls back to local_context_tokens.
        self.assertEqual(guardrails.effective_context_size(None, 65536), 65536)
        self.assertEqual(guardrails.calibrated_context_pct(59573, None, 65536), 91)
        # Cloud session without local_pool keeps ACP size unchanged.
        self.assertEqual(guardrails.calibrated_context_pct(50000, 100000, None), 50)
        # Negative integer used clamps to 0 (matches existing test_legatus_host usage contract).
        self.assertEqual(guardrails.calibrated_context_pct(-1, 10, None), 0)
        self.assertEqual(guardrails.calibrated_context_pct(-1, 65536, 65536), 0)
        # Invalid non-int / missing-size inputs return None safely.
        self.assertIsNone(guardrails.calibrated_context_pct(True, 65536, 65536))
        self.assertIsNone(guardrails.calibrated_context_pct(100, None, None))
        self.assertIsNone(guardrails.effective_context_size(True, False))

    def test_acp_note_prompt_usage_emits_without_size(self):
        seen = []
        with tempfile.TemporaryDirectory() as td:
            acp = AcpSession(td, seen.append)
            acp.models = {"currentModelId": "qwen4", "availableModels": [{"modelId": "qwen4"}]}
            acp._note_prompt_usage({"_meta": {"usage": {"totalTokens": 59573}}})
        self.assertEqual(seen, [{"kind": "usage", "usage": {"used": 59573}}])


class GuardrailConfigTests(unittest.TestCase):
    def _base_cfg(self, work):
        return {
            "server": "https://lyra.example",
            "workspaces": [str(work)],
            "providers": {
                "cloud": {"kind": "acp", "command": ["agy", "acp"]},
                "local": {
                    "kind": "acp",
                    "command": ["qwen", "--acp"],
                    "profile_arg": None,
                    "local_pool": {"label": "Local Qwen", "context_tokens": 65536, "probe_gpu": False},
                },
            },
            "sessions": [
                {"handle": "cloud-a", "provider": "cloud", "workspace": str(work)},
                {"handle": "local-a", "provider": "local", "workspace": str(work)},
            ],
        }

    def test_per_session_auto_compact_min_turns_guardrails_and_max_turn_seconds(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "w"
            work.mkdir()
            sessions = config.validate(self._base_cfg(work))
            self.assertEqual(sessions["cloud-a"]["auto_compact_min_turns"], 10)
            self.assertFalse(sessions["cloud-a"]["guardrails"])
            self.assertIsNone(sessions["cloud-a"]["max_turn_seconds"])
            self.assertEqual(sessions["local-a"]["auto_compact_min_turns"], 1)
            self.assertTrue(sessions["local-a"]["guardrails"])
            self.assertIsNone(sessions["local-a"]["max_turn_seconds"])

            # Precedence: session -> provider -> host -> default.
            cfg = self._base_cfg(work)
            cfg["auto_compact_min_turns"] = 6
            cfg["max_turn_seconds"] = 2700
            cfg["providers"]["local"]["auto_compact_min_turns"] = 2
            cfg["providers"]["local"]["max_turn_seconds"] = 1800
            cfg["sessions"][1]["auto_compact_min_turns"] = 0
            cfg["sessions"][1]["max_turn_seconds"] = None
            cfg["sessions"][1]["guardrails"] = False
            cfg["sessions"][0]["guardrails"] = True
            sessions = config.validate(cfg)
            self.assertEqual(sessions["cloud-a"]["auto_compact_min_turns"], 6)
            self.assertEqual(sessions["cloud-a"]["max_turn_seconds"], 2700)
            self.assertTrue(sessions["cloud-a"]["guardrails"])
            self.assertEqual(sessions["local-a"]["auto_compact_min_turns"], 0)
            self.assertIsNone(sessions["local-a"]["max_turn_seconds"])
            self.assertFalse(sessions["local-a"]["guardrails"])

            # Invalid config values fail fast.
            for field, bad in (
                ("auto_compact_min_turns", -1),
                ("auto_compact_min_turns", True),
                ("max_turn_seconds", 30),
                ("max_turn_seconds", True),
                ("guardrails", "yes"),
            ):
                bad_cfg = self._base_cfg(work)
                bad_cfg[field] = bad
                with self.assertRaises(ValueError):
                    config.validate(bad_cfg)


class TurnGuardrailDetectorTests(unittest.TestCase):
    def test_b1_context_ceiling_repeat_and_pinned_stall(self):
        clock = FakeClock()
        g = guardrails.TurnGuardrail(clock=clock)
        # 2 high-context readings + distinct ok tool resets streak -> no trigger.
        self.assertIsNone(g.on_usage(88))
        self.assertIsNone(g.on_usage(91))
        g.on_event({"kind": "tool.started", "id": "t1", "tool_kind": "edit", "target": "a.py"})
        g.on_event({"kind": "tool.finished", "id": "t1", "ok": True})
        self.assertIsNone(g.on_usage(91))
        self.assertIsNone(g.on_usage(91))
        # 3rd consecutive high-context reading without new distinct ok tool triggers watchdog_loop.
        self.assertEqual(g.on_usage(92), "watchdog_loop")
        self.assertEqual(g.check(), "watchdog_loop")

        # B1b: pinned >= 90% for 180s without distinct tool completion triggers watchdog_loop.
        clock2 = FakeClock()
        g2 = guardrails.TurnGuardrail(clock=clock2)
        self.assertIsNone(g2.on_usage(91))
        clock2.advance(179)
        self.assertIsNone(g2.check())
        clock2.advance(2)
        self.assertEqual(g2.check(), "watchdog_loop")

    def test_b2_repeated_identical_tool_loop_vs_healthy_edit_test_cycle(self):
        clock = FakeClock()
        g = guardrails.TurnGuardrail(clock=clock)
        # Legitimate edit -> test(fail) -> edit -> test(fail) across 10 steps never triggers.
        for i in range(5):
            g.on_event({"kind": "tool.started", "id": f"e{i}", "tool_kind": "edit", "target": f"f{i}.py"})
            g.on_event({"kind": "tool.finished", "id": f"e{i}", "ok": True})
            g.on_event({"kind": "tool.started", "id": f"r{i}", "tool_kind": "execute", "program": "pytest"})
            self.assertIsNone(g.on_event({"kind": "tool.finished", "id": f"r{i}", "ok": False}))

        # 5 consecutive identical denied/failing tool calls trigger watchdog_loop.
        for i in range(4):
            g.on_event({"kind": "tool.started", "id": f"d{i}", "tool_kind": "edit", "target": "secret/path.py"})
            self.assertIsNone(g.on_event({"kind": "approval.decided", "id": f"d{i}", "granted": False, "tool_kind": "edit"}))
        g.on_event({"kind": "tool.started", "id": "d4", "tool_kind": "edit", "target": "secret/path.py"})
        self.assertEqual(
            g.on_event({"kind": "approval.decided", "id": "d4", "granted": False, "tool_kind": "edit"}),
            "watchdog_loop",
        )
        # Only SHA-256 hex digest is retained, never raw targets/args.
        self.assertEqual(len(g._last_tool_sig), 16)
        self.assertNotIn("secret", g._last_tool_sig)

    def test_b2_approval_decided_denied_false_vs_true(self):
        clock = FakeClock(1000.0)
        g = guardrails.TurnGuardrail(clock=clock)
        # denied=False (with tool key instead of granted/tool_kind) must never record a denial or pop _active_tools.
        for i in range(6):
            g.on_event({"kind": "tool.started", "id": f"ok{i}", "tool_kind": "read", "target": "same.py"})
            self.assertIsNone(g.on_event({"kind": "approval.decided", "id": f"ok{i}", "tool": "read", "denied": False}))
        self.assertEqual(len(g._active_tools), 6)

        # denied=True with tool="edit" must count toward the 5-call denial loop.
        for i in range(4):
            g.on_event({"kind": "tool.started", "id": f"bad{i}", "tool_kind": "edit", "target": "locked.py"})
            self.assertIsNone(g.on_event({"kind": "approval.decided", "id": f"bad{i}", "tool": "edit", "denied": True}))
        g.on_event({"kind": "tool.started", "id": "bad4", "tool_kind": "edit", "target": "locked.py"})
        self.assertEqual(
            g.on_event({"kind": "approval.decided", "id": "bad4", "tool": "edit", "denied": True}),
            "watchdog_loop",
        )

    def test_b3_double_stall_requires_two_fresh_idle_confirmations_and_skips_vllm_and_busy(self):
        clock = FakeClock(1000.0)
        g = guardrails.TurnGuardrail(clock=clock)
        # Below 300s silence: no probe wanted, no trigger.
        self.assertFalse(g.wants_local_probe(acp_silent_sec=250.0))
        self.assertIsNone(g.check(acp_silent_sec=250.0, local_pool_info={"runtime_status": "ready", "slots_busy": 0},
                                  local_sampled_at=clock()))

        # At 300s silence: stale pre-silence sample is ignored.
        self.assertTrue(g.wants_local_probe(acp_silent_sec=300.0))
        self.assertIsNone(g.check(acp_silent_sec=300.0, local_pool_info={"runtime_status": "ready", "slots_busy": 0},
                                  local_sampled_at=950.0))

        # Non-llama.cpp engine (vLLM/Ollama: runtime_status=ready, slots_busy=None) NEVER triggers.
        clock.advance(1.0)
        self.assertIsNone(g.check(acp_silent_sec=301.0, local_pool_info={"runtime_status": "ready"},
                                  local_sampled_at=clock()))
        clock.advance(35.0)
        self.assertTrue(g.wants_local_probe(acp_silent_sec=336.0))
        clock.advance(0.5)
        self.assertIsNone(g.check(acp_silent_sec=336.5, local_pool_info={"runtime_status": "ready"},
                                  local_sampled_at=clock()))

        # Active llama.cpp slot (slots_busy=1) resets idle streak.
        clock.advance(35.0)
        self.assertTrue(g.wants_local_probe(acp_silent_sec=371.5))
        clock.advance(0.5)
        self.assertIsNone(g.check(acp_silent_sec=372.0, local_pool_info={"runtime_status": "ready", "slots_busy": 0},
                                  local_sampled_at=clock()))
        clock.advance(35.0)
        self.assertTrue(g.wants_local_probe(acp_silent_sec=407.0))
        clock.advance(0.5)
        self.assertIsNone(g.check(acp_silent_sec=407.5, local_pool_info={"runtime_status": "ready", "slots_busy": 1},
                                  local_sampled_at=clock()))

        # Two consecutive fresh idle confirmations >= 30s apart trigger watchdog_stall.
        clock.advance(35.0)
        self.assertTrue(g.wants_local_probe(acp_silent_sec=442.5))
        clock.advance(0.5)
        self.assertIsNone(g.check(acp_silent_sec=443.0, local_pool_info={"runtime_status": "ready", "slots_busy": 0},
                                  local_sampled_at=clock()))
        clock.advance(30.5)
        self.assertTrue(g.wants_local_probe(acp_silent_sec=473.5))
        clock.advance(0.5)
        self.assertEqual(
            g.check(acp_silent_sec=474.0, local_pool_info={"runtime_status": "ready", "slots_busy": 0},
                    local_sampled_at=clock()),
            "watchdog_stall",
        )

    def test_optional_max_turn_seconds_backstop(self):
        clock = FakeClock(100.0)
        g = guardrails.TurnGuardrail(clock=clock, max_turn_seconds=2700)
        clock.advance(2699)
        self.assertIsNone(g.check())
        clock.advance(1)
        self.assertEqual(g.check(), "watchdog_timeout")


class FakeBoardClient:
    def __init__(self):
        self.replies = []
        self.acks = []
        self.progress_calls = []

    def reply(self, mid, body, client_msg_id=None):
        self.replies.append((mid, body))
        return {"ok": True}

    def ack(self, lease_id, outcome, reason=None):
        self.acks.append((lease_id, outcome))
        return {"ok": True}

    def progress(self, message_id, phase, summary=None, bullets=None):
        self.progress_calls.append((message_id, phase, summary))
        return {"ok": True}

    def checkin(self, payload, timeout=None):
        return {"ok": True, "checkin_interval_sec": 10}


class FakeLoopingAdapter:
    def __init__(self, on_event, *, hang_cancel=False):
        self.on_event = on_event
        self.hang_cancel = hang_cancel
        self.connection = SimpleNamespace(closed=False)
        self.session_id = "sess-1"
        self.models = {}
        self.config_options = []
        self.compact_advertised = True
        self.policy = "read_only"
        self.last_update = None
        self._active = False
        self.stalled = False
        self.cancelled = False
        self.closed = False
        self._done = None

    async def prompt(self, _text):
        self._active = True
        self._done = asyncio.Event()
        self.on_event({"kind": "turn.started"})
        # Emit 5 consecutive identical failing tool calls to trigger B2.
        for i in range(5):
            self.on_event({"kind": "tool.started", "id": f"t{i}", "tool_kind": "execute", "program": "pytest"})
            self.on_event({"kind": "tool.finished", "id": f"t{i}", "ok": False})
        await self._done.wait()
        self._active = False
        self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
        return {"stopReason": "cancelled"}

    async def cancel(self):
        self.cancelled = True
        if self.hang_cancel:
            await asyncio.sleep(60)
        if self._done is not None:
            self._done.set()

    async def close(self):
        self.closed = True
        self.connection = None
        if self._done is not None:
            self._done.set()


class SessionGuardrailIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def _make_session(self, td, *, local_pool=None, local_pool_cache=None, auto_compact_pct=75,
                      auto_compact_min_turns=1, guardrails_on=True):
        work = Path(td) / "work"
        work.mkdir(exist_ok=True)
        state = Path(td) / "state"
        state.mkdir(exist_ok=True)
        environment = patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(state.resolve())})
        environment.start()
        self.addCleanup(environment.stop)
        hdir = store.hdir("qwen-local")
        hdir.mkdir(parents=True, exist_ok=True)
        identity.private_json(store.creds_path("qwen-local"), {
            "server": "https://lyra.example", "token": "tok", "principal_id": 42,
        })
        cfg = {
            "kind": "acp", "handle": "qwen-local", "drain_seconds": 60,
            "provider": "qwen", "lyra_provider": "qwen",
            "compact": True, "auto_compact_pct": auto_compact_pct,
            "auto_compact_revision": 1, "auto_compact_min_turns": auto_compact_min_turns,
            "compact_timeout_seconds": 300, "max_turn_seconds": None,
            "guardrails": guardrails_on,
            "argv": ["qwen", "--acp"], "env": {}, "show_program_names": True,
            "account_report": False, "quota_cmd": None, "quota_interval_seconds": 180,
            "local_pool": local_pool,
            "workspace": work, "enforces_read_permission": False,
            "permission_policy": "workspace_write", "teammate_policy": "read_only",
            "guest_policy": "deny_all", "full_access_senders": ["owner"],
            "profile_dir": None, "profile_arg": None, "profile_env": None,
            "server": "https://lyra.example", "ca_bundle": None,
        }
        sess = Session(cfg, asyncio.Event(), local_pool_cache=local_pool_cache)
        sess.client = FakeBoardClient()
        return sess

    async def test_session_calibrates_usage_and_triggers_auto_compact_on_turn_1(self):
        with tempfile.TemporaryDirectory() as td:
            spec = {"key": "local:qwen", "label": "Local Qwen", "probe_url": "http://127.0.0.1:8080",
                    "probe_gpu": False, "gpu_index": 0, "ttl_seconds": 60}
            cache = LocalPoolCache(prober=lambda *_a: {"runtime_status": "ready", "context_tokens": 65536})
            cache.get(spec, refresh=True)
            cache.wait(timeout=2)
            sess = self._make_session(td, local_pool=spec, local_pool_cache=cache,
                                      auto_compact_pct=75, auto_compact_min_turns=1)
            sess.adapter.compact_advertised = True
            sess.compaction.supported = True
            sess.compaction.turns = 1
            # Inflated 1M ACP usage -> calibrated to 91% via live probed 65536 context_tokens.
            sess.on_event({"kind": "usage", "usage": {"used": 59573, "size": 1_000_000}})
            self.assertEqual(sess.context_pct, 91)
            self.assertTrue(sess.compaction.due())
            cache.close()

    async def test_cancel_reply_routing_and_crash_recovery_preserve_watchdog_reasons(self):
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td)
            for idx, reason in enumerate(("watchdog_loop", "watchdog_stall", "watchdog_triage", "watchdog_timeout",
                                          "watchdog_sidechannel_loop"), 1):
                mid = 100 + idx
                store.ledger_set(sess.handle, mid, state="handed", lease_id=f"L{mid}", cancel_reason=reason)
            sess.recover()
            delivered = {int(mid): body for mid, body in sess.client.replies}
            self.assertEqual(delivered[101], events.CANCEL_REPLIES["watchdog_loop"])
            self.assertEqual(delivered[102], events.CANCEL_REPLIES["watchdog_stall"])
            self.assertEqual(delivered[103], events.CANCEL_REPLIES["watchdog_triage"])
            self.assertEqual(delivered[104], events.CANCEL_REPLIES["watchdog_timeout"])
            self.assertEqual(delivered[105], events.CANCEL_REPLIES["watchdog_sidechannel_loop"])

    async def test_provider_turn_watchdog_loop_cancels_and_delivers_static_reply(self):
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td, guardrails_on=True)
            adapter = FakeLoopingAdapter(sess.on_event)
            sess.adapter = adapter
            sess.active_mid = 501
            store.ledger_set(sess.handle, 501, state="handed", lease_id="L501", cancel_reason=None)
            msg = {"id": 501, "body": "loop test",
                   "sender": {"handle": "owner", "display_name": "Owner", "kind": "owner"},
                   "conversation_id": 1, "conversation_kind": "owner_agent"}
            await sess._provider_turn(msg, "workspace_write")
            self.assertTrue(adapter.cancelled)
            self.assertEqual(sess.client.replies, [(501, events.CANCEL_REPLIES["watchdog_loop"])])

    async def test_managed_turn_cancels_after_handoff_without_local_model_guardrails(self):
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td, guardrails_on=False)
            adapter = FakeLoopingAdapter(sess.on_event)
            sess.adapter = adapter
            sess.principal = {"id": 11}
            sess.active_mid = 501
            msg = {"id": 501, "body": "handoff", "sender": {"display_name": "Owner", "handle": "owner", "kind": "owner"},
                   "conversation_id": 7, "conversation_kind": "owner_agent", "project_id": 2}
            store.ledger_set(sess.handle, 501, state="handed", lease_id="L501")
            root = identity.cli_root(sess.handle)
            try:
                async with identity.cli_turn(sess.handle, msg, [msg]) as sess._cli_turn_id:
                    access = identity.turnstate.cli_access(root, sess.handle)
                    access.account("post")
                    access.finish(sent=True)
                    sess.client.request = lambda *args, **kwargs: {"candidates": [{"id": 11, "waiting": 3}]}
                    ticks = iter((0.0, 61.0))
                    guard = guardrails.SideChannelGuardrail(lambda: next(ticks))
                    with patch("legatuslib.session.SideChannelGuardrail", return_value=guard):
                        await asyncio.wait_for(sess._provider_turn(msg, "workspace_write"), timeout=10)
                    self.assertTrue(adapter.cancelled)
                    self.assertEqual(sess.client.replies, [(501, events.CANCEL_REPLIES["watchdog_sidechannel_loop"])])
            finally:
                self.assertIsNone(identity.turnstate.snapshot(root))

    async def test_end_cancel_and_stale_start_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td)
            root = identity.cli_root(sess.handle)
            msg = {"id": 502, "conversation_id": 7}
            root.mkdir(parents=True, mode=0o700, exist_ok=True)
            store.atomic_write_bytes(root / store.LEGATUS_MARKER,
                                     ('{"handle":"' + sess.handle + '"}').encode(), private_acl=True)
            id1 = identity.turnstate.start(root, sess.handle, msg, [msg])
            # Startup cleanup uses the same private, validated CLI root as prepare_cli.
            with patch("legatuslib.identity.config.check_private") as checked:
                identity.clear_stale_cli_turn(sess.handle)
                self.assertEqual(checked.call_count, 2)
            self.assertIsNone(identity.turnstate.snapshot(root))
            with self.assertRaises(asyncio.CancelledError):
                async with identity.cli_turn(sess.handle, msg, [msg]) as id2:
                    self.assertNotEqual(id1, id2)
                    raise asyncio.CancelledError()
            self.assertIsNone(identity.turnstate.snapshot(root))

    async def test_interrupt_recycles_wedged_subprocess_on_cancel_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td, guardrails_on=True)
            adapter = FakeLoopingAdapter(sess.on_event, hang_cancel=True)
            sess.adapter = adapter
            sess.turn_active = True
            sess.active_mid = 601
            store.ledger_set(sess.handle, 601, state="handed", lease_id="L601", cancel_reason=None)
            with patch("legatuslib.session.CANCEL_TIMEOUT", 0.05):
                ok = await sess.interrupt("watchdog_stall")
            self.assertTrue(ok)
            self.assertTrue(adapter.cancelled)
            self.assertTrue(adapter.closed)
            rec = store.ledger_get(sess.handle, 601)
            self.assertEqual(rec["reply"], events.CANCEL_REPLIES["watchdog_stall"])


if __name__ == "__main__":
    unittest.main()
