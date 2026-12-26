"""Shared non-blocking local-model telemetry cache (loopback probe + nvidia-smi) for Legatus."""
import hashlib
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlparse

from .host_metrics import host_name as local_host_name


log = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 60.0
MAX_STALE_SECONDS = 300.0
DEFAULT_TPS_MAX_AGE_SECONDS = 300.0
WARN_INTERVAL_SECONDS = 300.0
PROBE_TIMEOUT_SECONDS = 2.5
NVIDIA_SMI_TIMEOUT_SECONDS = 3.0
MAX_PROBE_BYTES = 131072
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
LOCAL_KEY_RE = re.compile(r"^(?:local:)?[a-z0-9][a-z0-9._-]{0,62}$")
WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
QUANT_RE = re.compile(
    r"(?:^|[-_.\s])("
    r"(?:UD-)?(?:IQ|Q)[1-8]_[A-Z0-9_]+"
    r"|NVFP4|FP8(?:_E4M3|_E5M2)?|FP16|BF16|INT4|INT8|AWQ|GPTQ|MXFP4"
    r")(?:$|[-_.\s])",
    re.IGNORECASE,
)
SHARD_SUFFIX_RE = re.compile(r"-\d{5}-of-\d{5}$")
BUILD_NUM_RE = re.compile(r"\bb(\d{3,7})\b")
PROM_SAMPLE_RE = re.compile(
    r"^\s*([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{[^}]*\})?\s+"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?:\s+\d+)?\s*$"
)
STATIC_FIELDS = ("key", "provider", "label", "model", "quant", "engine", "gpu")
NUMERIC_FLOAT_FIELDS = ("vram_used_gb", "vram_total_gb", "decode_tps", "prefill_tps")
NUMERIC_INT_FIELDS = ("context_tokens", "slots_busy", "slots_total")
RUNTIME_STATUSES = ("ready", "sleeping", "loading", "offline", "unknown")
TPS_SOURCES = ("measured", "configured", "unavailable")
INTERNAL_CONFIG_KEYS = ("probe_url", "probe_gpu", "gpu_index", "ttl_seconds", "_auto_key")


def _clean_text(value, limit=80):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit or not text.isprintable():
        return None
    if "@" in text or "\\" in text or ".." in text or text.startswith("/") or WIN_DRIVE_RE.match(text):
        return None
    return text


def check_loopback_url(url):
    """Validate that a local_pool probe_url targets loopback only (anti-SSRF)."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("local_pool.probe_url must be a nonempty URL string")
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("local_pool.probe_url must use http or https")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("local_pool.probe_url must not contain credentials, query, or fragment")
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError("local_pool.probe_url must target loopback (127.0.0.1, localhost, or ::1)")
    port = parsed.port
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("local_pool.probe_url has an invalid port")
    path = parsed.path.rstrip("/")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"{parsed.scheme}://{netloc}{path}"


def _root_probe_url(probe_url):
    """Strip a trailing /v1 OpenAI path prefix so llama-server root endpoints (/props, /slots, /metrics) resolve."""
    parsed = urlparse(probe_url)
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    netloc = parsed.netloc
    return f"{parsed.scheme}://{netloc}{path}"


def _normalize_host(host=None):
    raw = host if isinstance(host, str) and host.strip() else local_host_name()
    if not isinstance(raw, str) or not raw.strip():
        raw = socket.gethostname()
    return str(raw or "localhost").strip().lower()


def _derive_stable_key(out, *, host=None):
    """Derive a deterministic host-scoped local pool key from stable static endpoint config."""
    prov = (out.get("provider") or "local").lower()
    host_id = _normalize_host(host)
    if out.get("probe_url"):
        seed = f"{prov}|{host_id}|endpoint|{_root_probe_url(out['probe_url']).lower()}|{out.get('gpu_index', 0)}"
    else:
        anchor = (out.get("label") or out.get("engine") or out.get("gpu") or out.get("model") or "local").lower()
        seed = f"{prov}|{host_id}|static|{anchor}"
    return "local:" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def validate_config(raw, *, default_provider=None, host=None):
    """Validate and normalize a provider/session local_pool config dict."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("local_pool must be an object or null")
    allowed = {
        *STATIC_FIELDS, *NUMERIC_FLOAT_FIELDS, *NUMERIC_INT_FIELDS,
        "runtime_status", "tps_source", "probe_url", "probe_gpu", "gpu_index", "ttl_seconds",
    }
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"unknown local_pool field(s): {', '.join(sorted(unknown))}")
    out = {}
    if "key" in raw and raw["key"] is not None:
        key = raw["key"]
        if not isinstance(key, str) or not LOCAL_KEY_RE.fullmatch(key.strip().lower()):
            raise ValueError("local_pool.key must match [a-z0-9][a-z0-9._-]{0,62}")
        norm_key = key.strip().lower()
        out["key"] = norm_key if norm_key.startswith("local:") else f"local:{norm_key}"
    for field, limit in (("provider", 40), ("label", 64), ("model", 80), ("quant", 40), ("engine", 64), ("gpu", 64)):
        if field in raw and raw[field] is not None:
            cleaned = _clean_text(raw[field], limit)
            if not cleaned:
                raise ValueError(f"local_pool.{field} must be a safe printable string of at most {limit} chars")
            out[field] = cleaned.lower() if field == "provider" else cleaned
    if "provider" not in out and default_provider:
        out["provider"] = str(default_provider).strip().lower()
    for field, lo, hi, allow_zero in (
        ("vram_used_gb", 0.0, 4096.0, True),
        ("vram_total_gb", 0.0, 4096.0, False),
        ("decode_tps", 0.0, 1_000_000.0, True),
        ("prefill_tps", 0.0, 10_000_000.0, True),
    ):
        if field in raw and raw[field] is not None:
            val = raw[field]
            if type(val) not in (int, float) or not math.isfinite(val):
                raise ValueError(f"local_pool.{field} must be a finite number")
            fval = float(val)
            if (fval < lo if allow_zero else fval <= lo) or fval > hi:
                raise ValueError(f"local_pool.{field} out of range")
            out[field] = round(fval, 1)
    for field, lo, hi in (("context_tokens", 1, 100_000_000), ("slots_busy", 0, 4096), ("slots_total", 1, 4096)):
        if field in raw and raw[field] is not None:
            val = raw[field]
            if type(val) is not int or not lo <= val <= hi:
                raise ValueError(f"local_pool.{field} must be an integer in [{lo}, {hi}]")
            out[field] = val
    if "runtime_status" in raw and raw["runtime_status"] is not None:
        st = raw["runtime_status"]
        if not isinstance(st, str) or st.strip().lower() not in RUNTIME_STATUSES:
            raise ValueError("local_pool.runtime_status must be ready, sleeping, loading, offline, or unknown")
        out["runtime_status"] = st.strip().lower()
    if "tps_source" in raw and raw["tps_source"] is not None:
        src = raw["tps_source"]
        if not isinstance(src, str) or src.strip().lower() not in TPS_SOURCES:
            raise ValueError("local_pool.tps_source must be measured, configured, or unavailable")
        out["tps_source"] = src.strip().lower()
    if "probe_url" in raw and raw["probe_url"] is not None:
        out["probe_url"] = check_loopback_url(raw["probe_url"])
    if "probe_gpu" in raw and raw["probe_gpu"] is not None:
        if type(raw["probe_gpu"]) is not bool:
            raise ValueError("local_pool.probe_gpu must be a boolean")
        out["probe_gpu"] = raw["probe_gpu"]
    else:
        out["probe_gpu"] = True
    if "gpu_index" in raw and raw["gpu_index"] is not None:
        idx = raw["gpu_index"]
        if type(idx) is not int or not 0 <= idx <= 64:
            raise ValueError("local_pool.gpu_index must be an integer from 0 to 64")
        out["gpu_index"] = idx
    else:
        out["gpu_index"] = 0
    if "ttl_seconds" in raw and raw["ttl_seconds"] is not None:
        ttl = raw["ttl_seconds"]
        if type(ttl) is not int or not 10 <= ttl <= 600:
            raise ValueError("local_pool.ttl_seconds must be an integer from 10 to 600")
        out["ttl_seconds"] = ttl
    else:
        out["ttl_seconds"] = int(DEFAULT_TTL_SECONDS)
    if not any(out.get(k) for k in ("label", "model", "engine", "gpu", "probe_url")):
        raise ValueError("local_pool requires at least one of label, model, engine, gpu, or probe_url")
    if "key" not in out:
        out["key"] = _derive_stable_key(out, host=host)
        out["_auto_key"] = True
    return out


def _leaf_model_name(raw_name):
    """Strip any filesystem path or .gguf / shard suffix from a model filename or ID."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None, None
    s = raw_name.strip()
    # Strip Windows or POSIX directory paths, keeping only the leaf name (or HF org/model).
    if "\\" in s or s.startswith("/") or WIN_DRIVE_RE.match(s):
        s = Path(s.replace("\\", "/")).name
    if s.lower().endswith(".gguf"):
        s = s[:-5]
    s = SHARD_SUFFIX_RE.sub("", s)
    quant = None
    m = QUANT_RE.search(s)
    if m:
        quant = m.group(1).upper()
        cleaned_model = (s[:m.start()] + s[m.end():]).strip("-_. ")
        if cleaned_model:
            s = cleaned_model
    return _clean_text(s, 80), _clean_text(quant, 40) if quant else None


def _short_gpu_name(name):
    if not isinstance(name, str):
        return None
    s = name.strip()
    for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon "):
        if s.startswith(prefix) and len(s) > len(prefix) + 2:
            s = s[len(prefix):]
            break
    return _clean_text(s, 64)


def _http_get_text(base_url, path, *, timeout=PROBE_TIMEOUT_SECONDS, accept="text/plain, */*"):
    parsed = urlparse(base_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    full_path = path if (base_path and path.startswith(base_path + "/")) else (base_path + path)
    if not full_path.startswith("/"):
        full_path = "/" + full_path
    conn_cls = HTTPSConnection if parsed.scheme == "https" else HTTPConnection
    conn = conn_cls(host, port, timeout=timeout)
    try:
        conn.request("GET", full_path, headers={"Accept": accept, "User-Agent": "lyra-legatus"})
        resp = conn.getresponse()
        body = resp.read(MAX_PROBE_BYTES + 1)
        headers = {k.lower(): v for k, v in resp.getheaders()}
        if resp.status != 200 or len(body) > MAX_PROBE_BYTES:
            return None, headers, resp.status
        return body.decode("utf-8"), headers, resp.status
    except (HTTPException, OSError, ValueError, UnicodeDecodeError):
        return None, {}, 0
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _http_get_json(base_url, path, *, timeout=PROBE_TIMEOUT_SECONDS):
    text, headers, status = _http_get_text(base_url, path, timeout=timeout, accept="application/json")
    if text is None:
        return None, headers, status
    try:
        return json.loads(text), headers, status
    except ValueError:
        return None, headers, status


def parse_prometheus_metrics(text):
    """Parse documented llama.cpp /metrics decode/prefill gauges and passive active-slot occupancy."""
    if not isinstance(text, str) or not text:
        return {}
    out = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = PROM_SAMPLE_RE.match(line)
        if not m:
            continue
        name, raw_val = m.group(1), m.group(2)
        try:
            val = float(raw_val)
        except ValueError:
            continue
        if not math.isfinite(val):
            continue
        if name in ("llamacpp:predicted_tokens_seconds", "llamacpp_predicted_tokens_seconds"):
            if val > 0:
                out["decode_tps"] = round(val, 1)
        elif name in ("llamacpp:prompt_tokens_seconds", "llamacpp_prompt_tokens_seconds"):
            if val > 0:
                out["prefill_tps"] = round(val, 1)
        elif name in ("llamacpp:requests_processing", "llamacpp_requests_processing"):
            if 0 <= val <= 4096:
                out["slots_busy"] = int(round(val))
    return out


def probe_http_endpoint(probe_url, *, timeout=PROBE_TIMEOUT_SECONDS):
    """Probe a loopback llama-server (/props, passive /metrics) or OpenAI-compatible (/v1/models) endpoint."""
    result = {}
    reachable = False
    root_url = _root_probe_url(probe_url)

    # 1. Try llama.cpp llama-server /props at server root (even if probe_url ends with /v1).
    props, headers, status = _http_get_json(root_url, "/props", timeout=timeout)
    if isinstance(props, dict) and status == 200:
        reachable = True
        sleeping = props.get("is_sleeping") is True
        result["runtime_status"] = "sleeping" if sleeping else "ready"
        alias_model, alias_quant = _leaf_model_name(props.get("model_alias"))
        path_model, path_quant = _leaf_model_name(props.get("model_path"))
        fallback_model, fallback_quant = _leaf_model_name(props.get("model"))
        model = alias_model or path_model or fallback_model
        quant = alias_quant or path_quant or fallback_quant
        if model:
            result["model"] = model
        if quant:
            result["quant"] = quant
        dgs = props.get("default_generation_settings")
        n_ctx = (dgs.get("n_ctx") if isinstance(dgs, dict) else None) or props.get("n_ctx")
        if type(n_ctx) is int and 1 <= n_ctx <= 100_000_000:
            result["context_tokens"] = n_ctx
        total_slots = props.get("total_slots")
        if type(total_slots) is int and 1 <= total_slots <= 4096:
            result["slots_total"] = total_slots
        build_info = props.get("build_info")
        if isinstance(build_info, str):
            bm = BUILD_NUM_RE.search(build_info)
            result["engine"] = f"llama.cpp b{bm.group(1)}" if bm else "llama.cpp"
        else:
            result["engine"] = "llama.cpp"

        # When llama-server is sleeping on idle, stop after /props.
        if sleeping:
            return result

        # 2. Try passive /metrics (throughput + requests_processing). Never poll /slots,
        # which resets llama.cpp's idle sleep timer in stock b13002.
        metrics_text, _, m_status = _http_get_text(root_url, "/metrics", timeout=timeout)
        if metrics_text and m_status == 200:
            parsed = parse_prometheus_metrics(metrics_text)
            if "slots_busy" in parsed and "slots_total" in result:
                parsed["slots_busy"] = min(parsed["slots_busy"], result["slots_total"])
            result.update(parsed)
        return result

    # 4. Fallback: OpenAI-compatible /v1/models (vLLM, SGLang, Ollama, LM Studio).
    base_path = urlparse(probe_url).path.rstrip("/")
    models_path = "/models" if base_path.endswith("/v1") else "/v1/models"
    models, m_headers, m_status = _http_get_json(probe_url, models_path, timeout=timeout)
    if isinstance(models, dict) and m_status == 200:
        reachable = True
        result["runtime_status"] = "ready"
        items = models.get("data")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            first = items[0]
            id_model, id_quant = _leaf_model_name(first.get("id"))
            meta = first.get("meta") if isinstance(first.get("meta"), dict) else {}
            meta_model, meta_quant = _leaf_model_name(
                meta.get("path") or meta.get("model_path") or first.get("root")
            )
            model = id_model or meta_model
            quant = id_quant or meta_quant
            if model:
                result["model"] = model
            if quant:
                result["quant"] = quant
            for ctx_key in ("max_model_len", "context_length", "n_ctx"):
                ctx = first.get(ctx_key)
                if type(ctx) is int and 1 <= ctx <= 100_000_000:
                    result["context_tokens"] = ctx
                    break
            owned = str(first.get("owned_by") or "").strip().lower()
            if owned == "vllm":
                result["engine"] = "vLLM"
            elif owned == "sglang":
                result["engine"] = "SGLang"
            elif owned == "llamacpp":
                result["engine"] = "llama.cpp"
        if "engine" not in result:
            srv = str(m_headers.get("server") or "").lower()
            if "llama" in srv:
                result["engine"] = "llama.cpp"
            elif "uvicorn" in srv or "vllm" in srv:
                result["engine"] = "vLLM"
    if not reachable:
        result["runtime_status"] = "offline"
    return result


def probe_nvidia_smi(gpu_index=0, *, timeout=NVIDIA_SMI_TIMEOUT_SECONDS):
    """Query local GPU name and VRAM via nvidia-smi (fail-soft when absent)."""
    binary = shutil.which("nvidia-smi")
    if not binary:
        return {}
    kwargs = dict(stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [binary, "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if res.returncode != 0 or not res.stdout:
        return {}
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    if not lines or gpu_index >= len(lines):
        return {}
    parts = [p.strip() for p in lines[gpu_index].split(",")]
    if len(parts) < 3:
        return {}
    out = {}
    gpu_name = _short_gpu_name(parts[0])
    if gpu_name:
        out["gpu"] = gpu_name
    try:
        used_mib = float(parts[1])
        total_mib = float(parts[2])
        if math.isfinite(used_mib) and used_mib >= 0:
            out["vram_used_gb"] = round(used_mib / 1024.0, 1)
        if math.isfinite(total_mib) and total_mib > 0:
            out["vram_total_gb"] = round(total_mib / 1024.0, 1)
    except ValueError:
        pass
    return out


def default_probe(probe_url, probe_gpu, gpu_index):
    data = {}
    if probe_url:
        data.update(probe_http_endpoint(probe_url))
    if probe_gpu:
        data.update(probe_nvidia_smi(gpu_index))
    return data


def _strip_probe_config(spec):
    return {k: v for k, v in spec.items() if k not in INTERNAL_CONFIG_KEYS}


def merge_telemetry(spec, live, last_tps=None):
    """Merge live probed telemetry with static fallback config, tagging throughput provenance."""
    out = _strip_probe_config(spec)
    has_configured_tps = any(
        type(spec.get(k)) in (int, float) and spec[k] > 0 for k in ("decode_tps", "prefill_tps")
    )
    if not live:
        out["tps_source"] = "configured" if has_configured_tps else "unavailable"
        return out
    # Fill static-preferred descriptors only if unset in config.
    for key in ("model", "quant", "engine", "gpu"):
        if not out.get(key) and live.get(key):
            out[key] = live[key]
    # Live dynamic readings override static defaults when present.
    for key in ("vram_used_gb", "vram_total_gb", "context_tokens", "slots_busy", "slots_total", "runtime_status"):
        if key in live and live[key] is not None:
            out[key] = live[key]

    live_measured = {
        k: live[k] for k in ("decode_tps", "prefill_tps")
        if type(live.get(k)) in (int, float) and live[k] > 0
    }
    cached_measured = {
        k: last_tps[k] for k in ("decode_tps", "prefill_tps")
        if last_tps and type(last_tps.get(k)) in (int, float) and last_tps[k] > 0
    } if live.get("runtime_status") != "offline" else {}
    measured = live_measured or cached_measured

    if measured:
        out.pop("decode_tps", None)
        out.pop("prefill_tps", None)
        out.update(measured)
        out["tps_source"] = "measured"
    elif has_configured_tps:
        out["tps_source"] = "configured"
    else:
        out.pop("decode_tps", None)
        out.pop("prefill_tps", None)
        out["tps_source"] = "unavailable"
    return out


class LocalPoolCache:
    """Non-blocking, single-flight per-endpoint TTL cache for local pool telemetry."""

    def __init__(self, *, prober=None, clock=time.monotonic, max_stale=MAX_STALE_SECONDS,
                 tps_max_age=DEFAULT_TPS_MAX_AGE_SECONDS, warn_interval=WARN_INTERVAL_SECONDS):
        self.prober = default_probe if prober is None else prober
        self.clock = clock
        self.max_stale = max_stale
        self.tps_max_age = tps_max_age
        self.warn_interval = warn_interval
        self._lock = threading.Lock()
        self._entries = {}
        self._closed = False

    def _probe_key(self, spec):
        return (spec.get("probe_url"), bool(spec.get("probe_gpu", True)), int(spec.get("gpu_index", 0)))

    def _entry(self, key):
        entry = self._entries.get(key)
        if entry is None:
            entry = {
                "live": None, "sampled_at": None,
                "last_tps": {}, "tps_sampled_at": None, "tps_model": None,
                "inflight": False, "thread": None, "last_warn": None,
            }
            self._entries[key] = entry
        return entry

    def _warn(self, entry, exc):
        now = self.clock()
        with self._lock:
            if entry["last_warn"] is not None and now - entry["last_warn"] < self.warn_interval:
                return
            entry["last_warn"] = now
        log.warning("local_pool probe failed; continuing with fallback: %s", exc)

    def _run_probe(self, key, entry):
        probe_url, probe_gpu, gpu_index = key
        try:
            raw = self.prober(probe_url, probe_gpu, gpu_index)
            if not isinstance(raw, dict):
                raise TypeError(f"local_pool prober returned {type(raw).__name__}, expected dict")
        except Exception as exc:
            self._warn(entry, exc)
            return
        now = self.clock()
        with self._lock:
            if self._closed:
                return
            new_model = raw.get("model")
            offline = raw.get("runtime_status") == "offline"
            if offline or (new_model and entry["tps_model"] and new_model != entry["tps_model"]):
                entry["last_tps"] = {}
                entry["tps_sampled_at"] = None
                entry["tps_model"] = None
            fresh_tps = {}
            for tps_key in ("decode_tps", "prefill_tps"):
                val = raw.get(tps_key)
                if type(val) in (int, float) and math.isfinite(val) and val > 0:
                    fresh_tps[tps_key] = round(float(val), 1)
            if fresh_tps and not offline:
                entry["last_tps"] = fresh_tps
                entry["tps_sampled_at"] = now
                entry["tps_model"] = new_model
            entry["live"] = dict(raw)
            entry["sampled_at"] = now
            entry["last_warn"] = None

    def _start_refresh(self, key, entry):
        with self._lock:
            if self._closed or entry["inflight"]:
                return False
            entry["inflight"] = True

            def worker():
                try:
                    self._run_probe(key, entry)
                finally:
                    with self._lock:
                        entry["inflight"] = False
                        entry["thread"] = None

            thread = threading.Thread(target=worker, name="legatus-local-pool", daemon=True)
            entry["thread"] = thread
            try:
                thread.start()
            except BaseException:
                entry["inflight"] = False
                entry["thread"] = None
                raise
            return True

    def last_sampled_at(self, spec):
        """Return monotonic timestamp of the last completed live probe for spec, or None."""
        if not spec:
            return None
        key = self._probe_key(spec)
        with self._lock:
            entry = self._entries.get(key)
            return entry["sampled_at"] if entry is not None else None

    def get(self, spec, *, refresh=True, force_refresh=False):
        """Return merged local_pool telemetry immediately; trigger background refresh if due."""
        if not spec:
            return None
        probe_url = spec.get("probe_url")
        probe_gpu = bool(spec.get("probe_gpu", True))
        if not probe_url and not probe_gpu:
            return merge_telemetry(spec, None, None)
        key = self._probe_key(spec)
        ttl = float(spec.get("ttl_seconds", DEFAULT_TTL_SECONDS))
        effective_max_stale = max(self.max_stale, ttl * 2.0)
        effective_tps_max_age = max(self.tps_max_age, ttl)
        now = self.clock()
        need_refresh = False
        live = None
        last_tps = None
        with self._lock:
            entry = self._entry(key)
            if entry["live"] is not None and entry["sampled_at"] is not None:
                age = now - entry["sampled_at"]
                if age <= effective_max_stale:
                    live = dict(entry["live"])
                    tps_age = (now - entry["tps_sampled_at"]) if entry["tps_sampled_at"] is not None else None
                    same_model = (
                        not live.get("model") or not entry["tps_model"]
                        or live.get("model") == entry["tps_model"]
                    )
                    tps_valid = (
                        tps_age is not None and tps_age <= effective_tps_max_age
                        and live.get("runtime_status") != "offline" and same_model
                    )
                    if tps_valid:
                        if entry["last_tps"]:
                            last_tps = dict(entry["last_tps"])
                    else:
                        live.pop("decode_tps", None)
                        live.pop("prefill_tps", None)
                need_refresh = refresh and not self._closed and (force_refresh or age >= ttl)
            else:
                need_refresh = refresh and not self._closed
        if need_refresh:
            self._start_refresh(key, entry)
        return merge_telemetry(spec, live, last_tps)

    def wait(self, timeout=5):
        with self._lock:
            threads = [e["thread"] for e in self._entries.values() if e["thread"] is not None]
        for thread in threads:
            thread.join(timeout)
        return all(not t.is_alive() for t in threads)

    def close(self):
        with self._lock:
            self._closed = True


SHARED_LOCAL_POOL_CACHE = LocalPoolCache()


def attach(payload, spec, cache=SHARED_LOCAL_POOL_CACHE, *, refresh=True):
    """Return payload with local_pool telemetry attached when configured."""
    if not spec or "local_pool" in payload:
        return payload
    effective_spec = spec
    if spec.get("_auto_key") and isinstance(payload.get("host"), str) and payload["host"].strip():
        effective_spec = {**spec, "key": _derive_stable_key(spec, host=payload["host"])}
    info = cache.get(effective_spec, refresh=refresh)
    if not info:
        return payload
    return {**payload, "local_pool": info}
