"""Read-only, allowlisted host.json configuration snapshot builder for Legatus check-ins."""
import copy
import hashlib
import json
import re
import time

from . import config, models, policy, versions

FORMAT_VERSION = 1
MAX_SNAPSHOT_BYTES = 4096

VALID_SOURCES = frozenset({"session", "host", "provider", "default"})
VALID_POLICIES = frozenset({"deny_all", "read_only", "workspace_write", "allow_all", "full_access"})
VALID_GUEST_POLICIES = frozenset({"deny_all", "read_only", "workspace_write", "allow_all"})
VALID_PROVIDER_KINDS = frozenset({"acp", "codex", "claude", "openai_local"})
VALID_GUEST_BACKENDS = frozenset({"claude", "openai_local", "none"})
VALID_RESTART_MODES = frozenset({"service", "stage_only"})
VALID_EFFORTS = frozenset(models.EFFORTS)

RECOGNIZED_PROVIDERS = frozenset({
    "anthropic", "openai", "google", "xai", "moonshot", "deepseek", "qwen", "meta",
    "local", "mistral", "cohere", "groq", "together", "fireworks", "openrouter",
    "ollama", "lmstudio", "vllm", "mlx",
})

RECOGNIZED_COMMAND_BASENAMES = frozenset({
    "claude", "codex", "agy", "antigravity", "gemini", "grok", "kimi", "kimi-code",
    "qwen", "qwen-code", "deepseek-harness-acp", "deepseek-harness", "dsh",
    "opencode", "goose", "aider", "node", "bun", "deno", "npx",
    "python", "python3", "py", "uv", "uvx",
})

_RECOGNIZED_MODEL_ALIASES = frozenset({
    "opus", "sonnet", "haiku", "fable", "mythos", "default", "auto", "neon", "hydrogen",
    "kimi-for-coding", "command-r", "command-r-plus", "command-a",
})
_MODEL_FAMILY_WITH_VERSION_RE = re.compile(
    r"^(?:o[134]|(?:qwen|llama|gemma|phi|glm|gpt|grok)\d{1,2}(?:\.\d{1,2})?)$",
    re.ASCII,
)
_MODEL_FAMILY_RE = re.compile(
    r"^(?:claude|gpt|codex|gemini|grok|kimi|moonshot|deepseek|qwen|llama|"
    r"mistral|mixtral|gemma|phi|glm|minimax|command|neon|hydrogen)$",
    re.ASCII,
)
_MODEL_NUMERIC_TOKEN_RE = re.compile(
    r"^(?:\d{1,2}(?:\.\d{1,2}){0,2}|20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"20\d{2}|(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|(?:2[3-9]|3\d)(?:0[1-9]|1[0-2])|"
    r"4o|(?:v|k|r|m)\d{1,2}(?:\.\d{1,2})?|(?:\d{1,2}x)?\d{1,3}(?:\.\d)?b|"
    r"a\d{1,3}(?:\.\d)?b|(?:\d{1,3}k|1m|2m))$",
    re.ASCII,
)
_RECOGNIZED_MODEL_VARIANTS = frozenset({
    "opus", "sonnet", "haiku", "fable", "mythos", "codex", "mini", "nano", "lite", "flash",
    "pro", "turbo", "max", "ultra", "plus", "oss", "spark", "sol", "astra", "neon", "hydrogen",
    "build", "fast", "code", "coder", "coding", "chat", "instruct", "reasoner", "reasoning",
    "thinking", "think", "preview", "latest", "exp", "experimental", "minimal", "low", "medium",
    "high", "xhigh", "large", "small", "tiny", "base", "air", "next", "it", "pt", "vl", "omni",
    "vision", "audio", "realtime", "search", "transcribe", "tts", "image", "distill", "scout",
    "maverick", "nemo", "saba", "fp8", "fp16", "bf16", "int4", "int8", "awq", "gptq", "nvfp4",
    "mxfp4",
})


def _strict_bool(value, default=False):
    return value if type(value) is bool else default


def _bounded_int(value, lo, hi, default=None):
    if type(value) is int and lo <= value <= hi:
        return value
    return default


def _min_int(value, lo, default=None):
    if type(value) is int and value >= lo:
        return value
    return default


def _clean_source(value, *, allowed=VALID_SOURCES):
    return value if value in allowed else "default"


def sanitize_provider(cfg):
    raw = cfg.get("lyra_provider")
    if not isinstance(raw, str) or not raw.strip():
        prov_key = cfg.get("provider")
        raw = config.DEFAULT_LYRA_PROVIDERS.get(prov_key, prov_key)
    if not isinstance(raw, str) or not raw.strip():
        return "Unknown"
    norm = raw.strip().lower()
    if norm in RECOGNIZED_PROVIDERS:
        return norm
    return "Custom"


def sanitize_provider_kind(value):
    return value if value in VALID_PROVIDER_KINDS else "Unknown"


def sanitize_command_basename(argv, provider_kind):
    if provider_kind == "openai_local" or not isinstance(argv, (list, tuple)) or not argv:
        return None
    first = argv[0]
    if not isinstance(first, str) or not first.strip():
        return "Custom"
    base = first.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if (not base or base in (".", "..") or not base.isascii() or not base.isprintable()
            or "/" in base or "\\" in base or "@" in base or ".." in base
            or any(ch.isspace() for ch in base)):
        return "Custom"
    stem = re.sub(r"\.(?:exe|cmd|bat)$", "", base.lower())
    if stem in RECOGNIZED_COMMAND_BASENAMES:
        return stem
    if re.fullmatch(r"python3\.\d{1,2}", stem):
        return "python3"
    if re.fullmatch(r"python2\.\d{1,2}", stem):
        return "python"
    return "Custom"


def sanitize_model(value):
    if not isinstance(value, str) or not value.strip():
        return "Unknown"
    cleaned = value.strip()
    if (len(cleaned) > 64 or not cleaned.isascii() or not cleaned.isprintable()
            or "/" in cleaned or "\\" in cleaned or "@" in cleaned or ":" in cleaned
            or ".." in cleaned or any(ch.isspace() for ch in cleaned)):
        return "Custom"
    lower = cleaned.lower()
    if lower in _RECOGNIZED_MODEL_ALIASES:
        return cleaned
    tokens = re.split(r"[-_]", lower)
    if not tokens or len(tokens) > 8 or any(not tok for tok in tokens):
        return "Custom"
    head, tail = tokens[0], tokens[1:]
    if not (_MODEL_FAMILY_WITH_VERSION_RE.fullmatch(head) or (_MODEL_FAMILY_RE.fullmatch(head) and tail)):
        return "Custom"
    if all(tok in _RECOGNIZED_MODEL_VARIANTS or _MODEL_NUMERIC_TOKEN_RE.fullmatch(tok) for tok in tail):
        return cleaned
    return "Custom"


def sanitize_effort(value):
    canon = models._canonical_effort(value)
    return canon if canon in VALID_EFFORTS else None


def sanitize_cli_version(value):
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if (not stripped or stripped.lower() == "unknown" or len(stripped) > 48
            or not stripped.isascii() or not stripped.isprintable()
            or "/" in stripped or "\\" in stripped or "@" in stripped
            or any(ch.isspace() for ch in stripped)):
        return None
    if stripped == "openai-local-1":
        return stripped
    return stripped if versions.TOKEN.fullmatch(stripped) else None


def sanitize_full_access_senders(value):
    if not isinstance(value, (list, tuple, set)):
        return ["owner"]
    picked = [kind for kind in ("owner", "agent") if kind in value]
    return picked or ["owner"]


def _sanitize_host_shared(raw, cfg):
    if not isinstance(raw, dict):
        raw = {
            "permission_policy": cfg.get("permission_policy", "read_only"),
            "teammate_policy": cfg.get("teammate_policy", "allow_all"),
            "guest_policy": cfg.get("guest_policy", "deny_all"),
            "teammate_unrestricted": bool(cfg.get("teammate_unrestricted", False)),
            "full_access_senders": sanitize_full_access_senders(cfg.get("full_access_senders")),
            "auto_upgrade_enabled": False,
            "restart_mode": "service",
            "max_turn_seconds": cfg.get("max_turn_seconds"),
            "guardrail_enabled": cfg.get("guardrails") if type(cfg.get("guardrails")) is bool else None,
            "drain_seconds": cfg.get("drain_seconds", config.DEFAULT_DRAIN_SECONDS),
            "compact_timeout_seconds": cfg.get("compact_timeout_seconds", 300),
            "auto_compact_min_turns": cfg.get("auto_compact_min_turns"),
            "watchdog_triage": cfg.get("watchdog_triage"),
            "watchdog_triage_seconds": cfg.get("watchdog_triage_seconds"),
            "watchdog_triage_timeout_seconds": cfg.get("watchdog_triage_timeout_seconds"),
            "watchdog_silence": bool(cfg.get("watchdog_silence", True)),
            "watchdog_silence_alert_seconds": cfg.get("watchdog_silence_alert_seconds", 900),
            "watchdog_silence_cancel_seconds": cfg.get("watchdog_silence_cancel_seconds", 1800),
            "coalesce_limit": cfg.get("coalesce_limit"),
            "report_local_activity": cfg.get("report_local_activity"),
            "workspaces_count": 1 if cfg.get("workspace") is not None else 0,
        }
    p_pol = raw.get("permission_policy")
    t_pol = raw.get("teammate_policy")
    g_pol = raw.get("guest_policy")
    r_mode = raw.get("restart_mode")
    return {
        "permission_policy": p_pol if p_pol in VALID_POLICIES else "read_only",
        "teammate_policy": t_pol if t_pol in VALID_POLICIES else "allow_all",
        "guest_policy": g_pol if g_pol in VALID_GUEST_POLICIES else "deny_all",
        "teammate_unrestricted": _strict_bool(raw.get("teammate_unrestricted"), False),
        "full_access_senders": sanitize_full_access_senders(raw.get("full_access_senders")),
        "auto_upgrade_enabled": _strict_bool(raw.get("auto_upgrade_enabled"), False),
        "restart_mode": r_mode if r_mode in VALID_RESTART_MODES else "service",
        "max_turn_seconds": _min_int(raw.get("max_turn_seconds"), 60),
        "guardrail_enabled": raw.get("guardrail_enabled") if type(raw.get("guardrail_enabled")) is bool else None,
        "drain_seconds": _min_int(raw.get("drain_seconds"), 0, config.DEFAULT_DRAIN_SECONDS),
        "compact_timeout_seconds": _min_int(raw.get("compact_timeout_seconds"), 1, 300),
        "auto_compact_min_turns": _min_int(raw.get("auto_compact_min_turns"), 0),
        "watchdog_triage": raw.get("watchdog_triage") if type(raw.get("watchdog_triage")) is bool else None,
        "watchdog_triage_seconds": _min_int(raw.get("watchdog_triage_seconds"), 60),
        "watchdog_triage_timeout_seconds": _bounded_int(raw.get("watchdog_triage_timeout_seconds"), 15, 300),
        "watchdog_silence": _strict_bool(raw.get("watchdog_silence"), True),
        "watchdog_silence_alert_seconds": _bounded_int(raw.get("watchdog_silence_alert_seconds"), 60, 86400),
        "watchdog_silence_cancel_seconds": _bounded_int(raw.get("watchdog_silence_cancel_seconds"), 60, 86400),
        "coalesce_limit": _bounded_int(raw.get("coalesce_limit"), 1, 10),
        "report_local_activity": raw.get("report_local_activity") if type(raw.get("report_local_activity")) is bool else None,
        "workspaces_count": _bounded_int(raw.get("workspaces_count"), 0, 1000, 0),
    }


def canonical_bytes(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


def short_fingerprint(data):
    return hashlib.sha256(canonical_bytes(data)).hexdigest()[:8]


def workspace_guard_counts(adapter):
    """Return (protected_dirs_count, allowed_read_roots_count) without exposing paths."""
    if adapter is None:
        return (0, 0)
    from .claude import ClaudeSession
    from .openai_local import OpenAILocalSession

    if isinstance(adapter, ClaudeSession):
        if getattr(adapter, "host_mode", False):
            try:
                pdirs = adapter._host_protected_dirs()
            except (OSError, RuntimeError, ValueError):
                pdirs = ()
            try:
                rroots = adapter._host_allowed_read_roots()
            except (OSError, RuntimeError, ValueError):
                rroots = ()
            return (len({str(p) for p in pdirs if p is not None}), len({str(p) for p in rroots if p is not None}))
        pdirs = list(getattr(adapter, "protected_dirs", ()) or ())
        try:
            pdirs.extend(adapter._effective_state_protected_dirs())
        except (OSError, RuntimeError, ValueError):
            pass
        return (len({str(p) for p in pdirs if p is not None}), 0)
    if isinstance(adapter, OpenAILocalSession):
        try:
            pdirs = adapter._protected_dirs()
        except (OSError, RuntimeError, ValueError):
            pdirs = ()
        return (len({str(p) for p in pdirs if p is not None}), 0)
    return (0, 0)


class HostConfigTracker:
    """Caches static sanitized host.json projections and refreshes dynamic observations."""

    def __init__(self, cfg):
        meta = cfg.get("_host_config_meta")
        meta = meta if isinstance(meta, dict) else {}
        sources = meta.get("policy_sources")
        sources = sources if isinstance(sources, dict) else {}

        kind = sanitize_provider_kind(cfg.get("kind"))
        p_pol = cfg.get("permission_policy", "read_only")
        t_pol = cfg.get("teammate_policy", "allow_all")
        g_pol = cfg.get("guest_policy", "deny_all")
        restart_mode = meta.get("restart_mode", "service")
        loaded_at = meta.get("loaded_at")
        self.loaded_at = int(loaded_at) if type(loaded_at) is int and loaded_at >= 0 else int(time.time())
        self._config_file = meta.get("config_file")
        self._config_stat = meta.get("config_stat")

        self._static_policies = {
            "permission_policy": {
                "value": p_pol if p_pol in VALID_POLICIES else "read_only",
                "source": _clean_source(sources.get("permission_policy")),
            },
            "teammate_policy": {
                "value": t_pol if t_pol in VALID_POLICIES else "allow_all",
                "source": _clean_source(sources.get("teammate_policy")),
            },
            "guest_policy": {
                "value": g_pol if g_pol in VALID_GUEST_POLICIES else "deny_all",
                "source": _clean_source(sources.get("guest_policy"), allowed=frozenset({"host", "default"})),
            },
            "allow_bypass": {
                "value": _strict_bool(cfg.get("allow_bypass"), False),
                "source": _clean_source(sources.get("allow_bypass")),
            },
            "teammate_unrestricted": {
                "value": _strict_bool(cfg.get("teammate_unrestricted"), False),
                "source": _clean_source(sources.get("teammate_unrestricted")),
            },
            "shell_tool": {
                "value": _strict_bool(cfg.get("shell_tool"), True) if kind == "openai_local" else None,
                "source": _clean_source(sources.get("shell_tool")) if kind == "openai_local" else "default",
            },
            "full_access_senders": {
                "value": sanitize_full_access_senders(cfg.get("full_access_senders")),
                "source": _clean_source(sources.get("full_access_senders")),
            },
        }
        self._effective_permissions = {
            sender_kind: policy.turn_policy(cfg, sender_kind)
            for sender_kind in ("owner", "agent", "system", "guest")
        }
        self._static_runtime = {
            "provider": sanitize_provider(cfg),
            "provider_kind": kind,
            "command_basename": sanitize_command_basename(cfg.get("argv"), kind),
        }
        self._static_operations = {
            "auto_upgrade_enabled": _strict_bool(meta.get("auto_upgrade_enabled"), False),
            "restart_mode": restart_mode if restart_mode in VALID_RESTART_MODES else "service",
            "max_turn_seconds": _min_int(cfg.get("max_turn_seconds"), 60),
            "request_timeout_seconds": _bounded_int(cfg.get("request_timeout_seconds"), 30, 1800),
            "guardrail_enabled": _strict_bool(cfg.get("guardrails"), False),
        }
        self._static_workspace = {
            "configured": cfg.get("workspace") is not None,
            "shared": _strict_bool(meta.get("workspace_shared"), _strict_bool(cfg.get("shared_workspace"), False)),
        }
        self._host_shared = _sanitize_host_shared(meta.get("host_shared_config"), cfg)
        self.host_fingerprint = short_fingerprint(self._host_shared)

    def changed_since_load(self):
        if self._config_file is None or self._config_stat is None:
            return False
        current = config.stat_host_file(self._config_file)
        if current is None:
            return True
        return current != self._config_stat

    def build(
        self,
        *,
        attached=False,
        model=None,
        effort=None,
        cli_version=None,
        auto_compact_pct=None,
        guest_turns=False,
        guest_backend="none",
        guest_widget_actions=False,
        guest_quarantined=False,
        enforces_read_permission=False,
        protected_dirs_count=0,
        allowed_read_roots_count=0,
    ):
        backend = guest_backend if guest_backend in VALID_GUEST_BACKENDS else "none"
        snapshot = {
            "format_version": FORMAT_VERSION,
            "loaded_at": self.loaded_at,
            "changed_since_load": self.changed_since_load(),
            "policies": copy.deepcopy(self._static_policies),
            "effective_permissions": dict(self._effective_permissions),
            "guest_isolation": {
                "guest_turns": _strict_bool(guest_turns, False),
                "guest_tool_mode": "none",
                "guest_backend": backend,
                "guest_widget_actions": _strict_bool(guest_widget_actions, False),
                "guest_quarantined": _strict_bool(guest_quarantined, False),
                "enforces_read_permission": _strict_bool(enforces_read_permission, False),
            },
            "runtime": {
                **self._static_runtime,
                "cli_version": sanitize_cli_version(cli_version),
                "model": sanitize_model(model),
                "effort": sanitize_effort(effort),
                "attached": _strict_bool(attached, False),
            },
            "operations": {
                **self._static_operations,
                "auto_compact_pct": _bounded_int(auto_compact_pct, 50, 95),
            },
            "workspace": {
                **self._static_workspace,
                "protected_dirs_count": max(0, int(protected_dirs_count)) if type(protected_dirs_count) is int else 0,
                "allowed_read_roots_count": max(0, int(allowed_read_roots_count)) if type(allowed_read_roots_count) is int else 0,
            },
            "host_shared": copy.deepcopy(self._host_shared),
        }
        fp = short_fingerprint(snapshot)
        snapshot["fingerprint"] = fp
        snapshot["host_fingerprint"] = self.host_fingerprint
        if len(canonical_bytes(snapshot)) > MAX_SNAPSHOT_BYTES:
            raise ValueError("host_config snapshot exceeds 4096 bytes")
        return snapshot, fp, self.host_fingerprint
