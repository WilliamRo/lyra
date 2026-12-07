"""Synthetic ACP probe peer, including secret sentinels and interrupted runs."""
import json
import os
import sys

if "--version" in sys.argv:
    print("probe provider 1.2.3")
    raise SystemExit(0)

sentinel = os.environ.get("PROBE_SENTINEL", "private-sentinel")
fault = os.environ.get("PROBE_FAULT")
pending = None
sequence = 1000
permission = None


def emit(packet):
    print(json.dumps({"jsonrpc": "2.0", **packet}), flush=True)


def result(ident, value):
    emit({"id": ident, "result": value})


def finish(ident, reason="end_turn"):
    emit({"method": "session/update", "params": {"sessionId": "probe-session", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "probe ok " + sentinel}}}})
    result(ident, {"stopReason": reason})


for line in sys.stdin:
    packet = json.loads(line)
    method, ident, params = packet.get("method"), packet.get("id"), packet.get("params", {})
    if method == "initialize":
        print(sentinel, file=sys.stderr, flush=True)
        emit({"method": sentinel, "params": {sentinel: sentinel}})
        emit({"id": "unused", "error": {"code": -32000, "message": sentinel}})
        result(ident, {"protocolVersion": 2 if fault == "protocol" else 1,
                       "agentInfo": {"version": "1.2.3", sentinel: sentinel}, "agentCapabilities": {}})
    elif method == "session/new":
        result(ident, {"sessionId": "probe-session", "models": {"currentModelId": "probe-low", "availableModels": [
            {"modelId": "probe-low", "name": "Probe (Low)"}]}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        if "count slowly" in text:
            pending = ident
        elif "Use the Write tool to create probe" in text or "request permission" in text:
            pending = ident
            sequence += 1
            permission = sequence
            emit({"id": permission, "method": "session/request_permission", "params": {
                "sessionId": "probe-session", "toolCall": {"toolCallId": "permission", "kind": "edit", "title": sentinel},
                "options": [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]}})
        elif fault == "timeout":
            pass
        else:
            finish(ident)
    elif method == "session/cancel":
        if fault == "interrupt":
            raise SystemExit(2)
        if pending is not None:
            finish(pending, "cancelled")
            pending = None
    elif method is None and ident == permission:
        finish(pending)
        pending = permission = None
    elif ident is not None:
        result(ident, {})
