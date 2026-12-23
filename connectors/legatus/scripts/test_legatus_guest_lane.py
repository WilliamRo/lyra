"""Task #367: exercise the host boundary with real loopback transports and isolated profiles."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_legatus_openai_local as local
import test_legatus_claude as claude
from legatuslib import config, guest, identity, lane_guard
from legatuslib.claude import ClaudeSession
from legatuslib.connector import LyraError, store
from legatuslib.jsonrpc import TransportError
from legatuslib.policy import delivery_tier
from legatuslib.session import Session, turn_policy
from legatuslib.versions import Incompatible


def block(payload):
    fence = chr(96) * 3
    return fence + "lyra-widget-result\n" + json.dumps(payload) + "\n" + fence


class PolicyTests(unittest.TestCase):
    def test_server_ceiling_and_partition(self):
        sender = {"kind": "owner", "id": 3}
        msg = {"sender": sender, "id": 1}
        capped = dict(msg, authority="guest")
        action = dict(msg, widget_action={"authority": "guest"})
        plain = dict(msg, sender={"kind": "guest", "id": 4}, authority="owner")
        self.assertEqual([delivery_tier(m) for m in (msg, capped, action, plain)], ["owner", "guest", "guest", "guest"])
        self.assertEqual(turn_policy(dict(permission_policy="full_access"), "owner", "guest"), "deny_all")
        locked = dict(permission_policy="allow_all", teammate_policy="deny_all", guest_policy="read_only")
        self.assertEqual(turn_policy(locked, "agent", "guest"), "deny_all")
        batch = [(m, None) for m in (msg, capped, plain, plain, action, msg)]
        self.assertEqual(list(map(len, Session._partition_guest_batches(batch))), [1, 1, 2, 1, 1])
        for kind in ("codex", "kimi", "agy", "acp"):
            for policy in ("read_only", "deny_all"):
                worker = SimpleNamespace(adapter=SimpleNamespace(enforces_read_permission=True),
                                         cfg=dict(kind=kind, guest_policy=policy), _guest_locked=False)
                self.assertFalse(Session._guest_turns_capability(worker, True))

    def test_raw_and_normalized_tripwires(self):
        for frame in ({"type": "control_request"}, {"kind": "tool.started"}, {"type": "file.read"},
                      {"kind": "permission.request"}, {"kind": "command"}, {"type": "approval"},
                      {"event": {"content_block": {"type": "server_tool_use"}}},
                      {"choices": [{}, {"delta": {"function_call": {"name": "read"}}}]}):
            guard = guest.Guard(Mock())
            guard.event({"kind": "message.final", "text": "unsafe draft"})
            with self.assertRaises(TransportError):
                guard("in", frame)
            self.assertTrue(guard.tripped)
            self.assertFalse(guard.text)

    def test_widget_revocation_and_stale_state_fail_closed(self):
        msg = {"sender": {"id": 2, "kind": "owner"}, "id": 3, "conversation_id": 4, "authority": "guest",
               "message_kind": "widget_action", "widget_message_id": 5, "body": "do not trust identifiers here",
               "widget_action": {"widget_message_id": 5, "actor": {"id": 2}, "id": 6, "status": "pending",
                                 "action": "vote"}}
        worker = SimpleNamespace(principal={"id": 7}, client=Mock(), drafts=Mock())
        members = [{"id": pid, "status": "admitted"} for pid in (2, 7)]
        worker.client.conversations.return_value = {"conversations": [{"id": 4, "read_only": False, "members": members}]}
        worker.client.conversation_messages.return_value = dict(conversation_id=4, read_only=False, messages=[msg])
        state = dict(message_id=5, mode="live", ended=False, controller={"id": 7}, viewer={"id": 7, "is_controller": True},
                     public={"votes": 0}, rev=1, private={"key": "private-canary"}, recent_chat=["history-canary"])
        worker.client.widget_state.return_value = state
        bound, prompt = guest.prepare(worker, [msg])
        self.assertNotIn("private-canary", prompt)
        self.assertNotIn("history-canary", prompt)
        worker.drafts.read.return_value = block(dict(bound, public={"votes": 1}))
        for changes in ({"rev": 2}, {"ended": True}, {"controller": {"id": 8}}, {"message_id": 3}):
            worker.client.widget_state.return_value = dict(state, **changes)
            with self.assertRaises(guest.Denied):
                guest.execute(worker, 3, {"guest_binding": bound})
        worker.client.widget_state.return_value = state
        msg["widget_action"]["status"] = "withdrawn"
        with self.assertRaises(guest.Denied):
            guest.execute(worker, 3, {"guest_binding": bound})
        msg["widget_action"]["actor"]["id"] = 9
        with self.assertRaises(guest.Denied):
            guest.execute(worker, 3, {"guest_binding": bound})
        self.assertTrue(all(not c.kwargs for c in worker.client.widget_state.call_args_list))

    def test_closed_schema_and_binding(self):
        bound = dict(conversation_id=1, message_id=2, actor_id=3, widget_message_id=4, action_id=5, expected_rev=6)
        first = block(dict(bound, public={"score": 2}))
        self.assertEqual(guest.decision(first, bound), {"ack_actions": [5], "public": {"score": 2}})
        self.assertEqual(guest.decision(block(dict(bound, reject="invalid")), bound),
                         {"reject_actions": [{"id": 5, "reason": "invalid"}]})
        invalid = [first + first, first + "other", first.replace('"score": 2', '"score": 1,"score": 2'),
                   block(dict(bound, public={}, html="bad")), block(dict(bound, reject="", public={})),
                   block(dict(bound, public={"score": float("nan")})), block(dict(bound, public={"s": "x"*17000}))]
        for key in bound:
            invalid.extend(block({**bound, key: value, "public": {}}) for value in (True, 100, "1", None))
        for item in invalid:
            with self.assertRaises(guest.Denied):
                guest.decision(item, bound)


class LocalBoardTests(local.EndToEndSessionIntegrationTests):
    # Reuse only the existing signed-in loopback fixture.
    test_end_to_end_session_turn_persistence_and_auto_compaction = None

    def setUp(self):
        super().setUp()
        project = self.owner_client.call("POST", "/api/v1/projects",
                                         {"name": "Guest lane", "member_ids": [self.pid]})[1]["project"]
        self.conv_id = project["conversation_id"]
        self.route = f"/api/v1/conversations/{self.conv_id}"
        invite = self.owner_client.call("POST", "/api/v1/admin/guests/invites", {
            "label": "Guest", "project_ids": [project["id"]], "can_message_agents": True})[1]
        self.guest = local.board_fixture.Client(self.board_base)
        status, signed = self.guest.call("POST", "/api/v1/auth/guest/signup", {
            "code": invite["code"], "username": "guest367", "password": local.board_fixture.PASSWORD})
        self.assertEqual(status, 200, signed)
        self.cfg = config.load()[1]["qwen-test"]
        self.server.props = {"default_generation_settings": {"n_ctx": 1000}, "model_alias": "qwen4-35b-a3b"}

    def worker(self):
        return Session(self.cfg, asyncio.Event(), local_pool_cache=local.LocalPoolCache())

    def send(self, client, text):
        status, result = client.call("POST", self.route + "/messages", {"body": "@qwen-test " + text})
        self.assertEqual(status, 200, result)
        return result["message"]

    def replies(self, mid):
        return [m["body"] for m in self.owner_client.call("GET", self.route + "/messages")[1]["messages"]
                if (m.get("reply_to") or {}).get("id") == mid]

    def test_owner_compaction_guest_owner_restart(self):
        async def once():
            worker = self.worker()
            self.assertTrue(await asyncio.wait_for(worker.run(once=True), 20))
            return worker

        self.send(self.owner_client, "owner-canary")
        self.server.push({"content": "private answer", "usage": {"prompt_tokens": 800, "completion_tokens": 90}},
                         {"content": "owner-secret-summary"})
        first = asyncio.run(once())
        hist = first.directory / "openai-local-history.json"
        before = hist.read_bytes()
        self.assertEqual(json.loads(before)["summary"], "owner-secret-summary")
        mid = self.send(self.guest, "guest-canary")["id"]
        self.server.clear_requests()
        self.server.push({"content": "public answer"})
        with patch.object(identity, "cli_turn", side_effect=AssertionError), \
             patch.object(Session, "prepare_claim_model", side_effect=AssertionError), \
             patch.object(Session, "_prepare_memory", side_effect=AssertionError):
            worker = asyncio.run(once())
        self.assertEqual(self.replies(mid), ["public answer"], store.ledger_get(worker.handle, mid))
        self.assertEqual(hist.read_bytes(), before)
        post, = [r["body"] for r in self.server.requests if r["method"] == "POST"]
        self.assertNotIn("tools", post)
        self.assertEqual(post["tool_choice"], "none")
        self.assertEqual([m["role"] for m in post["messages"]], ["system", "user"])
        self.assertIn("guest-canary", json.dumps(post))
        for value in ("owner-canary", "owner-secret-summary", "private answer", "LYRA_LINK", worker.header_tag):
            if value:
                self.assertNotIn(value, json.dumps(post))
        self.server.clear_requests()
        self.send(self.owner_client, "follow-up")
        self.server.push({"content": "owner answer"})
        asyncio.run(once())
        posts = json.dumps([r["body"] for r in self.server.requests if r["method"] == "POST"])
        self.assertIn("owner-secret-summary", posts)
        self.assertNotIn("guest-canary", posts)
        self.assertNotIn("public answer", posts)

    def test_tool_attempt_lockout_and_reprobe(self):
        mid = self.send(self.guest, "inspect")["id"]
        self.server.push({"tool_calls": [{"id": "x", "name": "read_file", "arguments": {"path": "abc"}}]})

        async def run():
            worker = self.worker()
            with patch.object(worker.client, "send") as alert:
                await worker.run(once=True)
                self.assertEqual(alert.call_args.args[0], "owner")
            self.assertTrue(worker.guest_lock.exists())
            self.assertFalse(worker.presence(True, False)["capabilities"]["guest_turns"])
            self.assertFalse(worker.presence(True, False)["capabilities"]["widget_bot_wakes_v1"])
            self.assertEqual(store.ledger_get(worker.handle, mid)["outcome"], "guest_denied")
            fresh = self.worker()
            self.assertFalse(fresh.presence(True, False)["capabilities"]["guest_widget_actions"])
            self.assertFalse(fresh.presence(True, False)["capabilities"]["widget_bot_wakes_v1"])
            self.server.push({"content": "wrong"}, {"content": "OK"})
            await fresh.verify_guest_lane()
            self.assertTrue(fresh._guest_locked)
            await fresh.verify_guest_lane()
            self.assertFalse(fresh._guest_locked)
            caps = fresh.presence(True, False)["capabilities"]
            self.assertIs(caps["guest_turns"], True)
            self.assertEqual(caps["guest_tool_mode"], "none")
            self.assertIs(caps["guest_widget_actions"], True)
            self.assertIs(caps["widget_bot_wakes_v1"], True)
            from lyra_server.registry import clean_capabilities
            self.assertIs(clean_capabilities(caps)["guest_turns"], True)
            self.assertIs(clean_capabilities(caps)["widget_bot_wakes_v1"], True)
            self.assertEqual(self.replies(mid), [])

        asyncio.run(asyncio.wait_for(run(), 20))

    def test_an_idle_lane_trip_leaves_the_guest_service_running(self):
        async def run():
            worker = self.worker()
            await worker.connect()
            try:
                self.server.push({"tool_calls": [{"id": "x", "name": "read_file", "arguments": {"path": "abc"}}]})
                idle = guest.Guard(Mock(), "idle")
                with self.assertRaises(TransportError) as stopped:
                    await guest.infer(worker, "openai_local", "digest-canary", idle, system="idle-system-canary")
                self.assertEqual((idle.tripped, str(stopped.exception)), (True, "idle_tool_event"))
                self.assertFalse(worker._guest_locked)
                self.assertFalse(worker.guest_lock.exists())
                self.assertIs(worker.presence(True, False)["capabilities"]["guest_turns"], True)
                post = [r["body"] for r in self.server.requests if r["method"] == "POST"][-1]
                self.assertEqual([m["content"] for m in post["messages"]], ["idle-system-canary", "digest-canary"])
            finally:
                await worker.adapter.close()
            mid = self.send(self.guest, "still there?")["id"]
            self.server.push({"content": "yes"})
            await self.worker().run(once=True)
            self.assertEqual(self.replies(mid), ["yes"])

        asyncio.run(asyncio.wait_for(run(), 20))

    def test_an_unknown_frame_costs_one_guest_turn_but_no_quarantine(self):
        async def run():
            mid = self.send(self.guest, "first")["id"]
            self.server.push({"content": "must not deliver"})
            worker = self.worker()
            with patch.object(lane_guard, "_LOCAL_DELTA", lane_guard._LOCAL_DELTA - {"content"}), \
                 patch.object(worker.client, "send") as alert, self.assertLogs("legatuslib.lane_guard", "WARNING") as logs:
                await worker.run(once=True)
            self.assertIn("delta:content", logs.output[0])
            alert.assert_not_called()
            self.assertFalse(worker.guest_lock.exists())
            self.assertEqual(store.ledger_get(worker.handle, mid)["outcome"], "guest_denied")
            self.assertEqual(self.replies(mid), [])
            again = self.send(self.guest, "second")["id"]
            self.server.push({"content": "back again"})
            await self.worker().run(once=True)
            self.assertEqual(self.replies(again), ["back again"])

        asyncio.run(asyncio.wait_for(run(), 20))

    def test_widget_lost_receipt_and_recheck(self):
        async def run():
            worker = self.worker()
            await worker.connect()
            try:
                wid = worker.client.widget_send(self.conv_id, {"mode": "live", "title": "Test", "summary": "Ready",
                                                             "html": "<p>Example</p>"})["message"]["id"]
                url = f"/api/v1/messages/{wid}/widget/actions"
                status, data = self.guest.call("POST", url, {"action": "mark", "client_action_id": "g367",
                                                           "expected_rev": 1, "payload": {"mark": 1}})
                self.assertEqual(status, 202, data)
                action = data["action"]
                mid = action["action_message_id"]
                msg = worker.client.conversation_messages(self.conv_id, around=mid, limit=1)["messages"][0]
                result = block(dict(guest.binding(msg), expected_rev=1, public={"score": 2}))
                self.server.push({"content": result})
                original = worker.client.widget_state
                edits = []

                def lost(wid, patch=None):
                    state = original(wid, patch)
                    if patch:
                        edits.append(patch)
                        raise LyraError(503, "lost_response")
                    return state

                with patch.object(worker.client, "widget_state", lost), self.assertRaises(LyraError):
                    await worker.step(True)
                self.assertEqual(store.ledger_get(worker.handle, mid)["state"], "reply_pending")
                await asyncio.to_thread(worker.recover)
                self.assertEqual(len(edits), 1)
                self.assertEqual(original(wid)["rev"], 2)
                self.assertEqual(original(wid)["public"], {"score": 2})
                self.assertEqual(store.ledger_get(worker.handle, mid)["state"], "acked")
                self.assertEqual(self.replies(mid), [])
            finally:
                await worker.adapter.close()

        asyncio.run(asyncio.wait_for(run(), 20))


    def test_authority_cap_isolates_owner_envelope_and_parent_events(self):
        async def run():
            worker = self.worker()
            await worker.connect()
            try:
                msg = self.send(self.owner_client, "capped")
                msg["authority"] = "guest"
                worker.adapter._summary = "never-inherit"
                worker.adapter._messages = [{"role": "system", "content": "parent-canary"}]
                self.server.push({"content": "correct"})

                def late(mid, label, bullets):
                    self.assertEqual((label, bullets), ("Working", []))
                    worker.on_event({"kind": "message.final", "text": "parent-canary"})
                    worker.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})

                with patch.object(worker, "report_working", late), patch.object(identity, "cli_turn") as cli:
                    await worker.turn(msg)
                    cli.assert_not_called()
                self.assertEqual(self.replies(msg["id"]), ["correct"])
                self.assertEqual(worker.adapter._messages, [{"role": "system", "content": "parent-canary"}])
                self.assertEqual(worker.adapter._summary, "never-inherit")
                self.assertEqual(worker.adapter._cumulative_usage["requests"], 1)
                post, = [r["body"] for r in self.server.requests if r["method"] == "POST"]
                self.assertNotIn("parent-canary", json.dumps(post))
                self.assertNotIn("never-inherit", json.dumps(post))
            finally:
                await worker.adapter.close()

        asyncio.run(asyncio.wait_for(run(), 20))

    def test_bound_chat_replay_and_new_admission(self):
        async def run():
            worker = self.worker()
            await worker.connect()
            try:
                mid = self.send(self.guest, "tell me")["id"]
                self.server.push({"content": "hello @other"})
                raw = worker.client.reply
                keys = []

                def reply(mid, body, **kwargs):
                    keys.append(kwargs["client_msg_id"])
                    result = raw(mid, body, **kwargs)
                    if len(keys) == 1:
                        raise LyraError(503, "lost_response")
                    return result

                with patch.object(worker.client, "reply", reply), patch.object(worker, "_repair_final") as repair:
                    with self.assertRaises(LyraError):
                        await worker.step(True)
                    self.assertIsNone(store.ledger_get(worker.handle, mid)["hook_session_id"])
                    await asyncio.to_thread(worker.recover)
                    repair.assert_not_called()
                self.assertEqual(len(keys), 2)
                self.assertEqual(keys[0], keys[1])
                self.assertEqual(len(self.replies(mid)), 1)
                self.assertNotIn("@other", self.replies(mid)[0])
                self.assertEqual(store.ledger_get(worker.handle, mid)["state"], "acked")
            finally:
                await worker.adapter.close()

        asyncio.run(asyncio.wait_for(run(), 20))

    def test_cancel_and_steer_never_reenter_parent(self):
        async def run():
            worker = self.worker()
            await worker.connect()
            try:
                for reason in ("steer", "interrupt"):
                    mid = self.send(self.guest, "interrupt this")["id"]
                    started = asyncio.Event()
                    closed = asyncio.Event()

                    async def slow(child, system, text):
                        self.assertIsNot(child, worker.adapter)
                        started.set()
                        try:
                            await asyncio.Event().wait()
                        finally:
                            closed.set()

                    with patch.object(worker.adapter, "cancel", new_callable=AsyncMock) as parent_cancel, \
                         patch.object(local.OpenAILocalSession, "guest_prompt", slow):
                        task = asyncio.create_task(worker.step(True))
                        await asyncio.wait_for(started.wait(), 6)
                        self.assertTrue(await worker.interrupt(reason, expected_mid=mid))
                        await task
                        self.assertTrue(closed.is_set())
                        parent_cancel.assert_not_called()
                    record = store.ledger_get(worker.handle, mid)
                    self.assertEqual(record["state"], "acked")
                    self.assertEqual(len(self.replies(mid)), int(reason == "interrupt"))
            finally:
                await worker.adapter.close()

        asyncio.run(asyncio.wait_for(run(), 20))

    def test_guest_claim_skips_attachments_and_revocation_blocks_reply(self):
        async def run():
            worker = self.worker()
            await worker.connect()
            try:
                mid = self.send(self.guest, "what is here")["id"]
                msg = worker.client.conversation_messages(self.conv_id, around=mid, limit=1)["messages"][0]
                msg["attachments"] = [{"id": 42, "name": "never-show-file"}]
                msg["reply_to"] = {"body": "never-show-quote"}
                self.server.push({"content": "Answer"})
                with patch.object(worker.client, "conversations", return_value={"conversations": []}):
                    await worker.turn(msg)
                post, = [r["body"] for r in self.server.requests if r["method"] == "POST"]
                self.assertNotIn("never-show", json.dumps(post))
                self.assertEqual(store.ledger_get(worker.handle, mid)["outcome"], "guest_denied")
                self.assertFalse(self.replies(mid))
            finally:
                await worker.adapter.close()

        asyncio.run(asyncio.wait_for(run(), 20))

    def test_plain_chat_rejects_singular_lyra_question_fence(self):
        async def run():
            worker = self.worker()
            await worker.connect()
            try:
                mid = self.send(self.guest, "ask something")["id"]
                self.server.push({"content": "```lyra-question\n{}\n```"})
                await worker.step(True)
                self.assertEqual(store.ledger_get(worker.handle, mid)["outcome"], "guest_denied")
                self.assertFalse(self.replies(mid))
            finally:
                await worker.adapter.close()

        asyncio.run(asyncio.wait_for(run(), 20))


class ClaudeGuestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        profile = claude._private_dir(root / "profile")
        claude._write_claude_account(profile)
        self.trace = root / "trace.jsonl"
        parent = ClaudeSession(root, Mock(), policy="full_access", allow_bypass=True,
                               env=dict(config.provider_environment({"kind": "claude", "profile_dir": profile}),
                                        LYRA_LINK_STATE_DIR="not-for-child", WORKER_CANARY="never-copy"))
        parent.enforces_read_permission = True
        parent.session_id = "never-resume"
        self.worker = SimpleNamespace(adapter=parent, argv=[str(claude._make_wrapper(root))],
                                      cfg={"profile_dir": str(profile)})
        self.guard = guest.Guard(Mock())

    async def isolated(self, **script):
        # Supply fake CLI instructions after testing the real allowlist at both boundaries.
        allowed = config.claude_guest_env

        def env(values):
            result = allowed(values)
            self.assertNotIn("WORKER_CANARY", result)
            self.assertNotIn("LYRA_LINK_STATE_DIR", result)
            result["LEGATUS_TEST_CLAUDE"] = json.dumps({"trace_file": str(self.trace), "allow_stripped_env": True, **script})
            return result

        with claude._isolated_managed_check(), patch.object(config, "claude_guest_env", env):
            return await asyncio.wait_for(guest.infer(self.worker, "claude", "question", self.guard), 10)

    async def test_fresh_attestation_and_no_resume(self):
        self.assertEqual(await self.isolated(turns=[{"reply_text": "guest-reply"}]), "guest-reply")
        self.assertNotIn("never-resume", self.trace.read_text("utf8"))
        self.assertEqual(self.worker.adapter.session_id, "never-resume")
        self.assertIsNone(self.worker.adapter.connection)
        self.guard.meter.assert_called_once()

    async def test_parent_attestation_cannot_authorize_child(self):
        with self.assertRaises(Incompatible):
            await self.isolated(hook_on_failure_supported=False)
        self.assertFalse(self.guard.text)

    async def test_an_unknown_frame_discards_the_reply(self):
        with self.assertLogs("legatuslib.lane_guard", "WARNING"), self.assertRaises((TransportError, guest.Denied)):
            await self.isolated(turns=[{"wire_fault": "unknown_frames", "reply_text": "must not deliver"}])
        self.assertEqual((self.guard.tripped, self.guard.unknown), (False, "type:future_frame_type"))
        self.assertFalse(self.guard.text)

    async def test_approval_kills_child_before_final(self):
        with self.assertRaises((TransportError, guest.Denied)):
            await self.isolated(turns=[{"tools": [{"name": "Read", "input": {"file_path": "no.txt"}}],
                                        "reply_text": "must not deliver"}])
        self.assertTrue(self.guard.tripped)
        self.assertFalse(self.guard.text)
