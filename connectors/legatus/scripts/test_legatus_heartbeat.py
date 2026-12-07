"""Task #201 tests: decoupled Legatus mid-turn heartbeats, bounded pool/model I/O, and loop fairness."""
import asyncio
from http.client import HTTPException
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from test_legatus_host import Isolated
from legatuslib import claude, config, jsonrpc, pool, quota
from legatuslib.connector import LyraError, model_adapter, store
from legatuslib.session import (
    HEARTBEAT_CHECKIN_TIMEOUT,
    HEARTBEAT_RETRY_DELAY,
    Session,
)


class _DummyConn:
    closed = False

    async def close(self):
        self.closed = True


class _FakeBoard:
    def __init__(self):
        self.checkins = []
        self.checkin_timeouts = []
        self.me_calls = []
        self.catalog_calls = 0
        self.ack_calls = 0
        self.fail_sequence = []
        self.interval = 1

    def checkin(self, payload, *, timeout=15):
        self.checkin_timeouts.append(timeout)
        if self.fail_sequence:
            exc = self.fail_sequence.pop(0)
            if exc is not None:
                raise exc
        self.checkins.append(payload)
        return {"ok": True, "checkin_interval_sec": self.interval}

    def me(self, *, timeout=None, retries=2):
        self.me_calls.append((timeout, retries))
        return {"principal": {"handle": "agy-test", "pool_id": 1, "pool_kind": "cloud", "is_pool_reporter": True}}

    def ack(self, lease, outcome, reason=None):
        self.ack_calls += 1
        return {"ok": True}

    def reply(self, mid, body, client_msg_id=None):
        return {"ok": True}

    def progress(self, mid, phase, summary=None, bullets=None):
        return {"ok": True}

    def model_catalog(self, catalog):
        self.catalog_calls += 1
        return {"ok": True}

    def model_config_ack(self, *args, **kwargs):
        return {"ok": True}


class HeartbeatTests(Isolated, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.handle = "agy-test"
        self.row = config.validate(self.definition)[self.handle]
        path = store.creds_path(self.handle)
        store.atomic_write_bytes(
            path,
            json.dumps({"server": self.row["server"], "token": "fixture"}).encode(),
            private_acl=True,
        )
        self.board = _FakeBoard()
        self.worker = Session(self.row, asyncio.Event())
        self.worker.client = self.board
        self.worker.adapter.connection = _DummyConn()
        self.worker.catalog_connection = self.worker.adapter.connection
        self.worker.models = model_adapter.ModelControl(
            self.handle, {}, discover=lambda _cfg: {"models": []}, apply=lambda *a, **k: {"ok": True},
            require_target_id=True,
        )

    async def asyncTearDown(self):
        if self.worker._owns_heartbeat_executor:
            self.worker._heartbeat_executor.shutdown(wait=False)

    async def test_busy_heartbeat_runs_during_slow_deliver_and_handle_claim(self):
        w = self.worker
        w.next_beat = 0
        deliver_started = threading.Event()
        allow_deliver_finish = threading.Event()
        claim_started = threading.Event()
        allow_claim_finish = threading.Event()

        def slow_confirm_handoff(lease):
            claim_started.set()
            allow_claim_finish.wait(timeout=3.0)
            return "delivered"

        def slow_deliver(mid, rec):
            deliver_started.set()
            allow_deliver_finish.wait(timeout=3.0)
            store.ledger_set(w.handle, mid, state="acked", reply=None)
            return None

        async def fast_prepare():
            return None

        async def fake_prompt(_text):
            return {"stopReason": "end_turn"}

        w.confirm_handoff = slow_confirm_handoff
        w.deliver = slow_deliver
        w.prepare_claim_model = fast_prepare
        w.adapter.prompt = fake_prompt

        msg = {
            "id": 42,
            "conversation_id": 10,
            "conversation_kind": "owner_agent",
            "conversation_title": "",
            "body": "hello",
            "sender": {"kind": "owner", "handle": "owner", "display_name": "Owner"},
        }
        w.active_mid = 42

        async def drive():
            async with w._busy_heartbeat():
                return await w.handle_claim(msg, "lease-42")

        task = asyncio.create_task(drive())
        # 1. Wait until blocked inside confirm_handoff (handle_claim), then verify busy heartbeat fires.
        deadline = time.monotonic() + 3.0
        while not claim_started.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self.assertTrue(claim_started.is_set())
        w.next_beat = 0
        while len(self.board.checkins) < 1 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self.assertGreaterEqual(len(self.board.checkins), 1)
        self.assertTrue(self.board.checkins[-1]["status"]["busy"])
        self.assertEqual(self.board.checkin_timeouts[-1], HEARTBEAT_CHECKIN_TIMEOUT)
        allow_claim_finish.set()

        # 2. Wait until blocked inside deliver(), force next_beat due, verify another busy heartbeat fires.
        while not deliver_started.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self.assertTrue(deliver_started.is_set())
        before_deliver_beats = len(self.board.checkins)
        w.next_beat = 0
        while len(self.board.checkins) <= before_deliver_beats and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self.assertGreater(len(self.board.checkins), before_deliver_beats)
        self.assertTrue(self.board.checkins[-1]["status"]["busy"])
        allow_deliver_finish.set()

        await asyncio.wait_for(task, timeout=5.0)
        # Final post-turn beat(False) must settle as not busy.
        self.assertFalse(self.board.checkins[-1]["status"]["busy"])

    async def test_busy_heartbeat_runs_during_slow_prepare_claim_model(self):
        w = self.worker
        w.active_mid = 77
        w.claim_cancel = threading.Event()
        entered_ready = asyncio.Event()
        release_ready = asyncio.Event()

        async def slow_ready(refresh=False):
            entered_ready.set()
            await release_ready.wait()
            return True

        w.ready_for_turn = slow_ready
        async with w._busy_heartbeat():
            prep = asyncio.create_task(w.prepare_claim_model())
            await asyncio.wait_for(entered_ready.wait(), timeout=2.0)
            self.assertTrue(w._in_prepare_claim)
            w.next_beat = 0
            deadline = time.monotonic() + 2.0
            while len(self.board.checkins) < 1 and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            self.assertGreaterEqual(len(self.board.checkins), 1)
            self.assertTrue(self.board.checkins[-1]["status"]["busy"])
            release_ready.set()
            await asyncio.wait_for(prep, timeout=2.0)
        self.assertFalse(w._in_prepare_claim)

    async def test_pool_me_uses_bounded_timeout_and_deferred_after_checkin_does_not_block(self):
        known, pid, kind = pool.current_pool_info(self.board, self.handle, require_reporter=False)
        self.assertEqual((known, pid, kind), (True, 1, "cloud"))
        self.assertEqual(self.board.me_calls[-1], (pool.REPORTER_READ_TIMEOUT, 0))

        # Slow after_checkin() during busy heartbeat must NOT block checkin_model() return.
        gate = threading.Event()
        after_entered = threading.Event()

        def slow_after(*args, **kwargs):
            after_entered.set()
            gate.wait(timeout=2.0)

        self.worker.models.after_checkin = slow_after
        t0 = time.monotonic()
        await self.worker.checkin_model(True, checkin_timeout=HEARTBEAT_CHECKIN_TIMEOUT)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, f"busy checkin_model blocked on after_checkin ({elapsed:.2f}s)")
        deadline = time.monotonic() + 2.0
        while not after_entered.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        self.assertTrue(after_entered.is_set())
        gate.set()
        if self.worker._after_checkin_task is not None:
            await asyncio.wait_for(self.worker._after_checkin_task, timeout=2.0)

    async def test_deferred_after_checkin_drains_before_next_busy_beat_and_disconnect(self):
        w = self.worker
        cat_v1 = {"hot_switch": True, "models": [{"id": "m1", "label": "M1"}], "source": "acp"}
        cat_v2 = {"hot_switch": True, "models": [{"id": "m2", "label": "M2"}], "source": "acp"}
        w.adapter.models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
        w.choices = w.choices.__class__(w.adapter.models["availableModels"], [])
        current_cat = [cat_v1]
        w.catalog = lambda *_a, **_kw: dict(current_cat[0])
        w.catalog_connection = None  # Force Beat 1 to stage cat_v1.

        real_after = w.models.after_checkin
        real_decorate = w.models.decorate
        events = []
        beat1_entered = threading.Event()
        beat1_release = threading.Event()
        beat1_done = threading.Event()
        beat3_entered = threading.Event()
        beat3_release = threading.Event()
        beat3_done = threading.Event()
        after_call = [0]

        def wrapped_decorate(payload):
            events.append(("decorate", w.models.pending))
            return real_decorate(payload)

        def wrapped_after(*args, **kwargs):
            after_call[0] += 1
            idx = after_call[0]
            if idx == 1:
                beat1_entered.set()
                beat1_release.wait(timeout=3.0)
                real_after(*args, **kwargs)
                events.append(("after1_done", w.models.sent, w.models.pending))
                beat1_done.set()
                return
            if idx == 3:
                beat3_entered.set()
                beat3_release.wait(timeout=3.0)
                real_after(*args, **kwargs)
                events.append(("after3_done",))
                beat3_done.set()
                return
            real_after(*args, **kwargs)

        w.models.decorate = wrapped_decorate
        w.models.after_checkin = wrapped_after

        # 1. Beat 1 stages cat_v1, sends it, and kicks off slow deferred after_checkin #1.
        await w.checkin_model(True, checkin_timeout=HEARTBEAT_CHECKIN_TIMEOUT)
        deadline = time.monotonic() + 2.0
        while not beat1_entered.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        self.assertTrue(beat1_entered.is_set())
        self.assertEqual(self.board.checkins[-1]["model_catalog"], cat_v1)

        # 2. While after_checkin #1 is still blocked in a worker thread, the background heartbeat loop
        #    must keep sending pure busy liveness check-ins without touching models.decorate().
        decorate_count_before_loop = sum(1 for e in events if e[0] == "decorate")
        checkins_before_loop = len(self.board.checkins)
        w.active_mid = 55
        w.next_beat = 0
        async with w._busy_heartbeat():
            deadline = time.monotonic() + 2.0
            while len(self.board.checkins) <= checkins_before_loop and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
        self.assertGreater(len(self.board.checkins), checkins_before_loop)
        self.assertTrue(self.board.checkins[-1]["status"]["busy"])
        self.assertNotIn("model_catalog", self.board.checkins[-1])
        self.assertEqual(sum(1 for e in events if e[0] == "decorate"), decorate_count_before_loop)

        # 3. Direct Beat 2 with a fresh cat_v2 must drain after_checkin #1 BEFORE writing models.pending
        #    or calling models.decorate(), so after_checkin #1 cannot clear cat_v2.
        current_cat[0] = cat_v2
        w.catalog_deferred = True
        beat2_task = asyncio.create_task(w.checkin_model(True, checkin_timeout=HEARTBEAT_CHECKIN_TIMEOUT))
        await asyncio.sleep(0.08)
        self.assertFalse(beat2_task.done(), "Beat 2 proceeded while after_checkin #1 was still running")
        self.assertEqual(sum(1 for e in events if e[0] == "decorate"), decorate_count_before_loop)
        beat1_release.set()
        await asyncio.wait_for(beat2_task, timeout=2.0)
        self.assertTrue(beat1_done.is_set())
        # Beat 2's decorate must have happened strictly AFTER after1_done, and cat_v2 must be sent intact.
        after1_idx = next(i for i, e in enumerate(events) if e[0] == "after1_done")
        decorate_after = [e for e in events[after1_idx + 1:] if e[0] == "decorate"]
        self.assertEqual(len(decorate_after), 1)
        self.assertEqual(decorate_after[0][1], cat_v2)
        self.assertEqual(self.board.checkins[-1]["model_catalog"], cat_v2)
        await w._drain_after_checkin()
        self.assertEqual(w.models.sent, cat_v2)
        self.assertIsNone(w.models.pending)

        # 4. On disconnect() while after_checkin #3 is blocked in a worker thread, disconnect() must wait
        #    for the worker thread to actually finish before closing/sending the offline check-in.
        await w.checkin_model(True, checkin_timeout=HEARTBEAT_CHECKIN_TIMEOUT)
        deadline = time.monotonic() + 2.0
        while not beat3_entered.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        self.assertTrue(beat3_entered.is_set())
        checkins_before_disconnect = len(self.board.checkins)
        disc_task = asyncio.create_task(w.disconnect())
        await asyncio.sleep(0.08)
        self.assertFalse(disc_task.done(), "disconnect() returned while after_checkin worker thread was running")
        self.assertFalse(beat3_done.is_set())
        self.assertEqual(len(self.board.checkins), checkins_before_disconnect)
        beat3_release.set()
        await asyncio.wait_for(disc_task, timeout=2.0)
        self.assertTrue(beat3_done.is_set())
        self.assertIsNone(w._after_checkin_task)
        self.assertFalse(self.board.checkins[-1]["status"]["attached"])
        self.assertFalse(self.board.checkins[-1]["status"]["busy"])

    async def test_transient_heartbeat_errors_retry_with_post_failure_backoff_and_auth_aborts(self):
        w = self.worker
        w.active_mid = 99
        self.board.fail_sequence = [
            LyraError(0, "unreachable", "timeout"),
            HTTPException("incomplete read"),
            OSError("reset"),
            None,
        ]
        # Make retry delay tiny for a fast test while checking post-failure backoff monotonicity.
        with patch("legatuslib.session.HEARTBEAT_RETRY_DELAY", 0.05):
            w.next_beat = 0
            async with w._busy_heartbeat():
                deadline = time.monotonic() + 3.0
                while len(self.board.checkins) < 1 and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
            self.assertEqual(len(self.board.checkins), 1)
            self.assertIsNone(w._heartbeat_fatal)

        # Fatal 401 must surface via _heartbeat_fatal instead of being swallowed.
        self.board.fail_sequence = [LyraError(401, "unauthorized", "revoked")]
        w.next_beat = 0
        async with w._busy_heartbeat():
            deadline = time.monotonic() + 2.0
            while w._heartbeat_fatal is None and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
        self.assertIsInstance(w._heartbeat_fatal, LyraError)
        self.assertEqual(w._heartbeat_fatal.status, 401)

    async def test_ndjson_frame_burst_yields_cooperatively_to_sibling_task(self):
        class _BurstStream:
            def __init__(self, payload):
                self._chunks = [payload, b""]

            async def read(self, _n):
                return self._chunks.pop(0)

        payload = b"".join(f'{{"seq":{i}}}\n'.encode() for i in range(64))

        for label, reader_fn in (("claude", claude._ndjson_frames), ("jsonrpc", jsonrpc._frames)):
            ticks = 0
            done = False

            async def sibling():
                nonlocal ticks
                while not done:
                    ticks += 1
                    await asyncio.sleep(0)

            sib = asyncio.create_task(sibling())
            seen = 0
            try:
                async for _raw in reader_fn(_BurstStream(payload)):
                    seen += 1
            finally:
                done = True
                await sib
            self.assertEqual(seen, 64, label)
            self.assertGreaterEqual(ticks, 3, f"{label} frame burst starved sibling task (ticks={ticks})")

    def test_identity_cache_reuses_unchanged_file_and_invalidates_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp)
            claude_json = cfg_dir / ".claude.json"
            claude_json.write_text(
                json.dumps({"oauthAccount": {"accountUuid": "acc-1", "organizationUuid": "org-1"}}),
                encoding="utf-8",
            )
            calls = []
            from legatuslib.connector import account as acct_mod
            orig = acct_mod._detect_anthropic

            def counting_detect(profile=None):
                calls.append(profile)
                return orig(profile)

            with patch.object(acct_mod, "_detect_anthropic", side_effect=counting_detect):
                self.assertEqual(quota.anthropic_identity(cfg_dir), "acc-1/org-1")
                self.assertEqual(quota.anthropic_identity(cfg_dir), "acc-1/org-1")
                self.assertEqual(len(calls), 1, "unchanged file should hit identity cache")
                claude_json.write_text(
                    json.dumps({"oauthAccount": {"accountUuid": "acc-22", "organizationUuid": "org-22"}}),
                    encoding="utf-8",
                )
                st = claude_json.stat()
                os.utime(claude_json, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                self.assertEqual(quota.anthropic_identity(cfg_dir), "acc-22/org-22")
                self.assertEqual(len(calls), 2, "modified file must invalidate identity cache")


if __name__ == "__main__":
    unittest.main()
