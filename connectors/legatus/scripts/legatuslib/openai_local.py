"""Native loopback OpenAI-compatible (/v1/chat/completions) Legatus adapter."""
import asyncio
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import logging
import os
from pathlib import Path
import socket
import threading
import time
from urllib.parse import urlparse
import uuid

from . import local_pool, local_tools
from .connector import model_adapter, store
from .events import DEFAULT_SHOW_PROGRAM_NAMES, ThoughtHeadline, normalize
from .guardrails import ActiveTools, calibrated_context_pct
from .jsonrpc import TransportError
from .models import ModelChoices
from .verification import VERIFICATION_ERROR_KIND, detect_provider_error_verification


log = logging.getLogger(__name__)

PROTOCOL = "openai-local-http"
EFFORTS = ("Off", "Low", "Medium", "High")
THINKING_MODES = ("auto", "qwen_chat_template", "reasoning_effort", "both", "none")
MAX_SSE_FRAME_BYTES = 4 * 1024 * 1024
MAX_CONTINUATIONS = 2
MAX_TOOL_TRUNCATIONS = 2
COMPACT_TOOL_STUB_LIMIT = 4096
DEFAULT_CONTEXT_TOKENS = 32768
CONTEXT_FULL_NEEDLES = (
    "context_length_exceeded",
    "exceed_context_size",
    "maximum context length",
    "context window",
    "context limit",
    "context size",
    "prompt is too long",
    "too many tokens",
    "n_ctx",
)


class _AbortableHTTPConnection(HTTPConnection):
    def __init__(self, host, port=None, timeout=None, *, on_connect=None):
        super().__init__(host, port=port, timeout=timeout)
        self._on_connect = on_connect
        self._raw_sock = None

    def connect(self):
        super().connect()
        self._raw_sock = self.sock
        if self._on_connect is not None:
            self._on_connect(self)


class _AbortableHTTPSConnection(HTTPSConnection):
    def __init__(self, host, port=None, timeout=None, *, on_connect=None):
        super().__init__(host, port=port, timeout=timeout)
        self._on_connect = on_connect
        self._raw_sock = None

    def connect(self):
        super().connect()
        self._raw_sock = self.sock
        if self._on_connect is not None:
            self._on_connect(self)


class _HttpStatusError(Exception):
    def __init__(self, status, body_text):
        self.status = status
        self.body_text = body_text
        super().__init__(f"HTTP {status}")


class _ContextFullError(Exception):
    pass


class _CancelledError(Exception):
    pass


class _ThinkStreamFilter:
    """Streaming chunk-safe splitter extracting inline <think>...</think> spans."""

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self):
        self.inside = False
        self.pending = ""

    @staticmethod
    def _holdback_len(text, tag):
        max_k = min(len(text), len(tag) - 1)
        for k in range(max_k, 0, -1):
            if text.endswith(tag[:k]):
                return k
        return 0

    def feed(self, chunk):
        if not chunk:
            return [], []
        self.pending += chunk
        thoughts = []
        visible = []
        while self.pending:
            if self.inside:
                idx = self.pending.find(self._CLOSE)
                if idx != -1:
                    if idx > 0:
                        thoughts.append(self.pending[:idx])
                    self.pending = self.pending[idx + len(self._CLOSE):]
                    self.inside = False
                    continue
                hold = self._holdback_len(self.pending, self._CLOSE)
                emit = self.pending[:-hold] if hold else self.pending
                if emit:
                    thoughts.append(emit)
                self.pending = self.pending[len(emit):]
                break
            else:
                idx = self.pending.find(self._OPEN)
                if idx != -1:
                    if idx > 0:
                        visible.append(self.pending[:idx])
                    self.pending = self.pending[idx + len(self._OPEN):]
                    self.inside = True
                    continue
                hold = self._holdback_len(self.pending, self._OPEN)
                emit = self.pending[:-hold] if hold else self.pending
                if emit:
                    visible.append(emit)
                self.pending = self.pending[len(emit):]
                break
        return thoughts, visible

    def flush(self):
        thoughts, visible = [], []
        if self.pending:
            if self.inside:
                thoughts.append(self.pending)
            else:
                visible.append(self.pending)
            self.pending = ""
        return thoughts, visible


class OpenAILocalChoices(ModelChoices):
    """Native instant model + Off/Low/Medium/High effort catalog without restart."""

    def __init__(self, models, *, default_effort="Medium", complete=True):
        super().__init__([])
        self.unsupported = False
        self.rows = []
        self.supported_efforts = {}
        self.complete = bool(complete)
        if default_effort not in EFFORTS:
            default_effort = "Medium"
        self.default_effort = default_effort
        for entry in models or ():
            if isinstance(entry, str):
                mid, label, desc = entry.strip(), entry.strip(), None
            elif isinstance(entry, dict):
                raw_id = entry.get("id")
                mid = raw_id.strip() if isinstance(raw_id, str) else ""
                raw_label = entry.get("label")
                label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else mid
                desc = entry.get("description") if isinstance(entry.get("description"), str) else None
            else:
                continue
            if not mid or mid in self.variants:
                continue
            row = {
                "id": mid,
                "label": label,
                "description": desc,
                "efforts": list(EFFORTS),
                "default_effort": default_effort,
            }
            clean = model_adapter.clean_catalog({"hot_switch": True, "models": [row], "source": "openai_local"})
            if not clean or not clean["models"]:
                continue
            self.rows.extend(clean["models"])
            self.supported_efforts[mid] = list(EFFORTS)
            self.variants[mid] = {}
            for effort in EFFORTS:
                target = self.key(mid, effort)
                self.by_raw[target] = (mid, effort)
                self.variants[mid][effort] = target
            bare = self.key(mid, None)
            self.variants[mid].setdefault(None, bare)
            self.by_raw.setdefault(bare, (mid, None))
        if not self.rows:
            self.complete = False

    @staticmethod
    def key(model, effort):
        return json.dumps([model, effort], separators=(",", ":")) if model else None

    def selection(self, raw, config_options=None):
        if isinstance(raw, str) and raw in self.by_raw:
            return self.by_raw[raw]
        if isinstance(raw, str) and raw.startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list) and len(parsed) == 2:
                    m, e = parsed
                    if isinstance(m, str) and (e is None or isinstance(e, str)):
                        return m, e
            except ValueError:
                pass
        return (raw, None) if isinstance(raw, str) and raw else (None, None)

    def resolve(self, model, effort, current):
        old_model, old_effort = self.selection(current)
        model = model or old_model
        variants = self.variants.get(model, {})
        if not variants:
            return None
        if effort is None:
            if old_effort in variants and old_effort is not None:
                effort = old_effort
            elif self.default_effort in variants:
                effort = self.default_effort
            else:
                effort = EFFORTS[0]
        return variants.get(effort)

    def resolve_steps(self, model, effort, current, config_options=None):
        target = self.resolve(model, effort, current)
        return (target, [], self.selection(target)) if target is not None else None

    def catalog(self, current, config_options=None):
        return self.rows

    def confirms_absence(self, catalog, config_options, model, effort):
        return self.complete


class OpenAILocalConnection:
    """Active HTTP loopback connection handle tracking cancellation and server capabilities."""

    def __init__(self, loop):
        self.closed = False
        self.disconnected = loop.create_future()
        self._lock = threading.Lock()
        self._active_http = None
        self._active_terminator = None
        self.supports_stream_options = True
        self.supports_chat_template_kwargs = True
        self.supports_reasoning_effort = True
        self.supports_reasoning_budget = True

    def set_active_http(self, http_conn):
        with self._lock:
            self._active_http = http_conn

    def set_active_terminator(self, fn):
        with self._lock:
            self._active_terminator = fn

    def abort_active(self):
        with self._lock:
            http_conn = self._active_http
            term = self._active_terminator
        if term is not None:
            try:
                term()
            except Exception:
                pass
        if http_conn is not None:
            sock = getattr(http_conn, "_raw_sock", None) or getattr(http_conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
            try:
                http_conn.close()
            except OSError:
                pass

    async def close(self):
        if self.closed:
            return
        self.closed = True
        self.abort_active()
        if not self.disconnected.done():
            self.disconnected.set_result(True)


def _is_context_full_error(status, body):
    if status not in (400, 413, 422):
        return False
    low = (body or "").lower()
    return any(needle in low for needle in CONTEXT_FULL_NEEDLES)


def _error_kind_for_http(status, body=""):
    if _is_context_full_error(status, body):
        return "context_full"
    if detect_provider_error_verification(body) is not None:
        return VERIFICATION_ERROR_KIND
    if status in (401, 403):
        return "auth_required"
    if status == 429:
        return "quota"
    if status == 0 or status >= 500:
        return "upstream"
    return "model_error"


def _prune_tool_output(text):
    if not isinstance(text, str):
        return text
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= COMPACT_TOOL_STUB_LIMIT:
        return text
    head_len = 1536
    tail_len = 1536
    head = raw[:head_len]
    while head and (head[-1] & 0xC0) == 0x80:
        head = head[:-1]
    tail = raw[-tail_len:]
    while tail and (tail[0] & 0xC0) == 0x80:
        tail = tail[1:]
    omitted = len(raw) - len(head) - len(tail)
    return (
        head.decode("utf-8", errors="replace")
        + f"\n... [compacted tool output: {omitted} bytes omitted] ...\n"
        + tail.decode("utf-8", errors="replace")
    )


def _group_turns(messages):
    """Group conversation messages into complete turn units preserving tool_calls/tool pairing."""
    groups = []
    cur = []
    for msg in messages:
        if msg.get("role") == "user" and cur:
            groups.append(cur)
            cur = [msg]
        else:
            cur.append(msg)
    if cur:
        groups.append(cur)
    return groups


def _estimate_tokens(messages, extra_chars=0):
    total_chars = extra_chars
    for m in messages:
        try:
            total_chars += len(json.dumps(m, ensure_ascii=False))
        except (TypeError, ValueError):
            total_chars += len(str(m))
    return max(0, (total_chars + 3) // 4)


def _valid_history_messages(messages):
    if not isinstance(messages, list):
        return False
    pending_tool_ids = []
    for m in messages:
        if not isinstance(m, dict):
            return False
        role = m.get("role")
        if role not in ("user", "assistant", "tool"):
            return False
        if pending_tool_ids:
            if role != "tool":
                return False
            tid = m.get("tool_call_id")
            if not isinstance(tid, str) or tid not in pending_tool_ids:
                return False
            pending_tool_ids.remove(tid)
            continue
        if role == "tool":
            return False
        if role == "assistant" and m.get("tool_calls") is not None:
            tcs = m.get("tool_calls")
            if not isinstance(tcs, list):
                return False
            for tc in tcs:
                if not isinstance(tc, dict) or not isinstance(tc.get("id"), str) or not tc["id"]:
                    return False
                fn = tc.get("function")
                if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"]:
                    return False
                pending_tool_ids.append(tc["id"])
    return len(pending_tool_ids) == 0


def _format_transcript_for_summary(prefix_messages):
    lines = []
    for m in prefix_messages:
        role = m.get("role", "unknown").upper()
        content = m.get("content") or ""
        if m.get("tool_calls"):
            calls = ", ".join(tc.get("function", {}).get("name", "?") for tc in m["tool_calls"])
            lines.append(f"{role} [called: {calls}]: {content}")
        elif role == "TOOL":
            lines.append(f"TOOL ({m.get('tool_call_id', '?')}): {_prune_tool_output(str(content))}")
        else:
            lines.append(f"{role}: {content}")
    return "\n".join(lines)


class OpenAILocalSession:
    """Native local OpenAI-compatible (/v1/chat/completions) session adapter."""

    runtime = PROTOCOL
    native_choices = True
    native_quota = False
    STALL_SECONDS = 600

    def __init__(
        self,
        workspace,
        on_event,
        *,
        policy="read_only",
        prepare_prompt=None,
        hide_tag=None,
        env=None,
        show_program_names=DEFAULT_SHOW_PROGRAM_NAMES,
        work_steps=None,
        base_url=None,
        model=None,
        api_key_env=None,
        default_effort="Medium",
        thinking_mode="auto",
        thinking_budgets=None,
        max_tokens=4096,
        temperature=None,
        request_timeout_seconds=300,
        max_tool_steps=32,
        context_tokens=None,
        shell_tool=True,
        command_timeout_seconds=60,
        history_path=None,
        protected_dirs=(),
        attachments_dir=None,
    ):
        self.workspace = Path(workspace).resolve()
        self.on_event = on_event
        self.policy = policy
        self.prepare_prompt = prepare_prompt
        self.hide_tag = hide_tag
        self.env = env
        self.show_program_names = show_program_names
        self.work_steps = work_steps

        self.base_url = local_pool.check_loopback_url(base_url) if base_url else None
        self.configured_model = model.strip() if isinstance(model, str) and model.strip() else None
        self.api_key_env = api_key_env.strip() if isinstance(api_key_env, str) and api_key_env.strip() else None
        self.default_effort = default_effort if default_effort in EFFORTS else "Medium"
        self.thinking_mode = thinking_mode if thinking_mode in THINKING_MODES else "auto"
        self.thinking_budgets = dict(thinking_budgets) if isinstance(thinking_budgets, dict) else None
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature) if temperature is not None else None
        self.request_timeout_seconds = int(request_timeout_seconds)
        self.max_tool_steps = int(max_tool_steps)
        self.configured_context_tokens = int(context_tokens) if context_tokens is not None else None
        self.shell_tool = bool(shell_tool)
        self.command_timeout_seconds = max(5, min(600, int(command_timeout_seconds)))
        self.history_path = Path(history_path) if history_path is not None else None
        self.explicit_protected_dirs = tuple(protected_dirs) if protected_dirs else None
        self.attachments_dir = Path(attachments_dir) if attachments_dir is not None else None

        self.connection = None
        self.session_id = None
        self.version = "openai-local-1"
        self.protocol = PROTOCOL
        self._is_llama_cpp = False
        self.probe_observer = None
        self.incompatible = None
        self.enforces_read_permission = True
        self.guest_turn = False
        self.guest_guard = None
        self.models = {}
        self.config_options = []
        self.choices = OpenAILocalChoices([], default_effort=self.default_effort, complete=False)
        self.compact_advertised = True
        self.discovery_pending = False
        self.resume_cleared = False
        self.model = self.configured_model
        self.effort = self.default_effort
        self.n_ctx = self.configured_context_tokens or DEFAULT_CONTEXT_TOKENS
        self.last_update = 0.0
        self.tools = ActiveTools()
        self.operation = None
        self.context_pct = None

        self._stop_event = threading.Event()
        self._thought = ThoughtHeadline()
        self._summary = None
        self._messages = []
        self._last_usage = None
        self._cumulative_usage = {"prompt_tokens": 0, "completion_tokens": 0, "requests": 0}
        self._final_chunks = []
        self._tool_kinds = {}

    def _protected_dirs(self):
        if self.explicit_protected_dirs is not None:
            return self.explicit_protected_dirs
        session_dir = self.history_path.parent if self.history_path is not None else None
        return local_tools.default_protected_dirs(self.workspace, session_dir=session_dir)

    def _endpoints(self):
        if not self.base_url:
            raise ValueError("openai_local requires base_url")
        parsed = urlparse(self.base_url)
        root_url = local_pool._root_probe_url(self.base_url)
        base_path = parsed.path.rstrip("/")
        models_path = "/models" if base_path.endswith("/v1") else "/v1/models"
        chat_path = "/chat/completions" if base_path.endswith("/v1") else "/v1/chat/completions"
        return root_url, self.base_url, models_path, chat_path

    def _resolved_api_key(self):
        if not self.api_key_env:
            return None
        source = self.env if isinstance(self.env, dict) else os.environ
        val = source.get(self.api_key_env)
        if isinstance(val, str) and val.strip():
            return val.strip()
        return None

    def _auth_headers(self):
        key = self._resolved_api_key()
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _http_get_json_sync(self, base_url, path, *, timeout=5.0):
        parsed = urlparse(base_url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        base_path = parsed.path.rstrip("/")
        full_path = path if (base_path and path.startswith(base_path + "/")) else (base_path + path)
        if not full_path.startswith("/"):
            full_path = "/" + full_path
        conn_cls = HTTPSConnection if parsed.scheme == "https" else HTTPConnection
        conn = conn_cls(host, port, timeout=timeout)
        headers = {"Accept": "application/json", "User-Agent": "lyra-legatus", **self._auth_headers()}
        try:
            conn.request("GET", full_path, headers=headers)
            resp = conn.getresponse()
            body = resp.read(MAX_SSE_FRAME_BYTES + 1)
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            if len(body) > MAX_SSE_FRAME_BYTES:
                return None, resp_headers, resp.status
            if resp.status != 200:
                return None, resp_headers, resp.status
            return json.loads(body.decode("utf-8")), resp_headers, resp.status
        except (HTTPException, OSError, ValueError, UnicodeDecodeError):
            return None, {}, 0
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _discover_sync(self):
        root_url, base_url, models_path, _ = self._endpoints()
        props, _, props_status = self._http_get_json_sync(root_url, "/props", timeout=min(10.0, float(self.request_timeout_seconds)))
        reachable = False
        sleeping = False
        is_llama_cpp = False
        probed_ctx = None
        engine_version = None
        model_ids = []

        if isinstance(props, dict) and props_status == 200:
            reachable = True
            is_llama_cpp = True
            sleeping = props.get("is_sleeping") is True
            dgs = props.get("default_generation_settings")
            ctx = (dgs.get("n_ctx") if isinstance(dgs, dict) else None) or props.get("n_ctx")
            if type(ctx) is int and ctx > 0:
                probed_ctx = ctx
            build_info = props.get("build_info")
            if isinstance(build_info, str):
                bm = local_pool.BUILD_NUM_RE.search(build_info)
                engine_version = f"llama.cpp b{bm.group(1)}" if bm else "llama.cpp"
            else:
                engine_version = "llama.cpp"
            for key in ("model_alias", "model"):
                val = props.get(key)
                if isinstance(val, str) and val.strip() and len(val.strip()) <= 128 and val.strip().isprintable():
                    model_ids.append(val.strip())
                    break
            if not model_ids and props.get("model_path"):
                leaf, _ = local_pool._leaf_model_name(props.get("model_path"))
                if leaf:
                    model_ids.append(leaf)

        models_status = 0
        if not sleeping:
            models_doc, m_headers, models_status = self._http_get_json_sync(
                base_url, models_path, timeout=min(10.0, float(self.request_timeout_seconds))
            )
            if isinstance(models_doc, dict) and models_status == 200:
                reachable = True
                items = models_doc.get("data")
                discovered_items = items if isinstance(items, list) else []
                first_ctx = None
                configured_ctx = None
                for entry in discovered_items:
                    if not isinstance(entry, dict):
                        continue
                    mid = entry.get("id")
                    if isinstance(mid, str) and mid.strip() and len(mid.strip()) <= 128 and mid.strip().isprintable():
                        clean_id = mid.strip()
                        if clean_id not in model_ids:
                            model_ids.append(clean_id)
                        for ck in ("max_model_len", "context_length", "n_ctx"):
                            cv = entry.get(ck)
                            if type(cv) is int and cv > 0:
                                if first_ctx is None:
                                    first_ctx = cv
                                if self.configured_model and clean_id == self.configured_model:
                                    configured_ctx = cv
                                break
                    if engine_version is None:
                        owned = str(entry.get("owned_by") or "").strip().lower()
                        if owned == "vllm":
                            engine_version = "vLLM"
                        elif owned == "sglang":
                            engine_version = "SGLang"
                        elif owned in ("llamacpp", "llama.cpp"):
                            engine_version = "llama.cpp"
                            is_llama_cpp = True
                if probed_ctx is None:
                    probed_ctx = configured_ctx if configured_ctx is not None else first_ctx
                if engine_version is None:
                    srv = str(m_headers.get("server") or "").lower()
                    if "llama" in srv:
                        engine_version = "llama.cpp"
                        is_llama_cpp = True
                    elif "vllm" in srv or "uvicorn" in srv:
                        engine_version = "vLLM"

        if not reachable:
            if props_status in (401, 403) or models_status in (401, 403):
                raise TransportError("auth_required")
            raise TransportError("upstream")

        return {
            "sleeping": sleeping,
            "is_llama_cpp": is_llama_cpp,
            "n_ctx": probed_ctx,
            "version": engine_version or "openai-local-1",
            "model_ids": model_ids,
        }

    def schedule_discovery(self, *, requested=True):
        return None

    async def discover_models(self):
        if self.connection is None or self.connection.closed:
            return None
        info = await asyncio.to_thread(self._discover_sync)
        self._apply_discovery(info, initial=False)
        return self.models

    def _apply_discovery(self, info, *, initial=False):
        self._is_llama_cpp = bool(info.get("is_llama_cpp"))
        n_ctx = info.get("n_ctx")
        if type(n_ctx) is int and n_ctx > 0:
            self.n_ctx = n_ctx
        elif self.configured_context_tokens is not None:
            self.n_ctx = self.configured_context_tokens
        else:
            self.n_ctx = DEFAULT_CONTEXT_TOKENS
        self.version = info.get("version") or "openai-local-1"
        raw_ids = list(info.get("model_ids") or [])
        ordered = []
        if self.configured_model:
            ordered.append(self.configured_model)
        for mid in raw_ids:
            if mid not in ordered:
                ordered.append(mid)
        if not ordered:
            ordered = ["local-model"]
        complete = not info.get("sleeping") or bool(raw_ids or self.configured_model)
        self.choices = OpenAILocalChoices(ordered, default_effort=self.default_effort, complete=complete)
        if initial or self.model is None or self.model not in self.choices.variants:
            self.model = self.choices.rows[0]["id"] if self.choices.rows else ordered[0]
        if initial or self.effort not in self.choices.variants.get(self.model, {}):
            self.effort = self.default_effort
        self.models = {
            "currentModelId": self.choices.key(self.model, self.effort),
            "availableModels": [{"modelId": r["id"]} for r in self.choices.rows],
        }

    def _load_history(self, resume_id):
        self._summary = None
        self._messages = []
        self._last_usage = None
        self._cumulative_usage = {"prompt_tokens": 0, "completion_tokens": 0, "requests": 0}
        self.resume_cleared = False
        resumed = False

        if isinstance(resume_id, str) and resume_id and self.history_path is not None and self.history_path.exists():
            try:
                data = store.read_json(self.history_path)
                if (
                    isinstance(data, dict)
                    and data.get("version") == 1
                    and data.get("session_id") == resume_id
                    and (data.get("summary") is None or isinstance(data.get("summary"), str))
                    and _valid_history_messages(data.get("messages"))
                ):
                    self.session_id = resume_id
                    self._summary = data.get("summary")
                    self._messages = list(data["messages"])
                    if isinstance(data.get("last_usage"), dict):
                        self._last_usage = dict(data["last_usage"])
                    if isinstance(data.get("cumulative_usage"), dict):
                        self._cumulative_usage = {
                            "prompt_tokens": int(data["cumulative_usage"].get("prompt_tokens", 0) or 0),
                            "completion_tokens": int(data["cumulative_usage"].get("completion_tokens", 0) or 0),
                            "requests": int(data["cumulative_usage"].get("requests", 0) or 0),
                        }
                    resumed = True
                    return resumed, resume_id
            except (OSError, ValueError, TypeError, RecursionError):
                pass
            self.resume_cleared = True
        elif isinstance(resume_id, str) and resume_id:
            self.resume_cleared = True

        self.session_id = uuid.uuid4().hex
        return False, None

    def _save_history_sync(self):
        if self.history_path is None:
            return
        doc = {
            "version": 1,
            "session_id": self.session_id,
            "summary": self._summary,
            "messages": self._messages,
            "last_usage": self._last_usage,
            "cumulative_usage": self._cumulative_usage,
        }
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        store.atomic_write_bytes(self.history_path, raw, private_acl=True)

    async def open(self, argv, *, log_path, profile_dir=None, profile_arg=None, resume_id=None):
        if self.connection is not None:
            raise RuntimeError("provider already open")
        self.incompatible = None
        self.enforces_read_permission = True
        self._stop_event.clear()
        self.context_pct = None
        info = await asyncio.to_thread(self._discover_sync)
        self._apply_discovery(info, initial=True)
        resumed, resumed_from = await asyncio.to_thread(self._load_history, resume_id)
        if resumed and self._last_usage and type(self._last_usage.get("used")) is int:
            self.last_update = time.monotonic()
            self.context_pct = calibrated_context_pct(self._last_usage["used"], self.n_ctx)
        self.connection = OpenAILocalConnection(asyncio.get_running_loop())
        self.on_event({
            "kind": "session.opened",
            "resumed": resumed,
            **({"resumed_from": resumed_from} if resumed and resumed_from else {}),
        })
        return self.session_id

    async def set_model(self, target):
        if self.operation or target not in self.choices.by_raw:
            raise TransportError("unsupported")
        if self.connection is None or self.connection.closed:
            raise TransportError("agent_exited")
        new_model, new_effort = self.choices.by_raw[target]
        self.model = new_model
        self.effort = new_effort or self.default_effort
        self.models["currentModelId"] = self.choices.key(self.model, self.effort)

    def _emit_normalized(self, update):
        steps = self.work_steps() if self.work_steps else None
        for event in normalize(
            update,
            self.workspace,
            hide_tag=self.hide_tag,
            thought=self._thought,
            show_program_names=self.show_program_names,
            steps=steps,
        ):
            self.tools.on_event(event)
            self.on_event(event)

    def _emit_thought(self, text):
        if not text:
            return
        self._emit_normalized({
            "sessionUpdate": "agent_thought_chunk",
            "content": {"type": "text", "text": text},
        })

    def _emit_visible_delta(self, text):
        if not text:
            return
        self._final_chunks.append(text)
        self.on_event({"kind": "message.delta", "text": text})

    def _build_thinking_fields(self, eff, conn):
        mode = self.thinking_mode
        extra = {}
        if mode == "none":
            return extra
        use_qwen = False
        use_effort = False
        if mode == "qwen_chat_template":
            use_qwen = True
        elif mode == "reasoning_effort":
            use_effort = True
        elif mode == "both":
            use_qwen = True
            use_effort = True
        elif mode == "auto":
            if self._is_llama_cpp:
                if eff == "Off":
                    if conn.supports_chat_template_kwargs:
                        use_qwen = True
                    else:
                        use_effort = True
                else:
                    use_qwen = True
                    use_effort = True
            else:
                use_effort = True

        if use_qwen and conn.supports_chat_template_kwargs:
            extra["chat_template_kwargs"] = {"enable_thinking": eff != "Off"}
        if use_effort and conn.supports_reasoning_effort:
            extra["reasoning_effort"] = "none" if eff == "Off" else eff.lower()
        if (
            conn.supports_reasoning_budget
            and self.thinking_budgets
            and eff in self.thinking_budgets
        ):
            extra["reasoning_budget"] = self.thinking_budgets[eff]
        return extra

    def _build_payload(self, api_messages, *, tools=None, tool_choice=None, effort=None, max_tokens=None, conn=None):
        eff = effort if effort is not None else self.effort
        est_prompt = _estimate_tokens(api_messages)
        budget = max_tokens if max_tokens is not None else self.max_tokens
        remaining = self.n_ctx - est_prompt
        clamped_max = min(budget, remaining) if remaining >= 64 else min(budget, max(1, remaining))
        payload = {
            "model": self.model,
            "messages": api_messages,
            "stream": True,
            "max_tokens": clamped_max,
        }
        if conn is not None and conn.supports_stream_options:
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = tools
        if tool_choice is not None and (tools or self.guest_guard):
            payload["tool_choice"] = tool_choice
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if conn is not None:
            payload.update(self._build_thinking_fields(eff, conn))
        return payload

    def _stream_completion_sync(self, api_messages, *, tools=None, tool_choice=None, effort=None, max_tokens=None,
                                emit_events=True, conn=None):
        _, base_url, _, chat_path = self._endpoints()
        parsed = urlparse(base_url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        full_path = parsed.path.rstrip("/") + chat_path
        if not full_path.startswith("/"):
            full_path = "/" + full_path
        conn_cls = _AbortableHTTPSConnection if parsed.scheme == "https" else _AbortableHTTPConnection

        # Bounded one-shot fallback retries if backend rejects optional request fields with HTTP 400.
        for _attempt in range(4):
            if self._stop_event.is_set() or (conn is not None and conn.closed):
                raise _CancelledError()
            payload = self._build_payload(
                api_messages,
                tools=tools,
                tool_choice=tool_choice,
                effort=effort,
                max_tokens=max_tokens,
                conn=conn,
            )
            body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream, application/json",
                "User-Agent": "lyra-legatus",
                **self._auth_headers(),
            }
            http_conn = conn_cls(
                host,
                port,
                timeout=float(self.request_timeout_seconds),
                on_connect=conn.set_active_http if conn is not None else None,
            )
            if conn is not None:
                conn.set_active_http(http_conn)
            try:
                http_conn.request("POST", full_path, body=body_bytes, headers=headers)
                resp = http_conn.getresponse()
                if self._stop_event.is_set() or (conn is not None and conn.closed):
                    raise _CancelledError()
                ctype = (resp.getheader("Content-Type") or "").lower()
                if resp.status != 200:
                    raw_err = resp.read(MAX_SSE_FRAME_BYTES)
                    err_text = raw_err.decode("utf-8", errors="replace")
                    if _is_context_full_error(resp.status, err_text):
                        raise _ContextFullError(err_text)
                    if resp.status == 400 and conn is not None and _attempt < 3:
                        low = err_text.lower()
                        retried = False
                        if "stream_options" in low and conn.supports_stream_options:
                            conn.supports_stream_options = False
                            retried = True
                        if ("chat_template_kwargs" in low or "enable_thinking" in low) and conn.supports_chat_template_kwargs:
                            conn.supports_chat_template_kwargs = False
                            retried = True
                        if "reasoning_effort" in low and conn.supports_reasoning_effort:
                            conn.supports_reasoning_effort = False
                            retried = True
                        if "reasoning_budget" in low and conn.supports_reasoning_budget:
                            conn.supports_reasoning_budget = False
                            retried = True
                        if retried:
                            continue
                    raise _HttpStatusError(resp.status, err_text)

                think_filter = _ThinkStreamFilter()
                saw_structured_reasoning = False
                visible_parts = []
                tool_slots = {}
                finish_reason = None
                usage_obj = None

                def on_thought(txt):
                    if emit_events and self._loop is not None:
                        self._loop.call_soon_threadsafe(self._emit_thought, txt)

                def on_visible(txt):
                    visible_parts.append(txt)
                    if emit_events and self._loop is not None:
                        self._loop.call_soon_threadsafe(self._emit_visible_delta, txt)

                def mark_update():
                    if self._loop is not None:
                        self._loop.call_soon_threadsafe(setattr, self, "last_update", time.monotonic())

                def accumulate_tool_calls(delta_tcs):
                    if not isinstance(delta_tcs, list):
                        return
                    for pos, entry in enumerate(delta_tcs):
                        if not isinstance(entry, dict):
                            continue
                        idx = entry.get("index")
                        if type(idx) is not int:
                            idx = pos
                        slot = tool_slots.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if isinstance(entry.get("id"), str) and entry["id"]:
                            slot["id"] = entry["id"]
                        fn = entry.get("function")
                        if isinstance(fn, dict):
                            if isinstance(fn.get("name"), str) and fn["name"]:
                                slot["name"] += fn["name"]
                            if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                                slot["arguments"] += fn["arguments"]

                def process_chunk(obj):
                    nonlocal saw_structured_reasoning, finish_reason, usage_obj
                    if self.guest_guard:
                        self.guest_guard("in", obj)
                    mark_update()
                    if isinstance(obj.get("usage"), dict):
                        usage_obj = obj["usage"]
                    choices = obj.get("choices")
                    if not isinstance(choices, list) or not choices:
                        return
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        return
                    if isinstance(choice.get("finish_reason"), str) and choice["finish_reason"]:
                        finish_reason = choice["finish_reason"]
                    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else choice.get("message")
                    if not isinstance(delta, dict):
                        return
                    r_text = delta.get("reasoning_content")
                    if not isinstance(r_text, str):
                        r_text = delta.get("reasoning")
                    if isinstance(r_text, str) and r_text:
                        saw_structured_reasoning = True
                        on_thought(r_text)
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        if saw_structured_reasoning:
                            on_visible(content)
                        else:
                            t_chunks, v_chunks = think_filter.feed(content)
                            for tc in t_chunks:
                                on_thought(tc)
                            for vc in v_chunks:
                                on_visible(vc)
                    if delta.get("tool_calls") is not None:
                        accumulate_tool_calls(delta.get("tool_calls"))

                if "text/event-stream" in ctype or "application/json" not in ctype:
                    data_lines = []
                    while True:
                        if self._stop_event.is_set() or (conn is not None and conn.closed):
                            raise _CancelledError()
                        raw_line = resp.readline(MAX_SSE_FRAME_BYTES + 1)
                        if len(raw_line) > MAX_SSE_FRAME_BYTES:
                            raise TransportError("protocol_error")
                        if not raw_line:
                            if data_lines:
                                payload_str = "\n".join(data_lines).strip()
                                data_lines.clear()
                                if payload_str and payload_str != "[DONE]":
                                    process_chunk(json.loads(payload_str))
                            break
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line == "":
                            if data_lines:
                                payload_str = "\n".join(data_lines).strip()
                                data_lines.clear()
                                if payload_str == "[DONE]":
                                    break
                                if payload_str:
                                    process_chunk(json.loads(payload_str))
                            continue
                        if line.startswith(":"):
                            continue
                        if line.startswith("data:"):
                            val = line[6:] if line.startswith("data: ") else line[5:]
                            if val.strip() == "[DONE]":
                                if data_lines:
                                    payload_str = "\n".join(data_lines).strip()
                                    data_lines.clear()
                                    if payload_str:
                                        process_chunk(json.loads(payload_str))
                                break
                            data_lines.append(val)
                        elif not data_lines and line.lstrip().startswith("{"):
                            # Tolerate non-SSE JSON body served without application/json content-type.
                            rest = resp.read(MAX_SSE_FRAME_BYTES + 1)
                            full = raw_line + rest
                            if len(full) > MAX_SSE_FRAME_BYTES:
                                raise TransportError("protocol_error")
                            process_chunk(json.loads(full.decode("utf-8")))
                            break
                else:
                    raw_body = resp.read(MAX_SSE_FRAME_BYTES + 1)
                    if len(raw_body) > MAX_SSE_FRAME_BYTES:
                        raise TransportError("protocol_error")
                    process_chunk(json.loads(raw_body.decode("utf-8")))

                if not saw_structured_reasoning:
                    t_chunks, v_chunks = think_filter.flush()
                    for tc in t_chunks:
                        on_thought(tc)
                    for vc in v_chunks:
                        on_visible(vc)

                assembled_tools = [tool_slots[idx] for idx in sorted(tool_slots)]
                return {
                    "text": "".join(visible_parts),
                    "tool_calls": assembled_tools,
                    "finish_reason": finish_reason or "stop",
                    "usage": usage_obj,
                    "est_prompt_chars": sum(len(json.dumps(m, ensure_ascii=False)) for m in api_messages),
                }
            except (_CancelledError, _ContextFullError, _HttpStatusError, TransportError):
                raise
            except (ValueError, UnicodeDecodeError) as exc:
                if self._stop_event.is_set() or (conn is not None and conn.closed):
                    raise _CancelledError() from None
                raise TransportError("protocol_error") from exc
            except (HTTPException, OSError, TimeoutError) as exc:
                if self._stop_event.is_set() or (conn is not None and conn.closed):
                    raise _CancelledError() from None
                raise TransportError("upstream") from exc
            finally:
                if conn is not None:
                    conn.set_active_http(None)
                try:
                    http_conn.close()
                except OSError:
                    pass

        raise TransportError("model_error")

    def _record_usage(self, completion):
        usage = completion.get("usage") if isinstance(completion, dict) else None
        prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
        if type(prompt_tokens) is int and prompt_tokens >= 0 and type(completion_tokens) is int and completion_tokens >= 0:
            used = prompt_tokens + completion_tokens
        elif type(total_tokens) is int and total_tokens >= 0:
            used = total_tokens
            prompt_tokens = total_tokens
            completion_tokens = 0
        else:
            comp_chars = len(completion.get("text") or "") + sum(
                len(tc.get("name") or "") + len(tc.get("arguments") or "")
                for tc in (completion.get("tool_calls") or ())
            )
            prompt_tokens = max(1, completion.get("est_prompt_chars", 0) // 4)
            completion_tokens = max(1, comp_chars // 4) if comp_chars else 0
            used = prompt_tokens + completion_tokens

        self._last_usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "used": used,
            "size": self.n_ctx,
        }
        self._cumulative_usage["prompt_tokens"] += prompt_tokens
        self._cumulative_usage["completion_tokens"] += completion_tokens
        self._cumulative_usage["requests"] += 1
        self.context_pct = calibrated_context_pct(used, self.n_ctx)
        self.on_event({"kind": "usage", "usage": {"used": used, "size": self.n_ctx}})
        return used

    def guest_session(self, workspace, guard):
        """Share transport settings and model selection only. No history store, summary or tool loop."""
        child = OpenAILocalSession(
            workspace, guard.event, policy="deny_all", base_url=self.base_url, model=self.model,
            api_key_env=self.api_key_env, env={self.api_key_env: self._resolved_api_key()} if self.api_key_env else {},
            default_effort=self.effort, thinking_mode=self.thinking_mode, thinking_budgets=self.thinking_budgets,
            max_tokens=self.max_tokens, temperature=self.temperature, request_timeout_seconds=self.request_timeout_seconds,
            context_tokens=self.n_ctx, shell_tool=False,
        )
        child.connection = OpenAILocalConnection(asyncio.get_running_loop())
        child._is_llama_cpp = self._is_llama_cpp
        child.guest_guard = guard
        return child

    async def guest_prompt(self, system, text):
        if not self.guest_guard or self.policy != "deny_all" or self.history_path or self.shell_tool:
            raise TransportError("guest_isolation")
        messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
        try:
            result = await self._call_model(messages, tools=None, tool_choice="none", emit_events=False)
        except _HttpStatusError as exc:
            vcat = detect_provider_error_verification(exc.body_text)
            if vcat is not None:
                raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat) from None
            raise
        self.guest_guard("in", result)
        self._record_usage(result)
        if result.get("finish_reason") != "stop":
            raise TransportError("guest_incomplete")
        return result["text"]

    def _api_messages(self, history_msgs):
        sys_text = local_tools.SYSTEM_PROMPT
        if self._summary:
            sys_text = sys_text + "\n\nConversation summary so far:\n" + self._summary
        return [{"role": "system", "content": sys_text}, *history_msgs]

    async def _call_model(self, api_messages, *, tools=None, tool_choice=None, effort=None, max_tokens=None, emit_events=True):
        self._loop = asyncio.get_running_loop()
        return await asyncio.to_thread(
            self._stream_completion_sync,
            api_messages,
            tools=tools,
            tool_choice=tool_choice,
            effort=effort,
            max_tokens=max_tokens,
            emit_events=emit_events,
            conn=self.connection,
        )

    async def prompt(self, text):
        if self.policy not in ("read_only", "deny_all", "workspace_write", "allow_all", "full_access"):
            raise TransportError("unknown_permission_policy")
        if self.connection is None or self.connection.closed:
            raise TransportError("agent_exited")
        if self.operation:
            raise RuntimeError("provider is busy")

        self.operation = "prompt"
        self._stop_event.clear()
        self.last_update = time.monotonic()
        self._thought = ThoughtHeadline()
        self._final_chunks = []
        self._tool_kinds = {}

        saved_messages = list(self._messages)
        saved_last_usage = dict(self._last_usage) if self._last_usage is not None else None
        saved_cumulative = dict(self._cumulative_usage)

        self.on_event({"kind": "turn.started"})

        def rollback():
            self._messages = saved_messages
            self._last_usage = saved_last_usage
            self._cumulative_usage = saved_cumulative

        try:
            prepared = self.prepare_prompt(text) if self.prepare_prompt else text
            working = [*saved_messages, {"role": "user", "content": prepared}]
            api_override_msgs = None
            tool_steps_used = 0
            text_continuations = 0
            tool_truncations = 0
            continued_text = []
            stop_reason = "end_turn"

            while True:
                if self._stop_event.is_set():
                    rollback()
                    self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
                    return {"stopReason": "cancelled"}

                tools = local_tools.static_tools(shell_tool=self.shell_tool)
                tool_choice = "none" if self.policy == "deny_all" else None
                req_msgs = self._api_messages(api_override_msgs if api_override_msgs is not None else working)
                api_override_msgs = None

                completion = await self._call_model(
                    req_msgs, tools=tools, tool_choice=tool_choice, emit_events=True
                )
                self.last_update = time.monotonic()

                if self._stop_event.is_set():
                    rollback()
                    self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
                    return {"stopReason": "cancelled"}

                last_used = self._record_usage(completion)
                chunk_text = completion["text"]
                tool_calls = completion["tool_calls"]
                finish_reason = completion["finish_reason"]

                if tool_calls:
                    # Parse all arguments first; never execute partial/truncated tool calls.
                    parsed_calls = []
                    bad_json = finish_reason == "length"
                    if not bad_json:
                        for pos, tc in enumerate(tool_calls):
                            cid = tc.get("id") or f"call_{tool_steps_used + 1}_{pos}"
                            fname = tc.get("name") or ""
                            raw_args = tc.get("arguments") or "{}"
                            try:
                                parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                                if not isinstance(parsed_args, dict):
                                    bad_json = True
                                    break
                            except ValueError:
                                bad_json = True
                                break
                            parsed_calls.append((cid, fname, parsed_args, raw_args))

                    if bad_json:
                        tool_truncations += 1
                        if tool_truncations <= MAX_TOOL_TRUNCATIONS:
                            base_msgs = working
                            api_override_msgs = [
                                *base_msgs,
                                {"role": "assistant", "content": chunk_text or "(truncated tool call discarded)"},
                                {
                                    "role": "user",
                                    "content": (
                                        "Your previous tool call was truncated or had invalid JSON arguments "
                                        "and was NOT executed. Emit the tool call again with valid, smaller JSON "
                                        "arguments (for example, use edit_file instead of a large write_file)."
                                    ),
                                },
                            ]
                            continue
                        if chunk_text:
                            working.append({"role": "assistant", "content": chunk_text})
                        else:
                            working.append({"role": "assistant", "content": "Stopped: tool call arguments were truncated."})
                        stop_reason = "max_tokens"
                        break

                    if tool_steps_used >= self.max_tool_steps:
                        working.append({"role": "assistant", "content": chunk_text or "Stopped: reached maximum tool steps."})
                        stop_reason = "max_turn_requests"
                        break

                    protected_dirs = self._protected_dirs()
                    # Authorize every tool call in the batch BEFORE mutating history or executing any tool.
                    auth_decisions = []
                    denied_entry = None
                    for cid, fname, parsed_args, raw_args in parsed_calls:
                        granted, policy_kind, descriptor, denial_msg = local_tools.authorize_tool_call(
                            fname,
                            parsed_args,
                            policy=self.policy,
                            workspace=self.workspace,
                            protected_dirs=protected_dirs,
                            attachments_dir=self.attachments_dir,
                            shell_tool=self.shell_tool,
                            guest_turn=self.guest_turn,
                        )
                        decision = (cid, fname, parsed_args, raw_args, granted, policy_kind, descriptor, denial_msg)
                        auth_decisions.append(decision)
                        if not granted:
                            denied_entry = decision
                            break

                    if denied_entry is not None:
                        cid, fname, parsed_args, raw_args, _, policy_kind, descriptor, _ = denied_entry
                        self._emit_normalized({"sessionUpdate": "tool_call", "toolCallId": cid, **descriptor})
                        event_tool = descriptor.get("kind") or "other"
                        self._tool_kinds[cid] = event_tool
                        self.on_event({
                            "kind": "approval.decided",
                            "id": cid,
                            "tool": policy_kind,
                            "denied": True,
                            "policy": self.policy,
                        })
                        self._emit_normalized({
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": cid,
                            "kind": event_tool,
                            "status": "failed",
                        })
                        rollback()
                        self.on_event({
                            "kind": "turn.finished",
                            "stop_reason": "refusal",
                            "cancel_reason": None,
                        })
                        return {"stopReason": "refusal"}

                    tool_steps_used += 1
                    assistant_tool_calls = [
                        {
                            "id": cid,
                            "type": "function",
                            "function": {"name": fname, "arguments": raw_args},
                        }
                        for cid, fname, _, raw_args in parsed_calls
                    ]
                    assistant_msg = {
                        "role": "assistant",
                        "content": chunk_text or None,
                        "tool_calls": assistant_tool_calls,
                    }
                    working.append(assistant_msg)

                    tool_results = []
                    for cid, fname, parsed_args, _, granted, policy_kind, descriptor, _ in auth_decisions:
                        if fname == "run_command" and not self.guest_turn:
                            descriptor["progressIntent"] = parsed_args.get("description")
                        self._emit_normalized({"sessionUpdate": "tool_call", "toolCallId": cid, **descriptor})
                        event_tool = descriptor.get("kind") or "other"
                        self._tool_kinds[cid] = event_tool
                        self.on_event({
                            "kind": "approval.decided",
                            "id": cid,
                            "tool": policy_kind,
                            "denied": False,
                            "policy": self.policy,
                        })

                        def reg_term(fn):
                            if self.connection is not None:
                                self.connection.set_active_terminator(fn)

                        ok, out_text = await asyncio.to_thread(
                            local_tools.execute_tool,
                            fname,
                            parsed_args,
                            policy=self.policy,
                            workspace=self.workspace,
                            protected_dirs=protected_dirs,
                            attachments_dir=self.attachments_dir,
                            shell_tool=self.shell_tool,
                            guest_turn=self.guest_turn,
                            env=self.env,
                            api_key_env=self.api_key_env,
                            command_timeout_seconds=self.command_timeout_seconds,
                            cancel_event=self._stop_event,
                            register_terminator=reg_term,
                        )
                        self.last_update = time.monotonic()
                        if self._stop_event.is_set():
                            rollback()
                            self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
                            return {"stopReason": "cancelled"}
                        self._emit_normalized({
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": cid,
                            "kind": event_tool,
                            "status": "completed" if ok else "failed",
                        })
                        tool_results.append({"role": "tool", "tool_call_id": cid, "content": out_text})

                    working.extend(tool_results)
                    continued_text = []
                    continue

                if finish_reason == "length":
                    continued_text.append(chunk_text)
                    combined = "".join(continued_text)
                    remaining = self.n_ctx - last_used
                    if remaining >= 1024 and text_continuations < MAX_CONTINUATIONS and combined:
                        text_continuations += 1
                        api_override_msgs = [
                            *working,
                            {"role": "assistant", "content": combined},
                            {"role": "user", "content": "Continue exactly where you stopped without repeating prior text."},
                        ]
                        continue
                    working.append({"role": "assistant", "content": combined})
                    stop_reason = "max_tokens"
                    break

                if continued_text:
                    continued_text.append(chunk_text)
                    working.append({"role": "assistant", "content": "".join(continued_text)})
                else:
                    working.append({"role": "assistant", "content": chunk_text})
                stop_reason = "end_turn"
                break

            self._messages = working
            await asyncio.to_thread(self._save_history_sync)

            if self._final_chunks:
                self.on_event({"kind": "message.final", "text": "".join(self._final_chunks)})
            else:
                self.on_event({"kind": "message.final", "text": "", "independent_final": True})
            self.on_event({
                "kind": "turn.finished",
                "stop_reason": stop_reason,
                "cancel_reason": None,
            })
            return {"stopReason": stop_reason}
        except _CancelledError:
            rollback()
            self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
            return {"stopReason": "cancelled"}
        except _ContextFullError:
            rollback()
            self.context_pct = 100
            self.on_event({"kind": "usage", "usage": {"used": self.n_ctx, "size": self.n_ctx}})
            self.on_event({"kind": "error", "error_kind": "context_full"})
            return {"stopReason": "failed"}
        except _HttpStatusError as exc:
            rollback()
            ekind = _error_kind_for_http(exc.status, exc.body_text)
            ev = {"kind": "error", "error_kind": ekind}
            if ekind == VERIFICATION_ERROR_KIND:
                ev["verification_category"] = detect_provider_error_verification(exc.body_text) or "account_verification"
                ev["verification_source"] = "provider_error"
            self.on_event(ev)
            return {"stopReason": "failed"}
        except TransportError as exc:
            rollback()
            self.on_event({"kind": "error", "error_kind": getattr(exc, "kind", "model_error")})
            await self.close()
            raise
        except asyncio.CancelledError:
            rollback()
            if self.connection is not None:
                self.connection.abort_active()
            raise
        finally:
            self.operation = None
            self.tools.clear()

    async def cancel(self):
        if self.operation != "prompt":
            return
        self._stop_event.set()
        if self.connection is not None:
            self.connection.abort_active()

    async def compact(self, timeout):
        if self.connection is None or self.connection.closed:
            raise TransportError("agent_exited")
        if self.operation:
            raise RuntimeError("provider is busy")

        self.operation = "compact"
        self.last_update = time.monotonic()
        self._stop_event.clear()
        try:
            groups = _group_turns(self._messages)
            if not groups:
                return
            tail_budget = max(256, self.n_ctx // 4)
            tail_groups = []
            tail_tokens = 0

            # Keep latest <= 2 complete user-assistant turns bounded by <= 25% of n_ctx;
            # when >= 2 turns exist, ensure at least the oldest turns move into prefix.
            max_tail = 1 if len(groups) == 2 else 2
            for grp in reversed(groups):
                if len(groups) >= 2 and len(tail_groups) >= max_tail:
                    break
                pruned_grp = [
                    {**m, "content": _prune_tool_output(m.get("content"))}
                    if m.get("role") == "tool" else dict(m)
                    for m in grp
                ]
                grp_tokens = _estimate_tokens(pruned_grp)
                if tail_tokens + grp_tokens <= tail_budget:
                    tail_groups.append(pruned_grp)
                    tail_tokens += grp_tokens
                else:
                    break
            tail_groups.reverse()
            keep_count = len(tail_groups)
            prefix_groups = groups[:len(groups) - keep_count]
            prefix_msgs = [m for grp in prefix_groups for m in grp]
            tail_msgs = [m for grp in tail_groups for m in grp]

            new_summary = self._summary
            if prefix_msgs:
                transcript = _format_transcript_for_summary(prefix_msgs)
                parts = []
                if self._summary:
                    parts.append("Previous summary:\n" + self._summary)
                parts.append("Older conversation turns to compact:\n" + transcript)
                comp_msgs = [
                    {
                        "role": "system",
                        "content": (
                            "Summarize the earlier conversation accurately into concise factual notes. "
                            "Preserve user requirements, architectural decisions, exact file paths, edits performed, "
                            "and unresolved errors. Omit raw tool dumps."
                        ),
                    },
                    {"role": "user", "content": "\n\n".join(parts)},
                ]
                summary_max = min(1536, max(256, self.n_ctx // 8))
                try:
                    res = await asyncio.wait_for(
                        self._call_model(comp_msgs, tools=None, effort="Off", max_tokens=summary_max, emit_events=False),
                        timeout=timeout,
                    )
                except asyncio.TimeoutError:
                    self._stop_event.set()
                    if self.connection is not None:
                        self.connection.abort_active()
                    raise
                except (_CancelledError, _ContextFullError, _HttpStatusError, TransportError, OSError) as exc:
                    raise TransportError("compact_rejected") from exc
                summary_text = (res.get("text") or "").strip()
                new_summary = summary_text or (self._summary or "Earlier turns omitted during sliding compaction.")

            self._summary = new_summary
            self._messages = tail_msgs
            summary_chars = len(new_summary or "")
            post_used = _estimate_tokens(tail_msgs, extra_chars=len(local_tools.SYSTEM_PROMPT) + summary_chars)
            self._last_usage = {
                "prompt_tokens": post_used,
                "completion_tokens": 0,
                "used": post_used,
                "size": self.n_ctx,
            }
            self.context_pct = calibrated_context_pct(post_used, self.n_ctx)
            await asyncio.to_thread(self._save_history_sync)
            self.on_event({"kind": "usage", "usage": {"used": post_used, "size": self.n_ctx}})
        finally:
            self.operation = None

    @property
    def stalled(self):
        return (self.operation is not None
                and self.tools.unexplained(time.monotonic() - self.last_update) >= self.STALL_SECONDS)

    def local_activity(self):
        if self.operation == "compact":
            return {"kind": "compacting", "summary": "Compacting context"}
        if self.operation == "prompt":
            return {"kind": "local_turn", "summary": "Running local model turn"}
        return None

    async def close(self):
        self._stop_event.set()
        conn = self.connection
        self.connection = None
        if conn is not None:
            await conn.close()
