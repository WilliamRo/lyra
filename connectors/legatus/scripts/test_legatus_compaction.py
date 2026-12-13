"""Compaction contract tests with a scripted local ACP process and an in-memory board."""
import asyncio
import json
import unittest
from unittest.mock import Mock, patch

from test_legatus_host import Isolated, fixture
from legatuslib import config, host
from legatuslib.connector import store, LyraError
from legatuslib.events import NO_TEXT, STEP_END, Summary
from legatuslib.jsonrpc import Connection
from legatuslib.session import Session, INTRODUCTION_VERSION


# ACP shapes from the agy probe in #8795. The fake also emits observable noise.
COMMANDS = {"sessionUpdate": "available_commands_update", "availableCommands": [{"name": "compact"}]}
NO_COMMANDS = {**COMMANDS, "availableCommands": []}
USAGE = {"sessionUpdate": "usage_update", "used": 97, "size": 100}
AGY_COMPACT_USAGE = {"sessionUpdate": "usage_update", "used": 17285, "size": 1048576}
AGY_NEXT_USAGE = {**AGY_COMPACT_USAGE, "used": 16586}
TEXT = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "compact-only text"}}


class Board:
    def __init__(self):
        self.row = None
        self.acks = []
        self.presence = []
        self.order = []
        self.fail_terminal = False

    def queue(self, status="queued"):
        self.row = dict(request_id="cp_test", status=status, origin="manual")

    def control(self):
        active = self.row and self.row["status"] in ("queued", "pending_turn_end", "applying")
        return {"compact_control": {"request": dict(self.row) if active else None}}

    def checkin(self, payload):
        self.presence.append(payload)
        return self.control()

    def request(self, method, path, body, **kwargs):
        assert (method, path) == ("POST", "/api/v1/me/compact/ack")
        self.acks.append(dict(body))
        status = body["status"]
        if not self.row or "request_id" not in body:
            assert status == "applying" and body["origin"] == "auto" and "request_id" not in body
            self.row = dict(request_id="ca_test", origin="auto")
        elif body["request_id"] != self.row["request_id"]:
            raise LyraError(409, "stale_request", "request superseded")
        self.row.update(body)
        self.order.append(status)
        if self.fail_terminal and status == "applied":
            self.fail_terminal = False
            raise LyraError(0, "unreachable", "lost terminal ack")
        return {"compact": dict(self.row), **self.control()}

    def claim(self, **kwargs):
        self.order.append("claim")
        return {}


class ProviderTests(Isolated, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.handle = "agy-test"
        self.row = config.validate(self.definition)[self.handle]
        path = store.creds_path(self.handle)
        store.atomic_write_bytes(path, json.dumps({"server": self.row["server"], "token": "fixture"}).encode(),
                                 private_acl=True)
        self.board = Board()
        self.worker = Session(self.row, asyncio.Event())
        self.worker.principal = dict(display_name="Fixture", handle="agy-test", id=1)
        self.worker.client = self.board
        self.worker.models = Mock()
        self.worker.models.decorate.side_effect = lambda payload: payload
        self.worker.models.ledger.return_value = {}
        self.worker.models.after_checkin.side_effect = lambda *a, **kw: self.board.order.append("models")
        self.addAsyncCleanup(self.worker.adapter.close)

    async def open(self, *, steps=None, compact=None, phase="before", cancel_reason="cancelled"):
        self.fake(steps or [], cancelStopReason=cancel_reason, compactSteps=compact or [], promptMeta={"usage": {"totalTokens": 97}},
                  session={"models": {"currentModelId": "m", "availableModels": [
                      {"modelId": "m", "name": "m", "_meta": {"totalContextTokens": 100}}]}},
                  handshake={m: {phase: [{"update": COMMANDS}, {"sessionId": "unrelated", "update": NO_COMMANDS},
                                         {"update": AGY_COMPACT_USAGE}]} for m in ("session/new", "session/load")})
        await self.worker.open_adapter()
        for _ in range(100):
            if self.worker.adapter.compact_advertised:
                break
            await asyncio.sleep(.01)
        self.assertTrue(self.worker.adapter.compact_advertised)

    def prompts(self):
        return [event["params"]["prompt"][0]["text"] for event in map(json.loads, self.trace.read_text().splitlines())
                if event.get("method") == "session/prompt"]

    async def test_idle_sequence_and_privacy(self):
        w, b = self.worker, self.board
        await self.open(steps=[{"update": {**USAGE, "used": 21}}],
                        compact=[{"update": update} for update in (USAGE, TEXT, {"sessionUpdate": "plan", "entries": []},
                                                                   {"sessionUpdate": "tool_call", "toolCallId": "x"})])
        b.queue("pending_turn_end")
        w.active_mid = 19
        w.introduction_version = INTRODUCTION_VERSION
        w._restore_memory({"memory_known": {"7": 2}, "memory_synced_revisions": {"org": 3, "projects": {}},
                           "memory_known_skills": {"9": 1}, "memory_synced_skill_revisions": {"org": 1, "projects": {}}})
        w.context_pct = 86
        await w.beat(True)
        await w.beat(False)  # The claim still belongs to this process.
        self.assertFalse(b.acks)
        w.active_mid = None
        tag, child = w.header_tag, w.adapter.connection
        await w.step(once=True)
        self.assertEqual(b.order[-4:], ["applying", "applied", "models", "claim"])
        self.assertEqual(self.prompts(), ["/compact"])
        self.assertEqual(b.acks[0]["before_pct"], 86)
        self.assertIsNone(b.acks[1]["after_pct"])
        self.assertTrue(any(p["status"]["busy"] for p in b.presence))
        self.assertNotIn("context_pct", w.presence(True, False)["status"])
        self.assertEqual((w.compaction.turns, w.introduction_version, w.header_tag), (0, 0, tag))
        saved = store.read_json(w.state_path)
        self.assertEqual((saved["memory_known"], saved["memory_synced_revisions"],
                          saved["memory_known_skills"], saved["memory_synced_skill_revisions"]), ({}, {}, {}, {}))
        self.assertIs(child, w.adapter.connection)
        self.assertFalse(w.summary.reply)
        self.assertIsNone(w.summary.progress())
        self.assertFalse((w.directory / "ledger.json").exists())
        await w.adapter.prompt("[message]\nbody")
        self.assertTrue(self.prompts()[-1].startswith("Lyra session identity:"))
        self.assertIn("Do not poll history", self.prompts()[-1])
        self.assertIn("end this turn immediately", self.prompts()[-1])
        self.assertEqual((w.compaction.turns, w.compaction.last["after_pct"], w.context_pct), (1, 21, 21))

    async def test_split_acp_notice_reintroduces_rules_for_one_delivery(self):
        def chunks(*parts):
            return [{"update": {**TEXT, "content": {"type": "text", "text": part}}} for part in parts]

        w = self.worker
        w.adapter.compact_mode = "async"
        self.fake([], turns=[chunks("Before. ", "Compaction ", "completed.", "After."),
                             chunks("Compaction ", "can take time. ", "Compaction "),
                             chunks("completed.")])
        await w.open_adapter()
        w.introduction_version = INTRODUCTION_VERSION
        w.persist_session()
        with patch.object(w.adapter, "on_event", wraps=w.on_event) as events:
            await w.adapter.prompt("[first]\nbody")
            self.assertEqual(store.read_json(w.state_path)["introduction_version"], 0)
            await w.adapter.prompt("[second]\nbody")
            await w.adapter.prompt("[third]\nbody")
        seen = [call.args[0] for call in events.call_args_list]
        self.assertEqual(sum(event["kind"] == "session.compacted" for event in seen), 1)
        self.assertEqual([event["text"] for event in seen if event["kind"] == "message.final"],
                         ["Before. After.", "Compaction can take time. Compaction ", "completed."])
        self.assertEqual(["Do not poll history" in prompt for prompt in self.prompts()], [False, True, False])
        self.assertEqual(store.read_json(w.state_path)["introduction_version"], INTRODUCTION_VERSION)

    async def test_acp_compaction_statistics_stay_out_of_streamed_replies(self):
        marker = "Compaction completed."
        stats = "\n- Messages compacted: 4\n- Tokens before: 2000\n- Tokens after: 400"
        answer = "\n- Tokens after deployment: unchanged."
        cases = [
            ([marker + stats, answer], answer),
            ([marker, stats, answer], answer),
            ([marker + stats + answer], answer),
            (list(marker + stats) + [answer], answer),
            ([marker, "\r", "\n- Messages com", "pacted: 4", "\r\n- Tokens after: ", "4", "00", "Next"], "Next"),
            ([marker, "\n- Tokens before: ", "review"], "\n- Tokens before: review"),
            ([marker, "\n- Tokens be"], "\n- Tokens be"),
            ([marker, stats, "\n"], ""),
            ([stats], stats),  # These labels are ordinary text outside a completion notice.
        ]
        turns = [[{"update": {**TEXT, "content": {"type": "text", "text": part}}}
                  for part in parts] for parts, _ in cases]
        self.worker.adapter.compact_mode = "async"
        self.fake([], turns=turns)
        await self.worker.open_adapter()
        for index, (parts, expected) in enumerate(cases):
            with self.subTest(index=index), patch.object(self.worker.adapter, "on_event",
                                                        wraps=self.worker.on_event) as events:
                await self.worker.adapter.prompt("[message]\nbody")
                seen = [call.args[0] for call in events.call_args_list]
                self.assertEqual([e["text"] for e in seen if e["kind"] == "message.final"], [expected])
                self.assertEqual("".join(e["text"] for e in seen if e["kind"] == "message.delta"), expected)
                self.assertEqual(sum(e["kind"] == "session.compacted" for e in seen), "".join(parts).count(marker))

    async def test_async_first_reply_chunk_changes_owner_progress_from_thinking_to_working(self):
        w = self.worker
        w.adapter.compact_mode = "async"
        thought = {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Considering it."}}
        answer = {**TEXT, "content": {"type": "text", "text": "answer begins"}}
        self.fake([{"update": thought}, {"update": answer}])
        # Give each frame a progress tick outside the three-second reporting throttle.
        w.owner_summary = Summary(clock=iter((0, 4)).__next__, workspace=w.cfg["workspace"], audience="private")
        w.summary.set_owner_sink(w.owner_summary)
        progress = []
        dispatch = w.adapter._notification

        def observe(method, params):
            dispatch(method, params)
            update = params.get("update", {})
            if update.get("sessionUpdate") in ("agent_thought_chunk", "agent_message_chunk"):
                packet = w.owner_summary.progress()
                progress.append(packet["summary"] if packet else None)

        with patch.object(w.adapter, "_notification", side_effect=observe):
            await w.open_adapter()
            await w.adapter.prompt("[message]\nbody")
        self.assertEqual(progress, ["Thinking", "Working"])
        self.assertEqual(w.owner_summary.reply, "answer begins")

    async def test_async_reply_fragments_keep_their_step_in_both_summaries(self):
        def text(value):
            return {"update": {**TEXT, "content": {"type": "text", "text": value}}}

        call = {"update": {"sessionUpdate": "tool_call", "toolCallId": "t", "kind": "read"}}
        done = {"update": {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed"}}
        plan = {"update": {"sessionUpdate": "plan", "entries": []}}
        denied = {"permission": {"toolCall": {"toolCallId": "t", "kind": "execute"},
                                 "options": [{"kind": "reject_once", "optionId": "r"}]}}
        notice = {"update": {"sessionUpdate": "notice", "title": "Starting work"}}
        thought = {"update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Next."}}}
        denial = ("Stopped: this host's read-only setting doesn't allow running commands. "
                  "Ask the host owner for more access, or ask again without that step.")
        cases = [
            ([text("Checking. "), text("A"), call, done, text("Fix is ready.")], "Fix is ready.", True),
            ([text("Context"), call, done], "Context\n" + STEP_END, False),
            ([text("Compaction "), text("can take time."), call, text("Done.")], "Done.", True),
            ([call, text("/"), done, text("A")], "A", True),
            ([text("A"), denied], "A\n" + denial, False),
            ([text("Compaction "), plan, text("completed.")], "completed.", True),
            ([text("Compaction "), notice, text("completed.")], "Compaction completed.", True),
            ([text("Compaction "), thought, text("completed.")], "Compaction completed.", True),
            ([text("Compaction completed.\n- Tokens be"), call, text("Done.")], "Done.", True),
            ([text("Compaction completed.\n- Tokens after: 4"), call, text("12 items.")], "12 items.", True),
            ([text("Compaction "), {"update": USAGE}, text("completed."), call, done], NO_TEXT, False),
        ]
        w = self.worker
        w.adapter.compact_mode = "async"
        w.adapter.policy = "read_only"
        w.owner_summary = Summary(workspace=w.cfg["workspace"], audience="private")
        w.summary.set_owner_sink(w.owner_summary)
        self.fake([], turns=[steps for steps, _, _ in cases])
        await w.open_adapter()
        for index, (_, expected, has_answer) in enumerate(cases):
            with self.subTest(index=index):
                await w.adapter.prompt("[message]\nbody")
                for summary in (w.summary, w.owner_summary):
                    self.assertEqual((summary.reply, summary._has_final_answer), (expected, has_answer))
                self.assertEqual(w.summary._step_offsets, w.owner_summary._step_offsets)
                self.assertEqual(w._can_recover_empty_reply("end_turn"), expected == NO_TEXT)

    async def test_provider_in_turn_compaction_persists_next_introduction(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from legatuslib.codex import CodexSession
        from legatuslib.claude import ClaudeSession
        from legatuslib.connector import store

        w = self.worker
        await self.open()
        for kind in ("claude", "codex"):
            w.introduction_version = INTRODUCTION_VERSION
            w.introduction_pending = True
            w.persist_session()
            if kind == "claude":
                conn = object()
                adapter = SimpleNamespace(connection=conn, operation="prompt", on_event=w.on_event)
                ClaudeSession._on_frame(adapter, conn, {"type": "system", "subtype": "compact_boundary"})
            else:
                adapter = SimpleNamespace(operation="prompt", session_id="s", turn_id="t",
                                          terminal=Mock(done=lambda: False), on_event=w.on_event)
                CodexSession.notify(adapter, "item/completed", {"threadId": "s", "turnId": "t",
                                    "item": {"type": "contextCompaction"}})
            self.assertFalse(w.introduction_pending)
            self.assertEqual(store.read_json(w.state_path)["introduction_version"], 0)
            self.assertIn("end this turn immediately", w.introduce("[message]"))

    async def test_replay_before_and_after_load_and_capability_withdrawal(self):
        w = self.worker
        await self.open(compact=[{"update": AGY_COMPACT_USAGE}])
        self.board.queue()
        await w.beat(False)
        acks = list(self.board.acks)
        dispatch = Connection._dispatch
        for phase in ("before", "after"):
            await w.adapter.close()
            opened = asyncio.Event()
            replayed = asyncio.Event()

            async def dispatch_replay(conn, frame, frame_bytes=None):
                is_replay = frame.get("params", {}).get("update") == AGY_COMPACT_USAGE
                if is_replay and phase == "after":
                    # Force delivery after the load has returned and restored compaction state.
                    await opened.wait()
                await dispatch(conn, frame, frame_bytes)
                if is_replay:
                    replayed.set()

            with self.subTest(phase=phase), patch.object(Connection, "_dispatch", dispatch_replay):
                await self.open(phase=phase, steps=[{"update": AGY_NEXT_USAGE}])
                opened.set()
                await asyncio.wait_for(replayed.wait(), 5)
                await w.beat(False)
                self.assertEqual(self.board.acks, acks)
                self.assertIsNone(w.context_pct)
                self.assertIsNone(w.compaction.last["after_pct"])
                self.assertTrue(w.presence(True, False)["capabilities"]["compact"])
        await w.adapter.prompt("[after load]\nfixture")
        self.assertEqual(w.compaction.last["after_pct"], 2)
        w.cfg["compact"] = False
        self.assertNotIn("compact", w.presence(True, False)["capabilities"])
        w.cfg["compact"] = True
        w.adapter._notification("session/update", {"sessionId": w.adapter.session_id, "update": NO_COMMANDS})
        self.assertNotIn("compact", w.presence(True, False)["capabilities"])
        w.adapter._notification("session/update", {"sessionId": "unrelated", "update": COMMANDS})
        self.assertFalse(w.compaction.capable)

    async def test_recovery_and_drain(self):
        await self.open()
        w, b = self.worker, self.board
        b.queue("applying")
        await w.beat(False)
        self.assertEqual([a["status"] for a in b.acks], ["failed"])
        self.assertEqual(b.row["error"], "The host restarted during compaction.")
        b.queue()
        w.stop.set()
        await w.beat(False)
        self.assertEqual(b.row["status"], "queued")
        self.assertFalse(self.prompts())

    async def test_manual_waits_for_reloaded_session_commands(self):
        w = self.worker
        await self.open()
        await w.adapter.close()
        self.fake([])
        await w.open_adapter()
        self.board.queue()
        self.assertIsNone(w.adapter.compact_advertised)
        self.assertTrue(await w.ready_for_turn(refresh=True))
        self.assertEqual(self.board.row["status"], "queued")
        w.adapter._notification("session/update", {"sessionId": w.adapter.session_id, "update": COMMANDS})
        self.assertTrue(w.adapter.compact_advertised)
        await w.step(once=True)
        self.assertEqual(self.board.row["status"], "applied")
        self.assertEqual(self.prompts(), ["/compact"])

    async def test_silent_provider_fails_pending_compact_after_discovery(self):
        w = self.worker
        self.fake([])
        await w.open_adapter()
        self.board.queue()
        self.assertTrue(await w.ready_for_turn(refresh=True))
        self.assertEqual(self.board.row["status"], "queued")
        await w.adapter.prompt("[first]\nuser message")
        await w.beat(False)
        self.assertEqual(self.board.row["error"], "The provider does not support compaction.")
        await w.adapter.close()
        self.fake([], handshake={"session/load": {"before": [{"update": NO_COMMANDS}]}})
        await w.open_adapter()
        self.board.queue()
        await w.beat(False)
        self.assertEqual(self.board.row["status"], "failed")
        self.assertEqual(len(self.prompts()), 1)

    async def test_first_measurement_ack_survives_lost_response_and_reload(self):
        w, b = self.worker, self.board
        await self.open(steps=[{"update": {**USAGE, "used": pct}} for pct in (0, 21)])
        b.queue()
        await w.beat(False)
        self.assertIsNone(b.row["after_pct"])
        await w.adapter.prompt("[first]\nuser message")
        self.assertEqual(w.presence(True, False)["status"]["context_pct"], 21)
        b.fail_terminal = True
        with self.assertRaises(LyraError):
            await w.beat(True)
        measured = {"request_id": b.row["request_id"], "status": "applied", "after_pct": 0}
        self.assertEqual(b.acks[-1], measured)
        self.assertEqual(store.read_json(w.state_path)["compaction"]["pending_ack"], measured)
        await w.adapter.close()
        await self.open()
        await w.ready_for_turn(refresh=True)
        self.assertEqual(b.acks[-2:], [measured, measured])
        self.assertEqual(b.row["after_pct"], 0)
        self.assertIsNone(store.read_json(w.state_path)["compaction"]["pending_ack"])
        self.assertEqual(self.prompts().count("/compact"), 1)

    async def test_shutdown_during_compaction_never_claims(self):
        await self.open(compact=[{"wait_cancel": True}])
        w, b = self.worker, self.board
        b.queue()
        step = asyncio.create_task(w.step(once=True))
        try:
            async def wait_for_prompt():
                while not self.prompts():
                    await asyncio.sleep(.01)
            await asyncio.wait_for(wait_for_prompt(), 5)
            self.assertNotIn("claim", b.order)
            self.assertTrue(b.presence[-1]["status"]["busy"])
            w.stop.set()
            self.assertTrue(await w.interrupt("shutdown"))
            self.assertFalse(await step)
            self.assertEqual(b.row["status"], "failed")
            self.assertNotIn("claim", b.order)
        finally:
            step.cancel()
            await asyncio.gather(step, return_exceptions=True)

    async def test_manual_wins_racing_auto_and_stale_board_stays_quiet(self):
        await self.open()
        w, b = self.worker, self.board
        w.cfg.update(auto_compact_pct=70, auto_compact_min_turns=0)
        w.context_pct = 70
        original = b.request
        def raced(method, path, body, **kwargs):
            if body.get("origin") == "auto":
                b.queue()
                raise LyraError(409, "manual_request_active", "manual request won")
            return original(method, path, body, **kwargs)
        with patch.object(b, "request", side_effect=raced):
            await w.step(once=True)
        self.assertEqual((b.row["origin"], self.prompts()), ("manual", ["/compact"]))
        w.context_pct = 90
        with patch.object(b, "checkin", return_value={}):
            await w.beat(False)
        self.assertEqual(self.prompts(), ["/compact"])

    async def test_rejected_command_preserves_session_and_context(self):
        await self.open(compact=[{"stop": "cancelled"}])
        w, b = self.worker, self.board
        b.queue()
        w.context_pct = 81
        w.introduction_version = INTRODUCTION_VERSION
        conn = w.adapter.connection
        await w.beat(False)
        self.assertEqual((b.row["status"], b.row["error"]), ("failed", "The provider rejected compaction."))
        self.assertEqual((w.context_pct, w.introduction_version), (81, INTRODUCTION_VERSION))
        self.assertIs(conn, w.adapter.connection)

    async def test_end_turn_during_cancel_grace_is_applied(self):
        await self.open(compact=[{"wait_cancel": True}], cancel_reason="end_turn")
        w = self.worker
        self.board.queue()
        w.cfg["compact_timeout_seconds"] = .05
        w.context_pct, w.introduction_version = 86, INTRODUCTION_VERSION
        conn = w.adapter.connection
        await w.beat(False)
        self.assertEqual(self.board.row["status"], "applied")
        self.assertIsNone(w.context_pct)
        self.assertEqual(w.introduction_version, 0)
        self.assertIs(w.adapter.connection, conn)
        self.assertEqual(self.prompts(), ["/compact"])
        self.assertIn("session/cancel", self.trace.read_text())

    async def test_cooperative_timeout_keeps_child(self):
        await self.open(compact=[{"wait_cancel": True}])
        w = self.worker
        self.board.queue()
        w.cfg["compact_timeout_seconds"] = .05
        conn = w.adapter.connection
        await w.beat(False)
        self.assertEqual(self.board.row["error"], "Compaction timed out.")
        self.assertIs(w.adapter.connection, conn)
        self.assertFalse(conn.closed)

    async def test_ambiguous_auto_start_is_not_repeated(self):
        await self.open()
        w, b = self.worker, self.board
        w.cfg.update(auto_compact_pct=65, auto_compact_min_turns=0)
        w.context_pct = 80
        original = b.request
        def lost(method, path, body, **kwargs):
            answer = original(method, path, body, **kwargs)
            if body["status"] == "applying":
                raise LyraError(0, "unreachable", "response lost")
            return answer
        with patch.object(b, "request", side_effect=lost):
            await w.beat(False)
            await w.step(once=True)
        self.assertEqual([a["status"] for a in b.acks], ["applying", "failed"])
        self.assertFalse(self.prompts())

    async def test_child_exit_is_reported_without_another_prompt(self):
        await self.open(compact=[{"crash": True}])
        self.board.queue()
        await self.worker.beat(False)
        self.assertEqual(self.board.row["error"], "The provider exited during compaction.")
        self.assertEqual(self.prompts(), ["/compact"])

    async def test_lost_terminal_ack_never_redispatches(self):
        await self.open()
        self.board.queue()
        self.board.fail_terminal = True
        await self.worker.beat(False)
        self.assertTrue(self.worker.awaiting_reconciliation)
        await self.worker.step(once=True)
        self.assertEqual([a["status"] for a in self.board.acks], ["applying", "applied", "applied"])
        self.assertEqual(self.prompts(), ["/compact"])

    async def test_auto_threshold_count_resume_pause_and_manual(self):
        w = self.worker
        w.cfg.update(auto_compact_min_turns=2, auto_compact_pct=65)
        await self.open(steps=[{"update": {**USAGE, "used": 65}}])
        await w.adapter.prompt("[one]\nbody")
        await w.beat(False)
        self.assertFalse(self.board.acks)
        await w.adapter.close()
        await self.open(steps=[{"update": {**USAGE, "used": 65}}])
        self.assertEqual(w.compaction.turns, 1)
        await w.adapter.prompt("[two]\nbody")
        await w.beat(False)
        self.assertEqual(self.board.acks[0], {"status": "applying", "origin": "auto", "before_pct": 65})
        self.assertEqual(w.compaction.turns, 0)
        await w.adapter.prompt("[three]\nbody")
        self.assertTrue(w.presence(True, False)["status"]["auto_compact_paused"])
        self.assertEqual(w.compaction.last["after_pct"], 65)
        self.board.queue()
        await w.beat(False)
        self.assertFalse(w.compaction.paused)
        await w.adapter.prompt("[four]\nbody")
        w.compaction.set_policy(95, "changed")
        self.assertFalse(w.compaction.paused)
        self.assertEqual(w.presence(True, False)["status"]["auto_compact_pct"], 95)

    async def test_pause_clears_once_the_window_is_below_the_band(self):
        w = self.worker
        await self.open(steps=[{"update": {**USAGE, "used": 21}}])
        w.cfg.update(auto_compact_pct=65, auto_compact_min_turns=0)
        w.compaction.last = {"request_id": "cp_test", "origin": "auto", "before_pct": 100,
                             "after_pct": 100, "at": "2026-12-07T00:00:00+00:00"}
        w.compaction.paused = True
        await w.adapter.prompt("[room]\nbody")
        self.assertEqual((w.context_pct, w.compaction.paused, w.compaction.last["after_pct"]), (21, False, 100))


@unittest.skipUnless(hasattr(fixture.Lyra, "ack_compact"), "requires the Task 126 server")
class CombinedServerTests(Isolated, fixture.ServerCase):
    def identity(self, handle):
        owner = self.owner()
        self.definition["sessions"][0]["handle"] = handle
        self.save_config()
        agent = self.agent(owner, handle, checkin=False)
        _, configs = config.load(migrate=True)
        cfg = configs[handle]
        store.atomic_write_bytes(store.creds_path(handle),
                                 json.dumps({"token": agent.token, "server": cfg["server"]}).encode(), private_acl=True)
        return owner, agent, cfg

    def test_message_delivered_while_reload_discovers_commands(self):
        owner, agent, cfg = self.identity("reload-delivery")
        self.fake([], handshake={"session/new": {"before": [{"update": COMMANDS}]}})

        async def exercise():
            prior = Session(cfg, asyncio.Event())
            try:
                await prior.connect()
                self.api(owner, "POST", f"admin/principals/{agent.pid}/compact", {})
            finally:
                await prior.adapter.close()
            self.fake([{"update": TEXT}, {"delay": .4}, {"update": COMMANDS}])
            w = Session(cfg, asyncio.Event())
            try:
                await w.connect()
                self.assertIsNone(w.adapter.compact_advertised)
                self.api(owner, "POST", "messages", {"to": agent.pid, "body": "deliver during discovery"})
                observed = []
                on_event = w.adapter.on_event

                def record(event):
                    on_event(event)
                    if event["kind"] == "message.delta":
                        observed.append((w.adapter.compact_advertised, self.app.compact_view(agent.pid)["status"]))

                with patch.object(w.adapter, "on_event", side_effect=record):
                    self.assertTrue(await w.step(once=True))
                self.assertEqual(len(observed), 1)
                self.assertIsNone(observed[0][0])
                self.assertIn(observed[0][1], ("queued", "pending_turn_end"))
                self.assertEqual(self.app.compact_view(agent.pid)["status"], "applied")
                prompts = [e["params"]["prompt"][0]["text"] for e in map(json.loads, self.trace.read_text().splitlines())
                           if e.get("method") == "session/prompt"]
                self.assertIn("deliver during discovery", prompts[0])
                self.assertEqual(prompts[1:], ["/compact"])
            finally:
                await w.adapter.close()
        asyncio.run(exercise())

    def test_claim_with_pending_model_and_compact(self):
        owner, agent, cfg = self.identity("claim-order")
        admin = f"admin/principals/{agent.pid}"
        self.fake([{"update": TEXT}], session={"models": {"currentModelId": "small", "availableModels": [
            {"modelId": name, "name": name} for name in ("small", "large")]}},
            handshake={"session/new": {"before": [{"update": COMMANDS}]}})

        async def exercise():
            w = Session(cfg, asyncio.Event())
            try:
                await w.connect()
                self.api(owner, "POST", "messages", {"to": agent.pid, "body": "first turn"})
                claim = w.client.claim

                def claim_and_queue(**kwargs):
                    result = claim(**kwargs)
                    self.assertTrue(result["message"])
                    self.api(owner, "PUT", f"{admin}/model-config", {"model": "large"})
                    self.api(owner, "POST", f"{admin}/compact", {})
                    return result

                with patch.object(w.client, "claim", side_effect=claim_and_queue):
                    self.assertTrue(await w.step(once=True))
                events = [json.loads(line) for line in self.trace.read_text().splitlines()]
                choices = [e["params"]["modelId"] for e in events if e.get("method") == "session/set_model"]
                self.assertEqual(choices, ["large"])
                methods = [e.get("method") for e in events]
                self.assertLess(methods.index("session/set_model"), methods.index("session/prompt"))
                self.assertEqual(self.app.model_config_view(agent.pid)["status"], "applied")

                def claim_after_compaction(**kwargs):
                    self.assertEqual(self.app.compact_view(agent.pid)["status"], "applied")
                    return claim(**kwargs)

                with patch.object(w.client, "claim", side_effect=claim_after_compaction) as next_claim:
                    self.assertFalse(await w.step(once=True))
                    next_claim.assert_called_once()
                prompts = [e["params"]["prompt"][0]["text"] for e in map(json.loads, self.trace.read_text().splitlines())
                           if e.get("method") == "session/prompt"]
                self.assertIn("first turn", prompts[0])
                self.assertEqual(prompts[1:], ["/compact"])
            finally:
                await w.adapter.close()
        asyncio.run(exercise())

    def test_compact_then_switch_before_claim_when_queued_during_turn(self):
        owner, agent, cfg = self.identity("turn-order")
        admin = f"admin/principals/{agent.pid}"
        self.fake([{"update": TEXT}], session={"models": {"currentModelId": "large", "availableModels": [
            {"modelId": name, "name": name} for name in ("large", "small")]}},
            handshake={"session/new": {"before": [{"update": COMMANDS}]}})

        async def exercise():
            w = Session(cfg, asyncio.Event())
            try:
                await w.connect()
                self.api(owner, "POST", "messages", {"to": agent.pid, "body": "already running"})
                on_event = w.adapter.on_event

                def queue_on_text(event):
                    on_event(event)
                    if event["kind"] == "message.delta":
                        self.api(owner, "POST", f"{admin}/compact", {})
                        self.api(owner, "PUT", f"{admin}/model-config", {"model": "small"})

                with patch.object(w.adapter, "on_event", side_effect=queue_on_text):
                    self.assertTrue(await w.step(once=True))

                def next_claim(**kwargs):
                    self.assertEqual(self.app.model_config_view(agent.pid)["status"], "applied")
                    self.assertEqual(self.app.compact_view(agent.pid)["status"], "applied")
                    return {}

                with patch.object(w.client, "claim", side_effect=next_claim) as claim:
                    self.assertFalse(await w.step(once=True))
                    claim.assert_called_once()
                actions = []
                for event in map(json.loads, self.trace.read_text().splitlines()):
                    if event.get("method") == "session/prompt":
                        actions.append(event["params"]["prompt"][0]["text"])
                    elif event.get("method") == "session/set_model":
                        actions.append(event["params"]["modelId"])
                self.assertIn("already running", actions[0])
                self.assertEqual(actions[1:], ["/compact", "small"])
            finally:
                await w.adapter.close()
        asyncio.run(exercise())

    def test_draining_checkin_precedes_terminal_compact_ack(self):
        owner, agent, cfg = self.identity("drain-order")
        self.fake([], handshake={"session/new": {"before": [{"update": COMMANDS}]}})

        async def exercise():
            w = Session(cfg, asyncio.Event())
            drain_started, drain_finished = asyncio.Event(), asyncio.Event()
            flush_started = asyncio.Event()
            execute, checkin = w.compaction.execute, w.checkin
            flush, ack = w.compaction.flush, w.compaction.ack

            async def execute_then_drain(interval):
                result = await execute(interval)
                w.stop.set()
                await drain_started.wait()
                return result

            async def hold_draining_heartbeat(payload):
                if payload["status"].get("gate") == "draining":
                    self.assertEqual(payload["status"]["context_pct"], 86)
                    drain_started.set()
                    await flush_started.wait()
                    answer = await checkin(payload)
                    drain_finished.set()
                    return answer
                return await checkin(payload)

            async def terminal():
                flush_started.set()
                await flush()

            async def ordered_ack(body):
                if body["status"] == "applied":
                    self.assertTrue(drain_finished.is_set())
                return await ack(body)

            async def announce():
                await w.stop.wait()
                await w.announce_draining()

            try:
                await w.connect()
                w.context_pct = 86
                self.api(owner, "POST", f"admin/principals/{agent.pid}/compact", {})
                with patch.object(w.compaction, "execute", side_effect=execute_then_drain), \
                     patch.object(w, "checkin", side_effect=hold_draining_heartbeat), \
                     patch.object(w.compaction, "flush", side_effect=terminal), \
                     patch.object(w.compaction, "ack", side_effect=ordered_ack):
                    await asyncio.wait_for(asyncio.gather(w.beat(False), announce()), 8)
                row = self.app.compact_view(agent.pid)
                self.assertEqual((row["status"], row["after_pct"]), ("applied", None))
                self.assertIsNone(w.compaction.last["after_pct"])
            finally:
                await w.adapter.close()
        asyncio.run(exercise())

    def test_restart_before_first_measurement_ignores_load_replay_and_repeats_ack(self):
        self.check_restart_measurement("restart-measure", load_session=True)

    def test_restart_before_first_measurement_without_load_session(self):
        self.check_restart_measurement("fresh-measure", load_session=False)

    def check_restart_measurement(self, handle, *, load_session):
        owner, agent, cfg = self.identity(handle)
        self.fake([*({"update": {**USAGE, "used": pct}} for pct in (62, 21)),
                   {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  agentCapabilities={"loadSession": load_session},
                  handshake={"session/new": {"before": [{"update": COMMANDS}]},
                             "session/load": {"before": [{"update": COMMANDS}, {"update": USAGE}],
                                              "after": [{"update": AGY_COMPACT_USAGE}]}})

        async def compact():
            w = Session(cfg, asyncio.Event())
            try:
                await w.connect()
                response = self.api(owner, "POST", f"admin/principals/{agent.pid}/compact", {})
                await w.ready_for_turn(refresh=True)
                return response["compact"]["request_id"]
            finally:
                await w.adapter.close()

        rid = asyncio.run(compact())
        self.assertEqual(self.app.compact_view(agent.pid)["status"], "applied")
        with patch.object(self.app, "ack_compact", wraps=self.app.ack_compact) as ack:
            self.cli("run", "--once")
            ack.assert_not_called()
            self.assertIsNone(self.app.compact_view(agent.pid)["after_pct"])
            checkin = self.app.checkin
            samples = []

            def capture_meter(principal, data):
                result = checkin(principal, data)
                if data.get("status", {}).get("context_pct") == 21:
                    samples.append(self.app.presence_view(agent.pid)["status"].get("context_pct"))
                return result

            for body in ("first normal turn", "second normal turn"):
                samples.clear()
                self.api(owner, "POST", "messages", {"to": agent.pid, "body": body})
                with patch.object(self.app, "checkin", side_effect=capture_meter):
                    self.cli("run", "--once")
                self.assertEqual(self.app.compact_view(agent.pid)["after_pct"], 62)
                self.assertTrue(samples)
                self.assertEqual(samples[-1], 21)
            self.assertEqual([call.args[1] for call in ack.call_args_list],
                             [{"request_id": rid, "status": "applied", "after_pct": 62}])
        events = [json.loads(line) for line in self.trace.read_text().splitlines()]
        self.assertEqual(sum(e.get("method") == "session/load" for e in events), 3 if load_session else 0)
        self.assertEqual(sum(e.get("method") == "session/new" for e in events), 1 if load_session else 4)
        prompts = [e["params"]["prompt"][0]["text"] for e in events if e.get("method") == "session/prompt"]
        self.assertEqual(len(prompts), 3)
        self.assertEqual(prompts[0], "/compact")
        self.assertIn("first normal turn", prompts[1])
        self.assertIn("second normal turn", prompts[2])

    def test_manual_auto_and_first_normal_measurement_over_http(self):
        handle = "agy-test"
        owner, agent, cfg = self.identity(handle)
        self.fake([*({"update": {**USAGE, "used": pct}} for pct in (62, 21)),
                   {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}],
                  handshake={"session/new": {"before": [{"update": COMMANDS}]}}, compactSteps=[{"update": USAGE}])

        async def exercise():
            w = Session(cfg, asyncio.Event())
            try:
                await w.connect()
                w.compaction.set_policy(65, "initial")
                w.context_pct = 86
                await w.beat(False)
                stale = w.presence(True, False)
                response = self.api(owner, "POST", f"admin/principals/{agent.pid}/compact", {})
                rid = response["compact"]["request_id"]
                self.assertEqual(w.client.me()["compact_control"]["request"]["request_id"], rid)
                await w.ready_for_turn(refresh=True)
                row = self.app.compact_view(agent.pid)
                self.assertEqual((row["request_id"], row["status"], row["before_pct"], row["after_pct"]),
                                 (rid, "applied", 86, None))
                await w.checkin(stale)
                self.assertIsNone(self.app.compact_view(agent.pid)["after_pct"])
                await w.adapter.prompt("[measured]\nfixture")
                self.assertEqual(w.context_pct, 21)
                self.assertFalse(w.compaction.paused)
                self.assertEqual(w.compaction.last["after_pct"], 62)
                await w.checkin(w.presence(True, False))
                self.assertIsNone(self.app.compact_view(agent.pid)["after_pct"])
                await w.beat(True)
                self.assertEqual(self.app.compact_view(agent.pid)["after_pct"], 62)
                self.assertEqual(self.app.presence_view(agent.pid)["status"]["context_pct"], 21)
                self.assertEqual(self.app.compact_view(agent.pid)["after_pct"], 62)
                w.compaction.set_policy(65, "fixture")
                w.cfg["auto_compact_min_turns"] = 1
                w.context_pct = 65
                await w.ready_for_turn(refresh=True)
                row = self.app.compact_view(agent.pid)
                self.assertEqual((row["origin"], row["status"], row["before_pct"]), ("auto", "applied", 65))
                self.assertTrue(row["request_id"].startswith("ca_"))
            finally:
                await w.adapter.close()
            # Start the normal host on the same durable session, then update it through its local socket.
            root, configs = config.load(migrate=True)
            host_task = asyncio.create_task(host.run(root, configs))
            try:
                async def wait_for_idle():
                    while True:
                        try:
                            live = await asyncio.to_thread(host.request, root, "inspect", handle)
                            if live.get("phase") == "idle":
                                return
                        except (FileNotFoundError, ConnectionRefusedError):
                            pass
                        await asyncio.sleep(.05)
                await asyncio.wait_for(wait_for_idle(), 25)
                await asyncio.to_thread(self.cli, "auto-compact", handle, "75")
                live = await asyncio.to_thread(host.request, root, "inspect", handle)
                self.assertEqual(live["compaction"]["policy"][0], 75)
                report = (await asyncio.to_thread(self.cli, "status")).stdout.splitlines()
                status = dict(zip(report[0].split("\t"), report[1].split("\t")))
                self.assertEqual((status["AUTO COMPACT"], status["PAUSED"]), ("75%", "no"))
                self.assertIn("auto 65%", status["LAST COMPACTION"])
            finally:
                try:
                    await asyncio.to_thread(host.request, root, "stop")
                finally:
                    await asyncio.wait_for(host_task, 15)
        asyncio.run(exercise())


class OperatorTests(Isolated, unittest.TestCase):
    def test_cli_threshold_override_and_off(self):
        self.definition["providers"]["agy"]["auto_compact_pct"] = 65
        self.save_config()
        def cfg():
            return config.validate(config.read_host())["agy-test"]
        self.assertEqual(cfg()["auto_compact_pct"], 65)
        for raw in ("49", "96", "true", "50.5"):
            self.assertNotEqual(self.cli("auto-compact", "agy-test", raw, check=False).returncode, 0)
        for raw, expected in [("50", 50), ("95", 95), ("off", None)]:
            self.cli("auto-compact", "agy-test", raw)
            self.assertEqual(cfg()["auto_compact_pct"], expected)
        self.assertIsNotNone(cfg()["auto_compact_revision"])
