"""Deterministic loopback fake OpenAI-compatible + llama.cpp server for Legatus tests."""
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time


class FakeOpenAILocalServer:
    """Thread-safe loopback HTTP server serving /props, /metrics, /v1/models, and /v1/chat/completions."""

    def __init__(
        self,
        *,
        props=None,
        props_status=200,
        models=None,
        metrics=None,
        required_api_key=None,
        responses=None,
    ):
        self.props = (
            {
                "default_generation_settings": {"n_ctx": 65536},
                "model_alias": "qwen4-35b-a3b",
                "build_info": "b13002-1234",
                "total_slots": 1,
                "is_sleeping": False,
            }
            if props is False
            else props
        )
        if props is None:
            self.props = {
                "default_generation_settings": {"n_ctx": 65536},
                "model_alias": "qwen4-35b-a3b",
                "build_info": "b13002-1234",
                "total_slots": 1,
                "is_sleeping": False,
            }
        self.props_status = props_status
        self.models = (
            models
            if models is not None
            else [
                {
                    "id": "qwen4-35b-a3b",
                    "object": "model",
                    "owned_by": "llamacpp",
                    "max_model_len": 65536,
                }
            ]
        )
        self.metrics = (
            metrics
            if metrics is not None
            else "# HELP llamacpp:requests_processing Active requests\nllamacpp:requests_processing 0\n"
        )
        self.required_api_key = required_api_key
        self._lock = threading.Lock()
        self._responses = deque(responses or [])
        self.handler_fn = None
        self.requests = []
        self.slots_requests = 0
        self.rejected_keys = set()
        self.wake_on_chat = False

        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _send_json(self, status, obj):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)
                self.wfile.flush()

            def _check_auth(self):
                if not outer.required_api_key:
                    return True
                expected = f"Bearer {outer.required_api_key}"
                got = self.headers.get("Authorization")
                if got != expected:
                    self._send_json(401, {"error": {"message": "Unauthorized"}})
                    return False
                return True

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with outer._lock:
                    outer.requests.append({"method": "GET", "path": path, "headers": hdrs, "body": None})
                    if path == "/slots" or path.endswith("/slots"):
                        outer.slots_requests += 1
                if path == "/props":
                    if outer.props is None or outer.props_status != 200:
                        self._send_json(outer.props_status if outer.props_status != 200 else 404, {"error": "not found"})
                        return
                    self._send_json(200, outer.props)
                    return
                if path == "/metrics":
                    raw = outer.metrics.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; version=0.0.4")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                    self.wfile.flush()
                    return
                if path in ("/v1/models", "/models"):
                    if not self._check_auth():
                        return
                    self._send_json(200, {"object": "list", "data": outer.models})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                length = int(self.headers.get("Content-Length") or 0)
                raw_body = self.rfile.read(length)
                try:
                    req_body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                except ValueError:
                    self._send_json(400, {"error": {"message": "invalid json"}})
                    return
                with outer._lock:
                    outer.requests.append({"method": "POST", "path": path, "headers": hdrs, "body": req_body})
                if path not in ("/v1/chat/completions", "/chat/completions"):
                    self._send_json(404, {"error": "not found"})
                    return
                if not self._check_auth():
                    return

                if outer.wake_on_chat and isinstance(outer.props, dict):
                    outer.props["is_sleeping"] = False

                with outer._lock:
                    rejected = [k for k in outer.rejected_keys if k in req_body]
                if rejected:
                    self._send_json(400, {"error": {"message": f"Unsupported field: {rejected[0]}"}})
                    return

                spec = None
                if outer.handler_fn is not None:
                    spec = outer.handler_fn(req_body, hdrs)
                else:
                    with outer._lock:
                        if outer._responses:
                            spec = outer._responses.popleft()
                if spec is None:
                    spec = {"content": "ok", "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}

                if callable(spec):
                    spec = spec(req_body, hdrs)

                mode = spec.get("mode", "sse")
                if mode == "error":
                    status = spec.get("status", 500)
                    err_body = spec.get("body", {"error": {"message": "error"}})
                    self._send_json(status, err_body)
                    return

                if mode == "json":
                    msg = {"role": "assistant", "content": spec.get("content", "")}
                    if spec.get("reasoning_content") is not None:
                        msg["reasoning_content"] = spec["reasoning_content"]
                    if spec.get("tool_calls") is not None:
                        msg["tool_calls"] = [
                            {
                                "id": tc.get("id", f"call_{i}"),
                                "type": "function",
                                "function": {
                                    "name": tc["name"],
                                    "arguments": tc["arguments"]
                                    if isinstance(tc.get("arguments"), str)
                                    else json.dumps(tc.get("arguments", {})),
                                },
                            }
                            for i, tc in enumerate(spec["tool_calls"])
                        ]
                    resp_obj = {
                        "id": "chatcmpl-test",
                        "object": "chat.completion",
                        "choices": [{"index": 0, "message": msg, "finish_reason": spec.get("finish_reason", "stop")}],
                    }
                    if spec.get("usage") is not None:
                        resp_obj["usage"] = spec["usage"]
                    self._send_json(200, resp_obj)
                    return

                # Streaming SSE mode.
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()

                def send_sse(obj):
                    line = ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()

                try:
                    if spec.get("hang_before_first"):
                        wait_s = float(spec["hang_before_first"])
                        end = time.monotonic() + wait_s
                        while time.monotonic() < end:
                            time.sleep(0.05)

                    if "chunks" in spec:
                        delay = float(spec.get("chunk_delay", 0.0))
                        for chunk in spec["chunks"]:
                            if delay > 0:
                                time.sleep(delay)
                            send_sse(chunk)
                    else:
                        delay = float(spec.get("chunk_delay", 0.0))
                        # 1. Reasoning chunks
                        r = spec.get("reasoning")
                        r_list = r if isinstance(r, list) else ([r] if isinstance(r, str) and r else [])
                        for rc in r_list:
                            if delay > 0:
                                time.sleep(delay)
                            send_sse({"choices": [{"index": 0, "delta": {"reasoning_content": rc}, "finish_reason": None}]})

                        # 2. Text content chunks
                        c = spec.get("content")
                        c_list = c if isinstance(c, list) else ([c] if isinstance(c, str) and c else [])
                        for cc in c_list:
                            if delay > 0:
                                time.sleep(delay)
                            send_sse({"choices": [{"index": 0, "delta": {"content": cc}, "finish_reason": None}]})

                        # 3. Tool call chunks
                        tcs = spec.get("tool_calls") or []
                        for idx, tc in enumerate(tcs):
                            cid = tc.get("id", f"call_{idx}")
                            name = tc["name"]
                            raw_args = tc["arguments"] if isinstance(tc.get("arguments"), str) else json.dumps(tc.get("arguments", {}))
                            if tc.get("chunk_args"):
                                mid = max(1, len(raw_args) // 2)
                                parts = [raw_args[:mid], raw_args[mid:]]
                                send_sse({
                                    "choices": [{
                                        "index": 0,
                                        "delta": {"tool_calls": [{"index": idx, "id": cid, "type": "function", "function": {"name": name, "arguments": parts[0]}}]},
                                        "finish_reason": None,
                                    }]
                                })
                                if delay > 0:
                                    time.sleep(delay)
                                send_sse({
                                    "choices": [{
                                        "index": 0,
                                        "delta": {"tool_calls": [{"index": idx, "function": {"arguments": parts[1]}}]},
                                        "finish_reason": None,
                                    }]
                                })
                            else:
                                if delay > 0:
                                    time.sleep(delay)
                                send_sse({
                                    "choices": [{
                                        "index": 0,
                                        "delta": {"tool_calls": [{"index": idx, "id": cid, "type": "function", "function": {"name": name, "arguments": raw_args}}]},
                                        "finish_reason": None,
                                    }]
                                })

                        if spec.get("hang_mid_stream"):
                            wait_s = float(spec["hang_mid_stream"])
                            end = time.monotonic() + wait_s
                            while time.monotonic() < end:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                                time.sleep(0.1)

                        finish = spec.get("finish_reason") or ("tool_calls" if tcs else "stop")
                        send_sse({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})

                    if spec.get("usage") is not None:
                        send_sse({"choices": [], "usage": spec["usage"]})

                    if not spec.get("omit_done"):
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def root_url(self):
        return f"http://127.0.0.1:{self.port}"

    def push(self, *specs):
        with self._lock:
            self._responses.extend(specs)

    def clear_requests(self):
        with self._lock:
            self.requests.clear()

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.stop()
