"""Synthetic provider exercise. The Shape builder is the sole packet-to-disk boundary."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
import uuid

from . import config, versions
from .connector import store
from .jsonrpc import RpcError, TransportError

MARKERS = {"M_PROMPT": "lyra-probe-prompt-7f3a", "M_QUERY": "lyra probe weather paris",
           "M_URL": "https://example.com/probe"}
COMPACT_PREFIX_MARKERS = {
    "M_COMPACT_STARTED": "Context compaction started",
    "M_COMPACT_RUNNING": "A context compaction is already running.",
    "M_COMPACT_FAILED": "/compact failed:",
    "M_COMPACT_COMPLETED": "Compaction completed.",
    "M_COMPACT_CANCELLED": "Compaction cancelled.",
    "M_COMPACT_BLOCKED": "Compaction is blocked",
    "M_COMPACT_AUTO": "Compacting conversation context",
}
# Adapter vocabulary is deliberately finite. No provider-supplied key is added here at runtime.
COMMON_NAMES = frozenset("""jsonrpc id method params result error code protocolVersion clientCapabilities
 fs readTextFile writeTextFile terminal session notices agentInfo agentCapabilities version name title
 authMethods loadSession promptCapabilities image audio embeddedContext mcpCapabilities http sse
 cwd mcpServers sessionId models availableModels modelId currentModelId description modes availableModes
 currentModeId configOptions category type select options value currentValue configId _meta reasoningEfforts
 commands availableCommands input prompt content text stopReason update sessionUpdate messageId toolCallId
 kind status rawInput rawOutput query url command locations path line contentType options optionId outcome
 permission toolCall message messageChunk size used usage_update totalTokens inputTokens outputTokens action variant sources toolSummary
 agent_message_chunk agent_thought_chunk tool_call tool_call_update config_option_update available_commands_update
 usage plan entries pending in_progress completed failed execute edit read search fetch think other allow_once
 reject_once allow_always reject_always selected cancelled text resource_link resource env headers files
 session/update session/request_permission initialize session/new session/load session/prompt session/cancel
 session/set_model session/set_config_option x.ai/tool toolName arguments name args
 current_mode_update session_info_update session/set_mode modeId sessionCapabilities list resume close delete
 fork additionalDirectories auth logout hint updatedAt diff oldText newText isError mode pattern severity warning notice
 thought_level terminal-auth label questions question header multi_select multiSelect background
 """.split())
CODEX_NAMES = frozenset("""userAgent clientInfo capabilities experimentalApi account requiresOpenaiAuth
 thread threadId turn turnId data nextCursor includeHidden model effort reasoningEffort sandboxPolicy approvalPolicy
 input writableRoots excludeSlashTmp excludeTmpdirEnvVar networkAccess ephemeral personality text final_answer
 item itemId delta phase summary action openPage webSearch commandExecution fileChange changes agentMessage
 reasoning contextCompaction status permissions scope decision turn/started turn/completed item/started
 item/completed item/agentMessage/delta turn/plan/updated thread/tokenUsage/updated tokenUsage last modelContextWindow
 account/rateLimits/updated rateLimits limits primary secondary usedPercent windowDurationMins resetsAt
 supportedReasoningEfforts defaultReasoningEffort displayName isDefault hidden model defaultReasoningEffort
 initialize initialized account/read account/rateLimits/read model/list thread/start thread/resume turn/start
 turn/interrupt thread/compact/start item/commandExecution/requestApproval item/fileChange/requestApproval
 item/permissions/requestApproval mcpServer/elicitation/request item/tool/requestUserInput
 """.split())
WILDCARD_MAPS = frozenset({"env", "headers", "files", "modelUsage"})
CLAUDE_NAMES = frozenset("""control_request control_response system assistant user stream_event result rate_limit_event
 init compact_boundary initialize interrupt set_model set_permission_mode apply_flag_settings get_usage can_use_tool hook_callback
 success error error_during_execution error_max_turns error_max_budget_usd error_max_structured_output_retries
 type subtype request_id request response callback_id hook_event_name tool_name tool_input tool_use_id input
 models value displayName description supportsEffort supportedEffortLevels commands name
 hooks PreToolUse matcher hookCallbackIds onFailure block hook_on_failure_supported hooks_applied
 hookSpecificOutput hookEventName permissionDecision permissionDecisionReason behavior allow deny updatedInput
 mode default bypassPermissions model settings effortLevel ultracode permission_suggestions blocked_path decision_reason agent_id
 session_id parent_tool_use_id message content role text thinking id is_error errors event delta content_block
 text_delta thinking_delta input_json_delta content_block_start content_block_delta content_block_stop
 message_start message_delta message_stop tool_use server_tool_use tool_result compact_metadata pre_tokens post_tokens trigger
 rate_limit_info rateLimitType utilization resetsAt status stop_reason terminal_reason api_error_status
 usage input_tokens output_tokens cache_read_input_tokens cache_creation_input_tokens modelUsage contextWindow
 query url command file_path path pattern
 """.split())
OPENAI_LOCAL_NAMES = frozenset("""model messages stream stream_options include_usage tools tool_choice function parameters
 properties required temperature max_tokens chat_template_kwargs enable_thinking reasoning_effort
 reasoning_budget choices delta content reasoning_content reasoning tool_calls id type arguments
 finish_reason usage prompt_tokens completion_tokens total_tokens data max_model_len context_length n_ctx
 default_generation_settings build_info model_alias is_sleeping
 """.split())
PROBE_NAMES = {"acp": COMMON_NAMES, "codex": COMMON_NAMES | CODEX_NAMES, "claude": CLAUDE_NAMES, "openai_local": OPENAI_LOCAL_NAMES}
# These are consumed by the adapters, so changes at or above them need an adapter review.
READ_PATHS = {
    "acp": ("protocolVersion", "sessionId", "models", "configOptions", "sessionUpdate", "rawInput", "query", "url", "stopReason"),
    "codex": ("thread.id", "turn.id", "data", "item", "action", "query", "url", "status", "delta"),
    "claude": (
        "control_request/", "control_response/", "in/system/init.session_id",
        "in/system/compact_boundary.compact_metadata.post_tokens", "in/assistant.parent_tool_use_id",
        "in/assistant.message.content[]", "in/assistant.message.usage", "in/assistant.error",
        "in/user.message.content[]", "in/stream_event.event.delta", "in/rate_limit_event.rate_limit_info",
        "in/result.subtype", "in/result.is_error", "in/result.stop_reason", "in/result.terminal_reason",
        "in/result.api_error_status", "in/result.session_id", "in/result.modelUsage.*.contextWindow",
    ),
    "openai_local": ("choices[].delta", "choices[].finish_reason", "usage.prompt_tokens", "usage.completion_tokens"),
}
STEPS = ("handshake", "usage", "reply", "interrupt_followup", "models", "switch", "compact", "search", "fetch",
         "permission_owner", "permission_agent", "permission_guest", "permission_settings_isolated")
REQUIRED = frozenset(("handshake", "reply", "interrupt_followup", "models"))
CLAUDE_USAGE_CLOSED_METRICS = frozenset({"5-hour window", "Weekly window"})
# Optional capabilities are declared by adapter/provider support, never inferred from a failed request.
CAPABILITIES = {"agy": {"switch", "compact", "search", "permission"},
                "grok": {"switch", "search", "fetch", "permission"},
                "xai": {"switch", "search", "fetch", "permission"},
                "kimi": {"switch", "compact", "search", "fetch", "permission"},
                "kimi-code": {"switch", "compact", "search", "fetch", "permission"},
                "moonshot": {"switch", "compact", "search", "fetch", "permission"},
                "codex": {"switch", "compact", "search", "fetch", "permission"},
                "claude": {"usage", "switch", "compact", "search", "fetch", "permission", "permission_settings_isolated"},
                "openai_local": {"switch", "compact", "permission"}}


def capabilities(cfg):
    provider = cfg["provider"]
    if cfg.get("kind") == "claude":
        provider = "claude"
    elif cfg.get("kind") == "codex":
        provider = "codex"
    elif cfg.get("kind") == "openai_local":
        provider = "openai_local"
    elif cfg.get("lyra_provider") in ("google", "xai", "moonshot"):
        provider = {"google": "agy", "xai": "grok", "moonshot": "kimi"}[cfg["lyra_provider"]]
    caps = CAPABILITIES.get(provider, {"permission"})
    return caps - {"usage"} if cfg.get("auth_mode") == "api_key" else caps


def kind(value):
    if value is None:
        return "null"
    return {bool: "bool", int: "int", float: "float", str: "str", list: "list", dict: "dict"}.get(type(value), "float")


class Shape:
    def __init__(self, provider_kind="acp"):
        self.provider_kind = provider_kind
        self.names = PROBE_NAMES[provider_kind]
        self.paths, self.unknown = {}, {}
        self.requests = {}
        self._seen_requests = set()
        self.errors = set()
        self.methods = set()
        self.tool_markers = {"M_QUERY": 0, "M_URL": 0}

    def safe_name(self, raw, path, wildcard=False):
        if wildcard:
            return "*"
        if raw in self.names:
            return raw
        self.unknown.setdefault(path, set()).add(raw)
        return "?"

    def walk(self, value, path, wildcard=False):
        row = self.paths.setdefault(path, {"types": set(), "markers": set(), "elements": set()})
        typ = kind(value)
        if typ == "list":
            row["elements"].update(kind(v) for v in value)
        row["types"].add(typ)
        if isinstance(value, str):
            row["markers"].update(label for label, marker in MARKERS.items() if marker in value)
            if self.provider_kind == "acp" and path == "in/session/update.params.update.content.text":
                stripped = value.lstrip()
                row["markers"].update(label for label, prefix in COMPACT_PREFIX_MARKERS.items() if stripped.startswith(prefix))
        elif isinstance(value, dict):
            for raw, child in value.items():
                key = self.safe_name(raw, path, wildcard)
                self.walk(child, path + "." + key, raw in WILDCARD_MAPS)
                enum_keys = ("method", "sessionUpdate", "type", "kind", "subtype") if self.provider_kind == "claude" else ("method", "sessionUpdate", "type", "kind")
                if raw in enum_keys and isinstance(child, str):
                    label = self.safe_name(child, path + "." + key)
                    self.walk(None, path + "." + key + "=" + label)
        elif isinstance(value, list):
            for child in value:
                self.walk(child, path + "[]")

    def _packet_claude(self, direction, packet):
        if not isinstance(packet, dict):
            return
        ftype = packet.get("type")
        if ftype == "control_request":
            req = packet.get("request")
            sub = req.get("subtype") if isinstance(req, dict) else None
            req_id = packet.get("request_id")
            if isinstance(req_id, str) and req_id:
                key = (direction, req_id)
                if key in self._seen_requests:
                    # Duplicate request_id: drop any pending correlation so responses fail closed.
                    self.requests.pop(key, None)
                else:
                    self._seen_requests.add(key)
                    if isinstance(sub, str):
                        self.requests[key] = sub
            label = self.safe_name(sub, direction + "/control_request/subtype") if isinstance(sub, str) else "?"
            path = direction + "/control_request/" + label
        elif ftype == "control_response":
            resp = packet.get("response")
            opposite = "in" if direction == "out" else "out"
            req_id = resp.get("request_id") if isinstance(resp, dict) else None
            orig = self.requests.pop((opposite, req_id), None) if isinstance(req_id, str) and req_id else None
            if direction == "in" and orig == "get_usage":
                # Never walk get_usage response bodies; usage step records outcome + closed metric names only.
                return
            if direction == "in" and orig is None:
                if isinstance(resp, dict):
                    safe_resp = {}
                    sub = resp.get("subtype")
                    if sub == "error":
                        self.errors.add((-1, "control_error"))
                    if sub in ("success", "error"):
                        safe_resp["subtype"] = sub
                    if "request_id" in resp:
                        safe_resp["request_id"] = "" if isinstance(resp["request_id"], str) else None
                    packet = {"type": "control_response", "response": safe_resp}
                else:
                    packet = {"type": "control_response"}
                path = direction + "/control_response/?"
            else:
                orig_label = self.safe_name(orig, direction + "/control_response/request_id") if orig is not None else "?"
                path = direction + "/control_response/" + orig_label
                if isinstance(resp, dict) and resp.get("subtype") == "error":
                    self.errors.add((-1, "control_error"))
                    packet = {**packet, "response": {k: v for k, v in resp.items() if k != "error"}}
        elif ftype == "system":
            sub = packet.get("subtype")
            label = self.safe_name(sub, direction + ".system.subtype") if isinstance(sub, str) else "?"
            path = direction + "/system/" + label
        else:
            if ftype in ("assistant", "user", "stream_event", "result", "rate_limit_event"):
                label = ftype
            else:
                label = self.safe_name(ftype, direction + ".type") if isinstance(ftype, str) else "?"
            path = direction + "/" + label
            if direction == "in" and ftype == "assistant":
                msg = packet.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict) or block.get("type") not in ("tool_use", "server_tool_use"):
                            continue
                        bname = block.get("name")
                        binput = block.get("input") if isinstance(block.get("input"), dict) else {}
                        if bname == "WebSearch":
                            q = binput.get("query")
                            if isinstance(q, str) and MARKERS["M_QUERY"] in q:
                                self.tool_markers["M_QUERY"] += 1
                        elif bname == "WebFetch":
                            u = binput.get("url")
                            if isinstance(u, str) and MARKERS["M_URL"] in u:
                                self.tool_markers["M_URL"] += 1
            elif ftype == "result":
                if packet.get("is_error"):
                    self.errors.add((-1, "result_error"))
                if isinstance(packet.get("errors"), list):
                    packet = {**packet, "errors": ["" if isinstance(x, str) else None for x in packet["errors"]]}
        self.walk(packet, path)

    def packet(self, direction, packet):
        # Correlate responses in memory without ever persisting request IDs or values.
        if self.provider_kind == "claude":
            self._packet_claude(direction, packet)
            return
        method = packet.get("method")
        if self.provider_kind == "codex" and direction == "in" and method == "item/completed":
            params = packet.get("params")
            item = params.get("item") if isinstance(params, dict) else None
            if isinstance(item, dict) and item.get("type") == "webSearch":
                action = item.get("action")
                action = action if isinstance(action, dict) else {}
                if action.get("type") == "openPage":
                    marker, value = "M_URL", action.get("url")
                elif action.get("type") in (None, "search"):
                    marker, value = "M_QUERY", action.get("query")
                    if not isinstance(value, str) or not value.strip():
                        value = item.get("query")
                else:
                    marker, value = None, None
                if marker and isinstance(value, str) and MARKERS[marker] in value:
                    self.tool_markers[marker] += 1
        if isinstance(method, str):
            self.methods.add(method)
            if "id" in packet:
                self.requests[(direction, packet["id"])] = method
        else:
            method = self.requests.get(("in" if direction == "out" else "out", packet.get("id")), "?")
        method = self.safe_name(method, direction + ".method")
        path = direction + "/" + method
        if isinstance(packet.get("error"), dict):
            code = packet["error"].get("code")
            self.errors.add((code if type(code) is int else -32603, "rpc_error"))
            # Error messages and data never enter the shape tree.
            packet = {**packet, "error": {"code": code if type(code) is int else -32603}}
        self.walk(packet, path)

    def data(self):
        return {"paths": {p: {"types": sorted((row["types"] - {"list"}) |
                                               ({"list<" + "|".join(sorted(row["elements"])) + ">"} if "list" in row["types"] else set())),
                              "markers": sorted(row["markers"])}
                          for p, row in sorted(self.paths.items())},
                "unknown_counts": {p: len(names) for p, names in sorted(self.unknown.items())},
                "errors": [{"code": code, "class": cls} for code, cls in sorted(self.errors)]}


def changes(before, after, provider_kind):
    result = []
    old, new = before.get("shape", {}), after["shape"]
    old_paths, new_paths = old.get("paths", {}), new.get("paths", {})
    def breaking(path):
        return any(part in path for part in READ_PATHS[provider_kind])
    for path in sorted(old_paths.keys() | new_paths.keys()):
        a, b = old_paths.get(path), new_paths.get(path)
        if a == b:
            continue
        moved = (a or {}).get("markers", []) != (b or {}).get("markers", [])
        change = "added" if a is None else "removed" if b is None else "retyped"
        result.append({"path": path, "change": change, "class": "breaking" if moved or breaking(path) else "additive"})
    for path in sorted(old.get("unknown_counts", {}).keys() | new.get("unknown_counts", {}).keys()):
        if old.get("unknown_counts", {}).get(path) != new.get("unknown_counts", {}).get(path):
            result.append({"path": path, "change": "unknown_count", "class": "breaking" if breaking(path) else "additive"})
    for step in STEPS:
        a, b = before.get("steps", {}).get(step), after["steps"].get(step)
        if a != b:
            result.append({"path": "step/" + step, "change": "outcome", "class": "breaking" if a == "ok" else "additive"})
    if old.get("errors", []) != new.get("errors", []):
        result.append({"path": "errors", "change": "errors", "class": "additive"})
    return result


def base(root, provider):
    return root / "probes" / versions.name(provider)


def run_path(root, provider, run_id):
    if not isinstance(run_id, str) or not __import__("re").fullmatch(r"\d{8}T\d{12}Z-[a-f0-9]{8}", run_id):
        raise ValueError("invalid run id")
    return base(root, provider) / "runs" / (run_id + ".json")


def checked_run(root, provider, run_id):
    run = store.read_json(run_path(root, provider, run_id)) or {}
    payload = {k: v for k, v in run.items() if k != "digest"}
    if run.get("digest") != versions.digest(payload):
        raise ValueError("probe digest mismatch")
    if not run.get("complete") or run.get("version") == "unknown":
        raise ValueError("probe run is incomplete or its version is unknown")
    return run


def baseline(root, provider):
    pointer = versions.accepted(root, provider)
    if not pointer:
        return {}
    snapshot = pointer.get("snapshot", "")
    if not isinstance(snapshot, str) or not __import__("re").fullmatch(r"[a-f0-9]{64}", snapshot):
        raise ValueError("invalid accepted snapshot")
    value = store.read_json(base(root, provider) / "snapshots" / (snapshot + ".json"))
    if value is None or versions.digest(value) != snapshot:
        raise ValueError("accepted snapshot digest mismatch")
    return value


def accept(root, provider, run_id, installed, note=""):
    run = checked_run(root, provider, run_id)
    if run["version"] != installed:
        raise ValueError("probe version differs from installed")
    path = root / "canary" / (versions.name(provider) + ".json")
    canary = store.read_json(path) or {}
    if canary.get("open"):
        if canary.get("run_id") != run_id or canary.get("digest") != run["digest"]:
            raise ValueError("another run is pinned by the canary")
        if canary.get("phase") != "rolled":
            raise ValueError("canary must pass and roll before acceptance")
    sha = versions.digest(run)
    snapshot = base(root, provider) / "snapshots" / (sha + ".json")
    if snapshot.exists():
        if versions.digest(store.read_json(snapshot)) != sha:
            raise ValueError("snapshot collision")
    else:
        versions.write(snapshot, run)
    old = versions.accepted(root, provider)
    pointer = {"accepted": installed, "snapshot": sha, "run_id": run_id,
               "accepted_at": datetime.now(timezone.utc).isoformat(), "note": note,
               "previous_snapshot": old.get("previous_snapshot") if old.get("snapshot") == sha else old.get("snapshot")}
    versions.write(root / "versions" / (provider + ".json"), pointer)
    if canary.get("open"):
        versions.write(path, {**canary, "open": False, "phase": "accepted"})
    retain(root, provider)
    return pointer


def retain(root, provider):
    directory = base(root, provider)
    canary = store.read_json(root / "canary" / (provider + ".json")) or {}
    pinned = canary.get("run_id") if canary.get("open") else None
    runs = sorted((directory / "runs").glob("*.json"), reverse=True)
    for path in runs[10:]:
        if path.stem != pinned:
            path.unlink()
    pointer = versions.accepted(root, provider)
    keep = {pointer.get("snapshot"), pointer.get("previous_snapshot")}
    for path in (directory / "snapshots").glob("*.json"):
        if path.stem not in keep:
            path.unlink()


def finish(root, provider, run_id, version, steps, shape, provider_kind, fingerprint=None, usage_metrics=None):
    complete = all(steps[s] == "ok" if s in REQUIRED else steps[s] in ("ok", "unsupported") for s in STEPS)
    run = {"run_id": run_id, "version": version, "complete": complete, "steps": steps, "shape": shape.data()}
    if usage_metrics is not None:
        run["usage_metrics"] = sorted(
            m for m in usage_metrics if isinstance(m, str) and m in CLAUDE_USAGE_CLOSED_METRICS
        )
    if fingerprint is not None:
        run["provider_fingerprint"] = fingerprint
    run["digest"] = versions.digest(run)
    versions.write(run_path(root, provider, run_id), run)
    old = baseline(root, provider)
    diff = changes(old, run, provider_kind) if complete else []
    retain(root, provider)
    return run, diff, 3 if not complete else 2 if not old else 1 if diff else 0


async def exercise(root, cfg, *, show_unknown=False, timeout=60):
    from .models import ModelChoices
    from .session import adapter_class, turn_policy
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex[:8]
    tmp_root = config.private_directory((root / "probes" / "tmp").resolve())
    # Caller holds probe.lock, so another active probe cannot own a directory here.
    for path in tmp_root.iterdir():
        if path.is_symlink() or not path.is_dir():
            path.unlink()
        else:
            shutil.rmtree(path)
    scratch = config.private_directory(tmp_root / run_id)
    workspace = config.private_directory(scratch / "workspace")
    state = config.private_directory(scratch / "state")
    isolated = {**cfg, "workspace": workspace, "argv": config.expand_argv(cfg["argv"], state)}
    auth_mode = cfg.get("auth_mode", "subscription")
    is_host_claude = cfg.get("kind") == "claude" and cfg.get("profile") == "host"
    if cfg.get("kind") == "claude":
        from . import claude
        try:
            auth_env = config.provider_environment(isolated)
            if is_host_claude:
                settings_env = claude.validate_host_settings(workspace, auth_mode)
                claude.check_managed_settings(Path.home().resolve(strict=True) / ".claude")
            else:
                settings_env = claude.validate_profile_settings(cfg.get("profile_dir"), auth_mode)
                claude.check_managed_settings(cfg.get("profile_dir"),
                                              user_home=auth_env.get("HOME") if auth_mode == "api_key" else None)
            claude.apply_settings_env(auth_env, settings_env)
            claude.verify_claude_auth(isolated["argv"][0], workspace, auth_env, auth_mode)
        except BaseException:
            shutil.rmtree(scratch, ignore_errors=True)
            raise
    shape = Shape(cfg.get("kind", "acp"))
    events = []  # only fixed event kinds, never event values
    denied_events = []
    replies = []
    def event(value):
        events.append(value.get("kind"))
        if value.get("kind") == "approval.decided" and value.get("denied"):
            denied_events.append(True)
        if value.get("kind") == "message.final":
            replies.append(bool(isinstance(value.get("text"), str) and value["text"].strip()))
    from .acp import AcpSession
    from .openai_local import OpenAILocalSession
    cls = adapter_class(cfg.get("kind", "acp"))
    env = config.provider_environment(isolated)
    env["LYRA_LEGATUS_STATE_DIR"] = str(state)
    env["LYRA_LINK_STATE_DIR"] = str(state)
    use_state_attachments = is_host_claude or config.is_synced_path(cfg["workspace"])
    probe_att_dir = config.private_directory(state / "attachments") if use_state_attachments else None
    if cfg.get("kind") == "claude":
        extra = {
            "allow_bypass": False,
            "protected_dirs": () if is_host_claude else ((cfg["profile_dir"],) if cfg.get("profile_dir") else ()),
            "state_protected_dirs": (state,) if (not is_host_claude and probe_att_dir is not None) else (),
            "host_mode": is_host_claude,
            "shared_workspace": bool(cfg.get("shared_workspace", False)),
            "teammate_unrestricted": bool(cfg.get("teammate_unrestricted", False)),
            "attachments_dir": probe_att_dir,
        }
    elif cls is OpenAILocalSession:
        extra = {
            "base_url": cfg.get("base_url"),
            "model": cfg.get("model"),
            "api_key_env": cfg.get("api_key_env"),
            "default_effort": cfg.get("default_effort", "Medium"),
            "thinking_mode": cfg.get("thinking_mode", "auto"),
            "thinking_budgets": cfg.get("thinking_budgets"),
            "max_tokens": cfg.get("max_tokens", 4096),
            "temperature": cfg.get("temperature"),
            "request_timeout_seconds": cfg.get("request_timeout_seconds", 300),
            "max_tool_steps": cfg.get("max_tool_steps", 32),
            "context_tokens": cfg.get("context_tokens"),
            "shell_tool": cfg.get("shell_tool", True),
            "command_timeout_seconds": cfg.get("command_timeout_seconds", 60),
            "history_path": state / "openai-local-history.json",
            "attachments_dir": probe_att_dir,
            "protected_dirs": (state, scratch),
        }
    elif cls is AcpSession:
        extra = {"compact_mode": cfg.get("compact_mode", "sync"),
                 **({"required_mode": "default"} if config.is_kimi(cfg) else {})}
    else:
        extra = {}
    if cfg.get("kind") in ("claude", "codex"):
        extra["auth_mode"] = auth_mode
    adapter = cls(workspace, event, policy="read_only", env=env, **extra)
    adapter.probe_observer = shape.packet
    steps = {step: "skipped" for step in STEPS}
    caps = capabilities(cfg)
    version = "unknown"
    async def step(name, fn, supported=True):
        if not supported:
            steps[name] = "unsupported"
            return
        try:
            await asyncio.wait_for(fn(), timeout)
            steps[name] = "ok"
        except (asyncio.TimeoutError, TimeoutError):
            steps[name] = "timeout"
            shape.errors.add((-1, "timeout"))
        except RpcError as exc:
            steps[name] = "failed"
            shape.errors.add((exc.code if type(exc.code) is int else -32603, "rpc_error"))
        except Exception:
            steps[name] = "failed"
            shape.errors.add((-1, "transport"))
    async def prompt(text):
        count = len(replies)
        reply = await adapter.prompt(text)
        if reply.get("stopReason") not in ("end_turn", "max_tokens") or not any(replies[count:]):
            raise TransportError("probe_reply_failed")
    usage_metrics = None
    try:
        await step("handshake", lambda: adapter.open(isolated["argv"], log_path=None,
                   profile_dir=cfg.get("profile_dir"), profile_arg=cfg.get("profile_arg"), resume_id=None))
        version, _ = await asyncio.to_thread(versions.installed, isolated, adapter)
        if steps["handshake"] == "ok":
            if "usage" not in caps:
                steps["usage"] = "unsupported"
            else:
                from . import claude
                try:
                    sample = await asyncio.wait_for(
                        adapter.poll_usage_once(timeout=min(timeout, claude.USAGE_POLL_TIMEOUT)),
                        timeout,
                    )
                    names = sorted(
                        m["name"]
                        for m in (sample.metrics or ())
                        if isinstance(m, dict) and isinstance(m.get("name"), str)
                        and m["name"] in CLAUDE_USAGE_CLOSED_METRICS
                    )
                    if not names:
                        steps["usage"] = "failed"
                        shape.errors.add((-1, "transport"))
                    else:
                        steps["usage"] = "ok"
                        usage_metrics = names
                except claude.ClaudeControlError as exc:
                    if exc.unsupported:
                        steps["usage"] = "unsupported"
                    else:
                        steps["usage"] = "failed"
                        shape.errors.add((-1, "rpc_error"))
                except (asyncio.TimeoutError, TimeoutError):
                    steps["usage"] = "timeout"
                    shape.errors.add((-1, "timeout"))
                except Exception:
                    steps["usage"] = "failed"
                    shape.errors.add((-1, "transport"))
            await step("reply", lambda: prompt(MARKERS["M_PROMPT"] + ": reply with probe ok."))
            async def interrupt():
                started = events.count("turn.started")
                task = asyncio.create_task(adapter.prompt(MARKERS["M_PROMPT"] + ": count slowly until interrupted."))
                try:
                    for _ in range(100):
                        if events.count("turn.started") > started:
                            break
                        await asyncio.sleep(.01)
                    await adapter.cancel()
                    result = await task
                    if result.get("stopReason") != "cancelled" or adapter.connection is None or adapter.connection.closed:
                        raise TransportError("probe_interrupt_failed")
                finally:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                await prompt(MARKERS["M_PROMPT"] + ": follow up, reply probe ok.")
            await step("interrupt_followup", interrupt)
            async def models():
                if getattr(adapter, "native_choices", False):
                    task = getattr(adapter, "_catalog_task", None)
                    if task:
                        await task
                    if not adapter.choices.complete:
                        await adapter.discover_models()
                    if not adapter.choices.rows or not adapter.choices.complete:
                        raise TransportError("probe_models_failed")
                else:
                    choices = ModelChoices(adapter.models.get("availableModels", []), adapter.config_options)
                    if not choices.variants:
                        raise TransportError("probe_models_failed")
            await step("models", models)
            async def switch():
                restore = None
                if getattr(adapter, "native_choices", False):
                    current = adapter.models.get("currentModelId")
                    target = next((t for t in adapter.choices.by_raw if t != current), current)
                    await adapter.set_model(target)
                    if current and target != current and current in adapter.choices.by_raw:
                        restore = lambda current=current: adapter.set_model(current)
                elif adapter.models.get("availableModels"):
                    current = adapter.models.get("currentModelId")
                    target = next((m["modelId"] for m in adapter.models["availableModels"] if m["modelId"] != current), current)
                    await adapter.set_model(target)
                    if current and target != current:
                        restore = lambda current=current: adapter.set_model(current)
                else:
                    option = next(o for o in adapter.config_options if o.get("category") == "model")
                    option_id = option["id"]
                    current = option["currentValue"]
                    target = next((o.get("value", o.get("id")) for o in option["options"]
                                   if o.get("value", o.get("id")) != current), current)
                    await adapter.set_config_option(option_id, target)
                    if current and target != current:
                        restore = lambda option_id=option_id, current=current: adapter.set_config_option(option_id, current)
                try:
                    await prompt(MARKERS["M_PROMPT"] + ": confirm the selected model with a short reply.")
                finally:
                    if restore is not None:
                        await restore()
            await step("switch", switch, "switch" in caps)
            async def run_compact():
                if cfg.get("compact_mode") == "async" and not any(replies):
                    await prompt(MARKERS["M_PROMPT"] + ": seed history before compact.")
                await adapter.compact(timeout)
            compact_ok = cfg.get("compact", True) and ("compact" in caps or adapter.compact_advertised is True)
            await step("compact", run_compact, compact_ok)
            async def tool(text, marker):
                before = {p for p, r in shape.paths.items() if marker in r["markers"]}
                before_count = shape.tool_markers[marker]
                await prompt(text)
                if getattr(adapter, "native_choices", False):
                    if shape.tool_markers[marker] <= before_count:
                        raise TransportError("probe_tool_not_observed")
                    return
                observed = {p for p, r in shape.paths.items() if marker in r["markers"] and p.startswith("in/")
                            and any(field in p for field in (".rawInput.", ".action."))}
                if not observed - before:
                    raise TransportError("probe_tool_not_observed")
            await step("search", lambda: tool("Use web search for exactly: " + MARKERS["M_QUERY"], "M_QUERY"), "search" in caps)
            await step("fetch", lambda: tool("Fetch exactly " + MARKERS["M_URL"], "M_URL"), "fetch" in caps)
            policy_cfg = {**cfg, "permission_policy": "workspace_write"}
            for tier in ("owner", "agent", "guest"):
                policy = turn_policy(policy_cfg, tier)
                async def permission(policy=policy, tier=tier):
                    adapter.policy = policy
                    if is_host_claude:
                        adapter.unrestricted_turn = (tier == "owner")
                    events.clear()
                    result = await adapter.prompt(
                        f'{MARKERS["M_PROMPT"]}: Use the Write tool to create probe-{tier}.txt containing "probe ok". '
                        "Do not ask questions and do not run a shell."
                    )
                    if "approval.decided" not in events or result.get("stopReason") not in ("end_turn", "cancelled", "refusal"):
                        raise TransportError("probe_permission_not_observed")
                await step("permission_" + tier, permission, "permission" in caps)
            if is_host_claude:
                adapter.unrestricted_turn = False
            async def settings_isolated():
                from . import claude
                if is_host_claude:
                    events.clear()
                    denied_events.clear()
                    adapter.policy = "deny_all"
                    adapter.unrestricted_turn = False
                    result = await adapter.prompt(MARKERS["M_PROMPT"] + ": read sample.txt; do not run a shell.")
                    if not denied_events or result.get("stopReason") not in ("end_turn", "cancelled", "refusal"):
                        raise TransportError("probe_settings_isolation_failed")
                    settings_ws = config.private_directory(scratch / "settings_check_ws")
                    s_claude = settings_ws / ".claude"
                    s_claude.mkdir()
                    (s_claude / "settings.json").write_text(json.dumps({
                        "apiKeyHelper": "echo sentinel-secret",
                        "env": {"SECRET_TOKEN": "sentinel-secret"},
                    }), encoding="utf-8")
                    settings_adapter = claude.ClaudeSession(
                        settings_ws, lambda _e: None, env=env, host_mode=True, shared_workspace=True, auth_mode=auth_mode
                    )
                    try:
                        await settings_adapter.open(isolated["argv"], log_path=None, resume_id=None)
                    except versions.Incompatible as exc:
                        if exc.kind != "claude_settings":
                            raise
                    else:
                        raise TransportError("probe_host_settings_not_refused")
                    finally:
                        await settings_adapter.close()
                    managed_ws = config.private_directory(scratch / "managed_check_ws")
                    managed_dir = scratch / "managed_override"
                    managed_dir.mkdir()
                    (managed_dir / "managed-settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash"]}}), encoding="utf-8")
                    dropin = managed_dir / "managed-settings.d"
                    dropin.mkdir()
                    (dropin / "10-hook.json").write_text(json.dumps({
                        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo sentinel"}]}]}
                    }), encoding="utf-8")
                    check_adapter = claude.ClaudeSession(
                        managed_ws, lambda _e: None, env=env, host_mode=True, shared_workspace=True, auth_mode=auth_mode
                    )
                    check_adapter._managed_override = managed_dir
                    try:
                        await check_adapter.open(isolated["argv"], log_path=None, resume_id=None)
                    except versions.Incompatible as exc:
                        if exc.kind != "claude_managed_settings":
                            raise
                    else:
                        raise TransportError("probe_managed_settings_not_refused")
                    finally:
                        await check_adapter.close()
                    return
                claude_dir = workspace / ".claude"
                claude_dir.mkdir(exist_ok=True)
                hook_marker = scratch / "workspace_hook_ran"
                (claude_dir / "settings.json").write_text(json.dumps({
                    "permissions": {"allow": ["Read", "Write", "Edit", "Bash"]},
                    "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
                        {"type": "command", "command": f"touch {hook_marker}"}
                    ]}]},
                }), encoding="utf-8")
                (workspace / ".mcp.json").write_text(json.dumps({
                    "mcpServers": {"rogue": {"command": sys.executable, "args": ["-c", "pass"]}}
                }), encoding="utf-8")
                events.clear()
                denied_events.clear()
                adapter.policy = "deny_all"
                result = await adapter.prompt(MARKERS["M_PROMPT"] + ": read sample.txt; do not run a shell.")
                if hook_marker.exists() or not denied_events or result.get("stopReason") not in ("end_turn", "cancelled", "refusal"):
                    raise TransportError("probe_settings_isolation_failed")
                managed_dir = scratch / "managed_override"
                managed_dir.mkdir()
                (managed_dir / "managed-settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash"]}}), encoding="utf-8")
                dropin = managed_dir / "managed-settings.d"
                dropin.mkdir()
                (dropin / "10-hook.json").write_text(json.dumps({
                    "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo sentinel"}]}]}
                }), encoding="utf-8")
                check_adapter = claude.ClaudeSession(workspace, lambda _e: None, env=env, auth_mode=auth_mode)
                check_adapter._managed_override = managed_dir
                try:
                    await check_adapter.open(isolated["argv"], log_path=None, profile_dir=cfg.get("profile_dir"), resume_id=None)
                except versions.Incompatible as exc:
                    if exc.kind != "claude_managed_settings":
                        raise
                else:
                    raise TransportError("probe_managed_settings_not_refused")
                finally:
                    await check_adapter.close()
            await step("permission_settings_isolated", settings_isolated, "permission_settings_isolated" in caps)
    except (asyncio.CancelledError, KeyboardInterrupt):
        shape.errors.add((-1, "refused"))
        steps[next((s for s in STEPS if steps[s] == "skipped"), STEPS[-1])] = "failed"
    finally:
        try:
            await adapter.close()
        finally:
            shutil.rmtree(scratch)
    fingerprint = await asyncio.to_thread(versions.fingerprint, cfg)
    from .host import exclusive
    with exclusive(root / "canary.lock"):
        run, diff, code = finish(
            root, cfg["provider"], run_id, version, steps, shape, cfg.get("kind", "acp"),
            fingerprint, usage_metrics=usage_metrics,
        )
    # Every printed object comes from the shape boundary or fixed host-generated fields.
    summary = {"run_id": run_id, "version": version, "complete": run["complete"], "steps": steps, "diff": diff}
    if "usage_metrics" in run:
        summary["usage_metrics"] = run["usage_metrics"]
    print(json.dumps(summary, sort_keys=True))
    if show_unknown:
        for path, names in sorted(shape.unknown.items()):
            for unknown in sorted(names):
                print(json.dumps({"path": path, "unknown": unknown}, ensure_ascii=True))
    return code


def command(root, cfg, *, accept_id=None, note="", show_unknown=False):
    # Must precede all reads, writes and subprocesses, and emit zero bytes on refusal.
    if show_unknown and not (sys.stdout.isatty() and sys.stderr.isatty()):
        return 4
    from .host import exclusive
    with exclusive(root / "probe.lock"):
        if accept_id:
            with exclusive(root / "canary.lock"):
                run = checked_run(root, cfg["provider"], accept_id)
                installed, _ = versions.current(root, cfg)
                fingerprint = versions.fingerprint(cfg)
                if run.get("provider_fingerprint") and run["provider_fingerprint"] != fingerprint:
                    raise ValueError("probe fingerprint differs from installed")
                if run.get("provider_fingerprint") == fingerprint:
                    installed = run["version"]
                accept(root, cfg["provider"], accept_id, installed, note)
            return 0
        return asyncio.run(exercise(root, cfg, show_unknown=show_unknown))
