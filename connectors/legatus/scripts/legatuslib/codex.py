"""Codex app-server over stdio. Each operation owns one thread and one turn."""
import asyncio
import hashlib
import json
import logging
import math
import re
import time
from pathlib import Path

from . import private_progress
from .connector import model_adapter
from .events import ThoughtHeadline, normalize
from .guardrails import PROVIDER_STEP, ActiveTools
from .jsonrpc import Connection, ResumeFrameTooLarge, RpcError, TransportError, thread_log_id
from .models import ModelChoices
from .quota import MAX_AGE, Sample, openai_identity
from .verification import VERIFICATION_ERROR_KIND, detect_provider_error_verification, extract_error_text


LOG = logging.getLogger(__name__)
_TRANSIENT_ERROR_KINDS = frozenset({"quota", "auth_required", "upstream", VERIFICATION_ERROR_KIND})
_UPSTREAM_ERROR_INFO = frozenset({
    "serverOverloaded",
    "httpConnectionFailed",
    "internalServerError",
    "responseTooManyFailedAttempts",
})
_ALLOWED_CODEX_ERROR_INFO = frozenset({
    "contextWindowExceeded",
    "usageLimitExceeded",
    "rateLimitExceeded",
    "httpConnectionFailed",
    "responseStreamConnectionFailed",
    "responseStreamDisconnected",
    "responseTooManyFailedAttempts",
    "badRequest",
    "unauthorized",
    "sandboxError",
    "internalServerError",
    "serverOverloaded",
    "threadRollbackFailed",
    "invalidRequest",
    "modelNotFound",
    "unsupportedModel",
    "threadNotFound",
    "other",
})
_ALLOWED_ERROR_CODES = frozenset({
    "bad_request",
    "invalid_request_error",
    "model_not_found",
    "unsupported_model",
    "context_length_exceeded",
    "rate_limit_exceeded",
    "insufficient_quota",
    "authentication_error",
    "invalid_api_key",
    "permission_error",
    "not_found_error",
    "thread_not_found",
    "server_error",
    "service_unavailable",
    "overloaded",
})
_DIAG_MAX_LEN = 64
# Cumulative counters of tokenUsage.total. Input includes cached input, and output includes reasoning.
_TOKEN_FIELDS = ("inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens")
_GUARDRAIL_OTHER_KINDS = frozenset({"collabAgentToolCall", "mcpToolCall", "dynamicToolCall", "imageGeneration"})
_COLLAB_WAIT_TOOLS = frozenset({
    "wait",
    "waitagent",
    "waitagents",
    "waitforagent",
    "waitforagents",
    "poll",
    "pollagent",
    "pollagents",
    "status",
    "getstatus",
    "agentstatus",
    "getagentstatus",
})
_MAX_GUARDRAIL_ITEMS = 64


def _digest_text(text):
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _digest_value(value, *, depth=0):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return _digest_text(value)
    if depth >= 4:
        return _digest_text(type(value).__name__)
    if isinstance(value, (list, tuple)):
        return ["list", len(value), [_digest_value(v, depth=depth + 1) for v in value[:32]]]
    if isinstance(value, dict):
        items = sorted((str(k), v) for k, v in value.items())
        return ["dict", len(items), [[_digest_text(k), _digest_value(v, depth=depth + 1)] for k, v in items[:32]]]
    return _digest_text(str(value))


def _summarize_agents_states(states):
    if isinstance(states, dict):
        items = sorted((str(k), v) for k, v in states.items())
        rows = []
        for tid, st in items[:32]:
            if isinstance(st, dict):
                entry = {"id": _digest_text(tid)}
                if type(st.get("exitCode")) is int:
                    entry["exitCode"] = st["exitCode"]
                matched = False
                for key in ("status", "state", "phase", "error", "message", "output", "result"):
                    if st.get(key) is not None:
                        entry[key] = _digest_value(st[key], depth=1)
                        matched = True
                if not matched:
                    entry["raw"] = _digest_value(st, depth=1)
                rows.append(entry)
            else:
                rows.append([_digest_text(tid), _digest_value(st, depth=1)])
        return ["agents_dict", len(items), rows]
    if isinstance(states, list):
        return ["agents_list", len(states), [_digest_value(v, depth=1) for v in states[:32]]]
    return _digest_value(states)


def _collab_tool_norm(value):
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    return re.sub(r"[\s_-]+", "", stripped.lower()) if stripped else ""
_PUBLIC_MODELS = {
    m: m for m in (
        "gpt-4o", "gpt-4o-mini",
        "gpt-4.1", "gpt-4.1-mini", "gpt-4.1-nano",
        "gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-5-pro", "gpt-5-codex",
        "gpt-5.1", "gpt-5.1-codex", "gpt-5.1-codex-mini", "gpt-5.1-codex-max",
        "gpt-5.2", "gpt-5.2-codex", "gpt-5.2-pro",
        "gpt-5.3-codex", "gpt-5.3-codex-spark",
        "gpt-5.4", "gpt-5.4-mini", "gpt-5.4-nano", "gpt-5.4-pro", "gpt-5.4-codex",
        "gpt-5.5",
        "gpt-6.1-sol", "gpt-6.2-astra",
        "gpt-oss-20b", "gpt-oss-120b",
        "o1", "o1-mini", "o1-pro", "o3", "o3-mini", "o3-pro", "o4-mini", "o4-mini-high",
        "codex-1", "codex-mini", "codex-mini-latest",
    )
}
_PUBLIC_EFFORTS = {
    e: e for e in ("none", "off", "default", "on", "minimal", "low", "medium", "high", "xhigh", "max")
}


def _safe_model_tag(value):
    if not isinstance(value, str) or not value:
        return "-"
    return _PUBLIC_MODELS.get(value, "custom")


def _safe_effort_tag(value):
    if not isinstance(value, str) or not value:
        return "-"
    return _PUBLIC_EFFORTS.get(value.lower(), "custom")


def _token_total(value):
    if not isinstance(value, dict):
        return None
    total = {key: value.get(key) for key in _TOKEN_FIELDS}
    if any(type(count) is not int or count < 0 for count in total.values()):
        return None
    return total


def rate_metrics(payload):
    def metrics(snapshot):
        result = []
        for key in ("primary", "secondary"):
            window = snapshot.get(key)
            if not isinstance(window, dict):
                continue
            duration = window.get("windowDurationMins")
            name = "5-hour window" if duration == 300 else "Weekly window" if duration == 10080 else None
            used = window.get("usedPercent")
            if not name or type(used) not in (float, int) or not math.isfinite(used) or not 0 <= used <= 100:
                continue
            # Task #264: the window length lets the board pace the bar without guessing from the name.
            row = dict(name=name, used_pct=round(used, 1), remaining_pct=round(100 - used, 1), window_sec=duration * 60)
            reset = window.get("resetsAt")
            if type(reset) in (int, float) and math.isfinite(reset) and reset > 0:
                row["resets_at"] = str(int(reset / 1000 if reset > 1e11 else reset))
            result.append(row)
        return result
    by_id = payload.get("rateLimitsByLimitId")
    if not isinstance(by_id, dict):
        by_id = {}
    for snapshot in (payload.get("rateLimits"), by_id.get("codex")):
        if isinstance(snapshot, dict) and snapshot.get("limitId") in (None, "codex"):
            rows = metrics(snapshot)
            if rows:
                return rows
    return []


def _parse_error(error):
    if not isinstance(error, dict):
        return None, None, None, None
    info_raw = error.get("codexErrorInfo")
    info_key = None
    info_payload = None
    if isinstance(info_raw, str):
        info_key = info_raw
    elif isinstance(info_raw, dict) and info_raw:
        info_key = next(iter(info_raw))
        info_payload = info_raw.get(info_key)

    status = None
    for src in (info_payload, error):
        if isinstance(src, dict):
            cand = src.get("httpStatusCode")
            if type(cand) is int and 100 <= cand <= 599:
                status = cand
                break

    code_token = None
    for src in (info_payload, error):
        if not isinstance(src, dict):
            continue
        for key in ("code", "type"):
            val = src.get(key)
            if isinstance(val, str):
                norm = val.strip().lower()
                if norm in _ALLOWED_ERROR_CODES:
                    code_token = norm
                    break
        if code_token:
            break
    return info_key, info_payload, status, code_token


def _verification_category(error):
    if isinstance(error, dict):
        text = extract_error_text((error.get("message"), error.get("additionalDetails"), error.get("codexErrorInfo")))
    elif isinstance(error, str):
        text = error
    else:
        text = ""
    return detect_provider_error_verification(text)


def error_kind(error):
    if _verification_category(error) is not None:
        return VERIFICATION_ERROR_KIND
    info, _payload, status, code_token = _parse_error(error)
    if info in ("usageLimitExceeded", "rateLimitExceeded"):
        return "quota"
    if info in ("unauthorized", "invalid_api_key"):
        return "auth_required"
    if info == "contextWindowExceeded":
        return "context_full"
    if isinstance(info, str) and (info in _UPSTREAM_ERROR_INFO or info.startswith("responseStream")):
        return "upstream"
    if status == 429 or code_token in ("rate_limit_exceeded", "insufficient_quota"):
        return "quota"
    if status == 401 or code_token in ("authentication_error", "invalid_api_key"):
        return "auth_required"
    if (status is not None and 500 <= status <= 599) or code_token in ("server_error", "service_unavailable", "overloaded"):
        return "upstream"
    if code_token == "context_length_exceeded":
        return "context_full"
    return "model_error"


def error_diagnostic(error):
    """Extract a bounded, allow-listed, non-PII diagnostic token from Codex turn.error."""
    kind = error_kind(error)
    if error is None:
        return f"codex:{kind}:missing"
    if not isinstance(error, dict):
        return f"codex:{kind}:malformed"

    info_key, _payload, status, code_token = _parse_error(error)
    if info_key is None:
        info_token = "missing"
    elif isinstance(info_key, str) and info_key in _ALLOWED_CODEX_ERROR_INFO:
        info_token = info_key
    else:
        info_token = "unlisted"

    parts = ["codex", kind, info_token]
    if status is not None:
        parts.append(f"http_{status}")
    elif code_token and code_token != info_token.lower():
        parts.append(code_token)
    return ":".join(parts)[:_DIAG_MAX_LEN]


class CodexChoices(ModelChoices):
    def __init__(self, data, complete, *, unsupported=False):
        super().__init__([])
        self.unsupported = unsupported
        self.complete = complete
        self.rows = []
        for entry in data:
            if not isinstance(entry, dict):
                self.complete = False
                continue
            model = entry.get("model")
            if not isinstance(model, str) or not model:
                self.complete = False
                continue
            if model in self.variants:
                continue
            advertised = entry.get("supportedReasoningEfforts")
            if not isinstance(advertised, list):
                advertised = []
                self.complete = False
            efforts = []
            for item in advertised:
                effort = item.get("reasoningEffort") if isinstance(item, dict) else None
                if not isinstance(effort, str) or not effort:
                    self.complete = False
                elif effort not in efforts:
                    efforts.append(effort)
            default = entry.get("defaultReasoningEffort")
            row = dict(id=model, label=entry.get("displayName") or model, description=entry.get("description"),
                       efforts=efforts, default_effort=default if default in efforts else None)
            clean = model_adapter.clean_catalog({"hot_switch": True, "models": [row], "source": "codex"})
            if not clean or not clean["models"]:
                self.complete = False
                continue
            self.rows.extend(clean["models"])
            self.variants[model] = {}
            for effort in [None, *efforts]:
                target = self.key(model, effort)
                self.by_raw[target] = (model, effort)
                self.variants[model][effort] = target

    @staticmethod
    def key(model, effort):
        return json.dumps([model, effort], separators=(",", ":")) if model else None

    def resolve_steps(self, model, effort, current, config_options=None):
        target = self.resolve(model, effort, current)
        return (target, [], self.selection(target)) if target is not None else None

    def catalog(self, current, config_options=None):
        return self.rows

    def confirms_absence(self, catalog, config_options, model, effort):
        return self.complete

    def resolve(self, model, effort, current):
        old_model, old_effort = self.selection(current)
        model = model or old_model
        variants = self.variants.get(model, {})
        if effort is None:
            default = next((r["default_effort"] for r in self.rows if r["id"] == model), None)
            if old_effort is not None and old_effort in variants:
                effort = old_effort
            elif default is not None and default in variants:
                effort = default
            else:
                non_none = [e for e in variants if e is not None]
                effort = next((e for e in non_none if e.lower() != "off"), non_none[0] if non_none else None)
        return variants.get(effort)


from .versions import Incompatible


def required_field(value, path, expected):
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    if not isinstance(value, expected) or expected is str and not value:
        raise Incompatible("codex_field:" + path)
    return value


class CodexSession:
    runtime = "codex-app-server"
    native_choices = True
    native_quota = True
    CANCEL_GRACE = 10
    POISONED_FAILURE_THRESHOLD = 2
    MAX_ROTATIONS_PER_WINDOW = 2
    ROTATION_WINDOW_SECONDS = 300.0
    OVERSIZED_COOLDOWN_SECONDS = 600.0
    _MAX_DISCARDED_THREADS = 16

    def __init__(self, workspace, on_event, *, policy="read_only", prepare_prompt=None, hide_tag=None,
                 env=None, show_program_names=True, work_steps=None, control_timeout=30, auth_mode="subscription"):
        self.auth_mode = auth_mode
        self.workspace = Path(workspace).resolve()
        self.on_event, self.policy, self.prepare_prompt = on_event, policy, prepare_prompt
        self.hide_tag, self.env = hide_tag, env
        self.show_program_names, self.work_steps = show_program_names, work_steps
        self.control_timeout = control_timeout
        self.connection = self.session_id = self.sample = self.version = None
        self.protocol = "app-server"
        self.probe_observer = None
        self.incompatible = None
        self.profile_dir = None
        self._quota_identity = None
        self._catalog_task = None
        self._quota_task = None
        self._quota_unsupported = False
        self._quota_retry_at = 0
        self._quota_requested_for = None
        self.models, self.config_options = {}, []
        self.choices = CodexChoices([], False)
        self.compact_advertised = False
        self.context_pct = None
        # The last cumulative total seen on this thread (None until known) and the growth not yet billed.
        # Growth measured between prompts (a compaction, a late update) waits for the next prompt's row.
        self._token_total = self._turn_tokens = None
        self.last_error = None
        self.resume_cleared = False
        self.cleared_thread_id = None
        self._resumed_thread = False
        self._thread_turns_ok = 0
        self._consecutive_turn_failures = 0
        self._turn_denied = False
        self._discarded_threads = {}
        self.last_oversized_rotation_at = None
        self._oversized_after = 0.0
        self._rotations = []  # (monotonic expiry, wall-clock reservation time)
        self.operation = self.turn_id = self.terminal = None
        self.phases = {}
        self._item_guardrail_fields = {}
        self._message_id = None
        self._commentary = ""
        self.last_update = 0
        self.tools = ActiveTools()
        self.model = self.effort = None
        self._started = asyncio.Event()
        self._stop_requested = False

    def _remember_discarded_thread(self, tid):
        if isinstance(tid, str) and tid and tid not in self._discarded_threads:
            self._discarded_threads[tid] = None
            if len(self._discarded_threads) > self._MAX_DISCARDED_THREADS:
                del self._discarded_threads[next(iter(self._discarded_threads))]

    def _remember_replacement(self, new_id):
        # A caller may reconnect with its stale copy of the original thread id.
        # Resume the replacement in that case, even if several old ids point to it.
        self._discarded_threads.pop(new_id, None)
        for retired in self._discarded_threads:
            self._discarded_threads[retired] = new_id

    def restore_rotation_guard(self, state):
        wall, now = time.time(), time.monotonic()
        # Earlier candidates recorded one timestamp without a cause.
        oversized = state.get("last_oversized_rotation_at", state.get("last_rotation_at"))
        def expiry(stamp, window):
            if type(stamp) in (int, float) and 0 < stamp < 1e12:
                return now + window - max(0.0, wall - stamp)
            return 0.0
        self._oversized_after = expiry(oversized, self.OVERSIZED_COOLDOWN_SECONDS)
        if self._oversized_after > now:
            self.last_oversized_rotation_at = oversized
        recent = state.get("rotation_times", [oversized])
        if isinstance(recent, list):
            for stamp in recent[-self.MAX_ROTATIONS_PER_WINDOW:]:
                end = expiry(stamp, self.ROTATION_WINDOW_SECONDS)
                if end > now:
                    self._rotations.append((end, stamp))

    def rotation_state(self):
        state = {}
        if self._rotations:
            state["rotation_times"] = [stamp for _, stamp in self._rotations]
        if self.last_oversized_rotation_at is not None:
            state["last_oversized_rotation_at"] = self.last_oversized_rotation_at
        return state

    def _reserve_rotation(self, thread_id, reason, frame_bytes=None):
        now = time.monotonic()
        oversized = reason == "codex_resume_frame_too_large"
        self._rotations = [(end, stamp) for end, stamp in self._rotations if end > now]
        log_id = thread_log_id(thread_id)
        if (len(self._rotations) >= self.MAX_ROTATIONS_PER_WINDOW
                or oversized and now < self._oversized_after):
            LOG.warning("Codex rotation suppressed by anti-thrash limit (thread=%s reason=%s)", log_id, reason)
            return False
        wall = time.time()
        self._rotations.append((now + self.ROTATION_WINDOW_SECONDS, wall))
        if oversized:
            self._oversized_after = now + self.OVERSIZED_COOLDOWN_SECONDS
            self.last_oversized_rotation_at = wall
        self._remember_discarded_thread(thread_id)
        self.resume_cleared = True
        self.cleared_thread_id = thread_id
        self.session_id = self.context_pct = self._token_total = None
        self._resumed_thread = False
        self._thread_turns_ok = self._consecutive_turn_failures = 0
        # The host commits both the guard and the retired id in one replacement of the seat ledger.
        self.on_event({"kind": "session.cleared"})
        LOG.warning("Codex replacing thread=%s reason=%s frame_bytes_at_detection=%s",
                    log_id, reason, frame_bytes if frame_bytes is not None else "unknown")
        return True

    async def _rotate_thread(self, diag, kind):
        args = dict(cwd=str(self.workspace), sandbox="read-only", approvalPolicy="on-request", ephemeral=False)
        try:
            info = await self.rpc("thread/start", args)
            new_tid = required_field(info, "thread.id", str)
        except Incompatible:
            raise
        except (RpcError, TransportError, OSError, asyncio.TimeoutError) as exc:
            LOG.warning(
                "Codex poisoned-thread rotation failed (diag=%s, error_kind=%s, reason=%s); closing connection",
                diag, kind, type(exc).__name__,
            )
            self.on_event({"kind": "usage", "usage": {"unknown": True}})
            await self.close()
            return False
        self._remember_replacement(new_tid)
        self.session_id = new_tid
        self.cleared_thread_id = None
        if self.model is None:
            self.model = info.get("model")
            self.effort = info.get("reasoningEffort")
        self.models = {"currentModelId": self.choices.key(self.model, self.effort)}
        self.context_pct = None
        self._token_total = dict.fromkeys(_TOKEN_FIELDS, 0)
        self.resume_cleared = True
        self._resumed_thread = False
        self._thread_turns_ok = 0
        self._consecutive_turn_failures = 0
        LOG.warning(
            "Codex rotated poisoned thread (diag=%s, error_kind=%s, model=%s, effort=%s)",
            diag, kind, _safe_model_tag(self.model), _safe_effort_tag(self.effort),
        )
        self.on_event({"kind": "usage", "usage": {"unknown": True}})
        self.on_event({"kind": "session.opened", "resumed": False})
        return True

    async def rpc(self, method, params):
        if self.incompatible:
            raise Incompatible(self.incompatible)
        return await self.connection.request(method, params, self.control_timeout)

    async def _resume_thread(self, args, thread_id):
        params = dict(args, threadId=thread_id)
        try:
            return await self.rpc("thread/resume", dict(params, excludeTurns=True))
        except RpcError as exc:
            if not exc.exclude_turns_unsupported:
                raise
        # Older stable handshakes can explicitly reject the optional field.
        # Retry the same saved thread once; never enable experimental permissions.
        return await self.rpc("thread/resume", params)

    async def open(self, argv, *, log_path, profile_dir=None, profile_arg=None, resume_id=None):
        if self.connection:
            raise RuntimeError("provider already open")
        self.profile_dir = profile_dir or (self.env or {}).get("CODEX_HOME")
        self._quota_identity = self.sample = None
        self._quota_unsupported = False
        self._quota_retry_at = 0
        self._quota_requested_for = None
        self.incompatible = None
        self.version = None
        self.last_error = None
        self.resume_cleared = False
        self.cleared_thread_id = None
        self._resumed_thread = False
        # Unbilled growth survives a reconnect; only the baseline is unknown again.
        self._token_total = None
        self._thread_turns_ok = 0
        self._consecutive_turn_failures = 0
        self._turn_denied = False
        self.choices = CodexChoices([], False)
        self._catalog_rows = []
        self._catalog_cursor = None
        self._catalog_seen = set()
        self.next_catalog_retry = 0
        self.catalog_backoff = 1
        # Relay errors on stderr may include authorization headers.
        if self.auth_mode == "api_key":
            log_path = None
        self.connection = await Connection.open([*argv, "--listen", "stdio://"], self.workspace, log_path,
                                               self.notify, self.approval, env=self.env, envelope="lite", observer=self.probe_observer)
        try:
            init = await self.rpc("initialize", {"clientInfo": {"name": "legatus", "title": "Lyra Legatus",
                                  "version": "1"}, "capabilities": {"experimentalApi": False}})
            # Persist just the version, never the platform or host components of userAgent.
            from .versions import token
            user_agent = init.get("userAgent")
            self.version = token(user_agent.split("/", 1)[1]) if isinstance(user_agent, str) and "/" in user_agent else None
            await self.connection.notify("initialized", {})
            auth = await self.rpc("account/read", {})
            if self.auth_mode == "api_key" and auth.get("requiresOpenaiAuth") is not False:
                account = auth.get("account")
                if not isinstance(account, dict) or account.get("type") != "apiKey":
                    raise TransportError("auth_required")
            if auth.get("account") is None and auth.get("requiresOpenaiAuth"):
                raise TransportError("auth_required")
            self.schedule_discovery()
            # Submit discovery first. A slow catalog must not delay opening the thread.
            await asyncio.sleep(0)
            # No claimed human sender exists at startup or during resume.
            args = dict(cwd=str(self.workspace), sandbox="read-only", approvalPolicy="on-request")
            resumed = False
            if resume_id and resume_id in self._discarded_threads:
                self.resume_cleared = True
                self.cleared_thread_id = resume_id
                resume_id = self._discarded_threads[resume_id]
                if resume_id is None:
                    # A prior ledger write could have failed before the replacement start.
                    self.on_event({"kind": "session.cleared"})
            if resume_id:
                try:
                    info = await self._resume_thread(args, resume_id)
                    resumed = required_field(info, "thread.id", str) == resume_id
                    if not resumed:
                        raise TransportError("thread_resume_mismatch")
                except (RpcError, ResumeFrameTooLarge) as exc:
                    if isinstance(exc, ResumeFrameTooLarge):
                        self.last_error = exc.kind
                    elif not exc.thread_fault:
                        code_val = exc.code if type(exc.code) is int else "unknown"
                        self.last_error = f"codex:rpc_error:{code_val}"[:_DIAG_MAX_LEN]
                        LOG.warning(
                            "Codex thread/resume failed without thread fault (diag=%s); preserving saved thread",
                            self.last_error,
                        )
                        raise
                    reason = exc.kind if isinstance(exc, ResumeFrameTooLarge) else "thread_fault"
                    if not self._reserve_rotation(resume_id, reason, exc.frame_bytes):
                        raise
            if not resumed:
                info = await self.rpc("thread/start", dict(args, ephemeral=False))
            self.session_id = required_field(info, "thread.id", str)
            if not resumed:
                self._remember_replacement(self.session_id)
            self.cleared_thread_id = None
            self._resumed_thread = resumed
            # A new thread counts from zero. A resumed thread's first total is history, so it only sets the baseline.
            self._token_total = None if resumed else dict.fromkeys(_TOKEN_FIELDS, 0)
            self._thread_turns_ok = 0
            self._consecutive_turn_failures = 0
            self.model = info.get("model")
            self.effort = info.get("reasoningEffort")
            self.models = {"currentModelId": self.choices.key(self.model, self.effort)}
            self.schedule_usage_refresh()
            self.compact_advertised = True
            self.context_pct = None
            self.on_event({"kind": "session.opened", "resumed": resumed})
            return self.session_id
        except (RpcError, TransportError, OSError, asyncio.TimeoutError) as exc:
            conn = self.connection
            stderr_cat = None
            if (
                getattr(exc, "kind", None) != VERIFICATION_ERROR_KIND
                and conn is not None
                and hasattr(conn, "recent_stderr_text")
            ):
                stderr_cat = detect_provider_error_verification(conn.recent_stderr_text())
            await self.close()
            if stderr_cat:
                raise TransportError(VERIFICATION_ERROR_KIND, verification_category=stderr_cat) from exc
            raise
        except BaseException:
            await self.close()
            raise

    @property
    def discovering(self):
        return self._catalog_task is not None and not self._catalog_task.done()

    @property
    def discovery_pending(self):
        return self.discovering or self._catalog_cursor is not None

    def schedule_discovery(self, *, requested=True):
        if not requested and self._catalog_cursor is None:
            return
        if self.choices.complete or self.discovering or time.monotonic() < self.next_catalog_retry:
            return
        self._catalog_task = asyncio.create_task(self.discover_models())

    async def discover_models(self):
        complete = unsupported = restart = False
        try:
            for _ in range(5):
                params = {"includeHidden": False}
                if self._catalog_cursor is not None:
                    params["cursor"] = self._catalog_cursor
                page = await self.rpc("model/list", params)
                required_field(page, "data", list)
                cursor = page.get("nextCursor")
                if cursor is not None and (not isinstance(cursor, str) or not cursor or cursor in self._catalog_seen):
                    restart = True
                    break
                self._catalog_rows.extend(page["data"])
                self._catalog_cursor = cursor
                if cursor is None:
                    complete = True
                    break
                self._catalog_seen.add(cursor)
        except Incompatible as exc:
            self.incompatible = exc.kind
            # The host observes this stable latch before polling or starting another turn.
        except RpcError as exc:
            if exc.code == -32601:
                self._catalog_rows.clear()
                complete = unsupported = True
            elif exc.code == -32602:
                restart = True  # The provider may have invalidated a continuation cursor.
        except (TransportError, OSError, asyncio.TimeoutError):
            pass
        self.choices = CodexChoices(self._catalog_rows, complete, unsupported=unsupported)
        if complete or restart:
            self._catalog_cursor = None
            self._catalog_rows.clear()
            self._catalog_seen.clear()
        self.next_catalog_retry = time.monotonic() + self.catalog_backoff
        self.catalog_backoff = min(self.catalog_backoff * 2, 30)

    def _usage(self, payload, identity):
        if not identity or not isinstance(payload, dict):
            return
        source = payload.get("accountId")
        # The local pool key uses user-id/account-id. Native snapshots name the account alone.
        if source is not None and source != identity.rsplit("/", 1)[-1]:
            self._quota_identity = self.sample = None
            return
        self._quota_identity = identity
        rows = rate_metrics(payload)
        if rows:
            self.sample = Sample(rows, time.monotonic(), time.time(), identity)

    def _account_identity(self):
        return None if self.auth_mode == "api_key" else openai_identity(self.profile_dir)

    async def refresh_usage(self):
        before = self._account_identity()
        if before != self._quota_identity:
            self._quota_identity = self.sample = None
        if not before or self._quota_unsupported:
            return
        try:
            result = await self.rpc("account/rateLimits/read", {})
        except RpcError as exc:
            if exc.code == -32601:
                self._quota_unsupported = True
                self._quota_identity = self.sample = None
            return
        except (TransportError, OSError, asyncio.TimeoutError):
            return
        if before != self._account_identity():
            self._quota_identity = self.sample = None
            return
        self._usage(result, before)

    def schedule_usage_refresh(self, *, force=False):
        current = self._account_identity()
        if self._quota_identity != current:
            self._quota_identity = self.sample = None
        if (not current or not self.connection or self.connection.closed or self._quota_unsupported
                or self._quota_task is not None and not self._quota_task.done()):
            return
        if not force and current == self._quota_requested_for:
            if self.rate_limits_usage() or time.monotonic() < self._quota_retry_at:
                return
        self._quota_requested_for = current
        self._quota_retry_at = time.monotonic() + 30
        self._quota_task = asyncio.create_task(self.refresh_usage())

    async def usage_for_checkin(self):
        """Return the current sample without waiting for the optional provider RPC."""
        if self.auth_mode == "api_key":
            return None
        await asyncio.to_thread(self._account_identity)
        self.schedule_usage_refresh()
        return self.rate_limits_usage()

    def rate_limits_usage(self):
        if self.auth_mode == "api_key":
            return None
        if self.sample and time.monotonic() - self.sample.measured < MAX_AGE:
            return self.sample
        return None

    async def set_model(self, target):
        if self.operation or target not in self.choices.by_raw:
            raise TransportError("unsupported")
        self.model, self.effort = self.choices.by_raw[target]
        self.models["currentModelId"] = target
        self._consecutive_turn_failures = 0

    def approval(self, method, params):
        tools = {"item/commandExecution/requestApproval": "execute", "item/fileChange/requestApproval": "edit",
                 "item/permissions/requestApproval": "other"}
        if method in tools:
            active = (self.operation == "prompt" and self.turn_id and self.terminal is not None and not self.terminal.done()
                      and params.get("turnId") == self.turn_id and params.get("threadId") == self.session_id)
            accept = active and method != "item/permissions/requestApproval" and self.policy in ("allow_all", "full_access")
            if active:
                self.last_update = time.monotonic()
                if not accept:
                    self._turn_denied = True
                    self.last_answer = ""
                    self.final_answer = None
                event = {"kind": "approval.decided", "id": params.get("itemId", ""),
                         "tool": tools[method], "denied": not accept, "policy": self.policy}
                self.tools.on_event(event)
                self.on_event(event)
            if method == "item/permissions/requestApproval":
                return {"permissions": {}, "scope": "turn"}
            return {"decision": "accept" if accept else "decline"}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}
        if method == "item/tool/requestUserInput":
            return {"answers": {}}
        raise RpcError(-32601)

    def notify(self, method, params):
        if method == "account/rateLimits/updated":
            # An unsolicited notification carries no verified local profile identity.
            current = self._account_identity()
            if current != self._quota_identity:
                self._quota_identity = self.sample = None
            elif current and (self._quota_task is None or self._quota_task.done()):
                self._usage(params, current)
            return
        if not self.operation or params.get("threadId") != self.session_id or self.terminal.done():
            return
        turn = params.get("turn") or {}
        ident = turn.get("id") if method in ("turn/started", "turn/completed") else params.get("turnId")
        if method == "turn/started" and self.turn_id is None and isinstance(ident, str):
            self.turn_id = ident
            self._started.set()
        if not self.turn_id or ident != self.turn_id:
            return
        self.last_update = time.monotonic()
        item = params.get("item") or {}
        if method == "turn/completed":
            self._commentary = ""
            self.terminal.set_result(turn)
        elif self.operation == "compact":
            if method == "item/completed" and item.get("type") == "contextCompaction":
                self.compacted = True
        elif method == "item/completed" and item.get("type") == "contextCompaction":
            self.on_event({"kind": "session.compacted"})
        elif method in ("item/started", "item/completed"):
            self.item(method == "item/completed", item)
        elif method == "item/agentMessage/delta":
            delta = params.get("delta")
            if isinstance(delta, str) and self.phases.get(params.get("itemId")) == "final_answer":
                self.on_event({"kind": "message.delta", "text": delta})
        elif method == "turn/plan/updated":
            self.on_event({"kind": "plan", "entries": [{"content": e.get("step", ""),
                           "status": "in_progress" if e.get("status") == "inProgress" else e.get("status")}
                          for e in params.get("plan", []) if isinstance(e, dict)]})
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            self._count_tokens(usage.get("total"))
            used, size = (usage.get("last") or {}).get("totalTokens"), usage.get("modelContextWindow")
            if type(used) is int and type(size) is int and size > 0:
                self.context_pct = max(0, min(100, round(100 * used / size)))
                self.on_event({"kind": "usage", "usage": {"used": used, "size": size}})

    def _count_tokens(self, value):
        total = _token_total(value)
        if total is None:
            return
        previous, self._token_total = self._token_total, total
        # An unknown baseline or a counter that went down starts a new baseline and bills nothing for this step.
        if previous is None or any(total[key] < previous[key] for key in _TOKEN_FIELDS):
            return
        if self._turn_tokens is None:
            self._turn_tokens = dict.fromkeys(_TOKEN_FIELDS, 0)
        for key in _TOKEN_FIELDS:
            self._turn_tokens[key] += total[key] - previous[key]

    def _emit_billing(self):
        """Emit the turn's one billing row before its ending event, with mutually exclusive buckets."""
        delta, self._turn_tokens = self._turn_tokens, None
        if not delta or not any(delta.values()) or not isinstance(self.model, str) or not self.model:
            return
        cached = min(delta["cachedInputTokens"], delta["inputTokens"])
        thinking = min(delta["reasoningOutputTokens"], delta["outputTokens"])
        self.on_event({"kind": "billing", "rows": [{
            "model": self.model, "input_tokens": delta["inputTokens"] - cached, "cache_read_tokens": cached,
            "cache_write_tokens": None, "output_tokens": delta["outputTokens"] - thinking, "thinking_tokens": thinking,
            "long_context": False, "cost_usd": None, "cost_verified": False}]})

    def _guardrail_meta(self, completed, kind, ident, item):
        """Compute bounded SHA-256 guardrail identity and tag without forwarding raw args."""
        if kind not in _GUARDRAIL_OTHER_KINDS:
            return None, None, False
        fields = {"kind": kind}
        if kind == "collabAgentToolCall":
            norm_tool = _collab_tool_norm(item.get("tool"))
            if norm_tool:
                fields["tool"] = norm_tool
                fields["tag"] = "collab_wait" if norm_tool in _COLLAB_WAIT_TOOLS else "collab"
            targets = item.get("receiverThreadIds")
            if isinstance(targets, list):
                rids = sorted(t for t in targets if isinstance(t, str) and t)
                if rids:
                    fields["receivers"] = [len(rids), [_digest_value(r) for r in rids[:32]]]
            for key in ("receiverThreadId", "agentId", "model", "agentType", "agent_type",
                        "prompt", "message", "input", "arguments"):
                if item.get(key) is not None:
                    fields[key] = _digest_value(item[key])
            if completed and item.get("agentsStates") is not None:
                fields["agentsStates"] = _summarize_agents_states(item["agentsStates"])
        else:
            for key in ("server", "namespace", "tool", "name", "arguments", "input", "prompt", "savedPath"):
                if item.get(key) is not None:
                    fields[key] = _digest_value(item[key])
        if isinstance(ident, str) and ident:
            if not completed:
                if ident not in self._item_guardrail_fields and len(self._item_guardrail_fields) >= _MAX_GUARDRAIL_ITEMS:
                    self._item_guardrail_fields.pop(next(iter(self._item_guardrail_fields)), None)
                merged = {**self._item_guardrail_fields.get(ident, {}), **fields}
                self._item_guardrail_fields[ident] = merged
            else:
                prior = self._item_guardrail_fields.pop(ident, None) or {}
                merged = {**prior, **fields}
        else:
            merged = fields
        is_wait = kind == "collabAgentToolCall" and merged.get("tag") == "collab_wait"
        wait_ok = item.get("status") == "completed" and item.get("success") is not False
        if kind == "collabAgentToolCall":
            tag = "collab_wait" if (is_wait and (not completed or wait_ok)) else "collab"
        else:
            tag = None
        wait_failed = bool(completed and is_wait and not wait_ok)
        payload = json.dumps(merged, sort_keys=True, separators=(",", ":"))
        return _digest_text(payload), tag, wait_failed

    def item(self, completed, item):
        kind, ident = item.get("type"), item.get("id")
        steps = self.work_steps() if self.work_steps else None
        if kind == "agentMessage":
            phase = item.get("phase")
            if not completed or ident not in self.phases:
                self._message_id = ident
                self._commentary = ""
            if ident == self._message_id and phase != self.phases.get(ident):
                self._commentary = ""
            self.phases[ident] = phase
            if completed and isinstance(item.get("text"), str):
                if phase != "commentary" or not self._turn_denied:
                    self.last_answer = item["text"]
                if phase == "final_answer":
                    self.final_answer = item["text"]
                elif (phase == "commentary" and ident == self._message_id and steps is not None
                      and steps.filter.rich and not steps.guest):
                    self._commentary = private_progress.intent(item["text"], steps.filter)
            return
        tool = {"commandExecution": "execute", "fileChange": "edit", "webSearch": "search",
                "mcpToolCall": "other", "dynamicToolCall": "other", "collabAgentToolCall": "other",
                "imageGeneration": "other"}.get(kind)
        if kind == "reasoning" and completed and steps is not None:
            summary = item.get("summary")
            if isinstance(summary, list) and summary and isinstance(summary[0], str):
                update = {"sessionUpdate": "agent_thought_chunk", "messageId": ident,
                          "content": {"type": "text", "text": summary[0] + "\n"}}
            else:
                return
        elif tool:
            update = {"sessionUpdate": "tool_call_update" if completed else "tool_call", "toolCallId": ident,
                      "kind": tool}
            g_key, g_tag, wait_failed = self._guardrail_meta(completed, kind, ident, item)
            if completed:
                failed = (
                    item.get("status") in ("failed", "declined", "cancelled", "interrupted")
                    or item.get("success") is False
                    or wait_failed
                )
                update["status"] = "failed" if failed else "completed"
            if kind == "webSearch" and completed:
                action = item.get("action")
                if isinstance(action, dict) and action.get("type") == "openPage":
                    update["kind"] = "fetch"
                    if steps is not None and not steps.guest:
                        update["rawInput"] = {"url": action.get("url")}
                elif steps is not None and not steps.guest and isinstance(action, dict) and action.get("type") == "search":
                    query = action.get("query")
                    if not isinstance(query, str) or not query.strip():
                        query = item.get("query")
                    update["rawInput"] = {"query": query}
            if steps is not None and steps.filter.rich and not steps.guest and tool == "other":
                if kind in ("mcpToolCall", "dynamicToolCall"):
                    update["toolServer"] = item.get("server") or item.get("namespace")
                    update["toolName"] = item.get("tool") or "Extension"
                    update["progressIntent"] = "Used an extension tool"
                    args = item.get("arguments")
                    if isinstance(args, dict):
                        update["rawInput"] = args
                elif kind == "collabAgentToolCall":
                    update["toolName"] = item.get("tool") or "collabAgentToolCall"
                    targets = item.get("receiverThreadIds")
                    if isinstance(targets, list):
                        update["rawInput"] = {"target": ", ".join(t for t in targets if isinstance(t, str))}
                else:
                    update["toolName"] = kind
                    update["progressIntent"] = "Generated an image"
                    path = item.get("savedPath")
                    if isinstance(path, str):
                        update["rawInput"] = {"target": path}
            if tool == "execute" and not (steps and steps.guest):
                if item.get("command") is not None:
                    update["rawInput"] = {"command": item["command"]}
                update["codexCommandActions"] = item.get("commandActions")
            if tool == "edit" and not (steps and steps.guest):
                update["locations"] = item.get("changes") or []
            if not completed and self._commentary and steps is not None and not steps.guest:
                update["progressIntent"] = self._commentary
            if g_key:
                update["_guardrail_key"] = g_key
            if not completed and kind in ("webSearch", "imageGeneration"):
                g_tag = PROVIDER_STEP       # runs at the provider, so its silence is the provider's
            if g_tag:
                update["_guardrail_tag"] = g_tag
        else:
            return
        for event in normalize(update, self.workspace, hide_tag=self.hide_tag, thought=self.thought,
                               show_program_names=self.show_program_names, steps=steps, codex_web=kind == "webSearch"):
            self.tools.on_event(event)
            self.on_event(event)

    def _begin(self, operation):
        if not self.connection or self.connection.closed:
            raise TransportError("agent_exited")
        if self.operation:
            raise RuntimeError("provider is busy")
        self.operation, self.turn_id = operation, None
        self.terminal = asyncio.get_running_loop().create_future()
        self.last_update = time.monotonic()
        self._started.clear()
        self._stop_requested = False
        self.compacted = False

    def _end(self):
        self.operation = None
        self.tools.clear()
        self._message_id = None
        self._commentary = ""
        self._item_guardrail_fields = {}
        self._started.set()
        if self.terminal and not self.terminal.done():
            self.terminal.cancel()

    async def _wait_terminal(self):
        done, _ = await asyncio.wait((self.terminal, self.connection.disconnected), return_when=asyncio.FIRST_COMPLETED)
        if self.terminal in done:
            return self.terminal.result()
        reason = getattr(self.connection, "_error", None) or "agent_exited"
        raise TransportError(reason, verification_category=getattr(self.connection, "_verification_category", None))

    async def prompt(self, text):
        # Every turn carries an explicit sandbox and approval policy from the authenticated sender tier.
        sandbox = {"deny_all": "readOnly", "read_only": "readOnly", "workspace_write": "workspaceWrite",
                   "allow_all": "workspaceWrite", "full_access": "dangerFullAccess"}.get(self.policy)
        if sandbox is None:
            raise TransportError("unknown_permission_policy")
        self._begin("prompt")
        self.last_error = None
        self._turn_denied = False
        self.last_answer = ""
        self.final_answer = None
        self.phases = {}
        self._item_guardrail_fields = {}
        self.thought = ThoughtHeadline()
        self.on_event({"kind": "turn.started"})
        try:
            policy = {"type": sandbox}
            if sandbox == "workspaceWrite":
                policy.update(writableRoots=[str(self.workspace)], excludeSlashTmp=True,
                              excludeTmpdirEnvVar=True, networkAccess=False)
            approval_policy = ("never" if self.policy == "full_access" else
                               "untrusted" if self.policy == "deny_all" else "on-request")
            params = {"threadId": self.session_id, "cwd": str(self.workspace), "sandboxPolicy": policy,
                      "approvalPolicy": approval_policy,
                      "input": [{"type": "text", "text": self.prepare_prompt(text) if self.prepare_prompt else text}]}
            for key, value in (("model", self.model), ("effort", self.effort)):
                if value:
                    params[key] = value
            if self.connection is not None and hasattr(self.connection, "clear_recent_stderr"):
                self.connection.clear_recent_stderr()
            started = await self.rpc("turn/start", params)
            ident = required_field(started, "turn.id", str)
            if self.turn_id and self.turn_id != ident:
                raise TransportError("turn_id_mismatch")
            self.turn_id = ident
            self._started.set()
            turn = await self._wait_terminal()
            cancelled = self._stop_requested
            if turn.get("status") not in ("completed", "interrupted", "failed"):
                raise TransportError("invalid_turn_status")
            if turn.get("status") == "failed" and not cancelled:
                err = turn.get("error")
                vcat = _verification_category(err)
                kind = error_kind(err)
                vsrc = "provider_error"
                if (
                    kind != VERIFICATION_ERROR_KIND
                    and kind in ("model_error", "auth_required", "upstream")
                    and self.connection is not None
                    and hasattr(self.connection, "recent_stderr_text")
                ):
                    stderr_cat = detect_provider_error_verification(self.connection.recent_stderr_text())
                    if stderr_cat:
                        kind = VERIFICATION_ERROR_KIND
                        vcat = stderr_cat
                        vsrc = "provider_stderr"
                diag = f"codex:{VERIFICATION_ERROR_KIND}:stderr"[:_DIAG_MAX_LEN] if vsrc == "provider_stderr" else error_diagnostic(err)
                self.last_error = diag
                non_transient = kind not in _TRANSIENT_ERROR_KINDS and not self._turn_denied
                if non_transient:
                    self._consecutive_turn_failures += 1
                else:
                    self._consecutive_turn_failures = 0
                LOG.warning(
                    "Codex turn failed (diag=%s, error_kind=%s, model=%s, effort=%s, "
                    "resumed=%s, turns_ok=%d, fail_streak=%d)",
                    diag, kind, _safe_model_tag(self.model), _safe_effort_tag(self.effort),
                    self._resumed_thread, self._thread_turns_ok, self._consecutive_turn_failures,
                )
                self._emit_billing()
                ev = {"kind": "error", "error_kind": kind}
                if kind == VERIFICATION_ERROR_KIND:
                    ev["verification_category"] = vcat or "account_verification"
                    ev["verification_source"] = vsrc
                self.on_event(ev)
                poisoned = non_transient and (
                    (self._resumed_thread and self._thread_turns_ok == 0)
                    or self._consecutive_turn_failures >= self.POISONED_FAILURE_THRESHOLD
                )
                if poisoned and self._reserve_rotation(self.session_id, diag):
                    await self._rotate_thread(diag, kind)
                return {"stopReason": "failed"}
            reason = "cancelled" if cancelled or turn.get("status") == "interrupted" else "end_turn"
            if reason == "end_turn":
                self._thread_turns_ok += 1
                self._consecutive_turn_failures = 0
                self._resumed_thread = False
                self.resume_cleared = False
                self.cleared_thread_id = None
                self.last_error = None
            elif reason == "cancelled":
                self._consecutive_turn_failures = 0
            self.on_event({"kind": "message.final", "text": self.last_answer if self.final_answer is None else self.final_answer,
                           "independent_final": True})
            self._emit_billing()
            self.on_event({"kind": "turn.finished", "stop_reason": reason,
                           "cancel_reason": "interrupt" if cancelled else None})
            self.schedule_usage_refresh(force=True)
            return {"stopReason": reason}
        except (RpcError, TransportError, OSError, asyncio.TimeoutError) as exc:
            # Tokens counted before a lost connection are still spent.
            self._emit_billing()
            if self._stop_requested:
                self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
                await self.close()
                return {"stopReason": "cancelled"}
            if isinstance(exc, RpcError):
                code_val = exc.code if type(exc.code) is int else "unknown"
                diag = f"codex:rpc_error:{code_val}"[:_DIAG_MAX_LEN]
                self.last_error = diag
                LOG.warning(
                    "Codex RPC failed during prompt (diag=%s, model=%s, effort=%s, resumed=%s, turns_ok=%d)",
                    diag, _safe_model_tag(self.model), _safe_effort_tag(self.effort),
                    self._resumed_thread, self._thread_turns_ok,
                )
                if getattr(exc, "thread_fault", False) and self.turn_id is None and self.session_id and not self._turn_denied:
                    self._consecutive_turn_failures += 1
                    if (
                        (self._resumed_thread and self._thread_turns_ok == 0)
                        or self._consecutive_turn_failures >= self.POISONED_FAILURE_THRESHOLD
                    ):
                        if self._reserve_rotation(self.session_id, diag, exc.frame_bytes):
                            self.on_event({"kind": "usage", "usage": {"unknown": True}})
                else:
                    self._consecutive_turn_failures = 0
            ekind = getattr(exc, "kind", "model_error")
            vcat = getattr(exc, "verification_category", None)
            vsrc = "provider_stderr" if (ekind == VERIFICATION_ERROR_KIND and isinstance(exc, TransportError)) else "provider_error"
            upgraded = False
            if ekind != VERIFICATION_ERROR_KIND and self.connection is not None and hasattr(self.connection, "recent_stderr_text"):
                stderr_cat = detect_provider_error_verification(self.connection.recent_stderr_text())
                if stderr_cat:
                    ekind = VERIFICATION_ERROR_KIND
                    vcat = stderr_cat
                    vsrc = "provider_stderr"
                    upgraded = True
            ev = {"kind": "error", "error_kind": ekind}
            if ekind == VERIFICATION_ERROR_KIND:
                ev["verification_category"] = vcat or "account_verification"
                ev["verification_source"] = vsrc
            self.on_event(ev)
            await self.close()
            if upgraded:
                raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat) from exc
            raise
        except asyncio.CancelledError:
            # A cancelled task still spent what was counted, as with a lost connection.
            self._emit_billing()
            await self.close()
            raise
        finally:
            self._end()

    async def cancel(self):
        if self.operation != "prompt":
            return
        self._stop_requested = True
        try:
            async def interrupt():
                await self._started.wait()
                if self.operation == "prompt" and self.turn_id and not self.terminal.done():
                    await self.rpc("turn/interrupt", {"threadId": self.session_id, "turnId": self.turn_id})
                    await asyncio.shield(self.terminal)
            await asyncio.wait_for(interrupt(), self.CANCEL_GRACE)
        except (RpcError, TransportError, OSError, asyncio.TimeoutError):
            if self.operation == "prompt" and self.connection:
                await self.connection.terminate()

    async def compact(self, timeout):
        self._begin("compact")
        try:
            async def perform():
                await self.rpc("thread/compact/start", {"threadId": self.session_id})
                turn = await self._wait_terminal()
                if turn.get("status") != "completed" or not self.compacted:
                    raise TransportError("compact_rejected")
            await asyncio.wait_for(perform(), timeout)
        except RpcError as exc:
            if exc.code == -32601:
                self.compact_advertised = False
            raise
        except (asyncio.CancelledError, asyncio.TimeoutError):
            await self.close()
            raise
        finally:
            self._end()

    @property
    def stalled(self):
        return self.operation is not None and self.tools.unexplained(time.monotonic() - self.last_update) >= 600

    def local_activity(self):
        if self.operation == "compact":
            return {"kind": "compacting", "summary": "Compacting context"}
        if self.operation == "prompt":
            return {"kind": "local_turn", "summary": "Running local Codex turn"}
        return None

    async def close(self):
        tasks = [task for task in (self._catalog_task, self._quota_task) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._catalog_task = self._quota_task = None
        conn = self.connection
        self.connection = None
        if conn is not None:
            await conn.close()
        self.session_id = self.sample = self._token_total = None
