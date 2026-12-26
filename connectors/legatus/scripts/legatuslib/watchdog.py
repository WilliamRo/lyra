"""10-minute soft anomaly watchdog with Senator triage and anti-recursion guards."""
import asyncio
from collections import deque
import inspect
import logging
import re
import secrets
import threading
import time

from .connector import LyraError


log = logging.getLogger(__name__)

TRIAGE_HEADER = "[LEGATUS-WATCHDOG-TRIAGE v1]"
SILENCE_ALERT_HEADER = "[LEGATUS-SILENCE-ALERT v1]"
DEFAULT_TRIAGE_AFTER_SECONDS = 600
DEFAULT_TRIAGE_TIMEOUT_SECONDS = 90
DEFAULT_TRIAGE_POLL_SECONDS = 3.0
DEFAULT_SENATOR_COOLDOWN_SECONDS = 900.0
DEFAULT_FLAP_WINDOW_SECONDS = 900.0
DEFAULT_FLAP_THRESHOLD = 2
MAX_TRIAGES_PER_TURN = 2
MAX_TRIAGE_BODY_CHARS = 2000
MAX_SILENCE_ALERT_BODY_CHARS = 1500
DEFAULT_SILENCE_FLAP_THRESHOLD = 2
DEFAULT_SILENCE_BASE_FLAP_WINDOW_SECONDS = 3600.0
DEFAULT_SILENCE_RECIPIENT_THROTTLE_SECONDS = 60.0
DEFAULT_SILENCE_BURST = 5
DEFAULT_SILENCE_BURST_WINDOW_SECONDS = 60.0
DEFAULT_SILENCE_ALERT_SEND_TIMEOUT_SECONDS = 10.0
DEFAULT_VERIFICATION_ALERT_COOLDOWN_SECONDS = 900.0
DEFAULT_VERIFICATION_ALERT_SEND_TIMEOUT_SECONDS = 10.0
VERIFICATION_ALERT_FAILURE_RETRY_SECONDS = 60.0
KNOWN_VERIFICATION_CATEGORIES = frozenset({"captcha", "account_verification"})
KNOWN_VERIFICATION_SOURCES = frozenset({"provider_error", "provider_stderr", "provider_output", "provider_startup"})
NO_REPLY = "<no-reply>"
KNOWN_PROVIDER_LABELS = frozenset({
    "agy", "google", "gemini", "anthropic", "claude", "openai", "codex", "grok", "xai",
    "qwen", "qwen-code", "qwen4", "kimi", "kimi-code", "moonshot", "deepseek",
    "openai_local", "local", "custom", "unknown",
})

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


def is_silence_alert_message(msg):
    """Return True only for authentic agent-to-agent Legatus silence-alert DMs."""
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
    return first_line.startswith(SILENCE_ALERT_HEADER)


def is_control_dm(msg):
    return is_triage_message(msg) or is_silence_alert_message(msg)


def should_enable_triage(cfg, principal, msg):
    """Decide whether 10m soft anomaly Senator triage should run for this turn."""
    if is_triage_message(msg) or is_silence_alert_message(msg):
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
        silence_flap_window_seconds=None,
        silence_flap_threshold=DEFAULT_SILENCE_FLAP_THRESHOLD,
        silence_recipient_throttle_seconds=DEFAULT_SILENCE_RECIPIENT_THROTTLE_SECONDS,
        silence_burst=DEFAULT_SILENCE_BURST,
        silence_burst_window_seconds=DEFAULT_SILENCE_BURST_WINDOW_SECONDS,
        verification_alert_cooldown_seconds=DEFAULT_VERIFICATION_ALERT_COOLDOWN_SECONDS,
    ):
        self.sibling_configs = dict(sibling_configs or {})
        self.clock = clock
        self.senator_cooldown_seconds = float(senator_cooldown_seconds)
        self.flap_window_seconds = float(flap_window_seconds)
        self.flap_threshold = int(flap_threshold)
        self.silence_flap_window_seconds = (
            float(silence_flap_window_seconds) if silence_flap_window_seconds is not None else None)
        self.silence_flap_threshold = int(silence_flap_threshold)
        self.silence_recipient_throttle_seconds = float(silence_recipient_throttle_seconds)
        self.silence_burst = max(1, int(silence_burst))
        self.silence_burst_window_seconds = float(silence_burst_window_seconds)
        self.verification_alert_cooldown_seconds = max(0.0, float(verification_alert_cooldown_seconds))
        self._lock = threading.Lock()
        self._in_flight_handle = None
        self._senator_cooldowns = {}
        self._worker_triggers = {}
        self._silence_triggers = {}
        self._silence_active = set()
        self._silence_recipient_until = {}
        self._silence_burst_times = deque()
        self._verification_active = set()
        self._verification_cooldown_until = {}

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

    def record_silence_cancel(self, handle, now=None):
        """Record a Tier 2 silence auto-cancel for the separate silence flap bucket."""
        ts = self.clock() if now is None else now
        with self._lock:
            self._silence_triggers.setdefault(handle, deque()).append(ts)

    def is_silence_flapping(self, handle, now=None, *, cancel_seconds=None):
        """True when >= threshold silence cancels occurred in the scaled flap window."""
        ts = self.clock() if now is None else now
        if self.silence_flap_window_seconds is not None:
            window = self.silence_flap_window_seconds
        else:
            cancel = 1800.0 if cancel_seconds is None else float(cancel_seconds)
            window = max(DEFAULT_SILENCE_BASE_FLAP_WINDOW_SECONDS, 2.5 * max(0.0, cancel))
        with self._lock:
            bucket = self._silence_triggers.get(handle)
            if not bucket:
                return False
            cutoff = ts - window
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            return len(bucket) >= self.silence_flap_threshold

    def clear_silence_flapping(self, handle):
        with self._lock:
            self._silence_triggers.pop(handle, None)

    def try_reserve_silence_alert(self, worker_handle, now=None):
        """Non-blocking per-worker alert slot plus a host sliding-window burst cap."""
        ts = self.clock() if now is None else now
        with self._lock:
            if worker_handle in self._silence_active:
                return False
            cutoff = ts - self.silence_burst_window_seconds
            while self._silence_burst_times and self._silence_burst_times[0] < cutoff:
                self._silence_burst_times.popleft()
            if len(self._silence_burst_times) >= self.silence_burst:
                return False
            self._silence_active.add(worker_handle)
            self._silence_burst_times.append(ts)
            return True

    def release_silence_alert(self, worker_handle):
        with self._lock:
            self._silence_active.discard(worker_handle)

    def silence_recipient_throttled(self, recipient, now=None):
        ts = self.clock() if now is None else now
        with self._lock:
            until = self._silence_recipient_until.get(recipient)
            if until is None or ts >= until:
                self._silence_recipient_until.pop(recipient, None)
                return False
            return True

    def reserve_silence_recipient(self, recipient, now=None, *, force=False):
        """Atomically reserve a recipient's throttle slot before any transport I/O."""
        ts = self.clock() if now is None else now
        with self._lock:
            until = self._silence_recipient_until.get(recipient)
            if not force and until is not None and ts < until:
                return False
            self._silence_recipient_until[recipient] = ts + self.silence_recipient_throttle_seconds
            return True

    def silence_throttled_handles(self, now=None):
        ts = self.clock() if now is None else now
        with self._lock:
            for handle, until in list(self._silence_recipient_until.items()):
                if ts >= until:
                    self._silence_recipient_until.pop(handle, None)
            return set(self._silence_recipient_until)

    def mark_silence_recipient(self, recipient, now=None):
        ts = self.clock() if now is None else now
        with self._lock:
            self._silence_recipient_until[recipient] = ts + self.silence_recipient_throttle_seconds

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

    def try_reserve_verification_alert(self, worker_handle, now=None):
        """Atomically reserve one per-seat verification alert slot with cooldown deduplication."""
        ts = self.clock() if now is None else now
        with self._lock:
            if worker_handle in self._verification_active:
                return False
            until = self._verification_cooldown_until.get(worker_handle)
            if until is not None and ts < until:
                return False
            self._verification_active.add(worker_handle)
            self._verification_cooldown_until[worker_handle] = ts + self.verification_alert_cooldown_seconds
            return True

    def release_verification_alert(self, worker_handle, *, retry_soon=False, now=None):
        """Release the in-flight verification alert slot; optionally shorten cooldown on send error."""
        ts = self.clock() if now is None else now
        with self._lock:
            self._verification_active.discard(worker_handle)
            if retry_soon:
                cap = min(self.verification_alert_cooldown_seconds, VERIFICATION_ALERT_FAILURE_RETRY_SECONDS)
                self._verification_cooldown_until[worker_handle] = ts + cap

    def clear_verification_alert_cooldown(self, worker_handle):
        """Reset per-seat verification alert cooldown after a healthy provider turn completes."""
        with self._lock:
            self._verification_cooldown_until.pop(worker_handle, None)


def select_senator(
    teammates,
    *,
    self_handle,
    self_host=None,
    self_local_pool_key=None,
    coordinator=None,
    now=None,
    prefer_consul=False,
    use_senator_cooldown=True,
    exclude_handles=None,
):
    """Pick the best eligible idle cloud-backed Senator/Consul.

    Default ranking stays same-host Senator first for local-pool triage.  Tier 1 silence alerts pass
    prefer_consul=True for same-host Consul -> any idle Consul -> same-host Senator -> any idle Senator.
    """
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
        if exclude_handles and handle in exclude_handles:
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
        if (use_senator_cooldown and coordinator is not None
                and coordinator.senator_on_cooldown(handle, now=now)):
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
        if prefer_consul:
            rank = (0 if role == "consul" else 1, 0 if same_host else 1, handle)
        else:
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
        f"tool_running_sec: {int(snap['tool_running_sec']) if snap.get('tool_running_sec') is not None else 'none'}",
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
        "A running tool sends no updates until it ends, so silence during tool_running_sec is normal.\n"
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


def _scalar_token(value, default="unknown", limit=48):
    if not isinstance(value, str) or not value.strip():
        return default
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "-" for ch in value.strip())
    cleaned = cleaned.strip(".-")[:limit]
    return cleaned or default


def _owner_token(value, default="unknown", limit=48):
    if not isinstance(value, str) or not value.strip():
        return default
    cleaned = "".join(ch if (ch.isalnum() or ch in "_-") else "-" for ch in value.strip())
    cleaned = cleaned.strip("-")[:limit]
    return cleaned or default


def _provider_label(value):
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    lowered = value.strip().lower()
    if lowered in KNOWN_PROVIDER_LABELS:
        return lowered
    return "custom"


def _nonneg_int(value, default=0):
    if type(value) in (int, float) and value == value and value >= 0 and value != float("inf"):
        return int(value)
    return int(default)


def _silence_cancel_sentence(cancel_seconds, cancel_state):
    if cancel_state == "paused_by_flapping":
        return "Auto-cancel is paused by the flapping guard."
    if cancel_state == "disabled" or cancel_seconds is None:
        return "Auto-cancel is disabled for this seat."
    minutes = max(1, int(round(float(cancel_seconds) / 60.0)))
    return f"Auto-cancel is scheduled at {minutes}m of silence unless activity resumes or you Break In."


def build_silence_alert(
    *,
    worker_handle,
    incident_id=None,
    snapshot=None,
    alert_seconds=900,
    cancel_seconds=1800,
    cancel_state="scheduled",
    provider="unknown",
    runtime="unknown",
    role="agent",
    guest_turn=False,
):
    """Build a bounded, scalar-only Tier 1 silence alert DM for an idle Consul/Senator.

    This message is authenticated by ``is_silence_alert_message`` on the receiver and must never
    include raw args, paths, secrets, progress text or guest content.
    """
    iid = _scalar_token(incident_id if isinstance(incident_id, str) and incident_id else secrets.token_hex(8),
                        default=secrets.token_hex(8), limit=32)
    snap = snapshot if isinstance(snapshot, dict) else {}
    silent = _nonneg_int(snap.get("silent_sec"), 0)
    elapsed = _nonneg_int(snap.get("elapsed_sec"), silent)
    pct = snap.get("context_pct")
    pct_text = str(int(pct)) if type(pct) is int else "unknown"
    streak = snap.get("repeated_tool_streak")
    streak_text = str(int(streak)) if type(streak) is int else "unavailable"
    tools = _nonneg_int(snap.get("tool_calls_completed"), 0)
    collab = "yes" if snap.get("active_collab_wait") is True else "no"
    running = snap.get("tool_running_sec")
    running_text = f"{int(running)}s" if type(running) in (int, float) else "none"
    guest = "yes" if bool(guest_turn) else "no"
    alert_text = (f"{int(alert_seconds)}s" if type(alert_seconds) is int else "disabled")
    cancel_text = (f"{int(cancel_seconds)}s" if type(cancel_seconds) is int else "disabled")
    provider_t = _provider_label(provider)
    runtime_t = _scalar_token(runtime)
    role_t = _scalar_token(role, default="agent")
    worker_t = _scalar_token(worker_handle, default="unknown", limit=64)
    lines = [
        f"{SILENCE_ALERT_HEADER} incident_id={iid}",
        f"Silence alert for seat {worker_t} ({provider_t}/{runtime_t}, role={role_t}).",
        f"No provider events for {silent}s (elapsed {elapsed}s; alert at {alert_text}; auto-cancel at {cancel_text}; "
        f"cancel_state={_scalar_token(cancel_state)}).",
        f"guest_turn={guest} context_pct={pct_text} tool_calls_completed={tools} "
        f"repeated_tool_streak={streak_text} active_collab_wait={collab} "
        f"tool_running={running_text}",
        _silence_cancel_sentence(cancel_seconds, cancel_state),
        "This is an automated control notification, not a teammate request. Inspect the stalled seat if useful, then "
        "escalate through Lyra CLI as appropriate: post in the task chat, send a targeted Break In, notify the task "
        "leader, or notify Owner. Do not reply in this direct message. End your turn with exact "
        f"{NO_REPLY} so Legatus settles it silently.",
    ]
    body = "\n".join(lines)
    if len(body) > MAX_SILENCE_ALERT_BODY_CHARS:
        body = body[:MAX_SILENCE_ALERT_BODY_CHARS - 16].rstrip() + "\n...(truncated)"
    return iid, body


def build_owner_silence_fallback(
    *,
    worker_handle,
    incident_id=None,
    snapshot=None,
    alert_seconds=900,
    cancel_seconds=1800,
    cancel_state="scheduled",
    provider="unknown",
    runtime="unknown",
    role="agent",
    guest_turn=False,
    owner_only=False,
):
    """Plain-prose Owner fallback that stays clear of Agent policy-hook rejections.

    It deliberately has no bracketed header, no question mark, no paths/hostnames/secrets and ends in a period.
    """
    iid = _scalar_token(incident_id if isinstance(incident_id, str) and incident_id else secrets.token_hex(8),
                        default=secrets.token_hex(8), limit=32)
    short_id = _owner_token(iid[:8], default="unknown", limit=8)
    snap = snapshot if isinstance(snapshot, dict) else {}
    silent = _nonneg_int(snap.get("silent_sec"), 0)
    elapsed = _nonneg_int(snap.get("elapsed_sec"), silent)
    silent_min = max(1, int(round(silent / 60.0))) if silent else 0
    elapsed_min = max(0, int(round(elapsed / 60.0)))
    pct = snap.get("context_pct")
    pct_text = str(int(pct)) if type(pct) is int else "unknown"
    tools = _nonneg_int(snap.get("tool_calls_completed"), 0)
    guest = "yes" if bool(guest_turn) else "no"
    provider_t = _provider_label(provider)
    runtime_t = _owner_token(runtime)
    role_t = _owner_token(role, default="agent")
    worker_t = _owner_token(worker_handle, default="unknown", limit=64)
    cancel_sentence = _silence_cancel_sentence(cancel_seconds, cancel_state)
    notice = "" if owner_only else " No idle Consul or Senator was available to notify."
    body = (
        f"Silence alert: seat {worker_t} ({provider_t}/{runtime_t}, role={role_t}) has had no provider activity "
        f"for {silent_min}m ({elapsed_min}m elapsed, guest_turn={guest}, context={pct_text}, tools={tools}, "
        f"incident {short_id}).{notice} {cancel_sentence}"
    )
    body = body.replace("?", ".").replace("？", ".")
    if not body.endswith("."):
        body = body.rstrip(".") + "."
    return iid, body


def _accepts_timeout(fn):
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "timeout" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


async def _bounded_transport(fn, *args, timeout, **kwargs):
    budget = float(timeout)
    if budget <= 0:
        raise asyncio.TimeoutError
    if _accepts_timeout(fn):
        kwargs["timeout"] = budget
    return await asyncio.wait_for(asyncio.to_thread(fn, *args, **kwargs), timeout=budget)


async def run_silence_alert(
    *,
    client,
    worker_handle,
    self_host,
    self_local_pool_key,
    coordinator,
    snapshot=None,
    provider="unknown",
    runtime="unknown",
    role="agent",
    guest_turn=False,
    alert_seconds=900,
    cancel_seconds=1800,
    cancel_state="scheduled",
    incident_id=None,
    owner_only=False,
    timeout_seconds=DEFAULT_SILENCE_ALERT_SEND_TIMEOUT_SECONDS,
    clock=time.monotonic,
):
    """Best-effort Tier 1 alert: Consul-first idle peer, then hook-safe Owner fallback.

    Never raises on send/policy failures so Tier 2 auto-cancel can proceed independently.
    Recipient throttle slots are reserved atomically before transport I/O, every transport
    operation shares the alert deadline, and an ambiguous peer send never double-delivers to Owner.
    Returns (outcome, detail).
    """
    if client is None:
        return "SKIP", "no_client"
    if coordinator is None:
        return "SKIP", "no_coordinator"
    reserve_key = f"{worker_handle}:flap" if owner_only else worker_handle
    if not coordinator.try_reserve_silence_alert(reserve_key, now=clock()):
        return "SKIP", "alert_busy_or_burst"
    iid = _scalar_token(incident_id if isinstance(incident_id, str) and incident_id else secrets.token_hex(8),
                        default=secrets.token_hex(8), limit=32)
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))

    def remaining():
        return deadline - time.monotonic()

    try:
        selected = None
        if not owner_only:
            rem = remaining()
            if rem <= 0:
                return "TIMEOUT", "lookup_budget"
            mates = None
            try:
                res = await _bounded_transport(client.teammates, timeout=rem)
                mates = res.get("teammates") if isinstance(res, dict) else None
            except (asyncio.TimeoutError, TimeoutError, LyraError, OSError, ValueError):
                mates = None
            if mates is not None:
                for _attempt in range(4):
                    selected = select_senator(
                        mates,
                        self_handle=worker_handle,
                        self_host=self_host,
                        self_local_pool_key=self_local_pool_key,
                        coordinator=coordinator,
                        now=clock(),
                        prefer_consul=True,
                        use_senator_cooldown=False,
                        exclude_handles=coordinator.silence_throttled_handles(now=clock()),
                    )
                    if not selected:
                        break
                    if coordinator.reserve_silence_recipient(selected, now=clock()):
                        break
                    selected = None

        if selected:
            rem = remaining()
            if rem <= 0:
                return "TIMEOUT", "peer_budget"
            _iid, body = build_silence_alert(
                worker_handle=worker_handle,
                incident_id=iid,
                snapshot=snapshot,
                alert_seconds=alert_seconds,
                cancel_seconds=cancel_seconds,
                cancel_state=cancel_state,
                provider=provider,
                runtime=runtime,
                role=role,
                guest_turn=guest_turn,
            )
            try:
                await _bounded_transport(
                    client.send, selected, body, timeout=rem, mode="queue",
                    client_msg_id=f"watchdog-silence-{worker_handle}-{iid}",
                )
                return "ALERTED", selected
            except asyncio.TimeoutError:
                # The peer may have committed the message; never double-deliver to Owner.
                return "TIMEOUT", selected
            except LyraError as exc:
                if exc.status in (0, 408, 429) or 500 <= exc.status < 600:
                    return "FAILED", f"peer_ambiguous:{exc.status}"
                # Explicit client-side rejection is safe to fall back to Owner.
            except (OSError, TimeoutError) as exc:
                return "FAILED", f"peer_ambiguous:{type(exc).__name__}"
            except ValueError:
                pass
            except Exception as exc:
                return "FAILED", f"peer_ambiguous:{type(exc).__name__}"

        rem = remaining()
        if rem <= 0:
            return "TIMEOUT", "owner_budget"
        if not coordinator.reserve_silence_recipient("owner", now=clock(), force=owner_only):
            return "SKIP", "owner_throttled"
        _iid, body = build_owner_silence_fallback(
            worker_handle=worker_handle,
            incident_id=iid,
            snapshot=snapshot,
            alert_seconds=alert_seconds,
            cancel_seconds=cancel_seconds,
            cancel_state=cancel_state,
            provider=provider,
            runtime=runtime,
            role=role,
            guest_turn=guest_turn,
            owner_only=owner_only,
        )
        rem = remaining()
        if rem <= 0:
            return "TIMEOUT", "owner_budget"
        msgid = (
            f"watchdog-silence-flap-{worker_handle}-{iid}" if owner_only
            else f"watchdog-silence-owner-{worker_handle}-{iid}"
        )
        try:
            await _bounded_transport(
                client.send, "owner", body, timeout=rem, mode="queue", client_msg_id=msgid,
            )
            return "OWNER_FALLBACK", "owner"
        except asyncio.TimeoutError:
            return "TIMEOUT", "owner"
        except (LyraError, OSError, ValueError, TimeoutError) as exc:
            return "FAILED", f"owner:{type(exc).__name__}"
        except Exception as exc:
            return "FAILED", f"owner:{type(exc).__name__}"
    finally:
        coordinator.release_silence_alert(reserve_key)


def build_owner_verification_alert(
    *,
    worker_handle,
    incident_id=None,
    provider="unknown",
    runtime="unknown",
    role="agent",
    category="account_verification",
    source="provider_error",
    guest_turn=False,
):
    """Build a hook-safe, redacted Owner DM alert for a provider verification/CAPTCHA gate.

    Uses strictly allow-listed scalar tokens (zero raw provider text, URLs, paths, hostnames,
    or guest input), has no bracketed header or question mark, and ends in a period.
    """
    iid = _scalar_token(
        incident_id if isinstance(incident_id, str) and incident_id else secrets.token_hex(8),
        default=secrets.token_hex(8), limit=32,
    )
    short_id = _owner_token(iid[:8], default="unknown", limit=8)
    provider_t = _provider_label(provider)
    runtime_t = _owner_token(runtime)
    role_t = _owner_token(role, default="agent")
    worker_t = _owner_token(worker_handle, default="unknown", limit=64)
    cat_t = category if category in KNOWN_VERIFICATION_CATEGORIES else "account_verification"
    src_t = source if source in KNOWN_VERIFICATION_SOURCES else "provider_error"
    gate_label = "a CAPTCHA or human-verification challenge" if cat_t == "captcha" else "an account verification prompt"
    guest_clause = " during a Guest turn" if guest_turn else ""
    body = (
        f"Verification required: seat {worker_t} ({provider_t}/{runtime_t}, role={role_t}) hit "
        f"{gate_label}{guest_clause} via {src_t} (incident {short_id}). "
        "Raw provider output and URLs were withheld from chat. "
        "Please complete provider verification on the host so this seat can resume."
    )
    body = body.replace("?", ".").replace("？", ".")
    if not body.endswith("."):
        body = body.rstrip(".") + "."
    return iid, body


async def run_verification_alert(
    *,
    client,
    worker_handle,
    coordinator,
    provider="unknown",
    runtime="unknown",
    role="agent",
    category="account_verification",
    source="provider_error",
    guest_turn=False,
    incident_id=None,
    timeout_seconds=DEFAULT_VERIFICATION_ALERT_SEND_TIMEOUT_SECONDS,
    clock=time.monotonic,
):
    """Best-effort immediate Owner DM alert for provider verification gates (deduped + cooldown-bounded).

    Never raises so failure settlement and backoff proceed cleanly even if the board is unreachable.
    Returns ``(outcome, detail)``.
    """
    if client is None:
        return "SKIP", "no_client"
    if coordinator is None:
        return "SKIP", "no_coordinator"
    if not coordinator.try_reserve_verification_alert(worker_handle, now=clock()):
        return "SKIP", "cooldown_or_busy"
    iid, body = build_owner_verification_alert(
        worker_handle=worker_handle,
        incident_id=incident_id,
        provider=provider,
        runtime=runtime,
        role=role,
        category=category,
        source=source,
        guest_turn=guest_turn,
    )
    retry_soon = False
    try:
        await _bounded_transport(
            client.send,
            "owner",
            body,
            timeout=max(0.0, float(timeout_seconds)),
            mode="queue",
            client_msg_id=f"watchdog-verification-{worker_handle}-{iid}",
        )
        return "ALERTED", "owner"
    except (asyncio.TimeoutError, TimeoutError):
        # An ambiguous timeout may have committed the message; keep the full cooldown to prevent duplicates.
        return "TIMEOUT", "owner"
    except LyraError as exc:
        # Retry soon only on explicit non-commit rate limiting (429). Ambiguous outcomes (0, 408, 5xx)
        # and permanent rejections (400/401/403/404) keep the full cooldown.
        if exc.status == 429:
            retry_soon = True
        return "FAILED", f"owner:{exc.status}"
    except OSError as exc:
        # Non-timeout local/connect OSError (e.g. ConnectionRefusedError) never committed; retry soon.
        retry_soon = True
        return "FAILED", f"owner:{type(exc).__name__}"
    except Exception as exc:
        return "FAILED", f"owner:{type(exc).__name__}"
    finally:
        coordinator.release_verification_alert(worker_handle, retry_soon=retry_soon, now=clock())
