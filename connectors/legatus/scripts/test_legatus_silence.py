"""Task #344 tests: two-tier silence guard, routing/flaps, control DMs and resilience folds."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from legatuslib import config, events, guardrails, identity, jsonrpc, watchdog
from legatuslib.acp import AcpSession
from legatuslib.codex import CodexSession
from legatuslib.connector import LyraError, store
from legatuslib.session import Session


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)
        return self.t


class SilenceGuardUnitTests(unittest.TestCase):
    def test_alert_once_cancel_once_and_activity_resets_episode(self):
        clock = FakeClock()
        g = guardrails.SilenceGuard(clock=clock, alert_seconds=900, cancel_seconds=1800)
        self.assertIsNone(g.check(silent_sec=899))
        self.assertEqual(g.check(silent_sec=900), guardrails.SILENCE_ACTION_ALERT)
        self.assertIsNone(g.check(silent_sec=1000))
        self.assertEqual(g.check(silent_sec=1800), guardrails.SILENCE_ACTION_CANCEL)
        self.assertIsNone(g.check(silent_sec=2000))
        self.assertTrue(g.alerted and g.cancelled)
        # New activity closes the alert episode, so a later silence can alert again.
        g.note_activity()
        self.assertIsNone(g.check(silent_sec=0))
        self.assertEqual(g.check(silent_sec=900), guardrails.SILENCE_ACTION_ALERT)
        g2 = guardrails.SilenceGuard(clock=clock, alert_seconds=900, cancel_seconds=1800)
        clock.advance(901)
        self.assertEqual(g2.check(silent_sec=901), guardrails.SILENCE_ACTION_ALERT)

    def test_approval_approved_does_not_drop_collab_wait_or_double_count(self):
        g = guardrails.SilenceGuard(alert_seconds=10, cancel_seconds=20)
        g.on_event({"kind": "tool.started", "id": "w1", "_guardrail_tag": "collab_wait"})
        g.on_event({"kind": "approval.decided", "id": "w1", "denied": False})
        self.assertTrue(g.active_collab_wait())
        self.assertEqual(g.tool_calls_completed, 0)
        g.on_event({"kind": "tool.finished", "id": "w1", "ok": True, "_guardrail_tag": "collab_wait"})
        self.assertFalse(g.active_collab_wait())
        self.assertEqual(g.tool_calls_completed, 1)
        g.on_event({"kind": "tool.started", "id": "w2", "_guardrail_tag": "collab_wait"})
        g.on_event({"kind": "approval.decided", "id": "w2", "denied": True})
        self.assertFalse(g.active_collab_wait())
        self.assertEqual(g.tool_calls_completed, 2)

    def test_disabled_and_null_tiers_and_collab_wait_tracking(self):
        clock = FakeClock()
        disabled = guardrails.SilenceGuard(clock=clock, enabled=False, alert_seconds=10, cancel_seconds=20)
        self.assertIsNone(disabled.check(silent_sec=999))
        no_alert = guardrails.SilenceGuard(clock=clock, alert_seconds=None, cancel_seconds=20)
        self.assertEqual(no_alert.check(silent_sec=21), guardrails.SILENCE_ACTION_CANCEL)

        g = guardrails.SilenceGuard(clock=clock, alert_seconds=10, cancel_seconds=20)
        g.on_event({"kind": "tool.started", "id": "w1", "_guardrail_tag": "collab_wait"})
        self.assertTrue(g.active_collab_wait())
        self.assertIsNone(g.check(silent_sec=999, collab_wait=g.active_collab_wait()))
        g.on_event({"kind": "tool.finished", "id": "w1", "ok": True, "_guardrail_tag": "collab_wait"})
        self.assertFalse(g.active_collab_wait())
        self.assertEqual(g.tool_calls_completed, 1)
        self.assertEqual(g.check(silent_sec=11), guardrails.SILENCE_ACTION_ALERT)


class WatchdogSilenceTests(unittest.IsolatedAsyncioTestCase):
    def _mates(self):
        base = lambda h, **kw: {
            "handle": h, "kind": "agent", "role": "senator", "online": True, "busy": False,
            "effective_status": "idle", "waiting": 0, "hold": False, "host": "mac-box",
            "pool": {"id": 1, "pool_kind": "cloud"}, **kw,
        }
        return [
            base("same-sen", host="mac-box"),
            base("same-consul", role="consul", host="mac-box"),
            base("remote-consul", role="consul", host="other-box"),
            base("remote-sen", host="other-box"),
        ]

    def test_consul_first_ranking_and_default_senator_first_unchanged(self):
        mates = self._mates()
        self.assertEqual(
            watchdog.select_senator(mates, self_handle="qwen", self_host="mac-box"),
            "same-sen",
        )
        picked = []
        remaining = list(mates)
        while remaining:
            got = watchdog.select_senator(
                remaining, self_handle="qwen", self_host="mac-box", prefer_consul=True,
                use_senator_cooldown=False,
            )
            picked.append(got)
            remaining = [m for m in remaining if m["handle"] != got]
        self.assertEqual(picked, ["same-consul", "remote-consul", "same-sen", "remote-sen"])
        # Excluding a throttled recipient falls through to the next one.
        self.assertEqual(
            watchdog.select_senator(
                mates, self_handle="qwen", self_host="mac-box", prefer_consul=True,
                use_senator_cooldown=False, exclude_handles={"same-consul"},
            ),
            "remote-consul",
        )

    def test_flap_window_scales_above_cancel_seconds_and_resets(self):
        clock = FakeClock(1000.0)
        coord = watchdog.WatchdogCoordinator(clock=clock)
        coord.record_silence_cancel("w")
        clock.advance(1800)
        coord.record_silence_cancel("w")
        self.assertTrue(coord.is_silence_flapping("w", cancel_seconds=1800))
        # An explicit test window can override the scaled default.
        override = watchdog.WatchdogCoordinator(clock=clock, silence_flap_window_seconds=100)
        override.record_silence_cancel("w")
        override.record_silence_cancel("w")
        clock.advance(101)
        self.assertFalse(override.is_silence_flapping("w", cancel_seconds=1800))
        coord.clear_silence_flapping("w")
        self.assertFalse(coord.is_silence_flapping("w", cancel_seconds=1800))
        # Silence alert state is separate from triage slot/cooldown state.
        self.assertTrue(coord.try_reserve_silence_alert("w"))
        self.assertFalse(coord.try_reserve_silence_alert("w"))
        self.assertTrue(coord.try_acquire_slot("triage-worker"))
        coord.release_silence_alert("w")
        coord.release_slot("triage-worker", senator_handle="sen")
        self.assertTrue(coord.senator_on_cooldown("sen"))
        self.assertTrue(coord.try_reserve_silence_alert("w"))

    def test_owner_fallback_template_is_hook_safe_and_scalar_only(self):
        secret_path = "/Users" + "/alice/private.txt"
        secret_token = "ghp_" + "123456789012345"
        iid, body = watchdog.build_owner_silence_fallback(
            worker_handle="agy-1",
            incident_id="0123456789abcdef",
            snapshot={"silent_sec": 912, "elapsed_sec": 1000, "context_pct": 87, "tool_calls_completed": 4,
                      "last_progress": f"SECRET {secret_path}", "args": secret_token},
            cancel_seconds=1800, provider="agy", runtime="google", role="consul", guest_turn=True,
        )
        self.assertTrue(body.startswith("Silence alert: "))
        self.assertTrue(body.endswith("."))
        for bad in ("[", "]", "?", "？", "SECRET", secret_path, secret_token, "\n"):
            self.assertNotIn(bad, body)
        self.assertIn("guest_turn=yes", body)
        self.assertIn("context=87", body)
        self.assertIn("tools=4", body)
        self.assertIn("incident 01234567", body)
        # Cancel disabled/paused variants remain plain prose ending in a period.
        for state in ("disabled", "paused_by_flapping"):
            _iid, alt = watchdog.build_owner_silence_fallback(
                worker_handle="agy-1", incident_id=iid, snapshot={}, cancel_seconds=None if state == "disabled" else 1800,
                cancel_state=state,
            )
            self.assertTrue(alt.endswith("."))
            self.assertNotIn("?", alt)
            self.assertNotIn("[", alt)

    async def test_alert_body_scalar_only_and_routing_fallback(self):
        iid, body = watchdog.build_silence_alert(
            worker_handle="agy-1", incident_id="0123456789abcdef", snapshot={
                "silent_sec": 901, "elapsed_sec": 950, "context_pct": 91, "tool_calls_completed": 2,
                "repeated_tool_streak": None, "active_collab_wait": False, "last_progress": "SECRET /tmp/x",
            },
            alert_seconds=900, cancel_seconds=1800, provider="agy", runtime="google", role="senator",
            guest_turn=True,
        )
        self.assertTrue(body.startswith(f"{watchdog.SILENCE_ALERT_HEADER} incident_id={iid}\n"))
        for bad in ("SECRET", "/tmp/x", "last_progress", "/Users/"):
            self.assertNotIn(bad, body)
        self.assertIn("repeated_tool_streak=unavailable", body)
        self.assertIn("guest_turn=yes", body)
        self.assertIn(watchdog.NO_REPLY, body)
        self.assertTrue(watchdog.is_silence_alert_message({
            "conversation_kind": "agent_agent", "sender": {"handle": "boris", "kind": "agent"}, "body": body,
        }))
        for spoof in (
            {"conversation_kind": "task", "sender": {"handle": "boris", "kind": "agent"}, "body": body},
            {"conversation_kind": "agent_agent", "sender": {"handle": "owner", "kind": "owner"}, "body": body},
            {"conversation_kind": "agent_agent", "sender": {"handle": "bro", "kind": "agent"},
             "body": "prefix\n" + body},
        ):
            self.assertFalse(watchdog.is_silence_alert_message(spoof))

        class Client:
            def __init__(self, mates, reject_peer=False, reject_owner=False):
                self.mates = mates
                self.reject_peer = reject_peer
                self.reject_owner = reject_owner
                self.sent = []

            def teammates(self):
                return {"teammates": self.mates}

            def send(self, to, text, mode=None, client_msg_id=None, attachment_ids=None):
                self.sent.append((to, text, client_msg_id))
                if to != "owner" and self.reject_peer:
                    raise LyraError(422, "policy_rejected", "blocked")
                if to == "owner" and self.reject_owner:
                    raise LyraError(422, "policy_rejected", "blocked")
                return {"message": {"id": 1}}

        client = Client(self._mates())
        coord = watchdog.WatchdogCoordinator()
        outcome, detail = await watchdog.run_silence_alert(
            client=client, worker_handle="qwen", self_host="mac-box", self_local_pool_key=None,
            coordinator=coord, snapshot={"silent_sec": 901, "elapsed_sec": 950},
            provider="qwen", runtime="qwen", role="senator", incident_id="0123456789abcdef",
        )
        self.assertEqual((outcome, detail), ("ALERTED", "same-consul"))
        self.assertEqual(client.sent[0][0], "same-consul")
        self.assertTrue(client.sent[0][1].startswith(watchdog.SILENCE_ALERT_HEADER))

        # Peer policy rejection falls back to the hook-safe Owner template.
        client2 = Client(self._mates(), reject_peer=True)
        outcome, detail = await watchdog.run_silence_alert(
            client=client2, worker_handle="qwen", self_host="mac-box", self_local_pool_key=None,
            coordinator=watchdog.WatchdogCoordinator(), snapshot={"silent_sec": 901},
            provider="qwen", runtime="qwen", role="senator", incident_id="fedcba9876543210",
            guest_turn=True,
        )
        self.assertEqual((outcome, detail), ("OWNER_FALLBACK", "owner"))
        owner_body = client2.sent[-1][1]
        self.assertNotIn(watchdog.SILENCE_ALERT_HEADER, owner_body)
        self.assertTrue(owner_body.startswith("Silence alert: "))
        self.assertTrue(owner_body.endswith("."))

        # Owner rejection is non-fatal (Tier 2 cancellation is never blocked by alert failure).
        client3 = Client([], reject_owner=True)
        outcome, detail = await watchdog.run_silence_alert(
            client=client3, worker_handle="qwen", self_host="mac-box", self_local_pool_key=None,
            coordinator=watchdog.WatchdogCoordinator(), snapshot={}, provider="qwen", runtime="qwen",
        )
        self.assertEqual(outcome, "FAILED")

    async def test_recipient_throttle_and_owner_fallback_never_self_alert(self):
        mates = [m for m in self._mates() if m["handle"] != "same-consul"]
        class Client:
            def __init__(self):
                self.sent = []
            def teammates(self):
                return {"teammates": mates}
            def send(self, to, text, mode=None, client_msg_id=None, attachment_ids=None):
                self.sent.append((to, text))
                return {"message": {"id": 1}}
        client = Client()
        coord = watchdog.WatchdogCoordinator()
        outcome1, detail1 = await watchdog.run_silence_alert(
            client=client, worker_handle="qwen", self_host="mac-box", self_local_pool_key=None,
            coordinator=coord, snapshot={"silent_sec": 901}, provider="qwen", runtime="qwen",
        )
        self.assertEqual((outcome1, detail1), ("ALERTED", "remote-consul"))
        # Same Consul is throttled, so next alert falls to the next eligible idle Senator.
        outcome2, detail2 = await watchdog.run_silence_alert(
            client=client, worker_handle="qwen", self_host="mac-box", self_local_pool_key=None,
            coordinator=coord, snapshot={"silent_sec": 901}, provider="qwen", runtime="qwen",
        )
        self.assertEqual((outcome2, detail2), ("ALERTED", "same-sen"))
        # A stalling Consul never selects itself, even when it is the only eligible Consul.
        self.assertEqual(
            watchdog.select_senator(
                [{"handle": "self-consul", "kind": "agent", "role": "consul", "online": True, "busy": False,
                  "effective_status": "idle", "waiting": 0, "hold": False, "host": "mac-box",
                  "pool": {"pool_kind": "cloud"}}],
                self_handle="self-consul", self_host="mac-box", prefer_consul=True,
            ),
            None,
        )


    async def test_flapping_owner_escalation_distinct_id_bypasses_throttle_and_omits_peer_line(self):
        class Client:
            def __init__(self):
                self.sent = []
            def teammates(self):
                return {"teammates": []}
            def send(self, to, body, mode=None, client_msg_id=None, attachment_ids=None):
                self.sent.append((to, body, client_msg_id))
                return {"message": {"id": 1}}
        client = Client()
        coord = watchdog.WatchdogCoordinator()
        iid = "0123456789abcdef"
        outcome1, detail1 = await watchdog.run_silence_alert(
            client=client, worker_handle="qwen", self_host="mac-box", self_local_pool_key=None,
            coordinator=coord, snapshot={"silent_sec": 901}, provider="qwen", runtime="acp",
            incident_id=iid,
        )
        self.assertEqual((outcome1, detail1), ("OWNER_FALLBACK", "owner"))
        self.assertEqual(client.sent[0][2], f"watchdog-silence-owner-qwen-{iid}")
        self.assertIn("No idle Consul or Senator was available to notify.", client.sent[0][1])
        self.assertIn("Auto-cancel is scheduled at 30m of silence", client.sent[0][1])
        # Owner is now throttled for 60s; the once-per-episode flap escalation still delivers,
        # with a distinct namespace and no peer-unavailable prose even for the same incident id.
        outcome2, detail2 = await watchdog.run_silence_alert(
            client=client, worker_handle="qwen", self_host="mac-box", self_local_pool_key=None,
            coordinator=coord, snapshot={"silent_sec": 1801}, provider="qwen", runtime="acp",
            incident_id=iid, owner_only=True, cancel_state="paused_by_flapping",
        )
        self.assertEqual((outcome2, detail2), ("OWNER_FALLBACK", "owner"))
        self.assertEqual(len(client.sent), 2)
        self.assertEqual(client.sent[1][2], f"watchdog-silence-flap-qwen-{iid}")
        self.assertNotEqual(client.sent[0][2], client.sent[1][2])
        self.assertNotIn("No idle Consul or Senator was available to notify.", client.sent[1][1])
        self.assertIn("Auto-cancel is paused by the flapping guard.", client.sent[1][1])
        self.assertTrue(client.sent[1][1].endswith("."))

    async def test_provider_label_allowlist_redacts_custom_hostnames(self):
        _iid, body = watchdog.build_silence_alert(
            worker_handle="worker", incident_id="abcd1234", snapshot={"silent_sec": 901},
            provider="custom-host.example.com", runtime="acp", role="senator",
        )
        self.assertNotIn("custom-host.example.com", body)
        self.assertIn("custom/acp", body)
        private_ip = ".".join(["10", "20", "30", "40"])
        _iid, owner_body = watchdog.build_owner_silence_fallback(
            worker_handle="worker", incident_id="abcd1234", snapshot={"silent_sec": 901},
            provider=private_ip, runtime="acp", role="senator",
        )
        self.assertNotIn(private_ip, owner_body)
        self.assertIn("custom/acp", owner_body)

    async def test_alert_recipient_reservation_is_atomic_and_budget_bounds_transport(self):
        mate = {"handle": "consul", "kind": "agent", "role": "consul", "online": True, "busy": False,
                "effective_status": "idle", "waiting": 0, "hold": False, "host": "mac-box",
                "pool": {"pool_kind": "cloud"}}
        import threading
        lock = threading.Lock()
        class Client:
            def __init__(self):
                self.sent = []
                self.timeouts = []
            def teammates(self, *, timeout=None):
                with lock:
                    self.timeouts.append(("teammates", timeout))
                return {"teammates": [mate]}
            def send(self, to, body, mode=None, client_msg_id=None, attachment_ids=None, *, timeout=None):
                with lock:
                    self.sent.append((to, client_msg_id))
                    self.timeouts.append((to, timeout))
                return {"message": {"id": 1}}
        client = Client()
        coord = watchdog.WatchdogCoordinator(silence_recipient_throttle_seconds=60)
        results = await asyncio.gather(*[
            watchdog.run_silence_alert(
                client=client, worker_handle=f"w{i}", self_host="mac-box", self_local_pool_key=None,
                coordinator=coord, snapshot={"silent_sec": 901}, provider="qwen", runtime="acp",
                timeout_seconds=2.0,
            )
            for i in range(3)
        ])
        targets = [to for to, _id in client.sent]
        self.assertEqual(targets.count("consul"), 1)
        self.assertLessEqual(targets.count("owner"), 1)
        self.assertIn("ALERTED", [r[0] for r in results])
        self.assertIn("OWNER_FALLBACK", [r[0] for r in results])
        self.assertIn("SKIP", [r[0] for r in results])
        for label, timeout in client.timeouts:
            self.assertIsInstance(timeout, float)
            self.assertGreater(timeout, 0.0)
            self.assertLessEqual(timeout, 2.0)

        # A slow/ambiguous peer send times out without double-delivering to Owner.
        class SlowClient:
            def __init__(self):
                self.calls = []
            def teammates(self, *, timeout=None):
                return {"teammates": [mate]}
            def send(self, to, body, mode=None, client_msg_id=None, attachment_ids=None, *, timeout=None):
                self.calls.append(to)
                time.sleep(0.4)
                return {"message": {"id": 1}}
        slow = SlowClient()
        outcome, detail = await watchdog.run_silence_alert(
            client=slow, worker_handle="w-slow", self_host="mac-box", self_local_pool_key=None,
            coordinator=watchdog.WatchdogCoordinator(), snapshot={"silent_sec": 901},
            provider="qwen", runtime="acp", timeout_seconds=0.1,
        )
        self.assertEqual((outcome, detail), ("TIMEOUT", "consul"))
        await asyncio.sleep(0.45)
        self.assertEqual(slow.calls, ["consul"])

        # A lookup that consumes the whole alert budget leaves no room for a fallback send.
        class SlowLookup:
            def __init__(self):
                self.calls = []
            def teammates(self, *, timeout=None):
                self.calls.append(("lookup", timeout))
                time.sleep(0.4)
                return {"teammates": [mate]}
            def send(self, to, body, **kwargs):
                self.calls.append(("send", to))
                return {"message": {"id": 1}}
        lookup = SlowLookup()
        started = time.monotonic()
        outcome, detail = await watchdog.run_silence_alert(
            client=lookup, worker_handle="w-lookup", self_host="mac-box", self_local_pool_key=None,
            coordinator=watchdog.WatchdogCoordinator(), snapshot={"silent_sec": 901},
            provider="qwen", runtime="acp", timeout_seconds=0.1,
        )
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(outcome, "TIMEOUT")
        self.assertEqual([c[0] for c in lookup.calls], ["lookup"])


class SilenceConfigTests(unittest.TestCase):
    def _base(self, td):
        work = Path(td) / "w"
        work.mkdir(exist_ok=True)
        return {
            "server": "https://lyra.example",
            "workspaces": [str(work)],
            "providers": {"p": {"kind": "acp", "command": ["qwen", "--acp"], "profile_arg": None}},
            "sessions": [{"handle": "a", "provider": "p", "workspace": str(work)}],
        }

    def test_defaults_precedence_null_optout_and_cross_layer_bounds(self):
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            s = config.validate(base)["a"]
            self.assertTrue(s["watchdog_silence"])
            self.assertEqual((s["watchdog_silence_alert_seconds"], s["watchdog_silence_cancel_seconds"]), (900, 1800))

            base["watchdog_silence_alert_seconds"] = 1200
            base["providers"]["p"]["watchdog_silence_cancel_seconds"] = 1800
            base["sessions"][0]["watchdog_silence"] = None
            s = config.validate(base)["a"]
            self.assertFalse(s["watchdog_silence"])
            self.assertEqual((s["watchdog_silence_alert_seconds"], s["watchdog_silence_cancel_seconds"]), (1200, 1800))

            # Explicit null disables only that tier and stops inheritance.
            base["sessions"][0]["watchdog_silence_alert_seconds"] = None
            s = config.validate(base)["a"]
            self.assertIsNone(s["watchdog_silence_alert_seconds"])
            self.assertEqual(s["watchdog_silence_cancel_seconds"], 1800)

            # Cross-layer inversion host alert=1200 + provider cancel=900 is caught on final pair.
            bad = self._base(td + "/x") if False else self._base(td)
            bad["watchdog_silence_alert_seconds"] = 1200
            bad["providers"]["p"]["watchdog_silence_cancel_seconds"] = 900
            with self.assertRaises(ValueError):
                config.validate(bad)

            # Type/range validation at host, provider and session layers.
            for layer in ("host", "provider", "session"):
                for key, value in (
                    ("watchdog_silence", "yes"),
                    ("watchdog_silence_alert_seconds", 30),
                    ("watchdog_silence_alert_seconds", True),
                    ("watchdog_silence_cancel_seconds", 86401),
                    ("watchdog_silence_cancel_seconds", "900"),
                ):
                    cfg = self._base(td)
                    if layer == "host":
                        cfg[key] = value
                    elif layer == "provider":
                        cfg["providers"]["p"][key] = value
                    else:
                        cfg["sessions"][0][key] = value
                    with self.assertRaises(ValueError, msg=f"{layer}:{key}={value!r}"):
                        config.validate(cfg)


class FakeSilenceClient:
    def __init__(self, teammates=None, *, reject_owner=False):
        self._teammates = teammates or []
        self.reject_owner = reject_owner
        self.sent = []
        self.replies = []
        self.reacts = []
        self.acks = []
        self.checkins = []
        self.checkin_timeouts = []
        self.progress_calls = []
        self._next_id = 700

    def teammates(self):
        return {"teammates": list(self._teammates)}

    def send(self, to, body, mode=None, client_msg_id=None, attachment_ids=None):
        if to == "owner" and self.reject_owner:
            raise LyraError(422, "policy_rejected", "blocked")
        self._next_id += 1
        self.sent.append((to, body, client_msg_id))
        return {"message": {"id": self._next_id}}

    def reply(self, mid, body, client_msg_id=None, **kwargs):
        self.replies.append((mid, body))
        return {"ok": True}

    def react(self, mid, emoji, remove=False):
        self.reacts.append((mid, emoji, remove))
        return {"ok": True}

    def ack(self, lease, outcome, reason=None):
        self.acks.append((lease, outcome))
        return {"ok": True}

    def progress(self, message_id, phase, summary=None, bullets=None, **kwargs):
        self.progress_calls.append((message_id, phase, summary))
        return {"ok": True}

    def checkin(self, payload, *, timeout=15):
        self.checkin_timeouts.append(timeout)
        self.checkins.append(payload)
        return {"ok": True, "checkin_interval_sec": 15, "checkin_ttl_sec": 45}

    def claim(self, wait=20, limit=1, coalesce_conv=False):
        return {}

    def history(self, with_, limit=20):
        return {"messages": []}


class FakeSilenceAdapter:
    def __init__(self, on_event, *, immediate=False, body="Finished.", sleep=0.0, collab_wait=0.0,
                 last_update=None):
        self.on_event = on_event
        self.immediate = immediate
        self.body = body
        self.sleep = sleep
        self.collab_wait = collab_wait
        self.last_update = last_update
        self.connection = SimpleNamespace(closed=False)
        self.session_id = "sess-1"
        self.models = {}
        self.config_options = []
        self.policy = "read_only"
        self._active = False
        self.stalled = False
        self.cancelled = False
        self.closed = False
        self.prompts = []
        self._release = None

    async def prompt(self, text):
        self.prompts.append(text)
        self._active = True
        self.on_event({"kind": "turn.started"})
        if self.collab_wait:
            self.on_event({"kind": "tool.started", "id": "wait-1", "tool_kind": "other",
                           "_guardrail_tag": "collab_wait"})
        if self.immediate:
            self._active = False
            if self.collab_wait:
                self.on_event({"kind": "tool.finished", "id": "wait-1", "ok": True,
                               "_guardrail_tag": "collab_wait"})
            self.on_event({"kind": "message.final", "text": self.body})
            self.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}
        self._release = asyncio.Event()
        try:
            if self.sleep:
                await asyncio.wait_for(self._release.wait(), timeout=self.sleep)
            else:
                await self._release.wait()
        except asyncio.TimeoutError:
            pass
        if self.collab_wait:
            self.on_event({"kind": "tool.finished", "id": "wait-1", "ok": True,
                           "_guardrail_tag": "collab_wait"})
        self._active = False
        if self.cancelled:
            self.on_event({"kind": "turn.finished", "stop_reason": "cancelled",
                           "cancel_reason": "watchdog_cloud_stall"})
            return {"stopReason": "cancelled"}
        self.on_event({"kind": "message.final", "text": self.body})
        self.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
        return {"stopReason": "end_turn"}

    async def cancel(self):
        self.cancelled = True
        if self._release is not None:
            self._release.set()

    async def close(self):
        self.closed = True
        self.connection = None
        if self._release is not None:
            self._release.set()


class SessionSilenceTests(unittest.IsolatedAsyncioTestCase):
    def _make_session(self, td, client, **overrides):
        work = Path(td) / "work"
        work.mkdir(exist_ok=True)
        state = Path(td) / "state"
        state.mkdir(exist_ok=True)
        patcher = patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(state)})
        patcher.start()
        self.addCleanup(patcher.stop)
        hdir = store.hdir("qwen-local")
        hdir.mkdir(parents=True, exist_ok=True)
        identity.private_json(store.creds_path("qwen-local"), {
            "server": "https://lyra.example", "token": "tok", "principal_id": 42,
        })
        cfg = {
            "kind": "acp", "handle": "qwen-local", "drain_seconds": 60,
            "provider": "qwen", "lyra_provider": "qwen",
            "compact": True, "auto_compact_pct": 75, "auto_compact_revision": 1,
            "auto_compact_min_turns": 1, "compact_timeout_seconds": 300,
            "max_turn_seconds": None, "guardrails": False,
            "watchdog_triage": False, "watchdog_triage_seconds": 600,
            "watchdog_triage_timeout_seconds": 90,
            "watchdog_silence": True, "watchdog_silence_alert_seconds": 0.1,
            "watchdog_silence_cancel_seconds": 0.35,
            "argv": ["qwen", "--acp"], "env": {}, "show_program_names": True,
            "account_report": False, "quota_cmd": None, "quota_interval_seconds": 180,
            "local_pool": None, "workspace": work, "enforces_read_permission": False,
            "permission_policy": "workspace_write", "teammate_policy": "read_only",
            "guest_policy": "deny_all", "full_access_senders": ["owner"],
            "profile_dir": None, "profile_arg": None, "profile_env": None,
            "server": "https://lyra.example", "ca_bundle": None,
        }
        cfg.update(overrides)
        sess = Session(cfg, asyncio.Event(), watchdog_coordinator=watchdog.WatchdogCoordinator())
        sess.client = client
        sess.principal = {"id": 42, "handle": "qwen-local", "role": "senator"}
        sess.next_beat = time.monotonic() + 3600
        return sess

    async def test_silence_alert_then_cancel_static_reply_owner_fallback_and_recycle(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client)
            adapter = FakeSilenceAdapter(sess.on_event, sleep=3.0)
            sess.adapter = adapter
            sess.active_mid = 901
            store.ledger_set(sess.handle, 901, state="handed", lease_id="L901")
            msg = {"id": 901, "body": "long quiet cloud turn",
                   "sender": {"handle": "owner", "display_name": "Owner", "kind": "owner"},
                   "conversation_id": 1, "conversation_kind": "owner_agent"}
            task = asyncio.create_task(sess._provider_turn(msg, "workspace_write"))
            deadline = time.monotonic() + 3.0
            while not client.sent and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            self.assertTrue(client.sent, "Tier 1 alert did not fire")
            self.assertEqual(client.sent[0][0], "owner")
            self.assertNotIn(watchdog.SILENCE_ALERT_HEADER, client.sent[0][1])
            self.assertTrue(client.sent[0][1].startswith("Silence alert: "))
            self.assertIn("Auto-cancel is scheduled at", client.sent[0][1])
            while not adapter.cancelled and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            self.assertTrue(adapter.cancelled, "Tier 2 auto-cancel did not fire")
            await asyncio.wait_for(task, timeout=3.0)
            self.assertEqual(client.replies, [(901, events.CANCEL_REPLIES["watchdog_cloud_stall"])])
            # Alert deduped to one during this silence episode.
            self.assertEqual(len([s for s in client.sent if s[0] == "owner"]), 1)
            self.assertTrue(sess.watchdog_coordinator.is_silence_flapping(
                sess.handle, cancel_seconds=0.35) is False)
            # One recorded silence cancel is not yet flapping; the second within the window is.
            self.assertFalse(sess.watchdog_coordinator.is_silence_flapping(sess.handle, cancel_seconds=0.35))
            sess.watchdog_coordinator.record_silence_cancel(sess.handle)
            self.assertTrue(sess.watchdog_coordinator.is_silence_flapping(sess.handle, cancel_seconds=0.35))

    async def test_stale_cross_turn_last_update_is_ignored_and_recycle_order(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client, watchdog_silence_alert_seconds=0.1,
                                      watchdog_silence_cancel_seconds=0.25)
            adapter = FakeSilenceAdapter(sess.on_event, sleep=2.0, last_update=time.monotonic() - 10000)
            sess.adapter = adapter
            sess.active_mid = 902
            store.ledger_set(sess.handle, 902, state="handed", lease_id="L902")
            msg = {"id": 902, "body": "stale last_update",
                   "sender": {"handle": "owner", "display_name": "Owner", "kind": "owner"},
                   "conversation_id": 1, "conversation_kind": "owner_agent"}
            task = asyncio.create_task(sess._provider_turn(msg, "workspace_write"))
            deadline = time.monotonic() + 3.0
            while not adapter.cancelled and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            self.assertTrue(adapter.cancelled)
            await asyncio.wait_for(task, timeout=3.0)

            # Direct ordering check for the bounded post-cancel recycle helper.
            calls = []
            fake = AcpSession.__new__(AcpSession)
            fake.connection = SimpleNamespace(closed=False)
            async def fake_close():
                calls.append("close")
                fake.connection = None
            fake.close = fake_close
            sess.adapter = fake
            async def fake_open():
                calls.append("open")
            sess.open_adapter = fake_open
            await sess._recycle_after_silence_cancel()
            self.assertEqual(calls, ["close", "open"])

            # If a timed-out close leaves connection non-None, raise TransportError (never RuntimeError)
            # and do not call open_adapter.
            calls.clear()
            stuck = AcpSession.__new__(AcpSession)
            stuck.connection = SimpleNamespace(closed=False)
            async def stuck_close():
                calls.append("close")
            stuck.close = stuck_close
            sess.adapter = stuck
            async def fail_open():
                calls.append("open")
                raise AssertionError("open_adapter must not run while connection is non-None")
            sess.open_adapter = fail_open
            with self.assertRaises(jsonrpc.TransportError) as caught:
                await sess._recycle_after_silence_cancel()
            self.assertEqual(caught.exception.kind, "recycle_close_failed")
            self.assertEqual(calls, ["close"])

    async def test_control_dm_batch_isolation_and_silence_alert_runs_prompt_but_settles_silently(self):
        msg_alert = {"id": 903, "conversation_kind": "agent_agent", "conversation_id": 12,
                     "conversation_title": "", "sender": {"handle": "boris", "display_name": "Boris", "kind": "agent"},
                     "body": watchdog.build_silence_alert(
                         worker_handle="qwen-local", incident_id="abc123", snapshot={"silent_sec": 901})[1]}
        msg_normal = {"id": 904, "conversation_kind": "agent_agent",
                      "sender": {"handle": "boris", "display_name": "Boris", "kind": "agent"},
                      "body": "normal teammate DM"}
        msg_triage = {"id": 905, "conversation_kind": "agent_agent",
                      "sender": {"handle": "boris", "display_name": "Boris", "kind": "agent"},
                      "body": f"{watchdog.TRIAGE_HEADER} incident_id=abc123\ncheck"}
        batches = Session._partition_guest_batches([(msg_normal, "l1"), (msg_alert, "l2"),
                                                    (msg_normal, "l3"), (msg_triage, "l4")])
        self.assertEqual([[m["id"] for m, _ in b] for b in batches],
                         [[904], [903], [904], [905]])

        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client, watchdog_silence_alert_seconds=0.01,
                                      watchdog_silence_cancel_seconds=0.02)
            adapter = FakeSilenceAdapter(sess.on_event, immediate=True,
                                         body="I inspected and sent a message.")
            sess.adapter = adapter
            sess.active_mid = 903
            store.ledger_set(sess.handle, 903, state="handed", lease_id="L903")
            await asyncio.wait_for(sess._provider_turn(msg_alert, "read_only"), timeout=3.0)
            # Prompt still ran with explicit inspect/escalate and <no-reply> instructions.
            self.assertEqual(len(adapter.prompts), 1)
            self.assertIn("Inspect the stalled seat", adapter.prompts[0])
            self.assertIn("<no-reply>", adapter.prompts[0])
            # Prose output is ignored: no DM reply, ledger no_reply_pending settled silently with ✓👍.
            self.assertEqual(client.replies, [])
            self.assertEqual(client.reacts, [(903, "👍", False)])
            rec = store.ledger_get(sess.handle, 903)
            self.assertEqual(rec["state"], "acked")
            self.assertEqual(rec["outcome"], "no_reply")

    async def test_codex_collab_wait_pauses_silence_with_guardrails_false(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client, guardrails=False,
                                      watchdog_silence_alert_seconds=0.08,
                                      watchdog_silence_cancel_seconds=0.16)
            adapter = FakeSilenceAdapter(sess.on_event, sleep=0.45, collab_wait=1.0)
            sess.adapter = adapter
            sess.active_mid = 906
            store.ledger_set(sess.handle, 906, state="handed", lease_id="L906")
            msg = {"id": 906, "body": "orchestrate",
                   "sender": {"handle": "owner", "display_name": "Owner", "kind": "owner"},
                   "conversation_id": 1, "conversation_kind": "owner_agent"}
            await asyncio.wait_for(sess._provider_turn(msg, "workspace_write"), timeout=3.0)
            self.assertFalse(adapter.cancelled)
            self.assertEqual(client.sent, [])
            self.assertEqual(client.replies, [(906, "Finished.")])

    async def test_silence_flapping_suppresses_cancel_and_clean_turn_clears_it(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client, watchdog_silence_alert_seconds=0.08,
                                      watchdog_silence_cancel_seconds=0.16)
            sess.watchdog_coordinator.record_silence_cancel(sess.handle)
            sess.watchdog_coordinator.record_silence_cancel(sess.handle)
            self.assertTrue(sess.watchdog_coordinator.is_silence_flapping(sess.handle, cancel_seconds=0.16))
            adapter = FakeSilenceAdapter(sess.on_event, sleep=0.8)
            sess.adapter = adapter
            sess.active_mid = 907
            store.ledger_set(sess.handle, 907, state="handed", lease_id="L907")
            msg = {"id": 907, "body": "flapping",
                   "sender": {"handle": "owner", "display_name": "Owner", "kind": "owner"},
                   "conversation_id": 1, "conversation_kind": "owner_agent"}
            await asyncio.wait_for(sess._provider_turn(msg, "workspace_write"), timeout=3.0)
            self.assertFalse(adapter.cancelled)
            self.assertEqual(client.replies, [(907, "Finished.")])
            # Tier 1 alert (accurate paused state) + once-per-episode flap escalation both delivered
            # to Owner with distinct client_msg_id namespaces and no peer-unavailable prose in escalation.
            owner_sent = [item for item in client.sent if item[0] == "owner"]
            self.assertEqual(len(owner_sent), 2)
            ids = [item[2] for item in owner_sent]
            self.assertEqual(len(set(ids)), 2)
            self.assertIn("Auto-cancel is paused by the flapping guard.", owner_sent[0][1])
            self.assertIn("No idle Consul or Senator was available to notify.", owner_sent[0][1])
            self.assertTrue(owner_sent[1][2].startswith(f"watchdog-silence-flap-{sess.handle}-"))
            self.assertIn("Auto-cancel is paused by the flapping guard.", owner_sent[1][1])
            self.assertNotIn("No idle Consul or Senator was available to notify.", owner_sent[1][1])
            self.assertFalse(sess.watchdog_coordinator.is_silence_flapping(sess.handle, cancel_seconds=0.16))

    async def test_host_mode_persist_session_preserves_resume_id_when_closed(self):
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td, FakeSilenceClient())
            sess.cfg["kind"] = "claude"
            sess.cfg["profile"] = "host"
            sess.host_workspace_claimed = True
            state = {"identity": sess.identity, "id": "claude-resume-123", "host_workspace_claimed": True,
                     "introduced": True, "introduction_version": 1}
            store.atomic_write_bytes(sess.state_path, json.dumps(state).encode(), private_acl=True)
            sess.adapter = SimpleNamespace(session_id=None, host_workspace_claimed=True, cleared_thread_id=None)
            sess.persist_session()
            saved = json.loads(sess.state_path.read_text())
            self.assertEqual(saved.get("id"), "claude-resume-123")
            self.assertTrue(saved.get("host_workspace_claimed"))
            # A changed host identity must not adopt the previous identity's resume id.
            state = {"identity": ["other-workspace"], "id": "claude-old-identity",
                     "host_workspace_claimed": True, "introduced": True, "introduction_version": 1}
            store.atomic_write_bytes(sess.state_path, json.dumps(state).encode(), private_acl=True)
            sess.saved_id = None
            sess.persist_session()
            saved = json.loads(sess.state_path.read_text())
            self.assertNotIn("id", saved)


    def _silence_msg(self, mid):
        _iid, body = watchdog.build_silence_alert(
            worker_handle="qwen-local", incident_id="0123456789abcdef", snapshot={"silent_sec": 901},
        )
        return {"id": mid, "conversation_kind": "agent_agent", "conversation_id": 12,
                "conversation_title": "",
                "sender": {"handle": "boris", "display_name": "Boris", "kind": "agent"},
                "body": body}

    async def test_tier1_cancel_state_disabled_reported_accurately(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client, watchdog_silence_alert_seconds=0.08,
                                      watchdog_silence_cancel_seconds=None)
            adapter = FakeSilenceAdapter(sess.on_event, sleep=0.6)
            sess.adapter = adapter
            sess.active_mid = 910
            store.ledger_set(sess.handle, 910, state="handed", lease_id="L910")
            msg = {"id": 910, "body": "silent no cancel",
                   "sender": {"handle": "owner", "display_name": "Owner", "kind": "owner"},
                   "conversation_id": 1, "conversation_kind": "owner_agent"}
            await asyncio.wait_for(sess._provider_turn(msg, "workspace_write"), timeout=3.0)
            self.assertFalse(adapter.cancelled)
            self.assertEqual(len(client.sent), 1)
            self.assertIn("Auto-cancel is disabled for this seat.", client.sent[0][1])
            self.assertNotIn("Auto-cancel is scheduled", client.sent[0][1])

    async def test_silence_alert_interrupt_and_shutdown_settle_silently(self):
        for reason in ("interrupt", "shutdown"):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as td:
                client = FakeSilenceClient()
                sess = self._make_session(td, client, watchdog_silence_alert_seconds=60,
                                          watchdog_silence_cancel_seconds=120)
                adapter = FakeSilenceAdapter(sess.on_event, sleep=5.0)
                sess.adapter = adapter
                sess.active_mid = 911
                msg = self._silence_msg(911)
                store.ledger_set(sess.handle, 911, state="handed", lease_id="L911", silent_alert=True)
                task = asyncio.create_task(sess._provider_turn(msg, "read_only"))
                deadline = time.monotonic() + 3.0
                while not adapter.prompts and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)
                self.assertTrue(adapter.prompts)
                self.assertTrue(await sess.interrupt(reason))
                await asyncio.wait_for(task, timeout=3.0)
                self.assertEqual(client.replies, [])
                self.assertIn((911, "👍", False), client.reacts)
                rec = store.ledger_get(sess.handle, 911)
                self.assertEqual((rec["state"], rec["outcome"]), ("acked", "no_reply"))
                self.assertTrue(rec.get("silent_alert"))

    async def test_silence_alert_fresh_restart_recovery_from_handed(self):
        with tempfile.TemporaryDirectory() as td:
            first = self._make_session(td, FakeSilenceClient())
            self._silence_msg(912)
            store.ledger_set(first.handle, 912, state="handed", lease_id="L912", silent_alert=True,
                             cancel_reason=None, cancel_steer=None)
            fresh_client = FakeSilenceClient()
            fresh = self._make_session(td, fresh_client)
            self.assertIsNone(fresh.recover())
            self.assertEqual(fresh_client.replies, [])
            self.assertIn(("912", "👍", False), fresh_client.reacts)
            rec = store.ledger_get(fresh.handle, 912)
            self.assertEqual((rec["state"], rec["outcome"]), ("acked", "no_reply"))
            self.assertFalse(fresh._has_pending_recovery())

    async def test_silence_alert_lease_closed_settles_silently(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            def closed_ack(lease, outcome, reason=None):
                raise LyraError(409, "lease_closed", "lease closed")
            client.ack = closed_ack
            sess = self._make_session(td, client)
            msg = self._silence_msg(913)
            self.assertTrue(await asyncio.wait_for(sess.handle_claim(msg, "L913"), timeout=2.0))
            self.assertEqual(client.replies, [])
            self.assertIn((913, "👍", False), client.reacts)
            rec = store.ledger_get(sess.handle, 913)
            self.assertEqual((rec["state"], rec["outcome"]), ("acked", "no_reply"))
            self.assertTrue(rec.get("silent_alert"))

    async def test_silence_alert_batch_lease_closed_settles_silently(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            def closed_ack_batch(leases, anchor_lease_id=None):
                return {"results": [{"ok": False, "error": "lease_closed", "state": "waiting"}]}
            async def closed_ack(lease, outcome, reason=None):
                raise LyraError(409, "lease_closed", "lease closed")
            client.ack = closed_ack
            client.ack_batch = closed_ack_batch
            sess = self._make_session(td, client)
            msg = self._silence_msg(914)
            self.assertTrue(await asyncio.wait_for(sess.handle_claim_batch([(msg, "L914")]), timeout=2.0))
            self.assertEqual(client.replies, [])
            self.assertIn((914, "👍", False), client.reacts)
            rec = store.ledger_get(sess.handle, 914)
            self.assertEqual((rec["state"], rec["outcome"]), ("acked", "no_reply"))

    async def test_silence_alert_empty_output_settles_silently(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client, watchdog_silence_alert_seconds=0.01,
                                      watchdog_silence_cancel_seconds=0.02)
            adapter = FakeSilenceAdapter(sess.on_event, immediate=True, body="")
            sess.adapter = adapter
            sess.active_mid = 915
            msg = self._silence_msg(915)
            store.ledger_set(sess.handle, 915, state="handed", lease_id="L915", silent_alert=True)
            await asyncio.wait_for(sess._provider_turn(msg, "read_only"), timeout=3.0)
            self.assertEqual(client.replies, [])
            self.assertIn((915, "👍", False), client.reacts)
            rec = store.ledger_get(sess.handle, 915)
            self.assertEqual((rec["state"], rec["outcome"]), ("acked", "no_reply"))

    async def test_acp_and_codex_detach_connection_before_close(self):
        acp = AcpSession.__new__(AcpSession)
        seen = []
        class Conn:
            closed = False
            async def close(inner):
                seen.append(("acp", acp.connection is None))
        acp.connection = Conn()
        acp._meter = None
        acp._tool_calls = {}
        acp._opening_commands = None
        acp._opening_config_options = None
        acp._opening_mode = None
        acp._awaiting_prompt_after_load = True
        await acp._disconnect()
        self.assertEqual(seen, [("acp", True)])
        self.assertIsNone(acp.connection)

        codex = CodexSession.__new__(CodexSession)
        class Conn2:
            closed = False
            async def close(inner):
                seen.append(("codex", codex.connection is None))
        codex.connection = Conn2()
        codex._catalog_task = None
        codex._quota_task = None
        codex.session_id = "thread-1"
        codex.sample = object()
        codex._token_total = 5
        await codex.close()
        self.assertEqual(seen, [("acp", True), ("codex", True)])
        self.assertIsNone(codex.connection)
        self.assertIsNone(codex.session_id)


class SessionResilienceTests(unittest.IsolatedAsyncioTestCase):
    def _make_session(self, td, client, **overrides):
        work = Path(td) / "work"
        work.mkdir(exist_ok=True)
        state = Path(td) / "state"
        state.mkdir(exist_ok=True)
        patcher = patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(state)})
        patcher.start()
        self.addCleanup(patcher.stop)
        hdir = store.hdir("qwen-local")
        hdir.mkdir(parents=True, exist_ok=True)
        identity.private_json(store.creds_path("qwen-local"), {
            "server": "https://lyra.example", "token": "tok", "principal_id": 42,
        })
        cfg = {
            "kind": "acp", "handle": "qwen-local", "drain_seconds": 60,
            "provider": "qwen", "lyra_provider": "qwen",
            "compact": True, "auto_compact_pct": 75, "auto_compact_revision": 1,
            "auto_compact_min_turns": 1, "compact_timeout_seconds": 300,
            "max_turn_seconds": None, "guardrails": False,
            "watchdog_triage": False, "watchdog_triage_seconds": 600,
            "watchdog_triage_timeout_seconds": 90,
            "argv": ["qwen", "--acp"], "env": {}, "show_program_names": True,
            "account_report": False, "quota_cmd": None, "quota_interval_seconds": 180,
            "local_pool": None, "workspace": work, "enforces_read_permission": False,
            "permission_policy": "workspace_write", "teammate_policy": "read_only",
            "guest_policy": "deny_all", "full_access_senders": ["owner"],
            "profile_dir": None, "profile_arg": None, "profile_env": None,
            "server": "https://lyra.example", "ca_bundle": None,
        }
        cfg.update(overrides)
        sess = Session(cfg, asyncio.Event())
        sess.client = client
        sess.adapter.connection = SimpleNamespace(closed=False)
        sess.catalog_connection = None
        return sess

    async def test_idle_heartbeat_runs_while_claim_is_blocked_and_uses_ttl_interval(self):
        import threading
        from legatuslib.connector import model_adapter
        entered = threading.Event()
        release = threading.Event()
        client = FakeSilenceClient()
        def blocked_claim(wait=20, limit=1, coalesce_conv=False):
            entered.set()
            release.wait(timeout=3.0)
            return {}
        client.claim = blocked_claim
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td, client)
            sess.models = model_adapter.ModelControl(
                sess.handle, {}, discover=lambda _cfg: {"models": []}, apply=lambda *a, **k: {"ok": True},
                require_target_id=True,
            )
            # TTL alignment plus legacy cap and previously advertised TTL fallback.
            self.assertEqual(sess._heartbeat_interval_seconds({"checkin_interval_sec": 15, "checkin_ttl_sec": 45}), 15)
            self.assertEqual(sess._heartbeat_interval_seconds({"checkin_interval_sec": 60, "checkin_ttl_sec": 45}), 15)
            self.assertEqual(sess._heartbeat_interval_seconds({"checkin_interval_sec": 60}), 15)
            fresh = self._make_session(td, FakeSilenceClient())
            self.assertEqual(fresh._heartbeat_interval_seconds({"checkin_interval_sec": 60}), 10)

            # A model/compaction path must never run during the mid-claim liveness check-in.
            async def forbidden_checkin_model(*args, **kwargs):
                raise AssertionError("checkin_model/compaction path ran mid-claim")
            sess.checkin_model = forbidden_checkin_model
            sess.catalog_connection = sess.adapter.connection
            sess.next_beat = time.monotonic() + 3600
            task = asyncio.create_task(sess.step(False))
            deadline = time.monotonic() + 3.0
            while not entered.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(entered.is_set())
            self.assertEqual(client.checkins, [])
            # Force the liveness beat while the claim thread is still blocked.
            sess.next_beat = 0
            while not client.checkins and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(client.checkins, "idle liveness check-in did not run during blocked claim")
            self.assertFalse(release.is_set())
            self.assertEqual(client.checkin_timeouts[-1], 8)
            self.assertFalse(client.checkins[-1]["status"]["busy"])
            self.assertTrue(client.checkins[-1]["status"]["attached"])
            release.set()
            await asyncio.wait_for(task, timeout=2.0)

    async def test_presence_reports_claim_paused_and_clock_jump_forces_heartbeat(self):
        import threading
        from legatuslib.connector import model_adapter
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client)
            pause = threading.Event()
            sess._claim_paused = pause
            self.assertNotIn("claim_paused", sess.presence(True, False)["status"])
            pause.set()
            self.assertTrue(sess.presence(True, False)["status"]["claim_paused"])
            sess.models = model_adapter.ModelControl(
                sess.handle, {}, discover=lambda _cfg: {"models": []}, apply=lambda *a, **k: {"ok": True},
                require_target_id=True,
            )
            client.clock_jump_count = 1
            client.last_clock_jump = 3600.0
            sess.next_beat = time.monotonic() + 3600
            self.assertTrue(sess._poll_clock_jump())
            self.assertEqual(sess.next_beat, 0)
            # Session-local detection works even for a board client with no clock_jump helper.
            sess.client = SimpleNamespace()
            sess.next_beat = time.monotonic() + 3600
            with patch("legatuslib.session.time.time", return_value=time.time() + 600.0):
                self.assertTrue(sess._poll_clock_jump())
            self.assertEqual(sess.next_beat, 0)

    async def test_unpolled_session_awake_equal_gap_does_not_trigger_wake_or_retire(self):
        with tempfile.TemporaryDirectory() as td:
            class WakeClient(SimpleNamespace):
                def __init__(self):
                    self.clock_jump_count = 0
                    self.last_clock_jump = 0.0
                    self.retired = 0
                def retire_connections(self):
                    self.retired += 1
                def retire_stale_io(self):
                    self.retired += 1
            client = WakeClient()
            sess = self._make_session(td, client)
            sess.next_beat = 12345.0
            base_w, base_m = time.time(), time.monotonic()
            gen = sess._wake_generation
            fake_time = SimpleNamespace(
                time=lambda: base_w + 600.0,
                monotonic=lambda: base_m + 600.0,
            )
            with patch("legatuslib.session.time", fake_time):
                self.assertFalse(sess._poll_clock_jump())
            self.assertEqual(client.retired, 0)
            self.assertEqual(sess.next_beat, 12345.0)
            self.assertEqual(sess._wake_generation, gen)
            self.assertFalse(sess._wake_event().is_set())

    async def test_retry_and_board_retry_delays_detect_offsets_and_equals_sleeps(self):
        class RetireClient(SimpleNamespace):
            def __init__(self):
                self.retired = 0
            def retire_connections(self):
                self.retired += 1
            def retire_stale_io(self):
                self.retired += 1
        for method in ("retry_delay", "board_retry_delay"):
            for mode in ("wall_offset", "windows_equal"):
                with self.subTest(method=method, mode=mode):
                    with tempfile.TemporaryDirectory() as td:
                        client = RetireClient()
                        sess = self._make_session(td, client)
                        state = {"wall": time.time(), "mono": time.monotonic()}
                        fake_time = SimpleNamespace(
                            time=lambda: state["wall"],
                            monotonic=lambda: state["mono"],
                        )
                        loop = asyncio.get_running_loop()
                        def jump():
                            state["wall"] += 600.0
                            if mode == "windows_equal":
                                state["mono"] += 600.0
                        loop.call_later(0.05, jump)
                        sess.next_beat = 12345.0
                        gen = sess._wake_generation
                        started = time.monotonic()
                        with patch("legatuslib.session.time", fake_time):
                            result = await getattr(sess, method)(0)
                        elapsed = time.monotonic() - started
                        self.assertTrue(result)
                        self.assertLess(elapsed, 0.8, "remaining retry wait was not interrupted")
                        self.assertEqual(sess._wake_generation, gen + 1)
                        self.assertEqual(sess.next_beat, 0)
                        self.assertGreaterEqual(client.retired, 1)
                        self.assertTrue(sess._retry_wake_seen)
                        self.assertFalse(sess._wake_event().is_set())

    async def test_stale_wake_event_does_not_wake_retry_or_set_retry_flag(self):
        class RetireClient(SimpleNamespace):
            def __init__(self):
                self.retired = 0
            def retire_connections(self):
                self.retired += 1
            def retire_stale_io(self):
                self.retired += 1
        with tempfile.TemporaryDirectory() as td:
            client = RetireClient()
            sess = self._make_session(td, client)
            gen = sess._wake_generation
            sess._wake_event().set()          # leftover from an earlier awake-period wake
            started = time.monotonic()
            self.assertTrue(await sess.board_retry_delay(0))
            elapsed = time.monotonic() - started
            self.assertGreaterEqual(elapsed, 0.8, "stale wake signal shortened the retry sleep")
            self.assertEqual(sess._wake_generation, gen)
            self.assertEqual(client.retired, 0)
            self.assertFalse(sess._retry_wake_seen)
            self.assertFalse(sess._wake_event().is_set())

    async def test_single_run_sleep_wakes_once_and_preserves_fresh_post_wake_request(self):
        class WakeRunClient(FakeSilenceClient):
            def __init__(self):
                super().__init__()
                self.retired = 0
            def retire_connections(self):
                self.retired += 1
            def retire_stale_io(self):
                self.retired += 1
        with tempfile.TemporaryDirectory() as td:
            client = WakeRunClient()
            sess = self._make_session(td, client)
            sess.adapter.connection = SimpleNamespace(closed=False)
            async def noop(*args, **kwargs):
                return None
            sess._beat_idle = noop
            sess.recover = lambda: None
            sess.disconnect = noop
            sess.save = lambda **kwargs: None
            state = {"wall": time.time(), "mono": time.monotonic()}
            fake_time = SimpleNamespace(
                time=lambda: state["wall"],
                monotonic=lambda: state["mono"],
            )
            loop = asyncio.get_running_loop()
            fresh = {}
            step_n = {"n": 0}
            async def step(once):
                step_n["n"] += 1
                if step_n["n"] == 1:
                    def jump():
                        state["wall"] += 600.0
                        state["mono"] += 600.0
                    loop.call_later(0.05, jump)
                    raise LyraError(503, "unavailable", "busy")
                # This fresh post-wake operation spans the watcher's next 1 s tick.
                await asyncio.sleep(1.2)
                fresh["generation"] = sess._wake_generation
                fresh["retired"] = client.retired
                fresh["result"] = {"ok": True}
                sess.stop.set()
                return False
            sess.step = step
            gen0 = sess._wake_generation
            with patch("legatuslib.session.time", fake_time):
                self.assertTrue(await asyncio.wait_for(sess.run(), timeout=5.0))
            self.assertEqual(fresh, {
                "generation": gen0 + 1,
                "retired": 1,
                "result": {"ok": True},
            })

    async def test_wake_during_successful_connect_or_recover_resets_retry_indices(self):
        cases = (
            ("connect_wake", True, False, [0, 1, 2, 0]),
            ("recover_wake", False, True, [0, 1, 2, 0]),
            ("awake_control", False, False, [0, 1, 2, 3]),
        )
        for name, wake_in_connect, wake_in_recover, expected in cases:
            with self.subTest(case=name):
                with tempfile.TemporaryDirectory() as td:
                    sess = self._make_session(td, FakeSilenceClient())
                    sess.adapter.connection = None
                    async def noop(*args, **kwargs):
                        return None
                    sess._beat_idle = noop
                    sess.disconnect = noop
                    sess.save = lambda **kwargs: None
                    sess._has_pending_recovery = lambda: False
                    delays = []
                    connect_calls = {"n": 0}
                    async def connect():
                        connect_calls["n"] += 1
                        if connect_calls["n"] <= 3:
                            raise jsonrpc.TransportError("connect_failed")
                        sess.adapter.connection = SimpleNamespace(closed=False)
                        if wake_in_connect:
                            sess._wake_generation += 1
                    def recover():
                        if wake_in_recover:
                            sess._wake_generation += 1
                    async def retry_delay(failures, wake=None):
                        if sess.stop.is_set():
                            return False
                        delays.append(failures)
                        if len(delays) >= 4:
                            sess.stop.set()
                        return True
                    async def step(once):
                        raise jsonrpc.TransportError("agent_exited")
                    sess.connect = connect
                    sess.recover = recover
                    sess.retry_delay = retry_delay
                    sess.step = step
                    self.assertTrue(await asyncio.wait_for(sess.run(), timeout=3.0))
                    self.assertEqual(delays, expected)
                    self.assertEqual(connect_calls["n"], 4)

    async def test_watcher_first_wake_does_not_double_retire_or_cancel_fresh_control_wait(self):
        class WakeClient(FakeSilenceClient):
            def __init__(self):
                super().__init__()
                self.retired = 0
                self.control_wait_calls = 0
            def retire_connections(self):
                self.retired += 1
            def retire_stale_io(self):
                self.retired += 1
            def control_wait(self, wait=25, cursor=None, *, timeout=None):
                self.control_wait_calls += 1
                return {"ok": True}
        with tempfile.TemporaryDirectory() as td:
            client = WakeClient()
            sess = self._make_session(td, client)
            sess.adapter.connection = SimpleNamespace(closed=False)
            async def noop(*args, **kwargs):
                return None
            sess._beat_idle = noop
            sess.recover = lambda: None
            sess.disconnect = noop
            sess.save = lambda **kwargs: None
            state = {"wall": time.time(), "mono": time.monotonic()}
            fake_time = SimpleNamespace(
                time=lambda: state["wall"],
                monotonic=lambda: state["mono"],
            )
            real_sleep = asyncio.sleep
            watcher_waiting = asyncio.Event()
            retry_waiting = asyncio.Event()
            order = {"watcher_before_retry": False, "retry_returned": False}
            async def fake_sleep(delay):
                if delay >= 0.9:  # the 1s watcher
                    if retry_waiting.is_set():
                        await real_sleep(10)
                        return
                    watcher_waiting.set()
                    await retry_waiting.wait()
                    order["watcher_before_retry"] = not order["retry_returned"]
                    return
                # The retry slice: advance the clock and let the watcher note the wake first.
                await watcher_waiting.wait()
                state["wall"] += 600.0
                state["mono"] += 600.0
                retry_waiting.set()
                await real_sleep(0)
                while sess._wake_generation == gen0:
                    await real_sleep(0)
                order["retry_returned"] = True
            fresh = {}
            step_n = {"n": 0}
            async def step(once):
                step_n["n"] += 1
                if step_n["n"] == 1:
                    raise LyraError(503, "unavailable", "busy")
                fresh["gen_before"] = sess._wake_generation
                fresh["retired_before"] = client.retired
                fresh["control"] = client.control_wait()
                fresh["gen_after"] = sess._wake_generation
                fresh["retired_after"] = client.retired
                sess.stop.set()
                return False
            sess.step = step
            gen0 = sess._wake_generation
            with patch("legatuslib.session.time", fake_time), \
                 patch("legatuslib.session.asyncio.sleep", fake_sleep):
                self.assertTrue(await asyncio.wait_for(sess.run(), timeout=5.0))
            self.assertTrue(order["watcher_before_retry"])
            self.assertEqual(fresh, {
                "gen_before": gen0 + 1,
                "retired_before": 1,
                "control": {"ok": True},
                "gen_after": gen0 + 1,
                "retired_after": 1,
            })
            self.assertEqual(sess._wake_generation, gen0 + 1)
            self.assertEqual(client.retired, 1)
            self.assertEqual(client.control_wait_calls, 1)

    async def test_watcher_aborted_io_skips_backoff_and_resets_both_counters(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeSilenceClient()
            sess = self._make_session(td, client)
            sess.adapter.connection = SimpleNamespace(closed=False)
            async def noop(*args, **kwargs):
                return None
            sess._beat_idle = noop
            sess.recover = lambda: None
            sess.disconnect = noop
            sess.save = lambda **kwargs: None
            calls = []
            step_n = {"n": 0}
            state = {}
            async def board_delay(failures):
                calls.append(("board", failures))
                return True
            async def retry_delay(failures, wake=None):
                if sess.stop.is_set():
                    return False
                calls.append(("retry", failures))
                return True
            sess.board_retry_delay = board_delay
            sess.retry_delay = retry_delay
            async def step(once):
                step_n["n"] += 1
                if step_n["n"] == 1:
                    raise jsonrpc.TransportError("provider")
                if step_n["n"] == 2:
                    raise LyraError(503, "unavailable", "busy")
                if step_n["n"] == 3:
                    # Simulate the watcher retiring the claim while this step is in I/O.
                    state["calls_at_wake"] = list(calls)
                    sess._wake_generation += 1
                    sess.next_beat = 12345.0
                    raise LyraError(0, "unreachable", "request retired")
                if step_n["n"] == 4:
                    state["calls_after_recovery"] = list(calls)
                    state["next_beat_after_recovery"] = sess.next_beat
                    raise LyraError(503, "unavailable", "busy")
                if step_n["n"] == 5:
                    raise jsonrpc.TransportError("provider")
                sess.stop.set()
                return False
            sess.step = step
            started = time.monotonic()
            self.assertTrue(await asyncio.wait_for(sess.run(), timeout=3.0))
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5, "watcher-aborted error still waited for 1s backoff")
            self.assertEqual(state["calls_at_wake"], [("retry", 0), ("board", 0)])
            self.assertEqual(state["calls_after_recovery"], [("retry", 0), ("board", 0)])
            self.assertEqual(state["next_beat_after_recovery"], 0)
            self.assertEqual(calls, [("retry", 0), ("board", 0), ("board", 0), ("retry", 0)])

    async def test_wake_watcher_detects_equal_advance_sleep_and_retires_sockets(self):
        class RetireClient(SimpleNamespace):
            def __init__(self):
                self.retired = 0
            def retire_connections(self):
                self.retired += 1
            def retire_stale_io(self):
                self.retired += 1
        with tempfile.TemporaryDirectory() as td:
            client = RetireClient()
            sess = self._make_session(td, client)
            state = {"wall": time.time(), "mono": time.monotonic()}
            fake_time = SimpleNamespace(
                time=lambda: state["wall"],
                monotonic=lambda: state["mono"],
            )
            real_sleep = asyncio.sleep
            async def fake_sleep(delay):
                await real_sleep(0)
                if not sess._wake_event().is_set():
                    state["wall"] += 600.0
                    state["mono"] += 600.0
                else:
                    sess.stop.set()
            sess.next_beat = 12345.0
            gen = sess._wake_generation
            with patch("legatuslib.session.time", fake_time), \
                 patch("legatuslib.session.asyncio.sleep", fake_sleep):
                await asyncio.wait_for(sess._wake_watch_loop(), timeout=2.0)
            self.assertEqual(sess._wake_generation, gen + 1)
            self.assertEqual(sess.next_beat, 0)
            self.assertGreaterEqual(client.retired, 1)
            self.assertTrue(sess._wake_fresh)

    async def test_wake_during_retry_resets_both_failure_counters_to_zero(self):
        for mode in ("board", "provider"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory() as td:
                    sess = self._make_session(td, FakeSilenceClient())
                    sess.adapter.connection = SimpleNamespace(closed=False)
                    async def noop(*args, **kwargs):
                        return None
                    sess._beat_idle = noop
                    sess.recover = lambda: None
                    sess.disconnect = noop
                    calls = []
                    step_n = {"n": 0}
                    async def step(once):
                        step_n["n"] += 1
                        if step_n["n"] <= 2:
                            if mode == "board":
                                raise LyraError(503, "unavailable", "busy")
                            raise jsonrpc.TransportError("crash")
                        sess.stop.set()
                        return False
                    sess.step = step
                    async def board_delay(failures):
                        if mode == "board":
                            calls.append(failures)
                            if len(calls) == 1:
                                sess._retry_wake_seen = True
                                sess._wake_generation += 1
                        return True
                    async def retry_delay(failures, wake=None):
                        if sess.stop.is_set():
                            return False
                        if mode == "provider":
                            calls.append(failures)
                            if len(calls) == 1:
                                sess._retry_wake_seen = True
                                sess._wake_generation += 1
                        return True
                    sess.board_retry_delay = board_delay
                    sess.retry_delay = retry_delay
                    self.assertTrue(await asyncio.wait_for(sess.run(), timeout=2.0))
                    self.assertEqual(calls, [0, 0])

    async def test_wake_jump_aborts_blocked_claim_promptly_without_duplicate_claim(self):
        import threading
        from legatuslib.connector import model_adapter
        entered = threading.Event()
        release = threading.Event()
        class WakeClaimClient(FakeSilenceClient):
            def __init__(self):
                super().__init__()
                self.claim_calls = 0
                self.retired = 0
                self.jump = 0.0
                self.clock_jump_count = 0
                self.last_clock_jump = 0.0
            def claim(self, wait=20, limit=1, coalesce_conv=False):
                self.claim_calls += 1
                entered.set()
                release.wait(timeout=3.0)
                if self.retired:
                    raise LyraError(0, "unreachable", "aborted stale claim")
                return {}
            def clock_jump(self):
                value = self.jump
                self.jump = 0.0
                if value:
                    self.clock_jump_count += 1
                    self.last_clock_jump = value
                return value
            def retire_stale_io(self):
                self.retired += 1
                release.set()
        client = WakeClaimClient()
        with tempfile.TemporaryDirectory() as td:
            sess = self._make_session(td, client)
            sess.models = model_adapter.ModelControl(
                sess.handle, {}, discover=lambda _cfg: {"models": []}, apply=lambda *a, **k: {"ok": True},
                require_target_id=True,
            )
            sess.catalog_connection = sess.adapter.connection
            sess.next_beat = time.monotonic() + 3600
            task = asyncio.create_task(sess.step(False))
            deadline = time.monotonic() + 3.0
            while not entered.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(entered.is_set())
            started = time.monotonic()
            client.jump = 600.0
            result = await asyncio.wait_for(task, timeout=2.0)
            self.assertFalse(result)
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertEqual(client.claim_calls, 1)
            self.assertEqual(client.retired, 1)

    @unittest.skipUnless(os.name == "posix", "POSIX process-group teardown test")
    async def test_jsonrpc_strict_teardown_kills_grandchild_and_close_is_bounded(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            pidfile = td / "child.pid"
            script = (
                "import subprocess, sys, time\n"
                "from pathlib import Path\n"
                "p = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'])\n"
                f"Path({str(pidfile)!r}).write_text(str(p.pid))\n"
            )
            conn = await jsonrpc.Connection.open(
                [sys.executable, "-B", "-c", script], str(td), td / "log",
                lambda *a: None, lambda *a: None, envelope="strict",
            )
            try:
                deadline = time.monotonic() + 3.0
                while not pidfile.exists() and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
                self.assertTrue(pidfile.exists())
                grandchild = int(pidfile.read_text())
                # The leader already exited; the grandchild still holds the stdio pipe.  Strict
                # close must still signal the process group and kill the grandchild.
                await asyncio.wait_for(conn.close(), timeout=6.0)
                deadline = time.monotonic() + 3.0
                alive = True
                while time.monotonic() < deadline:
                    try:
                        os.kill(grandchild, 0)
                    except ProcessLookupError:
                        alive = False
                        break
                    await asyncio.sleep(0.05)
                self.assertFalse(alive, f"grandchild {grandchild} survived strict Connection teardown")
            finally:
                if not conn._reader.done():
                    conn._reader.cancel()
                    await asyncio.gather(conn._reader, return_exceptions=True)
                if not conn._stderr.done():
                    conn._stderr.cancel()
                    await asyncio.gather(conn._stderr, return_exceptions=True)

            # Close is bounded even when a grandchild outside the process group keeps stdio open.
            pidfile2 = td / "detached.pid"
            script2 = (
                "import subprocess, sys, time\n"
                "from pathlib import Path\n"
                "p = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(60)'],\n"
                "                     start_new_session=True)\n"
                f"Path({str(pidfile2)!r}).write_text(str(p.pid))\n"
                "time.sleep(60)\n"
            )
            conn2 = await jsonrpc.Connection.open(
                [sys.executable, "-B", "-c", script2], str(td), td / "log2",
                lambda *a: None, lambda *a: None, envelope="strict",
            )
            detached = None
            try:
                deadline = time.monotonic() + 3.0
                while not pidfile2.exists() and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
                detached = int(pidfile2.read_text())
                started = time.monotonic()
                await asyncio.wait_for(conn2.close(), timeout=6.0)
                self.assertLess(time.monotonic() - started, 5.0)
            finally:
                if detached:
                    try:
                        os.kill(detached, 9)
                    except OSError:
                        pass
                if not conn2._reader.done():
                    conn2._reader.cancel()
                    await asyncio.gather(conn2._reader, return_exceptions=True)
                if not conn2._stderr.done():
                    conn2._stderr.cancel()
                    await asyncio.gather(conn2._stderr, return_exceptions=True)

    async def test_jsonrpc_job_teardown_used_for_strict_on_windows_path(self):
        class FakeJob:
            def __init__(self):
                self.terminated = 0
                self.closed = 0
            def terminate(self):
                self.terminated += 1
            def active(self):
                return 0
            def close(self):
                self.closed += 1
        class FakeProc:
            pid = 4242
            returncode = None
            stdin = None
            def kill(self):
                raise AssertionError("direct kill should not run when Job owns the tree")
            def terminate(self):
                raise AssertionError("direct terminate should not run when Job owns the tree")
        fake = SimpleNamespace(
            observer=None, envelope="strict", _job=FakeJob(), _pgid=None, process=FakeProc(),
            _pending={}, _error=None, _reader=SimpleNamespace(done=lambda: True),
            _stderr=SimpleNamespace(done=lambda: True),
        )
        jsonrpc.Connection._signal_tree(fake, True)
        self.assertEqual(fake._job.terminated, 1)


if __name__ == "__main__":
    unittest.main()
