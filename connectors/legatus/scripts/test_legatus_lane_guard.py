"""Tasks #367 and #437: the allow-list for isolated, tool-less calls, one frame type at a time. No network or model."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from legatuslib import lane_guard
from legatuslib.jsonrpc import TransportError


def stream(kind, /, **event):
    return {"type": "stream_event", "parent_tool_use_id": None, "event": {"type": kind, **event}}


def acp(kind, /, **update):
    return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s", "update": {"sessionUpdate": kind, **update}}}


def note(method, **params):
    return {"method": method, "params": params}


def item(kind, method="item/completed", /, **data):
    return note(method, threadId="t", turnId="u", item={"type": kind, "id": "1", **data})


def chunk(finish=None, **delta):
    return {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


TEXT = {"type": "text", "text": "hello"}
USAGE = {"input_tokens": 3, "output_tokens": 1, "server_tool_use": {"web_search_requests": 0}}

ALLOWED = {
    # Claude Code: shapes recorded from the real CLI with the isolated lane's flags.
    "claude initialize reply": {"type": "control_response", "response": {
        "subtype": "success", "request_id": "1", "response": {"commands": [], "agents": [{"name": "a"}], "models": [{"value": "m"}]}}},
    "claude init": {"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "slash_commands": [], "skills": [],
                    "agents": ["a"], "plugins": [{"name": "p", "path": "x"}], "permissionMode": "default"},
    "claude status": {"type": "system", "subtype": "status", "status": "requesting"},
    "claude thinking count": {"type": "system", "subtype": "thinking_tokens"},
    "claude retry": {"type": "system", "subtype": "api_retry", "attempt": 1},
    "claude message_start": stream("message_start", message={"type": "message", "role": "assistant", "content": [], "usage": USAGE}),
    "claude text start": stream("content_block_start", index=0, content_block={"type": "text", "text": ""}),
    "claude thinking start": stream("content_block_start", index=0, content_block={"type": "thinking", "thinking": ""}),
    "claude redacted thinking": stream("content_block_start", index=0, content_block={"type": "redacted_thinking", "data": "x"}),
    "claude text": stream("content_block_delta", index=0, delta={"type": "text_delta", "text": "tool_call: read /etc/hosts"}),
    "claude thinking": stream("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "hm"}),
    "claude signature": stream("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "x"}),
    "claude block stop": stream("content_block_stop", index=0),
    "claude message_delta": stream("message_delta", delta={"stop_reason": "end_turn"}, usage=USAGE),
    "claude message_stop": stream("message_stop"),
    "claude ping": stream("ping"),
    "claude stream error": stream("error", error={"type": "overloaded_error"}),
    "claude assistant": {"type": "assistant", "parent_tool_use_id": None,
                         "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "hm"}, TEXT]}},
    "claude quota": {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour"}},
    "claude keep alive": {"type": "keep_alive"},
    "claude result": {"type": "result", "subtype": "success", "result": "hello", "stop_reason": "end_turn", "permission_denials": [],
                      "usage": USAGE, "modelUsage": {"m": {"inputTokens": 3, "webSearchRequests": 0}}},
    "claude failed result": {"type": "result", "subtype": "error_during_execution", "permission_denials": []},
    # ACP.
    "acp answer": {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}},
    "acp session": {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "s", "configOptions": [
        {"id": "model", "type": "select", "category": "model", "currentValue": "m"}]}},
    "acp error": {"jsonrpc": "2.0", "id": 3, "error": {"code": -32000, "message": "no"}},
    "acp text": acp("agent_message_chunk", content=TEXT),
    "acp thought": acp("agent_thought_chunk", content=TEXT),
    "acp notice": acp("notice", title="Heads up"),
    "acp usage": acp("usage_update", used=120, size=32000),
    "acp commands": acp("available_commands_update", availableCommands=[{"name": "compact", "description": "x"}]),
    "acp options": acp("config_option_update", configOptions=[]),
    "acp mode": acp("current_mode_update", currentModeId="ask"),
    "acp session info": acp("session_info_update", title="Chat"),
    # Codex app-server.
    "codex answer": {"id": 4, "result": {"turn": {"id": "u", "items": [], "status": "inProgress"}}},
    **{f"codex {method}": note(method, threadId="t") for method in sorted(lane_guard._CODEX_NOTES)},
    "codex own prompt": item("userMessage", "item/started", content=[TEXT]),
    "codex reply": item("agentMessage", text="hello", phase="final_answer"),
    "codex reasoning": item("reasoning", summary=["hm"]),
    # OpenAI-compatible servers.
    "local role": chunk(role="assistant", content=None),
    "local text": chunk(content="hello"),
    "local empty tool list": chunk(content="hello", tool_calls=[], function_call=None),
    "local reasoning": chunk(reasoning_content="hm"),
    "local stop": chunk("stop"),
    "local usage": {"object": "chat.completion.chunk", "choices": [], "usage": {"prompt_tokens": 3}, "timings": {}},
    "local usage without choices": {"object": "chat.completion.chunk", "usage": {"prompt_tokens": 3}},
    "local error": {"error": {"message": "busy", "type": "server_error"}},
    "local whole reply": {"id": "c", "choices": [{"message": {"role": "assistant", "content": [TEXT]}, "finish_reason": "stop"}]},
    "local result": {"text": "hello", "tool_calls": [], "finish_reason": "stop", "usage": None, "est_prompt_chars": 9},
}

TOOLS = {
    "claude permission request": {"type": "control_request", "request": {"subtype": "can_use_tool"}},
    "claude init with a tool": {"type": "system", "subtype": "init", "tools": ["Read"], "mcp_servers": []},
    "claude init with MCP": {"type": "system", "subtype": "init", "tools": [], "mcp_servers": [{"name": "x"}]},
    "claude tool block": stream("content_block_start", index=1, content_block={"type": "tool_use", "name": "Read"}),
    "claude server tool": stream("content_block_start", index=1, content_block={"type": "server_tool_use", "name": "web_search"}),
    "claude tool input": stream("content_block_delta", index=1, delta={"type": "input_json_delta", "partial_json": "{"}),
    "claude tool in a message": {"type": "assistant", "message": {"content": [TEXT, {"type": "tool_use", "name": "Read"}]}},
    "claude tool result": {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}},
    "claude subagent text": {"type": "assistant", "parent_tool_use_id": "t1", "message": {"content": [TEXT]}},
    "claude hidden search": {"type": "result", "subtype": "success", "modelUsage": {"m": {"webSearchRequests": 1}}},
    "claude denied tool": {"type": "result", "subtype": "success", "permission_denials": [{"tool_name": "Read"}]},
    **{f"acp tool call: {kind}": acp("tool_call", toolCallId="1", kind=kind, title="x", status="pending")
       for kind in ("read", "edit", "delete", "move", "search", "execute", "fetch", "think", "other")},
    "acp tool update": acp("tool_call_update", toolCallId="1", status="completed", content=[{"type": "content", "content": TEXT}]),
    "acp permission": {"jsonrpc": "2.0", "id": 1, "method": "session/request_permission", "params": {"options": []}},
    "acp file read": {"jsonrpc": "2.0", "id": 1, "method": "fs/read_text_file", "params": {"path": "x"}},
    "acp terminal": {"jsonrpc": "2.0", "id": 1, "method": "terminal/create", "params": {"command": "ls"}},
    **{f"codex item: {kind}": item(kind, "item/started") for kind in (
        "commandExecution", "fileChange", "mcpToolCall", "dynamicToolCall", "collabAgentToolCall", "webSearch", "imageView",
        "imageGeneration")},
    "codex command output": note("item/commandExecution/outputDelta", delta="x"),
    "codex diff": note("turn/diff/updated", diff="x"),
    "codex MCP start": note("mcpServer/startupStatus/updated", name="x"),
    "codex approval": {"id": 7, "method": "item/fileChange/requestApproval", "params": {}},
    "codex tool inside a finished turn": note("turn/completed", turn={"id": "u", "items": [{"type": "webSearch", "query": "x"}]}),
    "local tool call": chunk(tool_calls=[{"index": 0, "function": {"name": "read"}}]),
    "local old function call": chunk(function_call={"name": "read"}),
    "local tool finish": chunk("tool_calls"),
    "local second choice": {"choices": [{"delta": {"content": "hi"}}, {"delta": {"tool_calls": [{"id": "x"}]}}]},
    "local result with a tool": {"text": "", "tool_calls": [{"id": "x"}], "finish_reason": "stop"},
}

UNKNOWN = {
    "claude new type": ({"type": "future_frame"}, "type:future_frame"),
    "claude new system frame": ({"type": "system", "subtype": "future_sub"}, "system:future_sub"),
    "claude new stream event": (stream("future_event"), "stream_event:future_event"),
    "claude new block": (stream("content_block_start", content_block={"type": "image"}), "content:image"),
    "claude new delta": (stream("content_block_delta", delta={"type": "citations_delta"}), "content:citations_delta"),
    "claude image in a message": ({"type": "assistant", "message": {"content": [{"type": "image"}]}}, "content:image"),
    "claude echoed user text": ({"type": "user", "message": {"content": "x"}}, "type:user"),
    "acp plan": (acp("plan", entries=[]), "session/update:plan"),
    "acp replay": (acp("user_message_chunk", content=TEXT), "session/update:user_message_chunk"),
    "acp image": (acp("agent_message_chunk", content={"type": "image", "data": "x"}), "content:image"),
    "acp linked resource": (acp("agent_message_chunk", content={"type": "resource_link", "uri": "x"}), "content:resource_link"),
    "acp update without a kind": ({"method": "session/update", "params": {}}, "session/update:NoneType"),
    "acp vendor note": (note("_x.ai/session/future"), "method:_x.ai/session/future"),
    "codex plan": (note("turn/plan/updated", plan=[]), "method:turn/plan/updated"),
    "codex new item": (item("futureItem"), "item/completed:futureItem"),
    "codex compaction": (item("contextCompaction"), "item/completed:contextCompaction"),
    "a request to the host": ({"id": 9, "method": "account/chatgptAuthTokens/refresh", "params": {}}, "request:account/chatgptAuthTokens/refresh"),
    "local new output": (chunk(audio={"data": "x"}), "delta:audio"),
    "local image part": (chunk(content=[{"type": "image_url"}]), "content:image_url"),
    "an empty object": ({}, "unrecognized"),
    "not an object": (["x"], "list"),
}


# Values where a type name or a list belongs. The label shows the shape, never the value.
SECRET = ["private-canary"]
MALFORMED = {
    "claude delta type is a list": (stream("content_block_delta", delta={"type": SECRET}), "content:list"),
    "claude delta type is an object": (stream("content_block_delta", delta={"type": {"a": 1}}), "content:dict"),
    "claude delta is a number": (stream("content_block_delta", delta=5), "content:int"),
    "claude block type is a list": (stream("content_block_start", content_block={"type": SECRET}), "content:list"),
    # One block belongs here. Text, a list or nothing is never let through, even when it holds allowed blocks.
    "claude block is text": (stream("content_block_start", index=0, content_block="private-canary"), "content:str"),
    "claude block is a list": (stream("content_block_start", index=0, content_block=SECRET), "content:list"),
    "claude block is a list of text blocks": (stream("content_block_start", index=0, content_block=[TEXT]), "content:list"),
    "claude block is a number": (stream("content_block_start", index=0, content_block=0), "content:int"),
    "claude block is null": (stream("content_block_start", index=0, content_block=None), "content:NoneType"),
    "claude block is missing": (stream("content_block_start", index=0), "content:NoneType"),
    "claude delta is text": (stream("content_block_delta", index=0, delta="private-canary"), "content:str"),
    "claude delta is empty text": (stream("content_block_delta", index=0, delta=""), "content:str"),
    "claude delta is a list": (stream("content_block_delta", index=0, delta=SECRET), "content:list"),
    "claude delta is an empty list": (stream("content_block_delta", index=0, delta=[]), "content:list"),
    "claude delta is null": (stream("content_block_delta", index=0, delta=None), "content:NoneType"),
    "claude event type is a list": (stream(SECRET), "stream_event:list"),
    "claude event is text": ({"type": "stream_event", "event": "private-canary"}, "stream_event:NoneType"),
    "claude subtype is an object": ({"type": "system", "subtype": {"a": 1}}, "system:dict"),
    "claude message is a list": ({"type": "assistant", "message": SECRET}, "assistant:message"),
    "claude type is a list": ({"type": SECRET}, "unrecognized"),
    "acp update kind is a list": (acp(SECRET, content=TEXT), "session/update:list"),
    "acp update kind is an object": (acp({"a": 1}), "session/update:dict"),
    "acp params are a list": ({"method": "session/update", "params": SECRET}, "session/update:NoneType"),
    "acp content type is a list": (acp("agent_message_chunk", content={"type": SECRET}), "content:list"),
    "codex item type is a list": (item(SECRET), "item/completed:list"),
    "codex item is a list": (note("item/started", item=SECRET), "item/started:NoneType"),
    "codex method is a list": ({"method": SECRET, "params": {}}, "method:list"),
    "codex request method is an object": ({"id": 1, "method": {"a": 1}}, "request:dict"),
    "local choices are a number": ({"choices": 5}, "choices:int"),
    "local choices are text": ({"choices": "private-canary"}, "choices:str"),
    "local choices are an object": ({"choices": {"a": 1}}, "choices:dict"),
    "local choices are null": ({"choices": None}, "choices:NoneType"),
    "local choices are null beside usage": ({"object": "chat.completion.chunk", "choices": None, "usage": {"prompt_tokens": 3}}, "choices:NoneType"),
    "local whole reply with null choices": ({"id": "c", "choices": None, "finish_reason": "stop"}, "choices:NoneType"),
    "local choice is text": ({"choices": SECRET}, "choice"),
    "local delta is a list": ({"choices": [{"delta": SECRET}]}, "delta:list"),
    "local delta is text": ({"choices": [{"delta": "private-canary"}]}, "delta:str"),
}


class LaneGuardTests(unittest.TestCase):
    def stop(self, frame, lane="guest"):
        guard = lane_guard.Guard(Mock(), lane)
        guard.event({"kind": "message.final", "text": "unsafe draft"})
        self.assertEqual(guard.text, "unsafe draft")
        with self.assertRaises(TransportError) as caught:
            guard("in", frame)
        self.assertTrue(guard.stopped)
        self.assertEqual(guard.text, "")
        return guard, str(caught.exception)

    def test_text_thinking_and_usage_pass(self):
        guard = lane_guard.Guard(Mock())
        for name, frame in ALLOWED.items():
            with self.subTest(name):
                guard("in", frame)
        self.assertFalse(guard.stopped)

    def test_every_tool_frame_trips(self):
        for lane in lane_guard.LANES:
            for name, frame in TOOLS.items():
                with self.subTest(name, lane=lane):
                    guard, error = self.stop(frame, lane)
                    self.assertEqual((guard.tripped, guard.unknown, error), (True, None, lane + "_tool_event"))

    def test_an_unlisted_frame_stops_the_call_without_counting_as_a_tool(self):
        for name, (frame, label) in UNKNOWN.items():
            with self.subTest(name), self.assertLogs("legatuslib.lane_guard", "WARNING") as logs:
                guard, error = self.stop(frame, "idle")
                self.assertEqual((guard.tripped, guard.unknown, error), (False, label, "idle_unknown_frame"))
                self.assertIn(label, logs.output[0])

    def test_a_malformed_frame_stops_one_call_and_never_raises_anything_else(self):
        # stop() also checks that the text gathered before the frame is gone, in each lane.
        for lane in lane_guard.LANES:
            for name, (frame, label) in MALFORMED.items():
                with self.subTest(name, lane=lane), self.assertLogs("legatuslib.lane_guard", "WARNING") as logs:
                    guard, error = self.stop(frame, lane)
                    self.assertEqual((guard.tripped, guard.unknown, error), (False, label, lane + "_unknown_frame"))
                    self.assertNotIn("canary", logs.output[0])

    def test_nesting_too_deep_to_read_stops_the_call(self):
        deep = {"type": "result"}
        for _ in range(20000):
            deep = {"type": "result", "x": deep}
        with self.assertLogs("legatuslib.lane_guard", "WARNING"):
            guard, error = self.stop(deep)
        self.assertEqual((guard.tripped, guard.unknown, error), (False, "malformed", "guest_unknown_frame"))

    def test_a_tool_inside_a_malformed_frame_still_counts_as_a_tool(self):
        guard, error = self.stop({"type": ["x"], "message": {"content": [{"type": "tool_use"}]}})
        self.assertEqual((guard.tripped, error), (True, "guest_tool_event"))

    def test_the_log_never_carries_provider_text(self):
        secret = {"type": "line\nbreak <b>" + "x" * 200, "text": "private-canary"}
        with self.assertLogs("legatuslib.lane_guard", "WARNING") as logs:
            guard, _ = self.stop(secret)
        self.assertNotIn("private-canary", logs.output[0])
        self.assertNotIn("\n", logs.output[0])
        self.assertLessEqual(len(guard.unknown), 80)

    def test_adapter_events_are_checked_too(self):
        meter = Mock()
        guard = lane_guard.Guard(meter)
        for kind in sorted(lane_guard._EVENTS):
            guard.event({"kind": kind, "text": "hello"})
        self.assertEqual(guard.text, "hello")
        for kind in ("billing", "billing.missing"):
            guard.event({"kind": kind, "rows": []})
        self.assertEqual(meter.call_count, 2)
        for kind in ("tool.started", "tool.finished", "tool.intent", "tool.program", "permission.request", "approval.decided"):
            with self.subTest(kind), self.assertRaises(TransportError):
                lane_guard.Guard(meter).event({"kind": kind})
        with self.assertLogs("legatuslib.lane_guard", "WARNING"), self.assertRaises(TransportError):
            lane_guard.Guard(meter).event({"kind": "plan", "entries": []})

    def test_a_stopped_call_stays_stopped_and_frames_we_send_are_not_checked(self):
        guard, _ = self.stop(TOOLS["local tool call"])
        guard.event({"kind": "message.final", "text": "late"})
        self.assertEqual(guard.text, "")
        other = lane_guard.Guard(Mock())
        other("out", {"type": "control_request", "request": {"subtype": "initialize"}})
        self.assertFalse(other.stopped)
        with self.assertRaises(ValueError):
            lane_guard.Guard(Mock(), "work")


if __name__ == "__main__":
    unittest.main()
