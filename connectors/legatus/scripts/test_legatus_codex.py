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
from legatuslib.codex import CodexSession, _safe_effort_tag, _safe_model_tag, error_diagnostic, error_kind, rate_metrics
from legatuslib.events import Summary
from legatuslib.guardrails import TurnGuardrail, calibrated_context_pct
from legatuslib.connector import LyraError, store
from legatuslib import jsonrpc
from legatuslib.jsonrpc import _THREAD_FAULT_RE, ResumeFrameTooLarge, RpcError, TransportError
from legatuslib.session import Session, turn_policy
from test_legatus_host import Isolated, fixture


FAKE = Path(__file__).with_name("fake_codex_app_server.py")
ARGV = [sys.executable, "-B", "-u", str(FAKE)]


def usage_total(inp, cached, out, reasoning):
    """A cumulative tokenUsage.total: input includes cached input, output includes reasoning."""
    return {"inputTokens": inp, "cachedInputTokens": cached, "outputTokens": out,
            "reasoningOutputTokens": reasoning, "totalTokens": inp + out}


def billing_row(inp, cache_read, out, thinking, model="fixture"):
    return {"model": model, "input_tokens": inp, "cache_read_tokens": cache_read, "cache_write_tokens": None,
            "output_tokens": out, "thinking_tokens": thinking, "long_context": False, "cost_usd": None,
            "cost_verified": False}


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

    def billing(self):
        return [e["rows"] for e in self.events if e["kind"] == "billing"]

    def assert_billed_before(self, ending):
        kinds = [e["kind"] for e in self.events]
        self.assertEqual(kinds.count("billing"), 1)
        self.assertEqual(kinds[kinds.index("billing") + 1], ending)

    async def test_slim_resume_and_explicit_legacy_fallback(self):
        for rejection in (None, "thread/resume.excludeTurns requires experimentalApi capability",
                          "unknown field 'excludeTurns', expected threadId"):
            with self.subTest(rejection=rejection):
                (self.root / "trace").write_text("", encoding="utf-8")
                await self.open("saved", echo_resume_id=True, honor_exclude_turns=True,
                                resume_bytes=4096, reject_exclude_turns=rejection)
                methods = self.trace()
                self.assertFalse(methods[0]["params"]["capabilities"]["experimentalApi"])
                requests = [m["params"] for m in methods if m["method"] == "thread/resume"]
                self.assertEqual([p.get("excludeTurns") for p in requests], [True, None] if rejection else [True])
                self.assertTrue(all(p["threadId"] == "saved" for p in requests))
                self.assertEqual(self.client.session_id, "saved")
                self.assertNotIn("thread/start", [m["method"] for m in methods])
                await self.client.close()

    async def test_oversized_resume_rotates_once_and_delivers_surrounding_notifications(self):
        saved = "00000000-0000-4000-8000-000000000001"
        for mib in (9, 50):
            with self.subTest(mib=mib):
                (self.root / "trace").write_text("", encoding="utf-8")
                self.client = CodexSession(self.root, self.event, env=self.env, control_timeout=4)
                self.addAsyncCleanup(self.client.close)
                seen = []
                self.client.probe_observer = lambda direction, msg: seen.append(msg.get("method")) if direction == "in" else None
                with self.assertLogs("legatuslib.codex", level="WARNING") as logs, \
                        self.assertLogs("legatuslib.jsonrpc", level="WARNING") as framing:
                    await self.open(saved, resume_bytes=mib << 20, large_preview=(mib == 9), id_last=(mib == 9),
                                    surround_resume=True, thread_ids=["fresh"])
                self.assertEqual(self.client.session_id, "fresh")
                self.assertEqual([m for m in seen if m in ("fixture/before", "fixture/after")],
                                 ["fixture/before", "fixture/after"])
                self.assertIn("thread=" + saved + " reason=codex_resume_frame_too_large frame_bytes_at_detection=",
                              "\n".join(logs.output))
                self.assertRegex("\n".join(framing.output), "thread=" + saved + r" bytes=\d+ reason=codex_resume_frame_too_large")
                self.assertEqual((await self.client.prompt("smoke"))["stopReason"], "end_turn")
                await self.client.close()
                with self.assertRaises(ResumeFrameTooLarge) as caught:
                    await self.open("fresh", resume_bytes=mib << 20)
                self.assertGreater(caught.exception.frame_bytes, jsonrpc.MAX_LINE)
                self.assertLessEqual(caught.exception.frame_bytes, jsonrpc.MAX_LINE + 65536)
                with self.assertRaises(ResumeFrameTooLarge):
                    await self.open(saved, resume_bytes=mib << 20)
                self.assertEqual([m["params"]["threadId"] for m in self.trace() if m["method"] == "thread/resume"],
                                 [saved, "fresh", "fresh"])
                self.assertEqual([m["method"] for m in self.trace()].count("thread/start"), 1)

    async def test_oversized_notification_and_error_preserve_saved_thread(self):
        await self.open("saved", noise_bytes=jsonrpc.MAX_LINE, echo_resume_id=True)
        self.assertEqual(self.client.session_id, "saved")
        await self.client.close()
        with self.assertRaises(TransportError) as caught:
            await self.open("saved", resume_bytes=jsonrpc.MAX_LINE, large_error=True, id_last=True)
        self.assertEqual(caught.exception.kind, "rpc_frame_too_large")
        self.assertFalse(self.client.rotation_state())
        self.assertNotIn("thread/start", [m["method"] for m in self.trace()])

    async def test_limit_rejects_before_newline_and_resumes_framing(self):
        stream = asyncio.StreamReader()
        rejected = asyncio.Event()
        def reject(ident, success, size):
            self.assertEqual((ident, success), (8, True))
            self.assertGreater(size, 256)
            rejected.set()
        async def read():
            return [line async for line in jsonrpc._frames(stream, reject)]
        with patch.object(jsonrpc, "MAX_LINE", 256):
            reader = asyncio.create_task(read())
            try:
                stream.feed_data(b'{"id":8,"result":{"thread":{"turns":["' + b'x' * 256)
                await asyncio.wait_for(rejected.wait(), 1)
                stream.feed_data(b'"]}}}\n{"id":9,"result":{}}\n')
            finally:
                stream.feed_eof()
                frames = await reader
        self.assertEqual(frames, [b'{"id":9,"result":{}}'])

    async def test_exact_frame_limit_and_unidentified_header(self):
        stream = asyncio.StreamReader()
        limit = 8192
        normal = b'{"id":8,"result":"ok"}'.ljust(limit)
        late_id = b'{"result":{"id":81,"data":"' + b'x' * limit + b'"},"id":8}'
        note = b'{"params":{"id":8,"result":"' + b'x' * limit + b'"},"method":"note"}'
        stream.feed_data(b'\n'.join((normal, late_id, note, normal)) + b'\n')
        stream.feed_eof()
        reject = Mock(return_value=None)
        with patch.object(jsonrpc, "MAX_LINE", limit), self.assertLogs("legatuslib.jsonrpc") as logs:
            frames = [line async for line in jsonrpc._frames(stream, reject)]
        self.assertEqual(frames, [normal, normal])
        reject.assert_called_once_with(8, True, len(late_id))
        self.assertIn("no identifiable response id", "\n".join(logs.output))

    def test_late_id_envelope_handles_escaped_chunk_boundaries(self):
        data = {"text": '"}]} , "id": 99' + chr(92) * 3, "id": 91, "result": [{"id": 92}]}
        for field in ("result", "error"):
            wire = json.dumps({field: data, "jsonrpc": "2.0", "id": 8}).encode()
            for split in range(len(wire) + 1):
                env = jsonrpc._ResponseEnvelope()
                env.feed(wire[:split])
                env.feed(wire[split:])
                self.assertEqual(env.response(), (8, field == "result"))

    def test_rotation_guard_reopens_at_ten_minutes(self):
        reason = "codex_resume_frame_too_large"
        with patch("legatuslib.codex.time.time", return_value=2000), \
                patch("legatuslib.codex.time.monotonic", return_value=100) as clock:
            self.client.restore_rotation_guard({"last_rotation_at": 1990})
            clock.return_value = 689.999
            self.assertFalse(self.client._reserve_rotation("saved", reason))
            self.assertTrue(self.client._reserve_rotation("missing", "thread_fault"))
            clock.return_value = 690
            self.assertTrue(self.client._reserve_rotation("saved", reason))
            self.assertFalse(self.client._reserve_rotation("next", reason))
            self.assertFalse(self.client._reserve_rotation("also-missing", "thread_fault"))

    async def test_reader_memory_bound_for_oversized_resume(self):
        import tracemalloc
        class Stream:
            def __init__(self, size, id_last):
                self.remaining = size
                self.header = b'{"result":{"preview":"' if id_last else b'{"id":8,"result":{"preview":"'
                self.trailer = b'"},"id":8}\n' if id_last else b'"}}\n'
            async def read(self, n):
                if self.header:
                    header, self.header = self.header, b""
                    return header
                if self.remaining:
                    size = min(n, self.remaining)
                    self.remaining -= size
                    return b"x" * size
                end, self.trailer = self.trailer, b""
                return end
        for mib, id_last in ((9, False), (50, False), (9, True), (50, True)):
            calls = []
            tracemalloc.start()
            try:
                frames = [frame async for frame in jsonrpc._frames(
                    Stream(mib << 20, id_last), lambda *args: calls.append(args))]
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            self.assertEqual(frames, [])
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:2], (8, True))
            self.assertLess(peak, 10 << 20)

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
        self.assertEqual([e["resumed"] for e in self.events if e["kind"] == "session.opened"], [False])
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

    async def test_billing_row_normalizes_one_turn(self):
        await self.open(usage_totals=[usage_total(500, 400, 100, 40), usage_total(1200, 1000, 300, 120)])
        self.assertEqual((await self.client.prompt("bill"))["stopReason"], "end_turn")
        # A new thread counts from zero. Cached input and reasoning leave the input and output buckets.
        self.assertEqual(self.billing(), [[billing_row(200, 1000, 180, 120)]])
        self.assert_billed_before("turn.finished")

    async def test_billing_counts_each_turn_delta_and_restarts_after_a_drop(self):
        await self.open(turns=[
            {"usage_totals": [usage_total(100, 50, 20, 5)]},
            {"usage_totals": [usage_total(250, 150, 50, 15)]},
            {"usage_totals": [usage_total(40, 10, 10, 2), usage_total(60, 20, 15, 3)]},
        ])
        for text in ("one", "two", "three"):
            self.assertEqual((await self.client.prompt(text))["stopReason"], "end_turn")
        # The third turn's first total went down: it becomes the baseline and bills nothing.
        self.assertEqual(self.billing(), [[billing_row(50, 50, 15, 5)], [billing_row(50, 100, 20, 10)],
                                          [billing_row(10, 10, 4, 1)]])

    async def test_billing_baseline_resets_on_resume_restart_and_rotation(self):
        await self.open(usage_totals=[usage_total(100, 40, 30, 10)])
        await self.client.prompt("fresh thread")
        self.assertEqual(self.billing(), [[billing_row(60, 40, 20, 10)]])
        await self.client.close()

        # A restarted provider resumes the thread. Its first total is history and is never billed again.
        self.events.clear()
        await self.open("fixture-thread", turns=[
            {"usage_totals": [usage_total(1000, 800, 200, 50), usage_total(1100, 880, 230, 60)]},
            {"usage_totals": [usage_total(1150, 900, 240, 62)]},
        ])
        self.assertEqual([e["resumed"] for e in self.events if e["kind"] == "session.opened"], [True])
        await self.client.prompt("first after resume")
        await self.client.prompt("second after resume")
        self.assertEqual(self.billing(), [[billing_row(20, 80, 20, 10)], [billing_row(30, 20, 8, 2)]])
        await self.client.close()

        # A poisoned resumed thread rotates. The replacement thread counts from zero.
        self.events.clear()
        await self.open("poisoned", echo_resume_id=True, thread_ids=["fresh"], turns=[
            {"error_payload": {"codexErrorInfo": "badRequest"}, "usage_totals": [usage_total(5000, 4000, 900, 300)]},
            {"usage_totals": [usage_total(10, 4, 3, 1)]},
        ])
        with self.assertLogs("legatuslib.codex", level="WARNING"):
            self.assertEqual((await self.client.prompt("poisoned"))["stopReason"], "failed")
        self.assertEqual(self.client.session_id, "fresh")
        self.assertEqual((await self.client.prompt("replacement"))["stopReason"], "end_turn")
        self.assertEqual(self.billing(), [[billing_row(6, 4, 2, 1)]])

    async def test_billing_compaction_growth_lands_on_next_prompt(self):
        # Elon's #16177 numbers: the compaction's growth is billed with the next prompt, never dropped.
        await self.open(compact_usage_totals=[usage_total(180, 70, 40, 10)],
                        turns=[{"usage_totals": [usage_total(100, 40, 20, 5)]},
                               {"usage_totals": [usage_total(200, 80, 50, 12)]}])
        await self.client.prompt("before compaction")
        await self.client.compact(2)
        self.assertEqual(len(self.billing()), 1)
        await self.client.prompt("after compaction")
        self.assertEqual(self.billing(), [[billing_row(60, 40, 15, 5)], [billing_row(60, 40, 23, 7)]])

    async def test_billing_keeps_growth_measured_between_prompts(self):
        await self.open(turns=[{"usage_totals": [usage_total(100, 40, 20, 5)]},
                               {"usage_totals": [usage_total(200, 80, 50, 12)]}])
        await self.client.prompt("one")
        # A total applied outside a prompt moves the baseline; its growth waits for the next row.
        self.client._count_tokens(usage_total(180, 70, 40, 10))
        await self.client.prompt("two")
        self.assertEqual(self.billing(), [[billing_row(60, 40, 15, 5)], [billing_row(60, 40, 23, 7)]])

    async def test_billing_task_cancellation_bills_counted_tokens(self):
        await self.open(hang_after_usage=True, usage_totals=[usage_total(300, 100, 80, 30)])
        waiting = asyncio.create_task(self.client.prompt("cancel the task"))
        for _ in range(300):
            if any(e["kind"] == "usage" for e in self.events):
                break
            await asyncio.sleep(0.01)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        self.assertEqual(self.billing(), [[billing_row(200, 100, 50, 30)]])

    async def test_billing_cancelled_turn_bills_before_finishing(self):
        await self.open(hang_after_usage=True, usage_totals=[usage_total(300, 100, 80, 30)])
        waiting = asyncio.create_task(self.client.prompt("stop me"))
        await asyncio.wait_for(self.client._started.wait(), 3)
        await self.client.cancel()
        self.assertEqual((await waiting)["stopReason"], "cancelled")
        self.assertEqual(self.summary.reply, "Stopped on request.")
        self.assertEqual(self.billing(), [[billing_row(200, 100, 50, 30)]])
        self.assert_billed_before("turn.finished")
        self.assertEqual(self.events[-1]["stop_reason"], "cancelled")

    async def test_billing_failed_or_lost_turn_bills_before_error(self):
        await self.open(error={"httpConnectionFailed": {"httpStatusCode": 502}}, usage_totals=[usage_total(90, 0, 12, 0)])
        with self.assertLogs("legatuslib.codex", level="WARNING"):
            self.assertEqual((await self.client.prompt("fail"))["stopReason"], "failed")
        self.assertEqual(self.billing(), [[billing_row(90, 0, 12, 0)]])
        self.assert_billed_before("error")
        await self.client.close()

        self.events.clear()
        await self.open(hang_after_usage=True, usage_totals=[usage_total(50, 10, 20, 5)])
        waiting = asyncio.create_task(self.client.prompt("lose me"))
        for _ in range(300):
            if any(e["kind"] == "usage" for e in self.events):
                break
            await asyncio.sleep(0.01)
        await self.client.connection.terminate()
        with self.assertRaisesRegex(TransportError, "agent_exited"):
            await waiting
        self.assertEqual(self.billing(), [[billing_row(40, 10, 15, 5)]])
        self.assert_billed_before("error")

    async def test_billing_skips_turns_without_measured_tokens(self):
        base = usage_total(5, 0, 5, 0)
        await self.open(turns=[
            {"skip_usage": True},
            {},  # The update carries no cumulative total.
            {"usage_totals": [usage_total(0, 0, 0, 0)]},
            {"usage_totals": [{**base, "inputTokens": -5}, {**base, "outputTokens": "5"}, {**base, "outputTokens": True},
                              {"inputTokens": 5}]},
            {"usage_totals": [usage_total(7, 2, 3, 1)]},
            {"usage_totals": [usage_total(8, 7, 3, 5)]},
        ])
        for n in range(6):
            self.assertEqual((await self.client.prompt(str(n)))["stopReason"], "end_turn")
        # Only measured spend makes a row. Inconsistent deltas are clamped, never negative.
        self.assertEqual(self.billing(), [[billing_row(5, 2, 2, 1)], [billing_row(0, 1, 0, 0)]])

    async def test_billing_leaves_context_meter_unchanged(self):
        await self.open(turns=[{}, {"usage_totals": [usage_total(40, 0, 10, 0), usage_total(80, 20, 20, 5)]}])
        await self.client.prompt("meter only")
        await self.client.prompt("meter and bill")
        self.assertEqual([e for e in self.events if e["kind"] == "usage"],
                         [{"kind": "usage", "usage": {"used": 21, "size": 100}}] * 3)
        self.assertEqual(self.client.context_pct, 21)
        self.assertEqual(self.billing(), [[billing_row(60, 20, 15, 5)]])

    async def test_failed_turn_logs_sanitized_diagnostic_and_preserves_privacy(self):
        payload = {
            "codexErrorInfo": {"badRequest": {"httpStatusCode": 400, "code": "unsupported_model"}},
            "message": "PRIVATE_PROMPT C:/PRIVATE_PATH/secret PRIVATE_BEARER_TOKEN",
            "additionalDetails": "PRIVATE_ADDITIONAL_DETAILS",
        }
        secret_model = "/opt/private/models/secret-weights"
        await self.open(catalog_model=secret_model, error_payload=payload)
        await self.client.set_model(self.client.choices.resolve(secret_model, "ultra", None))
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            result = await self.client.prompt("test")
        self.assertEqual(result["stopReason"], "failed")
        self.assertEqual(self.summary.reply, "The agent could not complete this turn.")
        self.assertEqual(self.client.last_error, "codex:model_error:badRequest:http_400")
        joined = "\n".join(logs.output)
        self.assertIn("diag=codex:model_error:badRequest:http_400", joined)
        self.assertIn("error_kind=model_error", joined)
        self.assertIn("model=custom", joined)
        self.assertIn("effort=custom", joined)
        self.assertNotIn("ultra", joined)
        for secret in (
            secret_model,
            "secret-weights",
            "PRIVATE_PROMPT",
            "C:/PRIVATE_PATH/secret",
            "PRIVATE_BEARER_TOKEN",
            "PRIVATE_ADDITIONAL_DETAILS",
        ):
            self.assertNotIn(secret, joined)
            self.assertNotIn(secret, json.dumps(self.events))
        await self.client.close()

        # Token-shaped custom model strings are also mapped to fixed "custom".
        self.client = CodexSession(self.root, self.event, env=self.env, work_steps=lambda: self.summary.steps,
                                   control_timeout=4)
        self.addAsyncCleanup(self.client.close)
        token_model = "gpt-5-tok-secret999"
        await self.open(catalog_model=token_model, error_payload=payload)
        await self.client.set_model(self.client.choices.resolve(token_model, "low", None))
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            res_tok = await self.client.prompt("test token model")
        self.assertEqual(res_tok["stopReason"], "failed")
        tok_joined = "\n".join(logs.output)
        self.assertIn("model=custom", tok_joined)
        self.assertIn("effort=low", tok_joined)
        self.assertNotIn("secret999", tok_joined)
        self.assertNotIn(token_model, tok_joined)
        await self.client.close()

        # Public model and effort names are preserved cleanly in failure logs.
        self.client = CodexSession(self.root, self.event, env=self.env, work_steps=lambda: self.summary.steps,
                                   control_timeout=4)
        self.addAsyncCleanup(self.client.close)
        await self.open(catalog_model="gpt-6.2-astra", error_payload=payload)
        await self.client.set_model(self.client.choices.resolve("gpt-6.2-astra", "low", None))
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            res_public = await self.client.prompt("test public")
        self.assertEqual(res_public["stopReason"], "failed")
        pub_joined = "\n".join(logs.output)
        self.assertIn("model=gpt-6.2-astra", pub_joined)
        self.assertIn("effort=low", pub_joined)

    async def test_poisoned_resumed_thread_rotates_on_first_non_transient_failure(self):
        await self.open(
            "poisoned-old-thread",
            echo_resume_id=True,
            catalog_model="gpt-6.2-astra",
            thread_ids=["fresh-thread-2"],
            turns=[
                {"error_payload": {"codexErrorInfo": {"badRequest": {"httpStatusCode": 400}}, "message": "RAW_ERR"}, "skip_usage": True},
                {"text": "OK"},
            ],
        )
        await self.client.set_model(self.client.choices.resolve("gpt-6.2-astra", "ultra", None))
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            res1 = await self.client.prompt("turn 1 on poisoned thread")
        self.assertEqual(res1["stopReason"], "failed")
        self.assertEqual(self.summary.reply, "The agent could not complete this turn.")
        self.assertEqual(self.client.session_id, "fresh-thread-2")
        self.assertIsNone(self.client.context_pct)
        self.assertTrue(self.client.resume_cleared)
        self.assertEqual((self.client.model, self.client.effort), ("gpt-6.2-astra", "ultra"))
        self.assertIn("Codex rotated poisoned thread", "\n".join(logs.output))

        res2 = await self.client.prompt("turn 2 on fresh thread")
        self.assertEqual(res2["stopReason"], "end_turn")
        self.assertEqual(self.summary.reply, "OK")
        self.assertIsNone(self.client.last_error)
        self.assertEqual(self.client.context_pct, 21)

        trace = self.trace()
        starts = [m["params"] for m in trace if m.get("method") == "turn/start"]
        self.assertEqual([s["threadId"] for s in starts], ["poisoned-old-thread", "fresh-thread-2"])
        self.assertEqual([s.get("model") for s in starts], ["gpt-6.2-astra", "gpt-6.2-astra"])
        self.assertEqual([s.get("effort") for s in starts], ["ultra", "ultra"])
        self.assertEqual([m["method"] for m in trace].count("thread/start"), 1)

    async def test_live_thread_rotates_after_consecutive_non_transient_failures_only(self):
        await self.open(
            unique_threads=True,
            turns=[
                {"text": "OK-1"},
                {"error_payload": {"codexErrorInfo": "badRequest"}, "skip_usage": True},
                {"text": "OK-2"},
                {"error_payload": {"codexErrorInfo": "badRequest"}, "skip_usage": True},
                {"error": "usageLimitExceeded", "skip_usage": True},
                {"error_payload": {"codexErrorInfo": "badRequest"}, "skip_usage": True},
                {"request_approval": "item/commandExecution/requestApproval",
                 "error_payload": {"codexErrorInfo": "badRequest"}, "skip_usage": True},
                {"error_payload": {"codexErrorInfo": "badRequest"}, "skip_usage": True},
                {"error_payload": {"codexErrorInfo": "badRequest"}, "skip_usage": True},
                {"text": "OK-3"},
            ],
        )
        t1 = self.client.session_id
        self.assertEqual(t1, "fixture-thread")

        self.assertEqual((await self.client.prompt("1"))["stopReason"], "end_turn")
        self.assertEqual(self.client.context_pct, 21)

        # Single failure on an already healthy live thread does not rotate yet.
        self.assertEqual((await self.client.prompt("2"))["stopReason"], "failed")
        self.assertEqual(self.client.session_id, t1)
        self.assertFalse(self.client.resume_cleared)

        # A successful turn resets the consecutive failure streak.
        self.assertEqual((await self.client.prompt("3"))["stopReason"], "end_turn")
        self.assertEqual(self.client.session_id, t1)

        # Failure -> transient quota -> failure: intervening quota resets streak so thread stays t1.
        self.assertEqual((await self.client.prompt("4"))["stopReason"], "failed")
        self.assertEqual(self.client.session_id, t1)
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            self.assertEqual((await self.client.prompt("5-quota"))["stopReason"], "failed")
        self.assertIn("fail_streak=0", "\n".join(logs.output))
        self.assertEqual(self.client.session_id, t1)
        self.assertEqual((await self.client.prompt("6"))["stopReason"], "failed")
        self.assertEqual(self.client.session_id, t1)
        self.assertFalse(self.client.resume_cleared)

        # Failure -> permission-denied turn -> failure: denial resets streak so thread stays t1.
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            self.assertEqual((await self.client.prompt("7-denied"))["stopReason"], "failed")
        self.assertIn("fail_streak=0", "\n".join(logs.output))
        self.assertEqual(self.client.session_id, t1)
        self.assertEqual((await self.client.prompt("8"))["stopReason"], "failed")
        self.assertEqual(self.client.session_id, t1)
        self.assertFalse(self.client.resume_cleared)

        # Second truly consecutive non-transient failure rotates to a fresh thread and resets context_pct.
        with self.assertLogs("legatuslib.codex", level="WARNING"):
            self.assertEqual((await self.client.prompt("9"))["stopReason"], "failed")
        self.assertEqual(self.client.session_id, "fixture-thread-2")
        self.assertTrue(self.client.resume_cleared)
        self.assertIsNone(self.client.context_pct)

        self.assertEqual((await self.client.prompt("10"))["stopReason"], "end_turn")
        self.assertEqual(self.summary.reply, "OK-3")
        starts = [m["params"]["threadId"] for m in self.trace() if m.get("method") == "turn/start"]
        self.assertEqual(starts[-1], "fixture-thread-2")

    async def test_transient_errors_never_rotate_and_anti_thrash_caps_rotations(self):
        # Part A: quota / auth_required / upstream errors (including 503, 429+code, invalid_api_key) never rotate.
        await self.open(
            "keep-thread-on-transient",
            echo_resume_id=True,
            turns=[
                {"error_payload": {"codexErrorInfo": {"internalServerError": {"httpStatusCode": 503}}, "message": "upstream 503"}},
                {"error_payload": {"httpStatusCode": 429, "code": "rate_limit_exceeded", "message": "429"}},
                {"error_payload": {"codexErrorInfo": "badRequest", "httpStatusCode": 429, "code": "rate_limit_exceeded"}},
                {"error_payload": {"code": "invalid_api_key"}},
                {"error": "internalServerError"},
                {"error": "responseTooManyFailedAttempts"},
                {"error": "usageLimitExceeded"},
                {"error": "unauthorized"},
                {"error": "serverOverloaded"},
                {"error": {"httpConnectionFailed": {"httpStatusCode": 502}}},
            ],
        )
        for i in range(10):
            with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
                res = await self.client.prompt(f"transient-{i}")
            self.assertEqual(res["stopReason"], "failed")
            self.assertEqual(self.client.session_id, "keep-thread-on-transient")
            self.assertFalse(self.client.resume_cleared)
            joined = "\n".join(logs.output)
            self.assertIn("fail_streak=0", joined)
            if i == 0:
                self.assertIn("diag=codex:upstream:internalServerError:http_503", joined)
                self.assertIn("error_kind=upstream", joined)
            elif i == 1:
                self.assertIn("diag=codex:quota:missing:http_429", joined)
                self.assertIn("error_kind=quota", joined)
            elif i == 3:
                self.assertIn("diag=codex:auth_required:missing:invalid_api_key", joined)
                self.assertIn("error_kind=auth_required", joined)
        self.assertEqual([m["method"] for m in self.trace()].count("thread/start"), 0)
        await self.client.close()

        # Part B: repeated ordinary poison faults retain their two-per-five-minute allowance.
        self.client = CodexSession(self.root, self.event, env=self.env, work_steps=lambda: self.summary.steps,
                                   control_timeout=4)
        self.addAsyncCleanup(self.client.close)
        (self.root / "trace").write_text("", encoding="utf-8")
        await self.open(
            "poisoned-0",
            echo_resume_id=True,
            thread_ids=["poisoned-1", "poisoned-2", "poisoned-3", "poisoned-4"],
            turns=[{"error_payload": {"codexErrorInfo": "modelNotFound"}, "skip_usage": True}],
        )
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            for i in range(7):
                res = await self.client.prompt(f"fail-{i}")
                self.assertEqual(res["stopReason"], "failed")
        self.assertIn("anti-thrash limit", "\n".join(logs.output))
        self.assertEqual([m["method"] for m in self.trace()].count("thread/start"), 2)
        self.assertEqual(self.client.session_id, "poisoned-2")
        await self.client.close()

        # Part C: failed thread/start during rotation closes connection and discards poisoned thread across reopen().
        self.client = CodexSession(self.root, self.event, env=self.env, work_steps=lambda: self.summary.steps,
                                   control_timeout=4)
        self.addAsyncCleanup(self.client.close)
        (self.root / "trace").write_text("", encoding="utf-8")
        await self.open(
            "poisoned-fail-start",
            echo_resume_id=True,
            fail_thread_start=True,
            error_payload={"codexErrorInfo": "badRequest"},
        )
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
            res = await self.client.prompt("trigger rotation failure")
        self.assertEqual(res["stopReason"], "failed")
        self.assertIsNone(self.client.session_id)
        self.assertTrue(self.client.resume_cleared)
        self.assertIn("rotation failed", "\n".join(logs.output))

        (self.root / "trace").write_text("", encoding="utf-8")
        await self.open("poisoned-fail-start", echo_resume_id=True, thread_ids=["clean-reopened-thread"])
        trace = self.trace()
        self.assertNotIn("thread/resume", [m["method"] for m in trace])
        self.assertEqual(self.client.session_id, "clean-reopened-thread")

    async def test_resume_rpc_errors_preserve_transient_and_cap_confirmed_faults(self):
        # Transient (-32001) on thread/resume must neither issue thread/start nor count as rotation.
        for reject in (
            -32001,
            {"code": -32001, "message": "no rollout found for thread id"},
        ):
            with self.subTest(reject=reject):
                (self.root / "trace").write_text("", encoding="utf-8")
                with self.assertLogs("legatuslib.codex", level="WARNING") as logs, \
                        self.assertRaises(RpcError) as err:
                    await self.open("keep-on-resume-32001", reject_resume=reject)
                self.assertEqual(err.exception.code, -32001)
                self.assertFalse(err.exception.thread_fault)
                self.assertFalse(self.client.resume_cleared)
                self.assertIsNone(self.client.cleared_thread_id)
                self.assertFalse(self.client.rotation_state())
                self.assertIn("preserving saved thread", "\n".join(logs.output))
                self.assertNotIn("thread/start", [m["method"] for m in self.trace()])

        # Unstructured -32602/-32600 parameter errors without thread fault keep saved thread too.
        for code, msg in (
            (-32602, "Invalid sandbox policy for this thread"),
            (-32602, "Thread is missing required parameter 'model'"),
            (-32602, "Missing thread ID in request parameters"),
            (-32602, "Invalid thread.model: expected a string"),
            (-32600, "Invalid sandbox policy for this thread"),
            (-32600, "Thread is missing required parameter 'model'"),
            (-32600, "Invalid thread rollout configuration: unsupported encoding"),
            (-32600, "Invalid thread.rollout: unsupported encoding"),
            (-32600, "RAW_PRIVATE_ERROR"),
        ):
            with self.subTest(code=code, msg=msg):
                (self.root / "trace").write_text("", encoding="utf-8")
                with self.assertLogs("legatuslib.codex", level="WARNING"), \
                        self.assertRaises(RpcError) as err:
                    await self.open(
                        "keep-on-resume-param",
                        reject_resume={"code": code, "message": msg},
                    )
                self.assertEqual(err.exception.code, code)
                self.assertFalse(err.exception.thread_fault)
                self.assertFalse(self.client.resume_cleared)
                self.assertIsNone(self.client.cleared_thread_id)
                self.assertFalse(self.client.rotation_state())
                self.assertNotIn("thread/start", [m["method"] for m in self.trace()])

        # Structured non-thread-fault data overrides message text on both -32602 and -32600.
        for code, msg in (
            (-32602, "Invalid model for this thread; thread not found"),
            (-32600, "no rollout found for thread id"),
        ):
            with self.subTest(code=code, msg=msg):
                (self.root / "trace").write_text("", encoding="utf-8")
                with self.assertLogs("legatuslib.codex", level="WARNING"), \
                        self.assertRaises(RpcError) as err:
                    await self.open(
                        "keep-on-resume-struct",
                        reject_resume={
                            "code": code,
                            "message": msg,
                            "data": {"code": "unsupported_model"},
                        },
                    )
                self.assertEqual(err.exception.code, code)
                self.assertTrue(err.exception.structured_non_thread_fault)
                self.assertFalse(err.exception.thread_fault)
                self.assertFalse(self.client.resume_cleared)
                self.assertFalse(self.client.rotation_state())
                self.assertNotIn("thread/start", [m["method"] for m in self.trace()])

        # Confirmed resume faults (-32600 missing rollout and -32602 thread not found) count toward cap.
        for saved, replacement in (("dead-resume-0", "fresh-resume-1"), ("fresh-resume-1", "fresh-resume-2")):
            await self.open(saved, thread_ids=[replacement], reject_resume={"code": -32602, "message": "thread not found"})
            self.assertTrue(self.client.resume_cleared)
            self.assertEqual(self.client.session_id, replacement)
            await self.client.close()
        self.assertEqual([m["method"] for m in self.trace()].count("thread/start"), 2)

        (self.root / "trace").write_text("", encoding="utf-8")
        with self.assertLogs("legatuslib.codex", level="WARNING") as logs, \
                self.assertRaises(RpcError) as err:
            await self.open(
                "dead-resume-2",
                thread_ids=["should-not-start"],
                reject_resume={"code": -32600, "message": "no rollout found for thread id dead-resume-2"},
            )
        self.assertEqual(err.exception.code, -32600)
        self.assertTrue(err.exception.thread_fault)
        self.assertIn("anti-thrash limit", "\n".join(logs.output))
        self.assertNotIn("thread/start", [m["method"] for m in self.trace()])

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

    async def test_guest_denial_clears_pre_denial_commentary_and_preserves_post_denial_answer(self):
        summary = Summary(workspace=self.root, guest=True)
        client = CodexSession(self.root, summary.consume, policy="read_only")
        client.operation = "prompt"
        client.session_id = "thr-1"
        client.turn_id = "turn-1"
        client.terminal = asyncio.get_running_loop().create_future()

        # Case A: pre-denial commentary is cleared so silent guest denial does not deliver it.
        client.last_answer = ""
        client.final_answer = None
        client.phases = {}
        summary.consume({"kind": "turn.started"})
        client.item(True, {"id": "m1", "type": "agentMessage", "phase": "commentary", "text": "Let me edit that file."})
        self.assertEqual(
            client.approval("item/fileChange/requestApproval", {"threadId": "thr-1", "turnId": "turn-1", "itemId": "fc1"}),
            {"decision": "decline"},
        )
        self.assertEqual(client.last_answer, "")
        self.assertIsNone(client.final_answer)
        client.on_event({
            "kind": "message.final",
            "text": client.last_answer if client.final_answer is None else client.final_answer,
            "independent_final": True,
        })
        summary.consume({"kind": "turn.finished", "stop_reason": "end_turn"})
        self.assertTrue(summary.silent_guest_denial)
        self.assertEqual(summary.reply, "")

        # Case B: post-denial final answer produced after the denial is preserved and delivered.
        client.last_answer = ""
        client.final_answer = None
        client.phases = {}
        summary.consume({"kind": "turn.started"})
        client.item(True, {"id": "m1", "type": "agentMessage", "phase": "commentary", "text": "Let me edit that file."})
        self.assertEqual(
            client.approval("item/fileChange/requestApproval", {"threadId": "thr-1", "turnId": "turn-1", "itemId": "fc1"}),
            {"decision": "decline"},
        )
        client.item(
            True,
            {"id": "m2", "type": "agentMessage", "phase": "final_answer", "text": "I cannot edit files, here is the plain explanation."},
        )
        client.on_event({
            "kind": "message.final",
            "text": client.last_answer if client.final_answer is None else client.final_answer,
            "independent_final": True,
        })
        summary.consume({"kind": "turn.finished", "stop_reason": "end_turn"})
        self.assertFalse(summary.silent_guest_denial)
        self.assertEqual(summary.reply, "I cannot edit files, here is the plain explanation.")

        # Case C: post-denial commentary without final_answer must NOT become a Guest reply.
        client.last_answer = ""
        client.final_answer = None
        client._turn_denied = False
        client.phases = {}
        summary.consume({"kind": "turn.started"})
        client.item(True, {"id": "m1", "type": "agentMessage", "phase": "commentary", "text": "Let me edit that file."})
        self.assertEqual(
            client.approval("item/fileChange/requestApproval", {"threadId": "thr-1", "turnId": "turn-1", "itemId": "fc1"}),
            {"decision": "decline"},
        )
        client.item(
            True,
            {"id": "m2", "type": "agentMessage", "phase": "commentary", "text": "Internal post-denial thought."},
        )
        self.assertEqual(client.last_answer, "")
        self.assertIsNone(client.final_answer)
        client.on_event({
            "kind": "message.final",
            "text": client.last_answer if client.final_answer is None else client.final_answer,
            "independent_final": True,
        })
        summary.consume({"kind": "turn.finished", "stop_reason": "end_turn"})
        self.assertTrue(summary.silent_guest_denial)
        self.assertEqual(summary.reply, "")

    async def test_guest_denial_post_denial_commentary_not_delivered_end_to_end(self):
        # 1. Guest turn with denied tool + post-denial commentary + skip_final -> silent guest denial.
        self.summary = Summary(workspace=self.root, guest=True)
        await self.open(request_approval="item/fileChange/requestApproval", skip_final=True)
        self.client.policy = "read_only"
        await self.client.prompt("edit file")
        self.assertEqual(self.summary.last_denial, ("edit", "read_only"))
        self.assertTrue(self.summary.silent_guest_denial)
        self.assertEqual(self.summary.reply, "")
        await self.client.close()

        # 2. Guest turn with denied tool + explicit final_answer -> delivers final_answer only.
        self.summary = Summary(workspace=self.root, guest=True)
        self.client = CodexSession(self.root, self.event, env=self.env, work_steps=lambda: self.summary.steps,
                                   control_timeout=4)
        self.addAsyncCleanup(self.client.close)
        await self.open(request_approval="item/fileChange/requestApproval", text="Cannot edit files.")
        self.client.policy = "read_only"
        await self.client.prompt("edit file")
        self.assertFalse(self.summary.silent_guest_denial)
        self.assertEqual(self.summary.reply, "Cannot edit files.")
        await self.client.close()

        # 3. Non-denial turn with commentary + skip_final preserves existing Codex last_answer fallback.
        self.summary = Summary(workspace=self.root, guest=False)
        self.client = CodexSession(self.root, self.event, env=self.env, work_steps=lambda: self.summary.steps,
                                   control_timeout=4)
        self.addAsyncCleanup(self.client.close)
        await self.open(skip_final=True)
        self.client.policy = "read_only"
        await self.client.prompt("hello")
        self.assertIsNone(self.summary.last_denial)
        self.assertEqual(self.summary.reply, "PRIVATE_COMMENT")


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
        invite = call(self.o, "POST", "/admin/guests/invites",
                      {"label": "Guest", "project_ids": [project["id"]], "can_message_agents": True})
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
                self.assertEqual(replies, [])
                self.assertEqual(self.app.message_view(message["id"])["reactions"], [])
                self.assertEqual(store.ledger_get(self.h, message["id"])["state"], "acked")
                self.assertEqual(store.ledger_get(self.h, message["id"])["outcome"], "guest_denied")
                self.assertEqual(worker.status["stop_reason"], "denied")
                self.assertIs(worker.presence(True, False)["capabilities"]["guest_turns"], False)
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
        reporting.remember_secret(client.checkin(dict(instance_id=f"legatus-{self.h}", provider="openai", connector="legatus",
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
                status = store.read_json(store.hdir(self.h) / "status.json")
                self.assertEqual(process.returncode, 0, f"{error.decode(errors='replace')} status={status!r}")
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
        guest_inv = call(self.o, "POST", "/admin/guests/invites",
                         {"label": "Guest", "project_ids": [project["id"]], "can_message_agents": True})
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
                # 3. Guest turn skipped on server (guest_turns=False -> state='delivered', 0 deliveries) -> never reaches Codex.
                self.assertIs(worker.presence(True, False)["capabilities"]["guest_turns"], False)
                guest_msg = call(guest, "POST", route, {"body": f"@{self.h} Check status."})["message"]
                self.assertFalse(await worker.step(True))

                _, owner_page = self.o.call("GET", f"/api/v1/conversations/{owner_msg['conversation_id']}/messages")
                owner_replies = [m["body"] for m in owner_page["messages"] if (m.get("reply_to") or {}).get("id") == owner_msg["id"]]
                self.assertEqual(owner_replies, ["OK"])

                _, peer_page = peer.call("GET", f"/api/v1/conversations/{peer_msg['conversation_id']}/messages")
                peer_replies = [m["body"] for m in peer_page["messages"] if (m.get("reply_to") or {}).get("id") == peer_msg["id"]]
                self.assertEqual(len(peer_replies), 1)
                self.assertIn("workspace-only", peer_replies[0])
                self.assertIn("running commands", peer_replies[0])

                _, guest_page = self.o.call("GET", f"/api/v1{route}")
                guest_row = next(m for m in guest_page["messages"] if m["id"] == guest_msg["id"])
                self.assertEqual(guest_row["state"], "delivered")
                self.assertEqual(guest_row["deliveries"], [])
                guest_replies = [m["body"] for m in guest_page["messages"] if (m.get("reply_to") or {}).get("id") == guest_msg["id"]]
                self.assertEqual(guest_replies, [])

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
        guest_inv = call(self.o, "POST", "/admin/guests/invites",
                         {"label": "Guest", "project_ids": [project["id"]], "can_message_agents": True})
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

                # 2. Guest turn skipped on server (guest_turns=False -> state='delivered') -> never dispatched to Codex.
                self.assertIs(worker.presence(True, False)["capabilities"]["guest_turns"], False)
                guest_msg = call(guest, "POST", route, {"body": f"@{self.h} Check status."})["message"]
                self.assertFalse(await worker.step(True))
                self.assertEqual(worker.adapter.policy, "read_only")

                _, peer_page = peer.call("GET", f"/api/v1/conversations/{peer_msg['conversation_id']}/messages")
                peer_replies = [m["body"] for m in peer_page["messages"] if (m.get("reply_to") or {}).get("id") == peer_msg["id"]]
                self.assertEqual(peer_replies, ["OK"])

                _, guest_page = self.o.call("GET", f"/api/v1{route}")
                guest_row = next(m for m in guest_page["messages"] if m["id"] == guest_msg["id"])
                self.assertEqual(guest_row["state"], "delivered")
                self.assertEqual(guest_row["deliveries"], [])
                guest_replies = [m["body"] for m in guest_page["messages"] if (m.get("reply_to") or {}).get("id") == guest_msg["id"]]
                self.assertEqual(guest_replies, [])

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

    def prepare_hook_message(self, action):
        draft = "Report for hook-fixture.invalid"
        status, data = self.o.call("POST", "/api/v1/hooks", {
            "name": "Review policy", "kind": "forbid_terms", "action": action,
            "config_json": {"terms": ["hook-fixture.invalid"], "hostnames": action == "hard_block"},
        })
        self.assertEqual(status, 200, data)
        self.addCleanup(self.o.call, "DELETE", f"/api/v1/hooks/{data['hook']['id']}")
        self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"turns": [
            {"text": draft, "skip_tools": True}, {"text": "Unexpected repair", "skip_tools": True},
        ]})
        status, data = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "Send the report"})
        self.assertEqual(status, 200, data)
        return data["message"], draft

    def test_hookblock_posts_placeholder_without_starting_codex_repair(self):
        msg, draft = self.prepare_hook_message("hard_block")
        mid = msg["id"]

        async def go():
            worker = Session(self.cfg_row, asyncio.Event())
            try:
                await worker.connect()
                with patch.object(worker.client, "reply", wraps=worker.client.reply) as posted:
                    await worker.step(True)
                    return posted.call_args_list
            finally:
                await worker.disconnect()

        posts = asyncio.run(go())
        packets = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sum(p.get("method") == "turn/start" for p in packets), 1)
        self.assertEqual([call.kwargs for call in posts], [{"client_msg_id": f"legatus-{self.h}-{mid}"}] * 2)
        self.assertEqual(posts[0].args[1], draft)
        _, page = self.o.call("GET", f"/api/v1/conversations/{msg['conversation_id']}/messages")
        replies = [m["body"] for m in page["messages"] if (m.get("reply_to") or {}).get("id") == mid]
        self.assertEqual(replies, [posts[1].args[1]])
        self.assertIn("Review policy", replies[0])
        self.assertIn("Work Inspector", replies[0])
        self.assertNotIn(draft, replies[0])
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["state"], record["hook_repair_attempts"]), ("acked", 0))

    def test_hookhard_codex_replay_before_provider_start(self):
        self.check_hook_rejected_on_replay("hard_block")

    def test_hookmark_codex_replay_before_provider_start(self):
        self.check_hook_rejected_on_replay("repair_or_mark")

    def check_hook_rejected_on_replay(self, action):
        msg, draft = self.prepare_hook_message(action)
        mid = msg["id"]
        key = f"legatus-{self.h}-{mid}"
        attempts = []
        state_at_open = []

        async def run():
            original = Session(self.cfg_row, asyncio.Event())
            try:
                await original.connect()
                with patch.object(original.client, "reply", side_effect=LyraError(0, "unreachable")) as offline:
                    with self.assertRaises(LyraError):
                        await original.step(True)
                    self.assertEqual(offline.call_args.args[1], draft)
                    self.assertEqual(offline.call_args.kwargs, {"client_msg_id": key})
            finally:
                await original.disconnect()
            pending = store.ledger_get(self.h, mid)
            self.assertEqual(pending["state"], "reply_pending")
            self.assertFalse(pending.get("hook_prompt"))

            for _ in range(2):
                worker = Session(self.cfg_row, asyncio.Event())
                async def unavailable():
                    state_at_open.append(store.ledger_get(self.h, mid)["state"])
                    raise OSError("fixture provider unavailable")

                with patch.object(worker, "open_adapter", unavailable), \
                        patch.object(worker.client, "reply", wraps=worker.client.reply) as post:
                    self.assertFalse(await worker.run(once=True))
                    attempts.extend(post.call_args_list)

        asyncio.run(run())
        self.assertEqual(state_at_open, ["acked", "acked"])
        self.assertEqual(attempts[0].kwargs, {"client_msg_id": key})
        self.assertEqual(attempts[0].args[1], draft)
        if action == "hard_block":
            self.assertEqual(attempts[1].kwargs, {"client_msg_id": key})
            final = attempts[1].args[1]
            self.assertIn("Review policy", final)
            self.assertIn("Work Inspector", final)
            self.assertNotIn(draft, final)
        else:
            # Codex cannot verify tool denial, so the original draft goes out marked.
            self.assertEqual((attempts[1].args[1], attempts[1].kwargs), (draft, {"client_msg_id": key, "hook_fallback": True}))
            final = draft
        self.assertEqual(len(attempts), 2)
        _, page = self.o.call("GET", f"/api/v1/conversations/{msg['conversation_id']}/messages")
        self.assertEqual([m["body"] for m in page["messages"] if (m.get("reply_to") or {}).get("id") == mid], [final])
        record = store.ledger_get(self.h, mid)
        self.assertEqual((record["hook_repair_attempts"], record["hook_fallback"]), (0, action != "hard_block"))
        packets = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sum(p.get("method") == "turn/start" for p in packets), 1)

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

    def test_failed_turn_status_last_error_and_poisoned_thread_persistence(self):
        self.cfg_row["env"] = {
            "LEGATUS_TEST_TRACE": str(self.trace),
            "LEGATUS_TEST_CODEX": json.dumps({
                "echo_resume_id": True,
                "thread_ids": ["fresh-board-thread-2"],
                "turns": [
                    {
                        "error_payload": {
                            "codexErrorInfo": {"badRequest": {"httpStatusCode": 400}},
                            "message": "PRIVATE_SECRET_BODY",
                        },
                        "skip_usage": True,
                    },
                    {"text": "OK"},
                ],
            }),
        }

        async def check():
            worker = Session(self.cfg_row, asyncio.Event())
            try:
                state = {
                    "identity": worker.identity,
                    "introduced": True,
                    "introduction_version": 1,
                    "header_tag": "prior-header-tag",
                    "id": "poisoned-board-thread-1",
                    "thread_id": "poisoned-board-thread-1",
                }
                store.atomic_write_bytes(worker.state_path, json.dumps(state).encode(), private_acl=True)

                await worker.connect()
                self.assertEqual(worker.adapter.session_id, "poisoned-board-thread-1")

                _, sent1 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "msg 1"})
                mid1 = sent1["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
                    await worker.step(True)

                _, page1 = self.o.call("GET", f"/api/v1/conversations/{sent1['message']['conversation_id']}/messages")
                replies1 = [m["body"] for m in page1["messages"] if (m.get("reply_to") or {}).get("id") == mid1]
                self.assertEqual(replies1, ["The agent could not complete this turn."])
                self.assertNotIn("PRIVATE_SECRET_BODY", "\n".join(logs.output))

                status1 = store.read_json(worker.status_path)
                self.assertEqual(status1["stop_reason"], "failed")
                self.assertEqual(status1["last_error"], "codex:model_error:badRequest:http_400")
                self.assertEqual(worker.adapter.session_id, "fresh-board-thread-2")
                self.assertIsNone(worker.context_pct)

                saved1 = store.read_json(worker.state_path)
                self.assertEqual(saved1["thread_id"], "fresh-board-thread-2")
                self.assertEqual(saved1["id"], "fresh-board-thread-2")
                self.assertFalse(saved1["introduced"])

                _, sent2 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "msg 2"})
                mid2 = sent2["message"]["id"]
                await worker.step(True)

                _, page2 = self.o.call("GET", f"/api/v1/conversations/{sent2['message']['conversation_id']}/messages")
                replies2 = [m["body"] for m in page2["messages"] if (m.get("reply_to") or {}).get("id") == mid2]
                self.assertEqual(replies2, ["OK"])

                status2 = store.read_json(worker.status_path)
                self.assertEqual(status2["stop_reason"], "end_turn")
                self.assertIsNone(status2["last_error"])

                trace = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                starts = [m["params"]["threadId"] for m in trace if m.get("method") == "turn/start"]
                self.assertEqual(starts, ["poisoned-board-thread-1", "fresh-board-thread-2"])
            finally:
                await worker.disconnect()

        asyncio.run(check())

    def test_failed_rotation_persists_discard_across_fresh_worker(self):
        async def check():
            # Worker 1 resumes poisoned-disk-thread, fails non-transiently, and fails replacement thread/start.
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "fail_thread_start": True,
                    "turns": [
                        {
                            "error_payload": {"codexErrorInfo": {"badRequest": {"httpStatusCode": 400}}, "message": "RAW"},
                            "skip_usage": True,
                        },
                    ],
                }),
            }
            worker1 = Session(self.cfg_row, asyncio.Event())
            try:
                state = {
                    "identity": worker1.identity,
                    "introduced": True,
                    "introduction_version": 1,
                    "header_tag": "prior-header-tag",
                    "id": "poisoned-disk-thread",
                    "thread_id": "poisoned-disk-thread",
                }
                store.atomic_write_bytes(worker1.state_path, json.dumps(state).encode(), private_acl=True)
                await worker1.connect()
                self.assertEqual(worker1.adapter.session_id, "poisoned-disk-thread")

                _, sent1 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "msg 1"})
                mid1 = sent1["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING"):
                    await worker1.step(True)

                _, page1 = self.o.call("GET", f"/api/v1/conversations/{sent1['message']['conversation_id']}/messages")
                replies1 = [m["body"] for m in page1["messages"] if (m.get("reply_to") or {}).get("id") == mid1]
                self.assertEqual(replies1, ["The agent could not complete this turn."])

                status1 = store.read_json(worker1.status_path)
                self.assertEqual(status1["stop_reason"], "failed")
                self.assertEqual(status1["last_error"], "codex:model_error:badRequest:http_400")

                cleared = store.read_json(worker1.state_path)
                self.assertNotIn("id", cleared)
                self.assertNotIn("thread_id", cleared)
                self.assertFalse(cleared["introduced"])
            finally:
                await worker1.disconnect()

            # A brand-new Session constructed from disk must NOT resume poisoned-disk-thread.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "thread_ids": ["fresh-worker-thread-2"],
                    "turns": [{"text": "OK"}],
                }),
            }
            worker2 = Session(self.cfg_row, asyncio.Event())
            try:
                await worker2.connect()
                self.assertEqual(worker2.adapter.session_id, "fresh-worker-thread-2")

                _, sent2 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "msg 2"})
                mid2 = sent2["message"]["id"]
                await worker2.step(True)

                _, page2 = self.o.call("GET", f"/api/v1/conversations/{sent2['message']['conversation_id']}/messages")
                replies2 = [m["body"] for m in page2["messages"] if (m.get("reply_to") or {}).get("id") == mid2]
                self.assertEqual(replies2, ["OK"])

                saved2 = store.read_json(worker2.state_path)
                self.assertEqual(saved2["id"], "fresh-worker-thread-2")
                self.assertEqual(saved2["thread_id"], "fresh-worker-thread-2")
                trace2 = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertNotIn("thread/resume", [m["method"] for m in trace2])
                self.assertIn("thread/start", [m["method"] for m in trace2])
            finally:
                await worker2.disconnect()

        asyncio.run(check())

    def test_pre_turn_rpc_error_preserves_status_last_error_and_generic_reply(self):
        def forget_notice(worker):
            # Every subcase is its own incident, so its notice must not be muted (Task #467).
            status = store.read_json(worker.status_path)
            status.pop("error_notice_chats")
            store.write_json(worker.status_path, status)

        async def check():
            # Subcase A: transient/server RpcError(-32001) preserves last_error without discarding resumed thread.
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({"echo_resume_id": True, "rpc_error": -32001}),
            }
            worker1 = Session(self.cfg_row, asyncio.Event())
            try:
                state = {
                    "identity": worker1.identity,
                    "introduced": True,
                    "introduction_version": 1,
                    "header_tag": "prior-header-tag",
                    "id": "keep-on-rpc-32001",
                    "thread_id": "keep-on-rpc-32001",
                }
                store.atomic_write_bytes(worker1.state_path, json.dumps(state).encode(), private_acl=True)
                await worker1.connect()
                _, sent1 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "rpc -32001"})
                mid1 = sent1["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING") as logs1:
                    await worker1.step(True)

                _, page1 = self.o.call("GET", f"/api/v1/conversations/{sent1['message']['conversation_id']}/messages")
                replies1 = [m["body"] for m in page1["messages"] if (m.get("reply_to") or {}).get("id") == mid1]
                self.assertEqual(replies1, ["The agent could not complete this turn."])
                self.assertNotIn("-32001", replies1[0])
                self.assertIn("diag=codex:rpc_error:-32001", "\n".join(logs1.output))
                self.assertFalse(worker1.adapter.resume_cleared)

                status1 = store.read_json(worker1.status_path)
                self.assertEqual(status1["phase"], "idle")
                self.assertEqual(status1["stop_reason"], "error")
                self.assertEqual(status1["last_error"], "codex:rpc_error:-32001")

                saved1 = store.read_json(worker1.state_path)
                self.assertEqual(saved1["thread_id"], "keep-on-rpc-32001")
                self.assertEqual(saved1["id"], "keep-on-rpc-32001")
            finally:
                await worker1.disconnect()

            # Fresh worker still resumes keep-on-rpc-32001 cleanly.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({"echo_resume_id": True, "turns": [{"text": "OK"}]}),
            }
            worker1b = Session(self.cfg_row, asyncio.Event())
            try:
                await worker1b.connect()
                self.assertEqual(worker1b.adapter.session_id, "keep-on-rpc-32001")
                _, sent1b = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "recover after 32001"})
                mid1b = sent1b["message"]["id"]
                await worker1b.step(True)
                _, page1b = self.o.call("GET", f"/api/v1/conversations/{sent1b['message']['conversation_id']}/messages")
                self.assertEqual([m["body"] for m in page1b["messages"] if (m.get("reply_to") or {}).get("id") == mid1b], ["OK"])
                trace1b = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertIn("thread/resume", [m["method"] for m in trace1b])
            finally:
                await worker1b.disconnect()

            # Subcase B: generic RpcError(-32602) without thread-fault evidence keeps thread while persisting last_error.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({"echo_resume_id": True, "rpc_error": -32602}),
            }
            worker2 = Session(self.cfg_row, asyncio.Event())
            try:
                await worker2.connect()
                _, sent2 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "pre-turn rpc -32602"})
                mid2 = sent2["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING") as logs2:
                    await worker2.step(True)

                _, page2 = self.o.call("GET", f"/api/v1/conversations/{sent2['message']['conversation_id']}/messages")
                replies2 = [m["body"] for m in page2["messages"] if (m.get("reply_to") or {}).get("id") == mid2]
                self.assertEqual(replies2, ["The agent could not complete this turn."])
                self.assertNotIn("RAW_PRIVATE_ERROR", replies2[0])
                self.assertNotIn("-32602", replies2[0])

                joined2 = "\n".join(logs2.output)
                self.assertIn("diag=codex:rpc_error:-32602", joined2)
                self.assertIn("model=custom", joined2)
                self.assertIn("effort=low", joined2)
                self.assertNotIn("RAW_PRIVATE_ERROR", joined2)
                self.assertFalse(worker2.adapter.resume_cleared)

                status2 = store.read_json(worker2.status_path)
                self.assertEqual(status2["phase"], "idle")
                self.assertEqual(status2["stop_reason"], "error")
                self.assertEqual(status2["last_error"], "codex:rpc_error:-32602")
                self.assertEqual(store.read_json(worker2.state_path)["thread_id"], "keep-on-rpc-32001")
            finally:
                await worker2.disconnect()

            # Subcase B2: parameter/effort RpcError(-32602) mentioning "Invalid ... on this thread." keeps resumed thread.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "rpc_error": -32602,
                    "rpc_error_message": "Invalid reasoning effort for the requested model on this thread.",
                }),
            }
            forget_notice(worker2)
            worker2b = Session(self.cfg_row, asyncio.Event())
            try:
                await worker2b.connect()
                _, sent2b = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "bad effort on thread"})
                mid2b = sent2b["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING"):
                    await worker2b.step(True)

                _, page2b = self.o.call("GET", f"/api/v1/conversations/{sent2b['message']['conversation_id']}/messages")
                replies2b = [m["body"] for m in page2b["messages"] if (m.get("reply_to") or {}).get("id") == mid2b]
                self.assertEqual(replies2b, ["The agent could not complete this turn."])
                self.assertFalse(worker2b.adapter.resume_cleared)

                status2b = store.read_json(worker2b.status_path)
                self.assertEqual(status2b["stop_reason"], "error")
                self.assertEqual(status2b["last_error"], "codex:rpc_error:-32602")

                saved2b = store.read_json(worker2b.state_path)
                self.assertEqual(saved2b["id"], "keep-on-rpc-32001")
                self.assertEqual(saved2b["thread_id"], "keep-on-rpc-32001")
            finally:
                await worker2b.disconnect()

            # Subcase B2b: "Invalid thread configuration: ..." compound noun phrase keeps resumed thread.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "rpc_error": -32602,
                    "rpc_error_message": "Invalid thread configuration: unsupported reasoning effort",
                }),
            }
            forget_notice(worker2b)
            worker2b2 = Session(self.cfg_row, asyncio.Event())
            try:
                await worker2b2.connect()
                _, sent2b2 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "bad thread cfg"})
                mid2b2 = sent2b2["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING"):
                    await worker2b2.step(True)

                _, page2b2 = self.o.call("GET", f"/api/v1/conversations/{sent2b2['message']['conversation_id']}/messages")
                self.assertEqual([m["body"] for m in page2b2["messages"] if (m.get("reply_to") or {}).get("id") == mid2b2],
                                 ["The agent could not complete this turn."])
                self.assertFalse(worker2b2.adapter.resume_cleared)
                self.assertIsNone(worker2b2.adapter.cleared_thread_id)

                status2b2 = store.read_json(worker2b2.status_path)
                self.assertEqual(status2b2["stop_reason"], "error")
                self.assertEqual(status2b2["last_error"], "codex:rpc_error:-32602")

                saved2b2 = store.read_json(worker2b2.state_path)
                self.assertEqual(saved2b2["id"], "keep-on-rpc-32001")
                self.assertEqual(saved2b2["thread_id"], "keep-on-rpc-32001")
            finally:
                await worker2b2.disconnect()

            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({"echo_resume_id": True, "turns": [{"text": "OK"}]}),
            }
            worker2c = Session(self.cfg_row, asyncio.Event())
            try:
                await worker2c.connect()
                self.assertEqual(worker2c.adapter.session_id, "keep-on-rpc-32001")
                _, sent2c = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "resume after bad effort"})
                mid2c = sent2c["message"]["id"]
                await worker2c.step(True)
                _, page2c = self.o.call("GET", f"/api/v1/conversations/{sent2c['message']['conversation_id']}/messages")
                self.assertEqual([m["body"] for m in page2c["messages"] if (m.get("reply_to") or {}).get("id") == mid2c], ["OK"])
                trace2c = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertIn("thread/resume", [m["method"] for m in trace2c])
            finally:
                await worker2c.disconnect()

            # Subcase B3: structured data.code="unsupported_model" takes precedence over text on turn/start.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "rpc_error": -32602,
                    "rpc_error_message": "Invalid model for this thread; thread not found",
                    "rpc_error_data": {"code": "unsupported_model"},
                }),
            }
            worker2d = Session(self.cfg_row, asyncio.Event())
            try:
                await worker2d.connect()
                _, sent2d = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "structured unsupported"})
                mid2d = sent2d["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING"):
                    await worker2d.step(True)

                _, page2d = self.o.call("GET", f"/api/v1/conversations/{sent2d['message']['conversation_id']}/messages")
                self.assertEqual([m["body"] for m in page2d["messages"] if (m.get("reply_to") or {}).get("id") == mid2d],
                                 ["The agent could not complete this turn."])
                self.assertFalse(worker2d.adapter.resume_cleared)
                self.assertIsNone(worker2d.adapter.cleared_thread_id)
                self.assertEqual(store.read_json(worker2d.status_path)["last_error"], "codex:rpc_error:-32602")
                self.assertEqual(store.read_json(worker2d.state_path)["thread_id"], "keep-on-rpc-32001")
            finally:
                await worker2d.disconnect()

            # Subcase C: thread-fault RpcError(-32602, "thread not found ...") discards disk thread for fresh worker.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "rpc_error": -32602,
                    "rpc_error_message": "thread not found: dead-rpc-thread PRIVATE_RAW",
                }),
            }
            forget_notice(worker2d)
            worker3 = Session(self.cfg_row, asyncio.Event())
            try:
                state3 = {
                    "identity": worker3.identity,
                    "introduced": True,
                    "introduction_version": 1,
                    "header_tag": "prior-header-tag",
                    "id": "dead-rpc-thread",
                    "thread_id": "dead-rpc-thread",
                }
                store.atomic_write_bytes(worker3.state_path, json.dumps(state3).encode(), private_acl=True)
                await worker3.connect()
                _, sent3 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "dead thread rpc"})
                mid3 = sent3["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING") as logs3:
                    await worker3.step(True)

                _, page3 = self.o.call("GET", f"/api/v1/conversations/{sent3['message']['conversation_id']}/messages")
                replies3 = [m["body"] for m in page3["messages"] if (m.get("reply_to") or {}).get("id") == mid3]
                self.assertEqual(replies3, ["The agent could not complete this turn."])
                self.assertNotIn("PRIVATE_RAW", replies3[0])
                self.assertNotIn("PRIVATE_RAW", "\n".join(logs3.output))
                self.assertTrue(worker3.adapter.resume_cleared)

                status3 = store.read_json(worker3.status_path)
                self.assertEqual(status3["stop_reason"], "error")
                self.assertEqual(status3["last_error"], "codex:rpc_error:-32602")

                saved3 = store.read_json(worker3.state_path)
                self.assertNotIn("id", saved3)
                self.assertNotIn("thread_id", saved3)
            finally:
                await worker3.disconnect()

            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "thread_ids": ["fresh-after-dead-rpc"],
                    "turns": [{"text": "OK"}],
                }),
            }
            worker4 = Session(self.cfg_row, asyncio.Event())
            try:
                await worker4.connect()
                self.assertEqual(worker4.adapter.session_id, "fresh-after-dead-rpc")
                trace4 = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertNotIn("thread/resume", [m["method"] for m in trace4])
                self.assertIn("thread/start", [m["method"] for m in trace4])
            finally:
                await worker4.disconnect()

        asyncio.run(check())

    def test_large_resume_replacement_survives_host_restart(self):
        async def check(failed_start):
            self.cfg_row.update(auto_compact_pct=77, auto_compact_revision=2)
            initial = Session(self.cfg_row, asyncio.Event())
            selection = {"model": "fixture", "effort": "ultra", "target_id": '["fixture","ultra"]'}
            policy = [77, 2]
            saved = {"identity": initial.identity, "id": "oversized", "thread_id": "oversized",
                     "selection": selection, "selection_mode": "native", "compaction": {"policy": policy},
                     "introduced": True, "introduction_version": 1, "header_tag": "a" * 32}
            store.atomic_write_bytes(initial.state_path, json.dumps(saved).encode(), private_acl=True)
            await initial.disconnect()
            self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({
                "resume_bytes": jsonrpc.MAX_LINE + 65536, "thread_ids": ["replacement"], "fail_thread_start": failed_start,
            })
            worker = Session(self.cfg_row, asyncio.Event())
            try:
                if failed_start:
                    with self.assertRaises(RpcError):
                        await worker.connect()
                else:
                    await worker.connect()
                state = store.read_json(worker.state_path)
                expected_id = None if failed_start else "replacement"
                self.assertEqual((state.get("id"), state.get("thread_id")), (expected_id, expected_id))
                self.assertEqual((state["introduced"], state["introduction_version"]), (False, 0))
                self.assertEqual((state["selection"], state["compaction"]["policy"]), (selection, policy))
            finally:
                await worker.disconnect()
            if not failed_start:
                blocked = Session(self.cfg_row, asyncio.Event())
                try:
                    with self.assertRaises(ResumeFrameTooLarge):
                        await blocked.connect()
                    self.assertEqual(store.read_json(worker.state_path)["thread_id"], "replacement")
                    packets = [json.loads(line) for line in self.trace.read_text().splitlines()]
                    self.assertEqual(sum(p["method"] == "thread/start" for p in packets), 1)
                finally:
                    await blocked.disconnect()
            self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"echo_resume_id": True, "thread_ids": ["replacement"]})
            next_worker = Session(self.cfg_row, asyncio.Event())
            try:
                await next_worker.connect()
                self.assertEqual(next_worker.adapter.session_id, "replacement")
                packets = [json.loads(line) for line in self.trace.read_text().splitlines()]
                self.assertEqual([p["params"]["threadId"] for p in packets if p["method"] == "thread/resume"],
                                 ["oversized"] if failed_start else ["oversized", "replacement", "replacement"])
                self.assertEqual(sum(p["method"] == "thread/start" for p in packets), 2 if failed_start else 1)
            finally:
                await next_worker.disconnect()
        for failed_start in (False, True):
            with self.subTest(failed_start=failed_start):
                self.trace.write_text("", encoding="utf-8")
                asyncio.run(check(failed_start))

    def test_two_missing_thread_rotations_survive_cold_start_and_third_is_suppressed(self):
        async def check():
            self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({"thread_ids": ["saved-a"]})
            first = Session(self.cfg_row, asyncio.Event())
            try:
                await first.connect()
            finally:
                await first.disconnect()
            self.trace.write_text("")
            for replacement in ("saved-b", "saved-c", None):
                self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({
                    "reject_resume": {"code": -32602, "message": "thread not found"},
                    "thread_ids": [replacement or "should-not-start"],
                })
                worker = Session(self.cfg_row, asyncio.Event())
                try:
                    if replacement is not None:
                        await worker.connect()
                        self.assertEqual(worker.adapter.session_id, replacement)
                    else:
                        with self.assertRaises(RpcError):
                            await worker.connect()
                        state = store.read_json(worker.state_path)
                        self.assertEqual(state["thread_id"], "saved-c")
                        self.assertEqual(len(state["rotation_times"]), 2)
                        self.assertNotIn("last_oversized_rotation_at", state)
                finally:
                    await worker.disconnect()
            packets = [json.loads(line) for line in self.trace.read_text().splitlines()]
            self.assertEqual([p["params"]["threadId"] for p in packets if p["method"] == "thread/resume"],
                             ["saved-a", "saved-b", "saved-c"])
            self.assertEqual(sum(p["method"] == "thread/start" for p in packets), 2)
        asyncio.run(check())

    def test_precommit_interruption_leaves_original_thread(self):
        self._check_interrupted_rotation(False)

    def test_committed_interruption_starts_replacement(self):
        self._check_interrupted_rotation(True)

    def _check_interrupted_rotation(self, committed):
        class Interrupted(Exception):
            pass

        async def check():
            self.cfg_row["env"]["LEGATUS_TEST_CODEX"] = json.dumps({
                "resume_bytes": 9 << 20, "id_last": True, "thread_ids": ["replacement"],
            })
            worker = Session(self.cfg_row, asyncio.Event())
            saved = {"identity": worker.identity, "id": "old", "thread_id": "old",
                     "introduced": True, "introduction_version": 1}
            write = store.atomic_write_bytes
            write(worker.state_path, json.dumps(saved).encode(), private_acl=True)
            def interrupt(path, data, *args, **kwargs):
                if path == worker.state_path and "rotation_times" in json.loads(data):
                    if committed:
                        write(path, data, *args, **kwargs)
                    raise Interrupted()
                return write(path, data, *args, **kwargs)

            try:
                with patch.object(store, "atomic_write_bytes", side_effect=interrupt), self.assertRaises(Interrupted):
                    await worker.connect()
                on_disk = store.read_json(worker.state_path)
                if committed:
                    self.assertNotIn("thread_id", on_disk)
                    self.assertNotIn("id", on_disk)
                    self.assertEqual(on_disk["rotation_times"], [on_disk["last_oversized_rotation_at"]])
                    self.assertEqual((on_disk["introduced"], on_disk["introduction_version"]), (False, 0))
                else:
                    self.assertEqual(on_disk, saved)
            finally:
                await worker.disconnect()
            fresh = Session(self.cfg_row, asyncio.Event())
            try:
                await fresh.connect()
                self.assertEqual(store.read_json(fresh.state_path)["thread_id"], "replacement")
                requests = [json.loads(line)["method"] for line in self.trace.read_text().splitlines()]
                self.assertEqual(requests.count("thread/start"), 1)
                self.assertEqual(requests.count("thread/resume"), 1 if committed else 2)
            finally:
                await fresh.disconnect()

        asyncio.run(check())

    def test_replacement_thread_survives_later_rpc_error(self):
        async def check():
            # Thread A rotates to healthy B, B completes a turn and persists, then B hits -32001.
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "thread_ids": ["healthy-thread-b"],
                    "turns": [
                        {"error_payload": {"codexErrorInfo": {"badRequest": {"httpStatusCode": 400}}}, "skip_usage": True},
                        {"text": "OK-on-B"},
                        {"rpc_error": -32001},
                    ],
                }),
            }
            worker1 = Session(self.cfg_row, asyncio.Event())
            try:
                state = {
                    "identity": worker1.identity,
                    "introduced": True,
                    "introduction_version": 1,
                    "header_tag": "prior-header-tag",
                    "id": "old-thread-a",
                    "thread_id": "old-thread-a",
                }
                store.atomic_write_bytes(worker1.state_path, json.dumps(state).encode(), private_acl=True)
                await worker1.connect()

                # Turn 1: poisoned old-thread-a rotates to healthy-thread-b (resume_cleared stays True until OK).
                self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "rotate a to b"})
                await worker1.step(True)
                self.assertEqual(worker1.adapter.session_id, "healthy-thread-b")
                self.assertEqual(store.read_json(worker1.state_path)["thread_id"], "healthy-thread-b")

                # Turn 2: healthy-thread-b succeeds; Turn 3: transient -32001 closes connection.
                self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "succeed on b"})
                await worker1.step(True)

                _, sent3 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "rpc -32001 on b"})
                mid3 = sent3["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING"):
                    await worker1.step(True)

                _, page3 = self.o.call("GET", f"/api/v1/conversations/{sent3['message']['conversation_id']}/messages")
                self.assertEqual([m["body"] for m in page3["messages"] if (m.get("reply_to") or {}).get("id") == mid3],
                                 ["The agent could not complete this turn."])
                self.assertEqual(store.read_json(worker1.status_path)["last_error"], "codex:rpc_error:-32001")

                saved_after = store.read_json(worker1.state_path)
                self.assertEqual(saved_after["id"], "healthy-thread-b")
                self.assertEqual(saved_after["thread_id"], "healthy-thread-b")
            finally:
                await worker1.disconnect()

            # Also verify a transient -32001 on thread/resume keeps healthy-thread-b intact on disk.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({"echo_resume_id": True, "reject_resume": -32001}),
            }
            worker_resume_err = Session(self.cfg_row, asyncio.Event())
            try:
                with self.assertLogs("legatuslib.codex", level="WARNING"), self.assertRaises(RpcError):
                    await worker_resume_err.connect()
                self.assertEqual(store.read_json(worker_resume_err.state_path)["thread_id"], "healthy-thread-b")
            finally:
                await worker_resume_err.disconnect()

            # Unstructured -32602/-32600 parameter errors on thread/resume keep healthy-thread-b without thread/start.
            for code, msg in (
                (-32602, "Invalid sandbox policy for this thread"),
                (-32602, "Thread is missing required parameter 'model'"),
                (-32602, "Missing thread ID in request parameters"),
                (-32602, "Invalid thread.model: expected a string"),
                (-32600, "Invalid sandbox policy for this thread"),
                (-32600, "Thread is missing required parameter 'model'"),
                (-32600, "Invalid thread rollout configuration: unsupported encoding"),
                (-32600, "Invalid thread.rollout: unsupported encoding"),
            ):
                self.trace.write_text("", encoding="utf-8")
                self.cfg_row["env"] = {
                    "LEGATUS_TEST_TRACE": str(self.trace),
                    "LEGATUS_TEST_CODEX": json.dumps({
                        "echo_resume_id": True,
                        "reject_resume": {"code": code, "message": msg},
                    }),
                }
                worker_resume_param = Session(self.cfg_row, asyncio.Event())
                try:
                    with self.assertLogs("legatuslib.codex", level="WARNING"), self.assertRaises(RpcError) as err:
                        await worker_resume_param.connect()
                    self.assertEqual(err.exception.code, code)
                    self.assertFalse(err.exception.thread_fault)
                    self.assertFalse(worker_resume_param.adapter.resume_cleared)
                    self.assertIsNone(worker_resume_param.adapter.cleared_thread_id)
                    trace_param = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                    self.assertIn("thread/resume", [m["method"] for m in trace_param])
                    self.assertNotIn("thread/start", [m["method"] for m in trace_param])
                    saved_param = store.read_json(worker_resume_param.state_path)
                    self.assertEqual(saved_param["id"], "healthy-thread-b")
                    self.assertEqual(saved_param["thread_id"], "healthy-thread-b")
                finally:
                    await worker_resume_param.disconnect()

            # Fresh worker still resumes healthy-thread-b cleanly without issuing thread/start.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({"echo_resume_id": True, "turns": [{"text": "OK-after-32001"}]}),
            }
            worker2 = Session(self.cfg_row, asyncio.Event())
            try:
                await worker2.connect()
                self.assertEqual(worker2.adapter.session_id, "healthy-thread-b")
                _, sent4 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "resume b"})
                mid4 = sent4["message"]["id"]
                await worker2.step(True)
                _, page4 = self.o.call("GET", f"/api/v1/conversations/{sent4['message']['conversation_id']}/messages")
                self.assertEqual([m["body"] for m in page4["messages"] if (m.get("reply_to") or {}).get("id") == mid4],
                                 ["OK-after-32001"])
                trace2 = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertIn("thread/resume", [m["method"] for m in trace2])
                self.assertNotIn("thread/start", [m["method"] for m in trace2])
            finally:
                await worker2.disconnect()

            # Positive control: confirmed "thread not found" on thread/resume replaces both saved IDs.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "thread_ids": ["replacement-thread-c"],
                    "reject_resume": {"code": -32602, "message": "thread not found"},
                }),
            }
            # Advance the cold-start clock past this seat's previous automatic rotation.
            with patch("legatuslib.codex.time.time", return_value=time.time() + 601):
                worker_resume_control = Session(self.cfg_row, asyncio.Event())
            try:
                await worker_resume_control.connect()
                self.assertTrue(worker_resume_control.adapter.resume_cleared)
                self.assertEqual(worker_resume_control.adapter.session_id, "replacement-thread-c")
                trace_ctl = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertIn("thread/resume", [m["method"] for m in trace_ctl])
                self.assertIn("thread/start", [m["method"] for m in trace_ctl])
                saved_ctl = store.read_json(worker_resume_control.state_path)
                self.assertEqual(saved_ctl["id"], "replacement-thread-c")
                self.assertEqual(saved_ctl["thread_id"], "replacement-thread-c")
            finally:
                await worker_resume_control.disconnect()

            # Windows Codex native -32600 "no rollout found for thread id" also recovers and persists replacement.
            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({
                    "echo_resume_id": True,
                    "thread_ids": ["replacement-thread-d"],
                    "reject_resume": {
                        "code": -32600,
                        "message": "no rollout found for thread id replacement-thread-c",
                    },
                }),
            }
            # Advance the cold-start clock past this seat's previous automatic rotation.
            with patch("legatuslib.codex.time.time", return_value=time.time() + 601):
                worker_resume_rollout = Session(self.cfg_row, asyncio.Event())
            try:
                await worker_resume_rollout.connect()
                self.assertTrue(worker_resume_rollout.adapter.resume_cleared)
                self.assertEqual(worker_resume_rollout.adapter.session_id, "replacement-thread-d")
                trace_rollout = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                self.assertIn("thread/resume", [m["method"] for m in trace_rollout])
                self.assertIn("thread/start", [m["method"] for m in trace_rollout])
                saved_rollout = store.read_json(worker_resume_rollout.state_path)
                self.assertEqual(saved_rollout["id"], "replacement-thread-d")
                self.assertEqual(saved_rollout["thread_id"], "replacement-thread-d")
            finally:
                await worker_resume_rollout.disconnect()

            self.trace.write_text("", encoding="utf-8")
            self.cfg_row["env"] = {
                "LEGATUS_TEST_TRACE": str(self.trace),
                "LEGATUS_TEST_CODEX": json.dumps({"echo_resume_id": True, "turns": [{"text": "OK-after-rollout"}]}),
            }
            worker_after_rollout = Session(self.cfg_row, asyncio.Event())
            try:
                await worker_after_rollout.connect()
                self.assertEqual(worker_after_rollout.adapter.session_id, "replacement-thread-d")
                _, sent5 = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "resume d"})
                mid5 = sent5["message"]["id"]
                await worker_after_rollout.step(True)
                _, page5 = self.o.call("GET", f"/api/v1/conversations/{sent5['message']['conversation_id']}/messages")
                self.assertEqual([m["body"] for m in page5["messages"] if (m.get("reply_to") or {}).get("id") == mid5],
                                 ["OK-after-rollout"])
                trace_after = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
                resume_req = next(m for m in trace_after if m["method"] == "thread/resume")
                self.assertEqual(resume_req["params"]["threadId"], "replacement-thread-d")
                self.assertNotIn("thread/start", [m["method"] for m in trace_after])
            finally:
                await worker_after_rollout.disconnect()

        asyncio.run(check())

    def test_graceful_drain_preserves_failed_turn_diagnostic(self):
        self.cfg_row["env"] = {
            "LEGATUS_TEST_TRACE": str(self.trace),
            "LEGATUS_TEST_CODEX": json.dumps({
                "turns": [{
                    "error_payload": {"codexErrorInfo": {"badRequest": {"httpStatusCode": 400}}, "message": "DRAIN_RAW"},
                    "skip_usage": True,
                }],
            }),
        }

        async def check():
            stop = asyncio.Event()
            worker = Session(self.cfg_row, stop)
            try:
                await worker.connect()
                orig_on_event = worker.adapter.on_event

                def trigger_drain(event):
                    if event.get("kind") == "turn.started":
                        stop.set()
                    return orig_on_event(event)

                worker.adapter.on_event = trigger_drain
                _, sent = self.o.call("POST", "/api/v1/messages", {"to": self.pid, "body": "fail while draining"})
                mid = sent["message"]["id"]
                with self.assertLogs("legatuslib.codex", level="WARNING") as logs:
                    await worker.turn(sent["message"])

                _, page = self.o.call("GET", f"/api/v1/conversations/{sent['message']['conversation_id']}/messages")
                replies = [m["body"] for m in page["messages"] if (m.get("reply_to") or {}).get("id") == mid]
                self.assertEqual(replies, ["The agent could not complete this turn."])
                joined = "\n".join(logs.output)
                self.assertIn("diag=codex:model_error:badRequest:http_400", joined)
                self.assertNotIn("DRAIN_RAW", joined)

                status = store.read_json(worker.status_path)
                self.assertEqual(status["phase"], "draining")
                self.assertEqual(status["stop_reason"], "failed")
                self.assertEqual(status["last_error"], "codex:model_error:badRequest:http_400")
            finally:
                await worker.disconnect()

        asyncio.run(check())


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
            self.assertEqual([r["window_sec"] for r in rows], [604800, 18000])      # Task #264: the board paces with it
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
                            ("invalid_api_key", "auth_required"),
                            ("contextWindowExceeded","context_full"), ("serverOverloaded","upstream"),
                            ("internalServerError", "upstream"),
                            ({"internalServerError": {"httpStatusCode": 503}}, "upstream"),
                            ("responseTooManyFailedAttempts", "upstream"),
                            ({"responseStreamDisconnected": {}}, "upstream"), ("unknown", "model_error")]:
            self.assertEqual(error_kind({"codexErrorInfo": error}), kind)
        self.assertEqual(error_kind({"codexErrorInfo": "internalServerError", "httpStatusCode": 503}), "upstream")
        self.assertEqual(error_kind({"codexErrorInfo": "other", "httpStatusCode": 503}), "upstream")
        self.assertEqual(error_kind({"codexErrorInfo": "other", "code": "service_unavailable"}), "upstream")
        self.assertEqual(error_kind({"httpStatusCode": 429, "code": "rate_limit_exceeded"}), "quota")
        self.assertEqual(error_kind({"codexErrorInfo": "other", "httpStatusCode": 429, "code": "rate_limit_exceeded"}), "quota")
        self.assertEqual(error_kind({"codexErrorInfo": "badRequest", "httpStatusCode": 429, "code": "rate_limit_exceeded"}), "quota")
        self.assertEqual(error_kind({"code": "invalid_api_key"}), "auth_required")
        self.assertEqual(error_kind({"codexErrorInfo": "other", "httpStatusCode": 401}), "auth_required")
        self.assertEqual(error_kind({"codexErrorInfo": "other", "code": "context_length_exceeded"}), "context_full")

    def test_error_diagnostic_allowlist_and_sanitization(self):
        cases = [
            (None, "codex:model_error:missing"),
            ("raw secret string /etc/passwd", "codex:model_error:malformed"),
            ({}, "codex:model_error:missing"),
            ({"codexErrorInfo": "usageLimitExceeded", "message": "RAW_PROMPT"}, "codex:quota:usageLimitExceeded"),
            ({"codexErrorInfo": "unauthorized", "code": "invalid_api_key"}, "codex:auth_required:unauthorized:invalid_api_key"),
            ({"code": "invalid_api_key"}, "codex:auth_required:missing:invalid_api_key"),
            ({"httpStatusCode": 429, "code": "rate_limit_exceeded"}, "codex:quota:missing:http_429"),
            ({"codexErrorInfo": "badRequest", "httpStatusCode": 429, "code": "rate_limit_exceeded"},
             "codex:quota:badRequest:http_429"),
            ({"codexErrorInfo": "other", "httpStatusCode": 401}, "codex:auth_required:other:http_401"),
            ({"codexErrorInfo": "other", "code": "context_length_exceeded"}, "codex:context_full:other:context_length_exceeded"),
            ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 502}}, "additionalDetails": "C:/PRIVATE_PATH"},
             "codex:upstream:httpConnectionFailed:http_502"),
            ({"codexErrorInfo": {"internalServerError": {"httpStatusCode": 503}}, "message": "RAW_503"},
             "codex:upstream:internalServerError:http_503"),
            ({"codexErrorInfo": "internalServerError", "httpStatusCode": 503},
             "codex:upstream:internalServerError:http_503"),
            ({"codexErrorInfo": "other", "httpStatusCode": 503},
             "codex:upstream:other:http_503"),
            ({"codexErrorInfo": "other", "code": "service_unavailable"},
             "codex:upstream:other:service_unavailable"),
            ({"codexErrorInfo": {"badRequest": {"httpStatusCode": 400, "code": "model_not_found"}},
              "message": "model gpt-6.1-sol rejected for user prompt"},
             "codex:model_error:badRequest:http_400"),
            ({"codexErrorInfo": "other", "code": "UNSUPPORTED_MODEL", "message": "secret"},
             "codex:model_error:other:unsupported_model"),
            ({"codexErrorInfo": "customUnlistedLeak/PRIVATE_TOKEN", "code": "custom_leak", "httpStatusCode": 999},
             "codex:model_error:unlisted"),
            ({"codexErrorInfo": "other", "httpStatusCode": True, "code": "bad_request"},
             "codex:model_error:other:bad_request"),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                diag = error_diagnostic(payload)
                self.assertEqual(diag, expected)
                self.assertLessEqual(len(diag), 64)
                self.assertRegex(diag, r"^[A-Za-z0-9._:/-]+$")
                for secret in ("RAW_PROMPT", "RAW_503", "/etc/passwd", "C:/PRIVATE_PATH", "PRIVATE_TOKEN", "customUnlistedLeak", "custom_leak"):
                    self.assertNotIn(secret, diag)

    def test_log_model_and_effort_tags_reject_paths_and_custom_values(self):
        for model in ("gpt-6.1-sol", "gpt-6.2-astra", "gpt-5.4", "gpt-5.3-codex", "o3", "o4-mini", "codex-mini-latest"):
            self.assertEqual(_safe_model_tag(model), model)
        for bad_model in ("/opt/private/models/secret-weights", "C:/PRIVATE_DIR/models/local", "../models/gpt-5",
                          "fixture", "ft:gpt-4o:org:secret:1", "gpt-5/secret", "gpt-5.4.internal",
                          "gpt-5-tok-9876543210", "gpt-5-secret-host", "tok_custom_987654", "org/model/token"):
            self.assertEqual(_safe_model_tag(bad_model), "custom")
        self.assertEqual(_safe_model_tag(None), "-")
        self.assertEqual(_safe_model_tag(""), "-")

        for effort, expected in [("none", "none"), ("off", "off"), ("default", "default"), ("on", "on"),
                                 ("minimal", "minimal"), ("low", "low"), ("medium", "medium"),
                                 ("high", "high"), ("xhigh", "xhigh"), ("max", "max"), ("XHigh", "xhigh")]:
            self.assertEqual(_safe_effort_tag(effort), expected)
        for bad_effort in ("ultra", "/opt/private/effort"):
            self.assertEqual(_safe_effort_tag(bad_effort), "custom")
        self.assertEqual(_safe_effort_tag(None), "-")
        self.assertEqual(_safe_effort_tag(""), "-")

    def test_rpc_thread_fault_message_classifier(self):
        non_thread_params = (
            "Invalid reasoning effort for the requested model on this thread.",
            "Invalid sandbox policy for this thread",
            "Invalid thread configuration: unsupported reasoning effort",
            "Invalid thread settings",
            "Invalid thread parameter: reasoningEffort",
            "Missing thread input",
            "thread configuration is invalid",
            "Invalid model for this thread",
            "Unknown model on thread",
            "Missing input parameter for thread",
            "Model not found for thread",
            "Invalid thread/start parameters",
            "thread effort is invalid",
            "Cannot change sandbox policy on this thread: invalid value",
            "Session token expired while updating thread",
            "Thread is missing required parameter 'model'",
            "Thread rollout is missing field 'model'",
            "Thread missing sandbox",
            "Thread 'thr_123' is missing required parameter 'model'",
            "Thread is missing: required parameter 'model'",
            "Thread closed the connection",
            "Thread corrupted request payload",
            "Thread invalid parameter",
            "Model for this thread is invalid.",
            "Reasoning effort for this thread is unknown.",
            "Parameter 'model' on this thread is missing.",
            "Model for this thread not found",
            "Approval policy on this thread does not exist",
            "config.thread is invalid",
            "Invalid thread: unsupported reasoning effort",
            "Invalid thread: unsupported_model",
            "Invalid thread 'model' parameter",
            "Invalid thread v2 parameter",
            "Failed to resume: thread is missing required parameter 'model'",
            "Missing thread ID in request parameters",
            "Missing thread ID",
            "Thread ID is missing",
            "Thread ID is missing in request parameters",
            "Thread ID not found in request parameters",
            "Invalid thread rollout configuration: unsupported encoding",
            "Invalid thread rollout: unsupported encoding",
            "Invalid thread rollout, unsupported encoding",
            "Invalid thread ID in request parameters",
            "Invalid thread ID parameter: expected uuid",
            "Invalid thread ID format",
            "Invalid thread ID supplied",
            "Invalid thread, unsupported model",
            "no rollout found for thread id in request parameters",
            "no rollout found for thread id configuration: unsupported encoding",
            "no rollout found for thread configuration",
            "thread_not_found policy is invalid",
            "Invalid thread.model: expected a string",
            "Invalid thread.model",
            "Invalid thread.0: expected object",
            "Invalid thread.id: expected uuid",
            "Invalid thread.config.reasoningEffort",
            "Invalid thread_id.format: expected uuid",
            "Invalid thread id.format",
            "Invalid thread rollout.encoding: unsupported",
            "Invalid thread.rollout: unsupported encoding",
            "Unknown thread.sandbox: invalid value",
            "Invalid thread[0].model: expected a string",
            "Invalid thread/model: expected a string",
            "Invalid thread::model: expected a string",
            "Invalid thread v2.model",
            "Invalid thread 0.model: expected string",
            "Invalid thread_not_found.policy: expected bool",
            "config.thread_not_found",
            "schema.invalid thread",
            "non-invalid thread",
            "Thread not found.model: expected string",
            "Thread not found::model",
            "Thread ID not found: missing required field 'model'",
            "Thread rollout not found: unsupported encoding",
            "Thread is invalid.model",
            "Thread is missing.model",
            "no rollout found for thread.model",
            "no rollout found for thread id.format",
            "no rollout found for thread id foo.bar",
            "(invalid thread) parameter",
            "(invalid thread).model",
        )
        for msg in non_thread_params:
            with self.subTest(non_thread=msg):
                self.assertIsNone(_THREAD_FAULT_RE.search(msg.lower()))

        real_thread_faults = (
            "thread not found",
            "thread not found.",
            "thread not found: dead-rpc-thread",
            "thread not found: dead-rpc-thread PRIVATE_RAW",
            "thread 'dead-rpc-thread' not found",
            "thread thr_123 does not exist",
            "thread does not exist: dead-rpc-thread",
            "invalid thread",
            "invalid thread.",
            "invalid thread. Please start a new conversation.",
            "invalid thread: thr_123",
            "unknown thread 'thr_123'",
            "unknown thread: 'thr_123'",
            "invalid thread id",
            "invalid thread id: thr_123",
            "unknown thread id 'thr_123'",
            "corrupt thread rollout",
            "missing thread rollout",
            "unknown thread",
            "no such thread",
            "thread has expired",
            "thread is closed",
            "thread rollout is corrupted",
            "thread rollout is missing",
            "thread is missing",
            "thread is missing.",
            "thread 'thr_123' is invalid",
            "failed to resume: thread not found",
            "resume failed: the thread has expired",
            "cannot resume (thread 'thr_123' does not exist)",
            "cannot resume (thread 'thr_123' does not exist).",
            "cannot resume (thread expired): start a new one",
            "rpc error: saved thread rollout is corrupted",
            "failed because thread thr_123 was not found",
            "no rollout found for thread id",
            "no rollout found for thread id 0195a3c4-7f12-7000-8000-000000000001",
            "no rollout found for thread id 0195a3c4-7f12-7000-8000-000000000001.",
            "no rollout found for thread id healthy-thread-b",
            "failed to resume: no rollout found for thread id 0195a3c4-7f12-7000-8000-000000000001",
            "rollout not found for thread id 0195a3c4-7f12-7000-8000-000000000001",
            "no rollout found for thread 'thr_123'",
            "thread_not_found",
            "thread_not_found: dead-rpc-thread",
        )
        for msg in real_thread_faults:
            with self.subTest(thread_fault=msg):
                self.assertIsNotNone(_THREAD_FAULT_RE.search(msg.lower()))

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

    def test_collab_agent_orchestration_and_other_tools_guardrail_regression(self):
        class FakeClock:
            def __init__(self, start=1000.0):
                self.t = float(start)

            def __call__(self):
                return self.t

            def advance(self, seconds):
                self.t += float(seconds)
                return self.t

        def make_harness(audience):
            clock = FakeClock()
            guard = TurnGuardrail(clock=clock, enabled=True)
            if audience is None:
                summary = None
                work_steps = None
            else:
                summary = Summary(workspace=Path.cwd(), audience=audience, guest=(audience == "guest"), tagged=True)
                work_steps = lambda: summary.steps

            def dispatch(ev):
                guard.on_event(ev)
                if ev.get("kind") == "usage":
                    usage = ev["usage"]
                    pct = calibrated_context_pct(usage.get("used"), usage.get("size"))
                    if pct is not None:
                        guard.on_usage(pct)
                if summary is not None:
                    summary.consume(ev)

            codex = CodexSession(Path.cwd(), dispatch, work_steps=work_steps)
            codex.thought = None
            dispatch({"kind": "turn.started"})
            return codex, guard, summary, clock

        # 1. 6+ distinct collabAgentToolCall calls in private, coarse, guest, and steps=None modes.
        for audience in ("private", "coarse", "guest", None):
            with self.subTest(phase="distinct_collab", audience=audience):
                codex, guard, _summary, _clock = make_harness(audience)
                long_prefix = "common instruction prefix " * 15
                calls = [
                    ("c1", "spawnAgent", {"prompt": long_prefix + "worker A"}, {"receiverThreadIds": ["thr-a"], "agentsStates": {"thr-a": {"status": "running"}}}),
                    ("c2", "spawnAgent", {"prompt": long_prefix + "worker B"}, {"receiverThreadIds": ["thr-b"], "agentsStates": {"thr-b": {"status": "running"}}}),
                    ("c3", "spawnAgent", {"prompt": long_prefix + "worker C", "model": "gpt-5.4"}, {"receiverThreadIds": ["thr-c"]}),
                    ("c4", "sendInput", {"receiverThreadIds": ["thr-a"], "message": "step 1"}, {}),
                    ("c5", "sendInput", {"receiverThreadIds": ["thr-a"], "message": "step 2"}, {}),
                    ("c6", "resumeAgent", {"receiverThreadIds": ["thr-b"]}, {}),
                    ("c7", "closeAgent", {"receiverThreadIds": ["thr-a"]}, {"agentsStates": {"thr-a": {"status": "closed"}}}),
                ]
                for ident, tool, start_fields, end_fields in calls:
                    codex.item(False, {"id": ident, "type": "collabAgentToolCall", "tool": tool, **start_fields})
                    # Omit start prompt on completion to exercise _item_guardrail_fields merge + completion overrides.
                    codex.item(True, {"id": ident, "type": "collabAgentToolCall", "tool": tool, "status": "completed", **end_fields})
                self.assertIsNone(guard.triggered_reason)
                self.assertEqual(guard._tool_calls_completed, len(calls))

        # 2. 10+ consecutive ok wait/poll calls on identical receiverThreadIds never trip; state change resets B1.
        for tool in ("wait", "waitAgent", "wait_agent", "waitAgents", "poll", "status", "getStatus"):
            for audience in ("coarse", "guest", "private"):
                with self.subTest(phase="wait_polls", tool=tool, audience=audience):
                    codex, guard, _summary, clock = make_harness(audience)
                    for i in range(12):
                        item = {
                            "id": f"w-{i}", "type": "collabAgentToolCall", "tool": tool,
                            "receiverThreadIds": ["thr-b", "thr-a"],
                            "agentsStates": {"thr-a": {"status": "running"}, "thr-b": {"status": "running"}},
                        }
                        codex.item(False, item)
                        codex.item(True, {**item, "receiverThreadIds": ["thr-a", "thr-b"], "status": "completed"})
                    self.assertIsNone(guard.triggered_reason)
                    self.assertEqual(guard._tool_repeat_count, 0)
                    guard.on_usage(91)
                    guard.on_usage(91)
                    clock.advance(45)
                    codex.item(False, {"id": "w-final", "type": "collabAgentToolCall", "tool": tool, "receiverThreadIds": ["thr-a", "thr-b"]})
                    codex.item(True, {
                        "id": "w-final", "type": "collabAgentToolCall", "tool": tool,
                        "receiverThreadIds": ["thr-a", "thr-b"],
                        "agentsStates": {"thr-a": {"status": "completed"}, "thr-b": {"status": "running"}},
                        "status": "completed",
                    })
                    self.assertEqual(guard._high_ctx_cycles, 0)
                    self.assertIsNone(guard._pinned_ctx_since)
                    self.assertEqual(guard._last_distinct_ok_at, 1045.0)

        # 3. 5 consecutive identical failing wait or spawnAgent calls still trip watchdog_loop.
        for tool in ("wait", "spawnAgent"):
            with self.subTest(phase="failed_loop", tool=tool):
                codex, guard, _summary, _clock = make_harness("coarse")
                for i in range(5):
                    codex.item(False, {"id": f"f-{i}", "type": "collabAgentToolCall", "tool": tool, "receiverThreadIds": ["thr-a"]})
                    codex.item(True, {"id": f"f-{i}", "type": "collabAgentToolCall", "tool": tool, "receiverThreadIds": ["thr-a"], "status": "failed"})
                self.assertEqual(guard.triggered_reason, "watchdog_loop")

        # 4. Distinct mcpToolCall / dynamicToolCall / imageGeneration in coarse & guest never collide; identical failing mcp trips.
        for audience in ("coarse", "guest"):
            with self.subTest(phase="other_tools", audience=audience):
                codex, guard, _summary, _clock = make_harness(audience)
                long_q = "query " * 60
                for i in range(6):
                    mcp = {"id": f"m-{i}", "type": "mcpToolCall", "server": "notion", "tool": "search", "arguments": {"query": long_q + str(i)}}
                    codex.item(False, mcp)
                    codex.item(True, {**mcp, "status": "completed"})
                dyn = {"id": "dyn-1", "type": "dynamicToolCall", "tool": "node_repl", "arguments": {"code": "1+1"}}
                codex.item(False, dyn)
                codex.item(True, {**dyn, "status": "completed"})
                img = {"id": "img-1", "type": "imageGeneration", "prompt": "diagram", "savedPath": "out.png"}
                codex.item(False, img)
                codex.item(True, {**img, "status": "completed"})
                self.assertIsNone(guard.triggered_reason)

                for i in range(5):
                    bad = {"id": f"mb-{i}", "type": "mcpToolCall", "server": "notion", "tool": "search", "arguments": {"query": "same"}}
                    codex.item(False, bad)
                    codex.item(True, {**bad, "status": "failed"})
                self.assertEqual(guard.triggered_reason, "watchdog_loop")

        # 5. Active in-flight Codex wait suppresses B1/B1b during turn notifications; normal B1 still trips after completion.
        codex, guard, _summary, clock = make_harness("coarse")
        codex.operation = "prompt"
        codex.session_id = "thr-root"
        codex.turn_id = "turn-1"
        codex.terminal = Mock(done=Mock(return_value=False))
        codex.notify("item/started", {
            "threadId": "thr-root", "turnId": "turn-1",
            "item": {"id": "w-inflight", "type": "collabAgentToolCall", "tool": "waitAgent", "receiverThreadIds": ["thr-a"]},
        })
        for _ in range(4):
            codex.notify("thread/tokenUsage/updated", {
                "threadId": "thr-root", "turnId": "turn-1",
                "tokenUsage": {"last": {"totalTokens": 91}, "modelContextWindow": 100},
            })
        clock.advance(240)
        self.assertIsNone(guard.check())
        self.assertIsNone(guard.evaluate_post_triage())
        codex.notify("item/completed", {
            "threadId": "thr-root", "turnId": "turn-1",
            "item": {
                "id": "w-inflight", "type": "collabAgentToolCall", "tool": "waitAgent",
                "receiverThreadIds": ["thr-a"], "agentsStates": {"thr-a": {"status": "completed"}}, "status": "completed",
            },
        })
        self.assertIsNone(guard.triggered_reason)
        for _ in range(3):
            codex.notify("thread/tokenUsage/updated", {
                "threadId": "thr-root", "turnId": "turn-1",
                "tokenUsage": {"last": {"totalTokens": 91}, "modelContextWindow": 100},
            })
        self.assertEqual(guard.triggered_reason, "watchdog_loop")

        # 6. P2 (#2222/#2226): non-completed collab_wait completions fail-close, keep B1 state intact, and trip at 5.
        def make_wait_guard_harness():
            emitted_ev = []
            clock_w = FakeClock()
            guard_w = TurnGuardrail(clock=clock_w, enabled=True)

            def dispatch_w(ev):
                emitted_ev.append(ev)
                guard_w.on_event(ev)

            codex_w = CodexSession(Path.cwd(), dispatch_w)
            codex_w.thought = None
            dispatch_w({"kind": "turn.started"})
            return codex_w, guard_w, clock_w, emitted_ev

        non_completed_wait_cases = [
            ("interrupted", {"tool": "wait", "status": "interrupted"}),
            ("timedOut", {"tool": "wait", "status": "timedOut"}),
            ("status_none", {"tool": "wait", "status": None}),
            ("status_empty", {"tool": "wait", "status": ""}),
            ("status_omitted", {"tool": "wait"}),
            ("status_completed_success_false", {"tool": "wait", "status": "completed", "success": False}),
            ("start_only_tool_timedOut", {"status": "timedOut"}),
            ("start_only_tool_status_omitted", {}),
        ]
        for case_name, completed_fields in non_completed_wait_cases:
            with self.subTest(phase="non_completed_wait", case=case_name):
                # 6a. First occurrence preserves B1 cycles/timers and 5 consecutive occurrences trip B2.
                codex_b, guard_b, clock_b, emitted_ev = make_wait_guard_harness()
                guard_b.on_usage(91)
                guard_b.on_usage(91)
                self.assertEqual(guard_b._high_ctx_cycles, 2)
                pinned_at = guard_b._pinned_ctx_since
                initial_ok_at = guard_b._last_distinct_ok_at
                self.assertIsNotNone(pinned_at)
                clock_b.advance(10)

                for i in range(4):
                    codex_b.item(False, {"id": f"bad-{i}", "type": "collabAgentToolCall", "tool": "wait", "receiverThreadIds": ["thr-a"]})
                    started = [e for e in emitted_ev if e["kind"] == "tool.started" and e["id"] == f"bad-{i}"][-1]
                    self.assertEqual(started.get("_guardrail_tag"), "collab_wait")
                    codex_b.item(True, {
                        "id": f"bad-{i}", "type": "collabAgentToolCall",
                        "receiverThreadIds": ["thr-a"], **completed_fields,
                    })
                    finished = [e for e in emitted_ev if e["kind"] == "tool.finished" and e["id"] == f"bad-{i}"][-1]
                    self.assertEqual(finished.get("_guardrail_tag"), "collab")
                    self.assertIs(finished["ok"], False)
                    self.assertEqual(guard_b._high_ctx_cycles, 2)
                    self.assertEqual(guard_b._pinned_ctx_since, pinned_at)
                    self.assertEqual(guard_b._last_distinct_ok_at, initial_ok_at)
                    self.assertIsNone(guard_b.triggered_reason)

                self.assertEqual(guard_b._tool_repeat_count, 4)
                codex_b.item(False, {"id": "bad-4", "type": "collabAgentToolCall", "tool": "wait", "receiverThreadIds": ["thr-a"]})
                codex_b.item(True, {
                    "id": "bad-4", "type": "collabAgentToolCall",
                    "receiverThreadIds": ["thr-a"], **completed_fields,
                })
                self.assertEqual(guard_b.triggered_reason, "watchdog_loop")

                # 6b. After a single non-completed wait, advancing past 180s still trips B1b check().
                codex_b1, guard_b1, clock_b1, emitted_b1 = make_wait_guard_harness()
                guard_b1.on_usage(91)
                guard_b1.on_usage(91)
                pinned_b1 = guard_b1._pinned_ctx_since
                ok_at_b1 = guard_b1._last_distinct_ok_at
                clock_b1.advance(10)
                codex_b1.item(False, {"id": "bad-single", "type": "collabAgentToolCall", "tool": "wait", "receiverThreadIds": ["thr-a"]})
                codex_b1.item(True, {
                    "id": "bad-single", "type": "collabAgentToolCall",
                    "receiverThreadIds": ["thr-a"], **completed_fields,
                })
                finished_single = [e for e in emitted_b1 if e["kind"] == "tool.finished" and e["id"] == "bad-single"][-1]
                self.assertIs(finished_single["ok"], False)
                self.assertEqual(finished_single.get("_guardrail_tag"), "collab")
                self.assertEqual(guard_b1._high_ctx_cycles, 2)
                self.assertEqual(guard_b1._pinned_ctx_since, pinned_b1)
                self.assertEqual(guard_b1._last_distinct_ok_at, ok_at_b1)
                self.assertIsNone(guard_b1.triggered_reason)
                clock_b1.advance(181)
                self.assertEqual(guard_b1.check(), "watchdog_loop")
                self.assertEqual(guard_b1.triggered_reason, "watchdog_loop")

        # 6c. Non-wait collabAgentToolCall retains existing completion status when status is omitted.
        with self.subTest(phase="non_wait_omitted_status_unchanged"):
            codex_nw, _guard_nw, _clock_nw, emitted_nw = make_wait_guard_harness()
            codex_nw.item(False, {"id": "nw-1", "type": "collabAgentToolCall", "tool": "spawnAgent", "receiverThreadIds": ["thr-a"]})
            codex_nw.item(True, {"id": "nw-1", "type": "collabAgentToolCall", "tool": "spawnAgent", "receiverThreadIds": ["thr-a"]})
            finished_nw = [e for e in emitted_nw if e["kind"] == "tool.finished" and e["id"] == "nw-1"][-1]
            self.assertIs(finished_nw["ok"], True)
            self.assertEqual(finished_nw.get("_guardrail_tag"), "collab")
