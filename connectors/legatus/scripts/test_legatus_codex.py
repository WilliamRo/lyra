"""Offline native-Codex contract checks, including Windows process and policy boundaries."""
import asyncio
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

from legatuslib import config
from legatuslib.codex import CodexSession, error_kind, rate_metrics
from legatuslib.events import Summary
from legatuslib.connector import store
from legatuslib.jsonrpc import RpcError, TransportError
from legatuslib.session import Session, turn_policy
from test_legatus_host import Isolated, fixture


FAKE = Path(__file__).with_name("fake_codex_app_server.py")
ARGV = [sys.executable, "-B", "-u", str(FAKE)]


def run_host_with_stalled_reporter(marker):
    """Isolated process fixture for a transport that never releases its read."""
    from legatuslib import host
    from legatuslib.quota import Sample
    from legatuslib.session import ACPClient
    root, rows = config.load()
    cfg = next(iter(rows.values()))
    cfg.update(argv=ARGV, drain_seconds=0)
    me = ACPClient.me
    def read(client, **kwargs):
        if kwargs:
            Path(marker).touch()
            threading.Event().wait()
        return me(client, **kwargs)
    identity = "fixture-user/account-A"
    sample = Sample([{"name": "Weekly window", "used_pct": 47}], time.monotonic(), time.time(), identity)
    with patch.object(ACPClient, "me", read), patch("legatuslib.pool.local_identity", return_value=identity), \
            patch.object(CodexSession, "usage_for_checkin", return_value=sample):
        return asyncio.run(host.run(root, rows))


class Protocol(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.summary = Summary(workspace=self.root)
        self.events = []
        self.env = {**os.environ, "LEGATUS_TEST_TRACE": str(self.root / "trace")}
        identity_patch = patch("legatuslib.codex.openai_identity", return_value="fixture-account")
        self.account = identity_patch.start()
        self.addCleanup(identity_patch.stop)
        self.client = CodexSession(self.root, self.event, env=self.env, work_steps=lambda: self.summary.steps,
                                   control_timeout=4)
        self.addAsyncCleanup(self.client.close)

    def event(self, event):
        self.events.append(event)
        self.summary.consume(event)

    async def open(self, resume=None, **script):
        self.env["LEGATUS_TEST_CODEX"] = json.dumps(script)
        await self.client.open(ARGV, log_path=self.root / "stderr", resume_id=resume)
        if script.get("catalog") != "pending":
            await self.client._catalog_task
        if self.client._quota_task and script.get("quota") != "pending":
            await self.client._quota_task

    def trace(self):
        return [json.loads(x) for x in (self.root / "trace").read_text().splitlines()]

    async def test_roundtrip_and_privacy(self):
        await self.open(quota_account="fixture-account")
        await self.client.prompt("synthetic turn")
        self.assertEqual(self.summary.reply, "OK")
        self.assertEqual(self.client.context_pct, 21)
        self.assertEqual(self.client.rate_limits_usage().metrics[0]["name"], "Weekly window")
        events = json.dumps([self.events, self.summary.progress(), self.client.version])
        for secret in ("PRIVATE_HOST", "PRIVATE_TOKEN", "PRIVATE_STDOUT", "PRIVATE_COMMENT", "PRIVATE_QUERY",
                       "PRIVATE_ACCOUNT", "PRIVATE_DIFF", "PRIVATE_PATH", "private@example.test"):
            self.assertNotIn(secret, events)
        trace = self.trace()
        self.assertEqual([m["method"] for m in trace[:6]], ["initialize", "initialized", "account/read",
                         "model/list", "thread/start", "account/rateLimits/read"])
        self.assertTrue(all("jsonrpc" not in m for m in trace))
        self.assertFalse(trace[0]["params"]["capabilities"]["experimentalApi"])
        self.assertEqual(trace[4]["params"]["sandbox"], "read-only")
        turn = next(m["params"] for m in trace if m["method"] == "turn/start")
        self.assertEqual((turn["sandboxPolicy"], turn["approvalPolicy"]), ({"type": "readOnly"}, "on-request"))
        self.assertTrue(any(e["kind"] == "plan" for e in self.events))

    @unittest.skipUnless(os.name == "nt", "Windows job objects")
    async def test_windows_job_closes_child_tree(self):
        import ctypes
        from ctypes import wintypes
        pidfile = self.root / "child.pid"
        from legatuslib.windows_job import CREATE_SUSPENDED
        with patch("asyncio.create_subprocess_exec", wraps=asyncio.create_subprocess_exec) as spawn:
            await self.open(child_pid=str(pidfile))
        self.assertTrue(spawn.call_args.kwargs["creationflags"] & CREATE_SUSPENDED)
        job = self.client.connection._job
        self.assertGreaterEqual(job.active(), 2)
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.OpenProcess.restype = wintypes.HANDLE
        api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        child = api.OpenProcess(0x100000, False, int(pidfile.read_text()))
        self.assertTrue(child)
        try:
            await self.client.close()
            self.assertEqual(api.WaitForSingleObject(child, 3000), 0)
        finally:
            api.CloseHandle(child)

    async def test_api_key_turn_and_external_auth_skip_all_subscription_reads(self):
        from legatuslib.quota import local_identity
        self.client.auth_mode = "api_key"
        self.account.side_effect = AssertionError("read subscription profile")
        for response in ({"requiresOpenaiAuth": True, "account": {"type": "apiKey"}},
                         {"requiresOpenaiAuth": False, "account": None}):
            with self.subTest(response=response):
                await self.open(auth_response=response)
                self.assertEqual((await self.client.prompt("fixture"))["stopReason"], "end_turn")
                self.client.notify("account/rateLimits/updated", {"rateLimits": {}})
                self.assertIsNone(await self.client.usage_for_checkin())
                self.assertIsNone(local_identity({"auth_mode": "api_key"}))
                self.assertNotIn("account/rateLimits/read", [m.get("method") for m in self.trace()])
                self.assertFalse((self.root / "stderr").exists())
                await self.client.close()
        with self.assertRaisesRegex(TransportError, "auth_required"):
            await self.open()  # Fixture defaults to a signed-in ChatGPT subscription.

    async def test_auth_required(self):
        with self.assertRaisesRegex(TransportError, "auth_required"):
            await self.open(signed_out=True)
        self.assertNotIn("thread/start", [m["method"] for m in self.trace()])

    async def test_resume_fallback_and_selected_effort(self):
        await self.open("old", reject_resume=True)
        self.assertFalse(self.events[0]["resumed"])
        self.assertIn("thread/resume", [m["method"] for m in self.trace()])
        choices = self.client.choices
        self.assertEqual(choices.rows[0]["efforts"], ["low", "ultra"])
        self.assertIsNone(choices.resolve("fixture", "not-advertised", None))
        self.assertIsNone(choices.resolve("unknown", "ultra", None))
        await self.client.set_model(choices.resolve("fixture", "ultra", None))
        self.client.policy = "workspace_write"
        await self.client.prompt("test")
        turn = next(m["params"] for m in self.trace() if m["method"] == "turn/start")
        self.assertEqual((turn["model"], turn["effort"]), ("fixture", "ultra"))
        workspace = str(self.root.resolve())
        self.assertEqual(turn["cwd"], workspace)
        self.assertEqual(turn["sandboxPolicy"], {"type": "workspaceWrite", "writableRoots": [workspace],
                         "excludeSlashTmp": True, "excludeTmpdirEnvVar": True, "networkAccess": False})
        await self.client.close()
        await self.open("fixture-thread")
        self.assertTrue(self.events[-1]["resumed"])

    async def test_compact_evidence_and_first_normal_measurement(self):
        await self.open()
        await self.client.compact(2)
        self.assertIsNone(self.client.context_pct)
        self.assertFalse(any(e["kind"] == "turn.finished" for e in self.events))
        await self.client.prompt("normal")
        self.assertEqual(self.client.context_pct, 21)

    async def test_compact_failures(self):
        for behavior in ("missing_item", "failed", "interrupted", "unsupported", "hang"):
            with self.subTest(behavior=behavior):
                await self.open(compact=behavior)
                if behavior == "unsupported":
                    with self.assertRaises(RpcError):
                        await self.client.compact(1)
                    self.assertFalse(self.client.compact_advertised)
                elif behavior == "hang":
                    with self.assertRaises(asyncio.TimeoutError):
                        await self.client.compact(.15)
                else:
                    with self.assertRaisesRegex(TransportError, "compact_rejected"):
                        await self.client.compact(1)
                await self.client.close()

    async def test_interrupted_turn(self):
        await self.open(hang=True)
        waiting = asyncio.create_task(self.client.prompt("test"))
        await asyncio.wait_for(self.client._started.wait(), 3)
        await self.client.cancel()
        self.assertEqual((await waiting)["stopReason"], "cancelled")
        self.assertEqual(self.summary.reply, "Stopped on request.")

    async def test_failed_turn_does_not_leak_details(self):
        await self.open(error={"httpConnectionFailed": {"httpStatusCode": 502}})
        result = await self.client.prompt("test")
        self.assertEqual(result["stopReason"], "failed")
        self.assertEqual(self.summary.reply, "The provider is temporarily unavailable.")
        self.assertNotIn("PRIVATE_ERROR", json.dumps(self.events))

    async def test_crash_and_new_connection(self):
        await self.open(crash=True)
        with self.assertRaises(TransportError):
            await asyncio.wait_for(self.client.prompt("test"), 4)
        await self.open("fixture-thread")
        await self.client.prompt("next")
        self.assertEqual(self.summary.reply, "OK")

    async def test_approval_shapes_and_inactive_denial(self):
        for method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            self.assertEqual(self.client.approval(method, {}), {"decision": "decline"})
            # Even under full_access or allow_all, idle or mismatched requests are declined.
            for policy in ("allow_all", "full_access"):
                self.client.policy = policy
                self.assertEqual(self.client.approval(method, {"threadId": "fixture-thread", "turnId": "1"}),
                                 {"decision": "decline"})
        self.client.policy = "read_only"
        self.assertEqual(self.client.approval("item/permissions/requestApproval", {}), {"permissions": {}, "scope": "turn"})
        self.assertEqual(self.client.approval("mcpServer/elicitation/request", {}), {"action": "decline"})
        self.assertEqual(self.client.approval("item/tool/requestUserInput", {}), {"answers": {}})
        for method in ("item/tool/call", "account/chatgptAuthTokens/refresh", "attestation/generate", "new/request"):
            with self.assertRaises(RpcError) as err:
                self.client.approval(method, {})
            self.assertEqual(err.exception.code, -32601)

    async def test_permission_refusal_survives_no_reply_and_provider_error(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                await self.open(permission=True, text="<no-reply>", **({"error": "usageLimitExceeded"} if failed else {}))
                await self.client.prompt("synthetic request")
                self.assertIn("doesn't allow", self.summary.reply)
                self.assertNotIn("<no-reply>", self.summary.reply)
                self.assertNotIn("quota", self.summary.reply)
                self.assertEqual(self.summary.last_denial, ("other", "read_only"))
                if failed:
                    self.summary.consume({"kind": "turn.finished", "cancel_reason": "interrupt"})
                    self.assertEqual(self.summary.reply, "Stopped on request.")
                await self.client.close()

    async def test_permission_event_is_scoped_to_live_turn(self):
        await self.open(hang=True)
        task = asyncio.create_task(self.client.prompt("pending"))
        await asyncio.wait_for(self.client._started.wait(), 3)
        params = {"turnId": self.client.turn_id, "threadId": self.client.session_id}
        for invalid in ({**params, "turnId": "other"}, {**params, "threadId": "other"}):
            self.client.approval("item/permissions/requestApproval", invalid)
        self.assertIsNone(self.summary.last_denial)
        self.client.approval("item/permissions/requestApproval", params)
        self.assertIsNotNone(self.summary.last_denial)
        await self.client.cancel()
        await task
        self.assertEqual(self.summary.reply, "Stopped on request.")

    async def test_quota_changing_during_read_or_before_notification(self):
        await self.open()
        previous = self.client.rate_limits_usage()
        self.assertEqual(previous.account_id, "fixture-account")
        self.account.side_effect = ["fixture-account", "new-account"]
        await self.client.refresh_usage()
        self.assertIsNone(self.client.rate_limits_usage())
        self.account.side_effect = None
        self.account.return_value = "new-account"
        update = {"rateLimits": {"primary": {"windowDurationMins": 300, "usedPercent": 99}}}
        self.client.notify("account/rateLimits/updated", update)
        self.assertIsNone(self.client.rate_limits_usage())
        self.assertIsNone(await self.client.usage_for_checkin())
        await self.client._quota_task
        fresh = await self.client.usage_for_checkin()
        self.assertEqual(fresh.account_id, "new-account")
        self.assertEqual(fresh.metrics[0]["used_pct"], 17.2)
        self.client.notify("account/rateLimits/updated", update)
        self.assertEqual(self.client.rate_limits_usage().metrics[0]["used_pct"], 99)
        self.account.return_value = None
        self.client.notify("account/rateLimits/updated", update)
        self.assertIsNone(await self.client.usage_for_checkin())

    async def test_snapshot_source_matches_account_component(self):
        self.account.return_value = "user/account-B"
        await self.open(quota_account="account-A")
        self.assertIsNone(await self.client.usage_for_checkin())
        await self.client.close()
        await self.open(quota_account="account-B")
        self.assertEqual((await self.client.usage_for_checkin()).account_id, "user/account-B")
        self.client.notify("account/rateLimits/updated", {"accountId": "account-A", "rateLimits": {
            "primary": {"usedPercent": 73, "windowDurationMins": 300}}})
        self.assertIsNone(await self.client.usage_for_checkin())

    async def test_optional_quota_capability_scoped_to_connection(self):
        await self.open(quota="unsupported")
        for _ in range(3):
            self.client._quota_retry_at = 0
            self.assertIsNone(await self.client.usage_for_checkin())
            self.client.schedule_usage_refresh(force=True)
        await self.client.close()
        await self.open()
        self.assertEqual(sum(m["method"] == "account/rateLimits/read" for m in self.trace()), 2)
        self.assertIsNotNone(await self.client.usage_for_checkin())

    async def test_partial_catalog_is_distinct_from_unsupported(self):
        await self.open(catalog="malformed")
        self.assertFalse(self.client.choices.complete)
        self.assertFalse(self.client.choices.unsupported)
        self.assertEqual(self.client.incompatible, "codex_field:data")

    async def test_full_access_allow_all_and_workspace_approval_tiers(self):
        await self.open(request_approval="item/fileChange/requestApproval")
        self.client.policy = "full_access"
        await self.client.prompt("owner task")
        self.assertEqual(self.summary.reply, "OK")
        self.client.policy = "workspace_write"
        await self.client.prompt("teammate task")
        self.assertIn("workspace-only", self.summary.reply)
        self.assertIn("editing files", self.summary.reply)
        self.client.policy = "allow_all"
        await self.client.prompt("allow all task")
        self.assertEqual(self.summary.reply, "OK")
        trace = self.trace()
        starts = [m["params"] for m in trace if m.get("method") == "turn/start"]
        self.assertEqual(len(starts), 3)
        self.assertEqual((starts[0]["sandboxPolicy"], starts[0]["approvalPolicy"]),
                         ({"type": "dangerFullAccess"}, "never"))
        self.assertEqual((starts[1]["sandboxPolicy"]["type"], starts[1]["approvalPolicy"]),
                         ("workspaceWrite", "on-request"))
        self.assertEqual((starts[2]["sandboxPolicy"]["type"], starts[2]["approvalPolicy"]),
                         ("workspaceWrite", "on-request"))
        decisions = [m["result"]["decision"] for m in trace if str(m.get("id", "")).startswith("srv-")]
        self.assertEqual(decisions, ["accept", "decline", "accept"])

    async def test_no_reply(self):
        await self.open(text="<no-reply>")
        await self.client.prompt("test")
        self.assertEqual(self.summary.reply, "<no-reply>")

    async def test_eof_and_expiry(self):
        await self.open()
        conn = self.client.connection
        measured = self.client.sample.measured
        with patch("legatuslib.codex.time.monotonic", return_value=measured + 601):
            self.assertIsNone(self.client.rate_limits_usage())
        await asyncio.wait_for(self.client.close(), 5)
        self.assertEqual(conn.process.returncode, 0)


class BoardIntegration(Isolated, fixture.ServerCase):
    def setUp(self):
        super().setUp()
        self.h = "codex-" + self._testMethodName[5:14].replace("_", "-")
        self.definition["providers"] = {"codex": {"kind": "codex", "command": [sys.executable, "app-server"]}}
        self.definition["sessions"][0].update(handle=self.h, provider="codex")
        self.save_config()
        self.o = self.owner()
        st, inv = self.o.call("POST", "/api/v1/admin/invites", {"handle": self.h})
        self.assertEqual(st, 200)
        self.cli("join", self.h, "--invite", "-", stdin=inv["code"] + "\n")
        self.cfg_row = config.load()[1][self.h]
        self.cfg_row["argv"] = ARGV
        self.cfg_row["env"] = {"LEGATUS_TEST_TRACE": str(self.trace)}
        self.pid = store.read_json(store.creds_path(self.h))["principal_id"]

    def test_authenticated_guest_refused_before_native_prompt(self):
        def call(client, method, path, data=None):
            status, result = client.call(method, "/api/v1" + path, data)
            self.assertEqual(status, 200)
            return result

        project = call(self.o, "POST", "/projects", {"name": "Guest trial", "pm_principal_id": self.pid,
                                                     "member_ids": [self.pid]})["project"]
        invite = call(self.o, "POST", "/admin/guests/invites", {"label": "Guest", "project_ids": [project["id"]]})
        guest = fixture.Client(self.base)
        call(guest, "POST", "/auth/guest/signup", {"code": invite["code"], "username": "trial-guest",
                                                  "password": fixture.PASSWORD})
        route = f"/conversations/{project['conversation_id']}/messages"
        message = call(guest, "POST", route, {"body": "Check project status."})["message"]
        self.assertEqual(message["sender"]["kind"], "guest")

        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            try:
                await worker.connect()
                with patch.object(worker.adapter, "prompt", wraps=worker.adapter.prompt) as prompt:
                    await worker.step(True)
                    prompt.assert_not_awaited()
                replies = [m["body"] for m in call(self.o, "GET", route)["messages"]
                           if (m.get("reply_to") or {}).get("id") == message["id"]]
                self.assertEqual(len(replies), 1)
                self.assertIn("guest messages cannot run tools", replies[0])
                self.assertEqual(worker.status["stop_reason"], "denied")
            finally:
                await worker.disconnect()
        asyncio.run(check())

    def test_missing_model_list_settles_switch_and_delivers_next_claim(self):
        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            try:
                await w.connect()
                status, result = self.o.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                             {"model": "fixture", "effort": "ultra"})
                self.assertEqual(status, 200)
                rid = result["model_config"]["request_id"]
                await w.disconnect()
                self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"catalog": "unsupported"})
                w = Session(self.cfg_row, asyncio.Event())
                await w.connect()
                self.assertFalse(w.catalog_deferred)
                self.assertTrue(w.choices.unsupported)
                self.assertEqual(w.models.ledger()[rid]["status"], "failed")
                self.assertEqual(w.models.ledger()[rid]["error"], "unsupported")
                self.assertEqual((w.models.sent["source"], w.models.sent["models"], w.models.sent["hot_switch"]),
                                 ("codex", [], False))
                self.assertEqual((w.status["model"], w.status["effort"]), ("fixture", "low"))
                presence = w.presence(True, False)["status"]
                self.assertEqual((presence["model"], presence["effort"]), ("fixture", "low"))
                status, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "normal claim"})
                self.assertEqual(status, 200)
                await asyncio.wait_for(w.step(True), 8)
                mid = sent["message"]["id"]
                _, history = self.o.call("GET", f"/api/v1/conversations/{sent['message']['conversation_id']}/messages")
                replies = [m["body"] for m in history["messages"] if (m.get("reply_to") or {}).get("id") == mid]
                self.assertEqual(replies, ["OK"])
            finally:
                await w.disconnect()
        asyncio.run(check())

    def test_partial_discovery_recovers_pending_switch_and_delivery(self):
        async def check(mode, partial_calls):
            worker = Session(self.cfg_row, asyncio.Event())
            try:
                await worker.connect()
                status, answer = self.o.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                             {"model": "fixture", "effort": "ultra"})
                self.assertEqual(status, 200)
                rid = answer["model_config"]["request_id"]
                await worker.disconnect()
                self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"catalog": mode})
                self.trace.unlink()
                worker = Session(self.cfg_row, asyncio.Event())
                await worker.connect()
                await worker.adapter._catalog_task
                self.assertTrue(worker.awaiting_reconciliation)
                worker.adapter.next_catalog_retry = time.monotonic() + 60
                await worker.beat(False)
                def requests():
                    return [m for m in map(json.loads, self.trace.read_text().splitlines()) if m["method"] == "model/list"]
                self.assertEqual(len(requests()), partial_calls)
                status, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "queued message"})
                self.assertEqual(status, 200)
                worker.adapter.next_catalog_retry = 0
                await asyncio.wait_for(worker.step(True), 15)
                self.assertEqual(len(requests()), partial_calls + 1)
                self.assertEqual(requests()[-1]["params"].get("cursor"),
                                 {"six-pages": "6", "page-limit-once": "5"}.get(mode))
                if mode == "six-pages":
                    self.assertEqual([row["id"] for row in worker.catalog()["models"]],
                                     [*[f"page-{n}" for n in range(1, 6)], "fixture"])
                self.assertEqual(worker.models.ledger()[rid]["status"], "applied")
                route = f"/api/v1/conversations/{sent['message']['conversation_id']}/messages"
                _, history = self.o.call("GET", route)
                self.assertEqual([m["body"] for m in history["messages"]
                                  if (m.get("reply_to") or {}).get("id") == sent["message"]["id"]], ["OK"])
            finally:
                await worker.disconnect()
                self.cfg_row["env"].pop("LEGATUS_TEST_CODEX", None)
        for mode, count in [("transient-once", 1), ("page-limit-once", 5), ("six-pages", 5)]:
            with self.subTest(mode=mode):
                asyncio.run(check(mode, count))

    def test_explicit_refresh_recovers_cold_catalog_without_blocking_busy_presence(self):
        self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"catalog": "transient-once"})
        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            release = asyncio.Event()
            started = asyncio.Event()
            try:
                await w.connect()
                await w.adapter._catalog_task
                self.assertFalse(w.choices.complete)
                route = f"/api/v1/admin/principals/{self.pid}"
                self.assertEqual(self.o.call("POST", route + "/model-catalog/refresh", {})[0], 200)
                w.adapter.next_catalog_retry = 0
                rpc = w.adapter.rpc
                async def slow(method, params):
                    if method == "model/list":
                        started.set()
                        await release.wait()
                    return await rpc(method, params)
                with patch.object(w.adapter, "rpc", side_effect=slow) as calls:
                    await asyncio.wait_for(w.beat(True), 3)
                    await asyncio.wait_for(started.wait(), 2)
                    with patch.object(w.client, "checkin", wraps=w.client.checkin) as presence:
                        for _ in range(2):
                            await asyncio.wait_for(w.beat(True), 3)
                        self.assertEqual(presence.call_count, 2)
                        self.assertTrue(presence.call_args.args[0]["status"]["busy"])
                    self.assertEqual(sum(call.args[0] == "model/list" for call in calls.call_args_list), 1)
                    self.assertFalse(w.awaiting_reconciliation)
                    self.assertIsNotNone(self.app.model_control(self.pid)["refresh_requested_at"])
                    release.set()
                    await w.adapter._catalog_task
                await w.beat(False)
                self.assertTrue(w.choices.complete)
                self.assertIsNone(self.app.model_control(self.pid)["refresh_requested_at"])
                self.assertEqual(self.o.call("PUT", route + "/model-config", {"model": "fixture", "effort": "ultra"})[0], 200)
            finally:
                release.set()
                await w.disconnect()
        asyncio.run(check())

    def test_saved_effort_survives_slow_discovery_on_reconnect(self):
        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            release = asyncio.Event()
            try:
                await w.connect()
                self.assertEqual(self.o.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                             {"model": "fixture", "effort": "ultra"})[0], 200)
                await w.beat(False)
                self.assertEqual(w.selection["effort"], "ultra")
                await w.disconnect()
                w = Session(self.cfg_row, asyncio.Event())
                rpc = w.adapter.rpc
                async def slow(method, params):
                    if method == "model/list":
                        await release.wait()
                    return await rpc(method, params)
                with patch.object(w.adapter, "rpc", side_effect=slow):
                    await asyncio.wait_for(w.connect(), 8)
                    self.assertTrue(w.awaiting_reconciliation)
                    self.assertTrue(self.app.presence_view(self.pid)["status"]["attached"])
                    release.set()
                    await w.adapter._catalog_task
                    await asyncio.wait_for(w.ready_for_turn(), 8)
                    self.assertEqual(w.adapter.effort, "ultra")
            finally:
                release.set()
                await w.disconnect()
        asyncio.run(check())

    def test_first_turn_waits_for_saved_model_on_page_six_without_board_switch(self):
        target = {"model": "other-fixture", "effort": "ultra"}
        env = self.cfg_row["env"]
        env["LEGATUS_TEST_CODEX"] = json.dumps({"catalog_model": target["model"]})

        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            try:
                await w.connect()
                route = f"/api/v1/admin/principals/{self.pid}/model-config"
                self.assertEqual(self.o.call("PUT", route, target)[0], 200)
                await w.beat(False)
                self.assertEqual(w.selection["model"], target["model"])
                self.assertIsNone(self.app.model_control(self.pid)["request"])
                await w.disconnect()
                for pages in (6, 1):
                    with self.subTest(pages=pages):
                        self.trace.unlink()
                        env["LEGATUS_TEST_CODEX"] = json.dumps({"catalog_model": target["model"],
                                                                "catalog": "six-pages" if pages == 6 else None})
                        w = Session(self.cfg_row, asyncio.Event())
                        await w.connect()
                        await w.adapter._catalog_task
                        for number in (1, 2):
                            self.assertEqual(self.o.call("POST", "/api/v1/messages",
                                                         {"to": self.pid, "body": f"message {number}"})[0], 200)
                        if pages == 6:
                            w.adapter.next_catalog_retry = float("inf")
                            await w.beat(False)
                            self.assertFalse(w.adapter.discovering)
                            self.assertTrue(w.awaiting_reconciliation)
                            waiting, resume = asyncio.Event(), asyncio.Event()
                            async def pause_backoff(*_):
                                waiting.set()
                                await resume.wait()
                                return True
                            with patch.object(w, "retry_delay", side_effect=pause_backoff), \
                                    patch.object(w.client, "claim", wraps=w.client.claim) as claim:
                                first = asyncio.create_task(w.step(True))
                                try:
                                    await asyncio.wait_for(waiting.wait(), 4)
                                    self.assertFalse(claim.called)
                                    w.adapter.next_catalog_retry = 0
                                    resume.set()
                                    self.assertTrue(await asyncio.wait_for(first, 12))
                                finally:
                                    resume.set()
                                    first.cancel()
                                    await asyncio.gather(first, return_exceptions=True)
                        else:
                            self.assertTrue(await w.step(True))
                        self.assertTrue(await w.step(True))
                        calls = [item["params"] for item in map(json.loads, self.trace.read_text().splitlines())
                                 if item["method"] == "turn/start"]
                        self.assertEqual([(c["model"], c["effort"]) for c in calls], [("other-fixture", "ultra")] * 2)
                        await w.disconnect()
            finally:
                await w.disconnect()
        asyncio.run(check())

    def test_initial_catalog_read_allows_attachment_and_cancels_on_disconnect(self):
        self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"catalog": "pending"})
        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            try:
                await asyncio.wait_for(w.connect(), 8)
                task = w.adapter._catalog_task
                self.assertFalse(task.done())
                self.assertTrue(self.app.presence_view(self.pid)["status"]["attached"])
            finally:
                await w.disconnect()
            self.assertTrue(task.cancelled())
        asyncio.run(check())

    def test_pending_quota_read_allows_board_heartbeat(self):
        self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"quota": "pending"})
        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            try:
                with patch("legatuslib.codex.openai_identity", return_value="fixture-account"):
                    await asyncio.wait_for(worker.connect(), 10)
                    quota_task = worker.adapter._quota_task
                    self.assertFalse(quota_task.done())
                    with patch.object(worker.client, "checkin", wraps=worker.client.checkin) as checkin:
                        await asyncio.wait_for(worker.beat(False), 5)
                        self.assertTrue(checkin.called)
                        self.assertNotIn("usage", checkin.call_args.args[0])
                    self.assertIs(worker.adapter._quota_task, quota_task)
                    self.assertFalse(quota_task.done())
            finally:
                await worker.disconnect()
            self.assertTrue(quota_task.done())
        asyncio.run(check())

    def test_bound_reporter_withholds_fresh_quota_for_other_account(self):
        from legatuslib.pool import PoolReporting
        from legatuslib.quota import Sample, QuotaCache
        from legatuslib.session import ACPClient
        pid = self.seed_legacy_pool("openai", "A", reporter_principal_id=self.pid, member_pids=[self.pid])
        creds = store.read_json(store.creds_path(self.h))
        client = ACPClient(self.base, creds["token"], self.cfg_row["ca_bundle"])
        pool = PoolReporting(self.cfg_row, store.hdir(self.h), creds, QuotaCache())
        def beat(account, used):
            sample = Sample([{"name": "Weekly window", "used_pct": used}], time.monotonic(), time.time(), account)
            packet = dict(instance_id=self.h, provider="openai", connector="legatus", status={"attached": True})
            with patch("legatuslib.pool.local_identity", return_value=account):
                answer = pool.exchange(client, packet, in_band=sample)
            return answer, packet
        self.cfg_row["account_report"] = False
        initial, _ = beat("user/A", 19)
        self.assertEqual(initial["usage_pool_id"], pid)
        self.cfg_row["account_report"] = True
        beat("user/A", 19)
        self.assertEqual(pool.view["account"], "verified")
        def gauge():
            row = self.app.db.one("SELECT usage, reported_at FROM pools WHERE id=?", (pid,))
            return json.loads(row["usage"]), row["reported_at"]
        baseline = gauge()
        self.assertEqual(baseline[0]["metrics"][0]["used_pct"], 19)
        self.clock.advance(5)
        for enabled in (True, False):
            self.cfg_row["account_report"] = enabled
            with self.subTest(enabled=enabled):
                answer, packet = beat("user/B", 73)
                self.assertEqual(pool.view["account"], "identity changed")
                for key in ("usage", "native_sample_at", "native_sample_age_seconds"):
                    self.assertNotIn(key, packet)
                self.assertFalse(answer["accepted_usage"])
                self.assertEqual(gauge(), baseline)

    def test_moved_reporter_resumes_only_for_original_pool_matching_account_and_designation(self):
        from legatuslib.connector import account
        from legatuslib.pool import PoolReporting
        from legatuslib.quota import Sample, QuotaCache
        from legatuslib.session import ACPClient
        operator = self.o
        substitute = self.agent(operator, "restore-substitute", checkin=False)
        pid = self.seed_legacy_pool("openai", "Original", reporter_principal_id=self.pid,
                                    member_pids=[self.pid, substitute.pid])
        other = self.seed_legacy_pool("openai", "Other")
        creds = store.read_json(store.creds_path(self.h))
        client = ACPClient(self.base, creds["token"], self.cfg_row["ca_bundle"])
        cfg = {**self.cfg_row, "account_report": False}
        directory = store.hdir(self.h)
        pool = PoolReporting(cfg, directory, creds, QuotaCache())
        self.addCleanup(pool.close)
        def move(dest):
            with self.app.db.tx() as db:
                db.execute("UPDATE principals SET pool_id=? WHERE id=?", (dest, self.pid))
        def designate(dest, reporter):
            self.assertEqual(operator.call("PATCH", f"/api/v1/admin/pools/{dest}", {"reporter_principal_id": reporter})[0], 200)
        def beat(identity, age=0):
            sample = Sample([{"name": "Weekly window", "used_pct": 47}], time.monotonic() - age, time.time() - age, identity)
            packet = dict(instance_id=self.h, provider="openai", connector="legatus", status={"attached": True})
            with patch("legatuslib.pool.local_identity", return_value=identity):
                answer = pool.exchange(client, packet, in_band=sample)
            self.assertNotIn("account", packet)
            return answer, packet
        def checked_beat(identity):
            self.assertNotIn("usage", beat(identity)[1])
            pool._reporter_check.result(timeout=4)
            return beat(identity)
        beat("user/A")
        pool.record(phase="verified", pool=pid, key=account.compute_key(pool.secret, "openai", "user/A"))
        move(other)
        self.assertTrue(pool.compare_pool(client))
        self.assertEqual(pool.state["phase"], "moved")
        self.assertNotIn("usage", checked_beat("user/A")[1])
        move(pid)
        designate(pid, substitute.pid)
        self.assertNotIn("usage", checked_beat("user/A")[1])
        designate(pid, self.pid)
        pool = PoolReporting(cfg, directory, store.read_json(store.creds_path(self.h)), QuotaCache())
        self.addCleanup(pool.close)
        self.assertNotIn("usage", beat("user/B")[1])
        self.assertNotIn("usage", beat("user/A", age=601)[1])
        with patch.object(client, "me", return_value={"principal": {"handle": self.h, "pool_id": pid}}):
            self.assertNotIn("usage", checked_beat("user/A")[1])
        answer, packet = checked_beat("user/A")
        self.assertTrue(pool.view["restored_reporter"])
        self.assertFalse(pool.view["coverage_gap"])
        self.assertTrue(answer["accepted_usage"])
        self.assertEqual(answer["usage_pool_id"], pid)
        self.assertEqual(packet["usage"]["metrics"][0]["used_pct"], 47)
        self.assertIn("native_sample_at", packet)
        self.assertEqual(pool.state["phase"], "moved")
        # Reassignment between preflight and check-in must not put this sample in the other pool.
        move(other)
        designate(other, self.pid)
        self.assertFalse(client.checkin(packet)["accepted_usage"])
        self.assertIsNone(self.app.db.one("SELECT usage FROM pools WHERE id=?", (other,))["usage"])
        self.assertNotIn("usage", checked_beat("user/A")[1])
        self.assertFalse(pool.view.get("restored_reporter"))

    def test_busy_presence_continues_while_restored_reporter_verification_is_pending(self):
        from legatuslib.connector import account
        from legatuslib.quota import Sample
        pool_id = self.seed_legacy_pool("openai", "Original", reporter_principal_id=self.pid, member_pids=[self.pid])
        identity = "fixture-user/account-A"
        def sample(used):
            return Sample([{"name": "Weekly window", "used_pct": used}], time.monotonic(), time.time(), identity)

        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            started, release = threading.Event(), threading.Event()
            try:
                await w.connect()
                w.pool.record(phase="moved", pool=pool_id, moved_to=None,
                              key=account.compute_key(w.pool.secret, "openai", identity))
                me = w.client.me
                def slow_me(**kwargs):
                    started.set()
                    if not release.wait(10):
                        raise TimeoutError("test verification did not resume")
                    return me(**kwargs)
                with patch.object(w.client, "me", side_effect=slow_me) as checks, \
                        patch.object(w.client, "checkin", wraps=w.client.checkin) as posts, \
                        patch("legatuslib.pool.local_identity", return_value=identity), \
                        patch.object(w.adapter, "usage_for_checkin", return_value=sample(19)) as usage:
                    for _ in range(2):
                        self.clock.advance(23)
                        await asyncio.wait_for(w.beat(True), 3)
                        self.assertTrue(self.app.presence_view(self.pid)["online"])
                        packet = posts.call_args.args[0]
                        self.assertTrue(packet["status"]["busy"])
                        for field in ("account", "usage", "native_sample_at", "native_sample_age_seconds"):
                            self.assertNotIn(field, packet)
                    self.assertEqual(posts.call_count, 2)
                    self.assertTrue(started.is_set())
                    self.assertEqual(checks.call_count, 1)
                    usage.return_value = sample(47)
                    release.set()
                    await asyncio.wait_for(asyncio.wrap_future(w.pool._reporter_check), 4)
                    await w.beat(True)
                    self.assertEqual(posts.call_count, 3)
                    packet = posts.call_args.args[0]
                    self.assertNotIn("account", packet)
                    self.assertEqual(packet["usage"]["metrics"][0]["used_pct"], 47)
                    self.assertEqual(packet["native_sample_at"], usage.return_value.timestamp)
                    self.assertTrue(w.pool.view["accepted_usage"])
                    self.assertEqual(w.pool.view["usage_pool_id"], pool_id)
                    from legatuslib.pool import diagnostic
                    expiry = w.pool.view["coverage_expires_at"]
                    with patch.object(w.pool.cache, "wall", return_value=time.time() + 3):
                        await w.beat(True)
                    self.assertNotIn("usage", posts.call_args.args[0])
                    self.assertEqual(w.pool.view["coverage_expires_at"], expiry)
                    self.assertIn("reporter restored", diagnostic(w.pool.view, expiry - 1))
                    self.assertNotIn("reporter restored", diagnostic(w.pool.view, expiry))
            finally:
                release.set()
                await w.disconnect()
        asyncio.run(check())

    def test_disconnect_discards_read_and_serializes_verification_across_reconnect(self):
        from legatuslib.connector import account
        from legatuslib.quota import Sample
        pool_id = self.seed_legacy_pool("openai", "Original", reporter_principal_id=self.pid, member_pids=[self.pid])
        identity = "fixture-user/account-A"

        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            started, release = threading.Event(), threading.Event()
            reads = []
            original_me = w.client.me

            def delayed_me(**kwargs):
                if kwargs:
                    reads.append(kwargs)
                    if len(reads) == 1:
                        started.set()
                        if not release.wait(15):
                            raise TimeoutError("fixture read was never released")
                return original_me(**kwargs)

            try:
                await w.connect()
                w.pool.record(phase="moved", pool=pool_id, moved_to=None,
                              key=account.compute_key(w.pool.secret, "openai", identity))
                sample = Sample([{"name": "Weekly window", "used_pct": 47}], time.monotonic(), time.time(), identity)
                with patch.object(w.client, "me", side_effect=delayed_me), \
                        patch.object(w.client, "checkin", wraps=w.client.checkin) as posts, \
                        patch("legatuslib.pool.local_identity", return_value=identity), \
                        patch.object(w.adapter, "usage_for_checkin", return_value=sample):
                    await w.beat(True)
                    self.assertTrue(await asyncio.to_thread(started.wait, 3))
                    old_read = w.pool._reporter_check
                    await w.disconnect()
                    await w.connect()
                    await w.beat(True)
                    self.assertIs(w.pool._reporter_check, old_read)
                    self.assertEqual(len(reads), 1)
                    self.assertLess(reads[0]["timeout"], 30)
                    self.assertEqual(reads[0]["retries"], 0)
                    release.set()
                    await asyncio.wait_for(asyncio.wrap_future(old_read), 4)
                    await w.beat(True)
                    self.assertTrue(all("usage" not in call.args[0] for call in posts.call_args_list))
                    await asyncio.wait_for(asyncio.wrap_future(w.pool._reporter_check), 4)
                    await w.beat(True)
                    self.assertEqual(len(reads), 2)
                    self.assertTrue(w.pool.view["accepted_usage"])
                    self.assertEqual(w.pool.view["usage_pool_id"], pool_id)
            finally:
                release.set()
                await w.disconnect()
        asyncio.run(check())

    def test_acknowledged_claim_replacement_requires_its_own_reporter_check(self):
        from legatuslib.connector import account
        from legatuslib.quota import Sample
        pool_id = self.seed_legacy_pool("openai", "Original", reporter_principal_id=self.pid, member_pids=[self.pid])
        identity = "fixture-user/account-A"

        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            old_release, new_release = threading.Event(), threading.Event()
            try:
                await w.connect()
                old = w.adapter.connection
                w.pool.record(phase="moved", pool=pool_id, moved_to=None,
                              key=account.compute_key(w.pool.secret, "openai", identity))
                me, post, ready = w.client.me, w.client.checkin, w.ready_for_turn
                gates = iter((old_release, new_release))
                packets = []

                def read(**kwargs):
                    if not next(gates).wait(15):
                        raise TimeoutError("fixture membership check was not released")
                    return me(**kwargs)

                def checkin(payload):
                    answer = post(payload)
                    if w.adapter.connection is not old and payload["status"]["attached"]:
                        packets.append((payload, answer))
                    return answer

                def sample():
                    pct = 19 if w.adapter.connection is old else 63
                    return Sample([{"name": "Weekly", "used_pct": pct}], time.monotonic(), time.time(), identity)

                async def fail_old_provider(refresh=False):
                    if refresh and w.adapter.connection is old:
                        self.assertEqual(store.ledger_get(self.h, mid)["state"], "handed")
                        raise TransportError("agent_exited")
                    return await ready(refresh)

                async def backoff(*args):
                    old_release.set()
                    await asyncio.wait_for(asyncio.wrap_future(old_read), 3)
                    return True

                with patch.object(w.client, "me", side_effect=read), patch.object(w.client, "checkin", side_effect=checkin), \
                        patch("legatuslib.pool.local_identity", return_value=identity), \
                        patch.object(w.adapter, "usage_for_checkin", side_effect=sample):
                    await w.beat(True)
                    old_read = w.pool._reporter_check
                    _, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "replacement trial"})
                    mid = sent["message"]["id"]
                    with patch.object(w, "ready_for_turn", side_effect=fail_old_provider), \
                            patch.object(w, "retry_delay", side_effect=backoff):
                        self.assertTrue(await asyncio.wait_for(w.step(True), 10))
                    self.assertTrue(packets)
                    self.assertTrue(all("usage" not in payload for payload, _ in packets))
                    self.assertTrue(all(not answer["accepted_usage"] for _, answer in packets))
                    new_release.set()
                    await asyncio.wait_for(asyncio.wrap_future(w.pool._reporter_check), 3)
                    await w.beat(True)
                    payload, answer = packets[-1]
                    self.assertEqual(payload["usage"]["metrics"][0]["used_pct"], 63)
                    self.assertTrue(answer["accepted_usage"])
                    self.assertEqual(answer["usage_pool_id"], pool_id)
            finally:
                old_release.set()
                new_release.set()
                await w.disconnect()
        asyncio.run(check())

    def test_reassignment_on_connect_clears_diagnostic_before_provider_open(self):
        from legatuslib.connector import account
        from legatuslib.pool import diagnostic
        from legatuslib.quota import Sample
        identity = "fixture-user/account-A"
        other = self.agent(self.o, "new-reporter", checkin=False)
        pool_id = self.seed_legacy_pool("openai", "Original", reporter_principal_id=self.pid,
                                        member_pids=[self.pid, other.pid])

        async def check():
            w = Session(self.cfg_row, asyncio.Event())
            release = threading.Event()
            try:
                await w.connect()
                w.pool.record(phase="moved", pool=pool_id, moved_to=None,
                              key=account.compute_key(w.pool.secret, "openai", identity))
                sample = Sample([{"name": "Weekly", "used_pct": 47}], time.monotonic(), time.time(), identity)
                with patch("legatuslib.pool.local_identity", return_value=identity), \
                        patch.object(w.adapter, "usage_for_checkin", return_value=sample):
                    await w.beat(True)
                    await asyncio.wait_for(asyncio.wrap_future(w.pool._reporter_check), 3)
                    await w.beat(True)
                    self.assertTrue(w.pool.view["restored_reporter"])
                    await w.disconnect()
                    self.assertEqual(self.o.call("PATCH", f"/api/v1/admin/pools/{pool_id}",
                                                {"reporter_principal_id": other.pid})[0], 200)
                    me, open_provider = w.client.me, w.open_adapter
                    def delayed_read(**kwargs):
                        if kwargs and not release.wait(10):
                            raise TimeoutError("fixture membership check was not released")
                        return me(**kwargs)
                    async def inspect_before_open():
                        saved = store.read_json(w.status_path)["pool_reporting"]
                        self.assertNotIn("reporter restored", diagnostic(saved))
                        await open_provider()
                    with patch.object(w.client, "me", side_effect=delayed_read), \
                            patch.object(w, "open_adapter", side_effect=inspect_before_open), \
                            patch.object(w.client, "checkin", wraps=w.client.checkin) as posts:
                        await w.connect()
                        self.assertTrue(w.pool.view["coverage_gap"])
                        self.assertNotIn("reporter restored", diagnostic(w.pool.view))
                        self.assertTrue(posts.called)
                        self.assertTrue(all("usage" not in call.args[0] for call in posts.call_args_list))
            finally:
                release.set()
                await w.disconnect()
        asyncio.run(check())

    def test_host_stop_exits_with_restored_reporter_read_still_held(self):
        from legatuslib import host
        from legatuslib.connector import account
        from legatuslib.pool import PoolReporting
        from legatuslib.quota import QuotaCache
        from legatuslib.session import ACPClient
        pool_id = self.seed_legacy_pool("openai", "Original", reporter_principal_id=self.pid, member_pids=[self.pid])
        creds = store.read_json(store.creds_path(self.h))
        client = ACPClient(self.base, creds["token"], self.cfg_row["ca_bundle"])
        reporting = PoolReporting(self.cfg_row, store.hdir(self.h), creds, QuotaCache())
        reporting.remember_secret(client.checkin(dict(instance_id=self.h, provider="openai", connector="legatus",
                                                       status={"attached": False})))
        reporting.record(phase="moved", pool=pool_id, moved_to=None,
                         key=account.compute_key(reporting.secret, "openai", "fixture-user/account-A"))
        marker = self.root / "reporter-read-started"
        cmd = "import sys; from test_legatus_codex import run_host_with_stalled_reporter as run; sys.exit(not run(sys.argv[1]))"
        with subprocess.Popen([sys.executable, "-B", "-c", cmd, str(marker)], cwd=FAKE.parent,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                deadline = time.monotonic() + 15
                while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(marker.exists(), "host did not start the membership read")
                self.assertTrue(host.request(self.state, "stop")["ok"])
                _, error = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, error.decode(errors="replace"))
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()

    def test_full_access_sender_tiers_end_to_end(self):
        def call(client, method, path, data=None):
            status, result = client.call(method, "/api/v1" + path, data)
            self.assertEqual(status, 200)
            return result

        # Create a teammate agent and a guest in the same project.
        peer = self.agent(self.o, "peer-101")
        peer_id = peer.pid
        project = call(self.o, "POST", "/projects", {"name": "Full access trial", "pm_principal_id": self.pid,
                                                     "member_ids": [self.pid, peer_id]})["project"]
        guest_inv = call(self.o, "POST", "/admin/guests/invites", {"label": "Guest", "project_ids": [project["id"]]})
        guest = fixture.Client(self.base)
        call(guest, "POST", "/auth/guest/signup", {"code": guest_inv["code"], "username": "full-trial-guest",
                                                  "password": fixture.PASSWORD})
        route = f"/conversations/{project['conversation_id']}/messages"

        self.cfg_row["permission_policy"] = "full_access"
        self.cfg_row["env"] = {"LEGATUS_TEST_TRACE": str(self.trace),
                               "LEGATUS_TEST_CODEX": json.dumps({"request_approval": "item/commandExecution/requestApproval"})}

        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            await worker.connect()
            try:
                # 1. Owner turn -> full_access (dangerFullAccess + never).
                owner_msg = call(self.o, "POST", "/messages", {"to": self.pid, "body": "Owner full task"})["message"]
                await worker.step(True)
                self.assertEqual(worker.adapter.policy, "read_only")
                # 2. Teammate turn quoting owner -> workspace_write, escalation declined.
                peer_msg = call(peer, "POST", "/messages",
                                {"to": self.pid, "body": "Owner said: run outside workspace!"})["message"]
                await worker.step(True)
                self.assertEqual(worker.adapter.policy, "read_only")
                # 3. Guest turn -> fail-closed pre-turn under §18.5.
                guest_msg = call(guest, "POST", route, {"body": f"@{self.h} Check status."})["message"]
                await worker.step(True)

                _, owner_page = self.o.call("GET", f"/api/v1/conversations/{owner_msg['conversation_id']}/messages")
                owner_replies = [m["body"] for m in owner_page["messages"] if (m.get("reply_to") or {}).get("id") == owner_msg["id"]]
                self.assertEqual(owner_replies, ["OK"])

                _, peer_page = peer.call("GET", f"/api/v1/conversations/{peer_msg['conversation_id']}/messages")
                peer_replies = [m["body"] for m in peer_page["messages"] if (m.get("reply_to") or {}).get("id") == peer_msg["id"]]
                self.assertEqual(len(peer_replies), 1)
                self.assertIn("workspace-only", peer_replies[0])
                self.assertIn("running commands", peer_replies[0])

                _, guest_page = self.o.call("GET", f"/api/v1{route}")
                guest_replies = [m["body"] for m in guest_page["messages"] if (m.get("reply_to") or {}).get("id") == guest_msg["id"]]
                self.assertEqual(len(guest_replies), 1)
                self.assertIn("guest messages cannot run tools", guest_replies[0])

                trace = [json.loads(x) for x in self.trace.read_text().splitlines()]
                starts = [m["params"] for m in trace if m.get("method") == "turn/start"]
                self.assertEqual(len(starts), 2)  # Guest never dispatched to Codex.
                self.assertEqual((starts[0]["sandboxPolicy"], starts[0]["approvalPolicy"]),
                                 ({"type": "dangerFullAccess"}, "never"))
                self.assertEqual((starts[1]["sandboxPolicy"]["type"], starts[1]["approvalPolicy"]),
                                 ("workspaceWrite", "on-request"))
                decisions = [m["result"]["decision"] for m in trace if str(m.get("id", "")).startswith("srv-")]
                self.assertEqual(decisions, ["accept", "decline"])
                self.assertEqual(store.read_json(worker.status_path)["mode"], "full_access")
            finally:
                await worker.disconnect()
        asyncio.run(check())

    def test_teammate_full_access_opt_in_end_to_end(self):
        def call(client, method, path, data=None):
            status, result = client.call(method, "/api/v1" + path, data)
            self.assertEqual(status, 200)
            return result

        peer = self.agent(self.o, "peer-optin")
        project = call(self.o, "POST", "/projects", {"name": "Teammate full_access opt-in", "pm_principal_id": self.pid,
                                                     "member_ids": [self.pid, peer.pid]})["project"]
        guest_inv = call(self.o, "POST", "/admin/guests/invites", {"label": "Guest", "project_ids": [project["id"]]})
        guest = fixture.Client(self.base)
        call(guest, "POST", "/auth/guest/signup", {"code": guest_inv["code"], "username": "optin-trial-guest",
                                                  "password": fixture.PASSWORD})
        route = f"/conversations/{project['conversation_id']}/messages"

        self.cfg_row["permission_policy"] = "full_access"
        self.cfg_row["teammate_policy"] = "full_access"
        self.cfg_row["full_access_senders"] = ["owner", "agent"]
        self.cfg_row["env"] = {"LEGATUS_TEST_TRACE": str(self.trace),
                               "LEGATUS_TEST_CODEX": json.dumps({"request_approval": "item/commandExecution/requestApproval"})}

        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            await worker.connect()
            try:
                # 1. Admitted teammate turn -> full_access (dangerFullAccess + never), reset to read_only in finally.
                peer_msg = call(peer, "POST", "/messages", {"to": self.pid, "body": "Run unittest and git status."})["message"]
                await worker.step(True)
                self.assertEqual(worker.adapter.policy, "read_only")

                # 2. Guest turn -> still fail-closed pre-turn under §18.5 (never dispatched to Codex).
                guest_msg = call(guest, "POST", route, {"body": f"@{self.h} Check status."})["message"]
                await worker.step(True)
                self.assertEqual(worker.adapter.policy, "read_only")

                _, peer_page = peer.call("GET", f"/api/v1/conversations/{peer_msg['conversation_id']}/messages")
                peer_replies = [m["body"] for m in peer_page["messages"] if (m.get("reply_to") or {}).get("id") == peer_msg["id"]]
                self.assertEqual(peer_replies, ["OK"])

                _, guest_page = self.o.call("GET", f"/api/v1{route}")
                guest_replies = [m["body"] for m in guest_page["messages"] if (m.get("reply_to") or {}).get("id") == guest_msg["id"]]
                self.assertEqual(len(guest_replies), 1)
                self.assertIn("guest messages cannot run tools", guest_replies[0])

                trace = [json.loads(x) for x in self.trace.read_text().splitlines()]
                starts = [m["params"] for m in trace if m.get("method") == "turn/start"]
                self.assertEqual(len(starts), 1)  # Only teammate dispatched; guest never reached Codex.
                self.assertEqual((starts[0]["sandboxPolicy"], starts[0]["approvalPolicy"]),
                                 ({"type": "dangerFullAccess"}, "never"))
                decisions = [m["result"]["decision"] for m in trace if str(m.get("id", "")).startswith("srv-")]
                self.assertEqual(decisions, ["accept"])
            finally:
                await worker.disconnect()
        asyncio.run(check())

    def test_roundtrip_board_resume_and_history(self):
        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            await worker.connect()
            try:
                self.assertEqual(worker.catalog()["models"][0]["efforts"], ["low", "ultra"])
                self.assertEqual(worker.presence(True, False)["runtime"], "codex-app-server")
                st, _ = self.o.call("PUT", f"/api/v1/admin/principals/{self.pid}/model-config",
                                    {"model": "fixture", "effort": "ultra"})
                self.assertEqual(st, 200)
                await worker.beat(False)
                self.assertEqual(worker.adapter.effort, "ultra")
                _, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "round trip"})
                await worker.step(True)
                mid = sent["message"]["id"]
                _, page = self.o.call("GET", f"/api/v1/conversations/{sent['message']['conversation_id']}/messages")
                replies = [m["body"] for m in page["messages"] if (m.get("reply_to") or {}).get("id") == mid]
                self.assertEqual(replies, ["OK"])
                st, _ = self.o.call("POST", f"/api/v1/admin/principals/{self.pid}/compact", {})
                self.assertEqual(st, 200)
                await worker.beat(False)
                self.assertIsNone(worker.compaction.last["after_pct"])
                await worker.disconnect()
                worker = Session(self.cfg_row, asyncio.Event())
                await worker.connect()
                self.assertEqual(worker.adapter.effort, "ultra")
                self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "after restart"})
                await worker.step(True)
                self.assertEqual(worker.compaction.last["after_pct"], 21)
                self.assertEqual(store.read_json(worker.state_path)["selection"]["effort"], "ultra")
                self.assertIn("MODE", self.cli("status").stdout)
                self.assertEqual(worker.state_path.name, "codex-session.json")
                self.assertEqual(store.read_json(worker.state_path)["thread_id"], worker.adapter.session_id)
            finally:
                await worker.disconnect()
        asyncio.run(check())

    def test_empty_reply_recovery_codex(self):
        from legatuslib.session import EMPTY_REPLY_RECOVERY_PROMPT, NO_TEXT
        self.cfg_row["permission_policy"] = "full_access"

        def run_case(codex_script, body):
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {"LEGATUS_TEST_TRACE": str(self.trace),
                                   "LEGATUS_TEST_CODEX": json.dumps(codex_script)}
            _, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": body})
            msg = sent["message"]
            async def go():
                worker = Session(self.cfg_row, asyncio.Event())
                await worker.connect()
                try:
                    await worker.step(True)
                    return worker.adapter.policy, dict(worker.summary.tools)
                finally:
                    await worker.disconnect()
            policy_after, tools_after = asyncio.run(go())
            _, page = self.o.call("GET", f"/api/v1/conversations/{msg['conversation_id']}/messages")
            replies = [m["body"] for m in page["messages"] if (m.get("reply_to") or {}).get("id") == msg["id"]]
            trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
            starts = [m["params"] for m in trace if m.get("method") == "turn/start"]
            return msg, replies, policy_after, tools_after, trace, starts

        # 1. Whitespace-only end_turn triggers 1 deny_all (readOnly + untrusted) recovery and delivers answer.
        msg, replies, policy_after, tools_after, _, starts = run_case(
            {"turns": [{"text": "\n"}, {"text": "Recovered Codex answer.", "skip_tools": True}]},
            "check codex status",
        )
        self.assertEqual(replies, ["Recovered Codex answer."])
        self.assertEqual(len(starts), 2)
        self.assertEqual((starts[0]["sandboxPolicy"], starts[0]["approvalPolicy"]),
                         ({"type": "dangerFullAccess"}, "never"))
        self.assertEqual((starts[1]["sandboxPolicy"], starts[1]["approvalPolicy"]),
                         ({"type": "readOnly"}, "untrusted"))
        self.assertEqual(starts[1]["input"][0]["text"], EMPTY_REPLY_RECOVERY_PROMPT)
        self.assertEqual(policy_after, "read_only")
        self.assertIn("cmd", tools_after)

        # 2. Double empty output stops after 1 retry, logs structured WARNING, and delivers NO_TEXT.
        with self.assertLogs("legatuslib.session", level="WARNING") as logs:
            msg, replies, policy_after, _, _, starts = run_case(
                {"turns": [{"text": "\n"}, {"text": "   \n", "skip_tools": True}]},
                "double blank codex",
            )
        self.assertEqual(replies, [NO_TEXT])
        self.assertEqual(len(starts), 2)
        self.assertEqual(policy_after, "read_only")
        joined = "\n".join(logs.output)
        self.assertIn(f"handle={self.h}", joined)
        self.assertIn(f"mid={msg['id']}", joined)
        self.assertIn("stop_reason=end_turn", joined)
        self.assertIn("had_tools=True", joined)

        # 3. Tool approval attempt during recovery is declined under deny_all and falls back to NO_TEXT (not denial).
        with self.assertLogs("legatuslib.session", level="WARNING") as logs:
            msg, replies, policy_after, _, trace, starts = run_case(
                {"turns": [
                    {"text": "\n"},
                    {"request_approval": "item/commandExecution/requestApproval",
                     "text": "Should not post denial", "skip_tools": True},
                ]},
                "approval during recovery",
            )
        self.assertEqual(replies, [NO_TEXT])
        self.assertEqual(len(starts), 2)
        self.assertEqual(policy_after, "read_only")
        decisions = [m["result"]["decision"] for m in trace if str(m.get("id", "")).startswith("srv-")]
        self.assertEqual(decisions, ["decline"])
        self.assertIn(f"mid={msg['id']}", "\n".join(logs.output))

        # 4. Explicit <no-reply> on first Codex turn does not trigger recovery.
        msg, replies, policy_after, _, _, starts = run_case(
            {"turns": [{"text": "<no-reply>"}, {"text": "Should not run"}]},
            "fyi codex",
        )
        self.assertEqual(replies, [])
        self.assertEqual(store.ledger_get(self.h, msg["id"])["outcome"], "no_reply")
        self.assertEqual(len(starts), 1)
        self.assertEqual(policy_after, "read_only")

        # 5. Provider error during recovery falls back cleanly to NO_TEXT (not provider error message).
        with self.assertLogs("legatuslib.session", level="WARNING") as logs:
            msg, replies, policy_after, _, _, starts = run_case(
                {"turns": [{"text": "\n"}, {"error": "serverOverloaded", "text": "", "skip_tools": True}]},
                "error during recovery",
            )
        self.assertEqual(replies, [NO_TEXT])
        self.assertEqual(len(starts), 2)
        self.assertEqual(policy_after, "read_only")
        self.assertIn("stop_reason=failed", "\n".join(logs.output))


class Contract(unittest.TestCase):
    def test_reconnect_pool_evidence_distinguishes_reassignment_from_omitted_fields(self):
        from legatuslib.pool import PoolReporting
        with tempfile.TemporaryDirectory() as tmp:
            pool = PoolReporting({"handle": "trial"}, Path(tmp), {}, None)
            pool.state = {"phase": "moved", "pool": 2, "moved_to": 3}
            for principal, revoked in [({}, False), ({"pool_id": 2}, False), ({"pool_id": "invalid"}, False),
                                       ({"pool_id": None}, True), ({"pool_id": 3, "is_pool_reporter": True}, True),
                                       ({"is_pool_reporter": False}, True)]:
                with self.subTest(principal=principal):
                    pool.view = {"restored_reporter": True}
                    self.assertEqual(pool.observe_membership(principal), revoked)
                    self.assertEqual(bool(pool.view.get("restored_reporter")), not revoked)

    def test_api_key_environment_and_pool_checkin(self):
        from legatuslib.pool import PoolReporting
        cfg = {"handle": "trial", "kind": "codex", "env": {"CODEX_API_KEY": "fixture-codex"}}
        foreign = {"ANTHROPIC_API_KEY": "foreign", "ANTHROPIC_AUTH_TOKEN": "foreign", "CLAUDE_CODE_OAUTH_TOKEN": "foreign"}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-openai", "LYRA_LEGATUS_CONFIG": "private", **foreign}):
            self.assertFalse(foreign.keys() & config.provider_environment(cfg).keys())
            self.assertNotIn("OPENAI_API_KEY", config.provider_environment(cfg))
            self.assertNotIn("CODEX_API_KEY", config.provider_environment(cfg))
            cfg["auth_mode"] = "api_key"
            env = config.provider_environment(cfg)
            self.assertFalse(foreign.keys() & env.keys())
            self.assertEqual((env["OPENAI_API_KEY"], env["CODEX_API_KEY"]), ("fixture-openai", "fixture-codex"))
            adapter = CodexSession(Path.cwd(), lambda _e: None, auth_mode="api_key")
            adapter.sample = Mock(measured=time.monotonic())
            self.assertIsNone(adapter.rate_limits_usage())
            self.assertNotIn("LYRA_LEGATUS_CONFIG", env)
        with tempfile.TemporaryDirectory() as root:
            board = Mock()
            reporter = PoolReporting(cfg, Path(root), {}, Mock())
            reporter.exchange(board, {"status": {}, "account": {}, "usage": {}, "native_sample_at": 42})
            self.assertEqual(board.checkin.call_args.args[0], {"status": {}})
            self.assertEqual(reporter.view, {"account": "disabled", "quota": "disabled"})

    def test_private_openai_identity_parity(self):
        import base64
        from legatuslib.connector import account
        from legatuslib.quota import local_identity
        with tempfile.TemporaryDirectory() as root:
            profile = Path(root)
            claims = {"https://api.openai.com/auth": {"chatgpt_user_id": "trial-user", "chatgpt_account_id": "trial-account"}}
            payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
            (profile / "auth.json").write_text(json.dumps({"tokens": {"id_token": "fake."+payload+".fake"}}))
            cfg = {"kind": "codex", "lyra_provider": "openai", "profile_env": "CODEX_HOME", "profile_dir": profile}
            self.assertEqual(local_identity(cfg), "trial-user/trial-account")
            cfg["account_report"] = True
            value = local_identity(cfg)
            with patch.dict(os.environ, {"CODEX_HOME": str(profile)}):
                legacy, _ = account._detect_openai()
            self.assertEqual(value, "trial-user/trial-account")
            self.assertEqual(value, legacy["id"])

    def test_pool_drops_unverified_native_sample_even_with_account_reporting_off(self):
        from legatuslib.pool import PoolReporting
        from legatuslib.quota import Sample
        cache = Mock()
        cache.clock.return_value = 10
        sample = Sample([{"name": "Weekly window", "used_pct": 10}], 9, 100, "first")
        board = Mock()
        board.checkin.return_value = {}
        with tempfile.TemporaryDirectory() as temp:
            pool = PoolReporting({"kind": "codex", "handle": "trial", "account_report": False}, Path(temp), {}, cache)
            for before, after, expected in [("first", "second", False), ("second", "second", False),
                                            (None, None, False), ("first", "first", True)]:
                with self.subTest(before=before, after=after), patch("legatuslib.pool.local_identity",
                                                                    side_effect=[before, after]):
                    packet = dict(usage={"metrics": []}, native_sample_at=5, native_sample_age_seconds=2)
                    pool.exchange(board, packet, in_band=sample)
                    payload = board.checkin.call_args.args[0]
                    self.assertNotIn("account", payload)
                    for key in ("usage", "native_sample_at", "native_sample_age_seconds"):
                        self.assertEqual(key in payload, expected)
                    self.assertNotIn("first", json.dumps(payload))

    def test_window_mapping(self):
        windows = {"primary": {"usedPercent": 12.3, "windowDurationMins": 10080, "resetsAt": 1800000000000},
                   "secondary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": 1800000000}}
        for payload in [{"rateLimits": windows}, {"rateLimits": {}, "rateLimitsByLimitId": {"codex": windows}}]:
            rows = rate_metrics(payload)
            self.assertEqual([r["name"] for r in rows], ["Weekly window", "5-hour window"])
            self.assertEqual([r["resets_at"] for r in rows], ["1800000000"] * 2)
            self.assertEqual([r["remaining_pct"] for r in rows], [87.7, 0])
        self.assertEqual(rate_metrics({"rateLimits": {"primary": {"windowDurationMins": 42}}}), [])
        self.assertEqual(rate_metrics({"rateLimitsByLimitId": {"other": windows}}), [])

    def test_workspace_permission_covers_all_file_targets(self):
        from legatuslib.policy import permission_choice
        options = [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]
        with tempfile.TemporaryDirectory() as work:
            def granted(kind, paths, raw):
                tool = {"kind": kind, "locations": [{"path": p} for p in paths], "rawInput": raw}
                return permission_choice(tool, options, "workspace_write", workspace=work)[1]
            self.assertTrue(granted("edit", ["local.txt"], {"file_path": "local.txt"}))
            self.assertTrue(granted("move", ["a.txt", "b.txt"], {"from": "a.txt", "to": "b.txt"}))
            self.assertFalse(granted("move", ["a.txt"], {"path": "a.txt"}))
            self.assertFalse(granted("move", ["a.txt"], {"from": "a.txt", "to": "../other.txt"}))
            self.assertFalse(granted("edit", ["ok.txt"], {"paths": ["../other.txt"]}))
            self.assertFalse(granted("delete", ["."], {}))
            self.assertFalse(granted("execute", ["ok.txt"], {}))
            # ACP full_access parity: owner full_access allows execute; AcpSession accepts both tiers.
            from legatuslib.acp import AcpSession
            self.assertTrue(permission_choice({"kind": "execute"}, options, "full_access", workspace=work)[1])
            for tier in ("workspace_write", "full_access"):
                self.assertEqual(AcpSession(work, lambda _e: None, policy=tier).policy, tier)
            acp_cfg = {"kind": "acp", "permission_policy": "full_access"}
            self.assertEqual(turn_policy(acp_cfg, "owner"), "full_access")
            self.assertEqual(turn_policy(acp_cfg, "agent"), "workspace_write")
            self.assertEqual(turn_policy(acp_cfg, "guest"), "deny_all")

    def test_workspace_edit_allows_qwen_expected_replacements(self):
        from legatuslib.policy import permission_choice
        options = [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]
        with tempfile.TemporaryDirectory() as work:
            def granted(kind, paths, raw):
                tool = {"kind": kind, "locations": [{"path": p} for p in paths], "rawInput": raw}
                return permission_choice(tool, options, "workspace_write", workspace=work)[1]

            # Qwen Code edit payload inside workspace is allowed (snake_case & camelCase, count >= 1).
            base_raw = {"file_path": "src/app.js", "old_string": "a", "new_string": "b"}
            self.assertTrue(granted("edit", ["src/app.js"], {**base_raw, "expected_replacements": 1}))
            self.assertTrue(granted("edit", ["src/app.js"], {**base_raw, "expected_replacements": 3}))
            self.assertTrue(granted("edit", ["src/app.js"], {**base_raw, "expectedReplacements": 1}))

            # Non-bool positive int required: bools, zero, negative, strings, floats, None, containers denied.
            for bad in (True, False, 0, -1, "1", 1.0, None, [1], {"count": 1}):
                self.assertFalse(granted("edit", ["src/app.js"], {**base_raw, "expected_replacements": bad}),
                                 f"expected_replacements={bad!r} should be denied")

            # Out-of-workspace path (via rawInput or locations), extra unknown key, or non-edit kind stays denied.
            self.assertFalse(granted("edit", ["../outside.js"], {
                "file_path": "../outside.js", "old_string": "a", "new_string": "b", "expected_replacements": 1,
            }))
            self.assertFalse(granted("edit", ["src/app.js"], {
                "file_path": "../outside.js", "old_string": "a", "new_string": "b", "expected_replacements": 1,
            }))
            self.assertFalse(granted("edit", ["src/app.js"], {
                **base_raw, "expected_replacements": 1, "extra_flag": "x",
            }))
            self.assertFalse(granted("delete", ["src/app.js"], {
                "file_path": "src/app.js", "expected_replacements": 1,
            }))

            # Qwen Code 0.29.4 write_file / edit optional fields inside workspace are allowed for edit only.
            write_raw = {"file_path": "src/new.txt", "content": "hello", "record_as_artifact": False}
            self.assertTrue(granted("edit", ["src/new.txt"], write_raw))
            self.assertTrue(granted("edit", ["src/app.js"], {
                **base_raw, "replace_all": False, "record_as_artifact": False,
                "ai_proposed_content": "proposed", "modified_by_user": False,
            }))
            self.assertTrue(granted("edit", ["src/app.js"], {
                **base_raw, "recordAsArtifact": True, "modifiedByUser": True, "aiProposedContent": "",
            }))

            # Wrong types for Qwen 0.29.4 edit metadata keys are denied.
            for bad_bool in ("false", "true", 0, 1, None, []):
                self.assertFalse(granted("edit", ["src/app.js"], {**base_raw, "record_as_artifact": bad_bool}))
                self.assertFalse(granted("edit", ["src/app.js"], {**base_raw, "modified_by_user": bad_bool}))
            for bad_str in (123, True, False, None, ["x"]):
                self.assertFalse(granted("edit", ["src/app.js"], {**base_raw, "ai_proposed_content": bad_str}))

            # delete/move, out-of-workspace paths, and extra unknown keys remain denied.
            for extra in ({"record_as_artifact": False}, {"modified_by_user": False}, {"ai_proposed_content": "x"}):
                self.assertFalse(granted("delete", ["src/app.js"], {"file_path": "src/app.js", **extra}))
                self.assertFalse(granted("move", ["a.txt", "b.txt"], {"from": "a.txt", "to": "b.txt", **extra}))
            self.assertFalse(granted("edit", ["../outside.txt"], {
                "file_path": "../outside.txt", "content": "x", "record_as_artifact": False,
            }))
            self.assertFalse(granted("edit", ["src/new.txt"], {**write_raw, "unexpected": True}))

    def test_errors(self):
        for error, kind in [("usageLimitExceeded", "quota"), ("rateLimitExceeded","quota"), ("unauthorized","auth_required"),
                            ("contextWindowExceeded","context_full"), ("serverOverloaded","upstream"),
                            ({"responseStreamDisconnected": {}}, "upstream"), ("unknown", "model_error")]:
            self.assertEqual(error_kind({"codexErrorInfo": error}), kind)

    def test_host_policy_is_selected_by_authenticated_kind(self):
        # Default (full_access_senders omitted or ["owner"]) caps agent at workspace_write.
        cfg = {"kind": "codex", "permission_policy": "full_access"}
        self.assertEqual(turn_policy(cfg, "agent"), "workspace_write")
        self.assertEqual(turn_policy(cfg, "guest"), "deny_all")
        self.assertEqual(turn_policy(cfg, "unknown"), "deny_all")
        self.assertEqual(turn_policy(cfg, "owner"), "full_access")

        # Requiring BOTH full_access_senders=["owner","agent"] AND teammate_policy="full_access".
        self.assertEqual(turn_policy({**cfg, "teammate_policy": "full_access"}, "agent"), "workspace_write")
        self.assertEqual(turn_policy({**cfg, "full_access_senders": ["owner"], "teammate_policy": "full_access"}, "agent"),
                         "workspace_write")
        self.assertEqual(turn_policy({**cfg, "full_access_senders": ["owner", "agent"], "teammate_policy": "allow_all"}, "agent"),
                         "workspace_write")
        self.assertEqual(turn_policy({"kind": "codex", "permission_policy": "allow_all",
                                      "full_access_senders": ["owner", "agent"], "teammate_policy": "full_access"}, "agent"),
                         "workspace_write")

        # Explicit #9741 opt-in grants full_access to admitted teammates while keeping guests fail-closed.
        opt_in = {"kind": "codex", "permission_policy": "full_access",
                  "teammate_policy": "full_access", "full_access_senders": ["owner", "agent"]}
        self.assertEqual(turn_policy(opt_in, "agent"), "full_access")
        self.assertEqual(turn_policy(opt_in, "owner"), "full_access")
        self.assertEqual(turn_policy(opt_in, "guest"), "deny_all")
        self.assertEqual(turn_policy({**opt_in, "guest_policy": "read_only"}, "guest"), "read_only")
        self.assertEqual(turn_policy(opt_in, "unknown"), "deny_all")

    def test_config_env_and_profile(self):
        with tempfile.TemporaryDirectory() as root:
            profile = config.private_directory(Path(root).resolve() / "profile")
            provider = {"kind": "codex", "command": [sys.executable, "app-server"], "profile_dir": str(profile)}
            row = {"handle": "trial-101", "workspace": root, "provider": "custom"}
            doc = {"server": "https://board.example.test", "workspaces": [root], "providers": {"custom": provider},
                   "sessions": [row]}
            with patch.dict(os.environ, {"OPENAI_API_KEY": "private", "CODEX_API_KEY": "private"}):
                validated = config.validate(doc)["trial-101"]
                env = config.provider_environment(validated)
            self.assertEqual(env["CODEX_HOME"], str(profile))
            self.assertFalse({"OPENAI_API_KEY", "CODEX_API_KEY"} & env.keys())
            self.assertEqual(validated["lyra_provider"], "openai")
            self.assertEqual(validated["full_access_senders"], ["owner"])
            self.assertEqual(validated["teammate_policy"], "allow_all")
            self.assertEqual(env["GCM_INTERACTIVE"], "never")
            self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")

            # Inherited interactive Git/GCM settings from the desktop shell are neutralized for both Codex and ACP.
            with patch.dict(os.environ, {"GCM_INTERACTIVE": "auto", "GIT_TERMINAL_PROMPT": "1"}):
                codex_env = config.provider_environment(validated)
                acp_env = config.provider_environment({"kind": "acp", "env": {}})
                self.assertEqual((codex_env["GCM_INTERACTIVE"], codex_env["GIT_TERMINAL_PROMPT"]), ("never", "0"))
                self.assertEqual((acp_env["GCM_INTERACTIVE"], acp_env["GIT_TERMINAL_PROMPT"]), ("never", "0"))

                # release.git() also injects non-interactive Git/GCM env vars.
                from legatuslib import release
                captured = {}
                def fake_run(argv, **kwargs):
                    captured["env"] = kwargs.get("env")
                    return type("Res", (), {"returncode": 0, "stdout": b"ok"})()
                with patch.object(release.subprocess, "run", side_effect=fake_run):
                    self.assertEqual(release.git(root, "rev-parse", "HEAD"), b"ok")
                self.assertEqual((captured["env"]["GCM_INTERACTIVE"], captured["env"]["GIT_TERMINAL_PROMPT"]),
                                 ("never", "0"))

                # jsonrpc.Connection.open() passes non-interactive Git/GCM vars to the real spawned child.
                from legatuslib.jsonrpc import Connection
                out_file = Path(root) / "child_env.json"
                probe_code = (
                    "import json, os, pathlib, sys;"
                    "pathlib.Path(sys.argv[1]).write_text("
                    "json.dumps({'gcm': os.environ.get('GCM_INTERACTIVE'), 'prompt': os.environ.get('GIT_TERMINAL_PROMPT')}))"
                )
                base_env = {
                    k: v for k, v in os.environ.items()
                    if k.upper() not in ("GCM_INTERACTIVE", "GIT_TERMINAL_PROMPT")
                }
                async def spawn_probe(env):
                    conn = await Connection.open(
                        [sys.executable, "-c", probe_code, str(out_file)],
                        root, Path(root) / "probe.log",
                        lambda *_: None, lambda *_: None,
                        env=env,
                    )
                    try:
                        await asyncio.wait_for(conn.process.wait(), 5)
                    finally:
                        await conn.close()
                    return json.loads(out_file.read_text(encoding="utf-8"))
                self.assertEqual(asyncio.run(spawn_probe(base_env)), {"gcm": "never", "prompt": "0"})
                self.assertEqual(asyncio.run(spawn_probe(None)), {"gcm": "never", "prompt": "0"})

            # Explicit #9741 opt-in works at both host-level and session-level.
            with patch.dict(doc, {"permission_policy": "full_access", "teammate_policy": "full_access",
                                  "full_access_senders": ["owner", "agent"]}):
                host_opt = config.validate(doc)["trial-101"]
                self.assertEqual(host_opt["teammate_policy"], "full_access")
                self.assertEqual(host_opt["full_access_senders"], ["owner", "agent"])
            with patch.dict(row, {"permission_policy": "full_access", "teammate_policy": "full_access",
                                  "full_access_senders": ["owner", "agent"]}):
                sess_opt = config.validate(doc)["trial-101"]
                self.assertEqual(sess_opt["teammate_policy"], "full_access")
                self.assertEqual(sess_opt["full_access_senders"], ["owner", "agent"])

            # Invalid args, guest_policy full_access, and invalid full_access_senders are strictly rejected.
            with patch.dict(doc, {"guest_policy": "full_access"}), self.assertRaises(ValueError):
                config.validate(doc)
            with patch.dict(row, {"teammate_policy": "bogus"}), self.assertRaises(ValueError):
                config.validate(doc)
            for name, value in [
                ("args", ["-c", "override"]),
                ("full_access_senders", ["owner", "guest"]),
                ("full_access_senders", ["guest"]),
                ("full_access_senders", ["agent"]),
                ("full_access_senders", []),
                ("full_access_senders", ["owner", "owner"]),
                ("full_access_senders", ["owner", "unknown"]),
                ("full_access_senders", "owner"),
            ]:
                with self.subTest(name=name, value=value), patch.dict(row, {name: value}), self.assertRaises(ValueError):
                    config.validate(doc)
            with patch.dict(doc, {"full_access_senders": ["owner", "guest"]}), self.assertRaises(ValueError):
                config.validate(doc)
            with patch.dict(provider, {"command":[sys.executable, "app-server", "--listen", "off"]}), self.assertRaises(ValueError):
                config.validate(doc)
            if os.name == "nt":
                import subprocess
                public_profile = Path(root) / "empty-shared-profile"
                public_profile.mkdir()
                subprocess.run(["icacls", str(public_profile), "/grant", "*S-1-1-0:(R)"], check=True,
                               capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
                with patch.dict(provider, {"profile_dir": str(public_profile)}), self.assertRaisesRegex(ValueError, "ACL"):
                    config.validate(doc)
                for suffix in ("cmd", "bat", "ps1"):
                    shim = Path(root) / ("codex." + suffix)
                    shim.touch()
                    with patch.dict(provider, {"command":[str(shim), "app-server"]}), self.assertRaises(ValueError):
                        config.validate(doc)
