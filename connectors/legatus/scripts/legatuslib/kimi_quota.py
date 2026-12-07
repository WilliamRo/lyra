"""Zero-token Moonshot / Pool #3 quota helper using KIMI_CODE_HOME credentials.

Reads the operator-logged-in credentials and region from ``KIMI_CODE_HOME`` in
process and calls ``GET <region_base>/usages`` directly. Tokens, secrets, paths
and raw HTTP responses are never logged or emitted on error.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import ssl
import sys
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
    parts = urllib.parse.urlsplit(cleaned)
    host = (parts.hostname or "").lower()
    if not host or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("invalid Kimi API base URL")
    if parts.scheme == "https":
        return cleaned
    if parts.scheme == "http" and host in LOOPBACK_HOSTS:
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


def resolve_profile_endpoint(home, env=None):
    """Resolve (<usage_url>, <candidate_storage_names>, <fallback_api_key>) for KIMI_CODE_HOME."""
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

    names = []
    expected_name = resolve_oauth_storage_name(resolve_oauth_key(eff_oauth_host, base_url))
    names.append(expected_name)
    if cfg_key and not (env_base_url or env_oauth_host):
        explicit_name = resolve_oauth_storage_name(cfg_key)
        if explicit_name not in names:
            names.append(explicit_name)
    return f"{base_url}/usages", names, fallback_api_key


def read_access_token(home, storage_names, fallback_api_key=None):
    """Read an existing bearer token from <KIMI_CODE_HOME>/credentials/<name>.json without logging."""
    cred_dir = Path(home).expanduser().resolve() / "credentials"
    for name in storage_names:
        path = cred_dir / f"{name}.json"
        if not path.exists() or path.is_symlink() or not path.is_file() or path.resolve() != path:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if isinstance(data, dict):
            token = data.get("access_token")
            if isinstance(token, str) and token.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in token):
                return token.strip()
    if isinstance(fallback_api_key, str) and fallback_api_key.strip() and not any(
        ord(c) < 32 or ord(c) == 127 for c in fallback_api_key
    ):
        return fallback_api_key.strip()
    raise ValueError("Kimi credentials unavailable")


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
            metric["resets_at"] = reset.strip()[:64]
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


def fetch_usage(env=None, *, timeout=10, ca_bundle=None):
    """Query Moonshot /usages in-process using KIMI_CODE_HOME without emitting LLM tokens or secrets."""
    home_raw = _env_value(env, "KIMI_CODE_HOME")
    if not home_raw:
        raise ValueError("KIMI_CODE_HOME not set")
    home = Path(home_raw).expanduser()
    if not home.is_dir():
        raise ValueError("KIMI_CODE_HOME directory missing")
    url, storage_names, fallback_api_key = resolve_profile_endpoint(home, env=env)
    token = read_access_token(home, storage_names, fallback_api_key=fallback_api_key)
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
            "User-Agent": "legatus-kimi-quota/1",
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise ValueError(f"quota endpoint HTTP {code}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise ValueError("quota endpoint unreachable") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("quota response too large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("invalid quota output") from None
    return parse_kimi_usages(payload)


def main(argv=None):
    """CLI entrypoint for quota_cmd: print sanitized metrics JSON on stdout and exit."""
    try:
        metrics = fetch_usage()
    except Exception:
        return 1
    sys.stdout.write(json.dumps({"metrics": metrics}, separators=(",", ":"), ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0
