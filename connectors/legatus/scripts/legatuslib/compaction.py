"""Between-turn ACP compaction for a single session worker."""
import asyncio
from datetime import datetime, timezone
from http.client import HTTPException

from .connector import LyraError
from .jsonrpc import RpcError, TransportError
from .versions import Incompatible


class Compaction:
    def __init__(self, worker):
        self.worker = worker
        self.operation_id = None
        self.request = None
        self.supported = False
        self.task = None
        self.running = False
        self.uncertain_start = None
        self.restore({})

    @property
    def capable(self):
        return self.worker.cfg.get("compact", True) and self.worker.adapter.compact_advertised is True

    @property
    def policy(self):
        cfg = self.worker.cfg
        return [cfg.get("auto_compact_pct"), cfg.get("auto_compact_revision")]

    def restore(self, saved, *, resumed=True):
        # The board request survives a new ACP session, including while its first measurement is pending.
        self.last = saved.get("last")
        self.pending_ack = saved.get("pending_ack")
        if not resumed:
            saved = {}
        self.turns = saved.get("turns", 0)
        self.paused = self.policy == saved.get("policy") and saved.get("paused", False)
        self.attempted_turn = saved.get("attempted_turn") if self.policy == saved.get("policy") else None

    def state(self):
        return dict(turns=self.turns, paused=self.paused, last=self.last, policy=self.policy,
                    attempted_turn=self.attempted_turn, pending_ack=self.pending_ack)

    def set_policy(self, pct, revision):
        self.worker.cfg.update(auto_compact_pct=pct, auto_compact_revision=revision)
        self.paused = False
        self.attempted_turn = None
        self.worker.persist_session()
        self.worker.next_beat = 0

    def measure(self, pct):
        # The first reading after a compact is the recorded result. Stay paused only
        # while occupancy is still within 10 points under the threshold. A later
        # reading below that band means the window has room, so auto may run again.
        threshold = self.policy[0]
        if self.last and self.last["after_pct"] is None:
            self.last = {**self.last, "after_pct": pct}
            rid = self.last.get("request_id")
            if rid:  # Older session files have local history but no board request ID.
                self.pending_ack = dict(request_id=rid, status="applied", after_pct=pct)
            self.paused = threshold is not None and pct >= threshold - 10
        elif self.paused and threshold is not None and pct < threshold - 10:
            self.paused = False

    def observe(self, response):
        control = response.get("compact_control")
        self.supported = isinstance(control, dict) and "request" in control
        self.request = control["request"] if self.supported else None

    def due(self):
        if self.pending_ack:
            return True
        if self.request:
            # Unknown commands leave the board request queued without blocking a normal turn.
            return (self.request.get("status") == "applying" or not self.worker.cfg.get("compact", True)
                    or self.worker.adapter.compact_advertised is not None)
        threshold = self.policy[0]
        return (self.supported and self.capable and not self.paused and threshold is not None
                and self.worker.context_pct is not None and self.worker.context_pct >= threshold
                and self.turns >= self.worker.cfg.get("auto_compact_min_turns", 10)
                and self.attempted_turn != self.turns)

    async def ack(self, body):
        try:
            result = await asyncio.to_thread(self.worker.client.request, "POST", "/api/v1/me/compact/ack",
                                             body, timeout=5, retries=0)
        except LyraError as exc:
            if exc.status == 409 and exc.code in ("manual_request_active", "stale_request", "invalid_transition"):
                return None  # A fresh check-in decides what to do next.
            raise
        self.observe(result)
        row = result.get("compact") or {}
        if (not isinstance(row.get("request_id"), str) or not row["request_id"]
                or row.get("status") != body["status"]
                or ("origin" in body and row.get("origin") != body["origin"])
                or ("request_id" in body and row["request_id"] != body["request_id"])):
            raise ValueError("invalid compact acknowledgement")
        return row

    async def flush(self):
        # A check-in with pre-compaction usage must reach the board before the terminal ack.
        async with self.worker.presence_lock:
            body = self.pending_ack
            if body is not None:
                await self.ack(body)
                if self.pending_ack is body:
                    self.pending_ack = None
                    self.worker.persist_session()

    async def busy_checkin(self):
        worker = self.worker
        async with worker.presence_lock:
            prev_timeout = getattr(worker, "_checkin_timeout", None)
            worker._checkin_timeout = 8
            try:
                return await worker.checkin(worker.presence(True, True))
            finally:
                worker._checkin_timeout = prev_timeout

    async def execute(self, interval):
        worker = self.worker
        self.task = asyncio.create_task(worker.adapter.compact(worker.cfg.get("compact_timeout_seconds", 300)))
        try:
            while not self.task.done():
                done, _ = await asyncio.wait((self.task,), timeout=interval)
                if not done:
                    try:
                        await self.busy_checkin()
                    except (LyraError, HTTPException, OSError, TimeoutError, asyncio.TimeoutError, ValueError):
                        pass  # Finish the in-flight operation and retry its terminal ack.
            await self.task
        except asyncio.TimeoutError:
            return "Compaction timed out."
        except RpcError:
            return "The provider rejected compaction."
        except Incompatible:
            raise
        except (OSError, TransportError) as exc:
            if getattr(exc, "kind", None) == "compact_rejected":
                return "The provider rejected compaction."
            return "The provider exited during compaction." if (
                not worker.adapter.connection or worker.adapter.connection.closed
            ) else "The provider failed to compact the context."
        except asyncio.CancelledError:
            if not worker.stop.is_set():
                raise
            return "The host restarted during compaction."
        finally:
            self.task = None

    async def reconcile(self):
        """One idle point owns both acknowledgements and the private provider prompt."""
        worker = self.worker
        if self.pending_ack:
            await self.flush()
            if not self.due():
                return
        answer = await self.busy_checkin()
        if worker.stop.is_set() or not self.due():
            return
        request = self.request or {}
        origin = request.get("origin", "auto")
        before = worker.context_pct
        start = dict(status="applying", origin=origin, before_pct=before)
        if request:
            start["request_id"] = request["request_id"]
        if request.get("status") == "applying":
            # A lost start response means this process never dispatched the prompt.
            uncertain = self.uncertain_start == (origin, request["request_id"] if origin == "manual" else None)
            self.uncertain_start = None
            self.attempted_turn = self.turns
            worker.persist_session()
            error = ("The provider failed to compact the context." if uncertain
                     else "The host restarted during compaction.")
            self.pending_ack = dict(request_id=request["request_id"], status="failed", error=error)
        elif not self.capable:
            self.pending_ack = dict(request_id=request["request_id"], status="failed",
                                    error="The provider does not support compaction.")
        else:
            self.uncertain_start = (origin, start.get("request_id"))
            row = await self.ack(start)
            self.uncertain_start = None
            if row is None:
                return
            self.attempted_turn = self.turns
            worker.persist_session()
            if worker.stop.is_set():
                error = "The host restarted during compaction."
            elif not self.capable:
                error = "The provider does not support compaction."
            else:
                interval = max(1, min(10, answer.get("checkin_interval_sec", 10)))
                self.operation_id = row["request_id"]
                try:
                    error = await self.execute(interval)
                finally:
                    self.operation_id = None
            rid = row["request_id"]
            if error:
                self.pending_ack = dict(request_id=rid, status="failed", error=error)
            else:
                self.last = dict(request_id=rid, origin=origin, before_pct=before, after_pct=None,
                                 at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                self.turns, self.attempted_turn, self.paused = 0, None, False
                worker.introduction_version, worker.introduction_pending = 0, False
                # Explicit maintenance can complete without a session.compacted event.
                worker._restore_memory()
                worker.context_pct = None
                self.pending_ack = dict(request_id=rid, status="applied", after_pct=None)
                worker.persist_session()
        await self.flush()
