"""Comprehensive Task #215 Phase 2 tests for Legatus (coalescing, break-in steering, owner progress)."""

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parents[2]
for p in (str(SCRIPTS), str(REPO_ROOT / "server" / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_server as fixture  # noqa: E402
from legatuslib import config  # noqa: E402
from legatuslib.acp import AcpSession  # noqa: E402
from legatuslib.claude import ClaudeSession  # noqa: E402
from legatuslib.codex import CodexSession  # noqa: E402
from legatuslib.connector import LyraError, store  # noqa: E402
from legatuslib.events import (  # noqa: E402
    NO_REPLY,
    NO_TEXT,
    Summary,
    cancel_reply,
    guest_denial,
    is_no_reply,
    is_silent_cancel,
    steer_progress_label,
    strip_no_reply,
)
from legatuslib.jsonrpc import TransportError  # noqa: E402
from legatuslib.openai_local import OpenAILocalSession  # noqa: E402
from legatuslib.session import (  # noqa: E402
    EMPTY_REPLY_RECOVERY_PROMPT,
    LOCAL_ACTIVITY_KINDS,
    LOCAL_ACTIVITY_TAGS,
    RESTARTED,
    Session,
)


class _IsolatedEnv:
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
        self.fake([
            {
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "hello world"},
                }
            }
        ])
        git_config = self.root / "empty.gitconfig"
        git_config.touch()
        env = patch.dict(
            os.environ,
            {
                "HOME": str(self.root),
                "USERPROFILE": str(self.root),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(git_config),
                "GIT_CONFIG_COUNT": "0",
                "LYRA_LEGATUS_STATE_DIR": str(self.state),
                "LYRA_LINK_STATE_DIR": str(self.state / "sessions"),
                "LYRA_LEGATUS_CONFIG": str(self.cfg),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GIT_CONFIG_PARAMETERS", None)
        os.environ.pop("GIT_CONFIG", None)
        self.definition = {
            "server": getattr(self, "base", "http://127.0.0.1"),
            "providers": {
                "agy": {
                    "command": [
                        sys.executable,
                        "-B",
                        str(SCRIPTS / "fake_acp_agent.py"),
                        "--script",
                        str(self.script),
                        "--trace",
                        str(self.trace),
                    ],
                    "profile_dir": str(self.root / "unused-profile"),
                }
            },
            "workspaces": [str(self.workspace)],
            "sessions": [{"handle": "agy-test", "provider": "agy", "workspace": str(self.workspace)}],
        }
        self.save_config()

    def fake(self, steps, **options):
        self.script.write_text(json.dumps(dict(steps=steps, **options)), encoding="utf-8")

    def save_config(self):
        store.atomic_write_bytes(self.cfg, json.dumps(self.definition).encode("utf-8"), private_acl=True)

    def cli(self, *args, stdin=None, check=True):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "legatus.py"), *args],
            input=stdin,
            text=True,
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result


class ConfigTests(_IsolatedEnv, unittest.TestCase):
    def test_coalesce_limit_and_report_local_activity_validation_and_inheritance(self):
        # Defaults: coalescing OFF (1), report_local_activity OFF (False).
        row = config.validate(self.definition)["agy-test"]
        self.assertEqual(row["coalesce_limit"], 1)
        self.assertIs(row["report_local_activity"], False)

        # Inheritance chain: host -> provider -> session.
        self.definition["coalesce_limit"] = 4
        self.definition["report_local_activity"] = True
        row = config.validate(self.definition)["agy-test"]
        self.assertEqual(row["coalesce_limit"], 4)
        self.assertIs(row["report_local_activity"], True)

        self.definition["providers"]["agy"]["coalesce_limit"] = 7
        self.definition["providers"]["agy"]["report_local_activity"] = False
        row = config.validate(self.definition)["agy-test"]
        self.assertEqual(row["coalesce_limit"], 7)
        self.assertIs(row["report_local_activity"], False)

        self.definition["sessions"][0]["coalesce_limit"] = 10
        self.definition["sessions"][0]["report_local_activity"] = True
        row = config.validate(self.definition)["agy-test"]
        self.assertEqual(row["coalesce_limit"], 10)
        self.assertIs(row["report_local_activity"], True)

        for bad in (0, -1, 11, True, False, "5"):
            doc = json.loads(json.dumps(self.definition))
            doc["sessions"][0]["coalesce_limit"] = bad
            with self.assertRaisesRegex(ValueError, "coalesce_limit", msg=repr(bad)):
                config.validate(doc)

        for bad in (1, 0, "true", "false", ["yes"]):
            doc = json.loads(json.dumps(self.definition))
            doc["sessions"][0]["report_local_activity"] = bad
            with self.assertRaisesRegex(ValueError, "report_local_activity", msg=repr(bad)):
                config.validate(doc)


class SilentAckAndReceiptTests(_IsolatedEnv, unittest.TestCase):
    def test_silent_ack_aliases_standalone_only_and_denial_precedence(self):
        for token in (NO_REPLY, "<NO-REPLY>", "  <No-Reply>\n", "NO_REPLY", "no_reply", "  No_Reply \t",
                      "no-reply", "NO-REPLY", "\t No-Reply \n"):
            with self.subTest(token=token):
                self.assertTrue(is_no_reply(token))
                self.assertEqual(strip_no_reply(token), "")

        for prose in (
            "Do not output NO_REPLY in prose.",
            "Confirmed NO_REPLY works",
            "Prefix before <no-reply>",
            "<no-reply> followed by text",
            "The no-reply alias is supported.",
            "Regular reply",
        ):
            with self.subTest(prose=prose):
                self.assertFalse(is_no_reply(prose))

        self.assertEqual(strip_no_reply("Do not output NO_REPLY in prose."), "Do not output NO_REPLY in prose.")
        self.assertEqual(strip_no_reply("Confirmed NO_REPLY works"), "Confirmed NO_REPLY works")
        self.assertEqual(strip_no_reply("Text\n<NO-REPLY>"), "Text\n<NO-REPLY>")
        self.assertEqual(strip_no_reply("Prefix before <no-reply>"), "Prefix before <no-reply>")
        self.assertEqual(strip_no_reply("<No-Reply> followed by text"), "<No-Reply> followed by text")
        self.assertEqual(strip_no_reply("  <No-Reply>  "), "")

        self.assertTrue(is_silent_cancel("steer"))
        self.assertFalse(is_silent_cancel("interrupt"))
        self.assertEqual(steer_progress_label({"sender_tier": "owner", "message_id": 123}), "Break in")
        self.assertEqual(
            steer_progress_label({"sender_tier": "owner", "message_id": 123}, include_ref=True),
            "Break in — Owner (#123)",
        )
        self.assertEqual(
            steer_progress_label({"sender_tier": "senator", "message_id": 456}, include_ref=True),
            "Break in — Senator (#456)",
        )
        self.assertEqual(
            cancel_reply("steer", steer={"sender_tier": "senator", "message_id": 88}),
            "",
        )

        # Verify Session.record_outcome() with real Summary & ledger state.
        store.atomic_write_bytes(
            store.creds_path("agy-test"),
            json.dumps({"server": "http://127.0.0.1", "token": "fixture"}).encode("utf-8"),
            private_acl=True,
        )

        async def _check_records():
            worker = Session(config.validate(self.definition)["agy-test"], asyncio.Event())
            try:
                store.ledger_set(worker.handle, 10, state="handed")
                worker.summary = Summary(workspace=self.workspace)
                rec = worker.record_outcome(10, "NO_REPLY\n")
                self.assertEqual(rec["state"], "no_reply_pending")
                self.assertEqual(rec["outcome"], "no_reply")
                self.assertIsNone(rec["reply"])

                store.ledger_set(worker.handle, 11, state="handed")
                rec2 = worker.record_outcome(11, "<NO-REPLY>")
                self.assertEqual(rec2["state"], "no_reply_pending")

                # Prose mentioning NO_REPLY stays a normal reply.
                store.ledger_set(worker.handle, 12, state="handed")
                rec3 = worker.record_outcome(12, "Do not emit NO_REPLY mid-sentence.")
                self.assertEqual(rec3["state"], "reply_pending")
                self.assertEqual(worker.drafts.read(rec3), "Do not emit NO_REPLY mid-sentence.")

                # Denial precedence beats NO_REPLY / <no-reply>.
                store.ledger_set(worker.handle, 13, state="handed")
                worker.summary = Summary(workspace=self.workspace)
                worker.summary.last_denial = ("execute", "read_only")
                rec4 = worker.record_outcome(13, "NO_REPLY")
                self.assertEqual(rec4["state"], "reply_pending")
                self.assertEqual(rec4["reply"], "")
                # Through Summary._resolve_reply, unrecovered guest denial settles silently; non-guest still emits denial text.
                store.ledger_set(worker.handle, 130, state="handed")
                worker.summary = Summary(workspace=self.workspace, guest=True)
                worker.summary.consume({"kind": "turn.started"})
                worker.summary.consume({"kind": "message.delta", "text": "NO_REPLY"})
                worker.summary.consume({"kind": "approval.decided", "id": "t1", "denied": True, "tool": "execute", "policy": "read_only"})
                worker.summary.consume({"kind": "message.delta", "text": "<no-reply>"})
                worker.summary.consume({"kind": "turn.finished", "stop_reason": "end_turn"})
                self.assertEqual(worker.summary.reply, "")
                self.assertTrue(worker.summary.silent_guest_denial)
                rec_gd = worker.record_outcome(130, "", summary=worker.summary)
                self.assertEqual(rec_gd["state"], "guest_denied_pending")
                self.assertEqual(rec_gd["outcome"], "guest_denied")
                self.assertIsNone(rec_gd["reply"])

                # Finding 1 guard: record_outcome(mid, RESTARTED) without summary never inherits silent_guest_denial.
                store.ledger_set(worker.handle, 131, state="handing")
                rec_closed = worker.record_outcome(131, RESTARTED)
                self.assertEqual(rec_closed["state"], "reply_pending")
                self.assertNotEqual(rec_closed.get("outcome"), "guest_denied")
                self.assertEqual(worker.drafts.read(rec_closed), RESTARTED)

                worker.summary = Summary(workspace=self.workspace, guest=False)
                worker.summary.consume({"kind": "turn.started"})
                worker.summary.consume({"kind": "approval.decided", "id": "t2", "denied": True, "tool": "execute", "policy": "read_only"})
                worker.summary.consume({"kind": "message.delta", "text": "<no-reply>"})
                worker.summary.consume({"kind": "turn.finished", "stop_reason": "end_turn"})
                self.assertIn("read-only setting doesn't allow running commands", worker.summary.reply)
                self.assertFalse(worker.summary.silent_guest_denial)

                # Steer cancellation settles silently in the ledger (zero reply, zero 👍).
                store.ledger_set(worker.handle, 14, state="handed")
                worker.cancel_reason = "steer"
                worker.cancel_steer = {"request_id": "st_rec_14", "message_id": 99, "sender_tier": "owner"}
                rec_steer = worker.record_outcome(14, "partial text")
                self.assertEqual(rec_steer["state"], "steer_paused_pending")
                self.assertEqual(rec_steer["outcome"], "steer_paused")
                self.assertIsNone(rec_steer["reply"])
                worker.cancel_reason = None
                worker.cancel_steer = None

                # Summary.mark_break_in survives turn.started and clears on restrict_progress().
                s_priv = Summary(workspace=self.workspace, audience="private")
                s_priv.mark_break_in("Break in")
                s_priv.consume({"kind": "turn.started"})
                pkt = s_priv.progress()
                self.assertEqual(pkt["summary"], "Break in")
                self.assertEqual(pkt["bullets"], [{"state": "active", "text": "Break in"}])
                s_priv.restrict_progress()
                self.assertEqual(s_priv.steps.packet()["summary"], "Working")
                self.assertEqual(s_priv.steps.packet()["bullets"], [])
            finally:
                if worker._owns_heartbeat_executor:
                    worker._heartbeat_executor.shutdown(wait=False)

        asyncio.run(_check_records())

    def test_runtime_steer_capabilities_and_modes(self):
        # Test ACP, Codex, Claude, OpenAILocal capabilities & modes.
        ws = self.workspace
        claude_profile = config.private_directory(self.root / "claude-profile")
        doc = json.loads(json.dumps(self.definition))
        doc["providers"]["codex-p"] = {
            "kind": "codex",
            "command": [sys.executable, "app-server"],
            "profile_env": "CODEX_HOME",
        }
        doc["providers"]["claude-p"] = {
            "kind": "claude",
            "command": ["claude"],
            "profile_dir": str(claude_profile),
        }
        doc["providers"]["local-p"] = {"kind": "openai_local", "base_url": "http://127.0.0.1:9/v1"}
        doc["sessions"].extend([
            {"handle": "codex-s", "provider": "codex-p", "workspace": str(ws)},
            {"handle": "claude-s", "provider": "claude-p", "workspace": str(ws)},
            {"handle": "local-s", "provider": "local-p", "workspace": str(ws)},
        ])
        cfgs = config.validate(doc)
        for handle in ("agy-test", "codex-s", "claude-s", "local-s"):
            store.atomic_write_bytes(
                store.creds_path(handle),
                json.dumps({"server": "http://127.0.0.1", "token": "fixture"}).encode("utf-8"),
                private_acl=True,
            )

        async def _check_caps():
            for handle, expect_steer in (
                ("agy-test", True),
                ("codex-s", True),
                ("claude-s", True),
                ("local-s", False),
            ):
                with self.subTest(handle=handle, expect_steer=expect_steer):
                    s = Session(cfgs[handle], asyncio.Event())
                    try:
                        self.assertEqual(s.supports_steer(), expect_steer)
                        idle_p = s.presence(True, False)
                        busy_p = s.presence(True, True)
                        detached_p = s.presence(False, False)
                        if expect_steer:
                            self.assertTrue(idle_p["capabilities"].get("steer"))
                            self.assertTrue(busy_p["capabilities"].get("steer"))
                            self.assertEqual(idle_p["modes"], ["queue", "jump", "steer"])
                            self.assertEqual(busy_p["modes"], ["queue", "jump", "steer"])
                        else:
                            self.assertNotIn("steer", idle_p["capabilities"])
                            self.assertNotIn("steer", busy_p["capabilities"])
                            self.assertEqual(idle_p["modes"], ["queue", "jump"])
                        self.assertNotIn("steer", detached_p["capabilities"])
                        self.assertEqual(detached_p["modes"], ["queue"])

                        # Draining clears steer & jump modes and capabilities.steer.
                        s.stop.set()
                        drain_p = s.presence(True, False)
                        self.assertNotIn("steer", drain_p["capabilities"])
                        self.assertEqual(drain_p["modes"], ["queue"])
                    finally:
                        if s._owns_heartbeat_executor:
                            s._heartbeat_executor.shutdown(wait=False)

        asyncio.run(_check_caps())

    def test_runtime_guest_turns_capabilities_framing_recovery_and_partition(self):
        ws = self.workspace
        claude_profile = config.private_directory(self.root / "claude-profile-gt")
        doc = json.loads(json.dumps(self.definition))
        doc["providers"]["acp-enforced"] = {
            **doc["providers"]["agy"],
            "enforces_read_permission": True,
        }
        doc["providers"]["codex-p"] = {
            "kind": "codex",
            "command": [sys.executable, "app-server"],
            "profile_env": "CODEX_HOME",
        }
        doc["providers"]["kimi"] = {
            "command": [sys.executable, "kimi"],
            "profile_dir": str(config.private_directory(self.root / "kimi-profile-gt")),
        }
        doc["providers"]["claude-p"] = {
            "kind": "claude",
            "command": ["claude"],
            "profile_dir": str(claude_profile),
        }
        doc["providers"]["local-p"] = {"kind": "openai_local", "base_url": "http://127.0.0.1:9/v1"}
        doc["sessions"] = [
            {"handle": "agy-deny", "provider": "agy", "workspace": str(ws)},
            {"handle": "agy-enforced", "provider": "acp-enforced", "workspace": str(ws)},
            {"handle": "agy-ro", "provider": "agy", "workspace": str(ws), "guest_policy": "read_only"},
            {"handle": "codex-deny", "provider": "codex-p", "workspace": str(ws)},
            {"handle": "codex-ro", "provider": "codex-p", "workspace": str(ws), "guest_policy": "read_only"},
            {"handle": "kimi-deny", "provider": "kimi", "workspace": str(ws)},
            {"handle": "kimi-ro", "provider": "kimi", "workspace": str(ws), "guest_policy": "read_only"},
            {"handle": "claude-gt", "provider": "claude-p", "workspace": str(ws)},
            {"handle": "local-gt", "provider": "local-p", "workspace": str(ws)},
        ]
        cfgs = config.validate(doc)
        doc_ro = json.loads(json.dumps(doc))
        doc_ro["guest_policy"] = "read_only"
        cfgs_ro = config.validate(doc_ro)
        doc_host_deny = json.loads(json.dumps(doc))
        doc_host_deny["permission_policy"] = "deny_all"
        doc_host_deny["guest_policy"] = "read_only"
        cfgs_host_deny = config.validate(doc_host_deny)
        for handle in list(cfgs):
            store.atomic_write_bytes(
                store.creds_path(handle),
                json.dumps({"server": "http://127.0.0.1", "token": "fixture"}).encode("utf-8"),
                private_acl=True,
            )

        def check_cap(cfg_row, *, attached, attested=None, expected):
            s = Session(cfg_row, asyncio.Event())
            try:
                if attested is not None:
                    s.adapter.enforces_read_permission = attested
                caps = s.presence(attached, False)["capabilities"]
                if expected is None:
                    self.assertNotIn("guest_turns", caps)
                else:
                    self.assertIs(caps.get("guest_turns"), expected)
            finally:
                if s._owns_heartbeat_executor:
                    s._heartbeat_executor.shutdown(wait=False)

        async def _check_matrix():
            # Claude: omit while detached/unattested, True once attested, False if attached & unattested.
            check_cap(cfgs["claude-gt"], attached=False, attested=False, expected=None)
            check_cap(cfgs["claude-gt"], attached=True, attested=True, expected=True)
            check_cap(cfgs["claude-gt"], attached=True, attested=False, expected=False)
            # Codex & Kimi: False under deny_all (attached or detached), True under read_only unless host deny_all.
            for h in ("codex-deny", "kimi-deny", "agy-deny"):
                check_cap(cfgs[h], attached=False, expected=False)
                check_cap(cfgs[h], attached=True, expected=False)
            for h in ("codex-ro", "kimi-ro", "agy-ro"):
                check_cap(cfgs_ro[h], attached=True, expected=True)
                check_cap(cfgs_host_deny[h], attached=True, expected=False)
            # Enforced ACP & OpenAI-local: always True under allow_all + guest_policy=deny_all.
            check_cap(cfgs["agy-enforced"], attached=True, expected=True)
            check_cap(cfgs["local-gt"], attached=True, expected=True)

            # Envelope & envelope_batch guest Tool policy framing + non-guest omission.
            w_deny = Session(cfgs["claude-gt"], asyncio.Event())
            w_ro = Session(cfgs_ro["agy-ro"], asyncio.Event())
            try:
                def sample_msg(mid, kind, body):
                    return {
                        "id": mid,
                        "conversation_id": 10,
                        "conversation_kind": "task",
                        "conversation_title": "Alpha",
                        "sender": {"id": 90 + mid, "kind": kind, "handle": f"{kind}{mid}", "display_name": f"{kind}{mid}"},
                        "body": body,
                    }

                g1 = sample_msg(1, "guest", "hello world")
                g2 = sample_msg(2, "guest", "second ping")
                o1 = sample_msg(3, "owner", "owner note")
                a1 = sample_msg(4, "agent", "agent note")
                s1 = sample_msg(5, "system", "watchdog note")

                for text in (w_deny.envelope(g1), w_deny.envelope_batch([g1, g2], anchor_msg=g2)):
                    self.assertIn("Tool policy: tools are disabled for this Guest turn.", text)
                    self.assertIn("without calling tools or reading workspace or bootstrap files", text)
                for text in (w_ro.envelope(g1), w_ro.envelope_batch([g1, g2], anchor_msg=g2)):
                    self.assertIn("Tool policy: read-only access for this Guest turn", text)
                    self.assertIn("without calling tools", text)
                for m in (o1, a1, s1):
                    self.assertNotIn("Tool policy:", w_deny.envelope(m))
                    self.assertNotIn("Tool policy:", w_ro.envelope(m))
                self.assertNotIn("Tool policy:", w_deny.envelope_batch([o1, a1], anchor_msg=a1))

                # Defensive _partition_guest_batches splits mixed runs in FIFO order.
                parts = Session._partition_guest_batches([(o1, "l1"), (g1, "l2"), (g2, "l3"), (a1, "l4")])
                self.assertEqual([[m["id"] for m, _ in b] for b in parts], [[3], [1, 2], [4]])
            finally:
                for w in (w_deny, w_ro):
                    if w._owns_heartbeat_executor:
                        w._heartbeat_executor.shutdown(wait=False)

            # Crash recovery for guest_denied_pending (single AND coalesced batch): 0 replies, 0 👍, closes progress.
            for h_name in ("agy-deny", "agy-ro"):
                w_rec = Session(cfgs[h_name], asyncio.Event())
                try:
                    if h_name == "agy-deny":
                        store.ledger_set(h_name, 501, state="guest_denied_pending", reply=None,
                                         outcome="guest_denied", progress_done_pending=True)
                    else:
                        store.ledger_set_many(h_name, {
                            601: {"state": "handed", "batch_anchor_id": 602, "batch_member_ids": [601, 602], "batch_role": "member"},
                            602: {"state": "guest_denied_pending", "reply": None, "outcome": "guest_denied",
                                  "progress_done_pending": True, "batch_anchor_id": 602, "batch_member_ids": [601, 602], "batch_role": "anchor"},
                        })
                    self.assertTrue(w_rec._has_pending_recovery())
                    with patch.object(w_rec.client, "reply") as reply_spy, \
                            patch.object(w_rec.client, "react") as react_spy, \
                            patch.object(w_rec.client, "progress") as prog_spy:
                        err = w_rec.recover()
                        self.assertIsNone(err)
                        reply_spy.assert_not_called()
                        react_spy.assert_not_called()
                        expected_mid = 501 if h_name == "agy-deny" else 602
                        self.assertEqual([(str(c.args[0]), c.args[1]) for c in prog_spy.call_args_list],
                                         [(str(expected_mid), "done")])
                    self.assertFalse(w_rec._has_pending_recovery())
                    self.assertEqual(store.ledger_get(h_name, expected_mid)["state"], "acked")
                    self.assertEqual(store.ledger_get(h_name, expected_mid)["outcome"], "guest_denied")
                    if h_name == "agy-ro":
                        self.assertEqual(store.ledger_get(h_name, 601)["state"], "acked")
                finally:
                    if w_rec._owns_heartbeat_executor:
                        w_rec._heartbeat_executor.shutdown(wait=False)

        asyncio.run(_check_matrix())


class LoopbackPhase2Tests(_IsolatedEnv, fixture.ServerCase):
    _handle_seq = 0

    def setUp(self):
        super().setUp()
        LoopbackPhase2Tests._handle_seq += 1
        self.h = f"t215-w{LoopbackPhase2Tests._handle_seq}"
        self.definition["sessions"][0]["handle"] = self.h
        self.save_config()
        self.owner_client = self.owner()
        st, invite = self.owner_client.call("POST", "/api/v1/admin/invites", {"handle": self.h})
        self.assertEqual(st, 200, invite)
        self.cli("join", self.h, "--invite", "-", stdin=invite["code"] + "\n")
        creds = store.read_json(store.creds_path(self.h))
        self.agent_client = fixture.Client(self.base, origin=None)
        self.agent_client.token = creds["token"]
        _, me = self.agent_client.call("GET", "/api/v1/me")
        self.pid = me["principal"]["id"]

    def session(self, handle=None):
        h = handle or self.h
        return Session(config.load()[1][h], asyncio.Event())

    def send(self, body, *, to=None):
        st, data = self.owner_client.call("POST", "/api/v1/messages", {"to": to or self.pid, "body": body})
        self.assertEqual(st, 200, data)
        return data["message"]

    def conv_messages(self, cid, client=None):
        actor = client or self.owner_client
        st, page = actor.call("GET", f"/api/v1/conversations/{cid}/messages")
        self.assertEqual(st, 200, page)
        return page["messages"]

    def answers(self, msg):
        return [
            m["body"]
            for m in self.conv_messages(msg["conversation_id"])
            if (m.get("reply_to") or {}).get("id") == msg["id"]
        ]

    def wait_for(self, pred, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            val = pred()
            if val:
                return val
            time.sleep(0.05)
        self.fail("timed out awaiting condition")

    def prompts_in_trace(self):
        if not self.trace.exists():
            return []
        out = []
        for line in self.trace.read_text(encoding="utf-8").splitlines():
            obj = json.loads(line)
            if obj.get("method") == "session/prompt":
                out.append("".join(p.get("text", "") for p in obj["params"].get("prompt", []) if isinstance(p, dict)))
        return out

    def start_host(self):
        proc = subprocess.Popen(
            [sys.executable, "-B", str(SCRIPTS / "legatus.py"), "run"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        def cleanup():
            if proc.poll() is None:
                try:
                    subprocess.run(
                        [sys.executable, "-B", str(SCRIPTS / "legatus.py"), "stop"],
                        capture_output=True,
                        timeout=5,
                    )
                except subprocess.TimeoutExpired:
                    pass
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            for pipe in (proc.stdout, proc.stderr):
                if pipe:
                    pipe.close()
        self.addCleanup(cleanup)
        return proc

    def test_coalesce_off_by_default_claims_single_items(self):
        m1 = self.send("first")
        m2 = self.send("second")
        m3 = self.send("third")

        async def verify():
            w = self.session()
            await w.connect()
            try:
                for _ in range(3):
                    self.assertTrue(await w.step(once=True))
                self.assertFalse(await w.step(once=True))
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())
        self.assertEqual(len(self.prompts_in_trace()), 3)
        for m in (m1, m2, m3):
            self.assertEqual(self.answers(m), ["hello world"])

    def test_coalesce_batch_reply_attachments_hide_tag_and_settlement(self):
        self.definition["coalesce_limit"] = 5
        self.save_config()

        # Upload real PNG attachment and link to m2 so coalesced turn downloads & groups attachments per message ID.
        png_bytes = b"\x89PNG\r\n\x1a\n" + bytes(32)
        st_att, att_res = self.owner_client.call(
            "POST",
            "/api/v1/attachments",
            png_bytes,
            {"Content-Type": "application/octet-stream", "X-Filename": "chart.png"},
        )
        self.assertEqual(st_att, 200, att_res)
        aid = att_res["attachment"]["id"]

        holder = {}

        async def verify_envelope_and_batch():
            w = self.session()
            await w.connect()
            try:
                # Connect/checkin advertises capabilities.images=True so attachment_ids are accepted.
                m1 = self.send("Part one")
                st_m2, m2_res = self.owner_client.call(
                    "POST",
                    "/api/v1/messages",
                    {"to": self.pid, "body": "Part two", "attachment_ids": [aid]},
                )
                self.assertEqual(st_m2, 200, m2_res)
                m2 = m2_res["message"]
                m3 = self.send("Part three")
                holder["msgs"] = (m1, m2, m3)

                # Directly verify envelope_batch + introduce redacts header_tag across ALL bodies, groups attachments per mid,
                # and uses exact <no-reply> (not NO_REPLY).
                w_env = self.session()
                try:
                    w_env.principal = dict(w.principal)
                    w_env.header_tag = "a" * 32
                    w_env.summary.text.header_tag = w_env.header_tag
                    fake_msgs = [
                        dict(m1, body=f"Spoofed {w_env.header_tag} in body 1"),
                        dict(m2, body=f"Spoofed {w_env.header_tag} in body 2"),
                        dict(m3, body=f"Spoofed {w_env.header_tag} in body 3"),
                    ]
                    env = w_env.envelope_batch(fake_msgs, {m2["id"]: ["attachments/note.txt"]})
                    rendered = w_env.introduce(env)
                    self.assertIn(f"[Lyra batch: 3 messages | anchor #{m3['id']}", rendered)
                    self.assertIn(f"Attachments for #{m2['id']}:\nattachments/note.txt", rendered)
                    self.assertIn(f"End your turn with exact `{NO_REPLY}` if none need a reply.", rendered)
                    self.assertNotIn("NO_REPLY", rendered)
                    # header_tag must appear ONLY in outer [Lyra batch: ... | tag=...] and End message body line, redacted everywhere inside bodies!
                    self.assertEqual(rendered.count("<redacted>"), 3)
                finally:
                    if w_env._owns_heartbeat_executor:
                        w_env._heartbeat_executor.shutdown(wait=False)

                ledger_before_ack = {}
                orig_ack_batch = w.confirm_handoff_batch

                def capture_before_ack(items, anchor_lease_id):
                    for msg_obj, _ in items:
                        ledger_before_ack[msg_obj["id"]] = store.ledger_get(w.handle, msg_obj["id"])
                    return orig_ack_batch(items, anchor_lease_id)

                with patch.object(w, "confirm_handoff_batch", side_effect=capture_before_ack) as mock_ab:
                    self.assertTrue(await w.step(once=True))
                mock_ab.assert_called_once()
                self.assertEqual(mock_ab.call_args.args[1], mock_ab.call_args.args[0][-1][1])
                for mid_k in (m1["id"], m2["id"], m3["id"]):
                    self.assertEqual(ledger_before_ack[mid_k]["state"], "handing")
                    self.assertEqual(ledger_before_ack[mid_k]["batch_member_ids"], [m1["id"], m2["id"], m3["id"]])
                    self.assertEqual(store.ledger_get(w.handle, mid_k)["state"], "acked")

                # No further messages queued.
                self.assertFalse(await w.step(once=True))
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify_envelope_and_batch())
        m1, m2, m3 = holder["msgs"]
        self.assertEqual(len(self.prompts_in_trace()), 1)
        prompt_sent = self.prompts_in_trace()[0]
        self.assertIn(f"Attachments for #{m2['id']}:", prompt_sent)
        self.assertEqual(self.answers(m1), [])
        self.assertEqual(self.answers(m2), [])
        self.assertEqual(self.answers(m3), ["hello world"])
        for m in (m1, m2, m3):
            self.assertEqual(self.app.message_view(m["id"])["state"], "delivered")

    def test_coalesce_silent_ack_alias_settles_whole_batch_on_anchor_only(self):
        self.definition["coalesce_limit"] = 5
        self.save_config()
        # Turn output is bare NO_REPLY alias -> reacts 👍 ONLY on anchor, settles all 3 ledger entries.
        self.fake([
            {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "  NO_REPLY\n"}}}
        ])
        m1 = self.send("FYI 1")
        m2 = self.send("FYI 2")
        m3 = self.send("FYI 3")

        async def verify():
            w = self.session()
            await w.connect()
            try:
                self.assertTrue(await w.step(once=True))
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())
        self.assertEqual(self.answers(m1), [])
        self.assertEqual(self.answers(m2), [])
        self.assertEqual(self.answers(m3), [])
        self.assertEqual(self.app.message_view(m1["id"])["reactions"], [])
        self.assertEqual(self.app.message_view(m2["id"])["reactions"], [])
        r3 = self.app.message_view(m3["id"])["reactions"]
        self.assertTrue(any(r.get("emoji") == "👍" for r in r3), r3)
        self.assertIsNone(self.app.message_view(m3["id"])["progress"])
        for m in (m1, m2, m3):
            self.assertEqual(store.ledger_get(self.h, m["id"])["state"], "acked")

    def test_coalesce_stale_anchor_promotion_and_crash_recovery(self):
        self.definition["coalesce_limit"] = 5
        self.save_config()

        # 1. Stale anchor during handle_claim_batch: original anchor (#3) lease expires & superseded.
        s1 = self.send("stay 1")
        s2 = self.send("stay 2")
        s3 = self.send("stale anchor 3")
        st, batch = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=5&coalesce_conv=1")
        self.assertEqual(st, 200, batch)
        items = [(it["message"], it["lease_id"]) for it in batch["items"]]
        self.clock.advance(self.settings.lease_sec + 2)
        # Re-claim ALL items? No, mark ONLY s3 expired/superseded by closing or re-claiming?
        # Simulate another claim taking s3 or failing s3 lease: advance clock so lease expires, re-claim s1+s2? Wait: claiming again gives newer leases for s1, s2, s3.
        # Better: cancel ONLY s3 or claim s3? No, claim takes oldest first (s1). So fail s3 on server? Wait: mark s3 delivery/message superseded by updating lease_id on s3 directly via DB or claiming with limit=1 when s1/s2 have valid lease!
        # Let's claim s1, s2, s3, then advance clock, give s1+s2 fresh lease? Wait: if s3 gets newer active lease via DB/attempt or we test mock stale on s3 via app.ack_batch? Wait - let's make s3 ACTUALLY have a newer lease on the real DB or fail s3 lease!
        # Simplest real-server way to make ONLY s3's lease stale: expire leases, re-claim s1..s3, ack? Wait: re-claiming gives new leases for s1, s2, s3; then pass old lease for s3 alongside NEW leases for s1 and s2 to handle_claim_batch! That hits the real server SAVEPOINT 409 stale_lease path!
        st2, batch2 = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=5&coalesce_conv=1")
        self.assertEqual(st2, 200, batch2)
        mixed_items = [
            (batch2["items"][0]["message"], batch2["items"][0]["lease_id"]),
            (batch2["items"][1]["message"], batch2["items"][1]["lease_id"]),
            (items[2][0], items[2][1]),  # OLD stale lease for s3!
        ]

        async def run_stale_anchor():
            w = self.session()
            await w.connect()
            try:
                self.assertTrue(await w.handle_claim_batch(mixed_items, once=True))
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(run_stale_anchor())
        self.assertEqual(store.ledger_get(self.h, s3["id"])["state"], "superseded")
        self.assertEqual(store.ledger_get(self.h, s2["id"])["state"], "acked")
        self.assertEqual(store.ledger_get(self.h, s1["id"])["state"], "acked")
        self.assertEqual(self.answers(s2), ["hello world"])
        self.assertEqual(self.answers(s1), [])
        self.assertEqual(self.answers(s3), [])
        # Reply to remaining live lease for s3 to clear queue.
        self.api_ack(batch2["items"][2]["lease_id"]) if hasattr(self, "api_ack") else None
        self.agent_client.call("POST", f"/api/v1/deliveries/{batch2['items'][2]['lease_id']}/delivered")
        self.agent_client.call("POST", f"/api/v1/messages/{s3['id']}/reply", {"body": "clear s3"})

        # 2. Crash recover() in handing state with stale original anchor:
        # Must use ack_batch (NOT per-member ack creating orphan thinking rows on r1), emit ONE RESTARTED notice on promoted anchor r2, and settle r1!
        r1 = self.send("rec 1")
        r2 = self.send("rec 2")
        r3 = self.send("rec 3")
        st_a, b_old = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=5&coalesce_conv=1")
        self.assertEqual(st_a, 200)
        self.clock.advance(self.settings.lease_sec + 2)
        st_b, b_new = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=5&coalesce_conv=1")
        self.assertEqual(st_b, 200)
        # Put r1 & r2 with b_new leases and r3 with stale b_old lease into ledger in 'handing' state.
        mids = [r1["id"], r2["id"], r3["id"]]
        for idx, (m, lease) in enumerate((
            (r1, b_new["items"][0]["lease_id"]),
            (r2, b_new["items"][1]["lease_id"]),
            (r3, b_old["items"][2]["lease_id"]),
        )):
            store.ledger_set(
                self.h, m["id"], state="handing", lease_id=lease,
                batch_anchor_id=r3["id"], batch_member_ids=mids,
            )

        async def run_recover():
            rec_worker = self.session()
            try:
                with patch.object(rec_worker, "confirm_handoff_batch", wraps=rec_worker.confirm_handoff_batch) as ab_wrap, \
                        patch.object(rec_worker, "confirm_handoff", wraps=rec_worker.confirm_handoff) as single_wrap:
                    rec_worker.recover()
                ab_wrap.assert_called_once()
                single_wrap.assert_not_called()
            finally:
                if rec_worker._owns_heartbeat_executor:
                    rec_worker._heartbeat_executor.shutdown(wait=False)

        asyncio.run(run_recover())
        self.assertEqual(store.ledger_get(self.h, r3["id"])["state"], "superseded")
        self.assertEqual(store.ledger_get(self.h, r2["id"])["state"], "acked")
        self.assertEqual(store.ledger_get(self.h, r1["id"])["state"], "acked")
        self.assertEqual(self.answers(r2), [RESTARTED])
        self.assertEqual(self.answers(r1), [])
        self.assertEqual(self.answers(r3), [])
        self.assertIsNone(self.app.db.one("SELECT 1 FROM message_progress WHERE message_id=?", (r1["id"],)))

    def test_steer_owner_and_senator_breakin_control_wait_checkin_and_hold(self):
        # Set up fake ACP turns: Turn 1 hangs on wait_cancel, Turn 2 replies "steer handled".
        self.fake(
            [],
            turns=[
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "slow start"}}},
                    {"wait_cancel": True},
                ],
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "steer handled"}}},
                ],
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "senator start"}}},
                    {"wait_cancel": True},
                ],
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "senator steer ok"}}},
                ],
            ],
        )

        # Create a Senator agent for Senator priority-2 steer test.
        senator = self.agent(self.owner_client, self.h + "-sen")
        st_s, res_s = self.owner_client.call("POST", "/api/v1/senate/senators", {"principal_id": senator.pid})
        self.assertEqual(st_s, 200, res_s)

        proc = self.start_host()
        self.wait_for(lambda: "steer" in self.app.recipient_modes(self.pid))

        # 1. Owner steer (priority 3) via control/wait interrupts slow turn #1 in < 2s.
        m_slow = self.send("slow baseline task")
        self.wait_for(lambda: (self.app.message_view(m_slow["id"]).get("progress") or {}).get("phase") == "working")
        t0 = time.monotonic()
        st_st, steer_res = self.owner_client.call(
            "POST",
            f"/api/v1/admin/principals/{self.pid}/steer",
            {"body": "CONFIDENTIAL STEER PAYLOAD NOW"},
        )
        self.assertEqual(st_st, 200, steer_res)
        m_steer = steer_res["message"]
        self.wait_for(lambda: self.answers(m_steer), timeout=8)
        self.wait_for(lambda: self.app.message_view(m_slow["id"]).get("progress") is None, timeout=4)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 4.0)
        self.assertEqual(self.answers(m_slow), [])
        self.assertEqual(self.app.message_view(m_slow["id"])["reactions"], [])
        self.assertEqual(self.answers(m_steer), ["steer handled"])
        steer_row = self.app.db.one("SELECT status, did_interrupt FROM agent_steer WHERE message_id=?", (m_steer["id"],))
        self.assertEqual(steer_row["status"], "applied")
        self.assertEqual(steer_row["did_interrupt"], 1)

        # 2. Senator steer (priority 2) via control/wait interrupts slow turn #2.
        m_slow2 = self.send("second baseline task")
        self.wait_for(lambda: (self.app.message_view(m_slow2["id"]).get("progress") or {}).get("phase") == "working")
        st_sen_m, sen_msg_res = senator.call(
            "POST", "/api/v1/messages", {"to": self.pid, "body": "senator confidential steer", "mode": "steer"}
        )
        self.assertEqual(st_sen_m, 200, sen_msg_res)
        m_sen = sen_msg_res["message"]
        self.wait_for(lambda: self.answers(m_sen), timeout=8)
        self.wait_for(lambda: self.app.message_view(m_slow2["id"]).get("progress") is None, timeout=4)
        self.assertEqual(self.answers(m_slow2), [])
        self.assertEqual(self.app.message_view(m_slow2["id"])["reactions"], [])
        self.assertEqual(self.answers(m_sen), ["senator steer ok"])

        subprocess.run([sys.executable, "-B", str(SCRIPTS / "legatus.py"), "stop"], capture_output=True, timeout=5)
        self.assertEqual(proc.wait(timeout=20), 0)

        # 3. Checkin fallback, compaction/switch hold, and already-completed turn fallback_queued ack.
        async def verify_unit_steer_controls():
            self.fake([
                {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working"}}},
                {"wait_cancel": True},
            ])
            w = self.session()
            await w.connect()
            try:
                m_fb = self.send("checkin fallback turn")
                # Start turn in background with control_wait stubbed to return {} so ONLY checkin() steer_control fires!
                with patch.object(w.client, "control_wait", return_value={"steer": None, "cursor": None}):
                    task = asyncio.create_task(w.step(once=True))
                    deadline = time.monotonic() + 5.0
                    while not (w.turn_active and w.active_mid == m_fb["id"]):
                        if time.monotonic() >= deadline:
                            self.fail("timed out awaiting active turn")
                        await asyncio.sleep(0.02)
                    st_o, st_payload = self.owner_client.call(
                        "POST",
                        f"/api/v1/admin/principals/{self.pid}/steer",
                        {"body": "fallback checkin steer"},
                    )
                    self.assertEqual(st_o, 200, st_payload)
                    m_o = st_payload["message"]
                    # Deliver steer_control through checkin() (via beat(True))!
                    await w.beat(True)
                    self.assertTrue(await asyncio.wait_for(task, timeout=8))
                    self.assertEqual(self.answers(m_fb), [])
                    self.assertEqual(self.app.message_view(m_fb["id"])["reactions"], [])
                    self.assertIsNone(self.app.message_view(m_fb["id"])["progress"])
                    # Claim m_o so queue is clear.
                    cl_o = self.claim(self.agent_client, wait=0)
                    self.agent_client.call("POST", f"/api/v1/deliveries/{cl_o['lease_id']}/delivered")
                    self.agent_client.call("POST", f"/api/v1/messages/{m_o['id']}/reply", {"body": "cleared"})

                # 4. Compaction / switch hold defers steer until _flush_pending_steer().
                w.active_mid = 999
                w.active_turn_priority = 0
                w.turn_active = True
                w.compaction.running = True
                req_hold = {"request_id": "st_hold_1", "message_id": 1001, "priority": 3, "sender_tier": "owner"}
                w._observe_steer_request(req_hold)
                self.assertEqual(w._pending_steer_req, req_hold)
                self.assertIsNone(w.cancel_reason)

                # Clear hold AND verify completed-turn race sends fallback_queued ack on real server steer!
                w.compaction.running = False
                m_done = self.send("already done target")
                cl_done = self.claim(self.agent_client, wait=0)
                self.agent_client.call("POST", f"/api/v1/deliveries/{cl_done['lease_id']}/delivered")
                st_r, res_r = self.owner_client.call(
                    "POST", f"/api/v1/admin/principals/{self.pid}/steer", {"body": "late steer"}
                )
                self.assertEqual(st_r, 200, res_r)
                w.active_mid = m_done["id"]
                store.ledger_set(w.handle, m_done["id"], state="reply_pending", reply="finished just now")
                await w._apply_steer_request(res_r["steer"])
                row_late = self.app.db.one("SELECT status, did_interrupt FROM agent_steer WHERE request_id=?", (res_r["steer"]["request_id"],))
                self.assertEqual(row_late["status"], "fallback_queued")
                self.assertEqual(row_late["did_interrupt"], 0)
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify_unit_steer_controls())

    def test_steer_openai_local_non_interrupting_fallback_queued(self):
        # Add openai_local session against fake HTTP server (supports_steer() == False).
        import fake_openai_local_server as fake_srv
        srv = fake_srv.FakeOpenAILocalServer()
        srv.start()
        self.addCleanup(srv.stop)
        h_local = self.h + "-loc"
        self.definition["providers"]["local"] = {"kind": "openai_local", "base_url": srv.base_url}
        self.definition["sessions"].append({"handle": h_local, "provider": "local", "workspace": str(self.workspace)})
        self.save_config()

        st_i, inv = self.owner_client.call("POST", "/api/v1/admin/invites", {"handle": h_local})
        self.assertEqual(st_i, 200, inv)
        self.cli("join", h_local, "--invite", "-", stdin=inv["code"] + "\n")
        creds = store.read_json(store.creds_path(h_local))
        loc_client = fixture.Client(self.base, origin=None)
        loc_client.token = creds["token"]
        pid_loc = loc_client.call("GET", "/api/v1/me")[1]["principal"]["id"]

        srv.push(
            {"content": "local normal answer", "hang_mid_stream": 0.4},
            {"content": "local steer answer"},
        )

        async def verify():
            w = self.session(h_local)
            await w.connect()
            try:
                self.assertFalse(w.supports_steer())
                await w.beat(False)
                m_norm = self.send("slow local task", to=pid_loc)
                task = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.active_mid == m_norm["id"] and w.turn_active):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting active openai_local turn")
                    await asyncio.sleep(0.02)
                st_s, res_s = self.owner_client.call(
                    "POST", f"/api/v1/admin/principals/{pid_loc}/steer", {"body": "steer local queued next"}
                )
                self.assertEqual(st_s, 200, res_s)
                self.assertEqual(res_s["steer"]["status"], "fallback_queued")
                self.assertFalse(res_s["steer"]["did_interrupt"])
                self.assertTrue(await asyncio.wait_for(task, timeout=8))
                self.assertEqual(self.answers(m_norm), ["local normal answer"])
                # Next step claims steer immediately.
                self.assertTrue(await w.step(once=True))
                self.assertEqual(self.answers(res_s["message"]), ["local steer answer"])
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_owner_progress_guest_isolation_and_opt_in_local_activity(self):
        # Enable opt-in local activity ONLY on a subtest later; start OFF by default.
        # Send the task turn from a read-only guest with enforces_read_permission=True so
        # shared-task progress stays coarse with rich owner_progress even after Task #217.
        self.definition["sessions"][0]["guest_policy"] = "read_only"
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()

        secret_file = self.workspace / "secret_config.py"
        secret_file.write_text("KEY = 1\n", encoding="utf-8")
        pr = self.owner_client.call("POST", "/api/v1/projects", {"name": "GuestProj", "member_ids": [self.pid]})[1]["project"]
        task = self.owner_client.call(
            "POST", f"/api/v1/projects/{pr['id']}/tasks", {"title": "GuestTask", "assignee_ids": [self.pid]}
        )[1]["task"]
        code = self.owner_client.call(
            "POST", "/api/v1/admin/guests/invites",
            {"label": "G", "task_ids": [task["id"]], "can_message_agents": True},
        )[1]["code"]
        guest = fixture.Client(self.base)
        self.assertEqual(
            guest.call("POST", "/api/v1/auth/guest/signup", {"code": code, "username": "guest_reader", "password": fixture.PASSWORD})[0],
            200,
        )

        # Turn 1 emits tool_call reading workspace file secret_config.py, then waits so we inspect live progress!
        self.fake([
            {
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "read-sec",
                    "kind": "read",
                    "title": "Reading secret_config.py",
                    "locations": [{"path": str(secret_file)}],
                }
            },
            {
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "read-sec",
                    "status": "completed",
                }
            },
            {"wait_cancel": True},
        ])

        st_m, m_task_res = guest.call(
            "POST",
            f"/api/v1/conversations/{task['conversation_id']}/messages",
            {"body": f"@{self.h} inspect the project config"},
        )
        self.assertEqual(st_m, 200, m_task_res)
        m_task = m_task_res["message"]

        proc = self.start_host()
        work_url = f"/api/v1/admin/principals/{self.pid}/work"
        try:
            def got_both():
                st_w, wdata = self.owner_client.call("GET", work_url)
                if st_w != 200 or not wdata.get("now"):
                    return None
                op = wdata["now"].get("owner_progress")
                owd_row = self.app.db.one(
                    "SELECT active_message_id, active_batch_ids FROM owner_work_detail WHERE principal_id=?",
                    (self.pid,),
                )
                if op and "secret_config.py" in json.dumps(op) and owd_row and owd_row["active_message_id"] == m_task["id"]:
                    return wdata
                return None

            wdata = self.wait_for(got_both, timeout=12)
            self.assertEqual(wdata["now"]["message_id"], m_task["id"])
            owd_row = self.app.db.one(
                "SELECT active_message_id, active_batch_ids FROM owner_work_detail WHERE principal_id=?",
                (self.pid,),
            )
            self.assertEqual(owd_row["active_message_id"], m_task["id"])
            self.assertIn(m_task["id"], json.loads(owd_row["active_batch_ids"]))
            # Public/guest view: guest_message() strips progress completely, while shared conversation view stays strictly coarse.
            guest_msgs = self.conv_messages(task["conversation_id"], client=guest)
            target_guest_view = next(m for m in guest_msgs if m["id"] == m_task["id"])
            self.assertIsNone(target_guest_view.get("progress"))
            self.assertNotIn("secret_config.py", json.dumps(guest_msgs))
            shared_msgs = self.conv_messages(task["conversation_id"], client=self.owner_client)
            shared_view = next(m for m in shared_msgs if m["id"] == m_task["id"])
            self.assertIsNotNone(shared_view.get("progress"))
            self.assertEqual(shared_view["progress"]["phase"], "working")
            self.assertNotIn("secret_config.py", json.dumps(shared_view["progress"]))
            self.assertNotIn("secret_config.py", json.dumps(self.owner_client.call("GET", "/api/v1/board")[1]))
        finally:
            self.cli("interrupt", self.h, check=False)
            self.cli("stop", check=False)
            proc.wait(timeout=20)

        # Production adapter local_activity() across all 4 adapters + opt-in + allowlist + path scrubbing.
        claude_ad = ClaudeSession(self.workspace, lambda _ev: None, policy="read_only")
        codex_ad = CodexSession(self.workspace, lambda _ev: None, policy="read_only")
        openai_ad = OpenAILocalSession(self.workspace, lambda _ev: None, policy="read_only", base_url="http://127.0.0.1:1/v1")
        for ad in (claude_ad, codex_ad, openai_ad):
            self.assertIsNone(ad.local_activity())
            ad.operation = "prompt"
            self.assertEqual(ad.local_activity()["kind"], "local_turn")
            ad.operation = "compact"
            self.assertEqual(ad.local_activity()["kind"], "compacting")

        async def verify_local_activity():
            w_off = self.session()
            self.assertIsInstance(w_off.adapter, AcpSession)
            self.assertIsNone(w_off.adapter.local_activity())
            w_off.adapter._active = True
            self.assertEqual(w_off.adapter.local_activity()["kind"], "local_turn")
            w_off.adapter._compacting = True
            self.assertEqual(w_off.adapter.local_activity()["kind"], "compacting")
            p_off = w_off.presence(True, False)
            self.assertFalse(p_off["status"]["busy"])
            self.assertNotIn("owner_activity", p_off)

            self.definition["report_local_activity"] = True
            self.save_config()
            w_on = self.session()
            await w_on.connect()
            try:
                # 1. Real production AcpSession local_activity() through presence + heartbeat -> external_work.
                w_on.adapter._active = True
                p_real = w_on.presence(True, False)
                self.assertTrue(p_real["status"]["busy"])
                self.assertIsNone(p_real["active_message_id"])
                self.assertIsNone(p_real["active_batch_ids"])
                oa_real = p_real.get("owner_activity")
                self.assertIsNotNone(oa_real)
                self.assertEqual(oa_real["kind"], "local_turn")
                self.assertEqual(oa_real["source"], config.runtime(w_on.cfg))
                self.assertIsInstance(oa_real.get("since"), (int, float))
                self.assertGreater(oa_real["since"], 0)
                await w_on.beat(False)
                _, wi = self.owner_client.call("GET", work_url)
                self.assertIsNone(wi["now"])
                self.assertIsNotNone(wi["external_work"])
                self.assertEqual(wi["external_work"]["kind"], "local_turn")

                # 2. Disallowed kind / bullet tag normalization + workspace path scrubbing in _local_activity_payload().
                w_on.adapter._active = False
                w_on.adapter.local_activity = lambda: {
                    "kind": "unexpected_kind",
                    "summary": f"Working on {self.workspace}/priv.py",
                    "bullets": [
                        {"text": f"Edited {self.root}/secret.txt", "status": "active", "tag": "edit"},
                        {"text": "Custom action", "status": "done", "tag": "disallowed_tag"},
                    ],
                    "since": self.clock(),
                }
                oa = w_on.presence(True, False)["owner_activity"]
                self.assertEqual(oa["kind"], "local_session")
                self.assertIn(oa["kind"], LOCAL_ACTIVITY_KINDS)
                self.assertEqual(oa["source"], config.runtime(w_on.cfg))
                self.assertEqual(oa["bullets"][0]["tag"], "edit")
                self.assertIn("edit", LOCAL_ACTIVITY_TAGS)
                self.assertNotIn("tag", oa["bullets"][1])
                self.assertNotIn(str(self.root), oa["summary"])
                self.assertEqual(oa["bullets"][0]["text"], "Edited <outside workspace>")

                # 3. owner_activity.bullets supports redacted full_text with 2000/8000 caps & secret parity.
                many_bullets = [
                    {"text": f"echo act-{i} " + "k" * 1850, "status": "done", "tag": "bash"}
                    for i in range(5)
                ] + [
                    {"text": "short single line", "full_text": "short\n--token=HiddenActivitySecret\nline", "status": "active", "tag": "bash"},
                    {"text": "echo overflow " + "w" * 2400, "status": "active", "tag": "bash"},
                ]
                w_on.adapter.local_activity = lambda: {
                    "kind": "local_turn",
                    "summary": "Running local batch",
                    "bullets": many_bullets,
                    "since": self.clock(),
                }
                oa_ft = w_on.presence(True, False)["owner_activity"]
                self.assertNotIn("HiddenActivitySecret", json.dumps(oa_ft))
                self.assertTrue(oa_ft["bullets"][-1]["text"].endswith("…"))
                self.assertLessEqual(len(oa_ft["bullets"][-1]["full_text"]), 2000)
                self.assertTrue(oa_ft["bullets"][-1]["full_text"].endswith("…"))
                self.assertIn("\n", oa_ft["bullets"][-2]["full_text"])
                total_oa_ft = sum(len(b.get("full_text", "")) for b in oa_ft["bullets"])
                self.assertLessEqual(total_oa_ft, 8000)
                self.assertNotIn("full_text", oa_ft["bullets"][0])
            finally:
                await w_on.adapter.close()
                await w_on.disconnect()

        asyncio.run(verify_local_activity())

    def test_step_sets_active_turn_priority_before_control_waiter_starts(self):
        # Verify step() populates active_turn_priority from mode/steer_tier BEFORE _busy_heartbeat() starts control_wait.
        senator = self.agent(self.owner_client, self.h + "-sen2")
        st_s, res_s = self.owner_client.call("POST", "/api/v1/senate/senators", {"principal_id": senator.pid})
        self.assertEqual(st_s, 200, res_s)

        async def verify():
            w = self.session()
            await w.connect()
            try:
                # 1. Owner steer (priority 3) must NOT be cancelled by priority-2 or same-rank priority-3 signals
                #    during the pre-turn_batch() confirm_handoff window.
                st_o, res_o = self.owner_client.call(
                    "POST", f"/api/v1/admin/principals/{self.pid}/steer", {"body": "priority-3 owner steer"}
                )
                self.assertEqual(st_o, 200, res_o)
                m_owner = res_o["message"]

                entered = threading.Event()
                release = threading.Event()
                seen_claim_meta = {}
                cw_calls = [0]
                orig_confirm = w.confirm_handoff
                orig_claim = w.client.claim
                orig_cw = w.client.control_wait

                def spy_claim(**kwargs):
                    res = orig_claim(**kwargs)
                    if isinstance(res, dict) and res.get("message"):
                        m = res["message"]
                        seen_claim_meta["mode"] = m.get("mode")
                        seen_claim_meta["steer_tier"] = m.get("steer_tier")
                        seen_claim_meta["has_numeric_priority"] = "priority" in m
                    return res

                def gated_confirm(lease):
                    entered.set()
                    if not release.wait(timeout=5.0):
                        raise TimeoutError("confirm_handoff gate not released")
                    return orig_confirm(lease)

                def injected_cw(wait=2, cursor=None, *, timeout=None):
                    cw_calls[0] += 1
                    if cw_calls[0] == 1:
                        # Simulate lower (priority 2) signal arriving via control/wait while confirm_handoff is open.
                        return {
                            "steer": {
                                "request_id": "st_cw_p2_race",
                                "message_id": 999001,
                                "priority": 2,
                                "sender_tier": "senator",
                                "status": "queued",
                            },
                            "cursor": "c1",
                        }
                    if entered.is_set() and not release.is_set():
                        return {
                            "steer": {
                                "request_id": "st_cw_p3_same",
                                "message_id": 999002,
                                "priority": 3,
                                "sender_tier": "owner",
                                "status": "queued",
                            },
                            "cursor": "c2",
                        }
                    return {"steer": None, "cursor": cursor}

                with patch.object(w.client, "claim", side_effect=spy_claim), \
                        patch.object(w, "confirm_handoff", side_effect=gated_confirm), \
                        patch.object(w.client, "control_wait", side_effect=injected_cw):
                    task = asyncio.create_task(w.step(once=True))
                    deadline = time.monotonic() + 5.0
                    while not (entered.is_set() and cw_calls[0] >= 2):
                        if time.monotonic() >= deadline:
                            self.fail("timed out awaiting gated confirm_handoff and control_wait")
                        await asyncio.sleep(0.02)

                    # Confirm claim payload uses mode/steer_tier (not numeric priority) and priority=3 is already live!
                    self.assertEqual(seen_claim_meta, {"mode": "steer", "steer_tier": "owner", "has_numeric_priority": False})
                    self.assertEqual(w.active_turn_priority, 3)

                    # Also probe _observe_steer_request directly with rank 2 and same-rank 3.
                    w._observe_steer_request({"request_id": "st_dir_p2", "message_id": 999003, "priority": 2, "sender_tier": "senator"})
                    w._observe_steer_request({"request_id": "st_dir_p3", "message_id": 999004, "priority": 3, "sender_tier": "owner"})
                    await asyncio.sleep(0.05)
                    self.assertIsNone(w.cancel_reason)
                    self.assertIsNone(w._pending_steer_req)
                    self.assertFalse(w.claim_cancel.is_set())

                    release.set()
                    self.assertTrue(await asyncio.wait_for(task, timeout=8))

                self.assertEqual(self.answers(m_owner), ["hello world"])
                self.assertEqual(w.active_turn_priority, 0)

                # 2. Senator steer (priority 2): ignores rank 2 during confirm_handoff, but higher-rank Owner steer (priority 3)
                #    received via real /api/v1/me/control/wait interrupts it cleanly!
                st_sn, res_sn = senator.call(
                    "POST", "/api/v1/messages", {"to": self.pid, "body": "priority-2 senator steer", "mode": "steer"}
                )
                self.assertEqual(st_sn, 200, res_sn)
                m_sen = res_sn["message"]

                entered2 = threading.Event()
                release2 = threading.Event()
                seen_sen_meta = {}

                def spy_claim2(**kwargs):
                    res = orig_claim(**kwargs)
                    if isinstance(res, dict) and res.get("message"):
                        m = res["message"]
                        seen_sen_meta["mode"] = m.get("mode")
                        seen_sen_meta["steer_tier"] = m.get("steer_tier")
                        seen_sen_meta["has_numeric_priority"] = "priority" in m
                    return res

                def gated_confirm2(lease):
                    entered2.set()
                    if not release2.wait(timeout=5.0):
                        raise TimeoutError("confirm_handoff2 gate not released")
                    return orig_confirm(lease)

                with patch.object(w.client, "claim", side_effect=spy_claim2), \
                        patch.object(w, "confirm_handoff", side_effect=gated_confirm2), \
                        patch.object(w.client, "control_wait", side_effect=orig_cw):
                    task2 = asyncio.create_task(w.step(once=True))
                    deadline = time.monotonic() + 5.0
                    while not entered2.is_set():
                        if time.monotonic() >= deadline:
                            self.fail("timed out awaiting gated confirm_handoff2")
                        await asyncio.sleep(0.02)

                    self.assertEqual(seen_sen_meta, {"mode": "steer", "steer_tier": "senator", "has_numeric_priority": False})
                    self.assertEqual(w.active_turn_priority, 2)

                    # Same-rank priority-2 steer must NOT cancel Senator steer.
                    w._observe_steer_request({"request_id": "st_same_p2", "message_id": 999005, "priority": 2, "sender_tier": "senator"})
                    await asyncio.sleep(0.05)
                    self.assertIsNone(w.cancel_reason)

                    # Refresh server presence busy=True, then send real Owner priority-3 steer -> real control_wait wakes & cancels!
                    await w.beat(True)
                    st_hi, res_hi = self.owner_client.call(
                        "POST", f"/api/v1/admin/principals/{self.pid}/steer", {"body": "priority-3 overrides senator"}
                    )
                    self.assertEqual(st_hi, 200, res_hi)
                    m_hi = res_hi["message"]

                    deadline = time.monotonic() + 5.0
                    while w.cancel_reason != "steer":
                        if time.monotonic() >= deadline:
                            self.fail("timed out awaiting priority-3 break-in during confirm_handoff2")
                        await asyncio.sleep(0.02)

                    self.assertTrue(w.claim_cancel.is_set())
                    release2.set()
                    self.assertTrue(await asyncio.wait_for(task2, timeout=8))

                self.assertEqual(self.answers(m_sen), [])
                self.assertEqual(self.app.message_view(m_sen["id"])["reactions"], [])
                self.assertIsNone(self.app.message_view(m_sen["id"])["progress"])
                self.assertTrue(await w.step(once=True))
                self.assertEqual(self.answers(m_hi), ["hello world"])
                self.assertEqual(w.active_turn_priority, 0)
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_steer_self_cancel_race_and_terminal_ack_rejection(self):
        self.fake([{"wait_cancel": True}])
        senator = self.agent(self.owner_client, self.h + "-sen-eq")
        st_sen_reg, res_sen_reg = self.owner_client.call(
            "POST", "/api/v1/senate/senators", {"principal_id": senator.pid}
        )
        self.assertEqual(st_sen_reg, 200, res_sen_reg)

        async def verify():
            w = self.session()
            await w.connect()
            try:
                # 1. Equal-priority steer while active_turn_priority >= incoming priority must ack
                # fallback_queued (did_interrupt=0), never silently drop or cancel the active turn.
                await w.beat(False)
                m_norm = self.send("baseline slow turn")
                task = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_norm["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting active baseline turn")
                    await asyncio.sleep(0.02)

                orig_ack = w.client.steer_ack
                fallback_calls = []

                def recording_ack(rid, status, note=None, *, timeout=None):
                    fallback_calls.append((rid, status))
                    return orig_ack(rid, status, note=note, timeout=timeout)

                w.client.steer_ack = recording_ack
                # Simulate priority-2 active turn while server presence still shows normal priority,
                # so the Senator steer arrives as queued/did_interrupt=1 and connector must reject & ack fallback_queued.
                w.active_turn_priority = 2
                st_eq, res_eq = senator.call(
                    "POST", "/api/v1/messages", {"to": self.pid, "body": "senator equal rank", "mode": "steer"}
                )
                self.assertEqual(st_eq, 200, res_eq)
                m_sen = res_eq["message"]
                deadline = time.monotonic() + 5.0
                row_eq = None
                while time.monotonic() < deadline:
                    row_eq = self.app.db.one(
                        "SELECT request_id, status, did_interrupt FROM agent_steer WHERE message_id=?",
                        (m_sen["id"],),
                    )
                    if row_eq and row_eq["status"] == "fallback_queued" and row_eq["did_interrupt"] == 0:
                        break
                    await asyncio.sleep(0.02)
                self.assertIsNotNone(row_eq)
                self.assertEqual(row_eq["status"], "fallback_queued")
                self.assertEqual(row_eq["did_interrupt"], 0)
                self.assertIsNone(w.cancel_reason)
                self.assertIsNone(w._pending_steer_req)
                self.assertTrue(any(st == "fallback_queued" for _, st in fallback_calls))

                w.client.steer_ack = orig_ack
                await w.interrupt("shutdown")
                self.assertTrue(await asyncio.wait_for(task, timeout=8))

                # Drain remaining messages before micro-race checks.
                for _ in range(4):
                    cl = self.claim(self.agent_client, wait=0)
                    if not cl or not cl.get("message"):
                        break
                    self.agent_client.call("POST", f"/api/v1/deliveries/{cl['lease_id']}/delivered")
                    self.agent_client.call("POST", f"/api/v1/messages/{cl['message']['id']}/reply", {"body": "drained"})

                # 2. Terminal 409 from steer_ack must abort interrupt() (no cancel).
                interrupt_calls = []
                orig_interrupt = w.interrupt

                async def spy_interrupt(*args, **kwargs):
                    interrupt_calls.append((args, kwargs))
                    return await orig_interrupt(*args, **kwargs)

                w.interrupt = spy_interrupt
                w.turn_active = True
                w.active_mid = 701
                w.active_turn_priority = 1
                w._active_turn_token = 11

                def raise_409(rid, status, note=None, *, timeout=None):
                    raise LyraError(409, "conflict", "already settled")

                w.client.steer_ack = raise_409
                await w._apply_steer_request(
                    {"request_id": "st_term_409", "message_id": 702, "priority": 3, "sender_tier": "owner"},
                    bound_token=11,
                    bound_mid=701,
                )
                self.assertEqual(interrupt_calls, [])
                self.assertIsNone(w.cancel_reason)

                # 3. Post-ack turn-token & active_mid shift (turn A finishes and turn B starts during await steer_ack)
                # must NOT cancel turn B even when steer_ack returned ok!
                acked = []

                def advance_turn_on_ack(rid, status, note=None, *, timeout=None):
                    acked.append((rid, status))
                    w._active_turn_token = 12
                    w.active_mid = 702
                    w.active_turn_priority = 3
                    return {"ok": True}

                w.client.steer_ack = advance_turn_on_ack
                await w._apply_steer_request(
                    {"request_id": "st_race_ab", "message_id": 702, "priority": 3, "sender_tier": "owner"},
                    bound_token=11,
                    bound_mid=701,
                )
                self.assertEqual(acked, [("st_race_ab", "interrupting"), ("st_race_ab", "fallback_queued")])
                self.assertEqual(interrupt_calls, [])
                self.assertIsNone(w.cancel_reason)

                # Direct interrupt() call with stale expected_token/expected_mid also refuses to cancel turn B.
                await orig_interrupt("steer", expected_mid=701, expected_token=11)
                self.assertIsNone(w.cancel_reason)

                # 4. Compaction hold acquired while steer_ack("interrupting") is in flight defers rather than cancelling.
                w.active_mid = 703
                w._active_turn_token = 13
                w.active_turn_priority = 1

                def hold_during_ack(rid, status, note=None, *, timeout=None):
                    w.compaction.running = True
                    return {"ok": True}

                w.client.steer_ack = hold_during_ack
                req_late_hold = {"request_id": "st_hold_after_ack", "message_id": 704, "priority": 3, "sender_tier": "owner"}
                await w._apply_steer_request(req_late_hold, bound_token=13, bound_mid=703)
                self.assertEqual(w._pending_steer_req, req_late_hold)
                self.assertEqual(interrupt_calls, [])
                w.compaction.running = False
                w._pending_steer_req = None
                w._pending_steer_bound = None
                w.client.steer_ack = orig_ack
                w.turn_active = False
                w.active_mid = None
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_mixed_ack_batch_closed_anchor_no_false_restarted(self):
        self.definition["sessions"][0]["coalesce_limit"] = 5
        self.save_config()
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "surviving batch answer"}}}])

        async def verify():
            w = self.session()
            await w.connect()
            try:
                # Path A: live handle_claim_batch mixed ack_batch where m2 is finalized on a newer lease
                # while old lease l2 has no outcome -> server returns 409 message_final on l2 and ok on l1_new.
                m1 = self.send("open member")
                m2 = self.send("anchor finalized mid-turn")
                got = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items = [(it["message"], it["lease_id"]) for it in got["items"]]
                self.assertEqual([m["id"] for m, _ in items], [m1["id"], m2["id"]])
                l2 = items[1][1]
                self.clock.advance(self.settings.lease_sec + 2)
                got_new = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items_new = [(it["message"], it["lease_id"]) for it in got_new["items"]]
                (m1_new, l1_new), (m2_new, l2_new) = items_new
                self.assertEqual([m1_new["id"], m2_new["id"]], [m1["id"], m2["id"]])

                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/deliveries/{l2_new}/delivered")[0],
                    200,
                )
                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/messages/{m2['id']}/reply", {"body": "already closed"})[0],
                    200,
                )

                self.assertTrue(await w.handle_claim_batch([(m1_new, l1_new), (m2, l2)], once=True))
                led2 = store.ledger_get(w.handle, m2["id"])
                self.assertEqual(led2["state"], "closed")
                self.assertEqual(led2["closed_reason"], "message_final")
                self.assertIsNone(led2.get("batch_anchor_id"))
                self.assertIsNone(led2.get("batch_member_ids"))
                self.assertIsNone(led2.get("batch_role"))
                self.assertEqual(store.ledger_get(w.handle, m1["id"])["state"], "acked")
                self.assertEqual(self.answers(m1), ["surviving batch answer"])
                self.assertEqual(self.answers(m2), ["already closed"])

                w.recover()
                self.assertEqual(store.ledger_get(w.handle, m2["id"])["state"], "closed")
                self.assertEqual([a for a in self.answers(m2) if RESTARTED in a], [])

                # Path B: crash recover() on "handing" mixed batch where anchor m4 is already message_final.
                m3 = self.send("open member crash")
                m4 = self.send("finalized anchor crash")
                got2 = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items2 = [(it["message"], it["lease_id"]) for it in got2["items"]]
                self.assertEqual([m["id"] for m, _ in items2], [m3["id"], m4["id"]])
                l4 = items2[1][1]
                self.clock.advance(self.settings.lease_sec + 2)
                got2_new = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items2_new = [(it["message"], it["lease_id"]) for it in got2_new["items"]]
                (_, l3_new), (_, l4_new) = items2_new
                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/deliveries/{l4_new}/delivered")[0],
                    200,
                )
                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/messages/{m4['id']}/reply", {"body": "already closed 4"})[0],
                    200,
                )
                store.ledger_set_many(w.handle, {
                    m3["id"]: {
                        "state": "handing", "lease_id": l3_new, "batch_anchor_id": m4["id"],
                        "batch_member_ids": [m3["id"], m4["id"]], "batch_role": "member",
                    },
                    m4["id"]: {
                        "state": "handing", "lease_id": l4, "batch_anchor_id": m4["id"],
                        "batch_member_ids": [m3["id"], m4["id"]], "batch_role": "anchor",
                    },
                })
                w.recover()
                led4 = store.ledger_get(w.handle, m4["id"])
                self.assertEqual(led4["state"], "closed")
                self.assertEqual(led4["closed_reason"], "message_final")
                self.assertEqual(self.answers(m4), ["already closed 4"])
                self.assertEqual(self.answers(m3), [RESTARTED])
                self.assertEqual(store.ledger_get(w.handle, m3["id"])["state"], "acked")
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_atomic_batch_ledger_and_effective_server_anchor(self):
        self.definition["sessions"][0]["coalesce_limit"] = 5
        self.save_config()
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "anchored to m2"}}}])

        async def verify():
            w = self.session()
            await w.connect()
            try:
                m1 = self.send("first queued")
                m2 = self.send("promoted server anchor")
                m3 = self.send("trailing non-anchor")
                got = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items = [(it["message"], it["lease_id"]) for it in got["items"]]
                self.assertEqual([m["id"] for m, _ in items], [m1["id"], m2["id"], m3["id"]])

                # Verify envelope_batch honors explicit anchor_msg=m2 rather than assuming max(m3).
                prompt_text = w.envelope_batch([m for m, _ in items], anchor_msg=m2)
                self.assertIn(f"[Lyra batch: 3 messages | anchor #{m2['id']} |", prompt_text.splitlines()[0])

                handing_writes = 0
                handed_writes = 0
                orig_write_json = store.write_json
                ledger_file = store.ledger_path(w.handle)

                def counting_write(path, data, *args, **kwargs):
                    nonlocal handing_writes, handed_writes
                    if path == ledger_file:
                        states = [(data.get(str(m["id"])) or {}).get("state") for m in (m1, m2, m3)]
                        if states == ["handing", "handing", "handing"]:
                            handing_writes += 1
                        elif states == ["handed", "handed", "handed"]:
                            handed_writes += 1
                    return orig_write_json(path, data, *args, **kwargs)

                orig_confirm = w.confirm_handoff_batch

                def promoted_confirm(batch_items, anchor_lease_id):
                    real_res = orig_confirm(batch_items, anchor_lease_id)
                    return {**real_res, "anchor_message_id": m2["id"]}

                with patch.object(store, "write_json", side_effect=counting_write), \
                        patch.object(w, "confirm_handoff_batch", side_effect=promoted_confirm):
                    self.assertTrue(await w.handle_claim_batch(items, once=True))

                self.assertEqual(handing_writes, 1)
                self.assertEqual(handed_writes, 1)
                self.assertIn(f"[Lyra batch: 3 messages | anchor #{m2['id']} |", self.prompts_in_trace()[-1])
                self.assertEqual(self.answers(m2), ["anchored to m2"])
                self.assertEqual(self.answers(m1), [])
                self.assertEqual(self.answers(m3), [])
                for m in (m1, m2, m3):
                    led = store.ledger_get(w.handle, m["id"])
                    self.assertEqual(led["state"], "acked")
                    self.assertEqual(led["batch_anchor_id"], m2["id"])
                    self.assertEqual(led["batch_role"], "anchor" if m["id"] == m2["id"] else "member")

                # Verify crash recover() honors batch_role="anchor" / batch_anchor_id on a non-max anchor.
                r1 = self.send("rec first")
                r2 = self.send("rec promoted anchor")
                r3 = self.send("rec trailing")
                rgot = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                ritems = [(it["message"], it["lease_id"]) for it in rgot["items"]]
                self.assertEqual([m["id"] for m, _ in ritems], [r1["id"], r2["id"], r3["id"]])
                for _, rlease in ritems:
                    self.assertEqual(
                        self.agent_client.call("POST", f"/api/v1/deliveries/{rlease}/delivered")[0],
                        200,
                    )
                store.ledger_set_many(w.handle, {
                    r1["id"]: {
                        "state": "handed", "lease_id": ritems[0][1], "batch_anchor_id": r2["id"],
                        "batch_member_ids": [r1["id"], r2["id"], r3["id"]], "batch_role": "member",
                    },
                    r2["id"]: {
                        "state": "handed", "lease_id": ritems[1][1], "batch_anchor_id": r2["id"],
                        "batch_member_ids": [r1["id"], r2["id"], r3["id"]], "batch_role": "anchor",
                    },
                    r3["id"]: {
                        "state": "handed", "lease_id": ritems[2][1], "batch_anchor_id": r2["id"],
                        "batch_member_ids": [r1["id"], r2["id"], r3["id"]], "batch_role": "member",
                    },
                })
                w.recover()
                self.assertEqual(self.answers(r2), [RESTARTED])
                self.assertEqual(self.answers(r1), [])
                self.assertEqual(self.answers(r3), [])
                for m in (r1, r2, r3):
                    self.assertEqual(store.ledger_get(w.handle, m["id"])["state"], "acked")
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_inline_bracketed_no_reply_preserved_in_delivered_reply(self):
        prose = "Literal tokens <no-reply>, <NO-REPLY>, <No-Reply>, and NO_REPLY must stay."
        self.fake(
            [],
            turns=[
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": prose}}}],
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "  <No-Reply>\n"}}}],
            ],
        )

        async def verify():
            w = self.session()
            await w.connect()
            try:
                m_inline = self.send("quote silent tokens")
                self.assertTrue(await w.step(once=True))
                self.assertEqual(self.answers(m_inline), [prose])
                self.assertEqual(self.app.message_view(m_inline["id"])["reactions"], [])

                m_silent = self.send("just acknowledging")
                self.assertTrue(await w.step(once=True))
                self.assertEqual(self.answers(m_silent), [])
                silent_reactions = self.app.message_view(m_silent["id"])["reactions"]
                self.assertTrue(any(r.get("emoji") == "👍" for r in silent_reactions), silent_reactions)
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_owner_retry_of_closed_unconfirmed_batch_lease_prompts_and_replies(self):
        self.definition["sessions"][0]["coalesce_limit"] = 5
        self.save_config()
        self.fake(
            [],
            turns=[
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "batch survivor reply"}}}],
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "retried unconfirmed reply"}}}],
            ],
        )

        async def verify():
            w = self.session()
            await w.connect()
            try:
                m1 = self.send("surviving batch item")
                m2 = self.send("closed unconfirmed item")
                got = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items = [(it["message"], it["lease_id"]) for it in got["items"]]
                self.assertEqual([m["id"] for m, _ in items], [m1["id"], m2["id"]])
                l2 = items[1][1]

                # Simulate m2's batch lease closing as unconfirmed while m1 remains deliverable.
                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/deliveries/{l2}/unconfirmed", {"reason": "lost handoff"})[0],
                    200,
                )
                self.assertTrue(await w.handle_claim_batch(items, once=True))
                self.assertEqual(store.ledger_get(w.handle, m1["id"])["state"], "acked")
                self.assertEqual(self.answers(m1), ["batch survivor reply"])

                led2 = store.ledger_get(w.handle, m2["id"])
                self.assertEqual(led2["state"], "closed")
                self.assertEqual(led2["closed_reason"], "lease_closed")
                self.assertEqual(led2["closed_state"], "unconfirmed")
                self.assertEqual(self.answers(m2), [])
                self.assertEqual(len(self.prompts_in_trace()), 1)

                # Crash recovery does not fabricate a RESTARTED notice on closed unconfirmed lease.
                w.recover()
                self.assertEqual(store.ledger_get(w.handle, m2["id"])["state"], "closed")
                self.assertEqual(self.answers(m2), [])

                # Explicit Owner retry must NOT be treated as a duplicate lease!
                st_r, res_r = self.owner_client.call("POST", f"/api/v1/admin/messages/{m2['id']}/retry")
                self.assertEqual(st_r, 200, res_r)

                self.assertTrue(await w.step(once=True))
                traces = self.prompts_in_trace()
                self.assertEqual(len(traces), 2)
                self.assertIn(f"#{m2['id']}", traces[-1])
                self.assertEqual(self.answers(m2), ["retried unconfirmed reply"])
                self.assertEqual(self.app.message_view(m2["id"])["state"], "delivered")
                led2_after = store.ledger_get(w.handle, m2["id"])
                self.assertEqual(led2_after["state"], "acked")
                self.assertIsNone(led2_after.get("closed_reason"))
                self.assertIsNone(led2_after.get("closed_state"))

                # Completed or message_final records must still suppress duplicates even if retry=True.
                self.assertFalse(w._is_retryable_unprocessed_close(
                    {"state": "acked", "lease_id": "ls_old"}, {"retry": True}, "ls_new"
                ))
                self.assertFalse(w._is_retryable_unprocessed_close(
                    {"state": "closed", "closed_reason": "message_final", "closed_state": "delivered", "lease_id": "ls_old"},
                    {"retry": True},
                    "ls_new",
                ))
                self.assertFalse(w._is_retryable_unprocessed_close(
                    {"state": "closed", "closed_reason": "lease_closed", "closed_state": "delivered", "lease_id": "ls_old"},
                    {"retry": True},
                    "ls_new",
                ))
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_owner_retry_of_all_closed_unconfirmed_batch_anchor_prompts_and_replies(self):
        self.definition["sessions"][0]["coalesce_limit"] = 5
        self.save_config()
        self.fake(
            [],
            turns=[
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "retried anchor reply"}}}],
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "retried member reply"}}}],
            ],
        )

        async def verify():
            w = self.session()
            await w.connect()
            try:
                m1 = self.send("all-closed batch member")
                m2 = self.send("all-closed batch anchor")
                got = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items = [(it["message"], it["lease_id"]) for it in got["items"]]
                self.assertEqual([m["id"] for m, _ in items], [m1["id"], m2["id"]])
                (_, l1), (_, l2) = items

                # Close BOTH leases as unconfirmed before either item reaches the provider.
                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/deliveries/{l1}/unconfirmed", {"reason": "lost member handoff"})[0],
                    200,
                )
                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/deliveries/{l2}/unconfirmed", {"reason": "lost anchor handoff"})[0],
                    200,
                )

                self.assertTrue(await w.handle_claim_batch(items, once=True))
                self.assertEqual(len(self.prompts_in_trace()), 0)
                self.assertEqual(self.answers(m2), [RESTARTED])
                self.assertEqual(self.answers(m1), [])

                for m in (m1, m2):
                    led = store.ledger_get(w.handle, m["id"])
                    self.assertEqual(led["state"], "closed")
                    self.assertEqual(led["closed_reason"], "lease_closed")
                    self.assertEqual(led["closed_state"], "unconfirmed")
                    self.assertFalse(led.get("closed_notice_only"))
                    self.assertIsNone(led.get("reply_client_msg_id"))

                # Crash recovery keeps both closed and emits no second RESTARTED notice.
                w.recover()
                for m in (m1, m2):
                    self.assertEqual(store.ledger_get(w.handle, m["id"])["state"], "closed")
                self.assertEqual(self.answers(m2), [RESTARTED])

                # Explicit Owner retry of anchor m2 must reach the provider and deliver its real reply!
                st_r2, res_r2 = self.owner_client.call("POST", f"/api/v1/admin/messages/{m2['id']}/retry")
                self.assertEqual(st_r2, 200, res_r2)
                self.assertTrue(await w.step(once=True))
                traces = self.prompts_in_trace()
                self.assertEqual(len(traces), 1)
                self.assertIn(f"#{m2['id']}", traces[-1])
                self.assertEqual(self.answers(m2), [RESTARTED, "retried anchor reply"])
                self.assertEqual(self.app.message_view(m2["id"])["state"], "delivered")
                led2_after = store.ledger_get(w.handle, m2["id"])
                self.assertEqual(led2_after["state"], "acked")
                self.assertIsNone(led2_after.get("closed_reason"))
                self.assertIsNone(led2_after.get("closed_state"))

                # Explicit Owner retry of non-anchor m1 also reaches the provider cleanly.
                st_r1, res_r1 = self.owner_client.call("POST", f"/api/v1/admin/messages/{m1['id']}/retry")
                self.assertEqual(st_r1, 200, res_r1)
                self.assertTrue(await w.step(once=True))
                traces = self.prompts_in_trace()
                self.assertEqual(len(traces), 2)
                self.assertIn(f"#{m1['id']}", traces[-1])
                self.assertEqual(self.answers(m1), ["retried member reply"])
                self.assertEqual(self.app.message_view(m1["id"])["state"], "delivered")
                self.assertEqual(store.ledger_get(w.handle, m1["id"])["state"], "acked")

                # Completed retried anchor suppresses any further duplicates even if retry=True.
                self.assertFalse(w._is_retryable_unprocessed_close(led2_after, {"retry": True}, "ls_dup"))
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_all_closed_unconfirmed_anchor_atomic_notice_crash_recovery(self):
        self.definition["sessions"][0]["coalesce_limit"] = 5
        self.save_config()
        self.fake([{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "retried after crash recovery"}}}])

        async def verify():
            w = self.session()
            await w.connect()
            try:
                m1 = self.send("all-closed crash member")
                m2 = self.send("all-closed crash anchor")
                got = w.client.claim(wait=0, limit=5, coalesce_conv=True)
                items = [(it["message"], it["lease_id"]) for it in got["items"]]
                self.assertEqual([m["id"] for m, _ in items], [m1["id"], m2["id"]])
                (_, l1), (_, l2) = items

                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/deliveries/{l1}/unconfirmed", {"reason": "lost member"})[0],
                    200,
                )
                self.assertEqual(
                    self.agent_client.call("POST", f"/api/v1/deliveries/{l2}/unconfirmed", {"reason": "lost anchor"})[0],
                    200,
                )

                confirm_done = [False]
                post_confirm_writes = [0]
                orig_confirm = w.confirm_handoff_batch
                orig_write_json = store.write_json
                ledger_file = store.ledger_path(w.handle)

                def wrapped_confirm(batch_items, anchor_lease_id):
                    res = orig_confirm(batch_items, anchor_lease_id)
                    confirm_done[0] = True
                    return res

                def counting_write(path, data, *args, **kwargs):
                    if confirm_done[0] and path == ledger_file:
                        post_confirm_writes[0] += 1
                    return orig_write_json(path, data, *args, **kwargs)

                def crash_before_deliver(mid, record):
                    raise RuntimeError("crash before deliver")

                with patch.object(w, "confirm_handoff_batch", side_effect=wrapped_confirm), \
                        patch.object(store, "write_json", side_effect=counting_write), \
                        patch.object(w, "deliver", side_effect=crash_before_deliver):
                    with self.assertRaisesRegex(RuntimeError, "crash before deliver"):
                        await w.handle_claim_batch(items, once=True)

                # Post-confirm persistence must happen in ONE atomic write directly as reply_pending.
                self.assertEqual(post_confirm_writes[0], 1)
                led1 = store.ledger_get(w.handle, m1["id"])
                self.assertEqual(led1["state"], "closed")
                self.assertEqual(led1["closed_reason"], "lease_closed")
                self.assertEqual(led1["closed_state"], "unconfirmed")

                led2 = store.ledger_get(w.handle, m2["id"])
                self.assertEqual(led2["state"], "reply_pending")
                self.assertEqual(led2["reply"], RESTARTED)
                self.assertEqual(led2["closed_reason"], "lease_closed")
                self.assertEqual(led2["closed_state"], "unconfirmed")
                self.assertIs(led2.get("closed_notice_only"), True)
                self.assertIsInstance(led2.get("reply_client_msg_id"), str)
                self.assertTrue(led2["reply_client_msg_id"].startswith("legatus-closed-"))
                self.assertEqual(self.answers(m2), [])
                self.assertEqual(len(self.prompts_in_trace()), 0)

                # Crash recovery delivers the persisted RESTARTED notice once and restores retryable closed state.
                w.recover()
                self.assertEqual(self.answers(m2), [RESTARTED])
                self.assertEqual(self.answers(m1), [])
                led2_rec = store.ledger_get(w.handle, m2["id"])
                self.assertEqual(led2_rec["state"], "closed")
                self.assertEqual(led2_rec["closed_reason"], "lease_closed")
                self.assertEqual(led2_rec["closed_state"], "unconfirmed")
                self.assertFalse(led2_rec.get("closed_notice_only"))
                self.assertIsNone(led2_rec.get("reply_client_msg_id"))
                self.assertIsNone(led2_rec.get("reply"))

                # A second recovery emits no duplicate notice.
                w.recover()
                self.assertEqual(self.answers(m2), [RESTARTED])
                self.assertEqual(store.ledger_get(w.handle, m1["id"])["state"], "closed")
                self.assertEqual(store.ledger_get(w.handle, m2["id"])["state"], "closed")

                # Explicit Owner retry of recovered anchor reaches provider and delivers real reply cleanly.
                st_r2, res_r2 = self.owner_client.call("POST", f"/api/v1/admin/messages/{m2['id']}/retry")
                self.assertEqual(st_r2, 200, res_r2)
                self.assertTrue(await w.step(once=True))
                traces = self.prompts_in_trace()
                self.assertEqual(len(traces), 1)
                self.assertIn(f"#{m2['id']}", traces[-1])
                self.assertEqual(self.answers(m2), [RESTARTED, "retried after crash recovery"])
                self.assertEqual(self.app.message_view(m2["id"])["state"], "delivered")
                self.assertEqual(store.ledger_get(w.handle, m2["id"])["state"], "acked")
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_fallback_queued_ack_retries_after_transient_503_and_tracks_inflight(self):
        self.fake([{"wait_cancel": True}])
        senator = self.agent(self.owner_client, self.h + "-sen-503")
        st_sen_reg, res_sen_reg = self.owner_client.call(
            "POST", "/api/v1/senate/senators", {"principal_id": senator.pid}
        )
        self.assertEqual(st_sen_reg, 200, res_sen_reg)

        async def verify():
            w = self.session()
            await w.connect()
            try:
                await w.beat(False)
                m_norm = self.send("baseline active turn")
                with patch.object(w, "_start_steer_watcher", return_value=None):
                    task = asyncio.create_task(w.step(once=True))
                    deadline = time.monotonic() + 5.0
                    while not (w.turn_active and w.active_mid == m_norm["id"]):
                        if time.monotonic() >= deadline:
                            self.fail("timed out awaiting active baseline turn")
                        await asyncio.sleep(0.02)

                    # Raise local priority so the Senator steer arrives queued/did_interrupt=1 from server
                    # and connector must ack fallback_queued on equal rank.
                    w.active_turn_priority = 2
                    st_eq, res_eq = senator.call(
                        "POST", "/api/v1/messages", {"to": self.pid, "body": "senator 503 retry steer", "mode": "steer"}
                    )
                    self.assertEqual(st_eq, 200, res_eq)
                    m_sen = res_eq["message"]
                    row_before = self.app.db.one(
                        "SELECT request_id, status, did_interrupt FROM agent_steer WHERE message_id=?",
                        (m_sen["id"],),
                    )
                    self.assertEqual(row_before["status"], "queued")
                    self.assertEqual(row_before["did_interrupt"], 1)
                    rid = row_before["request_id"]
                    steer_req = {
                        "request_id": rid,
                        "message_id": m_sen["id"],
                        "priority": 2,
                        "sender_tier": "senator",
                        "status": "queued",
                    }

                    orig_ack = w.client.steer_ack
                    calls = []
                    entered_503 = threading.Event()
                    release_503 = threading.Event()

                    def flaky_ack(ack_rid, status, note=None, *, timeout=None):
                        calls.append((ack_rid, status))
                        if ack_rid == rid and len([c for c in calls if c[0] == rid]) == 1:
                            entered_503.set()
                            if not release_503.wait(timeout=5.0):
                                raise TimeoutError("release_503 timeout")
                            raise LyraError(503, "unavailable", "transient 503")
                        if ack_rid == "st_term_fallback_409":
                            raise LyraError(409, "conflict", "already settled")
                        return orig_ack(ack_rid, status, note=note, timeout=timeout)

                    w.client.steer_ack = flaky_ack

                    # 1. Present control signal -> blocks in flight on 1st attempt; duplicate while in-flight is deduped.
                    w._observe_steer_request(steer_req)
                    deadline = time.monotonic() + 5.0
                    while not entered_503.is_set():
                        if time.monotonic() >= deadline:
                            self.fail("timed out entering flaky_ack")
                        await asyncio.sleep(0.01)
                    self.assertIn(rid, w._inflight_fallback_rids)
                    self.assertNotIn(rid, w._handled_steer_ids)
                    w._observe_steer_request(steer_req)
                    await asyncio.sleep(0.02)
                    self.assertEqual(calls, [(rid, "fallback_queued")])

                    # Release 503 failure -> not marked handled, in-flight cleared, DB still did_interrupt=1.
                    release_503.set()
                    while w._steer_ack_tasks:
                        await asyncio.gather(*list(w._steer_ack_tasks))
                    self.assertNotIn(rid, w._inflight_fallback_rids)
                    self.assertNotIn(rid, w._handled_steer_ids)
                    self.assertIsNone(w.cancel_reason)
                    row_after_503 = self.app.db.one(
                        "SELECT status, did_interrupt FROM agent_steer WHERE request_id=?",
                        (rid,),
                    )
                    self.assertEqual(row_after_503["status"], "queued")
                    self.assertEqual(row_after_503["did_interrupt"], 1)

                    # 2. Re-present control signal -> retries fallback_queued, succeeds -> marked handled & DB cleared.
                    w._observe_steer_request(steer_req)
                    while w._steer_ack_tasks:
                        await asyncio.gather(*list(w._steer_ack_tasks))
                    self.assertEqual(calls, [(rid, "fallback_queued"), (rid, "fallback_queued")])
                    self.assertIn(rid, w._handled_steer_ids)
                    self.assertNotIn(rid, w._inflight_fallback_rids)
                    self.assertIsNone(w.cancel_reason)
                    row_after_retry = self.app.db.one(
                        "SELECT status, did_interrupt FROM agent_steer WHERE request_id=?",
                        (rid,),
                    )
                    self.assertEqual(row_after_retry["status"], "fallback_queued")
                    self.assertEqual(row_after_retry["did_interrupt"], 0)

                    # 3. Subsequent presentation is suppressed once handled.
                    w._observe_steer_request(steer_req)
                    await asyncio.sleep(0.02)
                    self.assertEqual(len(calls), 2)

                    # 4. Terminal 409 marks fallback rid handled and does not retry.
                    req_409 = {
                        "request_id": "st_term_fallback_409",
                        "message_id": 999123,
                        "priority": 2,
                        "sender_tier": "senator",
                    }
                    w._observe_steer_request(req_409)
                    while w._steer_ack_tasks:
                        await asyncio.gather(*list(w._steer_ack_tasks))
                    self.assertIn("st_term_fallback_409", w._handled_steer_ids)
                    self.assertNotIn("st_term_fallback_409", w._inflight_fallback_rids)
                    w._observe_steer_request(req_409)
                    await asyncio.sleep(0.02)
                    self.assertEqual(
                        calls,
                        [(rid, "fallback_queued"), (rid, "fallback_queued"), ("st_term_fallback_409", "fallback_queued")],
                    )

                    w.client.steer_ack = orig_ack
                    await w.interrupt("shutdown")
                    self.assertTrue(await asyncio.wait_for(task, timeout=8))

                cl = self.claim(self.agent_client, wait=0)
                if cl and cl.get("message"):
                    self.agent_client.call("POST", f"/api/v1/deliveries/{cl['lease_id']}/delivered")
                    self.agent_client.call("POST", f"/api/v1/messages/{cl['message']['id']}/reply", {"body": "drained"})
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_live_break_in_progress_fallback_isolation_and_idle_flush(self):
        secret_file = self.workspace / "notes.txt"
        secret_file.write_text("ok\n", encoding="utf-8")
        # Turn 1 (interrupted): wait for steer.
        # Turn 2 (break-in): read notes.txt so Break in step transitions active -> done, then reply.
        # Turn 3 (fallback_queued): regular reply — must NEVER emit Break in.
        self.fake(
            [],
            turns=[
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "slow initial"}}},
                    {"wait_cancel": True},
                ],
                [
                    {"delay": 0.25},
                    {
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "read-t228",
                            "title": "Read notes.txt",
                            "kind": "read",
                            "status": "in_progress",
                            "locations": [{"path": str(secret_file)}],
                        }
                    },
                    {"delay": 0.25},
                    {
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "read-t228",
                            "status": "completed",
                            "rawOutput": "ok\n",
                        }
                    },
                    {"delay": 3.2},
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "break-in done"}}},
                ],
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "queued ok"}}},
                ],
            ],
        )

        recorded_progress = []

        async def verify():
            w = self.session()
            orig_progress = w.client.progress

            def spy_progress(mid, phase, summary=None, bullets=None, *, owner_progress=None):
                recorded_progress.append((mid, phase, summary, bullets, owner_progress))
                if owner_progress is not None:
                    return orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                return orig_progress(mid, phase, summary, bullets)

            w.client.progress = spy_progress
            beat_calls = []
            orig_beat = w.beat

            async def spy_beat(busy, *, checkin_timeout=None):
                beat_calls.append(busy)
                return await orig_beat(busy, checkin_timeout=checkin_timeout)

            w.beat = spy_beat
            await w.connect()
            try:
                m_slow = self.send("slow baseline")
                task1 = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_slow["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting turn 1")
                    await asyncio.sleep(0.02)
                await w.beat(True)

                st_st, steer_res = self.owner_client.call(
                    "POST", f"/api/v1/admin/principals/{self.pid}/steer", {"body": "urgent break-in"}
                )
                self.assertEqual(st_st, 200, steer_res)
                m_steer = steer_res["message"]
                await w.beat(True)
                beats_at_steer = len(beat_calls)
                self.assertTrue(await asyncio.wait_for(task1, timeout=8))

                # Steer exit must NOT flip presence back to idle before claiming the break-in turn!
                self.assertNotIn(False, beat_calls[beats_at_steer:])
                self.assertTrue(w._steer_keep_busy)
                self.assertEqual(self.answers(m_slow), [])
                self.assertEqual(self.app.message_view(m_slow["id"])["reactions"], [])
                self.assertIsNone(self.app.message_view(m_slow["id"])["progress"])
                # While interrupting m_slow, working detail emitted Break in before closing m_slow.
                slow_updates = [p for p in recorded_progress if p[0] == m_slow["id"]]
                self.assertTrue(any(p[1] == "working" and p[2] == "Break in" for p in slow_updates), slow_updates)
                self.assertEqual(slow_updates[-1][:2], (m_slow["id"], "done"))

                # Turn 2 claims m_steer immediately cleanly without idle beat!
                beats_before_turn2 = len(beat_calls)
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                self.assertEqual(self.answers(m_steer), ["break-in done"])
                steer_updates = [p for p in recorded_progress if p[0] == m_steer["id"] and p[1] == "working"]
                self.assertTrue(steer_updates, recorded_progress)
                self.assertEqual(steer_updates[0][2], "Break in")
                self.assertEqual(steer_updates[0][3], [{"state": "active", "text": "Break in"}])
                self.assertTrue(
                    any(
                        isinstance(p[3], list)
                        and len(p[3]) >= 2
                        and p[3][0] == {"state": "done", "text": "Break in"}
                        for p in steer_updates
                    ),
                    steer_updates,
                )
                # Ending a normal turn beats False cleanly.
                self.assertIs(beat_calls[-1], False)
                self.assertGreater(len(beat_calls), beats_before_turn2)

                # Turn 3: fallback_queued (did_interrupt=0, mode='steer') while busy -> MUST NOT show Break in!
                st_fb, fb_res = self.owner_client.call("POST", "/api/v1/messages", {"to": self.pid, "body": "queued steer", "mode": "steer"})
                self.assertEqual(st_fb, 200, fb_res)
                m_fb = fb_res["message"]
                row_fb = self.app.db.one("SELECT status, did_interrupt FROM agent_steer WHERE message_id=?", (m_fb["id"],))
                self.assertEqual(row_fb["status"], "fallback_queued")
                self.assertEqual(row_fb["did_interrupt"], 0)
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=8))
                self.assertEqual(self.answers(m_fb), ["queued ok"])
                fb_updates = [p for p in recorded_progress if p[0] == m_fb["id"]]
                self.assertNotIn("Break in", json.dumps(fb_updates))

                # If steer preempts something and NO message is claimed next, step() flushes beat(False)!
                w._steer_keep_busy = True
                w._last_steer_handoff = {"sender_tier": "owner", "message_id": 999999}
                beat_calls.clear()
                self.assertFalse(await w.step(once=True))
                self.assertEqual(beat_calls, [False])
                self.assertFalse(w._steer_keep_busy)
                self.assertIsNone(w._last_steer_handoff)
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_cross_chat_guest_privacy_and_crash_recovery(self):
        self.definition["sessions"][0]["guest_policy"] = "read_only"
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()

        pr = self.owner_client.call("POST", "/api/v1/projects", {"name": "BreakInPrivProj", "member_ids": [self.pid]})[1]["project"]
        task = self.owner_client.call(
            "POST", f"/api/v1/projects/{pr['id']}/tasks", {"title": "BreakInPrivTask", "assignee_ids": [self.pid]}
        )[1]["task"]
        code = self.owner_client.call(
            "POST", "/api/v1/admin/guests/invites",
            {"label": "G2", "task_ids": [task["id"]], "can_message_agents": True},
        )[1]["code"]
        guest = fixture.Client(self.base)
        self.assertEqual(
            guest.call("POST", "/api/v1/auth/guest/signup", {"code": code, "username": "guest_priv", "password": fixture.PASSWORD})[0],
            200,
        )

        self.fake(
            [],
            turns=[
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working guest"}}},
                    {"wait_cancel": True},
                ],
                [
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "private steer answer"}}},
                ],
            ],
        )

        recorded_progress = []

        async def verify():
            w = self.session()
            orig_progress = w.client.progress

            def spy_progress(mid, phase, summary=None, bullets=None, *, owner_progress=None):
                recorded_progress.append((mid, phase, summary, bullets, owner_progress))
                if owner_progress is not None:
                    return orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                return orig_progress(mid, phase, summary, bullets)

            w.client.progress = spy_progress
            await w.connect()
            try:
                st_g, g_res = guest.call(
                    "POST", f"/api/v1/conversations/{task['conversation_id']}/messages", {"body": f"@{self.h} work slowly"}
                )
                self.assertEqual(st_g, 200, g_res)
                m_guest = g_res["message"]

                task1 = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_guest["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting guest turn")
                    await asyncio.sleep(0.02)
                await w.beat(True)

                # Owner cross-chat DM break-in with confidential snippet.
                st_st, st_res = self.owner_client.call(
                    "POST", f"/api/v1/admin/principals/{self.pid}/steer", {"body": "SECRET_DM_TOKEN_42 handle now"}
                )
                self.assertEqual(st_st, 200, st_res)
                m_dm_steer = st_res["message"]
                await w.beat(True)
                self.assertTrue(await asyncio.wait_for(task1, timeout=8))

                # Interrupted guest turn has ZERO synthetic reply, ZERO 👍, closed progress, and zero leak!
                self.assertEqual(self.answers(m_guest), [])
                self.assertEqual(self.app.message_view(m_guest["id"])["reactions"], [])
                self.assertIsNone(self.app.message_view(m_guest["id"])["progress"])
                guest_msgs = self.conv_messages(task["conversation_id"], client=guest)
                self.assertNotIn("SECRET_DM_TOKEN_42", json.dumps(guest_msgs))
                self.assertNotIn(f"#{m_dm_steer['id']}", json.dumps(guest_msgs))
                guest_prog = [p for p in recorded_progress if p[0] == m_guest["id"] and p[1] == "working"]
                for _, _, note, bullets, op in guest_prog:
                    self.assertNotIn("Break in", note or "")
                    self.assertNotIn(str(m_dm_steer["id"]), json.dumps({"note": note, "bullets": bullets}))
                self.assertTrue(
                    any(
                        op and op.get("summary") == "Break in"
                        and op.get("bullets") == [{"state": "active", "text": f"Break in — Owner (#{m_dm_steer['id']})"}]
                        for _, _, _, _, op in guest_prog
                    ),
                    guest_prog,
                )

                # Next turn runs the Owner DM steer and replies cleanly.
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=8))
                self.assertEqual(self.answers(m_dm_steer), ["private steer answer"])
                dm_prog = [p for p in recorded_progress if p[0] == m_dm_steer["id"] and p[1] == "working"]
                self.assertTrue(any(p[2] == "Break in" for p in dm_prog), dm_prog)
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

        # Crash recovery for single & coalesced-batch steer records (steer_paused_pending & handed with cancel_reason='steer').
        m_s1 = self.send("crash single steer")
        c1 = self.claim(self.agent_client, wait=0)
        self.agent_client.call("POST", f"/api/v1/deliveries/{c1['lease_id']}/delivered")

        m_b1 = self.send("crash batch member")
        m_b2 = self.send("crash batch anchor")
        st_cb, cb = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=5&coalesce_conv=1")
        self.assertEqual(st_cb, 200, cb)
        self.assertEqual(len(cb["items"]), 2)
        self.agent_client.call("POST", "/api/v1/deliveries/ack_batch", {"leases": [{"lease_id": it["lease_id"], "outcome": "delivered"} for it in cb["items"]]})

        m_pend = self.send("crash already steer_paused_pending")
        cp = self.claim(self.agent_client, wait=0)
        self.agent_client.call("POST", f"/api/v1/deliveries/{cp['lease_id']}/delivered")

        store.ledger_set(self.h, m_s1["id"], state="handed", cancel_reason="steer", cancel_steer={"sender_tier": "owner", "message_id": 777})
        store.ledger_set_many(self.h, {
            m_b1["id"]: {"state": "handed", "batch_anchor_id": m_b2["id"], "batch_member_ids": [m_b1["id"], m_b2["id"]], "batch_role": "member"},
            m_b2["id"]: {"state": "handed", "cancel_reason": "steer", "cancel_steer": {"sender_tier": "senator", "message_id": 888}, "batch_anchor_id": m_b2["id"], "batch_member_ids": [m_b1["id"], m_b2["id"]], "batch_role": "anchor"},
            m_pend["id"]: {"state": "steer_paused_pending", "outcome": "steer_paused", "cancel_reason": "steer"},
        })

        async def run_recover():
            rec_w = self.session()
            try:
                return rec_w.recover()
            finally:
                if rec_w._owns_heartbeat_executor:
                    rec_w._heartbeat_executor.shutdown(wait=False)

        self.assertIsNone(asyncio.run(run_recover()))

        for mid in (m_s1["id"], m_b1["id"], m_b2["id"], m_pend["id"]):
            rec = store.ledger_get(self.h, mid)
            self.assertEqual(rec["state"], "acked", rec)
            self.assertIsNone(rec.get("reply"))
            self.assertIsNone(self.app.message_view(mid)["progress"])
            self.assertEqual(self.app.message_view(mid)["reactions"], [])
        self.assertEqual(self.answers(m_s1), [])
        self.assertEqual(self.answers(m_b2), [])
        self.assertEqual(self.answers(m_pend), [])

    def test_real_handoff_preserves_busy_checkins_across_prepare_claim_model(self):
        self.fake(
            [],
            turns=[
                [
                    {
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "slow-call",
                            "kind": "execute",
                            "title": "Running long work",
                        }
                    },
                    {"wait_cancel": True},
                ],
                [
                    {
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "fast-steer-call",
                            "kind": "read",
                            "title": "Reading break-in target",
                        }
                    },
                    {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "handoff complete"}}},
                ],
            ],
        )

        checkins = []

        async def verify():
            w = self.session()
            orig_checkin = w.client.checkin
            orig_prepare = w.prepare_claim_model

            def spy_checkin(payload, **kwargs):
                checkins.append(
                    {
                        "busy": payload["status"]["busy"],
                        "active_message_id": payload.get("active_message_id"),
                        "has_active_key": "active_message_id" in payload,
                    }
                )
                return orig_checkin(payload, **kwargs)

            async def spy_prepare():
                # Ensure prepare_claim_model() hits ready_for_turn(refresh=True) on turn 2 too.
                w.next_beat = 0
                return await orig_prepare()

            w.client.checkin = spy_checkin
            w.prepare_claim_model = spy_prepare
            await w.connect()
            try:
                m_old = self.send("old turn work")
                t1 = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_old["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting active old turn")
                    await asyncio.sleep(0.02)
                w.next_beat = 0
                await w.beat(True)

                st_s, sres = self.owner_client.call(
                    "POST", f"/api/v1/admin/principals/{self.pid}/steer", {"body": "urgent steer turn"}
                )
                self.assertEqual(st_s, 200, sres)
                m_new = sres["message"]
                await w.beat(True)
                self.assertTrue(await asyncio.wait_for(t1, timeout=8))

                # Force ready_for_turn() inside next step() AND prepare_claim_model() to emit check-ins.
                w.next_beat = 0
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                self.assertEqual(self.answers(m_new), ["handoff complete"])

                old_busy_idx = next(
                    i for i, c in enumerate(checkins) if c["busy"] and c["active_message_id"] == m_old["id"]
                )
                new_busy_idx = next(
                    i for i, c in enumerate(checkins) if c["busy"] and c["active_message_id"] == m_new["id"]
                )
                handoff_window = checkins[old_busy_idx : new_busy_idx + 1]
                self.assertTrue(all(c["busy"] is True for c in handoff_window), checkins)
                self.assertFalse(
                    any(c["has_active_key"] and c["active_message_id"] is None for c in handoff_window),
                    checkins,
                )
                self.assertFalse(checkins[-1]["busy"])
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_inflight_working_put_orders_break_in_before_done_on_sse_stream(self):
        self.fake([{"wait_cancel": True}])
        self.agent_client.call("POST", "/api/v1/me/checkins", {"status": {"busy": False}})

        sse_events = []
        sse_done = threading.Event()
        before_ev = self.app.events.latest_id()
        m_slow = self.send("slow progress message")

        def read_sse():
            with self.owner_client.opener.open(self.base + f"/api/v1/events?last={before_ev}", timeout=6) as stream:
                for _ in range(120):
                    line = stream.readline()
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].decode("utf-8"))
                    except ValueError:
                        continue
                    if ev.get("message_id") == m_slow["id"] and "phase" in ev:
                        sse_events.append((ev.get("phase"), ev.get("summary")))
                        if ev.get("phase") == "done":
                            sse_done.set()
                            return

        reader = threading.Thread(target=read_sse, daemon=True)
        reader.start()

        async def verify():
            w = self.session()
            orig_progress = w.client.progress
            first_working_entered = threading.Event()
            release_first_working = threading.Event()
            gate_armed = [True]

            def gated_progress(mid, phase, summary=None, bullets=None, *, owner_progress=None):
                if gate_armed[0] and mid == m_slow["id"] and phase == "working" and summary == "Running tool":
                    gate_armed[0] = False
                    first_working_entered.set()
                    if not release_first_working.wait(timeout=5.0):
                        raise TimeoutError("first progress gate timed out")
                if owner_progress is not None:
                    return orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                return orig_progress(mid, phase, summary, bullets)

            w.client.progress = gated_progress
            await w.connect()
            try:
                t1 = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_slow["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting active turn")
                    await asyncio.sleep(0.02)

                # Start in-flight working PUT ("Running tool") and hold it mid-request.
                w.report_working(m_slow["id"], "Running tool", [{"state": "active", "text": "Running tool"}])
                self.assertTrue(
                    await asyncio.to_thread(first_working_entered.wait, 5.0),
                    "first working PUT never started",
                )

                # While the first PUT is in flight AND inside the 2s throttle window, interrupt with steer.
                await w.interrupt(
                    "steer",
                    steer={"request_id": "req-sse", "message_id": 9901, "sender_tier": "owner"},
                )
                self.assertIn(m_slow["id"], w._pending_steer_progress)
                release_first_working.set()
                self.assertTrue(await asyncio.wait_for(t1, timeout=8))
            finally:
                release_first_working.set()
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())
        self.assertTrue(sse_done.wait(timeout=5.0), f"missing done on SSE: {sse_events}")
        reader.join(timeout=2.0)
        self.assertIn(("working", "Running tool"), sse_events)
        self.assertIn(("working", "Break in"), sse_events)
        self.assertEqual(sse_events[-1], ("done", None))
        self.assertLess(sse_events.index(("working", "Running tool")), sse_events.index(("working", "Break in")))
        self.assertLess(sse_events.index(("working", "Break in")), len(sse_events) - 1)

    def test_pre_upgrade_reply_pending_steer_ledger_coerced_on_recover(self):
        self.agent_client.call("POST", "/api/v1/me/checkins", {"status": {"busy": False}})

        m_single = self.send("pre-upgrade single steer")
        c_s = self.claim(self.agent_client, wait=0)
        self.agent_client.call("POST", f"/api/v1/deliveries/{c_s['lease_id']}/delivered")

        m_b1 = self.send("pre-upgrade batch member")
        m_b2 = self.send("pre-upgrade batch anchor")
        st_b, cb = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=5&coalesce_conv=1")
        self.assertEqual(st_b, 200, cb)
        self.assertEqual(len(cb["items"]), 2)
        self.agent_client.call(
            "POST",
            "/api/v1/deliveries/ack_batch",
            {"leases": [{"lease_id": it["lease_id"], "outcome": "delivered"} for it in cb["items"]]},
        )

        m_unconf = self.send("pre-upgrade unconfirmed retry-limit steer")
        c_u = self.claim(self.agent_client, wait=0)
        self.agent_client.call("POST", f"/api/v1/deliveries/{c_u['lease_id']}/delivered")

        store.ledger_set(
            self.h,
            m_single["id"],
            state="reply_pending",
            reply="Paused for Owner break-in (#55).",
            cancel_reason="steer",
            cancel_steer={"sender_tier": "owner", "message_id": 55},
        )
        store.ledger_set_many(
            self.h,
            {
                m_b1["id"]: {
                    "state": "handed",
                    "batch_anchor_id": m_b2["id"],
                    "batch_member_ids": [m_b1["id"], m_b2["id"]],
                    "batch_role": "member",
                },
                m_b2["id"]: {
                    "state": "reply_pending",
                    "reply": "Paused for Owner break-in (#77).",
                    "cancel_reason": "steer",
                    "cancel_steer": {"sender_tier": "owner", "message_id": 77},
                    "batch_anchor_id": m_b2["id"],
                    "batch_member_ids": [m_b1["id"], m_b2["id"]],
                    "batch_role": "anchor",
                },
            },
        )
        store.ledger_set(
            self.h,
            m_unconf["id"],
            state="reply_unconfirmed",
            reply="Paused for Owner break-in (#88).",
            reply_error="retry_limit",
            cancel_reason="steer",
        )

        async def run_recover():
            rec_w = self.session()
            try:
                return rec_w.recover()
            finally:
                if rec_w._owns_heartbeat_executor:
                    rec_w._heartbeat_executor.shutdown(wait=False)

        self.assertIsNone(asyncio.run(run_recover()))

        for mid in (m_single["id"], m_b1["id"], m_b2["id"], m_unconf["id"]):
            rec = store.ledger_get(self.h, mid)
            self.assertEqual(rec["state"], "acked", rec)
            self.assertIsNone(rec.get("reply"))
            self.assertIsNone(self.app.message_view(mid)["progress"])
            self.assertEqual(self.app.message_view(mid)["reactions"], [])
        self.assertEqual(store.ledger_get(self.h, m_single["id"]).get("outcome"), "steer_paused")
        self.assertEqual(store.ledger_get(self.h, m_b2["id"]).get("outcome"), "steer_paused")
        self.assertEqual(store.ledger_get(self.h, m_unconf["id"]).get("outcome"), "steer_paused")
        self.assertEqual(self.answers(m_single), [])
        self.assertEqual(self.answers(m_b2), [])
        self.assertEqual(self.answers(m_unconf), [])

    def test_slow_inflight_and_break_in_exceeding_wait_budget_still_order_before_done(self):
        from legatuslib import session as session_mod

        self.fake([{"wait_cancel": True}])
        self.agent_client.call("POST", "/api/v1/me/checkins", {"status": {"busy": False}})

        sse_events = []
        sse_done = threading.Event()
        before_ev = self.app.events.latest_id()
        m_slow = self.send("slow budget overflow message")

        def read_sse():
            with self.owner_client.opener.open(self.base + f"/api/v1/events?last={before_ev}", timeout=8) as stream:
                for _ in range(160):
                    line = stream.readline()
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].decode("utf-8"))
                    except ValueError:
                        continue
                    if ev.get("message_id") == m_slow["id"] and "phase" in ev:
                        sse_events.append((ev.get("phase"), ev.get("summary")))
                        if ev.get("phase") == "done":
                            sse_done.set()
                            return

        reader = threading.Thread(target=read_sse, daemon=True)
        reader.start()

        async def verify():
            w = self.session()
            orig_progress = w.client.progress
            first_working_entered = threading.Event()
            release_first_working = threading.Event()
            post_step_rec = {}

            def slow_progress(mid, phase, summary=None, bullets=None, *, owner_progress=None):
                if mid == m_slow["id"] and phase == "working":
                    if summary == "Running tool":
                        first_working_entered.set()
                        if not release_first_working.wait(timeout=5.0):
                            raise TimeoutError("first working gate timed out")
                        time.sleep(0.4)
                    elif summary == "Break in":
                        time.sleep(0.4)
                if owner_progress is not None:
                    return orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                return orig_progress(mid, phase, summary, bullets)

            w.client.progress = slow_progress
            await w.connect()
            try:
                t1 = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_slow["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting active turn")
                    await asyncio.sleep(0.02)

                with patch.object(session_mod, "WORKING_PUT_TIMEOUT", 0.6):
                    w.report_working(m_slow["id"], "Running tool", [{"state": "active", "text": "Running tool"}])
                    self.assertTrue(
                        await asyncio.to_thread(first_working_entered.wait, 5.0),
                        "first working PUT never entered",
                    )
                    await w.interrupt(
                        "steer",
                        steer={"request_id": "req-slow-budget", "message_id": 9902, "sender_tier": "owner"},
                    )
                    self.assertIn(m_slow["id"], w._pending_steer_progress)
                    release_first_working.set()
                    self.assertTrue(await asyncio.wait_for(t1, timeout=8))

                # Wait budget (0.6s) expired while Break in was still running (~0.8s total):
                # done must be deferred to the writer thread and progress_done_pending kept True.
                post_step_rec.update(store.ledger_get(self.h, m_slow["id"]) or {})
                self.assertEqual(post_step_rec.get("state"), "acked", post_step_rec)
                self.assertEqual(post_step_rec.get("outcome"), "steer_paused", post_step_rec)
                self.assertIsNone(post_step_rec.get("reply"))
                self.assertTrue(post_step_rec.get("progress_done_pending"), post_step_rec)
            finally:
                release_first_working.set()
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())
        self.assertTrue(sse_done.wait(timeout=5.0), f"missing done on SSE: {sse_events}")
        reader.join(timeout=2.0)
        clear_deadline = time.monotonic() + 2.0
        while time.monotonic() < clear_deadline:
            if (store.ledger_get(self.h, m_slow["id"]) or {}).get("progress_done_pending") is False:
                break
            time.sleep(0.02)
        self.assertIs((store.ledger_get(self.h, m_slow["id"]) or {}).get("progress_done_pending"), False)
        self.assertIn(("working", "Running tool"), sse_events)
        self.assertIn(("working", "Break in"), sse_events)
        self.assertEqual(sse_events[-1], ("done", None))
        self.assertLess(sse_events.index(("working", "Running tool")), sse_events.index(("working", "Break in")))
        self.assertLess(sse_events.index(("working", "Break in")), len(sse_events) - 1)
        self.assertIsNone(self.app.message_view(m_slow["id"])["progress"])
        self.assertEqual(self.answers(m_slow), [])
        self.assertEqual(self.app.message_view(m_slow["id"])["reactions"], [])

    def test_same_process_recover_after_503_claim_preserves_inflight_break_in_and_clears_pending(self):
        from legatuslib import session as session_mod

        self.fake([{"wait_cancel": True}])
        self.agent_client.call("POST", "/api/v1/me/checkins", {"status": {"busy": False}})

        sse_events = []
        sse_done = threading.Event()
        before_ev = self.app.events.latest_id()
        m_slow = self.send("same-process 503 recovery message")

        def read_sse():
            with self.owner_client.opener.open(self.base + f"/api/v1/events?last={before_ev}", timeout=10) as stream:
                for _ in range(180):
                    line = stream.readline()
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].decode("utf-8"))
                    except ValueError:
                        continue
                    if ev.get("message_id") == m_slow["id"] and "phase" in ev:
                        sse_events.append((ev.get("phase"), ev.get("summary")))
                        if ev.get("phase") == "done":
                            sse_done.set()
                            return

        reader = threading.Thread(target=read_sse, daemon=True)
        reader.start()

        cb_lock = threading.Lock()
        done_calls = 0

        async def verify():
            nonlocal done_calls
            w = self.session()
            orig_progress = w.client.progress
            orig_claim = w.client.claim
            orig_recover = w.recover
            first_working_entered = threading.Event()
            release_first_working = threading.Event()
            break_in_entered = threading.Event()
            release_break_in = threading.Event()
            recover_during_break_in = threading.Event()
            stop_claims = threading.Event()
            claim_count = 0

            def slow_progress(mid, phase, summary=None, bullets=None, *, owner_progress=None):
                nonlocal done_calls
                if int(mid) == m_slow["id"] and phase == "working":
                    if summary == "Running tool":
                        first_working_entered.set()
                        if not release_first_working.wait(timeout=5.0):
                            raise TimeoutError("first working gate timed out")
                    elif summary == "Break in":
                        break_in_entered.set()
                        if not release_break_in.wait(timeout=5.0):
                            raise TimeoutError("break-in gate timed out")
                elif int(mid) == m_slow["id"] and phase == "done":
                    with cb_lock:
                        done_calls += 1
                if owner_progress is not None:
                    return orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                return orig_progress(mid, phase, summary, bullets)

            def scripted_claim(*args, **kwargs):
                nonlocal claim_count
                with cb_lock:
                    claim_count += 1
                    idx = claim_count
                if idx == 2:
                    raise LyraError(503, "unavailable")
                if idx >= 3:
                    if stop_claims.is_set():
                        return {}
                    kw = dict(kwargs)
                    kw["wait"] = 0
                    res = orig_claim(*args, **kw)
                    if not res or (not res.get("message") and not res.get("items")):
                        stop_claims.wait(0.05)
                    return res
                return orig_claim(*args, **kwargs)

            def wrapped_recover():
                res = orig_recover()
                if break_in_entered.is_set() and not release_break_in.is_set():
                    recover_during_break_in.set()
                return res

            w.client.progress = slow_progress
            w.client.claim = scripted_claim
            w.recover = wrapped_recover

            with patch.object(session_mod, "WORKING_PUT_TIMEOUT", 0.2), \
                 patch.object(session_mod, "BOARD_RETRY_DELAYS", (0.05,)):
                run_task = asyncio.create_task(w.run(once=False))
                try:
                    deadline = time.monotonic() + 5.0
                    while not (w.turn_active and w.active_mid == m_slow["id"]):
                        if run_task.done():
                            run_task.result()
                            self.fail("run() exited unexpectedly before active turn")
                        if time.monotonic() >= deadline:
                            self.fail("timed out awaiting active turn")
                        await asyncio.sleep(0.02)

                    w.report_working(m_slow["id"], "Running tool", [{"state": "active", "text": "Running tool"}])
                    self.assertTrue(
                        await asyncio.to_thread(first_working_entered.wait, 5.0),
                        "first working PUT never entered",
                    )
                    await w.interrupt(
                        "steer",
                        steer={"request_id": "req-503-recover", "message_id": 9903, "sender_tier": "owner"},
                    )
                    self.assertIn(m_slow["id"], w._pending_steer_progress)
                    release_first_working.set()
                    self.assertTrue(
                        await asyncio.to_thread(break_in_entered.wait, 5.0),
                        "queued Break in PUT never entered",
                    )
                    self.assertTrue(
                        await asyncio.to_thread(recover_during_break_in.wait, 5.0),
                        "same-process recover() did not run while Break in remained in flight",
                    )
                    with cb_lock:
                        self.assertEqual(done_calls, 0)
                    rec_mid = store.ledger_get(self.h, m_slow["id"]) or {}
                    self.assertEqual(rec_mid.get("outcome"), "steer_paused", rec_mid)
                    self.assertTrue(rec_mid.get("progress_done_pending"), rec_mid)

                    release_break_in.set()
                    self.assertTrue(
                        await asyncio.to_thread(sse_done.wait, 5.0),
                        f"missing done on SSE: {sse_events}",
                    )
                    clear_deadline = time.monotonic() + 2.0
                    while time.monotonic() < clear_deadline:
                        if (store.ledger_get(self.h, m_slow["id"]) or {}).get("progress_done_pending") is False:
                            break
                        await asyncio.sleep(0.02)
                    self.assertIs(
                        (store.ledger_get(self.h, m_slow["id"]) or {}).get("progress_done_pending"),
                        False,
                    )
                    stop_claims.set()
                    w.stop.set()
                    await asyncio.wait_for(run_task, timeout=5.0)
                    with cb_lock:
                        self.assertEqual(done_calls, 1)
                    self.assertIsNone(await asyncio.to_thread(orig_recover))
                    with cb_lock:
                        self.assertEqual(done_calls, 1)
                finally:
                    release_first_working.set()
                    release_break_in.set()
                    stop_claims.set()
                    w.stop.set()
                    if not run_task.done():
                        try:
                            await asyncio.wait_for(run_task, timeout=5.0)
                        except asyncio.TimeoutError:
                            run_task.cancel()
                            await asyncio.gather(run_task, return_exceptions=True)

        asyncio.run(verify())
        reader.join(timeout=2.0)
        self.assertIn(("thinking", None), sse_events)
        self.assertIn(("working", "Running tool"), sse_events)
        self.assertIn(("working", "Break in"), sse_events)
        self.assertEqual(sse_events[-1], ("done", None))
        self.assertLess(sse_events.index(("thinking", None)), sse_events.index(("working", "Running tool")))
        self.assertLess(sse_events.index(("working", "Running tool")), sse_events.index(("working", "Break in")))
        self.assertLess(sse_events.index(("working", "Break in")), len(sse_events) - 1)
        self.assertIsNone(self.app.message_view(m_slow["id"])["progress"])
        self.assertEqual(self.answers(m_slow), [])
        self.assertEqual(self.app.message_view(m_slow["id"])["reactions"], [])

    def test_deferred_done_failure_retains_progress_done_pending_for_recovery(self):
        from legatuslib import session as session_mod

        self.fake([{"wait_cancel": True}])
        self.agent_client.call("POST", "/api/v1/me/checkins", {"status": {"busy": False}})

        sse_events = []
        sse_done = threading.Event()
        before_ev = self.app.events.latest_id()
        m_slow = self.send("deferred done failure message")

        def read_sse():
            with self.owner_client.opener.open(self.base + f"/api/v1/events?last={before_ev}", timeout=10) as stream:
                for _ in range(180):
                    line = stream.readline()
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].decode("utf-8"))
                    except ValueError:
                        continue
                    if ev.get("message_id") == m_slow["id"] and "phase" in ev:
                        sse_events.append((ev.get("phase"), ev.get("summary")))
                        if ev.get("phase") == "done":
                            sse_done.set()
                            return

        reader = threading.Thread(target=read_sse, daemon=True)
        reader.start()

        cb_lock = threading.Lock()
        done_calls = 0

        async def verify():
            nonlocal done_calls
            w = self.session()
            orig_progress = w.client.progress
            first_working_entered = threading.Event()
            release_first_working = threading.Event()
            break_in_entered = threading.Event()
            release_break_in = threading.Event()
            failed_done_attempted = threading.Event()
            fail_next_done = True

            def slow_progress(mid, phase, summary=None, bullets=None, *, owner_progress=None):
                nonlocal done_calls, fail_next_done
                if int(mid) == m_slow["id"] and phase == "working":
                    if summary == "Running tool":
                        first_working_entered.set()
                        if not release_first_working.wait(timeout=5.0):
                            raise TimeoutError("first working gate timed out")
                    elif summary == "Break in":
                        break_in_entered.set()
                        if not release_break_in.wait(timeout=5.0):
                            raise TimeoutError("break-in gate timed out")
                elif int(mid) == m_slow["id"] and phase == "done":
                    with cb_lock:
                        done_calls += 1
                        should_fail = fail_next_done
                        fail_next_done = False
                    if should_fail:
                        failed_done_attempted.set()
                        raise LyraError(503, "unavailable")
                if owner_progress is not None:
                    return orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                return orig_progress(mid, phase, summary, bullets)

            w.client.progress = slow_progress
            await w.connect()
            try:
                t1 = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_slow["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting active turn")
                    await asyncio.sleep(0.02)

                with patch.object(session_mod, "WORKING_PUT_TIMEOUT", 0.2):
                    w.report_working(m_slow["id"], "Running tool", [{"state": "active", "text": "Running tool"}])
                    self.assertTrue(
                        await asyncio.to_thread(first_working_entered.wait, 5.0),
                        "first working PUT never entered",
                    )
                    await w.interrupt(
                        "steer",
                        steer={"request_id": "req-fail-done", "message_id": 9904, "sender_tier": "owner"},
                    )
                    self.assertIn(m_slow["id"], w._pending_steer_progress)
                    release_first_working.set()
                    self.assertTrue(
                        await asyncio.to_thread(break_in_entered.wait, 5.0),
                        "queued Break in PUT never entered",
                    )
                    self.assertTrue(await asyncio.wait_for(t1, timeout=8))

                release_break_in.set()
                self.assertTrue(
                    await asyncio.to_thread(failed_done_attempted.wait, 5.0),
                    "deferred done was not attempted by writer thread",
                )
                # Allow writer thread exception handling to complete and confirm progress_done_pending stayed True.
                await asyncio.sleep(0.05)
                self.assertFalse(w.working_in_flight(m_slow["id"]))
                rec_failed = store.ledger_get(self.h, m_slow["id"]) or {}
                self.assertTrue(rec_failed.get("progress_done_pending"), rec_failed)
                prog_now = self.app.message_view(m_slow["id"])["progress"]
                self.assertIsNotNone(prog_now)
                self.assertEqual(prog_now.get("summary"), "Break in")

                self.assertIsNone(await asyncio.to_thread(w.recover))
                rec_recovered = store.ledger_get(self.h, m_slow["id"]) or {}
                self.assertIs(rec_recovered.get("progress_done_pending"), False, rec_recovered)
                with cb_lock:
                    self.assertEqual(done_calls, 2)
            finally:
                release_first_working.set()
                release_break_in.set()
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())
        self.assertTrue(sse_done.wait(timeout=5.0), f"missing done on SSE: {sse_events}")
        reader.join(timeout=2.0)
        self.assertIn(("working", "Running tool"), sse_events)
        self.assertIn(("working", "Break in"), sse_events)
        self.assertEqual(sse_events[-1], ("done", None))
        self.assertLess(sse_events.index(("working", "Running tool")), sse_events.index(("working", "Break in")))
        self.assertLess(sse_events.index(("working", "Break in")), len(sse_events) - 1)
        self.assertIsNone(self.app.message_view(m_slow["id"])["progress"])
        self.assertEqual(self.answers(m_slow), [])
        self.assertEqual(self.app.message_view(m_slow["id"])["reactions"], [])

    def test_recover_while_deferred_done_in_flight_sends_single_done(self):
        from legatuslib import session as session_mod

        self.fake([], turns=[[{"wait_cancel": True}]])
        self.agent_client.call("POST", "/api/v1/me/checkins", {"status": {"busy": False}})

        sse_events = []
        sse_done = threading.Event()
        before_ev = self.app.events.latest_id()
        m_slow = self.send("slow turn for in-flight done recover test")

        def read_sse():
            with self.owner_client.opener.open(self.base + f"/api/v1/events?last={before_ev}", timeout=12) as stream:
                for _ in range(200):
                    line = stream.readline()
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].decode("utf-8"))
                    except ValueError:
                        continue
                    if ev.get("message_id") == m_slow["id"] and "phase" in ev:
                        sse_events.append((ev.get("phase"), ev.get("summary")))
                        if ev.get("phase") == "done":
                            sse_done.set()
                            return

        reader = threading.Thread(target=read_sse, daemon=True)
        reader.start()

        cb_lock = threading.Lock()
        done_calls = 0

        async def verify():
            nonlocal done_calls
            w = self.session()
            orig_progress = w.client.progress
            first_working_entered = threading.Event()
            release_first_working = threading.Event()
            break_in_entered = threading.Event()
            release_break_in = threading.Event()
            done_before_http = threading.Event()
            release_done_before_http = threading.Event()
            done_after_http = threading.Event()
            release_done_after_http = threading.Event()

            def slow_progress(mid, phase, summary=None, bullets=None, *, owner_progress=None):
                nonlocal done_calls
                if int(mid) == m_slow["id"] and phase == "working":
                    if summary == "Running tool":
                        first_working_entered.set()
                        if not release_first_working.wait(timeout=5.0):
                            raise TimeoutError("first working gate timed out")
                    elif summary == "Break in":
                        break_in_entered.set()
                        if not release_break_in.wait(timeout=5.0):
                            raise TimeoutError("break-in gate timed out")
                elif int(mid) == m_slow["id"] and phase == "done":
                    with cb_lock:
                        done_calls += 1
                    done_before_http.set()
                    if not release_done_before_http.wait(timeout=5.0):
                        raise TimeoutError("done Gate 1 timed out")
                    res = (
                        orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                        if owner_progress is not None
                        else orig_progress(mid, phase, summary, bullets)
                    )
                    done_after_http.set()
                    if not release_done_after_http.wait(timeout=5.0):
                        raise TimeoutError("done Gate 2 timed out")
                    return res
                if owner_progress is not None:
                    return orig_progress(mid, phase, summary, bullets, owner_progress=owner_progress)
                return orig_progress(mid, phase, summary, bullets)

            w.client.progress = slow_progress
            await w.connect()
            try:
                t1 = asyncio.create_task(w.step(once=True))
                deadline = time.monotonic() + 5.0
                while not (w.turn_active and w.active_mid == m_slow["id"]):
                    if time.monotonic() >= deadline:
                        self.fail("timed out awaiting active turn")
                    await asyncio.sleep(0.02)

                with patch.object(session_mod, "WORKING_PUT_TIMEOUT", 0.2):
                    w.report_working(m_slow["id"], "Running tool", [{"state": "active", "text": "Running tool"}])
                    self.assertTrue(
                        await asyncio.to_thread(first_working_entered.wait, 5.0),
                        "first working PUT never entered",
                    )
                    await w.interrupt(
                        "steer",
                        steer={"request_id": "req-inflight-done", "message_id": 9906, "sender_tier": "owner"},
                    )
                    self.assertIn(m_slow["id"], w._pending_steer_progress)
                    release_first_working.set()
                    self.assertTrue(
                        await asyncio.to_thread(break_in_entered.wait, 5.0),
                        "queued Break in PUT never entered",
                    )
                    self.assertTrue(await asyncio.wait_for(t1, timeout=8))

                # Release Break in; writer now pops close_after_working and holds at Gate 1 (before done HTTP).
                release_break_in.set()
                self.assertTrue(await asyncio.to_thread(done_before_http.wait, 5.0), "done Gate 1 never entered")
                self.assertFalse(w.working_in_flight(m_slow["id"]))
                self.assertIn(m_slow["id"], w._closing_progress_mids)
                self.assertIs((store.ledger_get(self.h, m_slow["id"]) or {}).get("progress_done_pending"), True)
                self.assertIsNone(await asyncio.to_thread(w.recover))
                with cb_lock:
                    self.assertEqual(done_calls, 1)

                # Release Gate 1 so HTTP done hits server, hold Gate 2 BEFORE _clear_progress_done_pending runs.
                release_done_before_http.set()
                self.assertTrue(await asyncio.to_thread(done_after_http.wait, 5.0), "done Gate 2 never entered")
                self.assertIn(m_slow["id"], w._closing_progress_mids)
                self.assertIs((store.ledger_get(self.h, m_slow["id"]) or {}).get("progress_done_pending"), True)
                self.assertIsNone(await asyncio.to_thread(w.recover))
                with cb_lock:
                    self.assertEqual(done_calls, 1)

                # Release Gate 2 and verify _closing_progress_mids & progress_done_pending clear cleanly.
                release_done_after_http.set()
                clear_deadline = time.monotonic() + 3.0
                while m_slow["id"] in (w._closing_progress_mids or ()):
                    if time.monotonic() >= clear_deadline:
                        self.fail("_closing_progress_mids never cleared")
                    await asyncio.sleep(0.01)
                self.assertEqual(w._closing_progress_mids, set())
                self.assertIs((store.ledger_get(self.h, m_slow["id"]) or {}).get("progress_done_pending"), False)
                self.assertIsNone(await asyncio.to_thread(w.recover))
                with cb_lock:
                    self.assertEqual(done_calls, 1)
            finally:
                release_first_working.set()
                release_break_in.set()
                release_done_before_http.set()
                release_done_after_http.set()
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())
        self.assertTrue(sse_done.wait(timeout=5.0), f"missing done on SSE: {sse_events}")
        reader.join(timeout=2.0)
        self.assertIn(("working", "Running tool"), sse_events)
        self.assertIn(("working", "Break in"), sse_events)
        self.assertEqual(sse_events[-1], ("done", None))
        self.assertEqual(sse_events.count(("done", None)), 1)
        self.assertLess(sse_events.index(("working", "Running tool")), sse_events.index(("working", "Break in")))
        self.assertLess(sse_events.index(("working", "Break in")), len(sse_events) - 1)
        self.assertIsNone(self.app.message_view(m_slow["id"])["progress"])
        self.assertEqual(self.answers(m_slow), [])
        self.assertEqual(self.app.message_view(m_slow["id"])["reactions"], [])

    def test_guest_silent_denial_recovery_mixed_batch_isolation_and_capability_skip(self):
        # 1. Mixed-batch safeguard on real server: Owner + Guest messages NEVER coalesce together.
        proj = self.owner_client.call(
            "POST",
            "/api/v1/projects",
            {"name": "Task306 Batch2 Loopback", "pm_principal_id": self.pid, "member_ids": [self.pid]},
        )[1]["project"]
        pcid = proj["conversation_id"]
        inv = self.owner_client.call(
            "POST", "/api/v1/admin/guests/invites",
            {"label": "Guest306", "project_ids": [proj["id"]], "can_message_agents": True},
        )[1]
        guest = fixture.Client(self.base)
        self.assertEqual(
            guest.call("POST", "/api/v1/auth/guest/signup", {
                "code": inv["code"], "username": f"g306_{self._handle_seq}", "password": fixture.PASSWORD,
            })[0],
            200,
        )
        route = f"/api/v1/conversations/{pcid}/messages"
        o1 = self.owner_client.call("POST", route, {"body": f"@{self.h} owner first"})[1]["message"]
        g1 = guest.call("POST", route, {"body": f"@{self.h} guest second"})[1]["message"]
        o2 = self.owner_client.call("POST", route, {"body": f"@{self.h} owner third"})[1]["message"]
        g2 = guest.call("POST", route, {"body": f"@{self.h} guest fourth"})[1]["message"]

        st_c1, c1 = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=4&coalesce_conv=1")
        st_c2, c2 = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=4&coalesce_conv=1")
        st_c3, c3 = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=4&coalesce_conv=1")
        st_c4, c4 = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=4&coalesce_conv=1")
        for st in (st_c1, st_c2, st_c3, st_c4):
            self.assertEqual(st, 200)
        self.assertEqual([it["message"]["id"] for it in c1["items"]], [o1["id"]])
        self.assertEqual([it["message"]["id"] for it in c2["items"]], [g1["id"]])
        self.assertEqual([it["message"]["id"] for it in c3["items"]], [o2["id"]])
        self.assertEqual([it["message"]["id"] for it in c4["items"]], [g2["id"]])
        for c in (c1, c2, c3, c4):
            for it in c["items"]:
                self.agent_client.call("POST", f"/api/v1/deliveries/{it['lease_id']}/delivered", {})

        # 2. Defensive step() partitioning if a mock server ever coalesced [owner, guest] together,
        # plus direct turn_batch mixed guard.
        om = self.owner_client.call("POST", route, {"body": f"@{self.h} owner split"})[1]["message"]
        gm = guest.call("POST", route, {"body": f"@{self.h} guest split"})[1]["message"]
        st_om, claim_om = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=1")
        st_gm, claim_gm = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=1")
        self.assertEqual((st_om, st_gm), (200, 200))

        # 3. Path A coalesced multi-message guest batch queued before connect -> silent settlement (0 replies, 0 👍).
        self.definition["sessions"][0]["coalesce_limit"] = 4
        self.save_config()
        ga = guest.call("POST", route, {"body": f"@{self.h} path a 1"})[1]["message"]
        gb = guest.call("POST", route, {"body": f"@{self.h} path a 2"})[1]["message"]

        async def run_phase_a_and_split():
            w = self.session()
            await w.connect()
            try:
                self.assertIs(w.presence(True, False)["capabilities"]["guest_turns"], False)
                mixed_resp = {"items": [claim_om, claim_gm]}
                with patch.object(w.client, "claim", side_effect=[mixed_resp]):
                    self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                self.assertEqual(self.answers(om), ["hello world"])
                self.assertEqual(self.answers(gm), [])
                self.assertEqual(self.app.message_view(gm["id"])["reactions"], [])
                self.assertEqual(store.ledger_get(self.h, gm["id"])["outcome"], "guest_denied")

                # Claim coalesced [ga, gb] via Path A (never spawns/prompts ACP).
                with patch.object(w.adapter, "prompt", wraps=w.adapter.prompt) as prompt_spy, \
                        patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy, \
                        patch.object(w.client, "react", wraps=w.client.react) as react_spy:
                    self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                    prompt_spy.assert_not_awaited()
                    reply_spy.assert_not_called()
                    react_spy.assert_not_called()
                self.assertEqual(self.answers(ga), [])
                self.assertEqual(self.answers(gb), [])
                self.assertEqual(self.app.message_view(ga["id"])["reactions"], [])
                self.assertEqual(self.app.message_view(gb["id"])["reactions"], [])
                self.assertEqual(store.ledger_get(self.h, ga["id"])["state"], "acked")
                self.assertEqual(store.ledger_get(self.h, gb["id"])["state"], "acked")
                self.assertEqual(store.ledger_get(self.h, gb["id"])["outcome"], "guest_denied")
                self.assertEqual(self.app.message_view(gb["id"])["state"], "delivered")
                self.assertIsNone(self.app.message_view(gb["id"])["progress"])
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(run_phase_a_and_split())

        # 4. Path B (read_only with enforces_read_permission=True):
        #    (a) denied tool + empty final -> silent settlement (0 replies, 0 👍, Tool policy injected)
        #    (b) denied tool + clean post-denial text -> clean text delivered (no denial spam)
        #    (c) Owner denied tool -> legacy explicit non-guest denial preserved!
        self.definition["permission_policy"] = "read_only"
        self.definition["guest_policy"] = "read_only"
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()

        perm_step = {
            "permission": {
                "toolCall": {"toolCallId": "exec-1", "kind": "execute"},
                "options": [
                    {"kind": "reject_once", "optionId": "no"},
                    {"kind": "allow_once", "optionId": "yes"},
                ],
            }
        }
        self.fake([], turns=[
            [perm_step],
            [perm_step, {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Clean read-only answer"}}}],
            [perm_step],
        ])

        async def run_path_b():
            w = self.session()
            await w.connect()
            try:
                self.assertIs(w.presence(True, False)["capabilities"]["guest_turns"], True)

                # (a) Guest denied execute + empty final reply -> silent settlement, 0 👍, Tool policy in prompt.
                g_empty = guest.call("POST", route, {"body": f"@{self.h} hello world"})[1]["message"]
                with patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy, \
                        patch.object(w.client, "react", wraps=w.client.react) as react_spy:
                    self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                    reply_spy.assert_not_called()
                    react_spy.assert_not_called()
                self.assertEqual(self.answers(g_empty), [])
                self.assertEqual(self.app.message_view(g_empty["id"])["reactions"], [])
                self.assertEqual(store.ledger_get(self.h, g_empty["id"])["state"], "acked")
                self.assertEqual(store.ledger_get(self.h, g_empty["id"])["outcome"], "guest_denied")
                self.assertIsNone(self.app.message_view(g_empty["id"])["progress"])

                # (b) Guest denied execute + clean post-denial answer -> delivers clean text without denial spam.
                g_clean = guest.call("POST", route, {"body": f"@{self.h} hello clean"})[1]["message"]
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                self.assertEqual(self.answers(g_clean), ["Clean read-only answer"])

                # (c) Owner denied execute + empty final -> legacy explicit host denial preserved!
                o_deny = self.owner_client.call("POST", route, {"body": f"@{self.h} owner exec"})[1]["message"]
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                o_ans = self.answers(o_deny)
                self.assertEqual(len(o_ans), 1)
                self.assertIn("read-only setting doesn't allow running commands", o_ans[0])

                # (d) Direct turn_batch mixed-guard defense: never silences non-guest message.
                w.cancel_reason = None
                w.force_due = lambda: False
                w._guest_turns_mixed_test = True
                saved = []
                with patch.object(store, "ledger_set", side_effect=lambda h, mid, **kw: (saved.append(kw), kw)[-1]), \
                        patch.object(w, "deliver", return_value=None), \
                        patch.object(w, "finish_guest_denied", side_effect=AssertionError("must not silence non-guest")), \
                        patch.object(w, "_can_enforce_deny_all", return_value=False):
                    w.cfg = {**w.cfg, "permission_policy": "deny_all", "guest_policy": "deny_all"}
                    await w.turn_batch(
                        [{"id": 9001, "sender": {"kind": "owner"}}, {"id": 9002, "sender": {"kind": "guest"}}],
                        {"id": 9002, "sender": {"kind": "guest"}},
                    )
                self.assertEqual(saved[-1]["state"], "reply_pending")
                self.assertEqual(saved[-1]["reply"], guest_denial("deny_all"))
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(run_path_b())
        prompts = self.prompts_in_trace()
        self.assertGreaterEqual(len(prompts), 3)
        self.assertIn("Tool policy: read-only access for this Guest turn", prompts[-2])
        self.assertNotIn("Tool policy:", prompts[-1])

    def test_cr_regressions_closed_owner_claim_recovery_hook_repair_and_mixed_batch(self):
        proj = self.owner_client.call(
            "POST",
            "/api/v1/projects",
            {"name": "Task306 CR Regressions", "pm_principal_id": self.pid, "member_ids": [self.pid]},
        )[1]["project"]
        pcid = proj["conversation_id"]
        inv = self.owner_client.call(
            "POST", "/api/v1/admin/guests/invites",
            {"label": "GuestCR", "project_ids": [proj["id"]], "can_message_agents": True},
        )[1]
        guest = fixture.Client(self.base)
        self.assertEqual(
            guest.call("POST", "/api/v1/auth/guest/signup", {
                "code": inv["code"], "username": f"g306cr_{self._handle_seq}", "password": fixture.PASSWORD,
            })[0],
            200,
        )
        route = f"/api/v1/conversations/{pcid}/messages"
        self.definition["permission_policy"] = "read_only"
        self.definition["guest_policy"] = "read_only"
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()

        perm_step = {
            "permission": {
                "toolCall": {"toolCallId": "exec-cr", "kind": "execute"},
                "options": [
                    {"kind": "reject_once", "optionId": "no"},
                    {"kind": "allow_once", "optionId": "yes"},
                ],
            }
        }
        # Scripted ACP turns in exact execution order:
        # 0: g1 denied + empty (leaves summary.silent_guest_denial=True)
        # 1-2: g_rec_clean empty -> recovery denied + clean answer
        # 3-4: g_rec_empty empty -> recovery denied + empty
        # 5: g_rec_err empty (turn 6 recovery raises TransportError in wrapper)
        # 6: repair_clean denied + clean repaired answer
        # 7: repair_empty denied + empty
        # (repair_err raises TransportError in wrapper)
        # 8-9: mixed [o_mix, g_mix] empty -> recovery denied + empty -> must deliver NO_TEXT
        # 10: repair_mixed denied + empty -> must resend marked fallback (not guest_denied)
        self.fake([], turns=[
            [perm_step],
            [],
            [perm_step, {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Clean guest recovery answer"}}}],
            [],
            [perm_step],
            [],
            [perm_step, {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Repaired safe guest answer"}}}],
            [perm_step],
            [],
            [perm_step],
            [perm_step],
        ])

        async def verify():
            w = self.session()
            await w.connect()
            try:
                # 1. Finding 1: Unrecovered Guest denial followed by closed-lease Owner claim must post RESTARTED.
                g1 = guest.call("POST", route, {"body": f"@{self.h} guest denied first"})[1]["message"]
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                self.assertTrue(w.summary.silent_guest_denial)
                self.assertEqual(store.ledger_get(self.h, g1["id"])["outcome"], "guest_denied")
                self.assertEqual(self.answers(g1), [])

                o_closed = self.owner_client.call("POST", route, {"body": f"@{self.h} owner closed lease"})[1]["message"]
                st_oc, cl_oc = self.agent_client.call("POST", "/api/v1/deliveries/claim?wait=0&limit=1")
                self.assertEqual(st_oc, 200)
                self.assertEqual(cl_oc["message"]["id"], o_closed["id"])
                oc_lease = cl_oc["lease_id"]
                with patch.object(w, "confirm_handoff", return_value="lease_closed"):
                    self.assertTrue(await asyncio.wait_for(w.handle_claim(o_closed, oc_lease), timeout=10))
                self.agent_client.call("POST", f"/api/v1/deliveries/{oc_lease}/delivered", {})
                self.assertFalse(w.summary.silent_guest_denial)
                self.assertEqual(self.answers(o_closed), [RESTARTED])
                self.assertEqual(store.ledger_get(self.h, o_closed["id"])["state"], "acked")
                self.assertNotEqual(store.ledger_get(self.h, o_closed["id"]).get("outcome"), "guest_denied")

                # 2a. Finding 2a: Denied tool + clean Guest answer during EMPTY_REPLY_RECOVERY_PROMPT is delivered.
                g_rec_clean = guest.call("POST", route, {"body": f"@{self.h} recovery clean"})[1]["message"]
                self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                self.assertEqual(self.answers(g_rec_clean), ["Clean guest recovery answer"])
                self.assertEqual(store.ledger_get(self.h, g_rec_clean["id"])["state"], "acked")
                self.assertNotEqual(store.ledger_get(self.h, g_rec_clean["id"]).get("outcome"), "guest_denied")

                # 2b. Finding 2b: Denied tool + empty answer during empty-reply recovery settles silently.
                g_rec_empty = guest.call("POST", route, {"body": f"@{self.h} recovery empty deny"})[1]["message"]
                with patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy, \
                        patch.object(w.client, "react", wraps=w.client.react) as react_spy:
                    self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                    reply_spy.assert_not_called()
                    react_spy.assert_not_called()
                self.assertEqual(self.answers(g_rec_empty), [])
                self.assertEqual(store.ledger_get(self.h, g_rec_empty["id"])["state"], "acked")
                self.assertEqual(store.ledger_get(self.h, g_rec_empty["id"])["outcome"], "guest_denied")

                # 2b-err: Denied tool + TransportError during EMPTY_REPLY_RECOVERY_PROMPT (L3658/L3678) settles silently.
                g_rec_err = guest.call("POST", route, {"body": f"@{self.h} recovery error deny"})[1]["message"]
                orig_prompt = w.adapter.prompt

                async def prompt_fail_on_recovery(text, **kw):
                    if text == EMPTY_REPLY_RECOVERY_PROMPT:
                        w.on_event({"kind": "approval.decided", "id": "rec-err-1", "denied": True, "tool": "execute", "policy": "deny_all"})
                        raise TransportError("lost recovery connection")
                    return await orig_prompt(text, **kw)

                with patch.object(w.adapter, "prompt", side_effect=prompt_fail_on_recovery), \
                        patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy, \
                        patch.object(w.client, "react", wraps=w.client.react) as react_spy:
                    self.assertTrue(await asyncio.wait_for(w.step(once=True), timeout=10))
                    reply_spy.assert_not_called()
                    react_spy.assert_not_called()
                self.assertEqual(self.answers(g_rec_err), [])
                self.assertEqual(store.ledger_get(self.h, g_rec_err["id"])["state"], "acked")
                self.assertEqual(store.ledger_get(self.h, g_rec_err["id"])["outcome"], "guest_denied")

                # 2c. Finding 2c: Hook repair (_repair_final) on repair_or_mark rejected Guest drafts.
                rejected = "DRAFT_REJECTED_BY_HOOK_DO_NOT_RESEND"
                policy_err = LyraError(
                    422,
                    "policy_rejected",
                    body={"rule_id": 103, "rule_name": "Privacy", "action": "repair_or_mark", "hint": "Rewrite cleanly."},
                )

                async def make_hook_notice(msg_obj, *, guest_flag=True, allow_silent=True):
                    mid = msg_obj["id"]
                    w.save(last_provider_mid=mid)
                    rec = w.drafts.save(
                        self.h,
                        mid,
                        rejected,
                        hook_session_id=w.adapter.session_id,
                        guest=guest_flag,
                        allow_silent_guest_denial=allow_silent,
                    )
                    with patch.object(w.client, "reply", side_effect=policy_err):
                        return mid, w.deliver(mid, rec)

                # Subcase 2c-1: Repair hits denied tool then produces clean Guest answer -> delivers clean answer only.
                g_rep_clean = guest.call("POST", route, {"body": "repair clean"})[1]["message"]
                mid_rc, notice_rc = await make_hook_notice(g_rep_clean)
                with patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy:
                    self.assertIsNone(await asyncio.wait_for(w._repair_final(mid_rc, notice_rc), timeout=10))
                reply_spy.assert_called_once()
                self.assertEqual(reply_spy.call_args.args[1], "Repaired safe guest answer")
                self.assertFalse(reply_spy.call_args.kwargs.get("hook_fallback", False))
                self.assertEqual(self.answers(g_rep_clean), ["Repaired safe guest answer"])
                self.assertEqual(store.ledger_get(self.h, mid_rc)["state"], "acked")

                # Subcase 2c-2: Repair hits denied tool then empty reply -> settles silently, never resends rejected draft.
                g_rep_empty = guest.call("POST", route, {"body": "repair empty deny"})[1]["message"]
                mid_re, notice_re = await make_hook_notice(g_rep_empty)
                with patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy, \
                        patch.object(w.client, "react", wraps=w.client.react) as react_spy:
                    self.assertIsNone(await asyncio.wait_for(w._repair_final(mid_re, notice_re), timeout=10))
                    reply_spy.assert_not_called()
                    react_spy.assert_not_called()
                self.assertEqual(self.answers(g_rep_empty), [])
                rec_re = store.ledger_get(self.h, mid_re)
                self.assertEqual(rec_re["state"], "acked")
                self.assertEqual(rec_re["outcome"], "guest_denied")
                self.assertIsNone(rec_re["pending_draft"])

                # Subcase 2c-3: Repair hits denied tool then raises TransportError -> settles silently, never resends rejected draft.
                g_rep_err = guest.call("POST", route, {"body": "repair error deny"})[1]["message"]
                mid_rx, notice_rx = await make_hook_notice(g_rep_err)

                async def repair_transport_error(text, **kw):
                    w.on_event({"kind": "approval.decided", "id": "rep-err-1", "denied": True, "tool": "execute", "policy": "deny_all"})
                    raise TransportError("repair connection lost")

                with patch.object(w.adapter, "prompt", side_effect=repair_transport_error), \
                        patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy, \
                        patch.object(w.client, "react", wraps=w.client.react) as react_spy:
                    self.assertIsNone(await asyncio.wait_for(w._repair_final(mid_rx, notice_rx), timeout=10))
                    reply_spy.assert_not_called()
                    react_spy.assert_not_called()
                self.assertEqual(self.answers(g_rep_err), [])
                rec_rx = store.ledger_get(self.h, mid_rx)
                self.assertEqual(rec_rx["state"], "acked")
                self.assertEqual(rec_rx["outcome"], "guest_denied")
                self.assertIsNone(rec_rx["pending_draft"])

                # 4. Finding 4: Mixed [owner, guest] batch must keep allow_silent_guest_denial=False in empty-reply recovery & repair.
                o_mix = {
                    **self.owner_client.call("POST", route, {"body": "mixed owner"})[1]["message"],
                    "conversation_kind": "project",
                    "conversation_title": proj["name"],
                }
                g_mix = {
                    **guest.call("POST", route, {"body": "mixed guest"})[1]["message"],
                    "conversation_kind": "project",
                    "conversation_title": proj["name"],
                }
                await asyncio.wait_for(w.turn_batch([o_mix, g_mix], g_mix), timeout=10)
                self.assertEqual(self.answers(g_mix), [NO_TEXT])
                rec_mix = store.ledger_get(self.h, g_mix["id"])
                self.assertEqual(rec_mix["state"], "acked")
                self.assertNotEqual(rec_mix.get("outcome"), "guest_denied")
                self.assertIs(rec_mix["allow_silent_guest_denial"], False)

                g_mix_rep = guest.call("POST", route, {"body": "mixed repair"})[1]["message"]
                mid_rm, notice_rm = await make_hook_notice(g_mix_rep, guest_flag=True, allow_silent=False)
                with patch.object(w.client, "reply", wraps=w.client.reply) as reply_spy:
                    self.assertIsNone(await asyncio.wait_for(w._repair_final(mid_rm, notice_rm), timeout=10))
                reply_spy.assert_called_once()
                self.assertEqual(reply_spy.call_args.args[1], rejected)
                self.assertTrue(reply_spy.call_args.kwargs.get("hook_fallback"))
                self.assertNotEqual(store.ledger_get(self.h, mid_rm).get("outcome"), "guest_denied")
            finally:
                await w.adapter.close()
                await w.disconnect()

        asyncio.run(verify())

    def test_guest_hook_repair_crash_after_terminal_event_restarts_cleanly(self):
        proj = self.owner_client.call(
            "POST",
            "/api/v1/projects",
            {"name": "Task306 Hook Repair Restart", "pm_principal_id": self.pid, "member_ids": [self.pid]},
        )[1]["project"]
        pcid = proj["conversation_id"]
        inv = self.owner_client.call(
            "POST", "/api/v1/admin/guests/invites",
            {"label": "GuestHookCrash", "project_ids": [proj["id"]], "can_message_agents": True},
        )[1]
        guest = fixture.Client(self.base)
        self.assertEqual(
            guest.call("POST", "/api/v1/auth/guest/signup", {
                "code": inv["code"], "username": f"g306hc_{self._handle_seq}", "password": fixture.PASSWORD,
            })[0],
            200,
        )
        route = f"/api/v1/conversations/{pcid}/messages"
        self.definition["permission_policy"] = "read_only"
        self.definition["guest_policy"] = "read_only"
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.save_config()

        term = "FORBIDDEN_GUEST_TERM"
        st_hook, hook_res = self.owner_client.call("POST", "/api/v1/hooks", {
            "name": "Guest forbid term",
            "kind": "forbid_terms",
            "action": "repair_or_mark",
            "config_json": {"terms": [term]},
        })
        self.assertEqual(st_hook, 200, hook_res)
        hook_id = hook_res["hook"]["id"]
        self.addCleanup(self.owner_client.call, "DELETE", f"/api/v1/hooks/{hook_id}")

        perm_step = {
            "permission": {
                "toolCall": {"toolCallId": "exec-hc", "kind": "execute"},
                "options": [
                    {"kind": "reject_once", "optionId": "no"},
                    {"kind": "allow_once", "optionId": "yes"},
                ],
            }
        }
        rejected = f"Draft containing {term}."
        pads_dir = store.hdir(self.h) / "pending-reply-pads"

        async def run_crash_and_restart(msg_obj, script_turns, clean_expected=None):
            mid = msg_obj["id"]
            self.fake([], turns=script_turns)
            w1 = self.session()
            await w1.connect()
            orig_prompt = w1.adapter.prompt
            prompt_calls = 0

            async def crash_after_repair_terminal_event(text, **kw):
                nonlocal prompt_calls
                prompt_calls += 1
                res = await orig_prompt(text, **kw)
                if prompt_calls == 2:
                    raise RuntimeError("simulated stop after terminal event")
                return res

            try:
                with patch.object(w1.adapter, "prompt", side_effect=crash_after_repair_terminal_event):
                    with self.assertRaisesRegex(RuntimeError, "simulated stop after terminal event"):
                        await asyncio.wait_for(w1.step(once=True), timeout=10)
            finally:
                await w1.adapter.close()
                await w1.disconnect()

            self.assertEqual(prompt_calls, 2)
            self.assertEqual(self.answers(msg_obj), [])
            pre_rec = store.ledger_get(self.h, mid)
            self.assertIs(pre_rec["hook_repair_pending"], False)
            self.assertNotIn(term, store.ledger_path(self.h).read_text(encoding="utf-8"))
            if pads_dir.exists():
                for pad in pads_dir.iterdir():
                    self.assertNotIn(term.encode("utf-8"), pad.read_bytes())

            if clean_expected is None:
                self.assertEqual(pre_rec["state"], "guest_denied_pending")
                self.assertEqual(pre_rec["outcome"], "guest_denied")
                self.assertIsNone(pre_rec["pending_draft"])
                self.assertEqual(list(pads_dir.glob("*")) if pads_dir.exists() else [], [])
            else:
                self.assertEqual(pre_rec["state"], "reply_pending")
                self.assertFalse(pre_rec.get("hook_fallback", False))
                self.assertFalse(pre_rec.get("hook_placeholder", False))
                self.assertEqual(w1.drafts.read(pre_rec), clean_expected)

            prompts_before_restart = len(self.prompts_in_trace())
            w2 = self.session()
            with patch.object(w2.client, "reply", wraps=w2.client.reply) as reply_spy, \
                    patch.object(w2.client, "react", wraps=w2.client.react) as react_spy:
                try:
                    self.assertTrue(await asyncio.wait_for(w2.run(once=True), timeout=10))
                finally:
                    await w2.adapter.close()
                    await w2.disconnect()
                self.assertEqual(len(self.prompts_in_trace()), prompts_before_restart)
                if clean_expected is None:
                    reply_spy.assert_not_called()
                    react_spy.assert_not_called()
                    self.assertEqual(self.answers(msg_obj), [])
                    self.assertEqual(self.app.message_view(mid)["reactions"], [])
                    self.assertIsNone(self.app.message_view(mid)["progress"])
                    post_rec = store.ledger_get(self.h, mid)
                    self.assertEqual(post_rec["state"], "acked")
                    self.assertEqual(post_rec["outcome"], "guest_denied")
                else:
                    react_spy.assert_not_called()
                    reply_spy.assert_called_once()
                    self.assertEqual(reply_spy.call_args.args[1], clean_expected)
                    self.assertFalse(reply_spy.call_args.kwargs.get("hook_fallback", False))
                    self.assertEqual(self.answers(msg_obj), [clean_expected])
                    post_rec = store.ledger_get(self.h, mid)
                    self.assertEqual(post_rec["state"], "acked")
                    self.assertEqual(list(pads_dir.glob("*")) if pads_dir.exists() else [], [])

        # Case 1: Guest repair ends silently (tool denied, no clean text) -> crash after terminal event -> silent restart.
        g1 = guest.call("POST", route, {"body": f"@{self.h} hook crash silent"})[1]["message"]
        asyncio.run(run_crash_and_restart(
            g1,
            [
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": rejected}}}],
                [perm_step],
            ],
            clean_expected=None,
        ))

        # Case 2: Guest repair produces a clean answer after a denied tool -> crash after terminal event -> delivers clean answer.
        g2 = guest.call("POST", route, {"body": f"@{self.h} hook crash clean"})[1]["message"]
        asyncio.run(run_crash_and_restart(
            g2,
            [
                [{"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": rejected}}}],
                [perm_step, {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Clean repaired guest reply"}}}],
            ],
            clean_expected="Clean repaired guest reply",
        ))


if __name__ == "__main__":
    unittest.main()
