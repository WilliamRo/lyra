"""Local-model context calibration and deterministic loop/stall guardrails."""
import hashlib
import json
import secrets
import time


HIGH_CTX_PCT = 85
PINNED_CTX_PCT = 90
HIGH_CTX_REPEAT_LIMIT = 3
PINNED_CTX_STALL_SECONDS = 180.0
TOOL_REPEAT_LIMIT = 5
DOUBLE_STALL_SILENT_SECONDS = 300.0
DOUBLE_STALL_RECHECK_SECONDS = 30.0
MAX_ACTIVE_TOOLS = 64


def effective_context_size(acp_size, local_context_tokens):
    """Clamp ACP's nominal context window to the verified local inference slot size."""
    acp_ok = type(acp_size) is int and acp_size > 0
    local_ok = type(local_context_tokens) is int and local_context_tokens > 0
    if acp_ok and local_ok:
        return min(acp_size, local_context_tokens)
    if local_ok:
        return local_context_tokens
    if acp_ok:
        return acp_size
    return None


def calibrated_context_pct(used, acp_size, local_context_tokens=None):
    """Compute rounded integer context utilization percentage with local slot calibration."""
    if type(used) is not int:
        return None
    size = effective_context_size(acp_size, local_context_tokens)
    if size is None:
        return None
    return (100 * min(size, max(0, used)) + size // 2) // size


def local_slot_confirmed_idle(info):
    """Return True only when local_pool telemetry affirmatively confirms the slot is idle/offline."""
    if not isinstance(info, dict):
        return False
    if info.get("runtime_status") in ("offline", "sleeping"):
        return True
    slots_busy = info.get("slots_busy")
    return slots_busy is not None and type(slots_busy) is int and slots_busy == 0


def _tool_hash(tool_kind, target, program, intent, outcome, guardrail_key=""):
    fields = [
        str(tool_kind or "other"),
        str(target or ""),
        str(program or ""),
        str(intent or ""),
        str(outcome or ""),
    ]
    if guardrail_key:
        fields.append(str(guardrail_key))
    payload = json.dumps(fields, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class SideChannelGuardrail:
    """Independent of local-model loop heuristics. Time from observing actual CLI activity."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.since = None

    def check(self, state, *, waiting=0, context_pct=None):
        if not state or not (state.get("side_channel_post_at") is not None or state["blocks"] >= 2):
            return None
        now = self.clock()
        if self.since is None:
            self.since = now
        grace = 60 if waiting > 0 or (context_pct is not None and context_pct >= 80) else 180
        if now - self.since >= grace:
            return "watchdog_sidechannel_loop"
        return None


class TurnGuardrail:
    """Deterministic behavior-based loop and stall detector for one active turn."""

    def __init__(
        self,
        *,
        clock=time.monotonic,
        enabled=True,
        high_ctx_pct=HIGH_CTX_PCT,
        pinned_ctx_pct=PINNED_CTX_PCT,
        high_ctx_repeat_limit=HIGH_CTX_REPEAT_LIMIT,
        pinned_ctx_stall_seconds=PINNED_CTX_STALL_SECONDS,
        tool_repeat_limit=TOOL_REPEAT_LIMIT,
        double_stall_silent_seconds=DOUBLE_STALL_SILENT_SECONDS,
        double_stall_recheck_seconds=DOUBLE_STALL_RECHECK_SECONDS,
        max_turn_seconds=None,
    ):
        self.clock = clock
        self.enabled = bool(enabled)
        self.high_ctx_pct = high_ctx_pct
        self.pinned_ctx_pct = pinned_ctx_pct
        self.high_ctx_repeat_limit = high_ctx_repeat_limit
        self.pinned_ctx_stall_seconds = pinned_ctx_stall_seconds
        self.tool_repeat_limit = tool_repeat_limit
        self.double_stall_silent_seconds = double_stall_silent_seconds
        self.double_stall_recheck_seconds = double_stall_recheck_seconds
        self.max_turn_seconds = max_turn_seconds
        self.started_at = self.clock()

        # B1: context-ceiling non-convergence tracking.
        self._last_ctx_pct = None
        self._high_ctx_cycles = 0
        self._pinned_ctx_since = None

        # B2: SHA-256 repeated tool/failure loop tracking (no raw args retained).
        self._active_tools = {}
        self._last_tool_sig = None
        self._tool_repeat_count = 0
        self._seen_ok_sigs = set()
        self._tool_calls_completed = 0
        self._last_distinct_ok_at = self.started_at

        # B3: double-stall (silent ACP + confirmed idle local slot) tracking.
        self._stall_started_at = None
        self._stall_last_probe_trigger = None
        self._stall_last_sampled_at = None
        self._stall_idle_checks = 0
        self._stall_last_idle_check_at = None

        self.triggered_reason = None

    def _reset_stall(self):
        self._stall_started_at = None
        self._stall_last_probe_trigger = None
        self._stall_last_sampled_at = None
        self._stall_idle_checks = 0
        self._stall_last_idle_check_at = None

    def _has_active_collab_wait(self):
        return any(info.get("guardrail_tag") == "collab_wait" for info in self._active_tools.values())

    def _record_tool_outcome(self, tool_kind, target, program, intent, outcome,
                             *, guardrail_key="", guardrail_tag=""):
        sig = _tool_hash(tool_kind, target, program, intent, outcome, guardrail_key=guardrail_key)
        self._tool_calls_completed += 1
        if guardrail_tag == "collab_wait" and outcome == "ok":
            # Healthy polling waits on sub-agents are legitimate progress rather than a repeat loop
            # or context-ceiling stagnation, even across repeated identical polls.
            self._last_tool_sig = sig
            self._tool_repeat_count = 0
            self._seen_ok_sigs.add(sig)
            self._last_distinct_ok_at = self.clock()
            self._high_ctx_cycles = 0
            self._pinned_ctx_since = None
            return
        if sig == self._last_tool_sig:
            self._tool_repeat_count += 1
        else:
            self._last_tool_sig = sig
            self._tool_repeat_count = 1
        if outcome == "ok" and sig not in self._seen_ok_sigs:
            self._seen_ok_sigs.add(sig)
            self._last_distinct_ok_at = self.clock()
            # Genuine new distinct completed tool work resets context-ceiling stagnation.
            self._high_ctx_cycles = 0
            self._pinned_ctx_since = None
        if self._tool_repeat_count >= self.tool_repeat_limit and self.triggered_reason is None:
            self.triggered_reason = "watchdog_loop"

    def on_usage(self, context_pct, now=None):
        """Record a calibrated context utilization reading."""
        if not self.enabled or type(context_pct) is not int:
            return self.triggered_reason
        ts = self.clock() if now is None else now
        self._last_ctx_pct = context_pct
        if self._has_active_collab_wait():
            if context_pct < self.high_ctx_pct:
                self._high_ctx_cycles = 0
                self._pinned_ctx_since = None
            elif context_pct < self.pinned_ctx_pct:
                self._pinned_ctx_since = None
            return self.triggered_reason
        if context_pct >= self.high_ctx_pct:
            self._high_ctx_cycles += 1
            if context_pct >= self.pinned_ctx_pct:
                if self._pinned_ctx_since is None:
                    self._pinned_ctx_since = ts
            else:
                self._pinned_ctx_since = None
        else:
            self._high_ctx_cycles = 0
            self._pinned_ctx_since = None
        if (self._last_ctx_pct >= self.high_ctx_pct
                and self._high_ctx_cycles >= self.high_ctx_repeat_limit
                and self.triggered_reason is None):
            self.triggered_reason = "watchdog_loop"
        return self.triggered_reason

    def on_event(self, event):
        """Observe a normalized ACP/Codex event during an active turn."""
        if not self.enabled or not isinstance(event, dict):
            return self.triggered_reason
        kind = event.get("kind")
        g_key = event.get("_guardrail_key")
        g_key = g_key if isinstance(g_key, str) else ""
        g_tag = event.get("_guardrail_tag")
        g_tag = g_tag if isinstance(g_tag, str) else ""
        if kind == "tool.started":
            ident = event.get("id")
            if isinstance(ident, str) and ident:
                if len(self._active_tools) >= MAX_ACTIVE_TOOLS:
                    oldest = next(iter(self._active_tools))
                    self._active_tools.pop(oldest, None)
                self._active_tools[ident] = {
                    "tool_kind": event.get("tool_kind") or event.get("name") or "other",
                    "target": event.get("target") or "",
                    "program": event.get("program") or "",
                    "intent": event.get("intent") or "",
                    "guardrail_key": g_key,
                    "guardrail_tag": g_tag,
                }
        elif kind == "tool.program":
            info = self._active_tools.get(event.get("id"))
            if info is not None and event.get("program"):
                info["program"] = event["program"]
        elif kind == "tool.intent":
            info = self._active_tools.get(event.get("id"))
            if info is not None:
                if event.get("tool_kind"):
                    info["tool_kind"] = event["tool_kind"]
                if event.get("target"):
                    info["target"] = event["target"]
                if event.get("intent"):
                    info["intent"] = event["intent"]
                if g_key:
                    info["guardrail_key"] = g_key
                if g_tag:
                    info["guardrail_tag"] = g_tag
        elif kind == "tool.finished":
            ident = event.get("id")
            info = self._active_tools.pop(ident, None) or {}
            if g_key:
                info["guardrail_key"] = g_key
            if g_tag:
                info["guardrail_tag"] = g_tag
            outcome = "ok" if event.get("ok") else "failed"
            self._record_tool_outcome(
                info.get("tool_kind") or "other",
                info.get("target") or "",
                info.get("program") or "",
                info.get("intent") or "",
                outcome,
                guardrail_key=info.get("guardrail_key") or "",
                guardrail_tag=info.get("guardrail_tag") or "",
            )
        elif kind == "approval.decided" and (
            event.get("denied") is True or (event.get("denied") is None and event.get("granted") is False)
        ):
            ident = event.get("id")
            info = self._active_tools.pop(ident, None) or {}
            if g_key:
                info["guardrail_key"] = g_key
            if g_tag:
                info["guardrail_tag"] = g_tag
            self._record_tool_outcome(
                event.get("tool_kind") or event.get("tool") or info.get("tool_kind") or "other",
                info.get("target") or "",
                info.get("program") or "",
                info.get("intent") or "",
                "denied",
                guardrail_key=info.get("guardrail_key") or "",
                guardrail_tag=info.get("guardrail_tag") or "",
            )
        return self.triggered_reason

    def wants_local_probe(self, now=None, *, acp_silent_sec=None):
        """Return True when B3 needs a fresh non-blocking passive local_pool probe."""
        if not self.enabled or self.triggered_reason is not None:
            return False
        if acp_silent_sec is None or acp_silent_sec < self.double_stall_silent_seconds:
            return False
        ts = self.clock() if now is None else now
        if self._stall_started_at is None:
            self._stall_started_at = ts
        ref = self._stall_last_probe_trigger
        if self._stall_last_idle_check_at is not None and (ref is None or self._stall_last_idle_check_at > ref):
            ref = self._stall_last_idle_check_at
        if ref is None or ts - ref >= self.double_stall_recheck_seconds:
            self._stall_last_probe_trigger = ts
            return True
        return False

    def check(self, now=None, *, acp_silent_sec=None, local_pool_info=None, local_sampled_at=None):
        """Evaluate time-based B1/B3 and optional max_turn_seconds rules; return cancel reason or None."""
        if not self.enabled:
            return None
        if self.triggered_reason is not None:
            return self.triggered_reason
        ts = self.clock() if now is None else now

        # B1b: pinned at >= 90% context without distinct tool completion for >= 180s.
        if (not self._has_active_collab_wait()
                and self._pinned_ctx_since is not None
                and ts - self._pinned_ctx_since >= self.pinned_ctx_stall_seconds):
            self.triggered_reason = "watchdog_loop"
            return self.triggered_reason

        # B3: silent ACP (>= 300s) + two consecutive fresh passive local-slot idle confirmations (>= 30s apart).
        if acp_silent_sec is None or acp_silent_sec < self.double_stall_silent_seconds:
            self._reset_stall()
        else:
            if self._stall_started_at is None:
                self._stall_started_at = ts
            fresh_sample = (
                local_sampled_at is not None
                and local_sampled_at >= self._stall_started_at
                and (self._stall_last_sampled_at is None or local_sampled_at > self._stall_last_sampled_at)
            )
            if fresh_sample:
                self._stall_last_sampled_at = local_sampled_at
                if local_slot_confirmed_idle(local_pool_info):
                    if (self._stall_last_idle_check_at is None
                            or ts - self._stall_last_idle_check_at >= self.double_stall_recheck_seconds):
                        self._stall_idle_checks += 1
                        self._stall_last_idle_check_at = ts
                        if self._stall_idle_checks >= 2:
                            self.triggered_reason = "watchdog_stall"
                            return self.triggered_reason
                else:
                    # Local inference server is actively working (e.g. prefilling/thinking): reset idle streak.
                    self._stall_idle_checks = 0
                    self._stall_last_idle_check_at = None

        # Optional loose ultimate safety backstop (disabled unless explicitly configured).
        if self.max_turn_seconds is not None and ts - self.started_at >= self.max_turn_seconds:
            self.triggered_reason = "watchdog_timeout"
            return self.triggered_reason

        return None

    def snapshot(self, now=None, *, acp_silent_sec=None):
        """Return safe scalar diagnostic metrics for Senator anomaly triage (zero raw args/paths)."""
        ts = self.clock() if now is None else now
        return {
            "elapsed_sec": max(0.0, ts - self.started_at),
            "context_pct": self._last_ctx_pct,
            "acp_silent_sec": acp_silent_sec,
            "tool_calls_completed": self._tool_calls_completed,
            "repeated_tool_streak": self._tool_repeat_count,
            "high_ctx_cycles": self._high_ctx_cycles,
            "seconds_since_distinct_tool": max(0.0, ts - self._last_distinct_ok_at),
        }

    def evaluate_post_triage(self, now=None, *, acp_silent_sec=None, local_pool_info=None, local_sampled_at=None):
        """Deterministic fallback evaluation when Senator triage is unavailable, NO_ACCESS, or timed out."""
        ts = self.clock() if now is None else now
        trip = self.check(
            ts,
            acp_silent_sec=acp_silent_sec,
            local_pool_info=local_pool_info,
            local_sampled_at=local_sampled_at,
        )
        if trip is not None:
            return trip
        if not self.enabled:
            return None
        # Post-10m high-context stagnation without new distinct tool progress -> watchdog_loop.
        if (not self._has_active_collab_wait()
                and self._last_ctx_pct is not None and self._last_ctx_pct >= self.high_ctx_pct
                and ts - self._last_distinct_ok_at >= self.pinned_ctx_stall_seconds):
            self.triggered_reason = "watchdog_loop"
            return self.triggered_reason
        # Post-10m silent ACP (>= 180s) + fresh confirmed idle local slot -> watchdog_stall.
        if (acp_silent_sec is not None and acp_silent_sec >= self.pinned_ctx_stall_seconds
                and local_sampled_at is not None and local_sampled_at >= self.started_at
                and local_slot_confirmed_idle(local_pool_info)):
            self.triggered_reason = "watchdog_stall"
            return self.triggered_reason
        return None


SILENCE_ACTION_ALERT = "alert"
SILENCE_ACTION_CANCEL = "cancel"
SILENCE_CANCEL_REASON = "watchdog_cloud_stall"
DEFAULT_SILENCE_ALERT_SECONDS = 900
DEFAULT_SILENCE_CANCEL_SECONDS = 1800


class SilenceGuard:
    """Two-tier provider event-stream silence protection independent of local_pool/guardrails.

    The session computes ``silent_sec`` from the adapter's ``last_update`` anchor.  This guard
    owns direct event tracking so Codex ``collab_wait`` pauses and diagnostic tool counts work
    even when the opt-in B1/B2 ``TurnGuardrail`` is disabled.
    """

    def __init__(
        self,
        *,
        clock=time.monotonic,
        enabled=True,
        alert_seconds=DEFAULT_SILENCE_ALERT_SECONDS,
        cancel_seconds=DEFAULT_SILENCE_CANCEL_SECONDS,
    ):
        self.clock = clock
        self.enabled = bool(enabled)
        self.alert_seconds = alert_seconds
        self.cancel_seconds = cancel_seconds
        self.started_at = self.clock()
        self._active_tools = {}
        self._tool_calls_completed = 0
        self._alerted = False
        self._cancelled = False
        self._incident_id = None
        self._last_alert_at = None
        self._last_cancel_at = None

    @property
    def incident_id(self):
        return self._incident_id

    @property
    def alerted(self):
        return self._alerted

    @property
    def cancelled(self):
        return self._cancelled

    @property
    def tool_calls_completed(self):
        return self._tool_calls_completed

    def on_event(self, event):
        """Consume normalized adapter events for collab_wait and completed-tool diagnostics."""
        if not isinstance(event, dict):
            return
        kind = event.get("kind")
        g_tag = event.get("_guardrail_tag")
        g_tag = g_tag if isinstance(g_tag, str) else ""
        ident = event.get("id")
        if kind == "tool.started":
            if isinstance(ident, str) and ident:
                if len(self._active_tools) >= MAX_ACTIVE_TOOLS:
                    oldest = next(iter(self._active_tools))
                    self._active_tools.pop(oldest, None)
                self._active_tools[ident] = g_tag
        elif kind == "tool.intent":
            if isinstance(ident, str) and ident in self._active_tools and g_tag:
                self._active_tools[ident] = g_tag
        elif kind == "tool.finished" or (
                kind == "approval.decided" and (
                    event.get("denied") is True
                    or (event.get("denied") is None and event.get("granted") is False)
                )):
            if isinstance(ident, str):
                self._active_tools.pop(ident, None)
            self._tool_calls_completed += 1

    def active_collab_wait(self):
        return any(tag == "collab_wait" for tag in self._active_tools.values())

    def note_activity(self, now=None):
        """A genuine provider activity update closes the current alert episode."""
        self._alerted = False
        self._incident_id = None

    def mark_timed_out(self, now=None):
        self._cancelled = True
        self._last_cancel_at = self.clock() if now is None else now

    def check(self, now=None, *, silent_sec=0.0, elapsed_sec=None, collab_wait=None, context_pct=None):
        """Return 'alert' or 'cancel' when a tier boundary is first crossed, else None."""
        if not self.enabled:
            return None
        if collab_wait is None:
            collab_wait = self.active_collab_wait()
        if collab_wait:
            return None
        ts = self.clock() if now is None else now
        silent = max(0.0, float(silent_sec or 0.0))
        if (self.alert_seconds is not None and not self._alerted
                and silent >= float(self.alert_seconds)):
            self._alerted = True
            self._last_alert_at = ts
            if self._incident_id is None:
                self._incident_id = secrets.token_hex(8)
            return SILENCE_ACTION_ALERT
        if (self.cancel_seconds is not None and not self._cancelled
                and silent >= float(self.cancel_seconds)):
            self._cancelled = True
            self._last_cancel_at = ts
            return SILENCE_ACTION_CANCEL
        return None

    def snapshot(self, now=None, *, silent_sec=0.0, elapsed_sec=None, context_pct=None,
                 repeated_tool_streak=None):
        ts = self.clock() if now is None else now
        elapsed = max(0.0, ts - self.started_at) if elapsed_sec is None else max(0.0, float(elapsed_sec))
        return {
            "elapsed_sec": elapsed,
            "silent_sec": max(0.0, float(silent_sec or 0.0)),
            "context_pct": context_pct if type(context_pct) is int else None,
            "tool_calls_completed": self._tool_calls_completed,
            "repeated_tool_streak": repeated_tool_streak if type(repeated_tool_streak) is int else None,
            "active_collab_wait": self.active_collab_wait(),
            "incident_id": self._incident_id,
        }
