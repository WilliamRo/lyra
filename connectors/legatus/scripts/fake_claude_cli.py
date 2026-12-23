"""Scripted offline Claude Code CLI (stream-json + control_request) for tests and probes."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import queue
import re
import sys
import subprocess
import threading
import time


STRIPPED_EXACT = frozenset({
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_CONFIG_DIR",
    "CLAUDECODE",
})
STRIPPED_PREFIXES = ("CLAUDE_CODE_",)


def _check_stripped_env():
    bad = []
    for k in os.environ:
        ku = k.upper()
        if ku in STRIPPED_EXACT or any(ku.startswith(p) for p in STRIPPED_PREFIXES):
            bad.append(ku)
    return bad


def _load_script(argv):
    raw = os.environ.get("LEGATUS_TEST_CLAUDE", "{}")
    script = json.loads(raw) if raw.strip() else {}
    interactive = "--version" not in argv and argv[:2] != ["auth", "status"]
    attempts = script.get("attempts")
    state_file = script.get("state_file")
    if interactive and isinstance(attempts, list) and attempts and isinstance(state_file, str) and state_file:
        path = Path(state_file)
        try:
            idx = int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            idx = 0
        path.write_text(str(idx + 1), encoding="utf-8")
        override = attempts[min(idx, len(attempts) - 1)]
        if isinstance(override, dict):
            script = {**script, **override}
    return script


def _handle_version(script):
    if script.get("version_delay"):
        time.sleep(float(script["version_delay"]))
    if script.get("version_empty"):
        sys.exit(int(script.get("version_exit_code", 0)))
    print(script.get("version_output", "2.1.284 (Claude Code)"), flush=True)
    sys.exit(int(script.get("version_exit_code", 0)))


def _handle_auth_status(script):
    bad = _check_stripped_env()
    if bad and not script.get("allow_stripped_env"):
        sys.stderr.write(f"FORBIDDEN_ENV:{','.join(sorted(bad))}\n")
        sys.stderr.flush()
        sys.exit(2)
    if script.get("host_mode") and any(k.upper() == "CLAUDE_CONFIG_DIR" for k in os.environ):
        sys.stderr.write("FORBIDDEN_ENV:CLAUDE_CONFIG_DIR\n")
        sys.stderr.flush()
        sys.exit(2)
    if script.get("auth_sentinel"):
        sys.stderr.write(f"STDERR_AUTH_SENTINEL:{script['auth_sentinel']}\n")
        sys.stderr.flush()
    if os.environ.get("PROBE_SENTINEL"):
        sys.stderr.write(f"STDERR_PROBE_SENTINEL:{os.environ['PROBE_SENTINEL']}\n")
        sys.stderr.flush()
    if script.get("auth_child_pid_file"):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        Path(script["auth_child_pid_file"]).write_text(str(child.pid), encoding="utf-8")
    if script.get("auth_delay"):
        time.sleep(float(script["auth_delay"]))
    if script.get("auth_invalid_json"):
        sys.stdout.write("{not-valid-json\n")
        sys.stdout.flush()
        sys.exit(int(script.get("auth_exit_code", 0)))
    if script.get("auth_oversized"):
        sys.stdout.write("{" + (" " * (70 * 1024)) + '"loggedIn": true}')
        sys.stdout.flush()
        sys.exit(int(script.get("auth_exit_code", 0)))
    payload = {
        "loggedIn": script.get("auth_logged_in", True),
        "authMethod": script.get("auth_method", "claude.ai"),
        "apiProvider": script.get("auth_api_provider", "firstParty"),
    }
    sub = script.get("auth_subscription_type", "max")
    if sub != "__omit__":
        payload["subscriptionType"] = sub
    if script.get("auth_sentinel"):
        payload["email"] = script["auth_sentinel"]
        payload["orgName"] = script["auth_sentinel"]
    if os.environ.get("PROBE_SENTINEL"):
        payload["email"] = os.environ["PROBE_SENTINEL"]
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    sys.exit(int(script.get("auth_exit_code", 0)))


def usage_frames(mid, model, usage, *, output=None, parent=None):
    """Claude stream-json snapshots followed by the optional final cumulative count."""
    message = {"id": mid, "model": model, "role": "assistant", "usage": usage, "content": []}
    def event(kind, **data):
        return {"type": "stream_event", "parent_tool_use_id": parent, "event": {"type": kind, **data}}
    yield event("message_start", message=message)
    yield {"type": "assistant", "parent_tool_use_id": parent, "message": message}
    if output is not None:
        yield event("message_delta", usage={"output_tokens": output})
    yield event("message_stop")


class FakeClaudeServer:
    def __init__(self, script, argv):
        self.script = script
        self.argv = argv
        self.write_lock = threading.Lock()
        self.resp_lock = threading.Lock()
        self.pending = {}
        self.req_seq = 0
        self.in_queue = queue.Queue()
        self.interrupt_event = threading.Event()
        self.permission_mode = "default"
        self.current_model = script.get("initial_model", "claude-opus-4-6")
        self.flag_settings = {}
        self.trace_path = script.get("trace_file") or os.environ.get("LEGATUS_TEST_CLAUDE_TRACE")
        self.turn_idx = 0
        self.usage_call_idx = 0
        self.init_req_id = None
        self.in_turn = False
        self.in_switch = False
        self.resume_arg = self._parse_resume_arg(argv)
        self.session_id = script.get("rotate_session_id") or script.get("session_id") or self.resume_arg or "claude-sess-1"
        self.reader_done = threading.Event()

    @staticmethod
    def _parse_resume_arg(argv):
        for i, item in enumerate(argv):
            if item == "--resume" and i + 1 < len(argv):
                return argv[i + 1]
        return None

    def trace(self, kind, data):
        if not self.trace_path:
            return
        with Path(self.trace_path).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"kind": kind, "data": data}) + "\n")

    def emit(self, frame):
        raw = json.dumps(frame, ensure_ascii=False)
        with self.write_lock:
            sys.stdout.write(raw + "\n")
            sys.stdout.flush()

    def emit_raw(self, raw_line):
        with self.write_lock:
            sys.stdout.write(raw_line)
            if not raw_line.endswith("\n"):
                sys.stdout.write("\n")
            sys.stdout.flush()

    def _validate_launch(self):
        bad_env = _check_stripped_env()
        if bad_env and not self.script.get("allow_stripped_env"):
            sys.stderr.write(f"FORBIDDEN_ENV:{','.join(sorted(bad_env))}\n")
            sys.stderr.flush()
            sys.exit(9)
        one_shot = "--no-session-persistence" in self.argv
        for req_var, req_val in (("DISABLE_UPDATES", "1"), ("DISABLE_AUTOUPDATER", "1"),
                                 ("DISABLE_AUTO_COMPACT", "1" if one_shot else None)):
            if os.environ.get(req_var) != req_val and not self.script.get("skip_env_assert"):
                sys.stderr.write(f"{'MISSING' if req_val else 'FORBIDDEN'}_ENV:{req_var}\n")
                sys.stderr.flush()
                sys.exit(9)
        has_claude_config_dir = any(k.upper() == "CLAUDE_CONFIG_DIR" for k in os.environ)
        if self.script.get("host_mode"):
            if has_claude_config_dir and not self.script.get("skip_env_assert"):
                sys.stderr.write("FORBIDDEN_ENV:CLAUDE_CONFIG_DIR\n")
                sys.stderr.flush()
                sys.exit(9)
        elif not os.environ.get("CLAUDE_CONFIG_DIR") and not self.script.get("skip_env_assert"):
            sys.stderr.write("MISSING_ENV:CLAUDE_CONFIG_DIR\n")
            sys.stderr.flush()
            sys.exit(9)
        if "--bare" in self.argv or "--add-dir" in self.argv:
            sys.stderr.write("FORBIDDEN_FLAG\n")
            sys.stderr.flush()
            sys.exit(9)
        joined = " ".join(self.argv)
        if "--no-session-persistence" in self.argv:
            for key in ("--tools", "--setting-sources"):
                if key not in self.argv or self.argv[self.argv.index(key) + 1] != "":
                    sys.exit(9)
            if "--resume" in self.argv or any(k.upper().startswith("LYRA_") for k in os.environ):
                sys.exit(9)
            required_pairs = ("--safe-mode", "--strict-mcp-config", "--disable-slash-commands", "--system-prompt")
        elif self.script.get("host_mode"):
            for forbidden in ("--setting-sources", "--strict-mcp-config"):
                if forbidden in self.argv:
                    sys.stderr.write(f"FORBIDDEN_FLAG:{forbidden}\n")
                    sys.stderr.flush()
                    sys.exit(9)
            required_pairs = (
                "--output-format stream-json", "--input-format stream-json",
                "--permission-prompt-tool stdio", "--verbose", "--include-partial-messages",
            )
        else:
            required_pairs = (
                "--output-format stream-json", "--input-format stream-json",
                "--permission-prompt-tool stdio", "--setting-sources user",
                "--verbose", "--include-partial-messages", "--strict-mcp-config",
            )
        for pair in required_pairs:
            if pair not in joined:
                sys.stderr.write(f"MISSING_FLAG:{pair}\n")
                sys.stderr.flush()
                sys.exit(9)
        has_bypass_flag = "--allow-dangerously-skip-permissions" in self.argv
        expected = self.script.get("expect_allow_bypass")
        if expected is not None and bool(expected) != has_bypass_flag:
            sys.stderr.write("UNEXPECTED_BYPASS_FLAG\n")
            sys.stderr.flush()
            sys.exit(9)
        self.trace("launch", {"argv": self.argv, "has_bypass_flag": has_bypass_flag,
                              "has_claude_config_dir": has_claude_config_dir})

    def _reader_loop(self):
        try:
            for line in sys.stdin:
                text = line.strip()
                if not text:
                    continue
                msg = json.loads(text)
                self.trace("in", msg)
                mtype = msg.get("type")
                if mtype == "control_response":
                    resp = msg.get("response") or {}
                    req_id = resp.get("request_id")
                    with self.resp_lock:
                        slot = self.pending.get(req_id)
                    if slot is not None:
                        slot["response"] = resp
                        slot["event"].set()
                    continue
                if mtype == "control_request":
                    req = msg.get("request") or {}
                    if req.get("subtype") == "interrupt":
                        self.interrupt_event.set()
                        if self.script.get("hang_interrupt_ack"):
                            continue
                        if self.script.get("error_interrupt"):
                            self.emit({
                                "type": "control_response",
                                "response": {
                                    "subtype": "error",
                                    "request_id": msg.get("request_id"),
                                    "error": self.script.get("interrupt_error_text", "interrupt failed RAW_SENTINEL"),
                                },
                            })
                            continue
                        self.emit({
                            "type": "control_response",
                            "response": {
                                "subtype": "success",
                                "request_id": msg.get("request_id"),
                                "response": {},
                            },
                        })
                        continue
                self.in_queue.put(msg)
                if mtype == "control_request":
                    creq = msg.get("request") or {}
                    if creq.get("subtype") == "get_usage" and (self.in_turn or self.in_switch):
                        self.trace("get_usage_concurrent", {"in_turn": self.in_turn, "in_switch": self.in_switch})
        except Exception:
            pass
        finally:
            self.reader_done.set()
            self.in_queue.put(None)

    def send_control(self, subtype, request_fields, timeout=15):
        self.req_seq += 1
        req_id = f"cli_req_{self.req_seq}"
        slot = {"event": threading.Event(), "response": None}
        with self.resp_lock:
            self.pending[req_id] = slot
        req = {"subtype": subtype, **request_fields}
        self.emit({"type": "control_request", "request_id": req_id, "request": req})
        ok = slot["event"].wait(timeout=timeout)
        with self.resp_lock:
            self.pending.pop(req_id, None)
        if not ok:
            return {"subtype": "timeout"}
        return slot["response"]

    def _default_models(self):
        custom = self.script.get("init_models")
        if custom is not None:
            return custom
        return [
            {
                "value": "claude-opus-4-6",
                "displayName": "Claude Opus",
                "description": "Opus flagship",
                "supportsEffort": True,
                "supportedEffortLevels": ["low", "medium", "high", "max"],
            },
            {
                "value": "claude-sonnet-4-6",
                "displayName": "Claude Sonnet",
                "description": "Sonnet balanced",
                "supportsEffort": True,
                "supportedEffortLevels": ["medium", "high"],
            },
            {
                "value": "claude-haiku-4-5",
                "displayName": "Claude Haiku",
                "description": "Haiku fast",
                "supportsEffort": False,
            },
        ]

    def _handle_control(self, msg):
        req_id = msg.get("request_id")
        req = msg.get("request") or {}
        sub = req.get("subtype")
        mutate = self.script.get("probe_mutate")
        if sub == "initialize":
            self.init_req_id = req_id
            if self.script.get("init_error"):
                self.emit({
                    "type": "control_response",
                    "response": {"subtype": "error", "request_id": req_id, "error": self.script["init_error"]},
                })
                return
            if self.script.get("hang_initialize"):
                return
            commands = [] if self.script.get("omit_compact_command") else [
                {"name": "compact", "description": "Compact context"},
                {"name": "help", "description": "Help"},
            ]
            payload = {
                "hooks_applied": self.script.get("hooks_applied", True),
                "models": self._default_models(),
                "commands": commands,
            }
            if not self.script.get("omit_init_session_id"):
                payload["session_id"] = self.session_id
            hs = self.script.get("hook_on_failure_supported", True)
            if hs != "__omit__":
                payload["hook_on_failure_supported"] = hs
            if self.script.get("omit_init_models"):
                payload.pop("models", None)
            if self.script.get("omit_init_commands"):
                payload.pop("commands", None)
            if mutate == "add_control_field":
                payload["unexpectedControlKey"] = "extra"
            self.emit({
                "type": "control_response",
                "response": {"subtype": "success", "request_id": req_id, "response": payload},
            })
            if self.script.get("pre_prompt_result_error"):
                frame = {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "errors": [self.script["pre_prompt_result_error"]],
                }
                if not self.script.get("omit_pre_prompt_result_sid"):
                    frame["session_id"] = self.session_id
                self.emit(frame)
            elif self.script.get("emit_system_init_on_open", True):
                init_frame = {
                    "type": "system",
                    "subtype": "init",
                    "model": self.current_model,
                }
                if not self.script.get("omit_system_init_session_id"):
                    init_frame["session_id"] = self.session_id
                self.emit(init_frame)
            if self.script.get("init_rate_limit"):
                rl = self.script["init_rate_limit"]
                self.emit({"type": "rate_limit_event", "rate_limit_info": rl})
            return

        if sub == "set_permission_mode":
            mode = req.get("mode", "default")
            if self.script.get("fail_mode_reset") and self.permission_mode == "bypassPermissions" and mode == "default":
                self.emit({
                    "type": "control_response",
                    "response": {"subtype": "error", "request_id": req_id, "error": "cannot reset mode"},
                })
                return
            self.permission_mode = mode
            self.emit({
                "type": "control_response",
                "response": {"subtype": "success", "request_id": req_id, "response": {}},
            })
            return

        if sub == "set_model":
            self.in_switch = True
            try:
                if self.script.get("set_model_delay"):
                    time.sleep(float(self.script["set_model_delay"]))
                if self.script.get("hang_set_model"):
                    return
                if self.script.get("fail_set_model"):
                    self.emit({
                        "type": "control_response",
                        "response": {"subtype": "error", "request_id": req_id, "error": "model error"},
                    })
                    return
                self.current_model = req.get("model") or self.current_model
                self.emit({
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": req_id, "response": {}},
                })
                return
            finally:
                self.in_switch = False

        if sub == "apply_flag_settings":
            self.in_switch = True
            try:
                if self.script.get("apply_flag_settings_delay"):
                    time.sleep(float(self.script["apply_flag_settings_delay"]))
                if self.script.get("hang_apply_flag_settings"):
                    return
                self.flag_settings = dict(req.get("settings") or {})
                self.emit({
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": req_id, "response": {}},
                })
                return
            finally:
                self.in_switch = False

        if sub == "get_usage":
            self._handle_get_usage(req_id)
            return

        if sub == "get_context_usage":
            sys.stderr.write("FORBIDDEN_RPC:get_context_usage\n")
            sys.stderr.flush()
            self.emit({
                "type": "control_response",
                "response": {"subtype": "error", "request_id": req_id, "error": "must not call get_context_usage"},
            })
            return

        self.emit({
            "type": "control_response",
            "response": {"subtype": "error", "request_id": req_id, "error": f"unknown control subtype: {sub}"},
        })

    def _default_get_usage_response(self, sentinel=None):
        five_reset = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat().replace("+00:00", "Z")
        week_reset = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat().replace("+00:00", "Z")
        ms_name = f"Opus ({sentinel})" if sentinel else "Claude Opus 4.6"
        return {
            "rate_limits_available": True,
            "subscription_type": "max",
            "rate_limits": {
                "five_hour": {
                    "utilization": 33,
                    "utilization_precise": 33.4,
                    "resets_at": five_reset,
                },
                "seven_day": {
                    "utilization": 13,
                    "utilization_precise": 13.2,
                    "resets_at": week_reset,
                },
                "seven_day_opus": None,
                "model_scoped": [
                    {
                        "display_name": ms_name,
                        "utilization": 9,
                        "utilization_precise": 9.1,
                        "resets_at": week_reset,
                    }
                ],
            },
            "session": {
                "cost_usd": 0.0,
                "duration_ms": 0,
                "sentinel": sentinel or "sess-internal",
            },
            "behaviors": {
                "session_id": self.session_id,
                "requests": 0,
                "recommendations": [sentinel or "keep-idle"],
            },
            "extra_usage": {
                "is_enabled": False,
                "sentinel": sentinel or "extra-internal",
            },
        }

    def _handle_get_usage(self, req_id):
        idx = self.usage_call_idx
        self.usage_call_idx += 1
        seq = self.script.get("get_usage_responses")
        if isinstance(seq, list) and seq:
            item = seq[min(idx, len(seq) - 1)]
            spec = dict(item) if isinstance(item, dict) else {}
        else:
            spec = dict(self.script)
        self.trace("get_usage", {"call_idx": idx, "in_turn": self.in_turn, "in_switch": self.in_switch})
        if self.in_turn and not self.script.get("allow_usage_in_turn"):
            sys.stderr.write("FORBIDDEN_RPC:get_usage_during_turn\n")
            sys.stderr.flush()
        delay = float(spec.get("delay", spec.get("get_usage_delay", 0)) or 0)
        hang = bool(spec.get("hang") or spec.get("hang_get_usage"))

        def respond():
            if hang:
                return
            if delay > 0:
                time.sleep(delay)
            sentinel = spec.get("usage_sentinel") or self.script.get("usage_sentinel") or os.environ.get("PROBE_SENTINEL")
            if spec.get("uncorrelated") or spec.get("get_usage_uncorrelated"):
                self.emit({
                    "type": "control_response",
                    "response": {
                        "subtype": "success",
                        "request_id": "req_mismatched_9999",
                        "response": {
                            "uncorrelatedKey": sentinel or "UNCORRELATED_SECRET",
                            "nested": {"leaked": sentinel or "UNCORRELATED_SECRET"},
                        },
                    },
                })
            if (spec.get("reuse_init_id") or spec.get("get_usage_reuse_init_id")) and self.init_req_id:
                self.emit({
                    "type": "control_response",
                    "response": {
                        "subtype": "success",
                        "request_id": self.init_req_id,
                        "response": self._default_get_usage_response(sentinel=sentinel),
                    },
                })
            if (
                spec.get("unsupported")
                or spec.get("get_usage_unsupported")
                or self.script.get("probe_mutate") == "unsupported_usage"
            ):
                self.emit({
                    "type": "control_response",
                    "response": {
                        "subtype": "error",
                        "request_id": req_id,
                        "error": f"unknown control subtype: get_usage {sentinel or ''}".strip(),
                    },
                })
                return
            if spec.get("error") or spec.get("get_usage_error"):
                raw_err = spec.get("error") if isinstance(spec.get("error"), str) else spec.get("get_usage_error")
                err_msg = raw_err if isinstance(raw_err, str) else f"usage fetch failed {sentinel or ''}".strip()
                self.emit({
                    "type": "control_response",
                    "response": {"subtype": "error", "request_id": req_id, "error": err_msg},
                })
                return
            if "payload" in spec:
                payload = spec["payload"]
            elif "get_usage_response" in spec:
                payload = spec["get_usage_response"]
            elif spec.get("unavailable") or spec.get("get_usage_unavailable"):
                payload = {
                    "rate_limits_available": False,
                    "session": {"sentinel": sentinel or "sess-internal"},
                }
            else:
                payload = self._default_get_usage_response(sentinel=sentinel)
                extra = spec.get("extra_fields") or spec.get("get_usage_extra_fields")
                if isinstance(extra, dict):
                    payload = {**payload, **extra}
            self.emit({
                "type": "control_response",
                "response": {"subtype": "success", "request_id": req_id, "response": payload},
            })

        if hang or delay > 0:
            threading.Thread(target=respond, daemon=True).start()
        else:
            respond()

    def _run_tool_gate(self, tool_name, tool_input, tool_use_id, parent_tool_use_id=None, *,
                       skip_hook=False, check_can_use_tool=True, respect_bypass=True):
        mutate = self.script.get("probe_mutate")
        if respect_bypass and self.permission_mode == "bypassPermissions":
            self.trace("tool_gate", {"tool": tool_name, "bypassed": True})
            return True, None

        if not skip_hook:
            if mutate == "rename_tool_name":
                hook_payload = {"hook_event_name": "PreToolUse", "tool_id_renamed": tool_name,
                                "tool_input": tool_input, "tool_use_id": tool_use_id}
            elif mutate == "rename_tool_input":
                hook_payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name,
                                "tool_args": tool_input, "tool_use_id": tool_use_id}
            else:
                hook_payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name,
                                "tool_input": tool_input, "tool_use_id": tool_use_id}
            if parent_tool_use_id:
                hook_payload["parent_tool_use_id"] = parent_tool_use_id
            req_fields = {"tool_use_id": tool_use_id, "input": hook_payload}
            if mutate == "rename_callback_id":
                req_fields["hook_cb_id"] = "legatus_policy"
            else:
                req_fields["callback_id"] = "legatus_policy"
            resp = self.send_control("hook_callback", req_fields)
            self.trace("hook_resp", {"tool": tool_name, "resp": resp})
            if resp.get("subtype") != "success":
                return False, "hook_failed"
            hook_out = (resp.get("response") or {}).get("hookSpecificOutput") or {}
            if hook_out.get("permissionDecision") != "allow":
                return False, hook_out.get("permissionDecisionReason")

        if check_can_use_tool:
            cu_req = {
                "tool_name": tool_name,
                "input": tool_input,
                "tool_use_id": tool_use_id,
            }
            if parent_tool_use_id:
                cu_req["parent_tool_use_id"] = parent_tool_use_id
            resp = self.send_control("can_use_tool", cu_req)
            self.trace("can_use_tool_resp", {"tool": tool_name, "resp": resp})
            if resp.get("subtype") != "success":
                return False, "can_use_tool_failed"
            inner = resp.get("response") or {}
            if inner.get("behavior") != "allow":
                return False, inner.get("message")

        return True, None

    def _emit_stream_text(self, text):
        self.emit({"type": "stream_event", "event": {"type": "message_start"}})
        mid = len(text) // 2
        if mid > 0:
            self.emit({
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text[:mid]}},
            })
        self.emit({
            "type": "stream_event",
            "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text[mid:]}},
        })
        self.emit({
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {
                "role": "assistant",
                "model": self.current_model,
                "content": [{"type": "text", "text": text}],
                "usage": {"input_tokens": 120, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
            },
        })

    def _emit_result(self, *, text="", is_error=False, subtype="success", errors=None,
                     api_error_status=None, terminal_reason=None, stop_reason="end_turn",
                     usage=None, context_window=200000, model_usage=None):
        mutate = self.script.get("probe_mutate")
        sub_val = 123 if mutate == "retype_result_subtype" else subtype
        err_flag = "false" if mutate == "retype_result_is_error" else is_error
        resolved_model_usage = (
            model_usage if model_usage is not None else {self.current_model: {"contextWindow": context_window}}
        )
        frame = {
            "type": "result",
            "subtype": sub_val,
            "is_error": err_flag,
            "result": text,
            "stop_reason": stop_reason,
            "modelUsage": resolved_model_usage,
        }
        if mutate != "missing_result_session_id":
            frame["session_id"] = self.session_id
        if errors is not None:
            frame["errors"] = errors
        if api_error_status is not None:
            frame["api_error_status"] = api_error_status
        if terminal_reason is not None:
            frame["terminal_reason"] = terminal_reason
        if usage is not None:
            frame["usage"] = usage
        self.emit(frame)

    def _handle_compact(self, spec):
        for frame in spec.get("billing_frames", []):
            self.emit(frame)
        mode = spec.get("compact_mode", self.script.get("compact_mode", "normal"))
        mutate = self.script.get("probe_mutate")
        if mode == "hang":
            time.sleep(30)
            return
        if mode != "no_boundary":
            post_key = "after_tokens" if mutate == "rename_post_tokens" else "post_tokens"
            self.emit({
                "type": "system",
                "subtype": "compact_boundary",
                "compact_metadata": {"pre_tokens": 90000, post_key: int(spec.get("post_tokens", 1200)), "trigger": "manual"},
                "modelUsage": {self.current_model: {"contextWindow": int(spec.get("context_window", 200000))}},
            })
        if mode == "error":
            self._emit_result(is_error=True, subtype="error_during_execution", errors=["compact failed"])
            return
        self._emit_result(text="", context_window=int(spec.get("context_window", 200000)),
                          usage=spec.get("usage"), model_usage=spec.get("model_usage"))

    def _handle_turn(self, msg):
        text = ((msg.get("message") or {}).get("content")) or ""
        turns = self.script.get("turns")
        if isinstance(turns, list) and self.turn_idx < len(turns):
            spec = turns[self.turn_idx]
        else:
            spec = dict(self.script)
        self.turn_idx += 1

        if spec.get("noisy_stderr") or self.script.get("noisy_stderr"):
            sentinel = spec.get("stderr_sentinel") or self.script.get("stderr_sentinel") or "STDERR_NOISY_SENTINEL"
            chunk = (f"debug stderr line {sentinel} " * 4) + "\n"
            sys.stderr.write(chunk * 3000)  # >256 KiB
            sys.stderr.flush()

        if text.strip() == "/compact":
            self._handle_compact(spec)
            return
        if "billing_frames" in spec:
            for frame in spec["billing_frames"]:
                self.emit(frame)
            self._emit_result(text="OK", usage=spec.get("usage"), model_usage=spec.get("model_usage"))
            return

        if spec.get("emit_rate_limit"):
            self.emit({"type": "rate_limit_event", "rate_limit_info": spec["emit_rate_limit"]})

        if spec.get("emit_rate_limit_second"):
            self.emit({"type": "rate_limit_event", "rate_limit_info": spec["emit_rate_limit_second"]})

        fault = spec.get("wire_fault")
        if fault == "oversized_line":
            self.emit_raw('{"type":"assistant","pad":"' + ("a" * (8 * 1024 * 1024 + 32)) + '"}')
            return
        if fault == "malformed_json":
            self.emit_raw("{not-json-at-all")
            if spec.get("exit_after_fault") or self.script.get("exit_after_fault"):
                sys.exit(0)
            return
        if fault == "eof_mid_turn":
            sys.exit(int(spec.get("eof_exit_code", 1)))
        if fault == "unknown_frames":
            self.emit({"type": "future_frame_type", "payload": "x"})
            self.emit({"type": "system", "subtype": "future_sub", "note": "y"})
        if fault == "unknown_inbound_control":
            resp = self.send_control("mcp_elicitation", {"foo": "bar"})
            self.trace("unknown_inbound_control_resp", resp)

        if "count slowly until interrupted" in text and not spec.get("skip_probe_dispatch"):
            self.interrupt_event.clear()
            self.emit({"type": "stream_event", "event": {"type": "message_start"}})
            self.emit({
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "1, 2..."}},
            })
            if self.script.get("hang_after_interrupt_ack") or self.script.get("hang_interrupt_ack") or self.script.get("error_interrupt"):
                time.sleep(30)
                return
            deadline = time.monotonic() + float(self.script.get("interrupt_wait", 15))
            while not self.interrupt_event.is_set() and time.monotonic() < deadline and not self.reader_done.is_set():
                time.sleep(0.02)
            if self.interrupt_event.is_set():
                self._emit_result(text="", stop_reason="interrupted")
                return
            self._emit_result(text="finished without interrupt")
            return

        if spec.get("action") == "three_call_turn":
            cw = int(spec.get("context_window", 200000))
            self.emit({
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "**Analyzing**\n"}},
            })
            self.emit({
                "type": "assistant",
                "parent_tool_use_id": None,
                "message": {"role": "assistant", "model": self.current_model, "content": [],
                            "usage": {"input_tokens": 8000, "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 0}},
            })
            self.emit({
                "type": "assistant",
                "parent_tool_use_id": "toolu_sub_1",
                "message": {"role": "assistant", "model": self.current_model,
                            "content": [{"type": "text", "text": "subagent text must not leak"}],
                            "usage": {"input_tokens": 150000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}},
            })
            self.emit({
                "type": "assistant",
                "parent_tool_use_id": None,
                "message": {"role": "assistant", "model": self.current_model, "content": [],
                            "usage": {"input_tokens": 15000, "cache_read_input_tokens": 10000, "cache_creation_input_tokens": 0}},
            })
            self.emit({
                "type": "assistant",
                "parent_tool_use_id": None,
                "message": {"role": "assistant", "model": self.current_model,
                            "content": [{"type": "text", "text": "Three calls done"}],
                            "usage": {"input_tokens": 20000, "cache_read_input_tokens": 15000, "cache_creation_input_tokens": 5000}},
            })
            self._emit_result(
                text="Three calls done",
                usage={"input_tokens": 193000, "cache_read_input_tokens": 27000, "cache_creation_input_tokens": 5000},
                context_window=cw,
                model_usage=spec.get("model_usage"),
            )
            return

        if spec.get("action") == "native_compact_turn":
            # Claude Code's own auto-compact in the middle of a turn, with the frames CLI 2.1.354 sends.
            def top_level(content, tokens):
                self.emit({
                    "type": "assistant",
                    "parent_tool_use_id": None,
                    "message": {"role": "assistant", "model": self.current_model, "content": content,
                                "usage": {"input_tokens": tokens, "cache_read_input_tokens": 0,
                                          "cache_creation_input_tokens": 0}},
                })

            top_level([{"type": "tool_use", "id": "toolu_before", "name": "Read", "input": {"file_path": "a.txt"}}], 180000)
            self.emit({
                "type": "user",
                "parent_tool_use_id": None,
                "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_before", "content": "ok"}]},
            })
            self.emit({"type": "system", "subtype": "status", "status": "compacting", "compact_output_chars": 0})
            self.emit({"type": "system", "subtype": "status", "status": None, "compact_result": "success"})
            self.emit({
                "type": "system",
                "subtype": "compact_boundary",
                "compact_metadata": {"trigger": "auto", "pre_tokens": 186000, "post_tokens": 8000, "duration_ms": 5600},
            })
            self.emit({
                "type": "user",
                "isSynthetic": True,
                "parent_tool_use_id": None,
                "message": {"role": "user", "content": [{"type": "text", "text": "SUMMARY_SENTINEL of the earlier work"}]},
            })
            top_level([{"type": "text", "text": "Finished after compaction"}], 20000)
            self._emit_result(
                text="Finished after compaction",
                usage={"input_tokens": 200000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                context_window=int(spec.get("context_window", 200000)),
            )
            return

        tools = spec.get("tools")
        if not isinstance(tools, list) and not spec.get("skip_probe_dispatch"):
            if "Use web search for exactly:" in text:
                q = text.split("Use web search for exactly:", 1)[1].strip()
                tools = [{"name": "WebSearch", "input": {"query": q}, "check_can_use_tool": False}]
            elif "Fetch exactly " in text:
                u = text.split("Fetch exactly ", 1)[1].strip()
                tools = [{"name": "WebFetch", "input": {"url": u}, "check_can_use_tool": True}]
            elif "Use the Write tool to create probe" in text or "request permission to write probe.txt" in text:
                match = re.search(r"probe(?:-[a-z]+)?\.txt", text)
                fname = match.group(0) if match else "probe.txt"
                tools = [{"name": "Write", "input": {"file_path": fname, "content": "probe ok"}, "check_can_use_tool": True}]
            elif "read sample.txt" in text:
                tools = [{"name": "Read", "input": {"file_path": "sample.txt"}, "check_can_use_tool": True}]

        if isinstance(tools, list):
            for idx, tool in enumerate(tools):
                tid = tool.get("id") or f"toolu_{self.turn_idx}_{idx}"
                tname = tool["name"]
                tinput = tool.get("input", {})
                parent_id = tool.get("parent_tool_use_id")
                allowed, _reason = self._run_tool_gate(
                    tname,
                    tinput,
                    tid,
                    parent_tool_use_id=parent_id,
                    skip_hook=bool(tool.get("skip_hook")),
                    check_can_use_tool=tool.get("check_can_use_tool", True),
                    respect_bypass=tool.get("respect_bypass", True),
                )
                self.emit({
                    "type": "assistant",
                    "parent_tool_use_id": parent_id,
                    "message": {
                        "role": "assistant",
                        "model": self.current_model,
                        "content": [{"type": "tool_use", "id": tid, "name": tname, "input": tinput}],
                    },
                })
                self.emit({
                    "type": "user",
                    "parent_tool_use_id": parent_id,
                    "message": {
                        "role": "user",
                        "content": [{"type": "tool_result", "tool_use_id": tid, "is_error": not allowed,
                                     "content": "ok" if allowed else "denied"}],
                    },
                })

        if spec.get("subagent_text"):
            self.emit({
                "type": "assistant",
                "parent_tool_use_id": "toolu_agent_parent",
                "message": {"role": "assistant", "model": self.current_model,
                            "content": [{"type": "text", "text": spec["subagent_text"]}]},
            })

        err = spec.get("error_result")
        if isinstance(err, dict):
            if err.get("assistant_error") or err.get("assistant_api_status"):
                self.emit({
                    "type": "assistant",
                    "parent_tool_use_id": None,
                    **({"error": err["assistant_error"]} if err.get("assistant_error") else {}),
                    **({"api_error_status": err["assistant_api_status"]} if err.get("assistant_api_status") else {}),
                    "message": {"role": "assistant", "model": self.current_model, "content": []},
                })
            self._emit_result(
                text="",
                is_error=err.get("is_error", True),
                subtype=err.get("subtype", "error_during_execution"),
                errors=err.get("errors"),
                api_error_status=err.get("api_error_status"),
                terminal_reason=err.get("terminal_reason"),
                stop_reason=err.get("stop_reason", "end_turn"),
            )
            return

        if spec.get("post_prompt_exit_code") is not None:
            if spec.get("post_prompt_stderr"):
                sys.stderr.write(spec["post_prompt_stderr"])
                sys.stderr.flush()
            sys.exit(int(spec["post_prompt_exit_code"]))

        reply_text = spec.get("reply_text")
        if reply_text is None:
            reply_text = "probe ok" if "lyra-probe-prompt-7f3a" in text else f"reply:{text[:40]}"
        if spec.get("thinking_text"):
            self.emit({
                "type": "stream_event",
                "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": spec["thinking_text"]}},
            })
        if spec.get("assistant_only_text"):
            self.emit({
                "type": "assistant",
                "parent_tool_use_id": None,
                "message": {"role": "assistant", "model": self.current_model,
                            "content": [{"type": "text", "text": reply_text}],
                            "usage": {"input_tokens": 500, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}},
            })
        else:
            self._emit_stream_text(reply_text)
        self._emit_result(text=reply_text, model_usage=spec.get("model_usage"))

    def run(self):
        self._validate_launch()
        if self.script.get("child_pid_file"):
            inherit = bool(self.script.get("child_inherit_pipes"))
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin=subprocess.DEVNULL,
                stdout=None if inherit else subprocess.DEVNULL,
                stderr=None if inherit else subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            Path(self.script["child_pid_file"]).write_text(str(child.pid), encoding="utf-8")

        if self.script.get("startup_exit_code") is not None and (self.resume_arg or self.script.get("startup_exit_always")):
            if self.script.get("startup_stderr"):
                sys.stderr.write(self.script["startup_stderr"])
                sys.stderr.flush()
            sys.exit(int(self.script["startup_exit_code"]))

        reader = threading.Thread(target=self._reader_loop, daemon=True)
        reader.start()
        while True:
            msg = self.in_queue.get()
            if msg is None:
                if self.script.get("emit_late_frames_on_close"):
                    self.emit({
                        "type": "control_response",
                        "response": {"subtype": "success", "request_id": "req_1", "response": {"late": True}},
                    })
                    self.emit({
                        "type": "rate_limit_event",
                        "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.99, "resetsAt": 1900000000},
                    })
                    self._emit_result(text="late result from old child")
                return 0
            mtype = msg.get("type")
            if mtype == "control_request":
                self._handle_control(msg)
            elif mtype == "user":
                self.in_turn = True
                try:
                    self._handle_turn(msg)
                finally:
                    self.in_turn = False


def main():
    for stream, nl in ((sys.stdin, None), (sys.stdout, "\n"), (sys.stderr, "\n")):
        if hasattr(stream, "reconfigure"):
            kwargs = {"encoding": "utf-8"}
            if nl is not None:
                kwargs["newline"] = nl
            stream.reconfigure(**kwargs)
    argv = sys.argv[1:]
    script = _load_script(argv)
    if "--version" in argv:
        _handle_version(script)
    if argv[:2] == ["auth", "status"]:
        _handle_auth_status(script)
    server = FakeClaudeServer(script, sys.argv)
    sys.exit(server.run())


if __name__ == "__main__":
    main()
