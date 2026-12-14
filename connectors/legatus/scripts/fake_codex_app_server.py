"""Scripted offline Codex app-server for protocol and worker integration tests."""
import json
import os
from pathlib import Path
import sys
import subprocess

thread = "fixture-thread"
catalog_requests = 0
thread_starts = 0
sequence = 0
prompt_turns = 0
turn = None
script = json.loads(os.environ.get("LEGATUS_TEST_CODEX", "{}"))
trace = os.environ.get("LEGATUS_TEST_TRACE")


# Exercise the provider's startup lifecycle before reading any protocol frames.
if script.get("child_pid"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    Path(script["child_pid"]).write_text(str(child.pid))


def emit(data):
    print(json.dumps(data), flush=True)


def padded_frame(message, size):
    before, after = json.dumps(message).split("FIXTURE_PADDING")
    out = sys.stdout.buffer
    out.write(before.encode())
    block = b"x" * 65536
    while size:
        count = min(size, len(block))
        out.write(block[:count])
        size -= count
    out.write(after.encode() + b"\n")
    out.flush()


def note(method, **params):
    emit({"method": method, "params": {"threadId": thread, **params}})


def end(status, error=None):
    note("turn/completed", turn={"id": turn, "status": status, "error": error})


def item(item_type, ident, **fields):
    data = dict(type=item_type, id=ident, **fields)
    note("item/started", turnId=turn, item=data)
    note("item/completed", turnId=turn, item=data)


for raw in sys.stdin:
    msg = json.loads(raw)
    if trace:
        with Path(trace).open("a", encoding="utf-8") as f:
            f.write(json.dumps(msg) + "\n")
    method = msg.get("method")
    if method is None or "id" not in msg:
        continue
    request_id, params = msg["id"], msg.get("params", {})
    def result(value):
        emit({"id": request_id, "result": value})
    def fail(code, message="RAW_PRIVATE_ERROR", data=None):
        err = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        emit({"id": request_id, "error": err})
    if "jsonrpc" in msg:
        fail(-32600)
    elif method == "initialize":
        result({} if script.get("missing_user_agent") else {"userAgent": "Codex Desktop/0.171.0-alpha.13.2 (PRIVATE_HOST)"})
    elif method == "account/read":
        result(script.get("auth_response", {"requiresOpenaiAuth": True, "account": None if script.get("signed_out") else
                {"type": "chatgpt", "email": "private@example.test", "planType": "team"}}))
    elif method == "model/list":
        catalog_requests += 1
        model = script.get("catalog_model", "fixture")
        if script.get("catalog") == "pending":
            continue
        if script.get("catalog") == "six-pages":
            n = int(params.get("cursor", "1"))
            result({"data": [{"model": model if n == 6 else f"page-{n}",
                              "defaultReasoningEffort": "low",
                              "supportedReasoningEfforts": [{"reasoningEffort": e} for e in ("low", "ultra")]}],
                    "nextCursor": str(n + 1) if n < 6 else None})
            continue
        if script.get("catalog") == "page-limit-once" and catalog_requests <= 5:
            result({"data": [], "nextCursor": str(catalog_requests)})
            continue
        if script.get("catalog") == "unsupported":
            fail(-32601)
            continue
        if script.get("catalog") == "malformed" or (script.get("catalog") == "malformed-once" and catalog_requests == 1):
            result({"data": None})
            continue
        if script.get("catalog") == "transient-once" and catalog_requests == 1:
            fail(-32001)
            continue
        result({"data": [{"model": model, "displayName": "Fixture", "defaultReasoningEffort": "low",
                          "supportedReasoningEfforts": [{"reasoningEffort": e} for e in ["low", "ultra"]]}],
                "nextCursor": None})
    elif method == "account/rateLimits/read":
        if script.get("quota") == "unsupported":
            fail(-32601)
            continue
        if script.get("quota") == "pending":
            continue
        result({**({"accountId": script["quota_account"]} if "quota_account" in script else {}), "rateLimits": {"limitId": "codex",
                "primary": {"usedPercent": 17.2, "windowDurationMins": 10080, "resetsAt": 1800000000}, "secondary": None}})
    elif method in ("thread/resume", "thread/start"):
        slim_request = method == "thread/resume" and params.get("excludeTurns") is True
        if slim_request and script.get("reject_exclude_turns"):
            fail(-32600, script["reject_exclude_turns"])
            continue
        if method == "thread/resume" and script.get("noise_bytes"):
            padded_frame({"method": "fixture/noise", "params": {"id": request_id, "result": "FIXTURE_PADDING"}},
                         script["noise_bytes"])
        if method == "thread/resume" and script.get("resume_bytes") and not (slim_request and script.get("honor_exclude_turns")):
            if script.get("large_error"):
                frame = {"error": {"code": -32001, "message": "FIXTURE_PADDING"}}
            else:
                thread = params["threadId"]
                info = ({"id": thread, "turns": [], "preview": "FIXTURE_PADDING"} if script.get("large_preview")
                        else {"id": thread, "turns": [{"text": "FIXTURE_PADDING"}]})
                frame = {"result": {"thread": info,
                                    "model": "fixture", "reasoningEffort": "low"}}
            if script.get("surround_resume"):
                note("fixture/before")
            packet = {**frame, "id": request_id} if script.get("id_last") else {"id": request_id, **frame}
            padded_frame(packet, script["resume_bytes"])
            if script.get("surround_resume"):
                note("fixture/after")
            continue
        if method == "thread/resume" and script.get("reject_resume"):
            reject = script["reject_resume"]
            if isinstance(reject, dict):
                fail(reject.get("code", -32602), reject.get("message", "RAW_PRIVATE_ERROR"), reject.get("data"))
            elif type(reject) is int:
                fail(reject)
            else:
                fail(-32602, "thread not found: RAW_PRIVATE_ERROR")
        else:
            if method == "thread/start":
                fail_after = script.get("fail_thread_start")
                if fail_after is True or (type(fail_after) is int and thread_starts >= fail_after):
                    fail(-32603)
                    continue
                thread_ids = script.get("thread_ids")
                if isinstance(thread_ids, list) and thread_starts < len(thread_ids):
                    thread = thread_ids[thread_starts]
                elif script.get("unique_threads") and thread_starts > 0:
                    thread = f"fixture-thread-{thread_starts + 1}"
                thread_starts += 1
            elif script.get("echo_resume_id") and isinstance(params.get("threadId"), str):
                thread = params["threadId"]
            result({"thread": {} if script.get("missing_thread") == method else {"id": thread}, "model": "fixture", "reasoningEffort": "low"})
    elif method in ("turn/start", "thread/compact/start"):
        sequence += 1
        turn = str(sequence)
        compact = method == "thread/compact/start"
        if compact:
            if script.get("compact") == "unsupported":
                fail(-32601)
                continue
            result({})
            note("turn/started", turn={"id": turn})
            behavior = script.get("compact", "completed")
            if behavior != "missing_item":
                item("contextCompaction", "compact")
            for total in script.get("compact_usage_totals") or []:
                note("thread/tokenUsage/updated", turnId=turn,
                     tokenUsage={"last": {"totalTokens": 21}, "modelContextWindow": 100, "total": total})
            if behavior != "hang":
                end("completed" if behavior == "missing_item" else behavior)
            continue
        turn_script = script
        if isinstance(script.get("turns"), list):
            turns = script["turns"]
            override = turns[prompt_turns] if prompt_turns < len(turns) else (turns[-1] if turns else {})
            turn_script = {**script, **override}
            prompt_turns += 1
        if "rpc_error" in turn_script:
            fail(
                turn_script["rpc_error"],
                turn_script.get("rpc_error_message", "RAW_PRIVATE_ERROR"),
                turn_script.get("rpc_error_data"),
            )
            continue
        result({"turn": {} if script.get("missing_turn") else {"id": turn}})
        note("turn/started", turn={"id": turn})
        if turn_script.get("crash"):
            sys.exit(2)
        probe_text = "".join(entry.get("text", "") for entry in params.get("input", []) if isinstance(entry, dict)) if script.get("probe") else ""
        if "count slowly" in probe_text:
            continue
        if turn_script.get("hang"):
            continue
        approval_method = "item/fileChange/requestApproval" if ("Use the Write tool to create probe" in probe_text or "request permission" in probe_text) else turn_script.get("request_approval")
        if approval_method:
            emit({"id": f"srv-{sequence}", "method": approval_method,
                  "params": {"threadId": thread, "turnId": turn, "itemId": f"req-{sequence}"}})
            reply_line = sys.stdin.readline()
            if reply_line and trace:
                with Path(trace).open("a", encoding="utf-8") as f:
                    f.write(reply_line)
        if "Use web search" in probe_text:
            shape = script.get("probe_query_shape", "item")
            if shape == "item":
                item("webSearch", "search", query="lyra probe weather paris", action={"type": "search"})
            elif shape == "action":
                item("webSearch", "search", action={"type": "search", "query": "lyra probe weather paris"})
            elif shape == "unknown_action":
                item("webSearch", "search", action={"type": "futureAction", "query": "lyra probe weather paris"})
        if "Fetch exactly" in probe_text:
            item("webSearch", "fetch", action={"type": "openPage", "url": "https://example.com/probe"})
        if not script.get("probe") and not turn_script.get("skip_tools"):
            item("agentMessage", "comment", text="PRIVATE_COMMENT", phase="commentary")
            item("commandExecution", "cmd", command="tool --token PRIVATE_TOKEN", aggregatedOutput="PRIVATE_STDOUT",
                 cwd="C:/PRIVATE_PATH", status="completed", exitCode=0)
            item("fileChange", "edit", changes=[{"path": "sample.txt", "diff": "PRIVATE_DIFF"}], status="completed")
            item("webSearch", "search", query="PRIVATE_QUERY", status="completed")
            note("turn/plan/updated", turnId=turn, plan=[{"step": "Check the result", "status": "completed"}])
        if not turn_script.get("skip_usage"):
            # Each listed cumulative total is one update. Without a list the update carries no total.
            for total in turn_script.get("usage_totals") or [None]:
                usage = {"last": {"totalTokens": 21}, "modelContextWindow": 100}
                if total is not None:
                    usage["total"] = total
                note("thread/tokenUsage/updated", turnId=turn, tokenUsage=usage)
        if turn_script.get("hang_after_usage"):
            continue
        if turn_script.get("permission"):
            emit({"id": "permission", "method": "item/permissions/requestApproval",
                  "params": {"threadId": thread, "turnId": turn, "itemId": "perm"}})
        text = "lyra probe weather paris" if script.get("probe_query_shape") == "answer_only" and "Use web search" in probe_text else turn_script.get("text", "OK")
        if not turn_script.get("skip_final"):
            item("agentMessage", "final", text=text, phase="final_answer")
        if "error_payload" in turn_script:
            end("failed", turn_script["error_payload"])
        elif "error" in turn_script:
            end("failed", {"codexErrorInfo": turn_script["error"], "message": "PRIVATE_ERROR"})
        else:
            end("completed")
    elif method == "turn/interrupt":
        result({})
        end("interrupted")
    else:
        fail(-32601)
