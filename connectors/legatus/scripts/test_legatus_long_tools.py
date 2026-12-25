"""Task #487: a tool that runs for a long time is not a silent provider, and a truly silent provider still is."""
import asyncio
import contextlib
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from legatuslib import config, guardrails, watchdog
from legatuslib.acp import AcpSession
from legatuslib.claude import ClaudeSession
from legatuslib.codex import CodexSession
from legatuslib.connector import store
from legatuslib.events import normalize
from legatuslib.openai_local import OpenAILocalSession
import test_legatus as acp_fixture
import test_legatus_openai_local as local_fixture
import test_legatus_silence as silence_fixture

LIMIT = guardrails.DEFAULT_TOOL_SILENCE_SECONDS
OWNER = {"handle": "owner", "display_name": "Owner", "kind": "owner"}


# === What each provider really sends ===

class Acp:
    module = "legatuslib.acp"

    def __init__(self, work, on_event):
        self.adapter = AcpSession(work, on_event, policy="read_only")
        self.adapter.session_id = "s"
        self.begin()

    def begin(self):
        ad = self.adapter
        ad.tools.clear()
        ad._active, ad._chunks, ad.last_update = True, [], self.now()

    def now(self):
        from legatuslib import acp
        return acp.time.monotonic()

    def update(self, **fields):
        self.adapter._notification("session/update", {"sessionId": "s", "update": fields})

    def start(self, ident, command="python train.py"):
        self.update(sessionUpdate="tool_call", toolCallId=ident, title="Run", kind="execute", status="pending",
                    rawInput={"command": command})

    def output(self, ident):
        self.update(sessionUpdate="tool_call_update", toolCallId=ident, status="in_progress",
                    content=[{"type": "content", "content": {"type": "text", "text": "epoch 1"}}])

    def end(self, ident, ok=True):
        self.update(sessionUpdate="tool_call_update", toolCallId=ident, status="completed" if ok else "failed")

    def say(self):
        self.update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "ok"})

    def deny(self, ident):
        self.start(ident)
        self.adapter._request("session/request_permission", {
            "sessionId": "s", "toolCall": {"toolCallId": ident, "kind": "execute"},
            "options": [{"kind": "allow_once", "optionId": "a"}, {"kind": "reject_once", "optionId": "r"}]})


class Claude:
    module = "legatuslib.claude"

    def __init__(self, work, on_event):
        self.adapter = ClaudeSession(work, on_event)
        self.conn = self.adapter.connection = MagicMock(closed=False, connection_identity=None, unknown_frames=0)
        self.begin()

    def begin(self):
        if self.adapter.operation:
            self.adapter._end()
        self.adapter._begin("prompt")

    def frame(self, kind, block, parent=None):
        self.adapter._on_frame(self.conn, {"type": kind, "parent_tool_use_id": parent, "message": {"content": [block]}})

    def start(self, ident, command="python train.py", name="Bash", parent=None, kind="tool_use"):
        self.frame("assistant", {"type": kind, "id": ident, "name": name, "input": {"command": command}}, parent)

    def output(self, ident):
        self.adapter._on_frame(self.conn, {"type": "tool_progress", "tool_use_id": ident, "elapsed_time_seconds": 30})

    def end(self, ident, ok=True, parent=None):
        self.frame("user", {"type": "tool_result", "tool_use_id": ident, "is_error": not ok}, parent)

    def say(self):
        self.frame("assistant", {"type": "text", "text": "ok"})

    def deny(self, ident):
        self.start(ident)
        event = {"kind": "approval.decided", "id": ident, "denied": True}
        self.adapter.tools.on_event(event)
        self.adapter.on_event(event)


class Codex:
    module = "legatuslib.codex"

    def __init__(self, work, on_event):
        self.adapter = CodexSession(work, on_event)
        self.adapter.thought = None
        self.adapter.connection, self.adapter.session_id = MagicMock(closed=False), "thr"
        self.begin()

    def begin(self):
        if self.adapter.operation:
            self.adapter._end()
        self.adapter._begin("prompt")
        self.note("turn/started", turn={"id": "t1"})

    def note(self, method, **params):
        self.adapter.notify(method, {"threadId": "thr", "turnId": "t1", **params})

    def start(self, ident, command="python train.py", kind="commandExecution", **fields):
        self.note("item/started", item={"id": ident, "type": kind, "command": command, **fields})

    def output(self, ident):
        self.note("item/commandExecution/outputDelta", itemId=ident, delta="epoch 1")

    def end(self, ident, ok=True, kind="commandExecution", **fields):
        self.note("item/completed", item={"id": ident, "type": kind, "status": "completed" if ok else "failed", **fields})

    def say(self):
        self.note("item/started", item={"id": "m", "type": "agentMessage"})

    def deny(self, ident):
        self.start(ident)
        self.adapter.approval("item/commandExecution/requestApproval", {"turnId": "t1", "threadId": "thr", "itemId": ident})


class Local:
    module = "legatuslib.openai_local"

    def __init__(self, work, on_event):
        self.adapter = OpenAILocalSession(work, on_event, base_url="http://127.0.0.1:9", history_path=Path(work) / "h.json",
                                          protected_dirs=())
        self.begin()

    def begin(self):
        ad = self.adapter
        ad.tools.clear()
        ad.operation = "prompt"
        self.touch()

    def touch(self):
        from legatuslib import openai_local
        self.adapter.last_update = openai_local.time.monotonic()

    def start(self, ident, command="python train.py"):
        self.touch()
        self.adapter._emit_normalized({"sessionUpdate": "tool_call", "toolCallId": ident, "kind": "execute",
                                       "rawInput": {"command": command}})

    def end(self, ident, ok=True):
        self.touch()
        self.adapter._emit_normalized({"sessionUpdate": "tool_call_update", "toolCallId": ident, "kind": "execute",
                                       "status": "completed" if ok else "failed"})

    def output(self, ident):
        self.touch()

    def say(self):
        self.touch()

    def deny(self, ident):
        self.start(ident)
        self.end(ident, ok=False)


def every(*kinds):
    """Run a test once for each adapter, on a running loop."""
    def wrap(test):
        async def run(self):
            for kind in kinds:
                with self.subTest(adapter=kind.__name__), self.seat(kind) as seat:
                    test(self, seat)
        return run
    return wrap


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    """All four adapters, with a pretend clock and both guards listening."""

    @contextlib.contextmanager
    def seat(self, kind):
        with tempfile.TemporaryDirectory() as td:
            clock = silence_fixture.FakeClock()
            guard, turn = guardrails.SilenceGuard(clock=clock), guardrails.TurnGuardrail(clock=clock)
            with patch(kind.module + ".time", SimpleNamespace(monotonic=clock, time=time.time, sleep=time.sleep)):
                seat = kind(td, lambda e: (seat.guard.on_event(e), seat.turn.on_event(e)) if hasattr(seat, "guard") else None)
                seat.clock, seat.guard, seat.turn = clock, guard, turn
                try:
                    yield seat
                finally:
                    getattr(seat.adapter, "_end", lambda: None)()

    def wait(self, seat, seconds, step=10):
        """What happens in `seconds` without a provider event: [(seconds since the last one, what)]."""
        seen, stalled = [], seat.adapter.stalled
        for _ in range(0, seconds, step):
            seat.clock.advance(step)
            silent = seat.clock() - seat.adapter.last_update
            action = seat.guard.check(silent_sec=silent, elapsed_sec=0)
            if action:
                seen.append((silent, action))
            idle_slot = {"runtime_status": "ready", "slots_busy": 0}
            trip = seat.turn.check(acp_silent_sec=silent, local_pool_info=idle_slot, local_sampled_at=seat.clock())
            if trip:
                seen.append((silent, trip))
                seat.turn.triggered_reason = None
                seat.turn._reset_stall()
            if seat.adapter.stalled != stalled:
                stalled = not stalled
                seen.append((silent, "stalled" if stalled else "fresh"))
        return [(int(s), a) for s, a in seen if a != "watchdog_stall"], [int(s) for s, a in seen if a == "watchdog_stall"]

    @every(Acp, Claude, Codex, Local)
    def test_long_tool_then_real_silence(self, seat):
        seat.start("a")
        self.assertEqual(self.wait(seat, 40 * 60), ([], []))
        seat.end("a")
        self.assertFalse(seat.adapter.stalled)
        # Nothing runs any more: every limit counts in full from here.
        other, slot = self.wait(seat, 40 * 60)
        self.assertEqual(other, [(600, "stalled"), (900, "alert"), (1800, "cancel")])
        self.assertEqual(slot[0], 330)

    @every(Acp, Claude, Codex, Local)
    def test_silent_from_the_start(self, seat):
        seat.say()
        other, slot = self.wait(seat, 40 * 60)
        self.assertEqual(other, [(600, "stalled"), (900, "alert"), (1800, "cancel")])
        self.assertEqual(slot[0], 330)

    @every(Acp, Claude, Codex, Local)
    def test_output_and_a_second_tool_in_parallel(self, seat):
        seat.start("a")
        seat.start("b", "pytest")
        self.assertEqual(self.wait(seat, 20 * 60), ([], []))
        seat.output("a")
        self.assertEqual(self.wait(seat, 20 * 60), ([], []))
        seat.end("b", ok=False)
        self.assertEqual(self.wait(seat, 20 * 60), ([], []))
        seat.end("a")
        self.assertEqual(self.wait(seat, 10 * 60)[0], [(600, "stalled")])

    @every(Acp, Claude, Codex, Local)
    def test_lost_end_of_a_tool(self, seat):
        seat.start("a")
        other, slot = self.wait(seat, LIMIT + 40 * 60)
        self.assertEqual(other, [(LIMIT + 600, "stalled"), (LIMIT + 900, "alert"), (LIMIT + 1800, "cancel")])
        self.assertEqual(slot[0], LIMIT + 330)
        # The next turn starts with no tools.
        seat.begin()
        seat.guard, seat.turn = guardrails.SilenceGuard(clock=seat.clock), guardrails.TurnGuardrail(clock=seat.clock)
        self.assertEqual(self.wait(seat, 40 * 60)[0], [(600, "stalled"), (900, "alert"), (1800, "cancel")])

    @every(Acp, Claude, Codex, Local)
    def test_own_limit(self, seat):
        for limit, first in ((300, 900), (None, None)):
            seat.adapter.tools.limit = seat.guard.tools.limit = seat.turn.tool_silence_seconds = limit
            seat.start("a")
            seen = self.wait(seat, 6 * 3600 if limit is None else 3600, step=30)
            self.assertEqual(seen[0][:1], [] if first is None else [(first, "stalled")])

    @every(Acp, Claude, Codex, Local)
    def test_denied_tool_does_not_run(self, seat):
        seat.deny("a")
        self.assertIsNone(seat.adapter.tools.running_seconds())
        self.assertEqual(self.wait(seat, 40 * 60)[0], [(600, "stalled"), (900, "alert"), (1800, "cancel")])

    @every(Claude, Codex)
    def test_steps_that_run_at_the_provider_explain_no_silence(self, seat):
        hung = [(600, "stalled"), (900, "alert"), (1800, "cancel")]
        if isinstance(seat, Codex):
            for kind in ("webSearch", "imageGeneration"):
                seat.start(kind, kind=kind)
        elif isinstance(seat, Claude):
            seat.start("search", name="web_search", kind="server_tool_use")
            seat.start("sub", name="Task")
        self.assertIsNone(seat.adapter.tools.running_seconds())
        self.assertEqual(self.wait(seat, 40 * 60)[0], hung)

    @every(Claude)
    def test_claude_sub_agent_is_judged_by_its_own_tools(self, seat):
        seat.start("sub", name="Agent")
        seat.start("child", parent="sub")
        self.assertEqual(self.wait(seat, 40 * 60), ([], []))
        seat.end("child", parent="sub")
        self.assertEqual(self.wait(seat, 40 * 60)[0], [(600, "stalled"), (900, "alert"), (1800, "cancel")])

    @every(Codex)
    def test_codex_waits_for_sub_agents_without_a_limit(self, seat):
        seat.start("w", kind="collabAgentToolCall", tool="wait")
        self.assertEqual(self.wait(seat, LIMIT + 3 * 3600, step=60), ([], []))
        seat.end("w", kind="collabAgentToolCall", tool="wait")
        self.assertEqual(self.wait(seat, 15 * 60)[0], [(600, "stalled"), (900, "alert")])

    @every(Claude, Codex)
    def test_tool_start_after_the_end_of_a_turn(self, seat):
        seat.adapter._end()
        seat.start("late")
        seat.adapter._begin("prompt")
        self.assertEqual(seat.adapter.tools.tags(), [])


class LocalToolCallTests(local_fixture._EnvFixture, unittest.TestCase):
    def test_a_real_turn_marks_its_command_as_running(self):
        """The tool runs in a thread, so the seat can be asked at any time."""
        events, seen = [], []
        adapter = self.make_adapter(events, policy="allow_all")

        def slow(name, args, **kwargs):
            adapter.last_update -= 1500
            seen.append((adapter.stalled, adapter.tools.running_seconds() is not None))
            adapter.tools.limit = 600
            seen.append(adapter.stalled)
            return True, "done"

        async def run():
            await adapter.open([], log_path=None)
            try:
                self.server.push({"tool_calls": [{"id": "c1", "name": "run_command", "arguments": {"command": "python train.py"}}]})
                self.server.push({"content": "Trained."})
                with patch("legatuslib.openai_local.local_tools.execute_tool", side_effect=slow):
                    return await adapter.prompt("Train")
            finally:
                await adapter.close()

        self.assertEqual(asyncio.run(run())["stopReason"], "end_turn")
        self.assertEqual(seen, [(False, True), True])
        self.assertIsNone(adapter.tools.running_seconds())

    def test_a_stopped_command_does_not_run_on_in_the_next_turn(self):
        events, seen = [], []
        adapter = self.make_adapter(events, policy="allow_all")

        def stopped(name, args, **kwargs):
            seen.append(adapter.tools.tags())
            adapter._stop_event.set()
            return False, ""

        async def run():
            await adapter.open([], log_path=None)
            try:
                self.server.push({"tool_calls": [{"id": "c1", "name": "run_command", "arguments": {"command": "python train.py"}}]})
                with patch("legatuslib.openai_local.local_tools.execute_tool", side_effect=stopped):
                    return await adapter.prompt("Train")
            finally:
                await adapter.close()

        self.assertEqual(asyncio.run(run())["stopReason"], "cancelled")
        self.assertNotIn("tool.finished", [e["kind"] for e in events])
        self.assertEqual((seen, adapter.tools.tags()), ([[""]], []))


class AcpTurnTests(acp_fixture.IsolatedHome, unittest.IsolatedAsyncioTestCase):
    start = acp_fixture.AdapterTests.start

    async def test_a_command_without_an_end_does_not_run_on_in_the_next_turn(self):
        client = await self.start({"steps": [
            {"update": {"sessionUpdate": "tool_call", "toolCallId": "t", "kind": "execute", "title": "Run"}},
            {"stop": "end_turn"}]})
        seen = []
        client.on_event = lambda event: seen.append((event["kind"], client.tools.tags()))
        self.assertEqual((await client.prompt("Train"))["stopReason"], "end_turn")
        self.assertIn(("tool.started", [""]), seen)
        self.assertNotIn("tool.finished", [kind for kind, _ in seen])
        self.assertEqual(client.tools.tags(), [])


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.clock = silence_fixture.FakeClock()

    def test_tracker(self):
        t = guardrails.ActiveTools(clock=self.clock)
        self.assertIsNone(t.running_seconds())
        self.assertEqual(t.unexplained(700), 700)
        for event in ({}, {"kind": "tool.started"}, {"kind": "tool.started", "id": 3}, {"kind": "tool.finished", "id": "x"}):
            t.on_event(event)
        self.assertEqual(t.tags(), [])
        t.on_event({"kind": "tool.started", "id": "a"})
        self.clock.advance(50)
        t.on_event({"kind": "tool.started", "id": "p", "_guardrail_tag": guardrails.PROVIDER_STEP})
        self.assertEqual((t.running_seconds(), t.unexplained(700), t.unexplained(LIMIT + 5)), (50, 0, 5))
        self.assertIsNone(t.unexplained(None))
        t.on_event({"kind": "approval.decided", "id": "a", "denied": False})
        self.assertEqual(t.running_seconds(), 50)
        t.on_event({"kind": "approval.decided", "id": "a", "granted": False})
        self.assertEqual((t.running_seconds(), t.unexplained(700)), (None, 700))
        for ending in ("turn.started", "turn.finished", "error"):
            t.on_event({"kind": "tool.started", "id": "b"})
            t.on_event({"kind": ending})
            self.assertEqual(t.tags(), [])
        for i in range(guardrails.MAX_ACTIVE_TOOLS + 5):
            t.on_event({"kind": "tool.started", "id": f"t{i}"})
        self.assertEqual(len(t.tags()), guardrails.MAX_ACTIVE_TOOLS)

    def test_context_ceiling_does_not_count_a_long_tool(self):
        for ok in (True, False):
            with self.subTest(ok=ok):
                g = guardrails.TurnGuardrail(clock=self.clock)
                g.on_usage(92)
                last = self.clock()
                for _ in range(100):             # 100 s of model work
                    last = self.clock.advance(1)
                    self.assertIsNone(g.check(acp_silent_sec=0))
                g.on_event({"kind": "tool.started", "id": "a", "tool_kind": "execute", "program": "pytest"})
                for _ in range(900):
                    self.clock.advance(1)
                    self.assertIsNone(g.check(acp_silent_sec=self.clock() - last))
                    self.assertIsNone(g.evaluate_post_triage(acp_silent_sec=self.clock() - last))
                g.on_event({"kind": "tool.finished", "id": "a", "ok": ok})
                for second in range(1, 400):
                    self.clock.advance(1)
                    if g.check(acp_silent_sec=0):
                        break
                # A result is progress. After a failure the 100 s from before the tool still count.
                self.assertEqual((g.triggered_reason, second), (None, 399) if ok else ("watchdog_loop", 80))

    def test_context_ceiling_still_stops_a_loop_with_a_lost_tool_end(self):
        g = guardrails.TurnGuardrail(clock=self.clock)
        g.on_event({"kind": "tool.started", "id": "lost"})
        g.on_usage(92)
        started = self.clock()
        while not g.check(acp_silent_sec=0.05):      # the model keeps writing
            self.clock.advance(0.2)
            self.assertLess(self.clock() - started, 300)
        self.assertEqual(g.triggered_reason, "watchdog_loop")

    def test_turn_limit_counts_during_a_tool(self):
        g = guardrails.TurnGuardrail(clock=self.clock, max_turn_seconds=600)
        g.on_event({"kind": "tool.started", "id": "a"})
        self.clock.advance(599)
        self.assertIsNone(g.check(acp_silent_sec=599))
        self.clock.advance(1)
        self.assertEqual(g.check(acp_silent_sec=600), "watchdog_timeout")

    def test_senators_hear_about_a_running_tool(self):
        g = guardrails.TurnGuardrail(clock=self.clock)
        s = guardrails.SilenceGuard(clock=self.clock)
        for text in ("tool_running_sec: none", "tool_running_sec: 540"):
            _, body = watchdog.build_triage_message(worker_handle="w", snapshot=g.snapshot(acp_silent_sec=5))
            self.assertIn(text, body)
            _, alert = watchdog.build_silence_alert(worker_handle="w", snapshot=s.snapshot(silent_sec=5))
            self.assertIn("tool_running=" + ("none" if "none" in text else "540s"), alert)
            for guard in (g, s):
                guard.on_event({"kind": "tool.started", "id": "a"})
            self.clock.advance(540)


class ToolLimitConfigTests(unittest.TestCase):
    def test_layers(self):
        key = "watchdog_silence_tool_seconds"
        with tempfile.TemporaryDirectory() as td:
            base = silence_fixture.SilenceConfigTests._base(self, td)
            self.assertEqual(config.validate(base)["a"][key], LIMIT)
            for layer, value in ((base, 3600), (base["providers"]["p"], None), (base["sessions"][0], 28800)):
                layer[key] = value
                self.assertEqual(config.validate(base)["a"][key], value)
            for layer in (base, base["providers"]["p"], base["sessions"][0]):
                good = layer[key]
                for bad in (30, True, "900", 86401):
                    layer[key] = bad
                    with self.assertRaises(ValueError):
                        config.validate(base)
                layer[key] = good


# === The session: board card, alerts and the stop ===

class Client(silence_fixture.FakeSilenceClient):
    def progress(self, message_id, phase, summary=None, bullets=None, *, owner_progress=None):
        self.progress_calls.append((phase, summary, bullets, owner_progress))
        return {"ok": True, "progress_audience": self.audience}


class ToolAdapter(silence_fixture.FakeSilenceAdapter):
    """Runs `script`: ("start", id), ("end", id), or a number of seconds to stay silent."""

    def __init__(self, sess, script, *, stall=None):
        super().__init__(sess.on_event)
        self.sess, self.script, self.stall = sess, script, stall
        self.tools = guardrails.ActiveTools()
        self.marks = {}

    @property
    def stalled(self):
        return (self._active and self.stall is not None
                and self.tools.unexplained(time.monotonic() - self.last_update) >= self.stall)

    @stalled.setter
    def stalled(self, value):
        pass

    def emit(self, what, ident):
        self.last_update = time.monotonic()
        update = ({"sessionUpdate": "tool_call", "kind": "execute", "rawInput": {"command": "python train.py --all"}}
                  if what == "start" else {"sessionUpdate": "tool_call_update", "status": "completed"})
        for event in normalize({**update, "toolCallId": ident}, self.sess.cfg["workspace"], steps=self.sess.summary.steps):
            self.tools.on_event(event)
            self.on_event(event)

    async def prompt(self, text):
        self.prompts.append(text)
        self._release = asyncio.Event()
        self.on_event({"kind": "turn.started"})
        self._active, self.last_update = True, time.monotonic()
        try:
            for step in self.script:
                if isinstance(step, tuple):
                    self.marks[step] = time.monotonic()
                    self.emit(*step)
                else:
                    try:
                        await asyncio.wait_for(self._release.wait(), timeout=step)
                    except asyncio.TimeoutError:
                        continue
                    self.marks["cancelled"] = time.monotonic()
                    self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "watchdog_cloud_stall"})
                    return {"stopReason": "cancelled"}
            self.on_event({"kind": "message.final", "text": self.body})
            self.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}
        finally:
            self._active = False
            self.tools.clear()


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def turn(self, script, *, audience="private", stall=None, refresh=60, **settings):
        with tempfile.TemporaryDirectory() as td, patch.multiple(
                "legatuslib.session", WORKING_REFRESH_SECONDS=refresh, WORKING_INTERVAL_SECONDS=0.1):
            client = Client()
            client.audience = audience
            settings = {"watchdog_silence_alert_seconds": 0.3, "watchdog_silence_cancel_seconds": 0.8, **settings}
            sess = silence_fixture.SessionSilenceTests._make_session(self, td, client, **settings)
            sess.progress_bullet_tag = True
            adapter = sess.adapter = ToolAdapter(sess, script, stall=stall)
            sess.active_mid = 501
            store.ledger_set(sess.handle, 501, state="handed", lease_id="L501")
            msg = {"id": 501, "body": "train", "sender": OWNER, "conversation_id": 1, "conversation_kind": "owner_agent",
                   "progress_audience": audience}
            await asyncio.wait_for(sess._provider_turn(msg, "workspace_write"), timeout=20)
            return client, adapter

    async def test_long_command_is_left_alone(self):
        client, adapter = await self.turn([("start", "a"), 2.0, ("end", "a"), 0.05])
        self.assertFalse(adapter.cancelled)
        self.assertEqual(client.sent, [])
        self.assertEqual(client.replies, [(501, "Finished.")])

    async def test_silence_after_a_command_counts_in_full(self):
        client, adapter = await self.turn([("start", "a"), 1.2, ("end", "a"), 5])
        self.assertTrue(adapter.cancelled)
        self.assertEqual(len(client.sent), 1)
        self.assertGreaterEqual(adapter.marks["cancelled"] - adapter.marks[("end", "a")], 0.8)

    async def test_lost_end_of_a_command_is_stopped_after_its_limit(self):
        client, adapter = await self.turn([("start", "a"), 8], watchdog_silence_tool_seconds=1)
        self.assertTrue(adapter.cancelled)
        self.assertEqual(adapter.tools.limit, 1)
        self.assertEqual(len(client.sent), 1)
        self.assertGreaterEqual(adapter.marks["cancelled"] - adapter.marks[("start", "a")], 1.8)

    async def test_alert_names_the_limits_that_apply(self):
        client, adapter = await self.turn([("start", "a"), 8], watchdog_silence_tool_seconds=1,
                                          watchdog_silence_alert_seconds=0.3, watchdog_silence_cancel_seconds=None,
                                          max_turn_seconds=2, guardrails=True)
        self.assertEqual([to for to, *_ in client.sent], ["owner"])
        self.assertIn("Auto-cancel is disabled", client.sent[0][1])

    async def test_card_is_repeated_during_a_command(self):
        for audience in ("private", "coarse"):
            with self.subTest(audience=audience):
                client, _ = await self.turn([("start", "a"), 1.6, ("end", "a"), 0.05], audience=audience, refresh=0.2,
                                            watchdog_silence=audience == "private")
                calls = [c for c in client.progress_calls if c[0] == "working"]
                shown = [c for c in calls if c[2]]
                self.assertGreaterEqual(len(shown), 4, calls)
                self.assertLess(len(shown), 11, calls)
                self.assertEqual({str(c[2]) for c in shown}, {str(shown[0][2])}, "the same steps every time")
                self.assertEqual({c[1] for c in shown}, {shown[0][1]})
                # Only the very first update, before any step, has none. Later ones never leave them out.
                self.assertTrue(all(c[2] for c in calls[calls.index(shown[0]):]), calls)
                full = [c[2] if audience == "private" else c[3]["bullets"] for c in shown]
                self.assertEqual({rows[0]["text"] for rows in full}, {"python train.py --all"})
                self.assertEqual({c[2][0]["text"] for c in shown}, {"python train.py --all" if audience == "private" else "Ran a command"})

    async def test_card_is_not_repeated_without_a_running_command(self):
        client, _ = await self.turn([("start", "a"), 0.1, ("end", "a"), 1.5], refresh=0.2,
                                    watchdog_silence=False)
        self.assertLessEqual(len([c for c in client.progress_calls if c[0] == "working"]), 3, client.progress_calls)

    async def test_stall_report_keeps_the_steps(self):
        for audience in ("private", "coarse"):
            with self.subTest(audience=audience):
                client, _ = await self.turn([("start", "a"), 0.3, ("end", "a"), 4.4], audience=audience, stall=3.6,
                                            watchdog_silence=False)
                stalls = [c for c in client.progress_calls if c[1] and "No ACP update" in c[1]]
                self.assertEqual(len(stalls), 1, client.progress_calls)
                before = client.progress_calls[client.progress_calls.index(stalls[0]) - 1]
                self.assertTrue(stalls[0][2])
                self.assertEqual(stalls[0][2], before[2])
                if audience == "coarse":
                    self.assertTrue(stalls[0][3]["bullets"])
                    self.assertEqual(stalls[0][3], before[3])


if __name__ == "__main__":
    unittest.main()
