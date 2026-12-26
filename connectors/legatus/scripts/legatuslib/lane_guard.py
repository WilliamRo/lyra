"""What an isolated, tool-less model call may send back: text, thinking and usage (Tasks #367 and #437).

Guest calls and idle calls (a spare turn an agent takes on its own) share this check. A provider frame passes only when its type is on the allow-list below. Anything
else stops the call and discards its text, in one of two ways:

- ``tripped``: the frame shows a tool, file, command, search or permission. The lane that ran the call is quarantined.
- ``unknown``: the frame has a type this list does not know, such as one from a newer CLI. Only this call is lost.

Each call gets its own ``Guard``, which holds no shared state, so an idle call can never quarantine the Guest lane.
"""
import logging
import re

from .jsonrpc import TransportError
from .verification import VERIFICATION_ERROR_KIND


LANES = ("guest", "idle")

# Fields that name what a frame is. Model text is never read here.
_TYPE_FIELDS = ("kind", "type", "subtype", "sessionUpdate", "finish_reason", "stop_reason", "role", "method")
_TOOL_WORD = re.compile(
    r"(?:^|[./_-])(tools?|command|files?|fs|permissions?|approval|elicitation|function|mcp|exec|execute|shell|terminal|"
    r"search|fetch|browser|computer|patch|diff|collab|subagent|image_view|image_generation)(?:$|[./_-])")
_TOOL_TYPES = frozenset(("control_request", "input_json_delta"))
_TOOL_KEYS = frozenset((
    "tools", "tool_calls", "tool_call", "tool_use", "function_call", "mcp_servers", "file", "command",
    "permission_request", "approval_request", "permission_denials", "parent_tool_use_id",
    "webSearchRequests", "web_search_requests", "web_fetch_requests",
))

# Claude Code stream-json, checked against CLI 2.1.354 with the flags the isolated lane uses.
_CLAUDE_SYSTEM = frozenset(("init", "status", "thinking_tokens", "api_retry"))
_CLAUDE_PLAIN = frozenset(("control_response", "result", "rate_limit_event", "keep_alive"))
_CLAUDE_STREAM = frozenset(("message_start", "content_block_stop", "message_delta", "message_stop", "ping", "error"))
_CLAUDE_BLOCKS = frozenset(("text", "thinking", "redacted_thinking"))
_CLAUDE_DELTAS = frozenset(("text_delta", "thinking_delta", "signature_delta"))
_CLAUDE_PARTS = {"content_block_start": ("content_block", _CLAUDE_BLOCKS), "content_block_delta": ("delta", _CLAUDE_DELTAS)}
# Agent Client Protocol: agy, Kimi and Grok.
_ACP_UPDATES = frozenset((
    "agent_message_chunk", "agent_thought_chunk", "notice", "usage_update", "available_commands_update",
    "config_option_update", "current_mode_update", "session_info_update",
))
# Codex app-server.
_CODEX_NOTES = frozenset((
    "thread/started", "thread/status/changed", "thread/name/updated", "thread/tokenUsage/updated", "turn/started",
    "turn/completed", "item/agentMessage/delta", "item/reasoning/textDelta", "item/reasoning/summaryTextDelta",
    "item/reasoning/summaryPartAdded", "account/updated", "account/rateLimits/updated", "error", "warning",
    "configWarning", "deprecationNotice",
))
_CODEX_ITEMS = frozenset(("userMessage", "agentMessage", "reasoning"))
# OpenAI-compatible chat completions, and the assembled result of one.
_LOCAL_DELTA = frozenset(("role", "content", "reasoning_content", "reasoning", "refusal"))
_LOCAL_PLAIN = frozenset(("choices", "usage", "timings", "error", "finish_reason"))
# Events an adapter derives from those frames.
_EVENTS = frozenset((
    "session.opened", "turn.started", "turn.finished", "message.delta", "message.final", "activity.headline",
    "activity.notice", "usage", "error",
))


def tool_evidence(obj):
    """The first sign of a tool anywhere in a frame, as a short name, else None."""
    if isinstance(obj, list):
        return next((found for found in map(tool_evidence, obj) if found), None)
    if not isinstance(obj, dict):
        return None
    for field in _TYPE_FIELDS:
        value = obj.get(field)
        if isinstance(value, str):
            value = re.sub(r"([a-z])([A-Z])", r"\1_\2", value).lower()
            if value in _TOOL_TYPES or _TOOL_WORD.search(value):
                return value
    for key, value in obj.items():
        if key in _TOOL_KEYS and value:
            return key
        found = tool_evidence(value)
        if found:
            return found
    return None


def _name(*parts):
    # A provider can put any value where a type name belongs. Show such a value's shape, never its content.
    return ":".join(part if isinstance(part, str) else type(part).__name__ for part in parts)


def _listed(kind, allowed):
    return isinstance(kind, str) and kind in allowed


def _dict(value):
    return value if isinstance(value, dict) else {}


def _blocks(content, allowed):
    """The first content block that is not plain text or thinking."""
    for block in content if isinstance(content, list) else [content]:
        if block is None or isinstance(block, str):
            continue
        kind = block.get("type") if isinstance(block, dict) else type(block).__name__
        if not _listed(kind, allowed):
            return _name("content", kind)
    return None


def _claude(frame):
    kind = frame["type"]
    if kind in _CLAUDE_PLAIN:
        return None
    if kind == "system":
        return None if _listed(frame.get("subtype"), _CLAUDE_SYSTEM) else _name(kind, frame.get("subtype"))
    if kind == "assistant":
        message = frame.get("message")
        return _blocks(message.get("content"), _CLAUDE_BLOCKS) if isinstance(message, dict) else _name(kind, "message")
    if kind == "stream_event":
        event = _dict(frame.get("event"))
        part = event.get("type")
        if _listed(part, _CLAUDE_STREAM):
            return None
        if _listed(part, _CLAUDE_PARTS):
            key, allowed = _CLAUDE_PARTS[part]
            block = event.get(key)
            # Exactly one block. Plain text or a list is a message's content, never a stream event's.
            if not isinstance(block, dict):
                return _name("content", type(block).__name__)
            return _blocks(block, allowed)
        return _name(kind, part)
    return _name("type", kind)


def _rpc(frame):
    if "method" not in frame:
        return None                                     # an answer to one of our own requests
    method, params = frame["method"], _dict(frame.get("params"))
    if "id" in frame:
        return _name("request", method)                 # nothing may be asked of the host
    if method == "session/update":
        update = _dict(params.get("update"))
        kind = update.get("sessionUpdate")
        if not _listed(kind, _ACP_UPDATES):
            return _name(method, kind)
        return _blocks(update.get("content"), ("text",)) if kind in ("agent_message_chunk", "agent_thought_chunk") else None
    if method in ("item/started", "item/completed"):
        kind = _dict(params.get("item")).get("type")
        return None if _listed(kind, _CODEX_ITEMS) else _name(method, kind)
    return None if _listed(method, _CODEX_NOTES) else _name("method", method)


def _local(frame):
    # A usage-only chunk may leave choices out, but when the key is there it must hold a list, even an empty one.
    choices = frame.get("choices", [])
    if not isinstance(choices, list):
        return _name("choices", type(choices).__name__)
    for choice in choices:
        if not isinstance(choice, dict):
            return "choice"
        for part in (choice.get("delta"), choice.get("message")):
            if part is None:
                continue
            if not isinstance(part, dict):
                return _name("delta", type(part).__name__)
            extra = next((key for key, value in part.items() if key not in _LOCAL_DELTA and value), None)
            found = _name("delta", extra) if extra else _blocks(part.get("content"), ("text",))
            if found:
                return found
    return None


def unknown_frame(frame):
    """The type of a frame that is not on the allow-list, else None."""
    if not isinstance(frame, dict):
        return type(frame).__name__
    if "method" in frame or ("id" in frame and ("result" in frame or "error" in frame) and "choices" not in frame):
        return _rpc(frame)
    if isinstance(frame.get("type"), str):
        return _claude(frame)
    if _LOCAL_PLAIN & frame.keys():
        return _local(frame)
    return "unrecognized"


class Guard:
    """Watches one isolated call. Raising from here closes the provider before its text can be used."""

    def __init__(self, meter, lane="guest"):
        if lane not in LANES:
            raise ValueError("unknown isolated lane")
        self.meter = meter
        self.lane = lane
        self.tripped = False
        self.unknown = None
        self.unverified = False
        self.text = ""
        self.verification_category = None
        self.verification_source = None

    @property
    def stopped(self):
        return self.tripped or self.unknown is not None

    def _stop(self, found, *, tool):
        self.text = ""
        if tool:
            self.tripped = True
            raise TransportError(f"{self.lane}_tool_event")
        self.unknown = re.sub(r"[^A-Za-z0-9_./:-]", "?", found)[:80]
        # The type name only. Never log provider text.
        logging.getLogger(__name__).warning("Isolated %s call stopped on an unknown frame (%s)", self.lane, self.unknown)
        raise TransportError(f"{self.lane}_unknown_frame")

    def _check(self, obj, unknown):
        try:
            tool = tool_evidence(obj)
            found = tool or unknown(obj)
        except Exception:                                # such as nesting too deep to walk: never let it past
            tool, found = None, "malformed"
        if found:
            self._stop(found, tool=bool(tool))

    def __call__(self, direction, frame):
        # ClaudeConnection kills the process tree on a reader exception. Local HTTP closes
        # in the stream reader's finally. Check before dispatch, including secondary choices.
        if direction == "in":
            self._check(frame, unknown_frame)

    def event(self, event):
        if event["kind"] in ("billing", "billing.missing"):
            self.meter(event)
            return
        self._check(event, lambda item: None if _listed(item["kind"], _EVENTS) else _name("event", item["kind"]))
        if not self.stopped and event["kind"] == "message.final":
            self.text = event["text"]
        elif not self.stopped and event["kind"] == "error" and event.get("error_kind") == VERIFICATION_ERROR_KIND:
            self.verification_category = event.get("verification_category")
            self.verification_source = event.get("verification_source")
