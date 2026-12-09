"""Tests for Legatus local_pool config validation, loopback probes, TTL cache, and check-in wiring."""
import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from legatuslib import config, local_pool
from legatuslib.connector import store
from legatuslib.host_metrics import HostMetricsCache
from legatuslib.pool import binding as read_binding
from legatuslib.quota import QuotaCache, Sample
from legatuslib.session import Session

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT / "server" / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "server" / "tests"))
import test_server as server_fixture  # noqa: E402


class _FakeClock:
    def __init__(self, start=100.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class _MockServer:
    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                entry = outer.routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                status, body, headers = entry if len(entry) == 3 else (entry[0], entry[1], {})
                if isinstance(body, (dict, list)):
                    raw = json.dumps(body).encode("utf-8")
                    ctype = "application/json"
                else:
                    raw = body.encode("utf-8")
                    ctype = "text/plain; charset=utf-8"
                self.send_response(status)
                self.send_header("Content-Type", headers.get("Content-Type", ctype))
                for k, v in headers.items():
                    if k.lower() != "content-type":
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"


class LocalPoolConfigTests(unittest.TestCase):
    def test_qwen_default_lyra_providers(self):
        for key in ("qwen", "qwen-code", "qwen4"):
            self.assertEqual(config.DEFAULT_LYRA_PROVIDERS[key], "qwen")

    def test_loopback_url_validation(self):
        self.assertEqual(local_pool.check_loopback_url("http://127.0.0.1:8080/"), "http://127.0.0.1:8080")
        self.assertEqual(local_pool.check_loopback_url("http://localhost:8000/v1"), "http://localhost:8000/v1")
        self.assertEqual(local_pool.check_loopback_url("http://[::1]:8080"), "http://[::1]:8080")
        for bad in (
            "http://198.51.100.5:8080",
            "https://example.com/props",
            "http://203.0.113.10/latest/meta-data",
            "ftp://127.0.0.1:8080",
            "http://user:pass@127.0.0.1:8080",
            "http://127.0.0.1:8080/?x=1",
            "",
        ):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                local_pool.check_loopback_url(bad)

    def test_validate_config_merges_provider_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            base_cfg = {
                "server": "https://lyra.example",
                "workspaces": [str(ws)],
                "providers": {
                    "qwen": {
                        "command": ["qwen-acp"],
                        "local_pool": {
                            "key": "rtx5090-qwen4",
                            "label": "Local Qwen · RTX 5090",
                            "model": "Qwen4-35B-A3B",
                            "quant": "UD-Q4_K_XL",
                            "engine": "llama.cpp b13002",
                            "probe_url": "http://127.0.0.1:8080",
                            "probe_gpu": True,
                        },
                    }
                },
                "sessions": [
                    {"handle": "qwen-a", "provider": "qwen", "workspace": str(ws),
                     "local_pool": {"decode_tps": 157.2, "prefill_tps": 3600}},
                    {"handle": "qwen-b", "provider": "qwen", "workspace": str(ws), "local_pool": None},
                ],
            }
            sessions = config.validate(base_cfg)
            lp_a = sessions["qwen-a"]["local_pool"]
            self.assertEqual(sessions["qwen-a"]["lyra_provider"], "qwen")
            self.assertEqual(lp_a["key"], "local:rtx5090-qwen4")
            self.assertEqual(lp_a["provider"], "qwen")
            self.assertEqual(lp_a["decode_tps"], 157.2)
            self.assertEqual(lp_a["prefill_tps"], 3600.0)
            self.assertIsNone(sessions["qwen-b"]["local_pool"])

    def test_validate_config_derives_stable_host_scoped_key_from_endpoint(self):
        lp1 = local_pool.validate_config({"probe_url": "http://127.0.0.1:8080/v1"}, default_provider="qwen", host="host-alpha")
        lp2 = local_pool.validate_config({"probe_url": "http://127.0.0.1:8080"}, default_provider="qwen", host="host-alpha")
        lp_other = local_pool.validate_config({"probe_url": "http://127.0.0.1:8080"}, default_provider="qwen", host="host-beta")
        self.assertTrue(lp1["key"].startswith("local:"))
        self.assertEqual(lp1["key"], lp2["key"])
        self.assertNotEqual(lp1["key"], lp_other["key"])

    def test_validate_config_rejects_unsafe_fields(self):
        for bad in (
            {"model": "/etc/passwd"},
            {"model": "C:\\models\\qwen.gguf"},
            {"label": "owner@example.com"},
            {"key": "../escape"},
            {"unknown_field": 1},
            {"probe_gpu": "yes"},
            {"ttl_seconds": 5},
            {"vram_total_gb": 0},
            {"context_tokens": True},
            {"tps_source": "guessed"},
            {},
        ):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                local_pool.validate_config(bad)

    def test_shipped_host_examples_parse_and_validate(self):
        examples_dir = REPO_ROOT / "connectors" / "legatus" / "examples"
        example_files = sorted(examples_dir.glob("*.json"))
        names = [p.name for p in example_files]
        self.assertIn("host.codex.json", names)
        self.assertIn("host.agy.json", names)
        self.assertIn("host.qwen-local.json", names)
        self.assertIn("host.acp.json", names)

        for path in example_files:
            with self.subTest(example=path.name), tempfile.TemporaryDirectory() as tmp:
                tmp_root = Path(tmp).resolve()
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.assertIsInstance(raw, dict)
                ws_root = tmp_root / "workspaces"
                ws_root.mkdir()
                doc = json.loads(json.dumps(raw))
                doc["workspaces"] = [str(ws_root)]
                for name, provider in doc["providers"].items():
                    if provider.get("profile_dir"):
                        provider["profile_dir"] = str(config.private_directory(tmp_root / name))
                for row in doc["sessions"]:
                    ws = ws_root / row["handle"]
                    ws.mkdir(exist_ok=True)
                    row["workspace"] = str(ws)

                fake_win_which = (
                    mock.patch("shutil.which", return_value=sys.executable)
                    if os.name == "nt" and any(p.get("kind") == "codex" for p in doc["providers"].values())
                    else mock.patch("os.getpid", wraps=os.getpid)
                )
                host_home = mock.patch.object(Path, "home", return_value=tmp_root)
                with fake_win_which, host_home:
                    validated = config.validate(doc)
                self.assertEqual(len(validated), len(doc["sessions"]))

                cfg_dir = config.private_directory(tmp_root / "cfg")
                cfg_file = cfg_dir / "host.json"
                store.atomic_write_bytes(
                    cfg_file, (json.dumps(doc, indent=2) + "\n").encode("utf-8"), private_acl=True
                )
                state_dir = tmp_root / "state"
                with fake_win_which, host_home, mock.patch.dict(
                    "os.environ",
                    {"LYRA_LEGATUS_CONFIG": str(cfg_file), "LYRA_LEGATUS_STATE_DIR": str(state_dir)},
                ):
                    loaded_state, loaded = config.load()
                self.assertEqual(loaded_state, state_dir)
                self.assertEqual(set(loaded), set(validated))

                if path.name == "host.codex.json":
                    sess = loaded["codex-agent"]
                    self.assertEqual(sess["server"], "http://127.0.0.1:8740")
                    self.assertEqual(sess["kind"], "codex")
                    self.assertEqual(sess["lyra_provider"], "openai")
                    if os.name != "nt":
                        self.assertEqual(sess["argv"], ["codex", "app-server"])
                    self.assertIsNone(sess.get("profile_dir"))
                    self.assertEqual(sess["permission_policy"], "full_access")
                    self.assertEqual(list(sess["full_access_senders"]), ["owner"])
                    self.assertEqual(sess["guest_policy"], "deny_all")
                elif path.name == "host.agy.json":
                    sess = loaded["agy-agent"]
                    self.assertEqual(sess["server"], "http://127.0.0.1:8740")
                    self.assertEqual(sess["kind"], "acp")
                    self.assertEqual(sess["lyra_provider"], "google")
                    self.assertEqual(sess["argv"], ["agy", "acp"])
                    self.assertEqual(sess["profile_arg"], "--gemini-dir")
                    self.assertEqual(sess["permission_policy"], "allow_all")
                    self.assertEqual(sess["guest_policy"], "deny_all")
                elif path.name == "host.qwen-local.json":
                    sess = loaded["qwen-local"]
                    self.assertEqual(sess["lyra_provider"], "qwen")
                    self.assertIsNone(sess["profile_arg"])
                    self.assertFalse(sess["account_report"])
                    self.assertEqual(sess["guest_policy"], "deny_all")
                    self.assertEqual(sess["local_pool"]["probe_url"], "http://127.0.0.1:8080")
                    self.assertTrue(sess["local_pool"]["probe_gpu"])
                    self.assertEqual(sess["local_pool"]["key"], "local:qwen4-35b-a3b")
                elif path.name == "host.acp.json":
                    sess = loaded["acp-agent"]
                    self.assertEqual(sess["server"], "http://127.0.0.1:8740")
                    self.assertEqual(sess["kind"], "acp")
                    self.assertEqual(sess["permission_policy"], "allow_all")
                    self.assertEqual(sess["guest_policy"], "deny_all")


class LocalPoolProbeTests(unittest.TestCase):
    def test_probe_stock_llama_b13002_with_v1_base_alias_quant_and_prometheus_metrics(self):
        # Stock llama.cpp b13002 /slots does NOT emit timings; throughput comes from /metrics.
        # Endpoint configured with /v1 base and model_alias lacking quant (quant only in model_path).
        metrics_body = "\n".join([
            "# HELP llamacpp:prompt_tokens_seconds Average prompt throughput in tokens/s.",
            "# TYPE llamacpp:prompt_tokens_seconds gauge",
            "llamacpp:prompt_tokens_seconds 3612.84",
            "# HELP llamacpp:predicted_tokens_seconds Average generation throughput in tokens/s.",
            "# TYPE llamacpp:predicted_tokens_seconds gauge",
            "llamacpp:predicted_tokens_seconds 157.24",
            "llamacpp:requests_processing 1",
        ])
        routes = {
            "/props": (200, {
                "model_alias": "qwen4-35b",
                "model_path": "D:\\models\\Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
                "default_generation_settings": {"n_ctx": 65536},
                "total_slots": 4,
                "build_info": "b13002-abcdef0 (HEAD)",
            }),
            "/metrics": (200, metrics_body),
            "/slots": (200, [
                {"id": 0, "is_processing": True, "n_ctx": 65536, "next_token": [{"n_decoded": 12}]},
                {"id": 1, "is_processing": False, "n_ctx": 65536},
            ]),
        }
        with _MockServer(routes) as srv:
            out = local_pool.probe_http_endpoint(srv.url + "/v1")
            seen_requests = list(srv.requests)
        self.assertEqual(seen_requests, ["/props", "/metrics"], "must use passive /metrics and never poll /slots")
        self.assertEqual(out["runtime_status"], "ready")
        self.assertEqual(out["model"], "qwen4-35b")
        self.assertEqual(out["quant"], "UD-Q4_K_XL")
        self.assertEqual(out["engine"], "llama.cpp b13002")
        self.assertEqual(out["context_tokens"], 65536)
        self.assertEqual(out["slots_total"], 4)
        self.assertEqual(out["slots_busy"], 1)
        self.assertEqual(out["decode_tps"], 157.2)
        self.assertEqual(out["prefill_tps"], 3612.8)
        self.assertNotIn("D:", json.dumps(out))

        spec = local_pool.validate_config({"probe_url": srv.url + "/v1", "probe_gpu": False}, default_provider="qwen")
        merged = local_pool.merge_telemetry(spec, out)
        self.assertEqual(merged["tps_source"], "measured")
        self.assertEqual(merged["decode_tps"], 157.2)
        self.assertEqual(merged["prefill_tps"], 3612.8)

    def test_probe_stock_llama_without_metrics_or_slots_leaves_occupancy_and_tps_unavailable(self):
        routes = {
            "/props": (200, {
                "model_path": "/srv/models/Qwen4-35B-A3B-Q4_K_M.gguf",
                "default_generation_settings": {"n_ctx": 32768},
                "total_slots": 4,
                "build_info": "b13002-0000000",
            }),
        }
        with _MockServer(routes) as srv:
            out = local_pool.probe_http_endpoint(srv.url)
        self.assertEqual(out["slots_total"], 4)
        self.assertNotIn("slots_busy", out)
        self.assertNotIn("decode_tps", out)
        self.assertNotIn("prefill_tps", out)

        spec = local_pool.validate_config({"probe_url": srv.url, "probe_gpu": False}, default_provider="qwen")
        merged = local_pool.merge_telemetry(spec, out)
        self.assertEqual(merged["tps_source"], "unavailable")
        self.assertNotIn("decode_tps", merged)
        self.assertNotIn("slots_busy", merged)
        self.assertEqual(merged["slots_total"], 4)

    def test_probe_honors_llama_is_sleeping_and_skips_slots_request(self):
        routes = {
            "/props": (200, {
                "is_sleeping": True,
                "model_alias": "qwen4-35b",
                "model_path": "D:\\models\\Qwen4-35B-A3B-UD-Q4_K_XL.gguf",
                "default_generation_settings": {"n_ctx": 65536},
                "total_slots": 4,
                "build_info": "b13002-deadbeef",
            }),
            "/slots": (200, [{"id": 0, "is_processing": False}]),
            "/metrics": (200, "llamacpp:predicted_tokens_seconds 157.2\n"),
        }
        with _MockServer(routes) as srv:
            out = local_pool.probe_http_endpoint(srv.url + "/v1")
            seen_requests = list(srv.requests)
        self.assertEqual(seen_requests, ["/props"], "sleeping llama-server must never be poked on /slots")
        self.assertEqual(out["runtime_status"], "sleeping")
        self.assertEqual(out["model"], "qwen4-35b")
        self.assertEqual(out["quant"], "UD-Q4_K_XL")
        self.assertEqual(out["slots_total"], 4)
        self.assertNotIn("slots_busy", out)
        self.assertNotIn("decode_tps", out)

    def test_awake_idle_model_reaches_sleep_deadline_without_slots_reset(self):
        # Simulate stock b13002: sleep after 300s idle; /slots resets idle timer; /props and /metrics are passive.
        clock = _FakeClock(0.0)
        sleep_idle_sec = 300.0
        state = {"last_activity": 0.0, "requests": []}

        class SleepHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                state["requests"].append((clock(), self.path))
                if self.path == "/slots":
                    state["last_activity"] = clock()
                    raw = json.dumps([{"id": 0, "is_processing": False}]).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                elif self.path == "/props":
                    sleeping = (clock() - state["last_activity"]) >= sleep_idle_sec
                    raw = json.dumps({
                        "is_sleeping": sleeping,
                        "model_alias": "qwen4-35b",
                        "model_path": "D:\\models\\Qwen4-35B-A3B-UD-Q4_K_XL.gguf",
                        "default_generation_settings": {"n_ctx": 65536},
                        "total_slots": 4,
                        "build_info": "b13002-0000000",
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                elif self.path == "/metrics":
                    raw = (
                        "llamacpp:requests_processing 0\n"
                        "llamacpp:predicted_tokens_seconds 157.2\n"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                pass

        httpd = HTTPServer(("127.0.0.1", 0), SleepHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        cache = local_pool.LocalPoolCache(
            prober=lambda u, g, i: local_pool.probe_http_endpoint(u),
            clock=clock,
        )
        spec = local_pool.validate_config({
            "provider": "qwen", "probe_url": url, "probe_gpu": False, "ttl_seconds": 60,
        }, host="host-alpha")
        try:
            statuses = []
            for minute in range(21):
                clock.t = minute * 60.0
                cache.get(spec, refresh=True)
                self.assertTrue(cache.wait(timeout=3))
                snap = cache.get(spec, refresh=False)
                statuses.append((minute * 60, snap["runtime_status"], snap.get("slots_busy"), snap.get("slots_total")))
        finally:
            cache.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)

        self.assertFalse(any(p == "/slots" for _, p in state["requests"]), "must never poll /slots")
        # Awake through t=240s with passive occupancy 0 / 4.
        for ts, st, busy, total in statuses[:5]:
            self.assertEqual(st, "ready", f"expected ready at t={ts}")
            self.assertEqual((busy, total), (0, 4))
        # Sleeps cleanly at t=300s and remains sleeping through t=1200s.
        for ts, st, busy, total in statuses[5:]:
            self.assertEqual(st, "sleeping", f"expected sleeping at t={ts}")
            self.assertIsNone(busy)
            self.assertEqual(total, 4)
        # Once sleeping (t >= 300), only /props is requested (no /metrics either).
        post_sleep_paths = [p for t, p in state["requests"] if t >= 300.0]
        self.assertTrue(post_sleep_paths)
        self.assertEqual(set(post_sleep_paths), {"/props"})

    def test_probe_openai_v1_models_fallback(self):
        routes = {
            "/v1/models": (200, {
                "data": [{"id": "Qwen/Qwen4-35B-A3B-NVFP4", "max_model_len": 131072, "owned_by": "vllm"}],
            }),
        }
        with _MockServer(routes) as srv:
            out = local_pool.probe_http_endpoint(srv.url)
        self.assertEqual(out["runtime_status"], "ready")
        self.assertEqual(out["model"], "Qwen/Qwen4-35B-A3B")
        self.assertEqual(out["quant"], "NVFP4")
        self.assertEqual(out["engine"], "vLLM")
        self.assertEqual(out["context_tokens"], 131072)

    def test_probe_nvidia_smi_parsing_and_fail_soft(self):
        fake_res = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout="NVIDIA GeForce RTX 5090, 24678, 32607\nNVIDIA RTX A6000, 1024, 49152\n",
            stderr="",
        )
        with mock.patch("legatuslib.local_pool.shutil.which", return_value="/usr/bin/nvidia-smi"), \
             mock.patch("legatuslib.local_pool.subprocess.run", return_value=fake_res):
            gpu0 = local_pool.probe_nvidia_smi(0)
            gpu1 = local_pool.probe_nvidia_smi(1)
        self.assertEqual(gpu0, {"gpu": "RTX 5090", "vram_used_gb": 24.1, "vram_total_gb": 31.8})
        self.assertEqual(gpu1, {"gpu": "RTX A6000", "vram_used_gb": 1.0, "vram_total_gb": 48.0})

        with mock.patch("legatuslib.local_pool.shutil.which", return_value=None):
            self.assertEqual(local_pool.probe_nvidia_smi(0), {})


class LocalPoolCacheTests(unittest.TestCase):
    def test_ttl_600_stays_valid_before_refresh_and_tps_ages_and_resets_on_model_swap(self):
        clock = _FakeClock(100.0)
        samples = [
            {"model": "Model-A", "gpu": "RTX 5090", "vram_used_gb": 24.1, "vram_total_gb": 31.8,
             "decode_tps": 42.0, "prefill_tps": 1200.0, "context_tokens": 65536, "runtime_status": "ready"},
            {"model": "Model-A", "gpu": "RTX 5090", "vram_used_gb": 24.2, "vram_total_gb": 31.8,
             "context_tokens": 65536, "runtime_status": "ready"},
            {"model": "Model-B", "gpu": "RTX 5090", "vram_used_gb": 18.0, "vram_total_gb": 31.8,
             "context_tokens": 32768, "runtime_status": "ready"},
        ]
        calls = []

        def prober(url, probe_gpu, gpu_index):
            calls.append(clock())
            return samples[min(len(calls) - 1, len(samples) - 1)]

        cache = local_pool.LocalPoolCache(prober=prober, clock=clock)
        spec = local_pool.validate_config({
            "provider": "qwen",
            "probe_url": "http://127.0.0.1:8080",
            "ttl_seconds": 600,
        })
        try:
            cache.get(spec, refresh=True)
            self.assertTrue(cache.wait(timeout=3))
            self.assertEqual(len(calls), 1)

            # At +450s (inside 301..599 for a 600s TTL), valid readings MUST NOT disappear!
            clock.advance(450)
            mid = cache.get(spec, refresh=True)
            self.assertEqual(len(calls), 1)
            self.assertEqual(mid["model"], "Model-A")
            self.assertEqual(mid["vram_used_gb"], 24.1)
            self.assertEqual(mid["decode_tps"], 42.0)
            self.assertEqual(mid["tps_source"], "measured")

            # At +150s more (total 600s), refresh triggers; sample 2 has same Model-A, no new metrics -> still within 600s tps_max_age.
            clock.advance(150)
            cache.get(spec, refresh=True)
            self.assertTrue(cache.wait(timeout=3))
            self.assertEqual(len(calls), 2)
            # Advance 30 minutes (1800s) and switch to Model-B without metrics: Model-A's 42 tok/s MUST NOT be reported!
            clock.advance(1800)
            cache.get(spec, refresh=True)
            self.assertTrue(cache.wait(timeout=3))
            self.assertEqual(len(calls), 3)
            after_swap = cache.get(spec, refresh=False)
            self.assertEqual(after_swap["model"], "Model-B")
            self.assertNotIn("decode_tps", after_swap)
            self.assertNotIn("prefill_tps", after_swap)
            self.assertEqual(after_swap["tps_source"], "unavailable")
        finally:
            cache.close()

    def test_expired_throughput_stripped_from_live_copy_while_hardware_stays_valid(self):
        clock = _FakeClock(0.0)
        calls = []

        def prober(url, probe_gpu, gpu_index):
            calls.append(clock())
            return {
                "model": "Model-A", "gpu": "RTX 5090", "vram_used_gb": 24.1, "vram_total_gb": 31.8,
                "decode_tps": 42.0, "prefill_tps": 1500.0, "context_tokens": 65536, "runtime_status": "ready",
            }

        cache = local_pool.LocalPoolCache(prober=prober, clock=clock)
        spec = local_pool.validate_config({
            "provider": "qwen",
            "probe_url": "http://127.0.0.1:8080",
            "ttl_seconds": 600,
        }, host="host-alpha")
        try:
            cache.get(spec, refresh=True)
            self.assertTrue(cache.wait(timeout=3))
            self.assertEqual(len(calls), 1)

            # At t=599 (within 600s TTL), throughput is still fresh and measured.
            clock.t = 599.0
            fresh = cache.get(spec, refresh=False)
            self.assertEqual(fresh["decode_tps"], 42.0)
            self.assertEqual(fresh["tps_source"], "measured")
            self.assertEqual(fresh["vram_used_gb"], 24.1)

            # At t=601 and t=1199 (past 600s tps_max_age, within 1200s hardware max_stale):
            # hardware telemetry remains valid, but expired throughput is stripped from live too.
            for ts in (601.0, 1199.0):
                clock.t = ts
                aged = cache.get(spec, refresh=False)
                self.assertEqual(aged["gpu"], "RTX 5090", f"hardware lost at t={ts}")
                self.assertEqual(aged["vram_used_gb"], 24.1, f"vram lost at t={ts}")
                self.assertNotIn("decode_tps", aged, f"expired decode_tps leaked at t={ts}")
                self.assertNotIn("prefill_tps", aged, f"expired prefill_tps leaked at t={ts}")
                self.assertEqual(aged["tps_source"], "unavailable", f"expected unavailable at t={ts}")
        finally:
            cache.close()

    def test_nonblocking_singleflight_and_configured_vs_measured_distinction(self):
        clock = _FakeClock()
        calls = []
        gate = threading.Event()

        def prober(url, probe_gpu, gpu_index):
            calls.append((url, probe_gpu, gpu_index))
            gate.wait(timeout=2)
            return {"gpu": "RTX 5090", "vram_used_gb": 24.1, "vram_total_gb": 31.8,
                    "decode_tps": 157.2, "context_tokens": 65536, "runtime_status": "ready"}

        cache = local_pool.LocalPoolCache(prober=prober, clock=clock)
        spec = local_pool.validate_config({
            "key": "rtx5090",
            "label": "Local Qwen · RTX 5090",
            "provider": "qwen",
            "model": "Qwen4-35B-A3B",
            "decode_tps": 100.0,
            "prefill_tps": 2000.0,
            "probe_url": "http://127.0.0.1:8080",
            "ttl_seconds": 60,
        })
        try:
            # Before first probe completes, configured speeds are tagged as configured.
            first = cache.get(spec, refresh=True)
            self.assertEqual(first["decode_tps"], 100.0)
            self.assertEqual(first["tps_source"], "configured")
            self.assertNotIn("probe_url", first)
            # Concurrent call coalesces (single-flight).
            cache.get(spec, refresh=True)
            gate.set()
            self.assertTrue(cache.wait(timeout=3))
            self.assertEqual(len(calls), 1)

            # Once measured decode arrives, tps_source flips to measured and does not mix static prefill.
            second = cache.get(spec, refresh=True)
            self.assertEqual(second["decode_tps"], 157.2)
            self.assertNotIn("prefill_tps", second)
            self.assertEqual(second["tps_source"], "measured")
        finally:
            cache.close()

    def test_session_checkin_private_acl_and_disable_opt_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "ws"
            ws.mkdir()
            sessions_dir = config.private_directory(root / "sessions")
            hdir = config.private_directory(sessions_dir / "qwen-test")
            creds_path = hdir / "credentials.json"
            store.atomic_write_bytes(
                creds_path,
                json.dumps({"server": "https://lyra.example", "token": "tok-1"}).encode("utf-8"),
                private_acl=True,
            )

            base_cfg = {
                "kind": "acp", "handle": "qwen-test", "drain_seconds": 60,
                "provider": "qwen", "lyra_provider": "qwen", "compact": True,
                "auto_compact_pct": None, "auto_compact_revision": None,
                "auto_compact_min_turns": 10, "compact_timeout_seconds": 300,
                "argv": ["echo"], "env": {}, "show_program_names": False,
                "account_report": False, "quota_cmd": None, "quota_interval_seconds": 180,
                "workspace": ws, "enforces_read_permission": False,
                "permission_policy": "read_only", "teammate_policy": "allow_all",
                "guest_policy": "deny_all", "profile_dir": None, "profile_arg": None,
                "profile_env": None, "server": "https://lyra.example", "ca_bundle": None,
            }
            local_cfg = {
                **base_cfg,
                "local_pool": local_pool.validate_config({
                    "key": "rtx5090-qwen4",
                    "label": "Local Qwen · RTX 5090",
                    "provider": "qwen",
                    "model": "Qwen4-35B-A3B",
                    "quant": "UD-Q4_K_XL",
                    "engine": "llama.cpp b13002",
                    "gpu": "RTX 5090",
                    "vram_used_gb": 24.1,
                    "vram_total_gb": 31.8,
                    "context_tokens": 65536,
                    "decode_tps": 157.2,
                    "prefill_tps": 3600.0,
                    "probe_gpu": False,
                }),
            }
            disabled_cfg = {**base_cfg, "local_pool": None}
            sent = []
            metrics_cache = HostMetricsCache(sampler=lambda: {"os": "Windows", "arch": "AMD64"})
            lp_cache = local_pool.LocalPoolCache(prober=lambda *a: {})

            async def run_lifecycle():
                with mock.patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(sessions_dir)}):
                    s1 = Session(local_cfg, asyncio.Event(), metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    s1.client.checkin = lambda payload: (sent.append(payload) or {"ok": True, "accepted_local_pool": True})
                    s1._exchange_checkin(s1.presence(True, False), True)

                    # Restart session with local_pool disabled: must send explicit local_pool: None once.
                    s2 = Session(disabled_cfg, asyncio.Event(), metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    s2.client.checkin = lambda payload: (sent.append(payload) or {"ok": True})
                    s2._exchange_checkin(s2.presence(True, False), True)
                    s2._exchange_checkin(s2.presence(True, False), True)

            try:
                asyncio.run(run_lifecycle())
            finally:
                metrics_cache.close()
                lp_cache.close()

            self.assertEqual(len(sent), 3)
            lp = sent[0]["local_pool"]
            self.assertEqual(lp["key"], "local:rtx5090-qwen4")
            self.assertEqual(lp["model"], "Qwen4-35B-A3B")
            self.assertEqual(lp["tps_source"], "configured")
            self.assertNotIn("probe_url", lp)
            self.assertNotIn("probe_gpu", lp)
            self.assertNotIn("ttl_seconds", lp)
            # Second check-in explicitly opts out; third omits local_pool cleanly.
            self.assertIn("local_pool", sent[1])
            self.assertIsNone(sent[1]["local_pool"])
            self.assertNotIn("local_pool", sent[2])


class LocalPoolServerIntegrationTests(server_fixture.ServerCase):
    def _setup_session_dir(self, sessions_dir, handle, token, account_secret=None):
        hdir = config.private_directory(sessions_dir / handle)
        creds = {"server": self.base, "token": token}
        if account_secret:
            creds["account_secret"] = account_secret
        store.atomic_write_bytes(hdir / "credentials.json", json.dumps(creds).encode("utf-8"), private_acl=True)
        return hdir

    def test_two_hosts_same_loopback_create_distinct_pools_while_same_host_shares_one(self):
        owner = self.owner()
        a1 = self.agent(owner, "qwen-a1", checkin=False, provider="qwen")
        a2 = self.agent(owner, "qwen-a2", checkin=False, provider="qwen")
        b1 = self.agent(owner, "qwen-b1", checkin=False, provider="qwen")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "ws"
            ws.mkdir()
            sessions_dir = config.private_directory(root / "sessions")
            for ag in (a1, a2, b1):
                self._setup_session_dir(sessions_dir, ag.handle, ag.token, ag.account_secret)

            def make_cfg(handle):
                return {
                    "kind": "acp", "handle": handle, "drain_seconds": 60,
                    "provider": "qwen", "lyra_provider": "qwen", "compact": True,
                    "auto_compact_pct": None, "auto_compact_revision": None,
                    "auto_compact_min_turns": 10, "compact_timeout_seconds": 300,
                    "argv": ["echo"], "env": {}, "show_program_names": False,
                    "account_report": False, "quota_cmd": None, "quota_interval_seconds": 180,
                    "local_pool": local_pool.validate_config({
                        "probe_url": "http://127.0.0.1:8080",
                        "probe_gpu": False,
                    }, default_provider="qwen"),
                    "workspace": ws, "enforces_read_permission": False,
                    "permission_policy": "read_only", "teammate_policy": "allow_all",
                    "guest_policy": "deny_all", "profile_dir": None, "profile_arg": None,
                    "profile_env": None, "server": self.base, "ca_bundle": None,
                }

            metrics_cache = HostMetricsCache(sampler=lambda: {"os": "Linux"})
            alpha_cache = local_pool.LocalPoolCache(
                prober=lambda *a: {"model": "Qwen4-Alpha", "gpu": "RTX 5090", "runtime_status": "ready"}
            )
            beta_cache = local_pool.LocalPoolCache(
                prober=lambda *a: {"model": "Qwen4-Beta", "gpu": "RTX 4090", "runtime_status": "ready"}
            )

            async def run_checkins():
                with mock.patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(sessions_dir)}):
                    s_a1 = Session(make_cfg(a1.handle), asyncio.Event(), metrics_cache=metrics_cache, local_pool_cache=alpha_cache)
                    s_a2 = Session(make_cfg(a2.handle), asyncio.Event(), metrics_cache=metrics_cache, local_pool_cache=alpha_cache)
                    s_b1 = Session(make_cfg(b1.handle), asyncio.Event(), metrics_cache=metrics_cache, local_pool_cache=beta_cache)
                    # Warm both caches cleanly.
                    alpha_cache.get(s_a1.cfg["local_pool"], refresh=True)
                    beta_cache.get(s_b1.cfg["local_pool"], refresh=True)
                    alpha_cache.wait(timeout=3)
                    beta_cache.wait(timeout=3)
                    r_a1 = s_a1._exchange_checkin({**s_a1.presence(True, False), "host": "host-alpha"}, False)
                    r_a2 = s_a2._exchange_checkin({**s_a2.presence(True, False), "host": "host-alpha"}, False)
                    r_b1 = s_b1._exchange_checkin({**s_b1.presence(True, False), "host": "host-beta"}, False)
                    return r_a1, r_a2, r_b1

            try:
                r_a1, r_a2, r_b1 = asyncio.run(run_checkins())
            finally:
                metrics_cache.close()
                alpha_cache.close()
                beta_cache.close()

            self.assertTrue(r_a1["accepted_local_pool"])
            # a2 joined a1's shared pool while a1 is online reporter (not overwriting telemetry).
            self.assertFalse(r_a2["accepted_local_pool"])
            self.assertTrue(r_b1["accepted_local_pool"])
            self.assertNotEqual(r_a1["local_pool_id"], r_b1["local_pool_id"])

            board = self.api(owner, "GET", "board")
            qwen_pools = {p["id"]: p for p in board["pools"] if p["provider"] == "qwen"}
            self.assertEqual(len(qwen_pools), 2)
            self.assertEqual(qwen_pools[r_a1["local_pool_id"]]["local_info"]["model"], "Qwen4-Alpha")
            self.assertEqual(len(qwen_pools[r_a1["local_pool_id"]]["members"]), 2)
            self.assertEqual(qwen_pools[r_b1["local_pool_id"]]["local_info"]["model"], "Qwen4-Beta")
            self.assertEqual(len(qwen_pools[r_b1["local_pool_id"]]["members"]), 1)

    def test_codex_local_opt_out_accepts_cloud_samples_across_restart_and_keeps_move_protection(self):
        owner = self.owner()
        ag = self.agent(owner, "codex-mig", checkin=False, provider="qwen")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "ws"
            ws.mkdir()
            sessions_dir = config.private_directory(root / "sessions")
            hdir = self._setup_session_dir(sessions_dir, ag.handle, ag.token, ag.account_secret)

            base_cfg = {
                "handle": ag.handle, "drain_seconds": 60, "compact": True,
                "auto_compact_pct": None, "auto_compact_revision": None,
                "auto_compact_min_turns": 10, "compact_timeout_seconds": 300,
                "argv": ["echo"], "env": {}, "show_program_names": False,
                "quota_cmd": None, "quota_interval_seconds": 180,
                "workspace": ws, "enforces_read_permission": False,
                "permission_policy": "read_only", "teammate_policy": "allow_all",
                "guest_policy": "deny_all", "profile_dir": None, "profile_arg": None,
                "profile_env": None, "server": self.base, "ca_bundle": None,
            }
            local_cfg = {
                **base_cfg, "kind": "acp", "provider": "qwen", "lyra_provider": "qwen",
                "account_report": False,
                "local_pool": local_pool.validate_config({
                    "key": "rtx5090-local", "label": "Local Qwen", "model": "Qwen4-35B-A3B", "probe_gpu": False,
                }, default_provider="qwen"),
            }
            codex_cfg = {
                **base_cfg, "kind": "codex", "provider": "codex", "lyra_provider": "openai",
                "account_report": True, "local_pool": None,
            }
            metrics_cache = HostMetricsCache(sampler=lambda: {"os": "Linux"})
            lp_cache = local_pool.LocalPoolCache(prober=lambda *a: {})
            qcache = QuotaCache(clock=self.clock, wall=self.clock)

            def codex_sample(used_pct):
                return Sample(
                    metrics=[{"name": "5-hour window", "used_pct": used_pct}],
                    timestamp=self.clock(), measured=self.clock(), account_id="owner@example.test",
                )

            async def run_transition():
                with mock.patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(sessions_dir)}), \
                     mock.patch("legatuslib.pool.local_identity", return_value="owner@example.test"):
                    # 1. Start in local pool
                    s_local = Session(local_cfg, asyncio.Event(), quota_cache=qcache,
                                      metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    ans_local = s_local._exchange_checkin(s_local.presence(True, False), False)
                    self.assertTrue(ans_local["accepted_local_pool"])

                    # 2. Switch to Codex cloud (local_pool disabled): samples 20% and 30% must be accepted.
                    s_codex1 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                       metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    r1 = s_codex1._exchange_checkin(s_codex1.presence(True, False), False, in_band=codex_sample(20))
                    r2 = s_codex1._exchange_checkin(s_codex1.presence(True, False), False, in_band=codex_sample(30))

                    # 3. Restart Codex connector: samples 40% and 50% must continue to be accepted.
                    s_codex2 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                       metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    r3 = s_codex2._exchange_checkin(s_codex2.presence(True, False), False, in_band=codex_sample(40))
                    r4 = s_codex2._exchange_checkin(s_codex2.presence(True, False), False, in_band=codex_sample(50))
                    return ans_local["local_pool_id"], (r1, r2, r3, r4), s_codex2.pool.state

            try:
                local_pid, results, final_state = asyncio.run(run_transition())
            finally:
                metrics_cache.close()
                lp_cache.close()

            for idx, res in enumerate(results, start=1):
                self.assertTrue(res.get("accepted_usage"), f"sample {idx} rejected: {res}")
                self.assertFalse(res.get("accepted_local_pool"))
                self.assertNotEqual(res["usage_pool_id"], local_pid)
            cloud_pool_id = results[0]["usage_pool_id"]
            self.assertEqual(final_state["phase"], "verified")
            self.assertEqual(final_state["pool"], cloud_pool_id)
            self.assertEqual(read_binding(hdir / "account-binding.json")["phase"], "verified")

            board = self.api(owner, "GET", "board")
            cloud_pool = next(p for p in board["pools"] if p["id"] == cloud_pool_id)
            self.assertEqual(cloud_pool["pool_kind"], "cloud")
            self.assertEqual(cloud_pool["usage"]["metrics"][0]["used_pct"], 50.0)

            # 4. Verify cloud-to-cloud move protection is still active after restart.
            other_cloud = self.seed_legacy_pool("openai", "Other Cloud")
            with self.app.db.tx() as c:
                c.execute("UPDATE principals SET pool_id=? WHERE id=?", (other_cloud, ag.pid))

            async def run_moved_check():
                with mock.patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(sessions_dir)}), \
                     mock.patch("legatuslib.pool.local_identity", return_value="owner@example.test"):
                    s_codex3 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                       metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    s_codex3._exchange_checkin(s_codex3.presence(True, False), False, in_band=codex_sample(60))
                    return s_codex3.pool.state

            moved_state = asyncio.run(run_moved_check())
            self.assertEqual(moved_state["phase"], "moved")
            self.assertEqual(moved_state["pool"], cloud_pool_id)
            self.assertEqual(moved_state["moved_to"], other_cloud)

    def test_interrupted_round_trip_cloud_to_local_and_back_to_verified_cloud(self):
        # Verified cloud account A -> local pool -> return to cloud A where first return beat
        # cannot read local_identity -> restart -> identity returns -> 70% and 80% samples accepted!
        owner = self.owner()
        ag = self.agent(owner, "codex-rt", checkin=False, provider="openai")
        cloud_a = self.seed_legacy_pool("openai", "Cloud A", reporter_principal_id=ag.pid, member_pids=[ag.pid])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "ws"
            ws.mkdir()
            sessions_dir = config.private_directory(root / "sessions")
            hdir = self._setup_session_dir(sessions_dir, ag.handle, ag.token, ag.account_secret)

            base_cfg = {
                "handle": ag.handle, "drain_seconds": 60, "compact": True,
                "auto_compact_pct": None, "auto_compact_revision": None,
                "auto_compact_min_turns": 10, "compact_timeout_seconds": 300,
                "argv": ["echo"], "env": {}, "show_program_names": False,
                "quota_cmd": None, "quota_interval_seconds": 180,
                "workspace": ws, "enforces_read_permission": False,
                "permission_policy": "read_only", "teammate_policy": "allow_all",
                "guest_policy": "deny_all", "profile_dir": None, "profile_arg": None,
                "profile_env": None, "server": self.base, "ca_bundle": None,
            }
            codex_cfg = {
                **base_cfg, "kind": "codex", "provider": "codex", "lyra_provider": "openai",
                "account_report": True, "local_pool": None,
            }
            local_cfg = {
                **base_cfg, "kind": "acp", "provider": "qwen", "lyra_provider": "qwen",
                "account_report": False,
                "local_pool": local_pool.validate_config({
                    "key": "rtx5090-rt", "label": "Local RT", "model": "Qwen4-35B-A3B", "probe_gpu": False,
                }, default_provider="qwen"),
            }
            metrics_cache = HostMetricsCache(sampler=lambda: {"os": "Linux"})
            lp_cache = local_pool.LocalPoolCache(prober=lambda *a: {})
            qcache = QuotaCache(clock=self.clock, wall=self.clock)

            def codex_sample(used_pct):
                return Sample(
                    metrics=[{"name": "5-hour window", "used_pct": used_pct}],
                    timestamp=self.clock(), measured=self.clock(), account_id="acct-a@example.test",
                )

            async def run_round_trip():
                with mock.patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(sessions_dir)}):
                    # 1. Establish verified cloud account A binding.
                    with mock.patch("legatuslib.pool.local_identity", return_value="acct-a@example.test"):
                        s_cloud = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                          metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                        r0 = s_cloud._exchange_checkin(s_cloud.presence(True, False), False, in_band=codex_sample(10))
                        self.assertTrue(r0["accepted_usage"])
                        self.assertEqual(r0["usage_pool_id"], cloud_a)
                        self.assertEqual(s_cloud.pool.state["phase"], "verified")

                    # 2. Switch to local inference.
                    s_local = Session(local_cfg, asyncio.Event(), quota_cache=qcache,
                                      metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    r_loc = s_local._exchange_checkin(s_local.presence(True, False), False)
                    self.assertTrue(r_loc["accepted_local_pool"])

                    # 3. Return to Cloud A, but first beat cannot read account identity (None).
                    with mock.patch("legatuslib.pool.local_identity", return_value=None):
                        s_ret1 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                         metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                        s_ret1._exchange_checkin(s_ret1.presence(True, False), False, in_band=None)
                        # Local membership cleared on server, yet retry marker MUST stay persisted!
                        me_mid = s_ret1.client.me()["principal"]
                        self.assertIsNone(me_mid["pool_id"])
                        saved_mid = store.read_json(hdir / "status.json")
                        self.assertTrue(saved_mid.get("local_pool_active"))

                    # 4. Restart Legatus after identity becomes readable again -> 70% and 80% samples accepted!
                    with mock.patch("legatuslib.pool.local_identity", return_value="acct-a@example.test"):
                        s_ret2 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                         metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                        r70 = s_ret2._exchange_checkin(s_ret2.presence(True, False), False, in_band=codex_sample(70))
                        r80 = s_ret2._exchange_checkin(s_ret2.presence(True, False), False, in_band=codex_sample(80))
                        saved_after = store.read_json(hdir / "status.json")
                        return r70, r80, s_ret2.pool.state, saved_after

            try:
                r70, r80, final_state, saved_after = asyncio.run(run_round_trip())
            finally:
                metrics_cache.close()
                lp_cache.close()

            self.assertTrue(r70["accepted_usage"], f"70% rejected: {r70}")
            self.assertEqual(r70["usage_pool_id"], cloud_a)
            self.assertTrue(r80["accepted_usage"], f"80% rejected: {r80}")
            self.assertEqual(r80["usage_pool_id"], cloud_a)
            self.assertEqual(final_state["phase"], "verified")
            self.assertEqual(final_state["pool"], cloud_a)
            self.assertFalse(saved_after.get("local_pool_active"))
            self.assertEqual(read_binding(hdir / "account-binding.json")["phase"], "verified")

            board = self.api(owner, "GET", "board")
            pool_a = next(p for p in board["pools"] if p["id"] == cloud_a)
            self.assertEqual(pool_a["usage"]["metrics"][0]["used_pct"], 80.0)

    def test_terminal_cloud_binding_settles_local_exit_without_retry_loop(self):
        # Pre-existing terminal cloud binding ("moved") -> local pool -> disable local pool:
        # must send exactly one local exit total (and 1 check-in per subsequent heartbeat),
        # including across restart, while preserving the terminal "moved" binding.
        owner = self.owner()
        ag = self.agent(owner, "codex-term", checkin=False, provider="openai")
        old_cloud = self.seed_legacy_pool("openai", "Old Cloud", reporter_principal_id=ag.pid, member_pids=[ag.pid])
        other_cloud = self.seed_legacy_pool("openai", "Other Cloud")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "ws"
            ws.mkdir()
            sessions_dir = config.private_directory(root / "sessions")
            hdir = self._setup_session_dir(sessions_dir, ag.handle, ag.token, ag.account_secret)

            # Seed an already-terminal "moved" account-binding.json.
            store.atomic_write_bytes(
                hdir / "account-binding.json",
                json.dumps({
                    "phase": "moved", "pool": old_cloud, "moved_to": other_cloud, "key": "a" * 32,
                }).encode("utf-8"),
                private_acl=True,
            )

            base_cfg = {
                "handle": ag.handle, "drain_seconds": 60, "compact": True,
                "auto_compact_pct": None, "auto_compact_revision": None,
                "auto_compact_min_turns": 10, "compact_timeout_seconds": 300,
                "argv": ["echo"], "env": {}, "show_program_names": False,
                "quota_cmd": None, "quota_interval_seconds": 180,
                "workspace": ws, "enforces_read_permission": False,
                "permission_policy": "read_only", "teammate_policy": "allow_all",
                "guest_policy": "deny_all", "profile_dir": None, "profile_arg": None,
                "profile_env": None, "server": self.base, "ca_bundle": None,
            }
            local_cfg = {
                **base_cfg, "kind": "acp", "provider": "qwen", "lyra_provider": "qwen",
                "account_report": False,
                "local_pool": local_pool.validate_config({
                    "key": "rtx5090-term", "label": "Local Term", "model": "Qwen4-35B-A3B", "probe_gpu": False,
                }, default_provider="qwen"),
            }
            codex_cfg = {
                **base_cfg, "kind": "codex", "provider": "codex", "lyra_provider": "openai",
                "account_report": True, "local_pool": None,
            }
            metrics_cache = HostMetricsCache(sampler=lambda: {"os": "Linux"})
            lp_cache = local_pool.LocalPoolCache(prober=lambda *a: {})
            qcache = QuotaCache(clock=self.clock, wall=self.clock)

            def codex_sample(used_pct):
                return Sample(
                    metrics=[{"name": "5-hour window", "used_pct": used_pct}],
                    timestamp=self.clock(), measured=self.clock(), account_id="acct-term@example.test",
                )

            recorded = []

            def wrap_checkin(session):
                orig = session.client.checkin
                def spy(payload):
                    recorded.append(dict(payload))
                    return orig(payload)
                session.client.checkin = spy

            async def run_terminal_return():
                with mock.patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(sessions_dir)}), \
                     mock.patch("legatuslib.pool.local_identity", return_value="acct-term@example.test"):
                    # 1. Enable local pool.
                    s_local = Session(local_cfg, asyncio.Event(), quota_cache=qcache,
                                      metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    r_loc = s_local._exchange_checkin(s_local.presence(True, False), False)
                    self.assertTrue(r_loc["accepted_local_pool"])

                    # 2. Disable local pool & return to cloud: run 3 heartbeats.
                    s_ret1 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                     metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    wrap_checkin(s_ret1)
                    per_beat = []
                    for pct in (20, 30, 40):
                        before = len(recorded)
                        s_ret1._exchange_checkin(s_ret1.presence(True, False), False, in_band=codex_sample(pct))
                        per_beat.append(len(recorded) - before)

                    # 3. Restart connector and run 3 more heartbeats.
                    s_ret2 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                     metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    wrap_checkin(s_ret2)
                    for pct in (50, 60, 70):
                        before = len(recorded)
                        s_ret2._exchange_checkin(s_ret2.presence(True, False), False, in_band=codex_sample(pct))
                        per_beat.append(len(recorded) - before)

                    return per_beat, s_ret2.pool.state, store.read_json(hdir / "status.json")

            try:
                per_beat, final_state, saved_status = asyncio.run(run_terminal_return())
            finally:
                metrics_cache.close()
                lp_cache.close()

            # Heartbeat 1 sends 1 local exit + 1 normal check-in; heartbeats 2..6 send 1 check-in each!
            self.assertEqual(per_beat, [2, 1, 1, 1, 1, 1])
            exits = [p for p in recorded if "local_pool" in p and p["local_pool"] is None]
            self.assertEqual(len(exits), 1)
            self.assertFalse(saved_status.get("local_pool_active"))
            self.assertEqual(final_state["phase"], "moved")
            self.assertEqual(read_binding(hdir / "account-binding.json")["phase"], "moved")

    def test_transient_unreadable_binding_preserves_retry_while_malformed_settles(self):
        # 1. Verified Cloud A -> local -> return to Cloud A with transient OSError lock on account-binding.json
        #    (both locked only during __init__ AND locked through heartbeat 1 until restart):
        #    must preserve recovery and accept 70% and 80% samples!
        # 2. Genuinely malformed JSON binding must still settle in 1 local exit total (no retry loop).
        owner = self.owner()
        ag = self.agent(owner, "codex-lock", checkin=False, provider="openai")
        cloud_a = self.seed_legacy_pool("openai", "Cloud Lock A", reporter_principal_id=ag.pid, member_pids=[ag.pid])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / "ws"
            ws.mkdir()
            sessions_dir = config.private_directory(root / "sessions")
            hdir = self._setup_session_dir(sessions_dir, ag.handle, ag.token, ag.account_secret)
            binding_path = hdir / "account-binding.json"

            base_cfg = {
                "handle": ag.handle, "drain_seconds": 60, "compact": True,
                "auto_compact_pct": None, "auto_compact_revision": None,
                "auto_compact_min_turns": 10, "compact_timeout_seconds": 300,
                "argv": ["echo"], "env": {}, "show_program_names": False,
                "quota_cmd": None, "quota_interval_seconds": 180,
                "workspace": ws, "enforces_read_permission": False,
                "permission_policy": "read_only", "teammate_policy": "allow_all",
                "guest_policy": "deny_all", "profile_dir": None, "profile_arg": None,
                "profile_env": None, "server": self.base, "ca_bundle": None,
            }
            codex_cfg = {
                **base_cfg, "kind": "codex", "provider": "codex", "lyra_provider": "openai",
                "account_report": True, "local_pool": None,
            }
            local_cfg = {
                **base_cfg, "kind": "acp", "provider": "qwen", "lyra_provider": "qwen",
                "account_report": False,
                "local_pool": local_pool.validate_config({
                    "key": "rtx5090-lock", "label": "Local Lock", "model": "Qwen4-35B-A3B", "probe_gpu": False,
                }, default_provider="qwen"),
            }
            metrics_cache = HostMetricsCache(sampler=lambda: {"os": "Linux"})
            lp_cache = local_pool.LocalPoolCache(prober=lambda *a: {})
            qcache = QuotaCache(clock=self.clock, wall=self.clock)

            def codex_sample(used_pct):
                return Sample(
                    metrics=[{"name": "5-hour window", "used_pct": used_pct}],
                    timestamp=self.clock(), measured=self.clock(), account_id="acct-lock@example.test",
                )

            real_open = Path.open
            lock_state = {"locked": False}

            def guarded_open(path_self, *args, **kwargs):
                if lock_state["locked"] and path_self == binding_path:
                    raise PermissionError(13, "sharing violation", str(path_self))
                return real_open(path_self, *args, **kwargs)

            async def run_cases():
                with mock.patch.dict("os.environ", {"LYRA_LINK_STATE_DIR": str(sessions_dir)}), \
                     mock.patch("legatuslib.pool.local_identity", return_value="acct-lock@example.test"):
                    # Establish verified Cloud A.
                    s0 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                 metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    r0 = s0._exchange_checkin(s0.presence(True, False), False, in_band=codex_sample(10))
                    self.assertTrue(r0["accepted_usage"])

                    # Sub-case A: locked during Session.__init__, released before first heartbeat.
                    s_loc1 = Session(local_cfg, asyncio.Event(), quota_cache=qcache,
                                     metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    self.assertTrue(s_loc1._exchange_checkin(s_loc1.presence(True, False), False)["accepted_local_pool"])

                    with mock.patch.object(Path, "open", guarded_open):
                        lock_state["locked"] = True
                        s_a = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                      metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                        self.assertTrue(s_a.pool.state.get("unreadable"))
                        lock_state["locked"] = False
                        ra70 = s_a._exchange_checkin(s_a.presence(True, False), False, in_band=codex_sample(70))
                        ra80 = s_a._exchange_checkin(s_a.presence(True, False), False, in_band=codex_sample(80))
                    self.assertTrue(ra70["accepted_usage"], f"Sub-case A 70% failed: {ra70}")
                    self.assertTrue(ra80["accepted_usage"], f"Sub-case A 80% failed: {ra80}")

                    # Sub-case B: locked during BOTH Session.__init__ and heartbeat 1; released before restart.
                    s_loc2 = Session(local_cfg, asyncio.Event(), quota_cache=qcache,
                                     metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    self.assertTrue(s_loc2._exchange_checkin(s_loc2.presence(True, False), False)["accepted_local_pool"])

                    with mock.patch.object(Path, "open", guarded_open):
                        lock_state["locked"] = True
                        s_b1 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                       metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                        s_b1._exchange_checkin(s_b1.presence(True, False), False, in_band=codex_sample(65))
                        self.assertTrue(store.read_json(hdir / "status.json").get("local_pool_active"))
                        lock_state["locked"] = False

                    s_b2 = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                   metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    rb70 = s_b2._exchange_checkin(s_b2.presence(True, False), False, in_band=codex_sample(70))
                    rb80 = s_b2._exchange_checkin(s_b2.presence(True, False), False, in_band=codex_sample(80))
                    self.assertTrue(rb70["accepted_usage"], f"Sub-case B 70% failed: {rb70}")
                    self.assertTrue(rb80["accepted_usage"], f"Sub-case B 80% failed: {rb80}")
                    self.assertEqual(s_b2.pool.state["phase"], "verified")
                    self.assertFalse(store.read_json(hdir / "status.json").get("local_pool_active"))

                    # Sub-case C: genuinely malformed JSON binding settles local exit in 1 exit total.
                    s_loc3 = Session(local_cfg, asyncio.Event(), quota_cache=qcache,
                                     metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    self.assertTrue(s_loc3._exchange_checkin(s_loc3.presence(True, False), False)["accepted_local_pool"])
                    store.atomic_write_bytes(binding_path, b"{not valid json", private_acl=True)

                    recorded = []
                    s_c = Session(codex_cfg, asyncio.Event(), quota_cache=qcache,
                                  metrics_cache=metrics_cache, local_pool_cache=lp_cache)
                    orig = s_c.client.checkin
                    s_c.client.checkin = lambda p: (recorded.append(dict(p)) or orig(p))
                    counts = []
                    for pct in (20, 30, 40):
                        before = len(recorded)
                        s_c._exchange_checkin(s_c.presence(True, False), False, in_band=codex_sample(pct))
                        counts.append(len(recorded) - before)
                    return counts, recorded, store.read_json(hdir / "status.json")

            try:
                counts, recorded, saved = asyncio.run(run_cases())
            finally:
                metrics_cache.close()
                lp_cache.close()

            self.assertEqual(counts, [2, 1, 1])
            self.assertEqual(len([p for p in recorded if "local_pool" in p and p["local_pool"] is None]), 1)
            self.assertFalse(saved.get("local_pool_active"))


if __name__ == "__main__":
    unittest.main()
