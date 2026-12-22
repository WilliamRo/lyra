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
from legatuslib import canary, claude, config, jsonrpc, pool, quota
from legatuslib.connector import LyraError, model_adapter, store
from legatuslib.models import ModelChoices
from legatuslib.session import (
    BOARD_RETRY_DELAYS,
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
        self.token = "fixture"
        self.base = ""
        self.checkins = []
        self.checkin_timeouts = []
        self.me_calls = []
        self.me_fail_sequence = []
        self.claim_calls = 0
        self.claim_fail_sequence = []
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

    def claim(self, wait=20, limit=1, coalesce_conv=False):
        self.claim_calls += 1
        if self.claim_fail_sequence:
            exc = self.claim_fail_sequence.pop(0)
            if exc is not None:
                raise exc
        return {}

    def me(self, *, timeout=None, retries=2):
        self.me_calls.append((timeout, retries))
        if self.me_fail_sequence:
            exc = self.me_fail_sequence.pop(0)
            if exc is not None:
                raise exc
        return {"principal": {"id": 1, "handle": "agy-test", "pool_id": 1, "pool_kind": "cloud", "is_pool_reporter": True}}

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
        self.board.base = self.row["server"]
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

    def _record_run_delays(self, w, *, max_sleeps=20):
        board_delays = []
        crash_delays = []

        async def rec_board(failures):
            if w.stop.is_set():
                return False
            board_delays.append(BOARD_RETRY_DELAYS[min(failures, len(BOARD_RETRY_DELAYS) - 1)])
            if len(board_delays) + len(crash_delays) >= max_sleeps:
                w.stop.set()
                return False
            return True

        async def rec_crash(failures, wake=None):
            if (wake or w.stop).is_set():
                return False
            crash_delays.append((1, 2, 4, 30)[min(failures, 3)])
            if len(board_delays) + len(crash_delays) >= max_sleeps:
                w.stop.set()
                return False
            return True

        return (
            board_delays,
            crash_delays,
            patch.object(w, "board_retry_delay", side_effect=rec_board),
            patch.object(w, "retry_delay", side_effect=rec_crash),
        )

    async def test_t1_idle_transient_blips_do_not_latch_backoff(self):
        w = self.worker
        self.board.interval = 60  # keep ready_for_turn idle between claims
        blips = [
            LyraError(0, "unreachable", "timeout"),
            LyraError(503, "unavailable", "bad gateway"),
            LyraError(429, "rate_limited", "slow down"),
            LyraError(408, "timeout", "request timeout"),
        ]
        # Alternate: idle checkin fails -> retry checkin ok -> claim ok (idle) -> next blip via claim.
        self.board.fail_sequence = [blips[0], None, None]
        self.board.claim_fail_sequence = [
            None,       # healthy cycle 1
            blips[1],   # blip 2
            None,       # healthy cycle 2
            blips[2],   # blip 3
            None,       # healthy cycle 3
            blips[3],   # blip 4
        ]
        orig_claim = self.board.claim
        healthy_claims = [0]

        def tracked_claim(*a, **kw):
            res = orig_claim(*a, **kw)
            healthy_claims[0] += 1
            if healthy_claims[0] >= 4:
                w.stop.set()
            return res

        self.board.claim = tracked_claim
        board_delays, crash_delays, p_board, p_crash = self._record_run_delays(w)
        with p_board, p_crash:
            await asyncio.wait_for(w.run(), timeout=3.0)
        self.assertEqual(board_delays, [1, 1, 1, 1])
        self.assertEqual(crash_delays, [])

    async def test_t2_consecutive_transient_board_errors_cap_at_5s(self):
        w = self.worker
        self.board.fail_sequence = [
            LyraError(0, "unreachable", "drop 1"),
            LyraError(502, "bad_gateway", "drop 2"),
            LyraError(503, "unavailable", "drop 3"),
            LyraError(429, "rate_limited", "drop 4"),
            LyraError(504, "gateway_timeout", "drop 5"),
        ]
        orig_claim = self.board.claim

        def stop_on_idle(*a, **kw):
            w.stop.set()
            return orig_claim(*a, **kw)

        self.board.claim = stop_on_idle
        board_delays, crash_delays, p_board, p_crash = self._record_run_delays(w)
        with p_board, p_crash:
            await asyncio.wait_for(w.run(), timeout=3.0)
        self.assertEqual(board_delays, [1, 2, 4, 5, 5])
        self.assertEqual(crash_delays, [])

        # Verify real board_retry_delay passes (1, 2, 4, 5, 5) to asyncio.wait_for.
        seen_timeouts = []

        async def fake_wait_for(coro, timeout=None):
            coro.close()
            seen_timeouts.append(timeout)
            raise asyncio.TimeoutError

        w.stop.clear()
        with patch("legatuslib.session.asyncio.wait_for", side_effect=fake_wait_for):
            for idx in range(5):
                self.assertTrue(await w.board_retry_delay(idx))
        self.assertEqual(seen_timeouts, [1, 2, 4, 5, 5])

    async def test_t3_board_failures_reset_at_connect_top_beat_and_step(self):
        # (a) Reset after connect() returns.
        w = self.worker
        w.adapter.connection = None
        w.catalog_connection = None
        self.board.interval = 60
        self.board.me_fail_sequence = [
            LyraError(503, "unavailable", "down 1"),
            LyraError(503, "unavailable", "down 2"),
            None,
        ]
        self.board.claim_fail_sequence = [LyraError(503, "unavailable", "claim after connect"), None]
        orig_claim = self.board.claim

        def stop_when_idle_a(*a, **kw):
            res = orig_claim(*a, **kw)
            w.stop.set()
            return res

        async def fake_open():
            w.adapter.connection = _DummyConn()
            w.adapter.models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
            w.catalog_connection = None

        self.board.claim = stop_when_idle_a
        board_delays_a, crash_delays_a, p_board_a, p_crash_a = self._record_run_delays(w)
        with patch.object(w, "open_adapter", side_effect=fake_open), p_board_a, p_crash_a:
            await asyncio.wait_for(w.run(), timeout=3.0)
        self.assertEqual(board_delays_a, [1, 2, 1])
        self.assertEqual(crash_delays_a, [])

        # (b) Reset after top-of-loop _beat_idle() returns.
        w2 = Session(self.row, asyncio.Event())
        w2.client = self.board
        w2.adapter.connection = _DummyConn()
        w2.catalog_connection = w2.adapter.connection
        w2.models = self.worker.models
        self.board.me_fail_sequence = []
        self.board.fail_sequence = [
            LyraError(503, "unavailable", "top 1"),
            LyraError(503, "unavailable", "top 2"),
            None,
            None,
        ]
        self.board.claim_fail_sequence = [LyraError(503, "unavailable", "claim after top beat"), None]
        orig_claim2 = _FakeBoard.claim

        def stop_when_idle_b(wait=20, limit=1, coalesce_conv=False):
            res = orig_claim2(self.board, wait=wait, limit=limit, coalesce_conv=coalesce_conv)
            w2.stop.set()
            return res

        self.board.claim = stop_when_idle_b
        board_delays_b, crash_delays_b, p_board_b, p_crash_b = self._record_run_delays(w2)
        with p_board_b, p_crash_b:
            await asyncio.wait_for(w2.run(), timeout=3.0)
        self.assertEqual(board_delays_b, [1, 2, 1])
        self.assertEqual(crash_delays_b, [])

        # (c) Reset after step(once) returns cleanly (idle claim, handled=False) -> next blip starts at 1s.
        w3 = Session(self.row, asyncio.Event())
        w3.client = self.board
        w3.adapter.connection = _DummyConn()
        w3.catalog_connection = w3.adapter.connection
        w3.models = self.worker.models
        self.board.fail_sequence = []
        self.board.claim_fail_sequence = [
            None,
            LyraError(503, "unavailable", "blip after idle step"),
            None,
        ]
        seen_claims_c = [0]

        def claim_c(wait=20, limit=1, coalesce_conv=False):
            seen_claims_c[0] += 1
            res = orig_claim2(self.board, wait=wait, limit=limit, coalesce_conv=coalesce_conv)
            if seen_claims_c[0] >= 3:
                w3.stop.set()
            return res

        self.board.claim = claim_c
        board_delays_c, crash_delays_c, p_board_c, p_crash_c = self._record_run_delays(w3)
        with p_board_c, p_crash_c:
            await asyncio.wait_for(w3.run(), timeout=3.0)
        self.assertEqual(board_delays_c, [1])
        self.assertEqual(crash_delays_c, [])

    async def test_t4_provider_crash_backoff_canary_and_crash_loop_unchanged(self):
        # Part 1: consecutive RpcError / TransportError crashes keep (1, 2, 4, 30), canary failure, disconnect().
        w = self.worker
        self.board.fail_sequence = []
        open_errs = [
            jsonrpc.RpcError(-32000),
            jsonrpc.TransportError("closed 1"),
            jsonrpc.RpcError(-32001),
            jsonrpc.TransportError("closed 2"),
        ]
        disc_calls = [0]
        orig_disc = w.disconnect

        async def track_disc():
            disc_calls[0] += 1
            return await orig_disc()

        async def open_or_fail():
            if open_errs:
                raise open_errs.pop(0)
            w.adapter.connection = _DummyConn()
            w.adapter.models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
            w.catalog_connection = None

        w.adapter.connection = None
        w.catalog_connection = None
        self.board.claim = lambda *a, **kw: (w.stop.set(), {})[1]
        board_delays, crash_delays, p_board, p_crash = self._record_run_delays(w)
        with (
            patch.object(w, "open_adapter", side_effect=open_or_fail),
            patch.object(w, "disconnect", side_effect=track_disc),
            patch.object(canary, "outcome") as mock_canary,
            p_board,
            p_crash,
        ):
            await asyncio.wait_for(w.run(), timeout=3.0)
        self.assertEqual(crash_delays, [1, 2, 4, 30])
        self.assertEqual(board_delays, [])
        self.assertEqual(mock_canary.call_count, 4)
        self.assertTrue(all(call.kwargs.get("failed") is True for call in mock_canary.call_args_list))
        self.assertGreaterEqual(disc_calls[0], 4)

        # Part 2: crash loop where connect() succeeds every time before step() raises -> still 1, 2, 4, 30.
        w2 = Session(self.row, asyncio.Event())
        w2.client = self.board
        w2.adapter.connection = None
        w2.catalog_connection = None
        w2.models = self.worker.models
        self.board.claim_fail_sequence = [
            jsonrpc.TransportError("step crash 1"),
            jsonrpc.RpcError(-32000),
            jsonrpc.TransportError("step crash 3"),
            jsonrpc.RpcError(-32000),
        ]
        orig_claim2 = _FakeBoard.claim
        connect_calls = [0]

        async def open_ok():
            connect_calls[0] += 1
            w2.adapter.connection = _DummyConn()
            w2.adapter.models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
            w2.catalog_connection = None

        def claim_crash(wait=20, limit=1, coalesce_conv=False):
            res = orig_claim2(self.board, wait=wait, limit=limit, coalesce_conv=coalesce_conv)
            w2.stop.set()
            return res

        self.board.claim = claim_crash
        board_delays2, crash_delays2, p_board2, p_crash2 = self._record_run_delays(w2)
        with (
            patch.object(w2, "open_adapter", side_effect=open_ok),
            patch.object(canary, "outcome") as mock_canary2,
            p_board2,
            p_crash2,
        ):
            await asyncio.wait_for(w2.run(), timeout=3.0)
        self.assertEqual(connect_calls[0], 5)
        self.assertEqual(crash_delays2, [1, 2, 4, 30])
        self.assertEqual(board_delays2, [])
        self.assertEqual(mock_canary2.call_count, 4)

    async def test_t5_board_failures_and_provider_failures_are_independent(self):
        # Transient board blips do not advance failures; next provider crash starts at 1s.
        w = self.worker
        self.board.fail_sequence = [
            LyraError(503, "unavailable", "b1"),
            LyraError(503, "unavailable", "b2"),
            LyraError(503, "unavailable", "b3"),
            None,
        ]
        self.board.claim_fail_sequence = [jsonrpc.TransportError("provider crash")]

        async def open_ok():
            w.adapter.connection = _DummyConn()
            w.adapter.models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
            w.catalog_connection = None

        def claim_then_stop(wait=20, limit=1, coalesce_conv=False):
            res = _FakeBoard.claim(self.board, wait=wait, limit=limit, coalesce_conv=coalesce_conv)
            w.stop.set()
            return res

        self.board.claim = claim_then_stop
        board_delays, crash_delays, p_board, p_crash = self._record_run_delays(w)
        with patch.object(w, "open_adapter", side_effect=open_ok), p_board, p_crash:
            await asyncio.wait_for(w.run(), timeout=3.0)
        self.assertEqual(board_delays, [1, 2, 4])
        self.assertEqual(crash_delays, [1])

        # Provider crashes do not advance board_failures; next transient board blip starts at 1s.
        w2 = Session(self.row, asyncio.Event())
        w2.client = self.board
        w2.adapter.connection = _DummyConn()
        w2.catalog_connection = w2.adapter.connection
        w2.models = self.worker.models
        self.board.fail_sequence = []
        self.board.claim_fail_sequence = [
            jsonrpc.TransportError("c1"),
            jsonrpc.TransportError("c2"),
            jsonrpc.TransportError("c3"),
            LyraError(503, "unavailable", "board blip after crashes"),
        ]
        open_count = [0]

        async def open_ok2():
            open_count[0] += 1
            w2.adapter.connection = _DummyConn()
            w2.adapter.models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
            w2.catalog_connection = None

        def claim_crashes(wait=20, limit=1, coalesce_conv=False):
            res = _FakeBoard.claim(self.board, wait=wait, limit=limit, coalesce_conv=coalesce_conv)
            w2.stop.set()
            return res

        self.board.claim = claim_crashes
        board_delays2, crash_delays2, p_board2, p_crash2 = self._record_run_delays(w2)
        with patch.object(w2, "open_adapter", side_effect=open_ok2), p_board2, p_crash2:
            await asyncio.wait_for(w2.run(), timeout=3.0)
        self.assertEqual(crash_delays2, [1, 2, 4])
        self.assertEqual(board_delays2, [1])
        self.assertGreaterEqual(open_count[0], 3)

    async def test_t6_fail_fast_auth_once_and_stop_during_board_wait(self):
        # 401 and 403 fail fast with zero sleeps.
        for status_code, code in ((401, "unauthorized"), (403, "forbidden")):
            w = Session(self.row, asyncio.Event())
            w.client = self.board
            w.adapter.connection = _DummyConn()
            w.catalog_connection = w.adapter.connection
            w.models = self.worker.models
            self.board.fail_sequence = [LyraError(status_code, code, "denied")]
            board_delays, crash_delays, p_board, p_crash = self._record_run_delays(w)
            with p_board, p_crash:
                ok = await asyncio.wait_for(w.run(), timeout=2.0)
            self.assertFalse(ok)
            self.assertEqual(board_delays, [])
            self.assertEqual(crash_delays, [])
            self.assertEqual(w.status["last_error"], code)

        # once=True with LyraError(503) returns False with zero sleeps.
        w_once = Session(self.row, asyncio.Event())
        w_once.client = self.board
        w_once.adapter.connection = _DummyConn()
        w_once.catalog_connection = w_once.adapter.connection
        w_once.models = self.worker.models
        self.board.fail_sequence = [LyraError(503, "unavailable", "busy")]
        board_delays_o, crash_delays_o, p_board_o, p_crash_o = self._record_run_delays(w_once)
        with p_board_o, p_crash_o:
            ok = await asyncio.wait_for(w_once.run(once=True), timeout=2.0)
        self.assertFalse(ok)
        self.assertEqual(board_delays_o, [])
        self.assertEqual(crash_delays_o, [])

        # Setting stop during real board_retry_delay exits promptly and does not increment board_failures.
        w_stop = Session(self.row, asyncio.Event())
        w_stop.client = self.board
        w_stop.adapter.connection = _DummyConn()
        w_stop.catalog_connection = w_stop.adapter.connection
        w_stop.models = self.worker.models
        self.board.fail_sequence = [LyraError(503, "unavailable", "stop me")]
        entered_wait = asyncio.Event()
        wait_results = []
        orig_board_wait = w_stop.board_retry_delay

        async def wrapped_board_wait(failures):
            entered_wait.set()
            res = await orig_board_wait(failures)
            wait_results.append((failures, res))
            return res

        t0 = time.monotonic()
        with patch.object(w_stop, "board_retry_delay", side_effect=wrapped_board_wait):
            task = asyncio.create_task(w_stop.run())
            await asyncio.wait_for(entered_wait.wait(), timeout=2.0)
            w_stop.stop.set()
            await asyncio.wait_for(task, timeout=1.0)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(wait_results, [(0, False)])

    async def test_t7_non_transient_lyra_error_keeps_legacy_failures_backoff(self):
        w = self.worker
        self.board.fail_sequence = [
            LyraError(404, "not_found", "missing 1"),
            LyraError(404, "not_found", "missing 2"),
            LyraError(404, "not_found", "missing 3"),
            LyraError(404, "not_found", "missing 4"),
            None,
        ]
        self.board.claim = lambda *a, **kw: (w.stop.set(), {})[1]
        board_delays, crash_delays, p_board, p_crash = self._record_run_delays(w)
        with p_board, p_crash:
            await asyncio.wait_for(w.run(), timeout=3.0)
        self.assertEqual(crash_delays, [1, 2, 4, 30])
        self.assertEqual(board_delays, [])

    async def test_t8_board_blip_preserves_child_connection_and_restores_idle_phase(self):
        w = self.worker
        conn = w.adapter.connection
        self.board.fail_sequence = [LyraError(0, "unreachable", "blip"), None]
        status_during_blip = {}
        status_after_recovery = {}
        orig_board_wait = self._record_run_delays(w)
        board_delays, crash_delays, p_board, p_crash = orig_board_wait

        async def inspect_during_wait(failures):
            status_during_blip["phase"] = w.status["phase"]
            status_during_blip["last_error"] = w.status["last_error"]
            status_during_blip["conn"] = w.adapter.connection
            status_during_blip["closed"] = w.adapter.connection.closed
            board_delays.append(BOARD_RETRY_DELAYS[min(failures, len(BOARD_RETRY_DELAYS) - 1)])
            return True

        def capture_idle_claim(wait=20, limit=1, coalesce_conv=False):
            status_after_recovery["phase"] = w.status["phase"]
            status_after_recovery["last_error"] = w.status["last_error"]
            status_after_recovery["conn"] = w.adapter.connection
            status_after_recovery["closed"] = w.adapter.connection.closed
            w.stop.set()
            return {}

        self.board.claim = capture_idle_claim
        with (
            patch.object(w, "open_adapter", side_effect=AssertionError("child must not reopen")),
            patch.object(w, "board_retry_delay", side_effect=inspect_during_wait),
            p_crash,
        ):
            await asyncio.wait_for(w.run(), timeout=3.0)
        self.assertEqual(board_delays, [1])
        self.assertEqual(crash_delays, [])
        self.assertEqual(status_during_blip["phase"], "board unavailable")
        self.assertEqual(status_during_blip["last_error"], "unreachable")
        self.assertIs(status_during_blip["conn"], conn)
        self.assertFalse(status_during_blip["closed"])
        self.assertEqual(status_after_recovery["phase"], "idle")
        self.assertIsNone(status_after_recovery["last_error"])
        self.assertIs(status_after_recovery["conn"], conn)
        self.assertFalse(status_after_recovery["closed"])

    async def test_t9_idle_beats_use_heartbeat_checkin_timeout(self):
        # Verify connect() retains 15s default while ready_for_turn() and run() top-of-loop use 8s.
        w = self.worker
        w.adapter.connection = None
        w.catalog_connection = None
        self.board.interval = 1

        async def fake_open():
            w.adapter.connection = _DummyConn()
            w.adapter.models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
            w.catalog_connection = None

        claims = [0]

        def drive_idle_beats(wait=20, limit=1, coalesce_conv=False):
            claims[0] += 1
            if claims[0] == 1:
                w.next_beat = 0  # Force ready_for_turn() inside step() #2 to run _beat_idle().
            else:
                w.stop.set()
            return {}

        self.board.claim = drive_idle_beats
        with patch.object(w, "open_adapter", side_effect=fake_open):
            await asyncio.wait_for(w.run(), timeout=3.0)
        # checkin_timeouts: [0] connect()=15, [1] ready_for_turn()=8, [2] disconnect()=8
        self.assertEqual(self.board.checkin_timeouts[0], 15)
        self.assertEqual(self.board.checkin_timeouts[1], HEARTBEAT_CHECKIN_TIMEOUT)
        self.assertEqual(self.board.checkin_timeouts[-1], HEARTBEAT_CHECKIN_TIMEOUT)

        # Also verify run() top-of-loop _beat_idle() passes HEARTBEAT_CHECKIN_TIMEOUT (8).
        w2 = Session(self.row, asyncio.Event())
        w2.client = self.board
        w2.adapter.connection = _DummyConn()
        w2.catalog_connection = w2.adapter.connection
        w2.models = self.worker.models
        self.board.checkin_timeouts.clear()
        self.board.claim = lambda *a, **kw: (w2.stop.set(), {})[1]
        await asyncio.wait_for(w2.run(), timeout=3.0)
        self.assertEqual(self.board.checkin_timeouts[0], HEARTBEAT_CHECKIN_TIMEOUT)

    def _setup_idle_model_board(self, model_control_state):
        entries = [
            {"modelId": "m1", "name": "M1"},
            {"modelId": "m2", "name": "M2"},
        ]
        w = self.worker
        w.adapter.models = {"currentModelId": "m1", "availableModels": entries}
        w.adapter.config_options = []
        w.choices = ModelChoices(entries, [])
        state = dict(model_control_state)
        checkins = []
        acks = []
        catalogs = []
        applied = []

        class _IdleControlBoard(_FakeBoard):
            def checkin(self, payload, *, timeout=15):
                checkins.append(payload)
                self.checkins.append(payload)
                self.checkin_timeouts.append(timeout)
                req = state.get("request")
                return {
                    "ok": True,
                    "checkin_interval_sec": 60,
                    "checkin_ttl_sec": 180,
                    "model_control": {
                        "request": dict(req) if isinstance(req, dict) else None,
                        "refresh_requested_at": state.get("refresh_requested_at"),
                    },
                }

            def model_config_ack(self, rid, status, **kwargs):
                acks.append((rid, status, kwargs))
                if isinstance(state.get("request"), dict) and state["request"].get("request_id") == rid:
                    if status in ("applied", "failed"):
                        state["request"] = None
                    else:
                        state["request"]["status"] = status
                return {"ok": True}

            def model_catalog(self, catalog):
                catalogs.append(catalog)
                self.catalog_calls += 1
                state["refresh_requested_at"] = None
                return {"ok": True}

        def apply_switch(_cfg, model, effort, *, on_target=None, **_kw):
            applied.append((model, effort))
            if callable(on_target):
                on_target(model)
            w.adapter.models["currentModelId"] = model
            return {"ok": True, "model": model, "effort": effort}

        board = _IdleControlBoard()
        board.base = self.row["server"]
        w.client = board
        w.models = model_adapter.ModelControl(
            self.handle,
            {},
            discover=lambda *_a, **_kw: w.catalog(),
            apply=apply_switch,
            require_target_id=True,
        )
        w.models.sent = w.catalog()
        w.models.pending = None
        return board, state, checkins, acks, catalogs, applied

    async def test_idle_liveness_checkin_reconciles_pending_model_switch_without_message(self):
        w = self.worker
        board, state, checkins, acks, _catalogs, applied = self._setup_idle_model_board({
            "request": {
                "request_id": "mc_idle_1",
                "status": "queued",
                "desired_model": "m2",
                "desired_effort": None,
                "effort_explicit": False,
            },
            "refresh_requested_at": None,
        })
        orig_checkin_model = w.checkin_model
        mid_claim_reconciles = [0]
        claim_entered = threading.Event()
        release_claim = threading.Event()
        claim_blocked = [True]

        async def guarded_checkin_model(*args, **kwargs):
            if claim_blocked[0]:
                mid_claim_reconciles[0] += 1
                raise AssertionError("checkin_model ran while claim was blocked")
            return await orig_checkin_model(*args, **kwargs)

        def claim_fn(wait=20, limit=1, coalesce_conv=False):
            if claim_blocked[0]:
                claim_entered.set()
                release_claim.wait(timeout=3.0)
            return {}

        w.checkin_model = guarded_checkin_model
        board.claim = claim_fn
        w.next_beat = time.monotonic() + 60
        step_task = asyncio.create_task(w.step(False))
        try:
            deadline = time.monotonic() + 3.0
            while not claim_entered.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(claim_entered.is_set())
            w.next_beat = 0
            while len(checkins) < 1 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertEqual(len(checkins), 1)
            await asyncio.sleep(0.08)
            self.assertEqual(len(checkins), 1, "idle liveness check-in must not spin via next_beat=0")
            self.assertGreater(w.next_beat, time.monotonic() + 30)
            self.assertEqual(mid_claim_reconciles[0], 0)
            self.assertEqual(applied, [])
            self.assertTrue(w.awaiting_reconciliation)
        finally:
            release_claim.set()
            claim_blocked[0] = False
        self.assertFalse(await asyncio.wait_for(step_task, timeout=2.0))

        self.assertFalse(await asyncio.wait_for(w.step(False), timeout=2.0))
        self.assertEqual(w.adapter.models["currentModelId"], "m2")
        self.assertEqual(applied, [("m2", None)])
        self.assertEqual([a[1] for a in acks], ["applying", "applied"])
        self.assertTrue(all(a[0] == "mc_idle_1" for a in acks))
        self.assertIsNone(state["request"])
        self.assertFalse(w.awaiting_reconciliation)
        self.assertGreater(w.next_beat, time.monotonic() + 30)

        checkins_after = len(checkins)
        self.assertFalse(await asyncio.wait_for(w.step(False), timeout=2.0))
        self.assertEqual(len(checkins), checkins_after)
        self.assertFalse(w.awaiting_reconciliation)

    async def test_idle_liveness_checkin_reconciles_refresh_requested_at_without_message(self):
        w = self.worker
        board, state, checkins, _acks, catalogs, _applied = self._setup_idle_model_board({
            "request": None,
            "refresh_requested_at": 1700000000.0,
        })
        claim_entered = threading.Event()
        release_claim = threading.Event()
        claim_blocked = [True]

        def claim_fn(wait=20, limit=1, coalesce_conv=False):
            if claim_blocked[0]:
                claim_entered.set()
                release_claim.wait(timeout=3.0)
            return {}

        board.claim = claim_fn
        w.next_beat = time.monotonic() + 60
        step_task = asyncio.create_task(w.step(False))
        try:
            deadline = time.monotonic() + 3.0
            while not claim_entered.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(claim_entered.is_set())
            w.next_beat = 0
            while len(checkins) < 1 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertEqual(len(checkins), 1)
            await asyncio.sleep(0.08)
            self.assertEqual(len(checkins), 1, "idle liveness check-in must not spin via next_beat=0")
            self.assertGreater(w.next_beat, time.monotonic() + 30)
            self.assertEqual(len(catalogs), 0)
            self.assertTrue(w.awaiting_reconciliation)
        finally:
            release_claim.set()
            claim_blocked[0] = False
        self.assertFalse(await asyncio.wait_for(step_task, timeout=2.0))

        self.assertFalse(await asyncio.wait_for(w.step(False), timeout=2.0))
        self.assertEqual(len(catalogs), 1)
        self.assertIsNone(state["refresh_requested_at"])
        self.assertFalse(w.awaiting_reconciliation)
        self.assertGreater(w.next_beat, time.monotonic() + 30)

        checkins_after = len(checkins)
        self.assertFalse(await asyncio.wait_for(w.step(False), timeout=2.0))
        self.assertEqual(len(checkins), checkins_after)
        self.assertEqual(len(catalogs), 1)

    async def test_idle_liveness_checkin_compaction_observation_and_non_spin(self):
        cases = (
            ("supported", True, "cp_idle_sup", ["applying", "applied"]),
            ("deferred", None, "cp_idle_def", []),
            ("unsupported", False, "cp_idle_unsup", ["failed"]),
        )
        for label, advertised, rid, expected_acks in cases:
            with self.subTest(case=label):
                w = Session(self.row, asyncio.Event())
                try:
                    w.adapter.connection = _DummyConn()
                    w.catalog_connection = w.adapter.connection
                    w.adapter.compact_advertised = advertised
                    w.cfg["compact"] = True
                    w.models = model_adapter.ModelControl(
                        self.handle, {}, discover=lambda *_a, **_kw: {"models": []},
                        apply=lambda *a, **k: {"ok": True}, require_target_id=True,
                    )
                    w.models.pending = None
                    w.models.sent = {"models": []}
                    compact_calls = []

                    async def fake_compact(_timeout):
                        compact_calls.append(True)

                    w.adapter.compact = fake_compact
                    compact_state = {"row": {"request_id": rid, "status": "queued", "origin": "manual"}}
                    compact_acks = []
                    checkins = []
                    claim_entered = threading.Event()
                    release_claim = threading.Event()
                    claim_blocked = [True]

                    class _CompactBoard(_FakeBoard):
                        def checkin(self, payload, *, timeout=15):
                            checkins.append(payload)
                            self.checkins.append(payload)
                            self.checkin_timeouts.append(timeout)
                            row = compact_state["row"]
                            active = row if row and row["status"] in ("queued", "pending_turn_end", "applying") else None
                            return {
                                "ok": True,
                                "checkin_interval_sec": 60,
                                "checkin_ttl_sec": 180,
                                "compact_control": {"request": dict(active) if active else None},
                            }

                        def request(self, method, path, body, **_kw):
                            assert (method, path) == ("POST", "/api/v1/me/compact/ack")
                            compact_acks.append(dict(body))
                            compact_state["row"].update(body)
                            row = compact_state["row"]
                            active = row if row["status"] in ("queued", "pending_turn_end", "applying") else None
                            return {
                                "compact": dict(row),
                                "compact_control": {"request": dict(active) if active else None},
                            }

                        def claim(self, wait=20, limit=1, coalesce_conv=False):
                            if claim_blocked[0]:
                                claim_entered.set()
                                release_claim.wait(timeout=3.0)
                            return {}

                    board = _CompactBoard()
                    board.base = self.row["server"]
                    w.client = board
                    w.next_beat = time.monotonic() + 60
                    step_task = asyncio.create_task(w.step(False))
                    try:
                        deadline = time.monotonic() + 3.0
                        while not claim_entered.is_set() and time.monotonic() < deadline:
                            await asyncio.sleep(0.01)
                        self.assertTrue(claim_entered.is_set())
                        w.next_beat = 0
                        while len(checkins) < 1 and time.monotonic() < deadline:
                            await asyncio.sleep(0.01)
                        self.assertEqual(len(checkins), 1)
                        await asyncio.sleep(0.08)
                        self.assertEqual(len(checkins), 1, f"{label}: mid-claim spin detected")
                        self.assertGreater(w.next_beat, time.monotonic() + 30)
                        self.assertEqual(compact_calls, [])
                        self.assertEqual(compact_acks, [])
                        self.assertFalse(w.awaiting_reconciliation)
                        if advertised is None:
                            self.assertFalse(w.compaction.due())
                    finally:
                        release_claim.set()
                        claim_blocked[0] = False
                    self.assertFalse(await asyncio.wait_for(step_task, timeout=2.0))

                    self.assertFalse(await asyncio.wait_for(w.step(False), timeout=2.0))
                    self.assertEqual([a["status"] for a in compact_acks], expected_acks)
                    if label == "supported":
                        self.assertEqual(len(compact_calls), 1)
                        self.assertFalse(w.awaiting_reconciliation)
                    elif label == "deferred":
                        self.assertEqual(compact_calls, [])
                        self.assertEqual(len(checkins), 1)
                        self.assertFalse(w.awaiting_reconciliation)
                    else:
                        self.assertEqual(compact_calls, [])
                        self.assertEqual(compact_acks[0]["error"], "The provider does not support compaction.")
                        self.assertFalse(w.awaiting_reconciliation)

                    checkins_after = len(checkins)
                    acks_after = len(compact_acks)
                    self.assertFalse(await asyncio.wait_for(w.step(False), timeout=2.0))
                    self.assertEqual(len(checkins), checkins_after)
                    self.assertEqual(len(compact_acks), acks_after)
                finally:
                    if w._owns_heartbeat_executor:
                        w._heartbeat_executor.shutdown(wait=False)


if __name__ == "__main__":
    unittest.main()
