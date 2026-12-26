"""Claude Code CLI stdio NDJSON (stream-json + control_request) adapter."""
import asyncio
from collections import deque
import json
import logging
import math
import os
from pathlib import Path, PureWindowsPath
import re
import signal
import stat
import subprocess
import sys
import threading
import time

try:
    import pwd
except ImportError:  # Windows has no Unix passwd database.
    pwd = None

from . import attachments, config, policy as policy_mod
from .connector import model_adapter
from .events import DEFAULT_SHOW_PROGRAM_NAMES, ThoughtHeadline, cancel_reply, normalize
from .guardrails import PROVIDER_STEP, ActiveTools, calibrated_context_pct
from .jsonrpc import MAX_LINE, RpcError, TransportError
from .models import ModelChoices
from .policy import permission_choice
from .quota import (
    CLAUDE_MIN_INTERVAL,
    ClaudeUsageCoordinator,
    ClaudeWindowEntry,
    MAX_AGE,
    Sample,
    anthropic_identity,
    parse_iso_epoch_seconds,
)
from .versions import Incompatible
from .verification import (
    MAX_ERROR_TEXT_CHARS,
    VERIFICATION_ERROR_KIND,
    detect_provider_error_verification,
    extract_error_text,
)


PROTOCOL = "claude-stream-json"
ALLOWED_SUBSCRIPTION_TYPES = frozenset({"pro", "max"})
LYRA_QUESTIONS_DENIAL = (
    "Interactive tool is disabled in this session; send a Lyra lyra-questions card to ask the user instead."
)
DENIED_BY_POLICY = "denied by host policy"
STARTUP_STDERR_LIMIT = 16 * 1024
AUTH_STATUS_LIMIT = 64 * 1024
RESUME_REJECT_RE = re.compile(
    r"(?i)(?:session.{0,40}(?:not found|missing|unknown|invalid|expired|does not exist)"
    r"|no conversation found|invalid session|unknown session|expired session)"
)
DISALLOWED_SETTINGS_TOP_KEYS = frozenset({
    "hooks",
    "permissions",
    "apikeyhelper",
    "awsauthrefresh",
    "awscredentialexport",
    "otelheadershelper",
    "env",
    "enabledplugins",
    "extraknownmarketplaces",
    "mcpservers",
    "enableallprojectmcpservers",
    "enabledmcpjsonservers",
    "statusline",
    "filesuggestion",
})
DISALLOWED_KEY_SUBSTRINGS = ("auth", "credential", "token", "key")
DISALLOWED_KEY_SUFFIXES = ("helper", "command")
TOOL_MAP = {
    "Read": "read",
    "Glob": "read",
    "Grep": "read",
    "NotebookRead": "read",
    "Skill": "think",
    "Task": "think",
    "Agent": "think",
    "TodoWrite": "think",
    "ToolSearch": "think",
    "Edit": "edit",
    "Write": "edit",
    "MultiEdit": "edit",
    "NotebookEdit": "edit",
    "Bash": "execute",
    "WebSearch": "search",
    "WebFetch": "fetch",
}
HOST_DISALLOWED_SETTINGS_KEYS = frozenset({
    "apikeyhelper",
    "awsauthrefresh",
    "awscredentialexport",
    "otelheadershelper",
    "env",
})
HOST_DISALLOWED_KEY_SUBSTRINGS = ("credential", "token")
PERMISSION_OPTIONS = (
    {"kind": "allow_once", "optionId": "allow"},
    {"kind": "reject_once", "optionId": "deny"},
)
RATE_LIMIT_LABELS = {
    "five_hour": "5-hour window",
    "5h": "5-hour window",
    "session": "5-hour window",
    "seven_day": "Weekly window",
    "weekly": "Weekly window",
    "7d": "Weekly window",
    "overage": "Overage",
}
IGNORED_IN_BAND_RATE_LIMIT_TYPES = frozenset({
    "seven_day_opus",
    "seven_day_sonnet",
    "seven_day_oauth_apps",
    "seven_day_cowork",
})
CLAUDE_USAGE_WINDOWS = (("five_hour", "5-hour window"), ("seven_day", "Weekly window"))
# Task #264: models with a long-context price tier and the per-request prompt size above which it applies.
LONG_CONTEXT_THRESHOLDS = {"claude-haiku-5-5": 100000}
CALL_USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
MODEL_USAGE_KEYS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")


def _counts(values):
    return all(type(n) is int and 0 <= n <= 10 ** 10 for n in values)


def _model_delta(now, prev):
    if prev is None or not _counts(prev):
        return None
    delta = tuple(n - p for n, p in zip(now, prev))
    return delta if _counts(delta) else None


def _billing_model(value):
    return isinstance(value, str) and value.strip() and value not in ("default", "Default (recommended)")


def _call_rows(calls, partial=None):
    """Group by the response model and per-request price tier, keeping unmeasured output null."""
    buckets = {}
    for call in calls:
        model = call["model"]
        base = re.sub(r"-\d{8}$", "", re.sub(r"\[[^\]]*\]$", "", model.lower()))
        limit = LONG_CONTEXT_THRESHOLDS.get(base)
        prompt = sum(call.get(k, 0) for k in CALL_USAGE_KEYS[:3])
        key = model, limit is not None and prompt > limit
        buckets.setdefault(key, []).append(call)

    rows = []
    for (model, lc), group in buckets.items():
        def total(key):
            values = [call[key] for call in group if key in call]
            return sum(values) if values else None

        if partial is not None and any("output_tokens" not in call for call in group):
            partial.add((model, lc))
        rows.append(dict(model=model, long_context=lc, input_tokens=total("input_tokens"),
                         cache_read_tokens=total("cache_read_input_tokens"),
                         cache_write_tokens=total("cache_creation_input_tokens"),
                         output_tokens=total("output_tokens"), thinking_tokens=None, cost_usd=None, cost_verified=False))

    return rows


def billing_rows(calls, result=None, seen=None, *, provider="anthropic", resumed=False, partial=None):
    """Use measured calls first. A result may complete a matching bucket, never add to it."""
    result = result if isinstance(result, dict) else {}
    reported = result.get("modelUsage")
    reported = reported if isinstance(reported, dict) else {}
    partial = set() if partial is None else partial
    rows = _call_rows(calls.values(), partial)
    # result.usage is turn-wide. Do not distribute it across models or price tiers.
    usage = result.get("usage")
    if isinstance(usage, dict) and len(rows) <= 1:
        model = rows[0]["model"] if rows else result.get("model")
        if not _billing_model(model) and len(reported) == 1:
            model = next(iter(reported))
        counted = {m for m, item in reported.items() if isinstance(item, dict) and any(k in item for k in MODEL_USAGE_KEYS)}
        if (_billing_model(model) and not counted - {model}
                and _counts([usage.get("input_tokens"), usage.get("output_tokens")])):
            if not rows:
                measured = {k: usage[k] for k in CALL_USAGE_KEYS if _counts([usage.get(k)])}
                rows = _call_rows([dict(measured, model=model)])
            else:
                r = rows[0]
                if all((r[k] or 0) == usage.get(src, 0) for k, src in zip(
                        ("input_tokens", "cache_read_tokens", "cache_write_tokens"), CALL_USAGE_KEYS[:3])):
                    if usage["output_tokens"] >= (r["output_tokens"] or 0):
                        r["output_tokens"] = usage["output_tokens"]
                        partial.discard((model, r["long_context"]))

    # Some processes return lifetime modelUsage counters, others return this operation.
    # Resolve the reading against prompt counts, not output (which may still be a stub).
    by_model = {}
    for r in rows:
        by_model.setdefault(r["model"], []).append(r)
    seen = {} if seen is None else seen
    extras = []
    observed = set()
    has_response_model = bool(set(by_model).intersection(reported))
    for model, entry in reported.items():
        if not _billing_model(model) or not isinstance(entry, dict):
            continue
        now = tuple(entry.get(k) for k in MODEL_USAGE_KEYS)
        if not _counts(now):
            continue
        observed.add(model)
        known = model in seen
        prev = seen.get(model)
        seen[model] = {k: entry.get(k) for k in MODEL_USAGE_KEYS + ("costUSD",)}
        delta = _model_delta(now, tuple(prev.get(k) for k in MODEL_USAGE_KEYS) if prev else None)
        mine = by_model.get(model, [])
        if not mine:
            # A background-only model can have no assistant frames. A resumed process's
            # first total is a baseline. Do not relabel an unmatched response model.
            counts = delta if known else (None if resumed else now)
            if counts and any(counts) and (not rows or has_response_model):
                inp, out, read, write = counts
                extras.append(dict(model=model, input_tokens=inp, output_tokens=out,
                                   cache_read_input_tokens=read, cache_creation_input_tokens=write))
            continue
        if len(mine) != 1:
            continue
        r = mine[0]
        want = (r["input_tokens"], r["cache_read_tokens"] or 0, r["cache_write_tokens"] or 0)
        def matches(t):
            return t and (t[0], t[2], t[3]) == want and t[1] >= (r["output_tokens"] or 0)
        if matches(delta):
            cost = entry.get("costUSD")
            if type(cost) in (int, float) and type(prev.get("costUSD")) in (int, float):
                cost -= prev["costUSD"]
            else:
                cost = None
            r["output_tokens"] = delta[1]
        elif matches(now) and (delta is None or any(delta)):
            cost = entry.get("costUSD")
            r["output_tokens"] = now[1]
        else:
            continue
        partial.discard((model, r["long_context"]))
        if provider == "anthropic" and type(cost) in (int, float) and math.isfinite(cost) and cost >= 0:
            r["cost_usd"] = round(float(cost), 9)
    # A billed call with no matching aggregate breaks the counter chain.
    # The next model-only snapshot must not bill the call a second time.
    for model in by_model.keys() - observed:
        seen[model] = None
    rows.extend(_call_rows(extras))
    return [r for r in rows if any(r[k] for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"))]


USAGE_POLL_TIMEOUT = 10
UNSUPPORTED_CONTROL_RE = re.compile(
    r"(?i)(?:(?:unknown|unsupported|unrecognized|not\s+implemented|not\s+supported)\s+"
    r"(?:(?:control|request)[_\s]+)*(?:subtype|request|command|method|get_usage)"
    r"|(?:subtype|method|command|control|get_usage)\s+(?:is\s+)?(?:unsupported|not\s+supported|not\s+implemented|unrecognized|unknown)"
    r"|^unsupported(?::|$))"
)
_UNSET = object()


def _finite_float(value):
    if type(value) not in (int, float):
        return None
    try:
        num = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def parse_claude_usage(payload, *, wall_now=None):
    """Fail-closed allow-list parser for get_usage v1 main windows (5-hour + Weekly)."""
    if not isinstance(payload, dict) or payload.get("rate_limits_available") is not True:
        return None
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return None
    now = time.time() if wall_now is None else wall_now
    parsed = []
    for key, canonical in CLAUDE_USAGE_WINDOWS:
        if key not in limits or limits[key] is None:
            continue
        win = limits[key]
        if not isinstance(win, dict):
            return None
        if "utilization_precise" in win and win["utilization_precise"] is not None:
            raw_util = win["utilization_precise"]
        elif "utilization" in win:
            raw_util = win["utilization"]
        else:
            return None
        pct = _finite_float(raw_util)
        if pct is None or not 0.0 <= pct <= 100.0:
            return None
        used = round(pct, 1)
        row = {"name": canonical, "used_pct": used, "remaining_pct": round(100.0 - used, 1)}
        reset_ts = None
        if "resets_at" in win and win["resets_at"] is not None:
            parsed_ts = parse_iso_epoch_seconds(win["resets_at"])
            if parsed_ts is None:
                return None
            try:
                reset_ts = int(parsed_ts)
            except (OverflowError, TypeError, ValueError):
                return None
            if reset_ts <= now:
                continue
            row["resets_at"] = str(reset_ts)
        parsed.append((canonical, row, reset_ts))
    return parsed or None


class ClaudeControlError(RpcError):
    """Sanitized control_response error; never exposes raw CLI text."""

    def __init__(self, *, resume_rejected=False, unsupported=False):
        self.resume_rejected = bool(resume_rejected)
        self.unsupported = bool(unsupported)
        super().__init__("control_error")


class _UsageLease:
    """Per-poll dedup token so cancelled tasks cannot release a newer poll's lease."""

    def __init__(self, conn):
        self.conn = conn

    @property
    def closed(self):
        return self.conn.closed


def _contains_disallowed_key(value, *, top_level=False):
    if isinstance(value, dict):
        for raw_key, child in value.items():
            if not isinstance(raw_key, str):
                return True
            lower = raw_key.lower()
            if top_level and lower in DISALLOWED_SETTINGS_TOP_KEYS:
                return True
            if lower.endswith(DISALLOWED_KEY_SUFFIXES) or any(part in lower for part in DISALLOWED_KEY_SUBSTRINGS):
                return True
            if _contains_disallowed_key(child, top_level=False):
                return True
    elif isinstance(value, list):
        for item in value:
            if _contains_disallowed_key(item, top_level=False):
                return True
    return False


def _api_settings_env(data):
    """Extract the only settings env allowed in key mode. Errors must never echo its values."""
    env = data.pop("env", {})
    if not isinstance(env, dict) or any(
        not config.claude_api_variable(k) or not isinstance(v, str) or "\x00" in v
        for k, v in env.items()
    ):
        raise Incompatible("claude_settings")
    if "ANTHROPIC_BASE_URL" in env and not config.valid_api_endpoint(env["ANTHROPIC_BASE_URL"]):
        raise Incompatible("claude_settings")
    return env


def apply_settings_env(env, settings_env):
    # Claude reads the same user settings again during startup. Reject ambiguity
    # before launching, even if a particular CLI version picks one value first.
    for key, value in (settings_env or {}).items():
        if env.get(key) and env[key] != value:
            raise Incompatible("claude_settings")
        env[key] = value


def validate_profile_settings(profile_dir, auth_mode="subscription"):
    """Fail closed if <profile_dir>/settings.json or sibling files violate §22.2."""
    if not profile_dir:
        raise Incompatible("claude_settings")
    profile = Path(profile_dir)
    try:
        if auth_mode == "api_key" and _is_reparse_or_link(profile.lstat()):
            raise Incompatible("claude_settings")
        config.check_private(profile, directory=True, check_extended_acl=auth_mode == "api_key")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Incompatible("claude_settings") from None
    for forbidden in ("settings.local.json", ".mcp.json"):
        target = profile / forbidden
        try:
            os.lstat(target)
            raise Incompatible("claude_settings")
        except FileNotFoundError:
            pass
        except OSError:
            raise Incompatible("claude_settings") from None
    settings_path = profile / "settings.json"
    try:
        info = os.lstat(settings_path)
    except FileNotFoundError:
        return
    except OSError:
        raise Incompatible("claude_settings") from None
    if _is_reparse_or_link(info) or not stat.S_ISREG(info.st_mode):
        raise Incompatible("claude_settings")
    try:
        config.check_private(settings_path, check_extended_acl=auth_mode == "api_key")
        raw = settings_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError, subprocess.SubprocessError):
        raise Incompatible("claude_settings") from None
    if not isinstance(data, dict):
        raise Incompatible("claude_settings")
    env = _api_settings_env(data) if auth_mode == "api_key" else {}
    if _contains_disallowed_key(data, top_level=True):
        raise Incompatible("claude_settings")
    return env


def _is_reparse_or_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _contains_host_disallowed_key(value):
    if isinstance(value, dict):
        for raw_key, child in value.items():
            if not isinstance(raw_key, str):
                return True
            lower = raw_key.lower()
            if lower in HOST_DISALLOWED_SETTINGS_KEYS or any(part in lower for part in HOST_DISALLOWED_KEY_SUBSTRINGS):
                return True
            if _contains_host_disallowed_key(child):
                return True
    elif isinstance(value, list):
        for item in value:
            if _contains_host_disallowed_key(item):
                return True
    return False


def validate_host_settings(workspace, auth_mode="subscription"):
    """Fail closed if host user/project/local Claude settings use refused keys or unsafe files."""
    try:
        home = Path.home().resolve(strict=True)
        ws = Path(workspace).resolve(strict=True)
    except (OSError, RuntimeError):
        raise Incompatible("claude_settings") from None
    if not home.is_dir() or not ws.is_dir():
        raise Incompatible("claude_settings")
    home_claude = home / ".claude"
    ws_claude = ws / ".claude"
    check_ws_files = False
    try:
        ws_claude_info = os.lstat(ws_claude)
    except FileNotFoundError:
        pass
    except OSError:
        raise Incompatible("claude_settings") from None
    else:
        if _is_reparse_or_link(ws_claude_info) or not stat.S_ISDIR(ws_claude_info.st_mode):
            raise Incompatible("claude_settings")
        check_ws_files = True
    api_key = auth_mode == "api_key"
    settings_env = {}
    if api_key:
        try:
            config.check_private(home, directory=True, allow_public_read=True)
            if os.path.lexists(home_claude):
                if _is_reparse_or_link(home_claude.lstat()):
                    raise Incompatible("claude_settings")
                config.check_private(home_claude, directory=True, allow_public_read=True)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Incompatible("claude_settings") from None
    targets = [home_claude / "settings.json"]
    if check_ws_files:
        targets.extend([ws_claude / "settings.json", ws_claude / "settings.local.json"])
    for path in targets:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        except NotADirectoryError:
            if path.parent == home_claude and not os.path.lexists(home_claude):
                continue
            raise Incompatible("claude_settings") from None
        except OSError:
            raise Incompatible("claude_settings") from None
        if _is_reparse_or_link(info) or not stat.S_ISREG(info.st_mode):
            raise Incompatible("claude_settings")
        try:
            if api_key and path == home_claude / "settings.json":
                config.check_private(path, allow_public_read=True)
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, UnicodeDecodeError, ValueError, RecursionError, subprocess.SubprocessError):
            raise Incompatible("claude_settings") from None
        if not isinstance(data, dict):
            raise Incompatible("claude_settings")
        if api_key:
            # Only the operator's user settings may select a credential or its destination.
            if path == home_claude / "settings.json":
                settings_env = _api_settings_env(data)
            if _contains_disallowed_key(data, top_level=True):
                raise Incompatible("claude_settings")
        if _contains_host_disallowed_key(data):
            raise Incompatible("claude_settings")
    return settings_env


def _js_hash_base36(text):
    h = 0
    for ch in text:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    if h & 0x80000000:
        h -= 0x100000000
    val = abs(h)
    if val == 0:
        return "0"
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = []
    while val:
        out.append(digits[val % 36])
        val //= 36
    return "".join(reversed(out))


def _trim_path_str(path_str):
    if len(path_str) > 1 and not (len(path_str) == 3 and path_str[1:3] in (":/", ":\\")):
        return path_str.rstrip("/\\") or path_str[0]
    return path_str


def _claude_project_slug(path_str):
    trimmed = _trim_path_str(str(path_str))
    sanitized = re.sub(r"[^a-zA-Z0-9]", "-", trimmed)
    if len(sanitized) <= 200:
        return sanitized, None, None
    prefix = sanitized[:200]
    return sanitized, f"{prefix}-{_js_hash_base36(trimmed)}", prefix + "-"


def _workspace_identity_candidates(workspace):
    ws = Path(workspace).expanduser()
    raw_ws = Path(os.path.normpath(str(ws.absolute())))
    resolved_ws = ws.resolve(strict=True)
    candidates = []
    def add_path(p):
        norm = Path(os.path.normpath(str(p)))
        if norm not in candidates:
            candidates.append(norm)
    add_path(raw_ws)
    add_path(resolved_ws)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            ["git", "-C", str(resolved_ws), "rev-parse", "--show-toplevel", "--git-common-dir"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=config.noninteractive_git_env(),
            timeout=5,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return candidates
    if proc.returncode == 0:
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        if lines:
            top = Path(lines[0])
            if not top.is_absolute():
                top = resolved_ws / top
            add_path(top)
            try:
                add_path(top.resolve())
            except (OSError, RuntimeError):
                pass
        if len(lines) >= 2:
            common = Path(lines[1])
            if not common.is_absolute():
                common = resolved_ws / common
            try:
                common_resolved = common.resolve()
            except (OSError, RuntimeError):
                common_resolved = None
            if common.name == ".git":
                add_path(common.parent)
            if common_resolved is not None and common_resolved.name == ".git":
                add_path(common_resolved.parent)
    return candidates


def _paths_overlap(a, b, *, case_insensitive=False):
    if a == b or a.is_relative_to(b) or b.is_relative_to(a):
        return True
    if case_insensitive and a.anchor.casefold() == b.anchor.casefold():
        ap = [p.casefold() for p in a.parts]
        bp = [p.casefold() for p in b.parts]
        n = min(len(ap), len(bp))
        return ap[:n] == bp[:n]
    return False


def check_host_workspace_fresh(workspace):
    """Fail closed if ~/.claude.json or ~/.claude/projects already knows workspace or its git root."""
    try:
        raw_home = Path.home()
        home = raw_home.resolve(strict=True)
        candidates = _workspace_identity_candidates(workspace)
    except (OSError, RuntimeError):
        raise Incompatible("claude_host_workspace") from None
    if not home.is_dir():
        raise Incompatible("claude_host_workspace")
    case_ins = sys.platform in ("darwin", "win32")

    claude_json = home / ".claude.json"
    try:
        cj_info = os.lstat(claude_json)
    except FileNotFoundError:
        cj_info = None
    except OSError:
        raise Incompatible("claude_host_workspace") from None
    if cj_info is not None:
        if _is_reparse_or_link(cj_info) or not stat.S_ISREG(cj_info.st_mode):
            raise Incompatible("claude_host_workspace")
        try:
            cj_data = json.loads(claude_json.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            raise Incompatible("claude_host_workspace") from None
        if not isinstance(cj_data, dict):
            raise Incompatible("claude_host_workspace")
        if "projects" in cj_data and cj_data["projects"] is not None:
            projects = cj_data["projects"]
            if not isinstance(projects, dict):
                raise Incompatible("claude_host_workspace")
            for raw_key in projects:
                if not isinstance(raw_key, str) or not raw_key:
                    raise Incompatible("claude_host_workspace")
                key_raw_path = Path(os.path.normpath(str(Path(raw_key).expanduser())))
                key_paths = [key_raw_path]
                try:
                    resolved_key = Path(raw_key).expanduser().resolve()
                    if resolved_key not in key_paths:
                        key_paths.append(resolved_key)
                except (OSError, RuntimeError):
                    pass
                for cand in candidates:
                    if any(_paths_overlap(cand, kp, case_insensitive=case_ins) for kp in key_paths):
                        raise Incompatible("claude_host_workspace")

    home_claude = home / ".claude"
    projects_dir = home_claude / "projects"
    try:
        pd_info = os.lstat(projects_dir)
    except FileNotFoundError:
        return
    except OSError:
        raise Incompatible("claude_host_workspace") from None
    if _is_reparse_or_link(pd_info) or not stat.S_ISDIR(pd_info.st_mode):
        raise Incompatible("claude_host_workspace")
    try:
        with os.scandir(projects_dir) as it:
            entries = [entry.name for entry in it]
    except OSError:
        raise Incompatible("claude_host_workspace") from None
    cmp_entries = [e.casefold() for e in entries] if case_ins else entries
    for cand in candidates:
        slug, hashed, prefix = _claude_project_slug(str(cand))
        slug_cmp = slug.casefold() if case_ins else slug
        if slug_cmp in cmp_entries:
            raise Incompatible("claude_host_workspace")
        if hashed is not None:
            hashed_cmp = hashed.casefold() if case_ins else hashed
            prefix_cmp = prefix.casefold() if case_ins else prefix
            if hashed_cmp in cmp_entries or any(name.startswith(prefix_cmp) for name in cmp_entries):
                raise Incompatible("claude_host_workspace")


def _probe_lexists(path):
    """Return True if path exists or cannot be inspected (fail closed on EACCES)."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    if stat.S_ISDIR(info.st_mode):
        try:
            with os.scandir(path) as it:
                next(it, None)
        except OSError:
            return True
    return True


def _current_username():
    if pwd is not None:
        try:
            return pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            pass
    return os.environ.get("USER") or os.environ.get("USERNAME")


def _macos_defaults_present():
    try:
        proc = subprocess.run(
            ["defaults", "read", "com.anthropic.claudecode"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return proc.returncode == 0
    except FileNotFoundError:
        return False
    except (subprocess.TimeoutExpired, OSError):
        return True


def _winreg_policy_present():
    try:
        import winreg
    except ImportError:
        return False
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Policies\ClaudeCode"):
                return True
        except FileNotFoundError:
            continue
        except OSError:
            return True
    return False


def managed_source_class(profile_dir=None, *, user_home=None, _override_root=None, _platform=None):
    """Return fixed source class tag if any documented OS/server managed source exists."""
    if profile_dir is not None and _probe_lexists(Path(profile_dir) / "remote-settings.json"):
        return "remote_settings_cache"
    if _override_root is not None:
        root = Path(_override_root)
        for name, label in (
            ("managed-settings.json", "override_managed_file"),
            ("managed-settings.d", "override_managed_dropin"),
            ("managed-mcp.json", "override_managed_mcp"),
        ):
            if _probe_lexists(root / name):
                return label
        return None
    plat = _platform or sys.platform
    if plat == "darwin":
        checks = [
            (Path("/Library/Application Support/ClaudeCode/managed-settings.json"), "macos_managed_file"),
            (Path("/Library/Application Support/ClaudeCode/managed-settings.d"), "macos_managed_dropin"),
            (Path("/Library/Application Support/ClaudeCode/managed-mcp.json"), "macos_managed_mcp"),
            (Path("/Library/Managed Preferences/com.anthropic.claudecode.plist"), "macos_managed_preferences"),
            (Path("/Library/Preferences/com.anthropic.claudecode.plist"), "macos_managed_preferences"),
        ]
        homes = {Path(user_home)} if user_home else set()
        try:
            homes.add(Path.home())
        except RuntimeError:
            if not homes:
                raise Incompatible("claude_settings") from None
        for home in homes:
            checks.append((home / "Library/Preferences/com.anthropic.claudecode.plist", "macos_managed_preferences"))
        user = _current_username()
        if user:
            checks.append((Path("/Library/Managed Preferences") / user / "com.anthropic.claudecode.plist",
                           "macos_managed_preferences"))
        for target, label in checks:
            if _probe_lexists(target):
                return label
        if _macos_defaults_present():
            return "macos_managed_preferences"
        return None
    if plat.startswith("linux"):
        for target, label in (
            (Path("/etc/claude-code/managed-settings.json"), "linux_managed_file"),
            (Path("/etc/claude-code/managed-settings.d"), "linux_managed_dropin"),
            (Path("/etc/claude-code/managed-mcp.json"), "linux_managed_mcp"),
        ):
            if _probe_lexists(target):
                return label
        return None
    if plat == "win32":
        program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
        program_data = os.environ.get("ProgramData") or r"C:\ProgramData"
        roots = [Path(program_files) / "ClaudeCode", Path(program_data) / "ClaudeCode"]
        for base in roots:
            for name, label in (
                ("managed-settings.json", "windows_managed_file"),
                ("managed-settings.d", "windows_managed_dropin"),
                ("managed-mcp.json", "windows_managed_mcp"),
            ):
                if _probe_lexists(base / name):
                    return label
        if _winreg_policy_present():
            return "windows_registry_policy"
    return None


def check_managed_settings(profile_dir=None, *, user_home=None, _override_root=None, _platform=None):
    """Refuse launch/doctor/probe whenever any documented managed source exists."""
    cls = managed_source_class(profile_dir, user_home=user_home, _override_root=_override_root, _platform=_platform)
    if cls is not None:
        logging.getLogger(__name__).warning("Claude managed settings detected: %s", cls)
        raise Incompatible("claude_managed_settings")


def _wait_job_empty_sync(job, timeout=2.0):
    deadline = time.monotonic() + timeout
    while job.active() > 0 and time.monotonic() < deadline:
        time.sleep(0.02)


def _wait_pgid_empty_sync(pgid, timeout=2.0):
    if pgid is None:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        except OSError:
            return
        time.sleep(0.02)


def verify_claude_auth(binary, workspace, env, auth_mode="subscription", *, timeout=10):
    """Verify the selected credential source without logging credentials or CLI output."""
    if auth_mode == "api_key":
        if not any(env.get(name, "").strip() for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")):
            raise TransportError("auth_required")
        return
    captured = bytearray()
    child = None
    reader = None
    job = None
    pgid = None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    def kill_tree():
        if job is not None:
            try:
                job.terminate()
            except OSError:
                pass
            try:
                _wait_job_empty_sync(job, 2.0)
            except OSError:
                pass
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                pass
            else:
                _wait_pgid_empty_sync(pgid, 2.0)
        if child is not None and child.poll() is None:
            try:
                child.kill()
            except (ProcessLookupError, OSError):
                pass

    try:
        if os.name == "nt":
            from lyralib.switch_runner import Job
            from .windows_job import CREATE_SUSPENDED, resume_primary_thread
            job = Job.create(None)
            job.kill_on_close()
            flags |= CREATE_SUSPENDED
        child = subprocess.Popen(
            [binary, "auth", "status"],
            cwd=workspace,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
            creationflags=flags,
        )
        if os.name != "nt":
            pgid = child.pid
        if job is not None:
            job.assign(child)
            resume_primary_thread(child.pid)

        def drain():
            try:
                while True:
                    data = child.stdout.read(4096)
                    if not data:
                        return
                    if len(captured) <= AUTH_STATUS_LIMIT:
                        room = AUTH_STATUS_LIMIT + 1 - len(captured)
                        captured.extend(data[:room])
            except (OSError, ValueError):
                return

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree()
            try:
                child.wait(timeout=2.0)
            except (subprocess.TimeoutExpired, OSError):
                pass
            reader.join(timeout=1.0)
            raise TransportError("auth_required") from None
        if pgid is not None:
            kill_tree()
        elif job is not None:
            try:
                if job.active() > 0:
                    kill_tree()
            except OSError:
                pass
        reader.join(timeout=1.0)
    except OSError:
        raise TransportError("auth_required") from None
    finally:
        if child is not None and child.poll() is None:
            kill_tree()
            try:
                child.wait(timeout=2.0)
            except (subprocess.TimeoutExpired, OSError):
                pass
        elif pgid is not None:
            kill_tree()
        if job is not None:
            try:
                if job.active() > 0:
                    job.terminate()
                    _wait_job_empty_sync(job, 2.0)
            except OSError:
                pass
            try:
                job.close()
            except OSError:
                pass
        if reader is not None:
            reader.join(timeout=1.0)
        if child is not None and child.stdout and (reader is None or not reader.is_alive()):
            try:
                child.stdout.close()
            except OSError:
                pass
    if code != 0 or len(captured) > AUTH_STATUS_LIMIT:
        raise TransportError("auth_required")
    try:
        data = json.loads(bytes(captured).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise TransportError("auth_required") from None
    if (
        not isinstance(data, dict)
        or data.get("loggedIn") is not True
        or data.get("authMethod") != "claude.ai"
        or data.get("apiProvider") != "firstParty"
    ):
        raise TransportError("auth_required")
    sub = data.get("subscriptionType")
    if not isinstance(sub, str) or sub not in ALLOWED_SUBSCRIPTION_TYPES:
        raise Incompatible("claude_managed_eligible")


def doctor_preflight(cfg, *, _override_root=None, _platform=None, host_workspace_claimed=False, has_saved_session=False):
    """Read-only doctor preflight for Claude profile settings, managed sources, and eligibility."""
    mode = cfg.get("auth_mode", "subscription")
    if cfg.get("profile") == "host":
        settings_env = validate_host_settings(cfg["workspace"], mode)
        try:
            home = Path.home().resolve(strict=True)
        except (OSError, RuntimeError):
            raise Incompatible("claude_settings") from None
        check_managed_settings(home / ".claude", _override_root=_override_root, _platform=_platform)
        if not cfg.get("shared_workspace") and not has_saved_session and not host_workspace_claimed:
            check_host_workspace_fresh(cfg["workspace"])
    else:
        settings_env = validate_profile_settings(cfg.get("profile_dir"), mode)
    env = config.provider_environment(cfg)
    if cfg.get("profile") != "host":
        check_managed_settings(cfg.get("profile_dir"), user_home=env.get("HOME") if mode == "api_key" else None,
                               _override_root=_override_root, _platform=_platform)
    apply_settings_env(env, settings_env)
    verify_claude_auth(cfg["argv"][0], cfg["workspace"], env, mode)
    return "api_key mode" if mode == "api_key" else "first-party individual plan verified"


def _verification_category(payload, fallback_assistant=None):
    data = payload if isinstance(payload, dict) else {}
    fb = fallback_assistant if isinstance(fallback_assistant, dict) else {}
    err_text = extract_error_text((
        data.get("result"),
        data.get("errors"),
        data.get("error"),
        data.get("message"),
        fb.get("error"),
        fb.get("message"),
        fb.get("result"),
    ))
    return detect_provider_error_verification(err_text)


def error_kind(payload, *, fallback_assistant=None):
    """Map Claude `result` / `assistant.error` fields to Legatus fixed error_kind tokens."""
    if _verification_category(payload, fallback_assistant) is not None:
        return VERIFICATION_ERROR_KIND
    data = payload if isinstance(payload, dict) else {}
    fb = fallback_assistant if isinstance(fallback_assistant, dict) else {}
    status = data.get("api_error_status")
    if status is None:
        status = fb.get("api_error_status")
    assistant_err = data.get("error") or fb.get("error")
    term_reason = data.get("terminal_reason") or fb.get("terminal_reason")
    stop_reason = data.get("stop_reason") or fb.get("stop_reason")
    if status == 429 or assistant_err in ("rate_limit", "billing_error"):
        return "quota"
    if status in (401, 403) or assistant_err == "authentication_failed":
        return "auth_required"
    if term_reason == "context_limit" or stop_reason == "model_context_window_exceeded":
        return "context_full"
    if (type(status) is int and status >= 500) or assistant_err == "server_error":
        return "upstream"
    return "model_error"


class ClaudeChoices(ModelChoices):
    def __init__(self, models, *, current_model=None, current_effort=None, unsupported=False):
        super().__init__([])
        self.unsupported = unsupported
        self.rows = []
        self.supported_efforts = {}
        self.complete = isinstance(models, list) and bool(models)
        if not isinstance(models, list):
            return
        for entry in models:
            if not isinstance(entry, dict):
                self.complete = False
                continue
            mid = entry.get("value")
            if not isinstance(mid, str) or not mid:
                self.complete = False
                continue
            if mid in self.variants:
                continue
            supports = bool(entry.get("supportsEffort"))
            raw_efforts = entry.get("supportedEffortLevels") if supports else []
            if supports and not isinstance(raw_efforts, list):
                raw_efforts = []
                self.complete = False
            efforts = []
            if supports:
                for item in raw_efforts:
                    if isinstance(item, str) and item and item not in efforts:
                        efforts.append(item)
                    elif isinstance(item, dict):
                        val = item.get("value") or item.get("name")
                        if isinstance(val, str) and val and val not in efforts:
                            efforts.append(val)
            desc = entry.get("description")
            row = {
                "id": mid,
                "label": entry.get("displayName") or mid,
                "description": desc if isinstance(desc, str) else None,
                "efforts": efforts,
                "default_effort": efforts[0] if efforts else None,
            }
            clean = model_adapter.clean_catalog({"hot_switch": True, "models": [row], "source": "claude"})
            if not clean or not clean["models"]:
                self.complete = False
                continue
            self.rows.extend(clean["models"])
            self.supported_efforts[mid] = list(efforts)
            self.variants[mid] = {}
            for effort in ([None, *efforts] if not efforts else efforts):
                target = self.key(mid, effort)
                self.by_raw[target] = (mid, effort)
                self.variants[mid][effort] = target
            if efforts:
                bare = self.key(mid, None)
                self.variants[mid].setdefault(None, bare)
                self.by_raw.setdefault(bare, (mid, None))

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
            if old_effort in variants:
                effort = old_effort
            elif None in variants and not self.supported_efforts.get(model):
                effort = None
            else:
                efforts = self.supported_efforts.get(model) or []
                effort = efforts[0] if efforts else None
        return variants.get(effort)

    def resolve_steps(self, model, effort, current, config_options=None):
        target = self.resolve(model, effort, current)
        return (target, [], self.selection(target)) if target is not None else None

    def catalog(self, current, config_options=None):
        return self.rows

    def confirms_absence(self, catalog, config_options, model, effort):
        return self.complete


_FRAME_YIELD_EVERY = 16


async def _ndjson_frames(stream):
    pending = bytearray()
    emitted = 0
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            if pending:
                if len(pending) > MAX_LINE:
                    raise TransportError("protocol_error")
                if pending.strip():
                    yield bytes(pending)
            return
        pieces = chunk.split(b"\n")
        for index, piece in enumerate(pieces):
            complete = index < len(pieces) - 1
            if len(pending) + len(piece) > MAX_LINE:
                pending.clear()
                raise TransportError("protocol_error")
            pending.extend(piece)
            if complete:
                if pending.strip():
                    yield bytes(pending)
                    emitted += 1
                    if emitted % _FRAME_YIELD_EVERY == 0:
                        await asyncio.sleep(0)
                pending.clear()


class ClaudeConnection:
    """Isolated NDJSON child connection owning request IDs, waiters, stderr drain, and frozen identity."""

    def __init__(self, process, on_frame, on_control, on_close, *, job=None, pgid=None, observer=None, connection_identity=None):
        self.process = process
        self.on_frame = on_frame
        self.on_control = on_control
        self.on_close = on_close
        self._job = job
        self._pgid = pgid if pgid is not None else (process.pid if (job is None and os.name != "nt") else None)
        self.observer = observer
        self.connection_identity = connection_identity
        self._pending = {}
        self._next_req = 1
        self._error = None
        self._verification_category = None
        self.unknown_frames = 0
        self.stderr_lines = 0
        self.stderr_bytes = 0
        self._capture_startup_stderr = True
        self._startup_stderr = bytearray()
        self._recent_stderr = deque(maxlen=32)
        self._recent_stderr_chars = 0
        self._stderr_trailing_nonempty = False
        self._reader = asyncio.create_task(self._read())
        self._stderr = asyncio.create_task(self._drain_stderr())

    @classmethod
    async def open(cls, argv, cwd, on_frame, on_control, on_close, *, env, observer=None, connection_identity=None):
        if isinstance(argv, (str, bytes)) or not argv:
            raise ValueError("expected a nonempty command argument list")
        job = child = pgid = None
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        child_env = config.noninteractive_git_env(env, override=env is None)
        try:
            if os.name == "nt":
                from lyralib.switch_runner import Job
                from .windows_job import CREATE_SUSPENDED, resume_primary_thread
                job = Job.create(None)
                job.kill_on_close()
                flags |= CREATE_SUSPENDED
            child = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=child_env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_LINE,
                start_new_session=os.name != "nt",
                creationflags=flags,
            )
            if os.name != "nt":
                pgid = child.pid
            if job is not None:
                job.assign(child._transport.get_extra_info("subprocess"))
                resume_primary_thread(child.pid)
        except BaseException:
            if job is not None:
                try:
                    job.terminate()
                except OSError:
                    pass
                try:
                    job.close()
                except OSError:
                    pass
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    pass
            if child is not None:
                if child.returncode is None:
                    try:
                        child.kill()
                    except (ProcessLookupError, OSError):
                        pass
                try:
                    await asyncio.wait_for(child.wait(), 2.0)
                except Exception:
                    pass
            raise
        return cls(
            child,
            on_frame,
            on_control,
            on_close,
            job=job,
            pgid=pgid,
            observer=observer,
            connection_identity=connection_identity,
        )

    def clear_startup_stderr(self):
        self._capture_startup_stderr = False
        self._startup_stderr.clear()

    def consume_startup_stderr(self):
        text = bytes(self._startup_stderr).decode("utf-8", "replace")
        self.clear_startup_stderr()
        return text

    def clear_recent_stderr(self):
        self._recent_stderr.clear()
        self._recent_stderr_chars = 0

    def recent_stderr_text(self):
        return "\n".join(self._recent_stderr)

    def _remember_stderr(self, text):
        if not text:
            return
        piece = text[-4096:]
        while self._recent_stderr and (
            self._recent_stderr_chars + len(piece) > MAX_ERROR_TEXT_CHARS
            or len(self._recent_stderr) >= self._recent_stderr.maxlen
        ):
            dropped = self._recent_stderr.popleft()
            self._recent_stderr_chars = max(0, self._recent_stderr_chars - len(dropped))
        self._recent_stderr.append(piece)
        self._recent_stderr_chars += len(piece)

    async def _drain_stderr(self):
        try:
            while True:
                data = await self.process.stderr.read(8192)
                if not data:
                    if self._stderr_trailing_nonempty:
                        self.stderr_lines += 1
                    break
                self.stderr_bytes += len(data)
                newlines = data.count(b"\n")
                self.stderr_lines += newlines
                self._stderr_trailing_nonempty = not data.endswith(b"\n")
                self._remember_stderr(data.decode("utf-8", "replace").rstrip())
                if self._capture_startup_stderr and len(self._startup_stderr) < STARTUP_STDERR_LIMIT:
                    room = STARTUP_STDERR_LIMIT - len(self._startup_stderr)
                    self._startup_stderr.extend(data[:room])
        except Exception:
            pass

    async def write(self, frame, *, on_write=None):
        if self.observer is not None:
            self.observer("out", frame)
        if self._error is not None:
            raise TransportError(self._error, verification_category=self._verification_category)
        encoded = json.dumps(frame, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
        try:
            self.process.stdin.write(encoded)
            if on_write is not None:
                on_write()
            await self.process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            vcat = detect_provider_error_verification(self.recent_stderr_text())
            if vcat:
                raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat) from None
            raise TransportError("agent_exited") from None

    async def control_request(self, request, timeout=30, *, on_write=None):
        req_id = f"req_{self._next_req}"
        self._next_req += 1
        future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        if not hasattr(self, "_pending_subtypes"):
            self._pending_subtypes = {}
        subtype = request.get("subtype") if isinstance(request, dict) else None
        if isinstance(subtype, str):
            self._pending_subtypes[req_id] = subtype
        try:
            async def exchange():
                if future.cancelled():
                    raise asyncio.CancelledError
                await self.write(
                    {"type": "control_request", "request_id": req_id, "request": request},
                    on_write=on_write,
                )
                return await future
            return await asyncio.wait_for(exchange(), timeout)
        finally:
            self._pending.pop(req_id, None)
            self._pending_subtypes.pop(req_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    def cancel_pending_subtype(self, subtype):
        subtypes = getattr(self, "_pending_subtypes", None)
        if not subtypes:
            return
        matching = [req_id for req_id, sub in list(subtypes.items()) if sub == subtype]
        for req_id in matching:
            subtypes.pop(req_id, None)
            future = self._pending.pop(req_id, None)
            if future is not None and not future.done():
                future.cancel()

    async def _handle_control_request(self, msg):
        req_id = msg.get("request_id")
        req = msg.get("request")
        if not isinstance(req_id, str) or not req_id or not isinstance(req, dict):
            return
        subtype = req.get("subtype")
        if subtype in ("can_use_tool", "hook_callback"):
            try:
                payload = self.on_control(self, subtype, req)
                reply = {
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": req_id, "response": payload},
                }
            except Exception:
                reply = {
                    "type": "control_response",
                    "response": {"subtype": "error", "request_id": req_id, "error": "control_handler_error"},
                }
        else:
            label = subtype if isinstance(subtype, str) and subtype else "unknown"
            reply = {
                "type": "control_response",
                "response": {"subtype": "error", "request_id": req_id, "error": f"unsupported:{label}"},
            }
        try:
            await self.write(reply)
        except TransportError:
            pass

    def _handle_control_response(self, msg):
        resp = msg.get("response")
        if not isinstance(resp, dict):
            raise ValueError("invalid control_response")
        req_id = resp.get("request_id")
        future = self._pending.get(req_id)
        if future is None or future.done():
            return
        if resp.get("subtype") == "error":
            err = resp.get("error")
            rejected = isinstance(err, str) and bool(RESUME_REJECT_RE.search(err))
            unsupported = isinstance(err, str) and bool(UNSUPPORTED_CONTROL_RE.search(err))
            future.set_exception(ClaudeControlError(resume_rejected=rejected, unsupported=unsupported))
        elif resp.get("subtype") == "success":
            payload = resp.get("response")
            future.set_result(payload if isinstance(payload, dict) else {})
        else:
            raise ValueError("invalid control_response subtype")

    async def _dispatch(self, msg):
        if self.observer is not None:
            self.observer("in", msg)
        if not isinstance(msg, dict):
            raise ValueError("non-object frame")
        ftype = msg.get("type")
        if ftype == "control_response":
            self._handle_control_response(msg)
            return
        if ftype == "control_request":
            await self._handle_control_request(msg)
            return
        self.on_frame(self, msg)

    async def _wait_job_empty(self, timeout=2.0):
        if self._job is None:
            return
        deadline = time.monotonic() + timeout
        while True:
            try:
                if self._job.active() == 0:
                    return
            except OSError:
                return
            if time.monotonic() >= deadline:
                return
            await asyncio.sleep(0.02)

    async def _wait_pgid_empty(self, timeout=2.0):
        if self._pgid is None:
            return
        deadline = time.monotonic() + timeout
        while self._pgid is not None:
            try:
                os.killpg(self._pgid, 0)
            except ProcessLookupError:
                self._pgid = None
                return
            except OSError:
                return
            if time.monotonic() >= deadline:
                return
            await asyncio.sleep(0.02)

    async def _drain_stderr_bounded(self, timeout):
        if self._stderr.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._stderr), timeout)
        except Exception:
            if not self._stderr.done():
                self._stderr.cancel()
                await asyncio.gather(self._stderr, return_exceptions=True)

    async def _read(self):
        reason = "agent_exited"
        try:
            async for raw in _ndjson_frames(self.process.stdout):
                try:
                    msg = json.loads(raw.decode("utf-8"))
                    await self._dispatch(msg)
                except (UnicodeDecodeError, ValueError, RecursionError):
                    raise TransportError("protocol_error") from None
        except TransportError as exc:
            reason = exc.kind
        except Exception:
            reason = "protocol_error"
        finally:
            self._error = reason
            waiters_woken = False
            def wake_waiters():
                nonlocal waiters_woken
                if waiters_woken:
                    return
                waiters_woken = True
                for future in list(self._pending.values()):
                    if not future.done():
                        future.set_exception(TransportError(reason, verification_category=self._verification_category))
                self.on_close(self, reason)

            if reason != "agent_exited":
                try:
                    self._signal_tree(True)
                except (ProcessLookupError, OSError):
                    pass
                wake_waiters()
                try:
                    await asyncio.wait_for(self.process.wait(), 2.0)
                except Exception:
                    pass
                await self._wait_job_empty(2.0)
                await self._wait_pgid_empty(2.0)
                await self._drain_stderr_bounded(1.0)
            else:
                if self.process.returncode is None:
                    try:
                        await asyncio.wait_for(self.process.wait(), 0.5)
                    except Exception:
                        pass
                need_tree_kill = self.process.returncode is None or self._pgid is not None
                if not need_tree_kill and self._job is not None:
                    try:
                        need_tree_kill = self._job.active() > 0
                    except OSError:
                        need_tree_kill = False
                if need_tree_kill:
                    try:
                        self._signal_tree(True)
                    except (ProcessLookupError, OSError):
                        pass
                    if self.process.returncode is None:
                        try:
                            await asyncio.wait_for(self.process.wait(), 2.0)
                        except Exception:
                            pass
                    await self._wait_job_empty(2.0)
                    await self._wait_pgid_empty(2.0)
                await self._drain_stderr_bounded(0.5)
                vcat = detect_provider_error_verification(self.recent_stderr_text())
                if vcat:
                    reason = VERIFICATION_ERROR_KIND
                    self._verification_category = vcat
                    self._error = reason
                wake_waiters()
            if self.stderr_bytes > 0:
                logging.getLogger(__name__).info(
                    "Claude child closed (reason=%s, stderr_lines=%d, stderr_bytes=%d, unknown_frames=%d)",
                    reason, self.stderr_lines, self.stderr_bytes, self.unknown_frames,
                )

    @property
    def disconnected(self):
        return self._reader

    @property
    def closed(self):
        return self._error is not None or self.process.returncode is not None

    def _signal_tree(self, force):
        if self._job is not None:
            try:
                self._job.terminate()
            except OSError:
                pass
        elif self._pgid is not None:
            try:
                os.killpg(self._pgid, signal.SIGKILL if force else signal.SIGTERM)
            except ProcessLookupError:
                self._pgid = None
        elif self.process.returncode is None:
            if force:
                self.process.kill()
            else:
                self.process.terminate()

    async def terminate(self, grace=5):
        if self.process.returncode is None or self._job is not None or self._pgid is not None:
            try:
                self._signal_tree(False)
            except (ProcessLookupError, OSError):
                pass
        try:
            await asyncio.wait_for(self.process.wait(), grace)
        except asyncio.TimeoutError:
            pass
        if self._pgid is not None:
            await self._wait_pgid_empty(grace if self.process.returncode is not None else 0.0)
        if self.process.returncode is None or self._pgid is not None:
            try:
                self._signal_tree(True)
            except (ProcessLookupError, OSError):
                pass
            if self.process.returncode is None:
                try:
                    await asyncio.wait_for(self.process.wait(), 2.0)
                except Exception:
                    pass
            await self._wait_pgid_empty(2.0)
        if self._job is not None:
            try:
                if self._job.active() > 0:
                    self._job.terminate()
            except OSError:
                pass
            await self._wait_job_empty(2.0)

    async def close(self):
        if self.process.stdin is not None and not self.process.stdin.is_closing():
            self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except asyncio.TimeoutError:
            await self.terminate()
        if self._pgid is not None:
            try:
                self._signal_tree(True)
            except (ProcessLookupError, OSError):
                pass
            await self._wait_pgid_empty(2.0)
            self._pgid = None
        if self._job is not None:
            try:
                if self._job.active() > 0:
                    self._job.terminate()
            except OSError:
                pass
            await self._wait_job_empty(2.0)
            try:
                self._job.close()
            except OSError:
                pass
            self._job = None
        _, pending = await asyncio.wait((self._reader, self._stderr), timeout=2.0)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


class ClaudeSession:
    """Claude Code provider session speaking stream-json + control_request."""

    runtime = PROTOCOL
    native_choices = True
    native_quota = True
    CANCEL_GRACE = 10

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
        control_timeout=30,
        allow_bypass=False,
        protected_dirs=(),
        state_protected_dirs=(),
        host_mode=False,
        shared_workspace=False,
        teammate_unrestricted=False,
        attachments_dir=None,
        host_workspace_claimed=False,
        quota_cache=None,
        quota_interval_seconds=CLAUDE_MIN_INTERVAL,
        auth_mode="subscription",
        billing_provider="anthropic",
    ):
        self.auth_mode = auth_mode
        self.billing_provider = billing_provider
        self.workspace = Path(workspace).resolve()
        self.on_event = on_event
        self.policy = policy
        self.prepare_prompt = prepare_prompt
        self.hide_tag = hide_tag
        self.env = env
        self.show_program_names = show_program_names
        self.work_steps = work_steps
        self.control_timeout = control_timeout
        self.allow_bypass = bool(allow_bypass)
        self.protected_dirs = tuple(protected_dirs)
        self.state_protected_dirs = tuple(state_protected_dirs)
        self.host_mode = bool(host_mode)
        self.shared_workspace = bool(shared_workspace)
        self.teammate_unrestricted = bool(teammate_unrestricted)
        self.attachments_dir = Path(attachments_dir) if attachments_dir is not None else None
        self.host_workspace_claimed = bool(host_workspace_claimed)
        self._owns_usage_coordinator = quota_cache is None
        self._usage_coordinator = (
            quota_cache.claude_usage
            if hasattr(quota_cache, "claude_usage")
            else quota_cache
            if quota_cache is not None
            else ClaudeUsageCoordinator(clock=lambda: time.monotonic(), wall=lambda: time.time())
        )
        self.quota_interval_seconds = max(CLAUDE_MIN_INTERVAL, int(quota_interval_seconds))
        self.unrestricted_turn = False
        self.connection = None
        self.session_id = None
        self.sample = None
        self.version = None
        self.protocol = PROTOCOL
        self.probe_observer = None
        self.isolated_system = None
        self.incompatible = None
        self.enforces_read_permission = False
        self.profile_dir = None
        self._quota_identity = None
        self._rate_limit_windows = {}
        self._usage_task = None
        self._usage_lease = None
        self._usage_epoch = 0
        self._usage_unsupported = False
        self._control_busy = False
        self.models = {}
        self.config_options = []
        self.choices = ClaudeChoices([])
        self.compact_advertised = False
        self.context_pct = None
        self.operation = None
        self.terminal = None
        self.last_update = 0
        self.tools = ActiveTools()
        self.model = None
        self.effort = None
        self.active_flag_settings = {}
        self.discovering = False
        self.discovery_pending = False
        self._stop_requested = False
        self._started = asyncio.Event()
        self._prompt_sent = False
        self._pre_prompt_resume_rejected = False
        self._compacted = False
        self._post_compact_tokens = None
        self.resume_cleared = False
        self._last_top_tokens = None
        self._last_top_model = None
        self._context_windows = {}
        self._final_chunks = []
        self._msg_has_delta = False
        self._last_assistant_error = None
        self._tool_kinds = {}
        self._subagent_parents = {}
        self._thought = ThoughtHeadline()
        self._managed_override = None

    def schedule_discovery(self, *, requested=True):
        return None

    async def discover_models(self):
        return None

    async def open(self, argv, *, log_path, profile_dir=None, profile_arg=None, resume_id=None):
        if self.connection is not None:
            raise RuntimeError("provider already open")
        if isinstance(argv, (str, bytes)) or len(argv) != 1 or not isinstance(argv[0], str) or not argv[0]:
            raise ValueError("Claude Code requires a single binary in command")
        self.profile_dir = None if self.host_mode else (profile_dir or (self.env or {}).get("CLAUDE_CONFIG_DIR"))
        self._cancel_usage_poll()
        self._quota_identity = self.sample = None
        self._rate_limit_windows = {}
        self._usage_unsupported = False
        self._control_busy = False
        if self._owns_usage_coordinator:
            self._usage_coordinator = ClaudeUsageCoordinator(clock=lambda: time.monotonic(), wall=lambda: time.time())
        self.incompatible = None
        self.enforces_read_permission = False
        self.choices = ClaudeChoices([])
        self.models = {}
        self.compact_advertised = False
        self.context_pct = None
        self._last_top_tokens = None
        self._post_compact_tokens = None
        self._last_top_model = None
        self._context_windows = {}
        auth_env = dict(self.env) if self.env is not None else config.noninteractive_git_env()
        if self.host_mode:
            settings_env = await asyncio.to_thread(validate_host_settings, self.workspace, self.auth_mode)
            try:
                home = await asyncio.to_thread(lambda: Path.home().resolve(strict=True))
            except (OSError, RuntimeError):
                raise Incompatible("claude_settings") from None
            auth_env["HOME"] = str(home)
            if os.name == "nt":
                auth_env["USERPROFILE"] = str(home)
            await asyncio.to_thread(check_managed_settings, home / ".claude", _override_root=self._managed_override)
            if not self.shared_workspace and not (isinstance(resume_id, str) and resume_id) and not self.host_workspace_claimed:
                await asyncio.to_thread(check_host_workspace_fresh, self.workspace)
            profile = ""
        else:
            if not self.protected_dirs and self.profile_dir:
                self.protected_dirs = (self.profile_dir,)
            settings_env = await asyncio.to_thread(validate_profile_settings, self.profile_dir, self.auth_mode)
            await asyncio.to_thread(check_managed_settings, self.profile_dir,
                                    user_home=auth_env.get("HOME", self.profile_dir) if self.auth_mode == "api_key" else None,
                                    _override_root=self._managed_override)
            profile = self.profile_dir
        apply_settings_env(auth_env, settings_env)
        if self.isolated_system:
            if resume_id or self.allow_bypass or self.policy != "deny_all":
                raise Incompatible("guest_isolation")
            auth_env = config.claude_guest_env(auth_env)
        await asyncio.to_thread(verify_claude_auth, argv[0], self.workspace, auth_env, self.auth_mode)
        frozen_identity = None if self.auth_mode == "api_key" else await asyncio.to_thread(anthropic_identity, profile)

        resumed = False
        self.resume_cleared = False
        resumed_from = resume_id if isinstance(resume_id, str) and resume_id else None
        sid_arg = resumed_from
        for attempt in range(2):
            self._billing_resumed = bool(sid_arg)
            self.session_id = sid_arg
            self._prompt_sent = False
            self._pre_prompt_resume_rejected = False
            launch_argv = [
                argv[0],
                "--output-format", "stream-json",
                "--input-format", "stream-json",
                "--verbose",
                "--include-partial-messages",
                "--permission-prompt-tool", "stdio",
            ]
            if self.isolated_system:
                launch_argv.extend(["-p", "--safe-mode", "--tools", "", "--setting-sources", "", "--strict-mcp-config",
                                    "--disable-slash-commands", "--no-session-persistence",
                                    "--system-prompt", self.isolated_system])
            elif not self.host_mode or self.auth_mode == "api_key":
                launch_argv.extend(["--setting-sources", "user", "--strict-mcp-config"])
            if self.allow_bypass:
                launch_argv.append("--allow-dangerously-skip-permissions")
            if sid_arg:
                launch_argv.extend(["--resume", sid_arg])
            conn = await ClaudeConnection.open(
                launch_argv,
                self.workspace,
                self._on_frame,
                self._on_control,
                self._on_conn_close,
                env=auth_env,
                observer=self.probe_observer,
                connection_identity=frozen_identity,
            )
            self.connection = conn
            self._quota_identity = frozen_identity
            try:
                try:
                    init = await conn.control_request(
                        {
                            "subtype": "initialize",
                            "hooks": {
                                "PreToolUse": [
                                    {
                                        "matcher": None,
                                        "hookCallbackIds": ["legatus_policy"],
                                        "onFailure": "block",
                                    }
                                ]
                            },
                        },
                        self.control_timeout,
                    )
                except (ClaudeControlError, TransportError, asyncio.TimeoutError) as exc:
                    if isinstance(exc, ClaudeControlError) and exc.resume_rejected:
                        self._pre_prompt_resume_rejected = True
                    startup_stderr = conn.consume_startup_stderr()
                    startup_rejected = (
                        conn.process.returncode not in (None, 0)
                        and bool(RESUME_REJECT_RE.search(startup_stderr))
                    )
                    if (
                        sid_arg
                        and not self._prompt_sent
                        and (self._pre_prompt_resume_rejected or startup_rejected)
                    ):
                        await self.close()
                        sid_arg = None
                        continue
                    vcat = detect_provider_error_verification(startup_stderr)
                    if vcat:
                        raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat) from None
                    if isinstance(exc, ClaudeControlError):
                        raise TransportError("initialize_failed") from None
                    raise

                # Allow buffered pre-prompt frames emitted alongside initialize to run.
                await asyncio.sleep(0)
                if self.incompatible:
                    raise Incompatible(self.incompatible)
                if self._pre_prompt_resume_rejected and sid_arg and not self._prompt_sent:
                    await self.close()
                    sid_arg = None
                    continue
                if conn.closed or self.connection is not conn:
                    startup_stderr = conn.consume_startup_stderr()
                    startup_rejected = (
                        conn.process.returncode not in (None, 0)
                        and bool(RESUME_REJECT_RE.search(startup_stderr))
                    )
                    if sid_arg and not self._prompt_sent and (self._pre_prompt_resume_rejected or startup_rejected):
                        await self.close()
                        sid_arg = None
                        continue
                    vcat = getattr(conn, "_verification_category", None) or detect_provider_error_verification(startup_stderr)
                    if vcat or getattr(conn, "_error", None) == VERIFICATION_ERROR_KIND:
                        raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat)
                    raise TransportError("agent_exited")

                conn.clear_startup_stderr()
                if (init.get("hooks_applied") is False or init.get("hook_on_failure_supported") is not True
                        or (self.isolated_system and init.get("hooks_applied") is not True)):
                    raise Incompatible("claude_hooks")
                models = init.get("models")
                if not isinstance(models, list):
                    raise Incompatible("claude_field:initialize.models")
                commands = init.get("commands")
                if not isinstance(commands, list):
                    raise Incompatible("claude_field:initialize.commands")

                self.choices = ClaudeChoices(models)
                first_id = self.choices.rows[0]["id"] if self.choices.rows else None
                if self.model is None or self.model not in self.choices.variants:
                    self.model = first_id
                if self.model and self.effort not in self.choices.variants.get(self.model, {}):
                    effs = self.choices.supported_efforts.get(self.model, [])
                    self.effort = effs[0] if effs else None
                self.models = {"currentModelId": self.choices.key(self.model, self.effort)}

                cmd_names = {
                    (c.get("name") if isinstance(c, dict) else c)
                    for c in commands
                }
                self.compact_advertised = "compact" in cmd_names
                if isinstance(init.get("session_id"), str) and init["session_id"]:
                    self.session_id = init["session_id"]

                resumed = bool(sid_arg)
                if not resumed and resumed_from:
                    self.resume_cleared = True
                if self.host_mode:
                    self.host_workspace_claimed = True
                self.enforces_read_permission = True
                self.on_event({
                    "kind": "session.opened",
                    "resumed": resumed,
                    **({"resumed_from": resumed_from} if resumed and resumed_from else {}),
                })
                return self.session_id
            except BaseException:
                await self.close()
                raise
        raise TransportError("agent_exited")

    def _on_conn_close(self, conn, reason):
        if conn is not self.connection:
            return
        self._cancel_usage_poll(conn)
        if self.terminal is not None and not self.terminal.done():
            self.terminal.set_exception(
                TransportError(reason, verification_category=getattr(conn, "_verification_category", None))
            )

    def _host_protected_dirs(self):
        home = Path.home().resolve(strict=True)
        return (home / ".claude", home / ".claude.json")

    def _host_allowed_read_roots(self):
        home = Path.home().resolve(strict=True)
        roots = [
            self.workspace,
            home / ".claude" / "skills",
            home / ".claude" / "agents",
            home / ".claude" / "commands",
            home / ".claude" / "plugins",
        ]
        att_roots = attachments.validated_root(self.attachments_dir)
        if att_roots is not None:
            roots.append(att_roots[1])
        return tuple(roots)

    def _effective_state_protected_dirs(self):
        if self.host_mode:
            return ()
        entries = list(self.state_protected_dirs)
        if self.attachments_dir is not None:
            entries.append(self.attachments_dir)
            if not self.state_protected_dirs:
                entries.append(self.attachments_dir.parent)
        out = []
        ws_root = self.workspace
        for cand in entries:
            if cand is None:
                continue
            try:
                resolved = Path(cand).resolve()
            except (OSError, RuntimeError, ValueError):
                out.append(Path(cand))
                continue
            if ws_root == resolved or ws_root.is_relative_to(resolved):
                continue
            out.append(Path(cand))
        return tuple(out)

    def _allows_state_read(self, descriptor, tool_name, state_pdirs):
        raw = descriptor.get("rawInput") if isinstance(descriptor, dict) else None
        if raw is not None and not isinstance(raw, dict):
            return False
        raw = raw or {}
        if tool_name in ("Glob", "Grep") and "path" in raw and raw["path"] is not None:
            if not isinstance(raw["path"], str) or not raw["path"]:
                return False
        if tool_name == "Glob" and not policy_mod._is_safe_glob_pattern(raw.get("pattern")):
            return False
        if tool_name == "Grep" and raw.get("glob") is not None and not policy_mod._is_safe_glob_pattern(raw.get("glob")):
            return False
        paths = policy_mod._extract_paths(
            descriptor, raw, ignore_none_path=(tool_name in ("Glob", "Grep"))
        )
        if paths is None:
            return False
        if not paths:
            if tool_name in ("Glob", "Grep"):
                paths = [str(self.workspace)]
            else:
                return False
        case_ins = sys.platform in ("darwin", "win32")
        state_entries = []
        for entry in state_pdirs:
            try:
                expanded = Path(entry).expanduser()
                abs_e = expanded if expanded.is_absolute() else Path(os.path.abspath(str(expanded)))
                state_entries.extend((
                    Path(os.path.normpath(str(abs_e))),
                    expanded.parent.resolve() / expanded.name,
                    expanded.resolve(),
                ))
            except (OSError, RuntimeError, ValueError):
                return False
        ws_root = self.workspace
        recursive = tool_name in ("Glob", "Grep")
        for path in paths:
            if not isinstance(path, str) or not path or "\x00" in path or path.startswith("~"):
                return False
            try:
                cand = Path(path).expanduser()
                if str(cand).startswith("~") or (path.startswith("~") and not cand.is_absolute()):
                    return False
                if not cand.is_absolute():
                    lexical_cands = [Path(os.path.normpath(str(ws_root / cand)))]
                    target = (ws_root / cand).resolve()
                else:
                    lexical_cands = [Path(os.path.normpath(str(cand)))]
                    target = cand.resolve()
            except (OSError, RuntimeError, ValueError):
                return False
            hits_state = any(
                policy_mod._path_matches_entry(c, entry, case_insensitive=case_ins)
                or (recursive and policy_mod._path_matches_entry(entry, c, case_insensitive=case_ins))
                for c in (*lexical_cands, target)
                for entry in state_entries
            )
            if hits_state and not attachments.is_within_validated_root(
                path, ws_root, self.attachments_dir, case_insensitive=case_ins
            ):
                return False
        return True

    def _tool_descriptor(self, tool_name, tool_input):
        kind = TOOL_MAP.get(tool_name, "other")
        raw = tool_input if isinstance(tool_input, dict) else {}
        locations = []
        for key in ("file_path", "notebook_path", "path"):
            val = raw.get(key)
            if isinstance(val, str):
                locations.append({"path": val})
        return {"kind": kind, "locations": locations, "rawInput": raw}

    def _on_control(self, conn, subtype, req):
        if conn is not self.connection:
            if subtype == "hook_callback":
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": DENIED_BY_POLICY,
                    }
                }
            return {"behavior": "deny", "message": DENIED_BY_POLICY}

        payload = req.get("input") if isinstance(req.get("input"), dict) else {}
        if subtype == "hook_callback":
            tool_name = payload.get("tool_name") or req.get("tool_name")
            tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else req.get("tool_input")
            ident = payload.get("tool_use_id") or req.get("tool_use_id") or ""
            parent_id = payload.get("parent_tool_use_id") or req.get("parent_tool_use_id") or self._subagent_parents.get(ident)
        else:
            tool_name = req.get("tool_name") or payload.get("tool_name")
            tool_input = req.get("input") if isinstance(req.get("input"), dict) else req.get("tool_input")
            ident = req.get("tool_use_id") or payload.get("tool_use_id") or ""
            parent_id = req.get("parent_tool_use_id") or payload.get("parent_tool_use_id") or self._subagent_parents.get(ident)

        active = self.operation == "prompt" and self.terminal is not None and not self.terminal.done()
        if active:
            self.last_update = time.monotonic()
        if tool_name in ("AskUserQuestion", "ExitPlanMode"):
            if subtype == "hook_callback":
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": LYRA_QUESTIONS_DENIAL,
                    }
                }
            return {"behavior": "deny", "message": LYRA_QUESTIONS_DENIAL}

        descriptor = self._tool_descriptor(tool_name, tool_input)
        kind = descriptor["kind"]
        if not active:
            granted = False
        else:
            host_ws_protect = False
            read_roots = None
            pdirs = self.protected_dirs
            state_pdirs = ()
            home_ok = True
            if self.host_mode:
                if self.unrestricted_turn:
                    pdirs = ()
                else:
                    try:
                        pdirs = self._host_protected_dirs()
                        read_roots = self._host_allowed_read_roots()
                    except (OSError, RuntimeError, ValueError):
                        home_ok = False
                    host_ws_protect = True
            else:
                state_pdirs = self._effective_state_protected_dirs()
                if state_pdirs:
                    pdirs = (*self.protected_dirs, *state_pdirs)
            if not home_ok:
                granted = False
            else:
                _, granted = permission_choice(
                    descriptor,
                    list(PERMISSION_OPTIONS),
                    policy=self.policy,
                    workspace=self.workspace,
                    protected_dirs=pdirs,
                    host_protected_workspace=host_ws_protect,
                    allowed_read_roots=read_roots,
                    tool_name=tool_name,
                )
                if granted and state_pdirs and kind == "read":
                    granted = self._allows_state_read(descriptor, tool_name, state_pdirs)
            ev = {
                "kind": "approval.decided",
                "id": ident if isinstance(ident, str) else "",
                "tool": kind,
                "denied": not granted,
                "policy": self.policy,
            }
            if parent_id:
                ev["parent_id"] = parent_id
            self.tools.on_event(ev)
            self.on_event(ev)

        if subtype == "hook_callback":
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow" if granted else "deny",
                    **({} if granted else {"permissionDecisionReason": DENIED_BY_POLICY}),
                }
            }
        if granted:
            return {"behavior": "allow", "updatedInput": dict(tool_input) if isinstance(tool_input, dict) else {}}
        return {"behavior": "deny", "message": DENIED_BY_POLICY}

    def _emit_normalized(self, update, *, parent_id=None):
        steps = self.work_steps() if self.work_steps else None
        for event in normalize(
            update,
            self.workspace,
            hide_tag=self.hide_tag,
            thought=self._thought,
            show_program_names=self.show_program_names,
            steps=steps,
        ):
            if parent_id:
                event["parent_id"] = parent_id
            self.tools.on_event(event)
            self.on_event(event)

    def _tool_block_to_update(self, block):
        bid = block.get("id")
        if not isinstance(bid, str) or not bid:
            return None
        name = block.get("name")
        raw = block.get("input") if isinstance(block.get("input"), dict) else {}
        tool = TOOL_MAP.get(name, "other")
        self._tool_kinds[bid] = tool
        update = {
            "sessionUpdate": "tool_call",
            "toolCallId": bid,
            "kind": tool,
        }
        if name in ("Task", "Agent") or block.get("type") == "server_tool_use":
            # A sub-agent waits for the provider like the main agent, and the tools it runs arrive on their own.
            # A hosted tool runs at the provider, which never reports its end as a tool result.
            update["_guardrail_tag"] = PROVIDER_STEP
        if isinstance(name, str) and name:
            update["_meta"] = {"x.ai/tool": {"kind": tool, "name": name}}
        if tool in ("read", "edit"):
            locs = []
            for key in ("file_path", "notebook_path", "path"):
                val = raw.get(key)
                if isinstance(val, str):
                    locs.append({"path": val})
            if locs:
                update["locations"] = locs
            update["rawInput"] = raw
        elif tool == "execute":
            if raw.get("command") is not None:
                payload = {"command": raw.get("command")}
                if isinstance(raw.get("description"), str) and raw["description"].strip():
                    payload["description"] = raw["description"]
                update["rawInput"] = payload
            else:
                update["rawInput"] = raw
        elif tool == "search":
            query = raw.get("query")
            update["rawInput"] = {"query": query} if query is not None else raw
        elif tool == "fetch":
            url = raw.get("url")
            update["rawInput"] = {"url": url} if url is not None else raw
        else:
            update["rawInput"] = raw
        return update

    def _tool_result_to_update(self, block):
        bid = block.get("tool_use_id")
        if not isinstance(bid, str) or not bid:
            return None
        tool = self._tool_kinds.get(bid, "other")
        return {
            "sessionUpdate": "tool_call_update",
            "toolCallId": bid,
            "kind": tool,
            "status": "failed" if block.get("is_error") else "completed",
        }

    def _context_window_from(self, model_usage):
        if isinstance(model_usage, dict):
            for key, entry in model_usage.items():
                if isinstance(key, str) and isinstance(entry, dict):
                    cw = entry.get("contextWindow")
                    if type(cw) is int and cw > 0:
                        self._context_windows[key] = cw
        for candidate in (self._last_top_model, self.model):
            if candidate and candidate in self._context_windows:
                return self._context_windows[candidate]
        return None

    def _latch_usage(self, tokens, model_usage=None):
        if type(tokens) is not int or tokens < 0:
            return
        size = self._context_window_from(model_usage)
        if type(size) is not int or size <= 0:
            self.context_pct = None
            self.on_event({"kind": "usage", "usage": {"unknown": True}})
            return
        pct = calibrated_context_pct(tokens, size)
        if pct is not None:
            self.context_pct = pct
            self.on_event({"kind": "usage", "usage": {"used": tokens, "size": size}})

    def _on_frame(self, conn, msg):
        if conn is not self.connection:
            return
        ftype = msg.get("type")
        if ftype == "system":
            subtype = msg.get("subtype")
            if subtype == "init":
                sid = msg.get("session_id")
                if not isinstance(sid, str) or not sid:
                    self.incompatible = "claude_field:system:init.session_id"
                    if self.terminal is not None and not self.terminal.done():
                        self.terminal.set_exception(Incompatible(self.incompatible))
                    return
                self.session_id = sid
                init_model = msg.get("model")
                if isinstance(init_model, str) and init_model and self.model is None:
                    self.model = init_model
                return
            if subtype == "compact_boundary":
                self._compacted = True
                if self.operation == "prompt":
                    self.on_event({"kind": "session.compacted"})
                meta = msg.get("compact_metadata")
                if isinstance(meta, dict):
                    post = meta.get("post_tokens")
                    if type(post) is int and post >= 0:
                        self._post_compact_tokens = post
                        self._last_top_tokens = post
                        self._latch_usage(post, msg.get("modelUsage"))
                return
            conn.unknown_frames += 1
            return

        if ftype == "rate_limit_event":
            info = msg.get("rate_limit_info")
            if not isinstance(info, dict):
                return
            identity = conn.connection_identity
            if not identity:
                return
            rtype = info.get("rateLimitType")
            key = rtype.strip().lower() if isinstance(rtype, str) else ""
            if key in IGNORED_IN_BAND_RATE_LIMIT_TYPES or key.startswith("seven_day_"):
                return
            util = _finite_float(info.get("utilization"))
            if util is None:
                return
            pct = util * 100.0 if 0.0 <= util <= 1.0 else util
            if not 0.0 <= pct <= 100.0:
                return
            name = RATE_LIMIT_LABELS.get(key, "Claude window")
            used = round(pct, 1)
            row = {"name": name, "used_pct": used, "remaining_pct": round(100.0 - used, 1)}
            wall_now = self._usage_coordinator.wall()
            mono_now = self._usage_coordinator.clock()
            reset_ts = None
            reset = _finite_float(info.get("resetsAt"))
            if reset is not None and reset > 0:
                reset_ts = int(reset / 1000 if reset > 1e11 else reset)
                if reset_ts <= wall_now:
                    return
                row["resets_at"] = str(reset_ts)
            entry = ClaudeWindowEntry(row, mono_now, wall_now, reset_ts, source="in_band")
            self._rate_limit_windows[name] = entry
            self._quota_identity = identity
            self._usage_coordinator.record_in_band(
                identity,
                name,
                entry,
                interval=self.quota_interval_seconds,
                profile_key=self._profile_key(),
            )
            self.sample = self._usage_coordinator.sample_for(identity, profile_key=self._profile_key())
            return

        if ftype == "result":
            errors = msg.get("errors")
            if (
                not self._prompt_sent
                and msg.get("is_error") is True
                and isinstance(errors, list)
                and any(isinstance(e, str) and RESUME_REJECT_RE.search(e) for e in errors)
            ):
                self._pre_prompt_resume_rejected = True
                return
            subtype = msg.get("subtype")
            is_err = msg.get("is_error")
            sid = msg.get("session_id")
            if not isinstance(subtype, str):
                exc = Incompatible("claude_field:result.subtype")
                self.incompatible = exc.kind
                if self.terminal is not None and not self.terminal.done():
                    self.terminal.set_exception(exc)
                return
            if type(is_err) is not bool:
                exc = Incompatible("claude_field:result.is_error")
                self.incompatible = exc.kind
                if self.terminal is not None and not self.terminal.done():
                    self.terminal.set_exception(exc)
                return
            if not isinstance(sid, str) or not sid:
                exc = Incompatible("claude_field:result.session_id")
                self.incompatible = exc.kind
                if self.terminal is not None and not self.terminal.done():
                    self.terminal.set_exception(exc)
                return
            self.session_id = sid
            if self.operation and self.terminal is not None and not self.terminal.done():
                self.last_update = time.monotonic()
                self.terminal.set_result(msg)
            return

        if not self.operation or self.terminal is None or self.terminal.done():
            if ftype not in ("assistant", "user", "stream_event"):
                conn.unknown_frames += 1
            return

        self.last_update = time.monotonic()
        parent_id = msg.get("parent_tool_use_id")
        is_subagent = isinstance(parent_id, str) and bool(parent_id)
        if ftype == "assistant":
            self._note_call_usage(msg.get("message"))

        if ftype == "stream_event":
            ev = msg.get("event")
            if not isinstance(ev, dict):
                return
            ev_type = ev.get("type")
            lane = parent_id if is_subagent else None
            if ev_type == "message_start":
                message = ev.get("message")
                self._usage_streams.pop(lane, None)
                if isinstance(message, dict):
                    self._usage_streams[lane] = {k: message.get(k) for k in ("id", "model")}
                    self._note_call_usage(message)
            elif ev_type == "message_delta" and lane in self._usage_streams:
                self._note_call_usage({**self._usage_streams[lane], "usage": ev.get("usage")})
            elif ev_type == "message_stop":
                self._usage_streams.pop(lane, None)
            if is_subagent:
                return
            if ev_type == "message_start":
                self._msg_has_delta = False
            elif ev_type == "content_block_delta":
                delta = ev.get("delta")
                if not isinstance(delta, dict):
                    return
                dtype = delta.get("type")
                if dtype == "text_delta" and isinstance(delta.get("text"), str):
                    self._msg_has_delta = True
                    self._final_chunks.append(delta["text"])
                    self.on_event({"kind": "message.delta", "text": delta["text"]})
                elif dtype == "thinking_delta" and isinstance(delta.get("thinking"), str):
                    self._emit_normalized({
                        "sessionUpdate": "agent_thought_chunk",
                        "content": {"type": "text", "text": delta["thinking"]},
                    })
            return

        if ftype == "assistant":
            message = msg.get("message")
            if not isinstance(message, dict):
                return
            if not is_subagent:
                if msg.get("error"):
                    self._last_assistant_error = msg
                usage = message.get("usage")
                if isinstance(usage, dict):
                    tokens = (
                        (usage.get("input_tokens") if type(usage.get("input_tokens")) is int else 0)
                        + (usage.get("cache_read_input_tokens") if type(usage.get("cache_read_input_tokens")) is int else 0)
                        + (usage.get("cache_creation_input_tokens") if type(usage.get("cache_creation_input_tokens")) is int else 0)
                    )
                    if any(type(usage.get(k)) is int for k in (
                        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"
                    )):
                        self._last_top_tokens = tokens
                        if self.operation != "compact":
                            self._post_compact_tokens = None
                        if isinstance(message.get("model"), str):
                            self._last_top_model = message["model"]
            content = message.get("content")
            if not isinstance(content, list):
                return
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype in ("tool_use", "server_tool_use"):
                    if is_subagent and isinstance(block.get("id"), str):
                        self._subagent_parents[block["id"]] = parent_id
                    update = self._tool_block_to_update(block)
                    if update is not None:
                        self._emit_normalized(update, parent_id=parent_id if is_subagent else None)
                elif btype == "thinking" and not is_subagent and isinstance(block.get("thinking"), str):
                    self._emit_normalized({
                        "sessionUpdate": "agent_thought_chunk",
                        "content": {"type": "text", "text": block["thinking"]},
                    })
                elif btype == "text" and not is_subagent and isinstance(block.get("text"), str):
                    if not self._msg_has_delta and block["text"]:
                        self._final_chunks.append(block["text"])
                        self.on_event({"kind": "message.delta", "text": block["text"]})
            self._msg_has_delta = False
            return

        if ftype == "user":
            message = msg.get("message")
            if not isinstance(message, dict):
                return
            content = message.get("content")
            if not isinstance(content, list):
                return
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    update = self._tool_result_to_update(block)
                    if update is not None:
                        self._emit_normalized(update, parent_id=parent_id if is_subagent else None)
            return

        conn.unknown_frames += 1

    def _profile_key(self):
        if self.host_mode:
            return ("claude", "host")
        if self.profile_dir:
            try:
                return ("claude", str(Path(self.profile_dir).resolve()))
            except OSError:
                return ("claude", str(self.profile_dir))
        return None

    @property
    def usage_poll_state(self):
        return "unsupported" if self._usage_unsupported else None

    @staticmethod
    def _log_usage_error(token):
        logging.getLogger(__name__).warning("Claude quota poll: %s", token)

    def _sync_and_sample(self, current):
        conn = self.connection
        profile_key = self._profile_key()
        if conn is None or conn.closed:
            return None
        if not current or not conn.connection_identity or current != conn.connection_identity:
            self._usage_coordinator.note_profile_switch(profile_key, current)
            self._quota_identity = self.sample = None
            self._rate_limit_windows = {}
            return None
        sample = self._usage_coordinator.sample_for(current, profile_key=profile_key)
        self.sample = sample
        return sample

    def _cancel_usage_poll(self, target_conn=None):
        self._usage_epoch += 1
        task = self._usage_task
        lease = self._usage_lease
        self._usage_task = None
        self._usage_lease = None
        if task is not None and not task.done():
            self._log_usage_error("cancelled")
            task.cancel()
        conn = self.connection if target_conn is None else target_conn
        if conn is not None:
            conn.cancel_pending_subtype("get_usage")
            if conn.connection_identity and lease is not None:
                self._usage_coordinator.release_poll(conn.connection_identity, lease)

    def _eligible_for_usage_poll(self, conn, expected_identity, started_epoch=None):
        if conn is None or conn is not self.connection or conn.closed:
            return False
        if self.operation is not None or self._control_busy:
            return False
        if self._usage_unsupported or self.incompatible:
            return False
        if started_epoch is not None and self._usage_epoch != started_epoch:
            return False
        return bool(expected_identity) and expected_identity == conn.connection_identity

    async def _refresh_usage(self, conn, expected_identity, started_epoch, lease):
        current_task = asyncio.current_task()
        try:
            before = await asyncio.to_thread(anthropic_identity, "" if self.host_mode else self.profile_dir)
            if not before or before != expected_identity or not self._eligible_for_usage_poll(conn, expected_identity, started_epoch):
                if before != expected_identity:
                    self._sync_and_sample(before)
                return
            poll_started = [None]
            def _reserve_on_write():
                poll_started[0] = self._usage_coordinator.reserve_poll(
                    expected_identity, lease, interval=self.quota_interval_seconds
                )
            timeout = min(self.control_timeout, USAGE_POLL_TIMEOUT)
            try:
                payload = await conn.control_request(
                    {"subtype": "get_usage"}, timeout, on_write=_reserve_on_write
                )
            except ClaudeControlError as exc:
                if not self._eligible_for_usage_poll(conn, expected_identity, started_epoch):
                    return
                if exc.unsupported:
                    self._usage_unsupported = True
                    return
                self._log_usage_error("control_error")
                self._usage_coordinator.record_poll_error(expected_identity, lease, interval=self.quota_interval_seconds)
                return
            except (asyncio.TimeoutError, TimeoutError):
                if not self._eligible_for_usage_poll(conn, expected_identity, started_epoch):
                    return
                self._log_usage_error("timeout")
                self._usage_coordinator.record_poll_error(expected_identity, lease, interval=self.quota_interval_seconds)
                return
            except (TransportError, OSError):
                if not self._eligible_for_usage_poll(conn, expected_identity, started_epoch):
                    return
                self._log_usage_error("unavailable")
                self._usage_coordinator.record_poll_error(expected_identity, lease, interval=self.quota_interval_seconds)
                return

            if not self._eligible_for_usage_poll(conn, expected_identity, started_epoch):
                return
            after = await asyncio.to_thread(anthropic_identity, "" if self.host_mode else self.profile_dir)
            if not self._eligible_for_usage_poll(conn, expected_identity, started_epoch):
                return
            if not after or after != expected_identity or after != conn.connection_identity:
                self._sync_and_sample(after)
                self._log_usage_error("identity_changed")
                return

            wall_now = self._usage_coordinator.wall()
            mono_now = self._usage_coordinator.clock()
            try:
                parsed = parse_claude_usage(payload, wall_now=wall_now)
            except (OverflowError, TypeError, ValueError):
                parsed = None
            if not parsed:
                err_token = (
                    "rate_limits_unavailable"
                    if isinstance(payload, dict) and payload.get("rate_limits_available") is False
                    else "invalid_usage_payload"
                )
                self._log_usage_error(err_token)
                self._usage_coordinator.record_poll_error(expected_identity, lease, interval=self.quota_interval_seconds)
                return

            started = mono_now if poll_started[0] is None else poll_started[0]
            self._record_usage_poll(expected_identity, lease, payload, parsed, started, mono_now, wall_now)
        finally:
            self._usage_coordinator.release_poll(expected_identity, lease)
            if self._usage_task is current_task:
                self._usage_task = None
                if self._usage_lease is lease:
                    self._usage_lease = None

    def _record_usage_poll(self, identity, lease, payload, parsed, started, mono_now, wall_now):
        entries = {
            name: ClaudeWindowEntry(row, mono_now, wall_now, reset_ts, source="poll")
            for name, row, reset_ts in parsed
        }
        # A successful parse skips a non-null primary row only if its reset has passed.
        expired = {name for key, name in CLAUDE_USAGE_WINDOWS
                   if payload["rate_limits"].get(key) is not None and name not in entries}
        profile_key = self._profile_key()
        self._quota_identity = identity
        self._rate_limit_windows = self._usage_coordinator.record_poll_success(
            identity, lease, entries, poll_started_mono=started, interval=self.quota_interval_seconds,
            profile_key=profile_key, expired=expired,
        )
        self.sample = self._usage_coordinator.sample_for(identity, profile_key=profile_key)

    def schedule_usage_refresh(self, *, current_identity=_UNSET):
        if self.auth_mode == "api_key":
            return
        conn = self.connection
        if current_identity is _UNSET:
            current_identity = anthropic_identity("" if self.host_mode else self.profile_dir)
        if self._usage_task is not None and not self._usage_task.done():
            return
        if not self._eligible_for_usage_poll(conn, current_identity):
            return
        lease = _UsageLease(conn)
        if not self._usage_coordinator.try_begin_poll(
            current_identity, lease, self.quota_interval_seconds, profile_key=self._profile_key()
        ):
            return
        self._usage_lease = lease
        epoch = self._usage_epoch
        try:
            self._usage_task = asyncio.create_task(self._refresh_usage(conn, current_identity, epoch, lease))
        except BaseException:
            if self._usage_lease is lease:
                self._usage_lease = None
            self._usage_coordinator.release_poll(current_identity, lease)
            raise

    async def overdue_usage_poll(self):
        """The poll to wait for before the next queued turn cancels it, or None (Task #467)."""
        conn = self.connection
        if self.auth_mode == "api_key" or not self._eligible_for_usage_poll(
                conn, getattr(conn, "connection_identity", None)):
            return None
        if not self._usage_coordinator.overdue_poll(conn.connection_identity, self._usage_lease):
            return None
        if self._usage_task is None or self._usage_task.done():
            current = await asyncio.to_thread(anthropic_identity, "" if self.host_mode else self.profile_dir)
            self.schedule_usage_refresh(current_identity=current)
        return self._usage_task

    async def poll_usage_once(self, *, timeout=USAGE_POLL_TIMEOUT):
        """Deterministic one-shot idle get_usage RPC for probe and tests."""
        conn = self.connection
        if conn is None or conn.closed:
            raise TransportError("agent_exited")
        if self.operation is not None or self._control_busy:
            raise RuntimeError("provider is busy")
        if self.auth_mode == "api_key" or self._usage_unsupported:
            raise ClaudeControlError(unsupported=True)
        self._cancel_usage_poll()
        started_epoch = self._usage_epoch
        expected_identity = conn.connection_identity
        if expected_identity:
            before = await asyncio.to_thread(anthropic_identity, "" if self.host_mode else self.profile_dir)
            if not before or conn is not self.connection or conn.closed or before != expected_identity:
                raise TransportError("identity_changed")
        if self.operation is not None or self._control_busy or self._usage_epoch != started_epoch:
            raise TransportError("poll_preempted")
        poll_started_mono = self._usage_coordinator.clock()
        try:
            payload = await conn.control_request({"subtype": "get_usage"}, min(self.control_timeout, timeout))
        except ClaudeControlError as exc:
            if exc.unsupported:
                self._usage_unsupported = True
            raise
        if (
            conn is not self.connection
            or conn.closed
            or self.operation is not None
            or self._control_busy
            or self._usage_epoch != started_epoch
        ):
            raise TransportError("poll_preempted")
        if expected_identity:
            after = await asyncio.to_thread(anthropic_identity, "" if self.host_mode else self.profile_dir)
            if not after or after != expected_identity or after != conn.connection_identity:
                self._sync_and_sample(after)
                raise TransportError("identity_changed")
        wall_now = self._usage_coordinator.wall()
        mono_now = self._usage_coordinator.clock()
        try:
            parsed = parse_claude_usage(payload, wall_now=wall_now)
        except (OverflowError, TypeError, ValueError):
            parsed = None
        if not parsed:
            raise ValueError("invalid_usage_payload")
        if not expected_identity:
            return Sample([dict(row) for _, row, _ in parsed], mono_now, wall_now, None)
        self._record_usage_poll(expected_identity, _UsageLease(conn), payload, parsed,
                                poll_started_mono, mono_now, wall_now)
        if self.sample is None:
            raise ValueError("invalid_usage_payload")
        return self.sample

    async def usage_for_checkin(self):
        if self.auth_mode == "api_key":
            return None
        current = await asyncio.to_thread(anthropic_identity, "" if self.host_mode else self.profile_dir)
        sample = self._sync_and_sample(current)
        self.schedule_usage_refresh(current_identity=current)
        return sample

    def rate_limits_usage(self):
        if self.auth_mode == "api_key":
            return None
        conn = self.connection
        if conn is None or conn.closed:
            return None
        current = anthropic_identity("" if self.host_mode else self.profile_dir)
        return self._sync_and_sample(current)

    async def set_model(self, target):
        if self.operation or target not in self.choices.by_raw:
            raise TransportError("unsupported")
        if self._control_busy:
            raise RuntimeError("model switch requires an idle session")
        if self.connection is None or self.connection.closed:
            raise TransportError("agent_exited")
        new_model, new_effort = self.choices.by_raw[target]
        self._control_busy = True
        self._cancel_usage_poll()
        try:
            await self.connection.control_request({"subtype": "set_model", "model": new_model}, self.control_timeout)
            if new_effort is not None or "effortLevel" in self.active_flag_settings:
                settings = dict(self.active_flag_settings)
                if new_effort is not None:
                    settings["effortLevel"] = new_effort
                else:
                    settings.pop("effortLevel", None)
                await self.connection.control_request(
                    {"subtype": "apply_flag_settings", "settings": settings},
                    self.control_timeout,
                )
                self.active_flag_settings = settings
            self.model, self.effort = new_model, new_effort
            self.models["currentModelId"] = self.choices.key(self.model, self.effort)
        finally:
            self._control_busy = False

    async def apply_flag_settings(self, settings):
        if self.operation or self._control_busy:
            raise RuntimeError("flag settings switch requires an idle session")
        if self.connection is None or self.connection.closed:
            raise TransportError("agent_exited")
        merged = {**self.active_flag_settings, **settings}
        self._control_busy = True
        self._cancel_usage_poll()
        try:
            await self.connection.control_request(
                {"subtype": "apply_flag_settings", "settings": merged},
                self.control_timeout,
            )
            self.active_flag_settings = merged
            if "effortLevel" in merged and self.model:
                self.effort = merged["effortLevel"]
                self.models["currentModelId"] = self.choices.key(self.model, self.effort)
        finally:
            self._control_busy = False

    def _begin(self, operation):
        if not self.connection or self.connection.closed:
            raise TransportError("agent_exited")
        if self.operation or self._control_busy:
            raise RuntimeError("provider is busy")
        self.operation = operation
        self._cancel_usage_poll()
        self.terminal = asyncio.get_running_loop().create_future()
        self.last_update = time.monotonic()
        self._stop_requested = False
        self._started.clear()
        self._compacted = False
        self._post_compact_tokens = None
        self.resume_cleared = False
        self._last_top_tokens = None
        self._last_top_model = None
        self._final_chunks = []
        self._msg_has_delta = False
        self._last_assistant_error = None
        self._tool_kinds = {}
        self._subagent_parents = {}
        self._thought = ThoughtHeadline()
        self._usage_calls = {}
        self._usage_streams = {}
        self._billing_emitted = False

    def _end(self):
        self.operation = None
        self.tools.clear()
        self._started.set()
        if self.terminal and not self.terminal.done():
            self.terminal.cancel()

    async def _wait_terminal(self):
        conn = self.connection
        if conn is None:
            raise TransportError("agent_exited")
        done, _ = await asyncio.wait((self.terminal, conn.disconnected), return_when=asyncio.FIRST_COMPLETED)
        if self.terminal in done:
            return self.terminal.result()
        reason = getattr(conn, "_error", None) or "agent_exited"
        raise TransportError(reason, verification_category=getattr(conn, "_verification_category", None))

    def _note_call_usage(self, message):
        """Task #264: one API call's usage, keyed by message id; later frames of the same call only raise the counts."""
        if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
            return
        mid, model = message.get("id"), message.get("model")
        if not isinstance(mid, str) or not mid or not _billing_model(model):
            return
        calls = getattr(self, "_usage_calls", None)
        if calls is None:
            calls = self._usage_calls = {}
        seen = calls.setdefault(mid, {"model": model})
        for key in CALL_USAGE_KEYS:
            value = message["usage"].get(key)
            if type(value) is int and value >= 0:
                seen[key] = max(seen.get(key, 0), value)

    def _emit_billing(self, result):
        if getattr(self, "_billing_emitted", False):
            return
        self._billing_emitted = True
        operation = getattr(self, "operation", "prompt")
        calls, self._usage_calls = getattr(self, "_usage_calls", None) or {}, {}
        if not hasattr(self, "_model_usage_seen") or self._model_usage_conn is not self.connection:
            self._model_usage_conn, self._model_usage_seen = self.connection, {}      # a new process: a new total
        partial = set()
        try:
            rows = billing_rows(calls, result, self._model_usage_seen, provider=getattr(self, "billing_provider", None),
                                resumed=getattr(self, "_billing_resumed", False), partial=partial)
        except (TypeError, ValueError, KeyError, OverflowError):
            rows = []
        if rows:
            self.on_event({"kind": "billing", "rows": rows, "operation": operation})
        if not rows or partial or any(r["output_tokens"] is None or r["input_tokens"] is None for r in rows):
            self.on_event({"kind": "billing.missing", "operation": operation})

    async def prompt(self, text):
        if self.policy not in ("read_only", "deny_all", "workspace_write", "allow_all", "full_access"):
            raise TransportError("unknown_permission_policy")
        self._begin("prompt")
        self.on_event({"kind": "turn.started"})
        conn = self.connection
        sent = False
        can_bypass = self.allow_bypass and self.policy in ("allow_all", "full_access") and (
            not self.host_mode or self.unrestricted_turn
        )
        mode = "bypassPermissions" if can_bypass else "default"
        try:
            await conn.control_request({"subtype": "set_permission_mode", "mode": mode}, self.control_timeout)
            if self._stop_requested:
                self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
                return {"stopReason": "cancelled"}
            prepared = self.prepare_prompt(text) if self.prepare_prompt else text
            self._prompt_sent = True
            sent = True
            if hasattr(conn, "clear_recent_stderr"):
                conn.clear_recent_stderr()
            await conn.write({
                "type": "user",
                "session_id": self.session_id or "",
                "message": {"role": "user", "content": prepared},
                "parent_tool_use_id": None,
            })
            self._started.set()
            result = await self._wait_terminal()
            self._emit_billing(result)       # Task #264: before the outcome, also for failed and cancelled turns
            cancelled = self._stop_requested
            tokens = self._last_top_tokens
            if tokens is not None:
                self._latch_usage(tokens, result.get("modelUsage"))
            is_err = result.get("is_error")
            subtype = result.get("subtype")
            if not cancelled and (is_err or (isinstance(subtype, str) and subtype != "success")):
                vcat = _verification_category(result, self._last_assistant_error)
                kind = error_kind(result, fallback_assistant=self._last_assistant_error)
                vsrc = "provider_error"
                if (
                    kind != VERIFICATION_ERROR_KIND
                    and kind in ("model_error", "auth_required", "upstream")
                    and conn is not None
                    and hasattr(conn, "recent_stderr_text")
                ):
                    stderr_cat = detect_provider_error_verification(conn.recent_stderr_text())
                    if stderr_cat:
                        kind = VERIFICATION_ERROR_KIND
                        vcat = stderr_cat
                        vsrc = "provider_stderr"
                ev = {"kind": "error", "error_kind": kind}
                if kind == VERIFICATION_ERROR_KIND:
                    ev["verification_category"] = vcat or "account_verification"
                    ev["verification_source"] = vsrc
                self.on_event(ev)
                return {"stopReason": "failed"}
            reason = "cancelled" if cancelled else "end_turn"
            if not cancelled:
                if self._final_chunks:
                    self.on_event({"kind": "message.final", "text": "".join(self._final_chunks)})
                else:
                    res_text = result.get("result")
                    final_text = res_text if isinstance(res_text, str) else ""
                    self.on_event({"kind": "message.final", "text": final_text, "independent_final": True})
            self.on_event({
                "kind": "turn.finished",
                "stop_reason": reason,
                "cancel_reason": "interrupt" if cancelled else None,
            })
            return {"stopReason": reason}
        except Incompatible as exc:
            if sent:
                self._emit_billing(None)
            self.incompatible = exc.kind
            await self.close()
            raise
        except (RpcError, TransportError, OSError, asyncio.TimeoutError) as exc:
            if sent:
                self._emit_billing(None)     # the calls already made were billed even though the turn broke
            if self._stop_requested:
                self.on_event({"kind": "turn.finished", "stop_reason": "cancelled", "cancel_reason": "interrupt"})
                await self.close()
                return {"stopReason": "cancelled"}
            ekind = getattr(exc, "kind", "model_error")
            vcat = getattr(exc, "verification_category", None)
            vsrc = "provider_stderr" if (ekind == VERIFICATION_ERROR_KIND and isinstance(exc, TransportError)) else "provider_error"
            upgraded = False
            if ekind != VERIFICATION_ERROR_KIND and conn is not None and hasattr(conn, "recent_stderr_text"):
                stderr_cat = detect_provider_error_verification(conn.recent_stderr_text())
                if stderr_cat:
                    ekind = VERIFICATION_ERROR_KIND
                    vcat = stderr_cat
                    vsrc = "provider_stderr"
                    upgraded = True
            ev = {"kind": "error", "error_kind": ekind}
            if ekind == VERIFICATION_ERROR_KIND:
                ev["verification_category"] = vcat or "account_verification"
                ev["verification_source"] = vsrc
            self.on_event(ev)
            await self.close()
            if upgraded:
                raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat) from exc
            raise
        except asyncio.CancelledError:
            if sent:
                self._emit_billing(None)
            await self.close()
            raise
        finally:
            if mode == "bypassPermissions" and self.connection is conn and not conn.closed:
                try:
                    await conn.control_request({"subtype": "set_permission_mode", "mode": "default"}, self.control_timeout)
                except (RpcError, TransportError, OSError, asyncio.TimeoutError):
                    await self.close()
            self._end()

    async def cancel(self):
        if self.operation != "prompt" or self.connection is None:
            return
        self._stop_requested = True
        conn = self.connection
        deadline = time.monotonic() + self.CANCEL_GRACE
        try:
            async def interrupt():
                rem_start = deadline - time.monotonic()
                if rem_start <= 0:
                    raise asyncio.TimeoutError()
                await asyncio.wait_for(self._started.wait(), rem_start)
                if (
                    self.operation != "prompt"
                    or self.connection is not conn
                    or self.terminal is None
                    or self.terminal.done()
                ):
                    return
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise asyncio.TimeoutError()
                await conn.control_request({"subtype": "interrupt"}, rem)
                if self.operation == "prompt" and self.terminal is not None and not self.terminal.done():
                    rem2 = deadline - time.monotonic()
                    if rem2 <= 0:
                        raise asyncio.TimeoutError()
                    await asyncio.wait_for(asyncio.shield(self.terminal), rem2)
            rem_total = deadline - time.monotonic()
            await asyncio.wait_for(interrupt(), max(0.0, rem_total))
        except (RpcError, TransportError, OSError, asyncio.TimeoutError):
            if self.operation == "prompt" and self.connection is conn:
                await conn.terminate()

    async def compact(self, timeout):
        if not self.compact_advertised:
            raise TransportError("compact_rejected")
        self._begin("compact")
        conn = self.connection
        try:
            async def perform():
                self._prompt_sent = True
                await conn.write({
                    "type": "user",
                    "session_id": self.session_id or "",
                    "message": {"role": "user", "content": "/compact"},
                    "parent_tool_use_id": None,
                })
                result = await self._wait_terminal()
                self._emit_billing(result)
                if not self._compacted or result.get("is_error") or result.get("subtype") != "success":
                    raise TransportError("compact_rejected")
                tokens = self._post_compact_tokens if self._post_compact_tokens is not None else self._last_top_tokens
                if tokens is not None:
                    self._latch_usage(tokens, result.get("modelUsage"))
            await asyncio.wait_for(perform(), timeout)
        except Incompatible as exc:
            self.incompatible = exc.kind
            await self.close()
            raise
        except (asyncio.CancelledError, asyncio.TimeoutError):
            await self.close()
            raise
        finally:
            self._emit_billing(None)
            self._end()

    @property
    def stalled(self):
        return self.operation is not None and self.tools.unexplained(time.monotonic() - self.last_update) >= 600

    def local_activity(self):
        if self.operation == "compact":
            return {"kind": "compacting", "summary": "Compacting context"}
        if self.operation == "prompt":
            return {"kind": "local_turn", "summary": "Running local Claude turn"}
        return None

    async def close(self):
        conn = self.connection
        self._cancel_usage_poll(conn)
        self.connection = None
        self.enforces_read_permission = False
        if conn is not None:
            await conn.close()
        self._rate_limit_windows = {}
        self._quota_identity = None
        self.session_id = self.sample = None
