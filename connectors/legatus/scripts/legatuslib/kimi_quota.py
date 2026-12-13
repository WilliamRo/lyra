"""Zero-token Moonshot / Pool #3 quota helper using KIMI_CODE_HOME credentials.

Reads the operator-logged-in credentials and region from ``KIMI_CODE_HOME`` in
process, renews expiring grants in the same profile, and calls ``GET <region_base>/usages`` directly. Tokens, secrets, paths
and raw HTTP responses are never logged or emitted on error.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import ssl
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


MAINLAND_OAUTH_HOST = "https://auth.kimi.com"
MAINLAND_BASE_URL = "https://api.kimi.com/coding/v1"
GLOBAL_OAUTH_HOST = "https://auth.kimi.ai"
GLOBAL_BASE_URL = "https://api.kimi.ai/coding/v1"
REGION_PROFILES = {
    "mainland-cn": (MAINLAND_OAUTH_HOST, MAINLAND_BASE_URL),
    "global": (GLOBAL_OAUTH_HOST, GLOBAL_BASE_URL),
}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_RESPONSE_BYTES = 65536
REFRESH_MARGIN = 30
# Public identifier of the CLI OAuth device client. The grant has no client secret.
OAUTH_CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"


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


def resolve_oauth_key(oauth_host, base_url):
    """Compute the Kimi CLI v2.9.0 OAuth key name for an (oauthHost, baseUrl) pair."""
    host = (oauth_host or MAINLAND_OAUTH_HOST).strip().rstrip("/")
    base = (base_url or MAINLAND_BASE_URL).strip().rstrip("/")
    if host == MAINLAND_OAUTH_HOST and base == MAINLAND_BASE_URL:
        return "oauth/kimi-code"
    payload = json.dumps({"oauthHost": host, "baseUrl": base}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "oauth/kimi-code-env-" + hashlib.sha256(payload).hexdigest()[:16]


def resolve_oauth_storage_name(oauth_key):
    """Map a Kimi OAuth key to its sanitized filename stem under credentials/."""
    key = (oauth_key or "oauth/kimi-code").strip()
    if key in ("kimi-code", "oauth/kimi-code"):
        name = "kimi-code"
    elif key.startswith("oauth/") and len(key) > 6:
        name = key[6:]
    else:
        name = key
    if not name or Path(name).name != name or name.startswith(".") or "/" in name or "\\" in name:
        raise ValueError("invalid OAuth storage name")
    return name


def _validate_base_url(raw):
    if not isinstance(raw, str) or not raw.strip() or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ValueError("invalid Kimi API base URL")
    cleaned = raw.strip().rstrip("/")
    if any(ch.isspace() or ch in "\\?#" for ch in cleaned):
        raise ValueError("invalid Kimi endpoint")
    try:
        parts = urllib.parse.urlsplit(cleaned)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        raise ValueError("invalid Kimi endpoint") from None
    if port == 0 or "%" in parts.netloc or parts.netloc.endswith(":"):
        raise ValueError("invalid Kimi endpoint")
    if not host or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("invalid Kimi API base URL")
    if parts.scheme == "https":
        return cleaned
    if parts.scheme == "http" and host in LOOPBACK_HOSTS:
        authority = "[::1]" if host == "::1" else host
        if port is not None:
            authority += f":{port}"
        if parts.netloc.lower() == authority:
            return cleaned
    raise ValueError("Kimi API base URL must use HTTPS")


def _load_toml(text):
    try:
        import tomllib
    except ModuleNotFoundError:
        try:
            import tomli as tomllib
        except ModuleNotFoundError:
            raise ValueError("Kimi config.toml parsing requires Python 3.11+") from None
    return tomllib.loads(text)


def _profile(home, env):
    """Resolve usage URL, candidates, API-key fallback and grant URL in one pass."""
    resolved_home = Path(home).expanduser().resolve()
    marker_region = None
    region_path = resolved_home / "region"
    if region_path.exists() and not region_path.is_symlink() and region_path.is_file():
        try:
            text = region_path.read_text(encoding="utf-8").strip()
            if text in REGION_PROFILES:
                marker_region = text
        except (OSError, UnicodeError):
            pass

    cfg_base_url = None
    cfg_key = None
    cfg_oauth_host = None
    fallback_api_key = None
    cfg_path = resolved_home / "config.toml"
    if cfg_path.exists() and not cfg_path.is_symlink() and cfg_path.is_file() and cfg_path.resolve() == cfg_path:
        try:
            raw_toml = cfg_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            doc = {}
        else:
            try:
                doc = _load_toml(raw_toml)
            except ValueError as exc:
                if "Python 3.11+" in str(exc):
                    raise
                doc = {}
        providers = doc.get("providers") if isinstance(doc, dict) else None
        if isinstance(providers, dict):
            prov = providers.get("managed:kimi-code")
            if not isinstance(prov, dict):
                prov = next(
                    (
                        v for v in providers.values()
                        if isinstance(v, dict) and v.get("type") == "kimi" and ("oauth" in v or "base_url" in v)
                    ),
                    None,
                )
            if isinstance(prov, dict):
                raw_base = prov.get("base_url")
                if isinstance(raw_base, str) and raw_base.strip():
                    cfg_base_url = raw_base.strip().rstrip("/")
                raw_api = prov.get("api_key")
                if isinstance(raw_api, str) and raw_api.strip():
                    fallback_api_key = raw_api.strip()
                oauth = prov.get("oauth")
                if isinstance(oauth, dict):
                    if isinstance(oauth.get("key"), str) and oauth["key"].strip():
                        cfg_key = oauth["key"].strip()
                    host_val = oauth.get("oauth_host") or oauth.get("oauthHost")
                    if isinstance(host_val, str) and host_val.strip():
                        cfg_oauth_host = host_val.strip().rstrip("/")

    env_base_url = _env_value(env, "KIMI_CODE_BASE_URL")
    env_oauth_host = _env_value(env, "KIMI_CODE_OAUTH_HOST") or _env_value(env, "KIMI_OAUTH_HOST")

    if env_base_url:
        base_url = env_base_url.rstrip("/")
    elif cfg_base_url:
        base_url = cfg_base_url
    elif marker_region:
        base_url = REGION_PROFILES[marker_region][1]
    elif cfg_oauth_host:
        matched = next((b for oh, b in REGION_PROFILES.values() if oh == cfg_oauth_host), MAINLAND_BASE_URL)
        base_url = matched
    else:
        base_url = MAINLAND_BASE_URL

    base_url = _validate_base_url(base_url)

    eff_oauth_host = (env_oauth_host.rstrip("/") if env_oauth_host else cfg_oauth_host)
    if not eff_oauth_host:
        if marker_region:
            eff_oauth_host = REGION_PROFILES[marker_region][0]
        else:
            eff_oauth_host = next((oh for oh, b in REGION_PROFILES.values() if b == base_url), MAINLAND_OAUTH_HOST)

    eff_oauth_host = _validate_base_url(eff_oauth_host)
    if (urllib.parse.urlsplit(eff_oauth_host).scheme == "http"
            and urllib.parse.urlsplit(base_url).hostname not in LOOPBACK_HOSTS):
        raise ValueError("Kimi OAuth endpoint must use HTTPS")

    names = []
    expected_name = resolve_oauth_storage_name(resolve_oauth_key(eff_oauth_host, base_url))
    names.append(expected_name)
    if cfg_key and not (env_base_url or env_oauth_host):
        explicit_name = resolve_oauth_storage_name(cfg_key)
        if explicit_name not in names:
            names.append(explicit_name)
    return f"{base_url}/usages", names, fallback_api_key, f"{eff_oauth_host}/api/oauth/token"


def resolve_profile_endpoint(home, env=None):
    """Keep the original three-item profile interface, without reading credentials."""
    try:
        return _profile(home, env)[:3]
    except (OSError, RuntimeError, UnicodeError):
        raise ValueError("Kimi profile unavailable") from None


def _existing_bearer(value):
    # Preserve the CLI reader's established whitespace and precedence rules.
    if isinstance(value, str) and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return value.strip()
    return None


def _valid_token(value):
    return isinstance(value, str) and bool(value) and value.isascii() and all("!" <= ch <= "~" for ch in value)


def _snapshot(path):
    """Read only the selected regular file. Retain the exact bytes for the pre-replace check."""
    if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Kimi credential file unavailable")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        raw = stream.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("invalid Kimi credential file")
    data = json.loads(raw.decode("utf-8"))
    token = _existing_bearer(data.get("access_token")) if isinstance(data, dict) else None
    if not token:
        raise ValueError("invalid Kimi credential file")
    data["access_token"] = token
    return raw, data


def _credential(home, storage_names, fallback_api_key):
    cred_dir = Path(home).expanduser().resolve() / "credentials"
    for name in storage_names:
        if not isinstance(name, str) or not name or "/" in name or "\\" in name or ":" in name:
            continue
        path = cred_dir / f"{name}.json"
        try:
            raw, data = _snapshot(path)
        except (OSError, RuntimeError, ValueError):
            continue
        return path, raw, data
    fallback = _existing_bearer(fallback_api_key)
    if fallback:
        return None, None, {"access_token": fallback}
    raise ValueError("Kimi credentials unavailable")


def read_access_token(home, storage_names, fallback_api_key=None):
    """Read the first available bearer without requesting or writing new credentials."""
    try:
        return _credential(home, storage_names, fallback_api_key)[2]["access_token"]
    except (OSError, RuntimeError, ValueError):
        raise ValueError("Kimi credentials unavailable") from None


def _parse_ratio(raw):
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            val = float(raw.strip())
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(val) or not 0.0 <= val <= 1.0:
        return None
    return val


def parse_kimi_usages(payload):
    """Map Moonshot /usages payload to exact Pool #3 metric names."""
    if not isinstance(payload, dict):
        raise ValueError("invalid quota output")
    usages = payload["usages"] if "usages" in payload else payload
    if not isinstance(usages, dict):
        raise ValueError("invalid quota output")

    def entry_metric(key, label):
        entry = usages.get(key)
        if not isinstance(entry, dict):
            return None
        ratio = _parse_ratio(entry.get("used_ratio"))
        if ratio is None:
            return None
        used = round(ratio * 100.0, 1)
        left = round(100.0 - used, 1)
        metric = {"name": label, "remaining_pct": left, "used_pct": used}
        reset = entry.get("reset_time")
        if isinstance(reset, str) and reset.strip() and not reset.strip().startswith("1970-01-01"):
            # The server's diagnostic text must never be forwarded as a reset time.
            from .quota import _parse_reset_timestamp  # quota also imports this provider parser
            stamp = reset.strip()
            if len(stamp) <= 64 and _parse_reset_timestamp(stamp) is not None:
                metric["resets_at"] = stamp
        return metric

    metrics = []
    for key, label in (("limit_5h", "5-hour window"), ("limit_7d", "Weekly window")):
        m = entry_metric(key, label)
        if m is not None:
            metrics.append(m)
    monthly = entry_metric("limit_month_total", "Monthly window") or entry_metric("limit_month_code", "Monthly window")
    if monthly is not None:
        metrics.append(monthly)
    if not metrics:
        raise ValueError("no metrics")
    return metrics


class _QuotaError(ValueError):
    """Only fixed diagnostics are allowed at the quota command boundary."""


def _request(url, timeout, ca_bundle, *, access=None, refresh=None):
    headers = {"Accept": "application/json", "User-Agent": "legatus-kimi-quota/1"}
    body = None
    if refresh is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token", "client_id": OAUTH_CLIENT_ID, "refresh_token": refresh,
        }).encode("ascii")
    req = urllib.request.Request(url, data=body, headers=headers)
    if access is not None:
        req.add_unredirected_header("Authorization", f"Bearer {access}")
    handlers = [_NoRedirectHandler()]
    if urllib.parse.urlsplit(url).hostname in LOOPBACK_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    if req.type == "https":
        ctx = ssl.create_default_context(cafile=str(ca_bundle) if ca_bundle else None)
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code, None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise _QuotaError("Kimi response too large")
    return resp.status, json.loads(raw.decode("utf-8"))


def _expiring(data):
    expiry = data.get("expires_at")
    if expiry is None:
        return False  # Older profiles can still recover through the single 401 retry.
    if isinstance(expiry, bool) or not math.isfinite(float(expiry)):
        raise _QuotaError("invalid Kimi credential expiry")
    return float(expiry) - time.time() < REFRESH_MARGIN


def _save_rotation(path, original, data):
    encoded = (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        raise _QuotaError("Kimi credentials too large")
    fd, tmp = tempfile.mkstemp(prefix=".kimi-quota-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            if os.name == "nt":
                from .connector import store
                store._private_windows_file(tmp)
            else:
                os.fchmod(stream.fileno(), 0o600)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        # Login and metadata edits may happen outside the refresh lock.
        if _snapshot(path)[0] != original:
            return None
        os.replace(tmp, path)
        return encoded, data
    finally:
        Path(tmp).unlink(missing_ok=True)


def _refresh(path, original, url, timeout, ca_bundle):
    # Share the CLI's per-credential lock across the grant and the atomic replacement.
    from .host import exclusive
    lock = path.with_suffix(".lock")
    if lock.resolve() != lock or lock.is_symlink():
        raise _QuotaError("Kimi profile lock unavailable")
    with exclusive(lock):
        raw, data = _snapshot(path)
        if raw != original:
            return raw, data
        refresh = data.get("refresh_token")
        if not _valid_token(refresh):
            raise _QuotaError("Kimi login required")
        started = time.time()
        status, grant = _request(url, timeout, ca_bundle, refresh=refresh)
        # Preserve unrelated edits without discarding a single-use renewal. If an
        # edit races fsync, restage once from the latest file without another POST.
        for _ in range(2):
            latest, current = _snapshot(path)
            if current.get("refresh_token") != refresh or current["access_token"] != data["access_token"]:
                return latest, current
            if status != 200 or not isinstance(grant, dict) or "error" in grant:
                raise _QuotaError("Kimi refresh rejected")
            ttl = grant.get("expires_in")
            if (not _valid_token(grant.get("access_token")) or not _valid_token(grant.get("refresh_token"))
                    or type(ttl) is not int or not 0 < ttl <= 2**31 - 1):
                raise _QuotaError("invalid Kimi refresh response")
            current.update(access_token=grant["access_token"], refresh_token=grant["refresh_token"],
                           expires_at=started + ttl, expires_in=ttl)
            saved = _save_rotation(path, latest, current)
            if saved is not None:
                return saved
        raise _QuotaError("Kimi credentials changed during refresh")


def fetch_usage(env=None, *, timeout=10, ca_bundle=None):
    """Renew on expiry and allow one recovery attempt if the usage endpoint rejects a bearer."""
    try:
        home_raw = _env_value(env, "KIMI_CODE_HOME")
        if not home_raw or not Path(home_raw).expanduser().is_dir():
            raise _QuotaError("KIMI_CODE_HOME unavailable")
        url, names, fallback, token_url = _profile(home_raw, env)
        path, original, data = _credential(home_raw, names, fallback)
        if path is not None and _expiring(data):
            original, data = _refresh(path, original, token_url, timeout, ca_bundle)
        status, payload = _request(url, timeout, ca_bundle, access=data["access_token"])
        if status == 401 and path is not None:
            _, data = _refresh(path, original, token_url, timeout, ca_bundle)
            status, payload = _request(url, timeout, ca_bundle, access=data["access_token"])
        if status != 200:
            raise _QuotaError(f"quota endpoint HTTP {status}")
        return parse_kimi_usages(payload)
    except _QuotaError:
        raise
    except Exception:
        # Filesystem, TLS, parser and HTTP client exceptions may contain paths, bodies or header values.
        pass
    raise ValueError("Kimi quota unavailable")


def main(argv=None):
    """CLI entrypoint for quota_cmd: print sanitized metrics JSON on stdout and exit."""
    try:
        metrics = fetch_usage()
    except Exception:
        return 1
    sys.stdout.write(json.dumps({"metrics": metrics}, separators=(",", ":"), ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0
