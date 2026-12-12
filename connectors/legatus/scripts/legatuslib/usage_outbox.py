"""Task #264 Batch C: the durable API usage outbox.

Adapters hand the session one ``billing`` event per provider turn (rows of mutually exclusive token buckets). The
session stamps each row with the turn id, line number, finish time and message, and appends it here with fsync before
anything is posted, so a crash between the provider's answer and the post loses nothing. The outbox is separate from
``ledger.json`` (which keeps only 500 entries) and holds at most ``MAX_ROWS`` rows; beyond that new rows are counted as
dropped and health warns.

The session drains it on its check-in cadence, at most ``BATCH`` rows per call to ``POST /api/v1/usage/turns``, and
only while the server's check-in reply says ``features.usage_ledger == 1``. ``created`` and ``duplicate`` rows leave the
outbox; ``conflict`` and ``invalid`` rows move to ``usage-rejects.jsonl`` (health warns); a 503, a network error or any
other failure keeps every row and backs off. All lines of a turn are always sent in the same call.
"""

import json
import logging
import os
import threading
import time

OUTBOX = "usage-outbox.jsonl"
REJECTS = "usage-rejects.jsonl"
MAX_ROWS = 20000
BATCH = 100
MAX_REJECTS = 2000
BACKOFF_MIN, BACKOFF_MAX = 30.0, 900.0
TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "thinking_tokens")
log = logging.getLogger(__name__)


def clean_row(row):
    """A row the server accepts, or None (adapters must never send occupancy or negative counts)."""
    if not isinstance(row, dict) or not isinstance(row.get("model"), str) or not row["model"].strip():
        return None
    out = {"model": row["model"].strip()[:128]}
    measured = False
    for field in TOKEN_FIELDS:
        value = row.get(field)
        if value is None:
            out[field] = None
        elif type(value) is int and 0 <= value <= 10 ** 10:
            out[field] = value
            measured = measured or value > 0
        else:
            return None
    if not measured:
        return None
    if isinstance(row.get("provider"), str) and row["provider"]:
        out["provider"] = row["provider"].lower()[:40]
    out["long_context"] = row.get("long_context") is True
    cost = row.get("cost_usd")
    if (out.get("provider") == "anthropic" and type(cost) in (int, float)
            and cost >= 0 and cost == cost and cost < 100000):
        out["cost_usd"] = float(cost)
        out["cost_verified"] = row.get("cost_verified") is True
    return out


class UsageOutbox:
    def __init__(self, directory):
        self.path = directory / OUTBOX
        self.rejects = directory / REJECTS
        self.lock = threading.RLock()
        self.dropped = 0
        self.next_try = 0.0
        self.backoff = BACKOFF_MIN
        self.last_error = None

    # --- writing ----------------------------------------------------------------------------------------------------

    def _read(self, path):
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        rows = []
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue                       # a torn last line after a crash: the turn is re-sent by nobody
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def _append(self, path, rows):
        data = "".join(json.dumps(r, separators=(",", ":"), ensure_ascii=False) + "\n" for r in rows)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.write(fd, data.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)

    def _rewrite(self, path, rows):
        tmp = path.with_name(path.name + ".tmp")
        data = "".join(json.dumps(r, separators=(",", ":"), ensure_ascii=False) + "\n" for r in rows)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, data.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)

    def add(self, turn_id, rows, *, finished_at=None, message_id=None, outcome=None):
        """Append one turn's rows durably. Returns how many were kept."""
        finished = float(finished_at if finished_at is not None else time.time())
        stamped = []
        for line_no, raw in enumerate(r for r in (clean_row(x) for x in rows or ()) if r):
            stamped.append({**raw, "turn_id": turn_id, "line_no": line_no, "finished_at": finished,
                            **({"message_id": message_id} if type(message_id) is int and message_id > 0 else {}),
                            **({"outcome": outcome} if outcome in ("ok", "error", "cancelled") else {})})
        if not stamped:
            return 0
        with self.lock:
            queued = self._read(self.path)
            if turn_id.startswith("compact:") and any(r.get("turn_id") == turn_id for r in queued):
                return 0
            pending = len(queued)
            if pending + len(stamped) > MAX_ROWS:
                self.dropped += len(stamped)
                log.warning("usage outbox is full (%d rows): dropped turn %s", pending, turn_id)
                return 0
            self._append(self.path, stamped)
        return len(stamped)

    def pending_count(self):
        with self.lock:
            return len(self._read(self.path))

    def reject_count(self):
        with self.lock:
            return len(self._read(self.rejects))

    # --- draining ---------------------------------------------------------------------------------------------------

    def _batch(self, rows):
        """The first rows up to BATCH, never splitting a turn (a turn larger than BATCH goes alone)."""
        if not rows:
            return []
        out, i = [], 0
        while i < len(rows):
            turn = rows[i]["turn_id"]
            j = i
            while j < len(rows) and rows[j]["turn_id"] == turn:
                j += 1
            if out and len(out) + (j - i) > BATCH:
                break
            out.extend(rows[i:j])
            i = j
            if len(out) >= BATCH:
                break
        return out

    def due(self, now=None):
        return (now if now is not None else time.monotonic()) >= self.next_try

    def drain(self, client, *, max_batches=5, now=None):
        """Post pending rows. Returns (posted, rejected). Call only when the server advertises usage_ledger."""
        posted = rejected = 0
        clock = now if now is not None else time.monotonic
        for _ in range(max_batches):
            with self.lock:
                rows = self._read(self.path)
                batch = self._batch(rows)
            if not batch:
                break
            body = {"rows": [{k: v for k, v in r.items()} for r in batch]}
            try:
                answer = client.request("POST", "/api/v1/usage/turns", body, timeout=15, retries=0)
            except Exception as exc:          # 503 ingest off, network, auth: keep everything and back off
                self.last_error = getattr(exc, "code", None) or type(exc).__name__
                self.next_try = clock() + self.backoff
                self.backoff = min(BACKOFF_MAX, self.backoff * 2)
                break
            results = answer.get("results") if isinstance(answer, dict) else None
            if not isinstance(results, list) or len(results) != len(batch):
                self.last_error = "bad_response"
                self.next_try = clock() + self.backoff
                self.backoff = min(BACKOFF_MAX, self.backoff * 2)
                break
            bad = []
            for row, res in zip(batch, results):
                status = res.get("status") if isinstance(res, dict) else None
                if status in ("created", "duplicate"):
                    posted += 1
                elif status in ("conflict", "invalid"):
                    bad.append({**row, "_status": status, "_error": res.get("error"), "_at": time.time()})
                else:
                    bad = None
                    break
            if bad is None:                    # an unknown status: keep the batch and retry later
                self.last_error = "unknown_status"
                self.next_try = clock() + self.backoff
                break
            with self.lock:
                if bad:
                    kept = self._read(self.rejects)[-(MAX_REJECTS - len(bad)):] if MAX_REJECTS > len(bad) else []
                    self._rewrite(self.rejects, kept + bad[-MAX_REJECTS:])
                    rejected += len(bad)
                    log.warning("usage outbox: %d row(s) rejected by the server (%s)", len(bad),
                                ", ".join(sorted({b["_status"] for b in bad})))
                current = self._read(self.path)
                done = len(batch)
                if current[:done] == batch:     # only this worker drains; still, never drop rows it did not send
                    self._rewrite(self.path, current[done:])
            self.backoff = BACKOFF_MIN
            self.next_try = 0.0
            self.last_error = None
        return posted, rejected
