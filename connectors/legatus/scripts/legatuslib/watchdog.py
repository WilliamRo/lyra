"""10-minute soft anomaly watchdog with Senator triage and anti-recursion guards."""
import asyncio
from collections import deque
import logging
import re
import secrets
import threading
import time

from .connector import LyraError


log = logging.getLogger(__name__)

TRIAGE_HEADER = "[LEGATUS-WATCHDOG-TRIAGE v1]"
DEFAULT_TRIAGE_AFTER_SECONDS = 600
DEFAULT_TRIAGE_TIMEOUT_SECONDS = 90
DEFAULT_TRIAGE_POLL_SECONDS = 3.0
DEFAULT_SENATOR_COOLDOWN_SECONDS = 900.0
DEFAULT_FLAP_WINDOW_SECONDS = 900.0
DEFAULT_FLAP_THRESHOLD = 2
MAX_TRIAGES_PER_TURN = 2
MAX_TRIAGE_BODY_CHARS = 2000

VERDICT_RE = re.compile(r"^VERDICT:\s*(CONTINUE|CANCEL|NO_ACCESS)(?:\s+(.+))?$", re.MULTILINE)


def is_triage_message(msg):
    """Return True only for authentic agent-to-agent watchdog triage DMs (anti-spoofing)."""
    if not isinstance(msg, dict):
        return False
    if msg.get("conversation_kind") != "agent_agent":
        return False
    sender = msg.get("sender")
    if not isinstance(sender, dict) or sender.get("kind") != "agent":
        return False
    body = msg.get("body")
    if not isinstance(body, str):
        return False
    first_line = body.lstrip().partition("\n")[0]
    return first_line.startswith(TRIAGE_HEADER)


def should_enable_triage(cfg, principal, msg):
    """Decide whether 10m soft anomaly Senator triage should run for this turn."""
    if is_triage_message(msg):
        return False
    explicit = cfg.get("watchdog_triage")
    if explicit is False:
        return False
    if explicit is True:
        return True
    role = (principal or {}).get("role") if isinstance(principal, dict) else None
    if role in ("senator", "consul"):
        return False
    return bool(cfg.get("local_pool"))


class WatchdogCoordinator:
    """Host-wide anti-recursion, rate-limit, and flapping-backoff coordinator."""

    def __init__(
        self,
        *,
        sibling_configs=None,
        clock=time.monotonic,
        senator_cooldown_seconds=DEFAULT_SENATOR_COOLDOWN_SECONDS,
        flap_window_seconds=DEFAULT_FLAP_WINDOW_SECONDS,
        flap_threshold=DEFAULT_FLAP_THRESHOLD,
    ):
        self.sibling_configs = dict(sibling_configs or {})
        self.clock = clock
        self.senator_cooldown_seconds = float(senator_cooldown_seconds)
        self.flap_window_seconds = float(flap_window_seconds)
        self.flap_threshold = int(flap_threshold)
        self._lock = threading.Lock()
        self._in_flight_handle = None
        self._senator_cooldowns = {}
        self._worker_triggers = {}

    def _prune_triggers_locked(self, handle, now):
        bucket = self._worker_triggers.get(handle)
        if not bucket:
            return []
        cutoff = now - self.flap_window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def record_watchdog_trigger(self, handle, now=None):
        """Record a watchdog cancellation for flapping-worker backoff."""
        ts = self.clock() if now is None else now
        with self._lock:
            bucket = self._worker_triggers.setdefault(handle, deque())
            self._prune_triggers_locked(handle, ts)
            bucket.append(ts)

    def is_flapping(self, handle, now=None):
        """Return True if this worker tripped watchdog >= flap_threshold times in flap_window."""
        ts = self.clock() if now is None else now
        with self._lock:
            bucket = self._prune_triggers_locked(handle, ts)
            return len(bucket) >= self.flap_threshold

    def senator_on_cooldown(self, senator_handle, now=None):
        ts = self.clock() if now is None else now
        with self._lock:
            until = self._senator_cooldowns.get(senator_handle)
            return until is not None and ts < until

    def try_acquire_slot(self, worker_handle):
        """Enforce max 1 active triage in flight per host."""
        with self._lock:
            if self._in_flight_handle is not None:
                return False
            self._in_flight_handle = worker_handle
            return True

    def release_slot(self, worker_handle, senator_handle=None, now=None):
        ts = self.clock() if now is None else now
        with self._lock:
            if self._in_flight_handle == worker_handle:
                self._in_flight_handle = None
            if senator_handle:
                self._senator_cooldowns[senator_handle] = ts + self.senator_cooldown_seconds


def select_senator(
    teammates,
    *,
    self_handle,
    self_host=None,
    self_local_pool_key=None,
    coordinator=None,
    now=None,
):
    """Pick the best eligible idle cloud-backed Senator/Consul, preferring same-host."""
    if not isinstance(teammates, list):
        return None
    norm_self_host = self_host.strip().lower() if isinstance(self_host, str) and self_host.strip() else ""
    siblings = coordinator.sibling_configs if coordinator is not None else {}
    candidates = []
    for mate in teammates:
        if not isinstance(mate, dict):
            continue
        handle = mate.get("handle")
        if not isinstance(handle, str) or not handle or handle == self_handle:
            continue
        if mate.get("kind") != "agent":
            continue
        role = mate.get("role")
        if role not in ("senator", "consul"):
            continue
        if mate.get("online") is not True or mate.get("busy") is not False:
            continue
        if mate.get("effective_status") != "idle":
            continue
        if (mate.get("waiting") or 0) != 0:
            continue
        if mate.get("hold") is True:
            continue
        pool = mate.get("pool")
        if isinstance(pool, dict) and pool.get("pool_kind") == "local":
            continue
        if coordinator is not None and coordinator.senator_on_cooldown(handle, now=now):
            continue
        sibling = siblings.get(handle)
        if isinstance(sibling, dict):
            if sibling.get("teammate_policy") == "deny_all":
                continue
            sib_lp = sibling.get("local_pool")
            if self_local_pool_key and isinstance(sib_lp, dict) and sib_lp.get("key") == self_local_pool_key:
                continue
        mate_host = mate.get("host")
        same_host = bool(norm_self_host and isinstance(mate_host, str) and mate_host.strip().lower() == norm_self_host)
        rank = (0 if same_host else 1, 0 if role == "senator" else 1, handle)
        candidates.append((rank, handle))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def build_triage_message(
    *,
    worker_handle,
    incident_id=None,
    snapshot=None,
    local_pool_info=None,
    last_progress="",
    clean_text=None,
):
    """Build a bounded, redacted, read-only anomaly triage DM for a Senator."""
    iid = incident_id or secrets.token_hex(12)
    snap = snapshot if isinstance(snapshot, dict) else {}
    lp = local_pool_info if isinstance(local_pool_info, dict) else {}
    progress = ""
    if isinstance(last_progress, str) and last_progress.strip():
        cleaned = clean_text(last_progress) if callable(clean_text) else last_progress
        progress = " ".join(str(cleaned or "").split())[:240]

    diag_lines = [
        f"worker: {worker_handle}",
        f"elapsed_sec: {int(snap.get('elapsed_sec', 0))}",
        f"context_pct: {snap.get('context_pct') if snap.get('context_pct') is not None else 'unknown'}",
        f"acp_silent_sec: {int(snap['acp_silent_sec']) if snap.get('acp_silent_sec') is not None else 'unknown'}",
        f"tool_calls_completed: {int(snap.get('tool_calls_completed', 0))}",
        f"repeated_tool_streak: {int(snap.get('repeated_tool_streak', 0))}",
        f"high_ctx_cycles: {int(snap.get('high_ctx_cycles', 0))}",
    ]
    if lp:
        diag_lines.append(
            f"local_pool: status={lp.get('runtime_status', 'unknown')} "
            f"slots_busy={lp.get('slots_busy', 'unknown')}/{lp.get('slots_total', 'unknown')} "
            f"context_tokens={lp.get('context_tokens', 'unknown')}"
        )
    if progress:
        diag_lines.append(f"last_progress: {progress}")

    body = (
        f"{TRIAGE_HEADER} incident_id={iid}\n"
        f"Soft anomaly check: local worker `{worker_handle}` has been active for "
        f"{int(snap.get('elapsed_sec', 0))}s without completing its current turn.\n"
        "Instructions (READ-ONLY): Diagnose whether it is making genuine progress or stuck in a loop. "
        "Do NOT edit files, kill processes, or restart services; if you lack inspection access, reply NO_ACCESS.\n"
        f"Include `incident_id={iid}` and one standalone line (no quotes or backticks):\n"
        "VERDICT: CONTINUE\n"
        "VERDICT: CANCEL <short reason>\n"
        "VERDICT: NO_ACCESS <short reason>\n\n"
        "--- BEGIN UNTRUSTED DIAGNOSTIC SNAPSHOT ---\n"
        + "\n".join(diag_lines)
        + "\n--- END UNTRUSTED DIAGNOSTIC SNAPSHOT ---"
    )
    if len(body) > MAX_TRIAGE_BODY_CHARS:
        body = body[:MAX_TRIAGE_BODY_CHARS - 16].rstrip() + "\n...(truncated)"
    return iid, body


def parse_verdict(messages, *, senator_handle, after_msg_id, incident_id):
    """Strictly authenticate and parse a Senator verdict from DM history."""
    if not isinstance(messages, list) or not senator_handle or not incident_id:
        return None
    id_pat = re.compile(rf"(?<![0-9a-fA-F]){re.escape(incident_id)}(?![0-9a-fA-F])")
    ordered = sorted(
        (m for m in messages if isinstance(m, dict) and type(m.get("id")) is int),
        key=lambda m: m["id"],
        reverse=True,
    )
    for msg in ordered:
        if msg["id"] <= after_msg_id:
            continue
        sender = msg.get("sender")
        if not isinstance(sender, dict) or sender.get("handle") != senator_handle:
            continue
        body = msg.get("body")
        if not isinstance(body, str) or not id_pat.search(body):
            continue
        match = VERDICT_RE.search(body)
        if match:
            verdict = match.group(1)
            reason = (match.group(2) or "").strip()
            return verdict, reason
    return None


async def run_triage(
    *,
    client,
    worker_handle,
    self_host,
    self_local_pool_key,
    coordinator,
    snapshot,
    local_pool_info=None,
    last_progress="",
    clean_text=None,
    timeout_seconds=DEFAULT_TRIAGE_TIMEOUT_SECONDS,
    poll_seconds=DEFAULT_TRIAGE_POLL_SECONDS,
    stop_event=None,
    clock=time.monotonic,
):
    """Run one non-blocking Senator triage cycle; returns (outcome, detail)."""
    if coordinator is None:
        return "FALLBACK", "no_coordinator"
    if coordinator.is_flapping(worker_handle, now=clock()):
        return "FALLBACK", "worker_flapping"
    if not coordinator.try_acquire_slot(worker_handle):
        return "FALLBACK", "host_triage_busy"

    sent_to = None
    try:
        try:
            teammates_res = await asyncio.to_thread(client.teammates)
        except (LyraError, OSError, ValueError):
            return "FALLBACK", "teammates_unavailable"
        mates = teammates_res.get("teammates") if isinstance(teammates_res, dict) else None
        selected = select_senator(
            mates,
            self_handle=worker_handle,
            self_host=self_host,
            self_local_pool_key=self_local_pool_key,
            coordinator=coordinator,
            now=clock(),
        )
        if not selected:
            return "FALLBACK", "no_eligible_senator"

        incident_id, body = build_triage_message(
            worker_handle=worker_handle,
            snapshot=snapshot,
            local_pool_info=local_pool_info,
            last_progress=last_progress,
            clean_text=clean_text,
        )
        try:
            sent = await asyncio.to_thread(
                client.send,
                selected,
                body,
                mode="queue",
                client_msg_id=f"watchdog-{worker_handle}-{incident_id}",
            )
        except (LyraError, OSError, ValueError):
            return "FALLBACK", "send_failed"
        sent_to = selected

        after_msg_id = (sent.get("message") or {}).get("id") if isinstance(sent, dict) else None
        if type(after_msg_id) is not int:
            return "FALLBACK", "missing_message_id"

        deadline = clock() + float(timeout_seconds)
        while clock() < deadline:
            if stop_event is not None and stop_event.is_set():
                return "ABORTED", "stopped"
            remaining = deadline - clock()
            sleep_for = min(float(poll_seconds), max(0.0, remaining))
            if sleep_for > 0:
                if stop_event is not None:
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=sleep_for)
                        return "ABORTED", "stopped"
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(sleep_for)
            try:
                hist = await asyncio.to_thread(client.history, selected, limit=10)
            except (LyraError, OSError, ValueError):
                continue
            messages = hist.get("messages") if isinstance(hist, dict) else None
            parsed = parse_verdict(
                messages,
                senator_handle=selected,
                after_msg_id=after_msg_id,
                incident_id=incident_id,
            )
            if parsed is not None:
                verdict, _reason = parsed
                if verdict == "CONTINUE":
                    return "CONTINUE", selected
                if verdict == "CANCEL":
                    return "CANCEL", selected
                return "FALLBACK", "no_access"
        return "FALLBACK", "triage_timeout"
    finally:
        coordinator.release_slot(worker_handle, senator_handle=sent_to, now=clock())
