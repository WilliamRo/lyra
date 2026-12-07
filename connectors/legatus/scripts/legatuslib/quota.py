"""Host-local quota samples. Provider output and profile identities are never logged."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time

from .config import provider_environment
from .kimi_quota import parse_kimi_usages

MAX_AGE = 600
BUCKETS = {
    "gemini-weekly": ("Gemini Weekly", "Gemini"),
    "gemini-5h": ("Gemini 5-hour", "Gemini"),
    "3p-weekly": ("Claude/GPT Weekly", "Claude/GPT"),
    "3p-5h": ("Claude/GPT 5-hour", "Claude/GPT"),
}


def profile_directory(cfg):
    """Return the directory selected by the provider's flags and configured environment."""
    profile = cfg.get("profile_dir")
    name = cfg.get("profile_env")
    if not name:
        return profile if cfg.get("profile_arg") else None
    # An explicit session environment value wins over the profile default in §18.
    configured = cfg.get("env", {})
    if os.name == "nt":
        configured = {k.upper(): v for k, v in configured.items()}
        name = name.upper()
    if name not in configured:
        return profile
    value = configured[name]
    if not value:
        return None
    selected = (Path(cfg["workspace"]) / value).resolve()
    if profile and cfg.get("profile_arg") and selected != profile:
        return None  # Provider-specific precedence. Keep this handle's sample isolated.
    return selected


_IDENTITY_CACHE_LOCK = threading.Lock()
_IDENTITY_CACHE = {}


def _file_stat_key(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, getattr(st, "st_ino", 0))


def _cached_identity(kind, path, fn_id, detector):
    stat_key = _file_stat_key(path)
    if stat_key is None:
        return detector()
    cache_key = (kind, str(path), fn_id)
    with _IDENTITY_CACHE_LOCK:
        cached = _IDENTITY_CACHE.get(cache_key)
        if cached is not None and cached[0] == stat_key:
            return cached[1]
    value = detector()
    with _IDENTITY_CACHE_LOCK:
        _IDENTITY_CACHE[cache_key] = (stat_key, value)
    return value


def openai_identity(profile):
    from .connector import account
    codex_home = (os.environ.get("CODEX_HOME") or "").strip() if profile is None else str(profile).strip()
    path = (Path(codex_home).expanduser() / "auth.json") if codex_home else (Path.home() / ".codex" / "auth.json")
    def detect():
        info, _ = account._detect_openai(profile)
        return info.get("id") if info else None
    return _cached_identity("openai", path, id(account._detect_openai), detect)


def anthropic_identity(profile):
    from .connector import account
    cfg_dir = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip() if profile is None else str(profile).strip()
    path = (Path(cfg_dir).expanduser() / ".claude.json") if cfg_dir else (Path.home() / ".claude.json")
    def detect():
        info, _ = account._detect_anthropic(profile)
        return info.get("id") if info else None
    return _cached_identity("anthropic", path, id(account._detect_anthropic), detect)


def local_identity(cfg):
    profile = profile_directory(cfg)
    if cfg.get("kind") == "codex" or (cfg["lyra_provider"] == "openai" and cfg.get("account_report")):
        return openai_identity(profile)
    if cfg.get("kind") == "claude" or (cfg["lyra_provider"] == "anthropic" and cfg.get("account_report")):
        target = "" if cfg.get("kind") == "claude" and cfg.get("profile") == "host" else profile
        return anthropic_identity(target)
    if not profile or cfg["lyra_provider"] != "google":
        return None
    for path, field in ((profile / "antigravity-cli" / "antigravity-oauth-token", "id_token_email"),
                        (profile / "google_accounts.json", "active")):
        try:
            with path.open(encoding="utf-8") as source:
                value = json.load(source).get(field)
            if isinstance(value, str) and value.strip():
                normalized = value.strip().lower()
                normalized.encode("utf-8")
                return normalized
        except (OSError, ValueError, AttributeError, RecursionError):
            continue
    return None


def _normalized_metrics(rows):
    metrics = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        rem = row.get("remaining_pct")
        used = row.get("used_pct")
        if not isinstance(name, str) or not name.strip():
            continue
        if isinstance(rem, bool) or isinstance(used, bool):
            continue
        if type(rem) not in (int, float) and type(used) not in (int, float):
            continue
        if type(rem) in (int, float):
            if not math.isfinite(rem) or not 0 <= rem <= 100:
                continue
            left = round(float(rem), 1)
            spent = round(float(used), 1) if type(used) in (int, float) and math.isfinite(used) and 0 <= used <= 100 else round(100.0 - left, 1)
        else:
            if not math.isfinite(used) or not 0 <= used <= 100:
                continue
            spent = round(float(used), 1)
            left = round(100.0 - spent, 1)
        metric = dict(name=name.strip()[:40], remaining_pct=left, used_pct=spent)
        group = row.get("group")
        if isinstance(group, str) and group.strip():
            metric["group"] = group.strip()[:32]
        reset = row.get("resets_at")
        if isinstance(reset, str) and reset.strip() and not reset.strip().startswith("1970-01-01"):
            metric["resets_at"] = reset.strip()[:64]
        metrics.append(metric)
        if len(metrics) == 12:
            return metrics
    if not metrics:
        raise ValueError("no metrics")
    return metrics


def parse_metrics(raw):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid quota output")
    if "usages" in data or any(k in data for k in ("limit_5h", "limit_7d", "limit_month_total", "limit_month_code")):
        return parse_kimi_usages(data)
    if isinstance(data.get("metrics"), list) and "command" not in data:
        return _normalized_metrics(data["metrics"])
    groups = data["command"]["data"]["groups"]
    metrics = []
    for group in groups:
        for bucket in group["buckets"]:
            fraction = bucket.get("remaining_fraction")
            if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
                continue
            name, category = BUCKETS.get(bucket.get("id"), (bucket.get("name"), group.get("name")))
            if not isinstance(name, str) or not name.strip():
                continue
            left = round(fraction * 100, 1)
            metric = dict(name=name.strip()[:40], remaining_pct=left, used_pct=round(100 - left, 1))
            if isinstance(category, str) and category.strip():
                metric["group"] = category.strip()[:32]
            reset = bucket.get("reset_time")
            if isinstance(reset, str) and reset.strip() and not reset.strip().startswith("1970-01-01"):
                metric["resets_at"] = reset.strip()[:64]
            metrics.append(metric)
            if len(metrics) == 12:
                return metrics
    if not metrics:
        raise ValueError("no metrics")
    return metrics


def command(cfg):
    argv = list(cfg["quota_cmd"])
    profile = cfg.get("profile_dir")
    if profile and cfg.get("profile_arg"):
        argv.extend((cfg["profile_arg"], str(profile)))
    return argv, provider_environment(cfg)


_FRAC_RE = re.compile(r"\.(\d+)(?=(?:[+-]|$))")


def _parse_reset_timestamp(raw):
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.isdigit():
        return float(int(cleaned))
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    cleaned = _FRAC_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), cleaned, count=1)
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.timestamp()


def _sample_period_ended(sample, wall_now):
    for metric in sample.metrics or ():
        if not isinstance(metric, dict):
            continue
        reset_ts = _parse_reset_timestamp(metric.get("resets_at"))
        if reset_ts is not None and reset_ts <= wall_now:
            return True
    return False


@dataclass
class Sample:
    metrics: list
    measured: float
    timestamp: float
    account_id: str | None = field(default=None, repr=False)


@dataclass
class Entry:
    next_poll: float = 0
    worker: threading.Thread | None = None
    sample: Sample | None = None
    error: str = ""


class QuotaCache:
    def __init__(self, *, runner=None, clock=time.monotonic, wall=time.time):
        self.runner, self.clock, self.wall = runner or self.poll, clock, wall
        self.lock = threading.Lock()
        self.entries = {}
        self.profiles = {}
        self.children = set()
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
            for child in self.children:
                child.kill()

    def poll(self, cfg):
        argv, env = command(cfg)
        with subprocess.Popen(argv, cwd=cfg["workspace"], env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            with self.lock:
                if self.closed:
                    child.kill()
                    raise OSError("quota stopped")
                self.children.add(child)
            try:
                raw, _ = child.communicate(timeout=30)
                if child.returncode:
                    raise subprocess.CalledProcessError(child.returncode, "quota")
                return parse_metrics(raw)
            except subprocess.TimeoutExpired:
                child.kill()
                raise
            finally:
                with self.lock:
                    self.children.discard(child)

    def latest(self, cfg, account_id):
        """Starts a due worker and immediately returns the last eligible measurement."""
        if not cfg.get("quota_cmd"):
            return None, "disabled"
        profile = (cfg["lyra_provider"], profile_directory(cfg) or cfg["handle"])
        key = ("account", cfg["lyra_provider"], account_id) if account_id else ("profile", *profile)
        with self.lock:
            if self.closed:
                return None, "stopped"
            now = self.clock()
            entry = self.entries.setdefault(key, Entry())
            previous = self.profiles.get(profile)
            if previous is None or previous[0] != key:
                # After a switch, require a new sample even if this identity already has a cache entry.
                self.profiles[profile] = (key, entry.sample if previous else None)
            generation = self.profiles[profile]
            if entry.worker is None and now >= entry.next_poll:
                entry.next_poll = now + cfg.get("quota_interval_seconds", 180)
                entry.worker = threading.Thread(target=self._run, args=(cfg, account_id, profile, generation, entry),
                                                name="legatus-quota", daemon=False)
                entry.worker.start()
            sample = entry.sample
            if sample and (now - sample.measured >= MAX_AGE or sample is generation[1]
                           or _sample_period_ended(sample, self.wall())):
                sample = None
            return sample, entry.error or ("ready" if sample else "waiting")

    def _run(self, cfg, account_id, profile, generation, entry):
        sample = None
        error = ""
        try:
            if local_identity(cfg) != account_id:
                error = "identity changed"
            else:
                metrics = self.runner(cfg)
                sample = Sample(metrics, self.clock(), self.wall())
        except subprocess.TimeoutExpired:
            error = "timeout"
        except subprocess.CalledProcessError:
            error = "nonzero exit"
        except OSError:
            error = "unavailable"
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            error = "invalid quota output"
        finally:
            if local_identity(cfg) != account_id:
                error = "identity changed"
            with self.lock:
                if self.profiles.get(profile) is not generation:
                    error = "identity changed"
                if error == "identity changed":
                    entry.sample = None
                elif sample:
                    entry.sample = sample
                entry.error, entry.worker = error, None
            if error and not self.closed:
                logging.getLogger(__name__).warning("Quota poll for %s: %s", cfg["handle"], error)
