"""Zero-token Grok / xAI unified credits helper using <grok_home>/auth.json.

Reads an existing valid access JWT from ``<grok_home>/auth.json`` in-process
without modifying files, refreshing tokens, or ever logging tokens, refresh
tokens, user identifiers, emails, or raw HTTP responses.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import ssl
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


PINNED_HOST = "cli-chat-proxy.grok.com"
PINNED_PATH = "/v1/billing"
BILLING_URL = f"https://{PINNED_HOST}{PINNED_PATH}?format=credits"
ISSUER_PREFIX = "https://auth.x.ai::"
USER_AGENT = "legatus-grok-quota/1"
DEFAULT_TIMEOUT = 20
MAX_RESPONSE_BYTES = 65536
MAX_AUTH_BYTES = 262144
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

PERIOD_NAMES = {
    "USAGE_PERIOD_TYPE_WEEKLY": "Weekly window",
    "USAGE_PERIOD_TYPE_MONTHLY": "Monthly window",
    "USAGE_PERIOD_TYPE_DAILY": "Daily window",
    "USAGE_PERIOD_TYPE_FIVE_HOUR": "5-hour window",
}

_JWT_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
_FRAC_RE = re.compile(r"\.(\d+)(?=(?:[+-]|$))")


class GrokQuotaError(ValueError):
    """Fixed, secret-free diagnostic error raised on Grok auth/fetch/parse failures."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _env_value(env, key):
    if env is None:
        env = os.environ
    if os.name == "nt":
        target = key.upper()
        for k, v in env.items():
            if isinstance(k, str) and k.upper() == target and isinstance(v, str) and v.strip():
                return v.strip()
        return None
    val = env.get(key)
    return val.strip() if isinstance(val, str) and val.strip() else None


def parse_iso_timestamp(raw):
    """Parse an offset-aware ISO-8601 timestamp (trailing Z -> +00:00, fraction -> 6 digits) into Unix seconds."""
    if not isinstance(raw, str):
        raise GrokQuotaError("grok-quota: invalid timestamp")
    text = raw.strip()
    if not text:
        raise GrokQuotaError("grok-quota: invalid timestamp")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    text = _FRAC_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text, count=1)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise GrokQuotaError("grok-quota: invalid timestamp") from None
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise GrokQuotaError("grok-quota: invalid timestamp")
    return dt.timestamp()


def _resolve_home_dir(env):
    if env is None:
        try:
            home = Path.home()
        except RuntimeError:
            raise GrokQuotaError("grok-quota: home directory unavailable") from None
        if not str(home).strip():
            raise GrokQuotaError("grok-quota: home directory unavailable")
        return home
    if os.name == "nt":
        userprofile = _env_value(env, "USERPROFILE")
        if userprofile:
            return Path(userprofile).expanduser()
        drive = _env_value(env, "HOMEDRIVE")
        homepath = _env_value(env, "HOMEPATH")
        if drive and homepath:
            return Path(drive + homepath).expanduser()
    home_val = _env_value(env, "HOME")
    if not home_val:
        raise GrokQuotaError("grok-quota: home directory unavailable")
    return Path(home_val).expanduser()


def _resolve_cfg_home(cfg):
    profile = cfg.get("profile_dir")
    name = cfg.get("profile_env") or "GROK_HOME"
    configured = cfg.get("env") or {}
    if os.name == "nt":
        configured = {k.upper(): v for k, v in configured.items() if isinstance(k, str)}
        name = name.upper()
    if name in configured:
        raw = configured[name]
        if not isinstance(raw, str) or not raw.strip():
            return None
        selected = Path(raw.strip()).expanduser()
        if not selected.is_absolute() and cfg.get("workspace") is not None:
            selected = Path(cfg["workspace"]) / selected
        selected = selected.resolve()
        if profile is not None and cfg.get("profile_arg"):
            try:
                if selected != Path(profile).expanduser().resolve():
                    raise GrokQuotaError("grok-quota: conflicting profile settings")
            except OSError:
                raise GrokQuotaError("grok-quota: conflicting profile settings") from None
        return selected
    if profile is not None:
        return Path(profile).expanduser()
    return None


def resolve_grok_home(env=None, *, grok_home=None, profile_env=None, cfg=None):
    """Resolve the Grok CLI home directory matching Legatus session profile selection."""
    if grok_home is not None:
        if not isinstance(grok_home, (str, Path)):
            raise GrokQuotaError("grok-quota: invalid home path")
        cleaned = str(grok_home).strip()
        if not cleaned:
            raise GrokQuotaError("grok-quota: invalid home path")
        return Path(cleaned).expanduser()
    if cfg is not None:
        cfg_home = _resolve_cfg_home(cfg)
        if cfg_home is not None:
            return cfg_home
    if profile_env:
        env_home = _env_value(env, profile_env)
        if env_home:
            return Path(env_home).expanduser()
    env_home = _env_value(env, "GROK_HOME")
    if env_home:
        return Path(env_home).expanduser()
    return _resolve_home_dir(env) / ".grok"


def _read_private_auth_bytes(auth_path):
    try:
        info = auth_path.lstat()
    except OSError:
        raise GrokQuotaError("grok-quota: auth file missing") from None
    if stat.S_ISLNK(info.st_mode):
        raise GrokQuotaError("grok-quota: auth file must not be a symlink")
    if not stat.S_ISREG(info.st_mode):
        raise GrokQuotaError("grok-quota: auth file must be a regular file")
    if os.name == "nt":
        from . import config
        try:
            config.check_private(auth_path)
        except Exception:
            raise GrokQuotaError("grok-quota: auth file permissions too open") from None
        if info.st_size > MAX_AUTH_BYTES:
            raise GrokQuotaError("grok-quota: auth file too large")
        try:
            with auth_path.open("rb") as handle:
                raw = handle.read(MAX_AUTH_BYTES + 1)
        except OSError:
            raise GrokQuotaError("grok-quota: auth file unreadable") from None
        if len(raw) > MAX_AUTH_BYTES:
            raise GrokQuotaError("grok-quota: auth file too large")
        return raw

    uid = os.getuid()
    if info.st_uid != uid:
        raise GrokQuotaError("grok-quota: auth file owner mismatch")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise GrokQuotaError("grok-quota: auth file permissions too open")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(auth_path), flags)
    except OSError:
        raise GrokQuotaError("grok-quota: auth file unreadable") from None
    try:
        finfo = os.fstat(fd)
        if not stat.S_ISREG(finfo.st_mode):
            raise GrokQuotaError("grok-quota: auth file must be a regular file")
        if finfo.st_uid != uid or (stat.S_IMODE(finfo.st_mode) & 0o077):
            raise GrokQuotaError("grok-quota: auth file permissions too open")
        if finfo.st_size > MAX_AUTH_BYTES:
            raise GrokQuotaError("grok-quota: auth file too large")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(MAX_AUTH_BYTES + 1)
    except GrokQuotaError:
        raise
    except OSError:
        raise GrokQuotaError("grok-quota: auth file unreadable") from None
    finally:
        if fd != -1:
            os.close(fd)
    if len(raw) > MAX_AUTH_BYTES:
        raise GrokQuotaError("grok-quota: auth file too large")
    return raw


def read_access_token(home, *, now=None):
    """Read the latest unexpired OIDC JWT from <home>/auth.json without touching secrets."""
    auth_path = Path(home).expanduser() / "auth.json"
    raw = _read_private_auth_bytes(auth_path)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise GrokQuotaError("grok-quota: invalid auth file") from None
    if not isinstance(doc, dict):
        raise GrokQuotaError("grok-quota: invalid auth file")

    now_ts = time.time() if now is None else float(now)
    best_exp = None
    best_token = None
    for entry_key, entry in doc.items():
        if not (isinstance(entry_key, str) and entry_key.startswith(ISSUER_PREFIX) and isinstance(entry, dict)):
            continue
        token = entry.get("key")
        expires_raw = entry.get("expires_at")
        if not isinstance(token, str) or not _JWT_RE.fullmatch(token):
            continue
        try:
            exp_ts = parse_iso_timestamp(expires_raw)
        except GrokQuotaError:
            continue
        if exp_ts <= now_ts:
            continue
        if best_exp is None or exp_ts > best_exp:
            best_exp = exp_ts
            best_token = token
    if best_token is None:
        raise GrokQuotaError("grok-quota: no valid auth entry")
    return best_token


def validate_endpoint_url(url):
    """Verify URL uses pinned Grok billing endpoint or a loopback test server with format=credits."""
    if not isinstance(url, str) or not url.strip() or any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise GrokQuotaError("grok-quota: endpoint URL refused")
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host or parts.username is not None or parts.password is not None or parts.fragment:
        raise GrokQuotaError("grok-quota: endpoint URL refused")
    query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if query_pairs != [("format", "credits")]:
        raise GrokQuotaError("grok-quota: endpoint URL refused")
    if parts.scheme == "https" and host == PINNED_HOST and parts.path == PINNED_PATH and parts.port is None:
        return url
    if parts.scheme in ("http", "https") and host in LOOPBACK_HOSTS:
        return url
    raise GrokQuotaError("grok-quota: endpoint URL refused")


def parse_grok_credits(payload, *, now=None):
    """Validate and map GET /v1/billing?format=credits JSON into a single Lyra metric."""
    if not isinstance(payload, dict):
        raise GrokQuotaError("grok-quota: invalid quota output")
    cfg = payload.get("config")
    if not isinstance(cfg, dict):
        raise GrokQuotaError("grok-quota: invalid quota output")
    if cfg.get("isUnifiedBillingUser") is not True:
        raise GrokQuotaError("grok-quota: unified billing required")

    pct = cfg.get("creditUsagePercent")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        raise GrokQuotaError("grok-quota: invalid usage percent")
    pct_val = float(pct)
    if not math.isfinite(pct_val) or not 0.0 <= pct_val <= 100.0:
        raise GrokQuotaError("grok-quota: invalid usage percent")

    period = cfg.get("currentPeriod")
    if not isinstance(period, dict):
        raise GrokQuotaError("grok-quota: invalid billing period")
    period_type = period.get("type")
    if not isinstance(period_type, str) or period_type not in PERIOD_NAMES:
        raise GrokQuotaError("grok-quota: unknown billing period type")
    name = PERIOD_NAMES[period_type]

    end_raw = period.get("end")
    if not isinstance(end_raw, str) or not end_raw.strip():
        raise GrokQuotaError("grok-quota: invalid billing period end")
    end_str = end_raw.strip()
    end_ts = parse_iso_timestamp(end_str)
    now_ts = time.time() if now is None else float(now)
    if end_ts <= now_ts:
        raise GrokQuotaError("grok-quota: billing period ended")

    used_pct = round(pct_val, 1)
    remaining_pct = round(100.0 - pct_val, 1)
    metric = {
        "name": name,
        "remaining_pct": remaining_pct,
        "used_pct": used_pct,
        "resets_at": end_str[:64],
    }

    product_usage = cfg.get("productUsage")
    if isinstance(product_usage, list) and product_usage and isinstance(product_usage[0], dict):
        product = product_usage[0].get("product")
        if isinstance(product, str) and product.strip():
            metric["group"] = product.strip()[:32]

    return [metric]


def fetch_usage(
    env=None,
    *,
    grok_home=None,
    profile_env=None,
    cfg=None,
    endpoint_url=None,
    timeout=DEFAULT_TIMEOUT,
    ca_bundle=None,
    now=None,
):
    """Query Grok unified billing credits in-process without emitting secrets or raw bodies."""
    url = validate_endpoint_url(BILLING_URL if endpoint_url is None else endpoint_url)
    home = resolve_grok_home(env=env, grok_home=grok_home, profile_env=profile_env, cfg=cfg)
    token = read_access_token(home, now=now)

    handlers = [_NoRedirectHandler()]
    if url.startswith("https://"):
        ctx = ssl.create_default_context(cafile=str(ca_bundle) if ca_bundle else None)
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (301, 302, 303, 307, 308):
            raise GrokQuotaError("grok-quota: redirect refused") from None
        raise GrokQuotaError(f"grok-quota: endpoint HTTP {code}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise GrokQuotaError("grok-quota: endpoint unreachable") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise GrokQuotaError("grok-quota: response too large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise GrokQuotaError("grok-quota: invalid quota output") from None
    return parse_grok_credits(payload, now=now)


def main(argv=None):
    """CLI entrypoint for quota_cmd: print sanitized metrics JSON on stdout and exit."""
    parser = argparse.ArgumentParser(
        prog="legatus grok-quota",
        description="Query Grok unified credits without starting a turn.",
    )
    parser.add_argument(
        "--grok-home", "--home", "--profile-dir", "--config-dir",
        dest="grok_home",
        default=None,
        help="Grok profile directory containing auth.json",
    )
    parser.add_argument(
        "--profile-env",
        dest="profile_env",
        default="GROK_HOME",
        help="Environment variable naming the Grok profile directory",
    )
    args = parser.parse_args(argv)
    try:
        metrics = fetch_usage(grok_home=args.grok_home, profile_env=args.profile_env)
    except GrokQuotaError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    except Exception:
        sys.stderr.write("grok-quota: failed\n")
        return 1
    sys.stdout.write(json.dumps({"metrics": metrics}, separators=(",", ":"), ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0
