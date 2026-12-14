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

    def test_b2_guardrail_key_distinguishes_calls_and_preserves_across_intent_and_denial(self):
        clock = FakeClock(1000.0)
        g = guardrails.TurnGuardrail(clock=clock)
        # 6 distinct 'other' tool calls where key updates arrive on tool.intent/tool.finished never trip.
        for i in range(6):
            g.on_event({"kind": "tool.started", "id": f"c{i}", "tool_kind": "other"})
            g.on_event({"kind": "tool.intent", "id": f"c{i}", "tool_kind": "other", "_guardrail_key": f"start-{i}"})
            self.assertIsNone(g.on_event({
                "kind": "tool.finished", "id": f"c{i}", "ok": False, "_guardrail_key": f"done-{i}",
            }))
        # approval.decided merges/preserves _active_tools guardrail_key so distinct denied calls do not collide.
        for i in range(5):
            g.on_event({"kind": "tool.started", "id": f"d{i}", "tool_kind": "other", "_guardrail_key": f"deny-{i}"})
            self.assertIsNone(g.on_event({"kind": "approval.decided", "id": f"d{i}", "tool": "other", "denied": True}))
        # 5 identical denied calls with matching guardrail_key still trip watchdog_loop.
        for i in range(4):
            g.on_event({"kind": "tool.started", "id": f"same{i}", "tool_kind": "other", "_guardrail_key": "same-deny"})
            self.assertIsNone(g.on_event({"kind": "approval.decided", "id": f"same{i}", "tool": "other", "denied": True}))
        g.on_event({"kind": "tool.started", "id": "same4", "tool_kind": "other", "_guardrail_key": "same-deny"})
        self.assertEqual(
            g.on_event({"kind": "approval.decided", "id": "same4", "tool": "other", "denied": True}),
            "watchdog_loop",
        )

    def test_b2_collab_wait_ok_exempt_while_failed_or_denied_still_trip(self):
        clock = FakeClock(1000.0)
        g = guardrails.TurnGuardrail(clock=clock)
        g.on_usage(91)
        g.on_usage(91)
        self.assertEqual(g._high_ctx_cycles, 2)
        self.assertIsNotNone(g._pinned_ctx_since)

        # 12 consecutive identical ok collab_wait polls never increment repeat streak or trip watchdog_loop.
        for i in range(12):
            g.on_event({
                "kind": "tool.started", "id": f"w{i}", "tool_kind": "other",
                "_guardrail_key": "poll-same", "_guardrail_tag": "collab_wait",
            })
            self.assertIsNone(g.on_event({
                "kind": "tool.finished", "id": f"w{i}", "ok": True,
                "_guardrail_key": "poll-same", "_guardrail_tag": "collab_wait",
            }))
            self.assertEqual(g._tool_repeat_count, 0)
        self.assertEqual(g._tool_calls_completed, 12)
        # First poll already reset B1 counters because its ok sig was new.
        self.assertEqual(g._high_ctx_cycles, 0)
        self.assertIsNone(g._pinned_ctx_since)

        # Subsequent state transition updates _last_distinct_ok_at and clears B1 stagnation.
        g.on_usage(91)
        g.on_usage(91)
        clock.advance(50)
        g.on_event({
            "kind": "tool.started", "id": "w-new", "tool_kind": "other",
            "_guardrail_key": "poll-changed", "_guardrail_tag": "collab_wait",
        })
        g.on_event({
            "kind": "tool.finished", "id": "w-new", "ok": True,
            "_guardrail_key": "poll-changed", "_guardrail_tag": "collab_wait",
        })
        self.assertEqual(g._last_distinct_ok_at, 1050.0)
        self.assertEqual(g._high_ctx_cycles, 0)
        self.assertIsNone(g._pinned_ctx_since)

        # Failed collab_wait polls are NOT exempt: 5 consecutive failures still trip watchdog_loop.
        for i in range(4):
            g.on_event({
                "kind": "tool.started", "id": f"wf{i}", "tool_kind": "other",
                "_guardrail_key": "poll-fail", "_guardrail_tag": "collab_wait",
            })
            self.assertIsNone(g.on_event({"kind": "tool.finished", "id": f"wf{i}", "ok": False}))
        g.on_event({
            "kind": "tool.started", "id": "wf4", "tool_kind": "other",
            "_guardrail_key": "poll-fail", "_guardrail_tag": "collab_wait",
        })
        self.assertEqual(g.on_event({"kind": "tool.finished", "id": "wf4", "ok": False}), "watchdog_loop")

        # Denied collab_wait calls also still trip watchdog_loop.
        g_denied = guardrails.TurnGuardrail(clock=clock)
        for i in range(4):
            g_denied.on_event({
                "kind": "tool.started", "id": f"wd{i}", "tool_kind": "other",
                "_guardrail_key": "poll-deny", "_guardrail_tag": "collab_wait",
            })
            self.assertIsNone(g_denied.on_event({"kind": "approval.decided", "id": f"wd{i}", "tool": "other", "denied": True}))
        g_denied.on_event({
            "kind": "tool.started", "id": "wd4", "tool_kind": "other",
            "_guardrail_key": "poll-deny", "_guardrail_tag": "collab_wait",
        })
        self.assertEqual(
            g_denied.on_event({"kind": "approval.decided", "id": "wd4", "tool": "other", "denied": True}),
            "watchdog_loop",
        )

        # Identical non-wait collab calls (ok=True) still trip when identical.
        g_collab = guardrails.TurnGuardrail(clock=clock)
        for i in range(4):
            g_collab.on_event({
                "kind": "tool.started", "id": f"sp{i}", "tool_kind": "other",
                "_guardrail_key": "spawn-same", "_guardrail_tag": "collab",
            })
            self.assertIsNone(g_collab.on_event({"kind": "tool.finished", "id": f"sp{i}", "ok": True}))
        g_collab.on_event({
            "kind": "tool.started", "id": "sp4", "tool_kind": "other",
            "_guardrail_key": "spawn-same", "_guardrail_tag": "collab",
        })
        self.assertEqual(g_collab.on_event({"kind": "tool.finished", "id": "sp4", "ok": True}), "watchdog_loop")

    def test_b1_active_collab_wait_suppresses_high_context_and_pinned_stagnation(self):
        clock = FakeClock(1000.0)
        g = guardrails.TurnGuardrail(clock=clock, max_turn_seconds=600)
        g.on_usage(91)
        self.assertIsNotNone(g._pinned_ctx_since)

        # Start an active collab_wait before pinned duration reaches 180s.
        clock.advance(60)
        g.on_event({
            "kind": "tool.started", "id": "wait-1", "tool_kind": "other",
            "_guardrail_key": "wait-k1", "_guardrail_tag": "collab_wait",
        })
        for _ in range(5):
            self.assertIsNone(g.on_usage(92))
        self.assertEqual(g._last_ctx_pct, 92)
        self.assertEqual(g._high_ctx_cycles, 1)  # Only pre-wait tick counted.
        clock.advance(240)
        # > 180s elapsed during active collab_wait: neither check() nor evaluate_post_triage() trips B1/B1b.
        self.assertIsNone(g.check())
        self.assertIsNone(g.evaluate_post_triage())

        # max_turn_seconds backstop remains enforced even while collab_wait is active.
        clock.advance(300)
        self.assertEqual(g.check(), "watchdog_timeout")

        # After collab_wait completes cleanly (no active wait), normal B1 rules resume.
        clock2 = FakeClock(1000.0)
        g2 = guardrails.TurnGuardrail(clock=clock2)
        g2.on_event({
            "kind": "tool.started", "id": "wait-2", "tool_kind": "other",
            "_guardrail_key": "wait-k2", "_guardrail_tag": "collab_wait",
        })
        self.assertIsNone(g2.on_usage(91))
        self.assertIsNone(g2.on_usage(91))
        self.assertIsNone(g2.on_usage(91))
        self.assertEqual(g2._high_ctx_cycles, 0)
        clock2.advance(200)
        self.assertIsNone(g2.evaluate_post_triage())
        self.assertIsNone(g2.on_event({"kind": "tool.finished", "id": "wait-2", "ok": True}))
        for _ in range(2):
            self.assertIsNone(g2.on_usage(91))
        self.assertEqual(g2.on_usage(91), "watchdog_loop")

    def test_b1_same_signature_ok_collab_wait_resets_timers_and_cycles(self):
        # Scenario 1 (#2222): 90% pinned before a 200s same-signature ok collab_wait does not trip right after exit.
        clock1 = FakeClock(1000.0)
        g1 = guardrails.TurnGuardrail(clock=clock1, max_turn_seconds=1000)
        g1.on_event({
            "kind": "tool.started", "id": "p1-0", "tool_kind": "other",
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        })
        self.assertIsNone(g1.on_event({
            "kind": "tool.finished", "id": "p1-0", "ok": True,
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        }))
        self.assertIsNone(g1.on_usage(90))
        self.assertEqual(g1._pinned_ctx_since, 1000.0)
        g1.on_event({
            "kind": "tool.started", "id": "p1-1", "tool_kind": "other",
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        })
        clock1.advance(200)
        self.assertIsNone(g1.check())
        self.assertIsNone(g1.on_event({
            "kind": "tool.finished", "id": "p1-1", "ok": True,
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        }))
        self.assertIsNone(g1._pinned_ctx_since)
        self.assertEqual(g1._last_distinct_ok_at, 1200.0)
        self.assertEqual(g1._high_ctx_cycles, 0)
        self.assertIsNone(g1.check())
        # Once polling stops, >= 180s pinned at 90% still trips B1b.
        self.assertIsNone(g1.on_usage(90))
        clock1.advance(179)
        self.assertIsNone(g1.check())
        clock1.advance(1)
        self.assertEqual(g1.check(), "watchdog_loop")

        # Scenario 2 (#2222): 85% across a 200s same-signature ok collab_wait past triage does not trip after exit.
        clock2 = FakeClock(1000.0)
        g2 = guardrails.TurnGuardrail(clock=clock2)
        g2.on_event({
            "kind": "tool.started", "id": "p2-0", "tool_kind": "other",
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        })
        g2.on_event({
            "kind": "tool.finished", "id": "p2-0", "ok": True,
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        })
        g2.on_usage(85)
        g2.on_event({
            "kind": "tool.started", "id": "p2-1", "tool_kind": "other",
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        })
        clock2.advance(200)
        self.assertIsNone(g2.evaluate_post_triage())
        g2.on_event({
            "kind": "tool.finished", "id": "p2-1", "ok": True,
            "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
        })
        self.assertEqual(g2._last_distinct_ok_at, 1200.0)
        self.assertEqual(g2._high_ctx_cycles, 0)
        self.assertIsNone(g2.evaluate_post_triage())
        # Once polling stops for >= 180s at 85%, post-triage stagnation still trips.
        clock2.advance(180)
        self.assertEqual(g2.evaluate_post_triage(), "watchdog_loop")

        # Scenario 3 (#2222): 3 short identical ok collab_wait polls with intervening on_usage(86) readings.
        clock3 = FakeClock(1000.0)
        g3 = guardrails.TurnGuardrail(clock=clock3, max_turn_seconds=300)
        for i in range(3):
            clock3.advance(5)
            g3.on_event({
                "kind": "tool.started", "id": f"p3-{i}", "tool_kind": "other",
                "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
            })
            self.assertIsNone(g3.on_event({
                "kind": "tool.finished", "id": f"p3-{i}", "ok": True,
                "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
            }))
            self.assertEqual(g3._high_ctx_cycles, 0)
            self.assertIsNone(g3.on_usage(86))
            self.assertEqual(g3._high_ctx_cycles, 1)
        # 2 more consecutive on_usage(86) readings after polling stops reach cycle limit (3) -> watchdog_loop.
        self.assertIsNone(g3.on_usage(86))
        self.assertEqual(g3.on_usage(86), "watchdog_loop")

        # max_turn_seconds remains unconditionally enforced across repeated identical ok collab_wait polls.
        clock4 = FakeClock(1000.0)
        g4 = guardrails.TurnGuardrail(clock=clock4, max_turn_seconds=25)
        for i in range(5):
            clock4.advance(5)
            g4.on_event({
                "kind": "tool.started", "id": f"p4-{i}", "tool_kind": "other",
                "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
            })
            g4.on_event({
                "kind": "tool.finished", "id": f"p4-{i}", "ok": True,
                "_guardrail_key": "same-wait", "_guardrail_tag": "collab_wait",
            })
        self.assertEqual(g4.check(), "watchdog_timeout")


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

    async def test_provider_turn_codex_collab_orchestration_completes_without_false_kill(self):
        from legatuslib.codex import CodexSession
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td, guardrails_on=True)
            codex = CodexSession(sess.cfg["workspace"], sess.on_event, work_steps=lambda: sess.summary.steps)
            self.addAsyncCleanup(codex.close)
            codex.thought = None

            class FakeCollabCodexAdapter(FakeLoopingAdapter):
                async def prompt(self, _text):
                    self._active = True
                    codex.on_event({"kind": "turn.started"})
                    for i in range(6):
                        codex.item(False, {"id": f"s{i}", "type": "collabAgentToolCall", "tool": "spawnAgent", "prompt": f"subtask {i}"})
                        codex.item(True, {"id": f"s{i}", "type": "collabAgentToolCall", "tool": "spawnAgent", "status": "completed", "receiverThreadIds": [f"t-{i}"]})
                    for i in range(10):
                        w = {"id": f"w{i}", "type": "collabAgentToolCall", "tool": "waitAgent", "receiverThreadIds": ["t-0", "t-1"]}
                        codex.item(False, w)
                        codex.item(True, {**w, "status": "completed"})
                    codex.on_event({"kind": "message.final", "text": "All sub-agents finished.", "independent_final": True})
                    self._active = False
                    codex.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
                    return {"stopReason": "end_turn"}

            adapter = FakeCollabCodexAdapter(sess.on_event)
            sess.adapter = adapter
            sess.active_mid = 502
            store.ledger_set(sess.handle, 502, state="handed", lease_id="L502", cancel_reason=None)
            msg = {"id": 502, "body": "orchestrate subagents",
                   "sender": {"handle": "owner", "display_name": "Owner", "kind": "owner"},
                   "conversation_id": 1, "conversation_kind": "owner_agent"}
            await sess._provider_turn(msg, "workspace_write")
            self.assertFalse(adapter.cancelled)
            self.assertEqual(sess.client.replies, [(502, "All sub-agents finished.")])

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
