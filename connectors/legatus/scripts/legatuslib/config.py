"""Load host-owned settings and put connector state in the Legatus namespace."""
import errno
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import stat
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit

from .connector import check_url, store
from .events import DEFAULT_SHOW_PROGRAM_NAMES
from .guardrails import DEFAULT_TOOL_SILENCE_SECONDS
from .local_pool import check_loopback_url, validate_config as validate_local_pool


KIMI_PROVIDERS = frozenset({"kimi", "kimi-code", "moonshot"})
DEFAULT_LYRA_PROVIDERS = {
    "agy": "google", "google": "google", "anthropic": "anthropic", "claude": "anthropic", "openai": "openai", "codex": "openai",
    "grok": "xai", "xai": "xai",
    "qwen": "qwen", "qwen-code": "qwen", "qwen4": "qwen",
    "kimi": "moonshot", "kimi-code": "moonshot", "moonshot": "moonshot",
}
DEFAULT_PROVIDER_COMMANDS = {
    "grok": ["grok", "agent", "--no-leader", "--leader-socket", "{session_dir}/leader.sock", "stdio"],
    "xai": ["grok", "agent", "--no-leader", "--leader-socket", "{session_dir}/leader.sock", "stdio"],
    "kimi": ["kimi", "acp"],
    "kimi-code": ["kimi", "acp"],
    "moonshot": ["kimi", "acp"],
}
RESERVED_ENV = frozenset({
    "LYRA_LEGATUS_STATE_DIR", "LYRA_LEGATUS_CONFIG", "LYRA_LINK_STATE_DIR",
    "GROK_SESSION_ID", "GROK_AGENT",
    "KIMI_CODE_SESSION_ID", "KIMI_CODE_WORKSPACE_ID", "KIMI_SESSION_ID", "KIMI_CODE_UPDATE_REEXEC",
})
NONINTERACTIVE_GIT_ENV = {
    "GCM_INTERACTIVE": "never",
    "GIT_TERMINAL_PROMPT": "0",
}


def noninteractive_git_env(base=None, *, override=True):
    """Return an env dict with non-interactive Git/GCM vars so background children never pop up prompts."""
    env = dict(os.environ if base is None else base)
    if override:
        drop = {k for k in env if k.upper() in NONINTERACTIVE_GIT_ENV}
        for k in drop:
            del env[k]
        env.update(NONINTERACTIVE_GIT_ENV)
    else:
        existing = {k.upper() for k in env}
        for k, v in NONINTERACTIVE_GIT_ENV.items():
            if k not in existing:
                env[k] = v
    return env


def expand_argv(argv, directory):
    session_dir = str(directory)
    expanded = []
    for arg in argv:
        if "{session_dir}" not in arg:
            expanded.append(arg)
        elif arg == "{session_dir}":
            expanded.append(session_dir)
        elif arg.startswith(("{session_dir}/", "{session_dir}\\")):
            expanded.append(str(directory / Path(arg[len("{session_dir}") + 1:])))
        else:
            expanded.append(arg.replace("{session_dir}", session_dir))
    return expanded


def is_kimi(cfg_or_provider, lyra_provider=None):
    """Return True if a session config or provider identity uses the native Kimi adapter."""
    if isinstance(cfg_or_provider, dict):
        provider = cfg_or_provider.get("provider")
        lyra_provider = cfg_or_provider.get("lyra_provider")
    else:
        provider = cfg_or_provider
    return provider in KIMI_PROVIDERS or lyra_provider == "moonshot"


CLAUDE_API_ENV = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL", "API_TIMEOUT_MS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
})


# Native CLI runtime variables may come from the host. Credentials and endpoint
# settings have their own allowlist and may also be supplied by the operator.
_CLAUDE_RUNTIME_ENV = frozenset({
    "PATH", "PATHEXT", "SHELL", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
    "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
    "USER", "USERNAME", "LOGNAME", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "PYTHONUTF8",
})


_CLAUDE_TRANSPORT_ENV = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
})
_HOME_ENV = frozenset({"HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"})


def claude_guest_env(env):
    # Apply after merging provider settings too. Never copy the worker CLI environment.
    allowed = _CLAUDE_RUNTIME_ENV | _HOME_ENV | {
        "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    }
    return {**{key: value for key, value in env.items() if key.upper() in allowed},
            "DISABLE_UPDATES": "1", "DISABLE_AUTOUPDATER": "1", "DISABLE_AUTO_COMPACT": "1",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}


def claude_api_variable(key):
    return key in CLAUDE_API_ENV or re.fullmatch(r"ANTHROPIC_DEFAULT_[A-Z0-9_]+_MODEL", key) is not None


def valid_api_endpoint(value):
    if not value or not value.isprintable() or any(c.isspace() for c in value) or any(c in value for c in "\\?#"):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname
        if not host or url.username is not None or url.password is not None or url.query or url.fragment:
            return False
        # Reject ambiguous authorities (including trailing text after an IPv6 literal).
        if not re.fullmatch(r"(?:\[[0-9a-fA-F:.]+\]|[\w.-]+)(?::[0-9]+)?", url.netloc) or url.port == 0:
            return False
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            dns = host.removesuffix(".").encode("idna").decode("ascii")
            if len(dns) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I)
                                          for label in dns.split(".")):
                return False
            addr = None
        return url.scheme == "https" or (url.scheme == "http" and (host == "localhost" or bool(addr and addr.is_loopback)))
    except ValueError:
        return False


def provider_environment(cfg):
    """Use the same profile and environment precedence for ACP, Codex, and quota subprocesses."""
    env = noninteractive_git_env()
    configured = cfg.get("env", {})
    profile_env = cfg.get("profile_env")
    if os.name == "nt":
        configured = {k.upper(): v for k, v in configured.items()}
        profile_env = profile_env.upper() if profile_env else None
    if cfg.get("profile_dir") and profile_env:
        env[profile_env] = str(cfg["profile_dir"])
    env.update(configured)
    if cfg.get("provider") in ("agy", "google") or cfg.get("lyra_provider") == "google":
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    if cfg.get("provider") in ("grok", "xai") or cfg.get("lyra_provider") == "xai":
        env["GROK_DISABLE_AUTOUPDATER"] = "1"
    if is_kimi(cfg):
        env["KIMI_CODE_NO_AUTO_UPDATE"] = "1"
        env["KIMI_CLI_NO_AUTO_UPDATE"] = "1"
    excluded = RESERVED_ENV
    api_key = cfg.get("auth_mode") == "api_key"
    if cfg.get("kind") == "codex":
        excluded = excluded | {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
        env = {k: v for k, v in env.items() if not k.upper().startswith("CLAUDE_CODE_")}
        if not api_key:
            excluded = excluded | {"OPENAI_API_KEY", "CODEX_API_KEY"}
        if cfg.get("profile_dir"):
            env["CODEX_HOME"] = str(cfg["profile_dir"])
    elif cfg.get("kind") == "claude":
        excluded = excluded | {
            "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_CONFIG_DIR",
            "CLAUDECODE", "OPENAI_API_KEY", "CODEX_API_KEY",
        }
        if api_key:
            result = {k: v for k, v in os.environ.items() if k.upper() in _CLAUDE_RUNTIME_ENV}
            # Claude and pathlib can prefer different home variables on Windows.
            # Always launch against exactly the operator home used by preflight.
            if cfg.get("profile") != "host":
                for key in ("HOME", "USERPROFILE"):
                    if key in os.environ:
                        result[key] = os.environ[key]
                if not result.get("HOME") and cfg.get("profile_dir"):
                    result["HOME"] = str(cfg["profile_dir"])
        else:
            result = {}
        for key, value in env.items():
            upper = key.upper()
            if api_key:
                if upper in _CLAUDE_TRANSPORT_ENV:
                    result[key] = value
                    continue
                if not claude_api_variable(upper):
                    continue
                if upper == "ANTHROPIC_BASE_URL" and not valid_api_endpoint(value):
                    raise ValueError("invalid ANTHROPIC_BASE_URL")
                key = upper
            elif upper in excluded or upper.startswith("CLAUDE_CODE_"):
                continue
            if upper not in ("CLAUDE_CONFIG_DIR", "DISABLE_UPDATES", "DISABLE_AUTOUPDATER", "DISABLE_AUTO_COMPACT"):
                result[key] = value
        if cfg.get("profile") == "host":
            home = str(Path.home().resolve())
            result = {k: v for k, v in result.items() if k.upper() not in _HOME_ENV}
            result["HOME"] = home
            if os.name == "nt":
                result["USERPROFILE"] = home
        if cfg.get("profile_dir"):
            result["CLAUDE_CONFIG_DIR"] = str(cfg["profile_dir"])
        result["DISABLE_UPDATES"] = "1"
        result["DISABLE_AUTOUPDATER"] = "1"
        # DISABLE_AUTO_COMPACT is only stripped, never set (Task #439): Legatus compacts between
        # turns, so one long turn could fill the context and leave the session stuck.
        return noninteractive_git_env(result) if api_key else result
    result = {k: v for k, v in env.items() if k.upper() not in excluded}
    return noninteractive_git_env(result) if api_key else result


def _reject_kimi_auto_flags(tokens):
    for tok in tokens:
        if (tok in ("-y", "--yolo", "--auto")
                or tok.startswith(("--yolo=", "--auto="))
                or re.fullmatch(r"-[A-Za-z]*y[A-Za-z]*", tok)):
            raise ValueError("Kimi auto-approval flags (-y, --yolo, --auto) are forbidden")


def kimi_home_dir(cfg):
    """Resolve the isolated KIMI_CODE_HOME directory for a Kimi session config."""
    configured = cfg.get("env") or {}
    if os.name == "nt":
        configured = {k.upper(): v for k, v in configured.items()}
    value = configured.get("KIMI_CODE_HOME")
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        path = Path(stripped).expanduser()
        if not path.is_absolute() and cfg.get("workspace") is not None:
            path = Path(cfg["workspace"]) / path
        return path.resolve()
    profile_env = cfg.get("profile_env")
    if os.name == "nt" and isinstance(profile_env, str):
        profile_env = profile_env.upper()
    if profile_env == "KIMI_CODE_HOME" and cfg.get("profile_dir") is not None:
        return Path(cfg["profile_dir"]).expanduser().resolve()
    return None


def _parse_kimi_pattern(pattern):
    if not isinstance(pattern, str):
        raise ValueError("Kimi config.toml has invalid [permission] rule pattern")
    trimmed = pattern.strip()
    if not trimmed:
        raise ValueError("Kimi config.toml has invalid [permission] rule pattern")
    open_idx = trimmed.find("(")
    if open_idx == -1:
        return trimmed, None
    if not trimmed.endswith(")"):
        raise ValueError("Kimi config.toml has invalid [permission] rule pattern")
    tool_name = trimmed[:open_idx]
    arg_pattern = trimmed[open_idx + 1:-1]
    if not tool_name:
        raise ValueError("Kimi config.toml has invalid [permission] rule pattern")
    return tool_name, (arg_pattern if arg_pattern else None)


def _load_toml(text):
    try:
        import tomllib
    except ModuleNotFoundError:
        try:
            import tomli as tomllib
        except ModuleNotFoundError:
            raise ValueError("Kimi config.toml parsing requires Python 3.11+") from None
    try:
        return tomllib.loads(text)
    except ValueError:
        raise ValueError("Kimi config.toml is invalid or unreadable") from None


def check_kimi_profile(cfg):
    """Verify Kimi profile config.toml keeps manual mode and gates Write/Edit via ask rules."""
    home = kimi_home_dir(cfg)
    if home is None:
        raise ValueError("Kimi requires an isolated profile_dir (KIMI_CODE_HOME)")
    if not home.is_dir():
        raise ValueError("Kimi profile directory missing")
    resolved_home = home.resolve()
    cfg_path = resolved_home / "config.toml"
    try:
        is_regular = cfg_path.exists() and not cfg_path.is_symlink() and cfg_path.is_file() and cfg_path.resolve() == cfg_path
    except OSError:
        is_regular = False
    if not is_regular:
        raise ValueError("Kimi config.toml missing or redirected")
    try:
        raw_toml = cfg_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ValueError("Kimi config.toml is invalid or unreadable") from None
    doc = _load_toml(raw_toml)
    if not isinstance(doc, dict):
        raise ValueError("Kimi config.toml is invalid or unreadable")
    mode = doc.get("default_permission_mode")
    if mode is not None and mode != "manual":
        raise ValueError("Kimi config.toml sets default_permission_mode != manual")
    if doc.get("yolo") not in (None, False) or doc.get("default_yolo") not in (None, False):
        raise ValueError("Kimi config.toml enables yolo auto-approval")
    perm = doc.get("permission")
    if not isinstance(perm, dict):
        if "permissions" in doc:
            raise ValueError("Kimi config.toml uses [permissions] (ignored by Kimi 2.9.0); use singular [[permission.ask]] with tool = 'Write' and tool = 'Edit'")
        raise ValueError("Kimi config.toml missing [permission] ask rules for Write and Edit")
    if "dangerous_command_guard" in perm and type(perm["dangerous_command_guard"]) is not bool:
        raise ValueError("Kimi config.toml has invalid [permission] dangerous_command_guard")
    covered = set()
    for key, forced_decision in (("rules", None), ("deny", "deny"), ("allow", "allow"), ("ask", "ask")):
        raw_entries = perm.get(key)
        if raw_entries is None:
            continue
        if not isinstance(raw_entries, list):
            raise ValueError("Kimi config.toml [permission] rules must be TOML array tables ([[permission.ask]]), not a single table")
        entries = raw_entries
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("Kimi config.toml [permission] rules must be TOML tables ([[permission.ask]] tool = 'Write' / 'Edit'), not bare strings")
            decision = forced_decision if forced_decision is not None else entry.get("decision")
            if decision not in ("allow", "deny", "ask"):
                raise ValueError("Kimi config.toml has invalid [permission] rule decision")
            scope = entry.get("scope", "user")
            if scope not in ("turn-override", "session-runtime", "project", "user"):
                raise ValueError("Kimi config.toml has invalid [permission] rule scope")
            reason = entry.get("reason")
            if reason is not None and not isinstance(reason, str):
                raise ValueError("Kimi config.toml has invalid [permission] rule reason")
            tool = entry.get("tool")
            match = entry.get("match")
            pattern = entry.get("pattern")
            if tool is not None:
                if not isinstance(tool, str):
                    raise ValueError("Kimi config.toml has invalid [permission] rule pattern")
                if match is not None and not isinstance(match, str):
                    raise ValueError("Kimi config.toml has invalid [permission] rule pattern")
                if match is None and pattern is not None and not isinstance(pattern, str):
                    raise ValueError("Kimi config.toml has invalid [permission] rule pattern")
                arg_pat = match if isinstance(match, str) else (pattern if isinstance(pattern, str) else None)
                eff_pat = f"{tool}({arg_pat})" if arg_pat is not None else tool
            else:
                eff_pat = pattern
            tool_name, arg_pattern = _parse_kimi_pattern(eff_pat)
            if decision == "allow" and tool_name.lower() in ("*", "write", "edit"):
                raise ValueError("Kimi config.toml allows Write or Edit without asking")
            if decision == "ask" and scope in ("user", "project") and arg_pattern is None:
                if tool_name == "*":
                    covered.update(("Write", "Edit"))
                elif tool_name in ("Write", "Edit"):
                    covered.add(tool_name)
    if covered != {"Write", "Edit"}:
        raise ValueError("Kimi config.toml missing unconditional [permission] ask rules for Write and Edit")
    return "manual mode with Write/Edit ask rules"


def _explicit_token(provider, key):
    """Return (value, was_set). Explicit null is allowed. Omitted keys are not set."""
    if key not in provider:
        return None, False
    value = provider[key]
    if value is None:
        return None, True
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{key} must be a nonempty printable string or null")
    if key == "profile_env" and "=" in value:
        raise ValueError(f"{key} must be an environment variable name or null")
    if key == "profile_env" and value.upper() in RESERVED_ENV:
        raise ValueError(f"{key} cannot name a reserved environment variable")
    return value, True


_SYNCED_DIR_PARTS = frozenset({
    "google drive", "icloud drive", "iclouddrive", "mobile documents", "cloudstorage",
})


def _synced_path_reason(path):
    if any("dropbox" in s.lower() or s.lower().startswith(("onedrive", "googledrive"))
           or s.lower() in _SYNCED_DIR_PARTS for s in path.parts):
        return "host configuration and state require a non-synced directory"
    for key in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        raw = os.environ.get(key)
        if raw:
            base = Path(raw).expanduser().resolve()
            if path.is_relative_to(base):
                return "synced host directory"
    return None


def is_synced_path(value):
    """Return True when value resolves inside a cloud-synced directory (Dropbox/OneDrive/iCloud/Google Drive)."""
    return _synced_path_reason(Path(value).expanduser().resolve()) is not None


def local_path(value):
    path = Path(value).expanduser().resolve()
    reason = _synced_path_reason(path)
    if reason is not None:
        raise ValueError(reason)
    return path


def workspace_path(value):
    """Resolve an owner-configured workspace path without forbidding synced directories."""
    return Path(value).expanduser().resolve()


def _check_macos_acl(path, owner_uid, allow_read):
    import ctypes
    import uuid
    # Apple's ls emits one numbered ACE per line with -e. Escape filenames
    # and keep the child locale fixed so untrusted names never become records.
    listing = subprocess.run(["/bin/ls", "-ldneb", str(path)], env={"LC_ALL": "C"},
                             capture_output=True, timeout=5)
    rows = listing.stdout.splitlines()
    if listing.returncode or listing.stderr or not rows or (b"+" in rows[0][:11] and len(rows) == 1):
        raise ValueError("unable to verify Claude settings ACL")
    if len(rows) == 1:
        return
    # -n prints UUIDs, avoiding ambiguous names in an ACL entry.
    trusted = set()
    uid_to_uuid = ctypes.CDLL("/usr/lib/libSystem.B.dylib").mbr_uid_to_uuid
    for uid in (owner_uid, 0):
        identifier = (ctypes.c_ubyte * 16)()
        if uid_to_uuid(ctypes.c_uint32(uid), identifier) != 0:
            raise ValueError("unable to verify Claude ACL identity")
        trusted.add(str(uuid.UUID(bytes=bytes(identifier))).encode("ascii"))
    read_rights = {b"read", b"list", b"execute", b"search", b"readattr", b"readextattr", b"readsecurity",
                   b"file_inherit", b"directory_inherit", b"limit_inherit", b"only_inherit"}
    for row in rows[1:]:
        ace = re.fullmatch(rb"\s*\d+: ([a-fA-F0-9-]{36}) (?:inherited )?(allow|deny) (.*)", row)
        if not ace:
            raise ValueError("unrecognized Claude settings ACL")
        subject, action, rights = ace.groups()
        if action == b"allow" and subject.lower() not in trusted:
            if not allow_read or not set(rights.split(b",")).issubset(read_rights):
                raise ValueError("unsafe Claude settings ACL")


def check_private(path, directory=False, control_socket=False, *, allow_public_read=False, check_extended_acl=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISSOCK if control_socket else stat.S_ISREG
    if not expected(info.st_mode):
        raise ValueError(f"unexpected file type: {path}")
    if os.name != "nt":
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & (0o022 if allow_public_read else 0o077):
            raise ValueError(f"expected owner-only permissions: {path}")
        if sys.platform == "darwin" and (allow_public_read or check_extended_acl):
            _check_macos_acl(path, info.st_uid, allow_public_read)
        return
    # Windows mode bits do not represent permissions. Inspect SIDs through .NET.
    script = """
$ErrorActionPreference='Stop'
$p=$env:LEGATUS_ACL_PATH
if ([IO.Directory]::Exists($p)) { $a=[IO.Directory]::GetAccessControl($p) } else { $a=[IO.File]::GetAccessControl($p) }
$me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$trusted=@($me,'S-1-5-18','S-1-5-32-544')
if ($trusted -notcontains $a.GetOwner([Security.Principal.SecurityIdentifier]).Value) { exit 1 }
foreach ($r in $a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
  if ($r.AccessControlType -eq 'Allow' -and $trusted -notcontains $r.IdentityReference.Value) {
    if ($env:LEGATUS_ACL_PUBLIC_READ -ne '1') { exit 1 }
    $writes=[Security.AccessControl.FileSystemRights]'Write,Delete,DeleteSubdirectoriesAndFiles,ChangePermissions,TakeOwnership'
    if ([int64]$r.FileSystemRights -band ([int64]$writes -bor 0x50000000)) { exit 1 }
  }
}
"""
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            stdin=subprocess.DEVNULL,
                            env={**os.environ, "LEGATUS_ACL_PATH": str(path),
                                 "LEGATUS_ACL_PUBLIC_READ": "1" if allow_public_read else "0"}, capture_output=True,
                            timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise ValueError(f"expected a private owner ACL: {path}")


_DEFAULT_CHECK_PRIVATE = check_private


def runtime(cfg):
    kind = cfg.get("kind")
    if kind == "claude":
        return "claude-stream-json"
    if kind == "codex":
        return "codex-app-server"
    if kind == "openai_local":
        return "openai-local-http"
    return "acp"


def session_filename(cfg):
    kind = cfg.get("kind")
    if kind == "claude":
        return "claude-session.json"
    if kind == "codex":
        return "codex-session.json"
    if kind == "openai_local":
        return "openai-local-session.json"
    return "acp-session.json"


def config_path():
    return local_path(os.environ.get("LYRA_LEGATUS_CONFIG", "~/.config/lyra-legatus/host.json"))


def state_dir():
    return local_path(os.environ.get("LYRA_LEGATUS_STATE_DIR", "~/.local/share/lyra-legatus"))


def private_directory(path):
    if path.resolve() != path:
        raise ValueError(f"redirected directory: {path}")
    if not path.parent.exists():
        private_directory(path.parent)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        check_private(path, directory=True)
    else:
        if os.name == "nt":
            _secure_directory(path)
        else:
            path.chmod(0o700)
            check_private(path, directory=True)
    return path


def _stat_tuple(info):
    if os.name != "nt":
        return (info.st_mtime_ns, info.st_size, info.st_dev, info.st_ino)
    return (info.st_mtime_ns, info.st_size)


def _read_settings_with_stat(path):
    target = Path(path)
    check_private(target)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"unexpected file type: {target}") from None
        raise
    try:
        fh = os.fdopen(fd, "rb")
    except Exception:
        os.close(fd)
        raise
    with fh:
        before = os.fstat(fh.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"unexpected file type: {target}")
        if os.name != "nt" and check_private is _DEFAULT_CHECK_PRIVATE:
            if before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) & 0o077:
                raise ValueError(f"expected owner-only permissions: {target}")
        raw = fh.read()
        after = os.fstat(fh.fileno())
    cfg = json.loads(raw.decode("utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError("expected an object in host.json")
    st_before, st_after = _stat_tuple(before), _stat_tuple(after)
    return cfg, (st_after if st_before == st_after else st_before)


def settings_json(path):
    cfg, _ = _read_settings_with_stat(path)
    return cfg


def read_host():
    return settings_json(config_path())


_DEFAULT_SETTINGS_JSON = settings_json
_DEFAULT_READ_HOST = read_host


def stat_host_file(path=None):
    """Return lightweight stat tuple for host.json without reading contents."""
    try:
        target = config_path() if path is None else Path(path)
        return _stat_tuple(target.stat())
    except (OSError, ValueError, RuntimeError):
        return None


def read_host_with_stat(path=None):
    """Read host.json alongside a stat tuple bound to the loaded file handle."""
    target = config_path() if path is None else Path(path)
    if path is None and read_host is not _DEFAULT_READ_HOST:
        pre_stat = stat_host_file(target)
        doc = read_host()
        st = pre_stat if pre_stat is not None else stat_host_file(target)
    elif settings_json is not _DEFAULT_SETTINGS_JSON:
        pre_stat = stat_host_file(target)
        doc = settings_json(target)
        st = pre_stat if pre_stat is not None else stat_host_file(target)
    else:
        doc, st = _read_settings_with_stat(target)
    loaded_at = int(time.time())
    return doc, target, st, loaded_at


DEFAULT_DRAIN_SECONDS = 600


def drain_seconds(cfg):
    seconds = cfg.get("drain_seconds", DEFAULT_DRAIN_SECONDS)
    if type(seconds) is not int or seconds < 0:
        raise ValueError("drain_seconds must be a nonnegative integer")
    return seconds


def compact_threshold(value):
    if value is not None and (type(value) is not int or not 50 <= value <= 95):
        raise ValueError("auto_compact_pct must be an integer from 50 to 95, or null")
    return value


_AUTO_UPGRADE_REMOTE_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]{0,63}$")
_SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9._@][A-Za-z0-9._@-]{0,127}$")
_AUTO_UPGRADE_KEYS = frozenset({
    "enabled", "source", "fetch", "remote", "fetch_timeout_seconds", "quiet_seconds",
    "check_interval_seconds", "jitter_seconds", "max_backoff_seconds", "probation_seconds",
    "restart_mode", "service_name", "systemd_scope",
})


def _int_range(raw, key, default, lo, hi):
    value = raw.get(key, default)
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"auto_upgrade.{key} must be an integer from {lo} to {hi}")
    return value


def validate_systemd_scope(scope):
    if scope not in ("user", "system"):
        raise ValueError("auto_upgrade.systemd_scope must be 'user' or 'system'")
    return scope


def auto_upgrade_config(cfg):
    """Validate optional host.json auto_upgrade settings (default disabled)."""
    raw = cfg.get("auto_upgrade") if isinstance(cfg, dict) else None
    if raw is None:
        return {
            "enabled": False,
            "source": None,
            "fetch": True,
            "remote": "origin",
            "fetch_timeout_seconds": 60,
            "quiet_seconds": 120,
            "check_interval_seconds": 300,
            "jitter_seconds": 60,
            "max_backoff_seconds": 3600,
            "probation_seconds": 180,
            "restart_mode": "service",
            "service_name": None,
            "systemd_scope": "user",
        }
    if not isinstance(raw, dict):
        raise ValueError("auto_upgrade must be an object")
    unknown = sorted(set(raw) - _AUTO_UPGRADE_KEYS)
    if unknown:
        raise ValueError(f"unknown auto_upgrade setting: {', '.join(unknown)}")
    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("auto_upgrade.enabled must be a boolean")
    fetch = raw.get("fetch", True)
    if type(fetch) is not bool:
        raise ValueError("auto_upgrade.fetch must be a boolean")
    raw_source = raw.get("source")
    source = None
    if raw_source is not None:
        if not isinstance(raw_source, str) or not raw_source.strip() or "\x00" in raw_source:
            raise ValueError("auto_upgrade.source must be a nonempty path string")
        source = str(local_path(raw_source))
    elif enabled:
        raise ValueError("auto_upgrade.source is required when auto_upgrade.enabled is true")
    raw_remote = raw.get("remote")
    if raw_remote is None:
        remote = "origin"
    else:
        if not isinstance(raw_remote, str) or not _AUTO_UPGRADE_REMOTE_RE.fullmatch(raw_remote):
            raise ValueError("auto_upgrade.remote must be a valid Git remote name")
        remote = raw_remote
    fetch_timeout = _int_range(raw, "fetch_timeout_seconds", 60, 10, 300)
    quiet_seconds = _int_range(raw, "quiet_seconds", 120, 30, 3600)
    check_interval = _int_range(raw, "check_interval_seconds", 300, 60, 86400)
    jitter_seconds = _int_range(raw, "jitter_seconds", 60, 0, 600)
    max_backoff = _int_range(raw, "max_backoff_seconds", 3600, 300, 86400)
    if max_backoff < check_interval:
        raise ValueError("auto_upgrade.max_backoff_seconds must be at least check_interval_seconds")
    probation_seconds = _int_range(raw, "probation_seconds", 180, 30, 3600)
    restart_mode = raw.get("restart_mode", "service")
    if restart_mode not in ("service", "stage_only"):
        raise ValueError("auto_upgrade.restart_mode must be 'service' or 'stage_only'")
    service_name = raw.get("service_name")
    if service_name is not None:
        if not isinstance(service_name, str) or not _SERVICE_NAME_RE.fullmatch(service_name):
            raise ValueError("auto_upgrade.service_name must be a valid service identifier")
    return {
        "enabled": enabled,
        "source": source,
        "fetch": fetch,
        "remote": remote,
        "fetch_timeout_seconds": fetch_timeout,
        "quiet_seconds": quiet_seconds,
        "check_interval_seconds": check_interval,
        "jitter_seconds": jitter_seconds,
        "max_backoff_seconds": max_backoff,
        "probation_seconds": probation_seconds,
        "restart_mode": restart_mode,
        "service_name": service_name,
        "systemd_scope": validate_systemd_scope(raw.get("systemd_scope", "user")),
    }


def _full_access_senders(value):
    if (not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value)
            or len(value) != len(set(value)) or "owner" not in value or not set(value) <= {"owner", "agent"}):
        raise ValueError("full_access_senders must be a unique list containing 'owner' and optionally 'agent'")
    return list(value)


def _min_turns(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("auto_compact_min_turns must be a nonnegative integer")
    return value


def _max_turn_seconds(value):
    if value is not None and (type(value) is not int or value < 60):
        raise ValueError("max_turn_seconds must be an integer of at least 60, or null")
    return value


def _guardrails_flag(value):
    if value is not None and type(value) is not bool:
        raise ValueError("guardrails must be a boolean")
    return value


def _watchdog_triage_flag(value):
    if value is not None and type(value) is not bool:
        raise ValueError("watchdog_triage must be a boolean or null")
    return value


def _watchdog_triage_seconds(value):
    if value is not None and (type(value) is not int or value < 60):
        raise ValueError("watchdog_triage_seconds must be an integer of at least 60")
    return value


def _watchdog_triage_timeout(value):
    if value is not None and (type(value) is not int or not 15 <= value <= 300):
        raise ValueError("watchdog_triage_timeout_seconds must be an integer from 15 to 300")
    return value


def _watchdog_silence_flag(value):
    if value is not None and type(value) is not bool:
        raise ValueError("watchdog_silence must be a boolean or null")
    return value


def _watchdog_silence_seconds(value, key):
    if value is not None and (type(value) is not int or not 60 <= value <= 86400):
        raise ValueError(f"{key} must be an integer from 60 to 86400, or null")
    return value


def _coalesce_limit(value):
    if value is not None and (type(value) is not int or not 1 <= value <= 10):
        raise ValueError("coalesce_limit must be an integer between 1 and 10")
    return value


def _report_local_activity(value):
    if value is not None and type(value) is not bool:
        raise ValueError("report_local_activity must be a boolean")
    return value


OPENAI_LOCAL_FORBIDDEN_KEYS = (
    "command", "args", "profile", "profile_dir", "profile_arg", "profile_env",
)
OPENAI_LOCAL_EFFORTS = ("Off", "Low", "Medium", "High")
OPENAI_LOCAL_THINKING_MODES = (
    "auto",
    "qwen_chat_template",
    "reasoning_effort",
    "both",
    "none",
)


def _overlay(row, provider, key, default=None):
    return row[key] if key in row else provider.get(key, default)


def _validate_api_key_env(row, provider):
    name = _overlay(row, provider, "api_key_env")
    if name is None:
        return None
    if not isinstance(name, str):
        raise ValueError("api_key_env must be a string or null")
    if (
        not name
        or name != name.strip()
        or "=" in name
        or any(ch.isspace() or ch == "\x00" for ch in name)
        or not name.isprintable()
        or name in RESERVED_ENV
        or name.upper() in RESERVED_ENV
        or name.upper().startswith("LYRA_LEGATUS_")
    ):
        raise ValueError("api_key_env must be a valid non-reserved environment variable name")
    return name


def _validate_openai_local(row, provider):
    for key in OPENAI_LOCAL_FORBIDDEN_KEYS:
        if key in provider or key in row:
            raise ValueError(f"{key} is not supported for openai_local")
    if "api_key" in provider or "api_key" in row:
        raise ValueError("api_key is not supported for openai_local; use api_key_env")
    raw_base_url = _overlay(row, provider, "base_url")
    if raw_base_url is None:
        raise ValueError("openai_local requires base_url")
    base_url = check_loopback_url(raw_base_url)

    raw_model = _overlay(row, provider, "model")
    model = None
    if raw_model is not None:
        if not isinstance(raw_model, str) or not raw_model.strip() or len(raw_model.strip()) > 128 or not raw_model.strip().isprintable():
            raise ValueError("model must be a nonempty printable string of at most 128 characters")
        model = raw_model.strip()

    raw_effort = _overlay(row, provider, "default_effort")
    default_effort = "Medium" if raw_effort is None else raw_effort
    if default_effort not in OPENAI_LOCAL_EFFORTS:
        raise ValueError("default_effort must be Off, Low, Medium, or High")

    raw_mode = _overlay(row, provider, "thinking_mode")
    thinking_mode = "auto" if raw_mode is None else raw_mode
    if thinking_mode not in OPENAI_LOCAL_THINKING_MODES:
        raise ValueError(
            "thinking_mode must be auto, qwen_chat_template, reasoning_effort, both, or none"
        )

    raw_budgets = _overlay(row, provider, "thinking_budgets")
    thinking_budgets = None
    if raw_budgets is not None:
        if not isinstance(raw_budgets, dict):
            raise ValueError("thinking_budgets must be an object or null")
        norm_map = {e.lower(): e for e in OPENAI_LOCAL_EFFORTS}
        thinking_budgets = {}
        for rk, rv in raw_budgets.items():
            if not isinstance(rk, str) or rk.strip().lower() not in norm_map:
                raise ValueError("thinking_budgets keys must be Off, Low, Medium, or High")
            norm_k = norm_map[rk.strip().lower()]
            if type(rv) is not int or (rv < 0 if norm_k == "Off" else rv <= 0) or rv > 100_000_000:
                raise ValueError("thinking_budgets values must be valid integers")
            thinking_budgets[norm_k] = rv

    raw_max_tokens = _overlay(row, provider, "max_tokens")
    max_tokens = 4096 if raw_max_tokens is None else raw_max_tokens
    if type(max_tokens) is not int or not 256 <= max_tokens <= 32768:
        raise ValueError("max_tokens must be an integer from 256 to 32768")

    raw_temp = _overlay(row, provider, "temperature")
    temperature = None
    if raw_temp is not None:
        if type(raw_temp) not in (int, float) or not math.isfinite(raw_temp) or not 0.0 <= float(raw_temp) <= 2.0:
            raise ValueError("temperature must be a finite number from 0.0 to 2.0")
        temperature = float(raw_temp)

    raw_req_to = _overlay(row, provider, "request_timeout_seconds")
    request_timeout_seconds = 300 if raw_req_to is None else raw_req_to
    if type(request_timeout_seconds) is not int or not 30 <= request_timeout_seconds <= 1800:
        raise ValueError("request_timeout_seconds must be an integer from 30 to 1800")

    raw_steps = _overlay(row, provider, "max_tool_steps")
    max_tool_steps = 32 if raw_steps is None else raw_steps
    if type(max_tool_steps) is not int or not 1 <= max_tool_steps <= 128:
        raise ValueError("max_tool_steps must be an integer from 1 to 128")

    raw_ctx = _overlay(row, provider, "context_tokens")
    context_tokens = None
    if raw_ctx is not None:
        if type(raw_ctx) is not int or not 1024 <= raw_ctx <= 100_000_000:
            raise ValueError("context_tokens must be an integer from 1024 to 100000000")
        context_tokens = raw_ctx

    shell_tool = _overlay(row, provider, "shell_tool", True)
    if type(shell_tool) is not bool:
        raise ValueError("shell_tool must be a boolean")

    raw_cmd_to = _overlay(row, provider, "command_timeout_seconds")
    command_timeout_seconds = 60 if raw_cmd_to is None else raw_cmd_to
    if type(command_timeout_seconds) is not int or not 5 <= command_timeout_seconds <= 600:
        raise ValueError("command_timeout_seconds must be an integer from 5 to 600")

    return {
        "base_url": base_url,
        "model": model,
        "default_effort": default_effort,
        "thinking_mode": thinking_mode,
        "thinking_budgets": thinking_budgets,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "request_timeout_seconds": request_timeout_seconds,
        "max_tool_steps": max_tool_steps,
        "context_tokens": context_tokens,
        "shell_tool": shell_tool,
        "command_timeout_seconds": command_timeout_seconds,
    }


def validate(cfg, *, allow_empty=False, config_file=None, config_stat=None, loaded_at=None):
    from .layout import session_handle

    if "auth_mode" in cfg:
        raise ValueError("set auth_mode on a provider or session")

    drain = drain_seconds(cfg)
    upgrade_cfg = auto_upgrade_config(cfg)
    loaded_ts = int(time.time()) if loaded_at is None else int(loaded_at)
    compact_timeout = cfg.get("compact_timeout_seconds", 300)
    host_min_turns = _min_turns(cfg.get("auto_compact_min_turns"))
    host_max_turn_seconds = _max_turn_seconds(cfg.get("max_turn_seconds"))
    host_guardrails = _guardrails_flag(cfg.get("guardrails"))
    host_watchdog_triage = _watchdog_triage_flag(cfg.get("watchdog_triage"))
    host_triage_seconds = _watchdog_triage_seconds(cfg.get("watchdog_triage_seconds"))
    host_triage_timeout = _watchdog_triage_timeout(cfg.get("watchdog_triage_timeout_seconds"))
    if "watchdog_silence" in cfg:
        _watchdog_silence_flag(cfg.get("watchdog_silence"))
    if "watchdog_silence_alert_seconds" in cfg:
        _watchdog_silence_seconds(cfg.get("watchdog_silence_alert_seconds"), "watchdog_silence_alert_seconds")
    if "watchdog_silence_cancel_seconds" in cfg:
        _watchdog_silence_seconds(cfg.get("watchdog_silence_cancel_seconds"), "watchdog_silence_cancel_seconds")
    if "watchdog_silence_tool_seconds" in cfg:
        _watchdog_silence_seconds(cfg["watchdog_silence_tool_seconds"], "watchdog_silence_tool_seconds")
    host_coalesce_limit = _coalesce_limit(cfg.get("coalesce_limit"))
    host_report_local_activity = _report_local_activity(cfg.get("report_local_activity"))
    if "teammate_unrestricted" in cfg and type(cfg["teammate_unrestricted"]) is not bool:
        raise ValueError("teammate_unrestricted must be a boolean")
    host_teammate_unrestricted = cfg.get("teammate_unrestricted", False)
    if type(compact_timeout) is not int or compact_timeout < 1:
        raise ValueError("compact_timeout_seconds must be a positive integer")
    server = check_url(cfg["server"])
    policy = cfg.get("permission_policy", "read_only")
    teammate_policy = cfg.get("teammate_policy", "allow_all")
    # A ceiling only. This field never attests that an adapter can isolate a guest.
    guest_policy = cfg.get("guest_policy", "deny_all")
    policies = ("read_only", "deny_all", "workspace_write", "allow_all")
    full_policies = (*policies, "full_access")
    if policy not in full_policies or teammate_policy not in full_policies or guest_policy not in policies:
        raise ValueError("unknown permission_policy, teammate_policy or guest_policy")
    host_full_access_senders = _full_access_senders(cfg.get("full_access_senders", ["owner"]))
    roots = [workspace_path(p).resolve(strict=True) for p in cfg["workspaces"]]
    host_shared_config = {
        "permission_policy": policy,
        "teammate_policy": teammate_policy,
        "guest_policy": guest_policy,
        "teammate_unrestricted": bool(host_teammate_unrestricted),
        "full_access_senders": [k for k in ("owner", "agent") if k in host_full_access_senders],
        "auto_upgrade_enabled": bool(upgrade_cfg["enabled"]),
        "restart_mode": upgrade_cfg["restart_mode"],
        "max_turn_seconds": host_max_turn_seconds,
        "guardrail_enabled": host_guardrails,
        "drain_seconds": drain,
        "compact_timeout_seconds": compact_timeout,
        "auto_compact_min_turns": host_min_turns,
        "watchdog_triage": host_watchdog_triage,
        "watchdog_triage_seconds": host_triage_seconds,
        "watchdog_triage_timeout_seconds": host_triage_timeout,
        "watchdog_silence": bool(cfg["watchdog_silence"]) if "watchdog_silence" in cfg else True,
        "watchdog_silence_alert_seconds": cfg["watchdog_silence_alert_seconds"] if "watchdog_silence_alert_seconds" in cfg else 900,
        "watchdog_silence_cancel_seconds": cfg["watchdog_silence_cancel_seconds"] if "watchdog_silence_cancel_seconds" in cfg else 1800,
        "coalesce_limit": host_coalesce_limit,
        "report_local_activity": host_report_local_activity,
        "workspaces_count": len(roots),
    }
    disjoint_dirs = list(roots)
    def add_extra_dirs(container):
        if not isinstance(container, dict):
            return
        for key in ("additional_dirs", "additional_directories", "extra_dirs"):
            entries = container.get(key)
            if entries is None:
                continue
            if not isinstance(entries, list) or not all(isinstance(item, str) and item for item in entries):
                raise ValueError(f"{key} must be a list of nonempty path strings")
            for item in entries:
                disjoint_dirs.append(local_path(item).resolve())
        perms = container.get("permissions")
        if isinstance(perms, dict) and "additionalDirectories" in perms:
            extra = perms["additionalDirectories"]
            if extra is not None and (not isinstance(extra, list) or not all(isinstance(item, str) and item for item in extra)):
                raise ValueError("permissions.additionalDirectories must be a list of nonempty path strings")
            for item in extra or ():
                disjoint_dirs.append(local_path(item).resolve())
    add_extra_dirs(cfg)
    def auth_mode(settings, kind, default="subscription"):
        if "auth_mode" in settings and kind not in ("claude", "codex"):
            raise ValueError("auth_mode requires Claude Code or Codex")
        mode = settings.get("auth_mode", default)
        if mode not in ("subscription", "api_key"):
            raise ValueError("auth_mode must be subscription or api_key")
        return mode

    def billing_mode(settings, default=None):
        # Task #264: how the seat is billed, reported at check-in. "api" seats post usage rows when instrumented.
        mode = settings.get("billing_mode", default)
        if mode is not None and mode not in ("subscription", "api", "local"):
            raise ValueError("billing_mode must be subscription, api or local")
        return mode

    for provider in cfg["providers"].values():
        auth_mode(provider, provider.get("kind", "acp"))
        billing_mode(provider)
        add_extra_dirs(provider)
        if "teammate_unrestricted" in provider and type(provider["teammate_unrestricted"]) is not bool:
            raise ValueError("teammate_unrestricted must be a boolean")
        if "watchdog_silence" in provider:
            _watchdog_silence_flag(provider["watchdog_silence"])
        if "watchdog_silence_alert_seconds" in provider:
            _watchdog_silence_seconds(provider["watchdog_silence_alert_seconds"], "watchdog_silence_alert_seconds")
        if "watchdog_silence_cancel_seconds" in provider:
            _watchdog_silence_seconds(provider["watchdog_silence_cancel_seconds"], "watchdog_silence_cancel_seconds")
        if "watchdog_silence_tool_seconds" in provider:
            _watchdog_silence_seconds(provider["watchdog_silence_tool_seconds"], "watchdog_silence_tool_seconds")
    sessions = {}
    session_sources = {}
    for row in cfg["sessions"]:
        add_extra_dirs(row)
        handle = session_handle(row["handle"])
        if handle in sessions:
            raise ValueError("duplicate session handle")
        if "teammate_unrestricted" in row and type(row["teammate_unrestricted"]) is not bool:
            raise ValueError("teammate_unrestricted must be a boolean")
        if "watchdog_silence" in row:
            _watchdog_silence_flag(row["watchdog_silence"])
        if "watchdog_silence_alert_seconds" in row:
            _watchdog_silence_seconds(row["watchdog_silence_alert_seconds"], "watchdog_silence_alert_seconds")
        if "watchdog_silence_cancel_seconds" in row:
            _watchdog_silence_seconds(row["watchdog_silence_cancel_seconds"], "watchdog_silence_cancel_seconds")
        if "watchdog_silence_tool_seconds" in row:
            _watchdog_silence_seconds(row["watchdog_silence_tool_seconds"], "watchdog_silence_tool_seconds")
        provider_key = row["provider"]
        from .versions import name as provider_name
        provider_name(provider_key)
        provider = cfg["providers"][provider_key]
        kind = provider.get("kind", "acp")
        session_auth = auth_mode(row, kind, provider.get("auth_mode", "subscription"))
        session_billing = billing_mode(row, provider.get("billing_mode"))
        if session_billing is None and session_auth == "api_key":
            session_billing = "api"
        if kind not in ("acp", "codex", "claude", "openai_local"):
            raise ValueError("unknown provider kind")
        if "profile" in provider or "profile" in row:
            if kind != "claude":
                raise ValueError("profile is only supported for Claude Code")
            if ("profile" in provider and provider["profile"] != "host") or ("profile" in row and row["profile"] != "host"):
                raise ValueError("Claude profile must be 'host'")
        if "shared_workspace" in provider and type(provider["shared_workspace"]) is not bool:
            raise ValueError("shared_workspace must be a boolean")
        if "shared_workspace" in row and type(row["shared_workspace"]) is not bool:
            raise ValueError("shared_workspace must be a boolean")
        has_profile_dir = ("profile_dir" in provider and provider["profile_dir"] is not None) or (
            "profile_dir" in row and row["profile_dir"] is not None
        )
        has_host_profile = (provider.get("profile") == "host") or (row.get("profile") == "host")
        if kind == "claude":
            if has_profile_dir and has_host_profile:
                raise ValueError("specify either profile_dir or profile='host', not both")
            if not has_profile_dir and not has_host_profile:
                raise ValueError("Claude Code requires profile_dir or profile='host'")
        host_mode = kind == "claude" and has_host_profile
        shared_workspace = row["shared_workspace"] if "shared_workspace" in row else provider.get("shared_workspace", False)
        if (shared_workspace or provider.get("shared_workspace") is True or row.get("shared_workspace") is True) and not host_mode:
            raise ValueError("shared_workspace is only supported in Claude host mode")
        workspace = workspace_path(row["workspace"]).resolve(strict=True)
        if not workspace.is_dir() or not any(workspace.is_relative_to(root) for root in roots):
            raise ValueError("workspace outside configured roots")
        disjoint_dirs.append(workspace)
        mode = row.get("permission_policy", policy)
        if mode not in full_policies:
            raise ValueError("unknown session permission_policy")
        session_teammate_policy = row.get("teammate_policy", teammate_policy)
        if session_teammate_policy not in full_policies:
            raise ValueError("unknown session teammate_policy")
        full_access_senders = _full_access_senders(row.get("full_access_senders", host_full_access_senders))
        default_lyra = (
            "anthropic" if kind == "claude"
            else "openai" if kind == "codex"
            else DEFAULT_LYRA_PROVIDERS.get(provider_key, "local" if kind == "openai_local" else None)
        )
        lyra_provider = provider.get("lyra_provider", default_lyra)
        kimi_like = is_kimi(provider_key, lyra_provider)
        allow_compact = provider.get("compact", True)
        if type(allow_compact) is not bool:
            raise ValueError("provider compact must be a boolean")
        compact_mode = provider.get("compact_mode", "async" if kimi_like else "sync")
        if compact_mode not in ("sync", "async"):
            raise ValueError("provider compact_mode must be 'sync' or 'async'")
        default_pct = compact_threshold(provider.get("auto_compact_pct"))
        compact_pct = compact_threshold(row.get("auto_compact_pct", default_pct))
        if kind == "openai_local":
            if provider.get("enforces_read_permission") is False or row.get("enforces_read_permission") is False:
                raise ValueError("openai_local always enforces read permission")
            enforces_reads = _overlay(row, provider, "enforces_read_permission", True)
            if type(enforces_reads) is not bool or not enforces_reads:
                raise ValueError("enforces_read_permission must be True for openai_local")
        else:
            enforces_reads = provider.get("enforces_read_permission", False)
            if type(enforces_reads) is not bool:
                raise ValueError("enforces_read_permission must be a boolean")
        if kimi_like and enforces_reads:
            raise ValueError("Kimi has no verified deny_all read enforcement")
        if "lyra_provider" in provider and (not isinstance(lyra_provider, str) or not lyra_provider.strip()
                                            or len(lyra_provider) > 40 or not lyra_provider.isprintable()):
            raise ValueError("lyra_provider must be a nonempty provider name of at most 40 characters")
        openai_local_cfg = _validate_openai_local(row, provider) if kind == "openai_local" else {}
        if kind == "openai_local":
            argv = []
            args = []
        else:
            if "command" in row:
                argv = row["command"]
            elif "command" in provider or provider_key not in DEFAULT_PROVIDER_COMMANDS:
                argv = provider["command"]
            else:
                argv = list(DEFAULT_PROVIDER_COMMANDS[provider_key])
            if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
                raise ValueError("provider command must be a nonempty argv list")
            args = row.get("args", provider.get("args", []))
            if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                raise ValueError("provider args must be a string list")
        env = row.get("env", provider.get("env", {}))
        if kimi_like:
            _reject_kimi_auto_flags(argv[1:] + args)
        if not isinstance(env, dict) or not all(isinstance(k, str) and k and "=" not in k and isinstance(v, str)
                                               and "\x00" not in k + v for k, v in env.items()):
            raise ValueError("provider env must contain environment variable names and string values")
        if kind == "claude" and has_host_profile and any(k.upper() in _HOME_ENV for k in env):
            raise ValueError("Claude host mode uses the operator home")
        if kind == "claude" and session_auth == "api_key":
            child_api_env = {k.upper(): v for k, v in {**os.environ, **env}.items()}
            if "ANTHROPIC_BASE_URL" in child_api_env and not valid_api_endpoint(child_api_env["ANTHROPIC_BASE_URL"]):
                raise ValueError("invalid ANTHROPIC_BASE_URL")
        profile_dir = row.get("profile_dir", provider.get("profile_dir"))
        if kind == "claude" and session_auth == "api_key" and profile_dir:
            if not isinstance(profile_dir, (str, os.PathLike)):
                raise ValueError("invalid Claude API profile directory")
            try:
                info = Path(profile_dir).expanduser().lstat()
            except (OSError, RuntimeError, ValueError):
                raise ValueError("invalid Claude API profile directory") from None
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                raise ValueError("Claude API profile directory must not be redirected")
        profile = local_path(profile_dir) if profile_dir else None
        if kind == "openai_local":
            profile_arg, profile_env = None, None
        else:
            profile_arg, arg_set = _explicit_token(provider, "profile_arg")
            profile_env, env_set = _explicit_token(provider, "profile_env")
            grok_like = provider_key in ("grok", "xai")
            if not arg_set:
                profile_arg = None if (grok_like or kimi_like) else "--gemini-dir"
            if not env_set:
                profile_env = "GROK_HOME" if grok_like else "KIMI_CODE_HOME" if kimi_like else None
        if kind == "codex":
            if enforces_reads:
                raise ValueError("Codex has no verified deny_all read enforcement")
            if len(argv) != 2 or argv[1] != "app-server" or args or provider.get("args"):
                raise ValueError("expected exactly [codex binary, app-server] without extra arguments")
            if (arg_set and profile_arg is not None) or (env_set and profile_env != "CODEX_HOME"):
                raise ValueError("Codex profiles use CODEX_HOME")
            if any(k.upper() == "CODEX_HOME" for k in env):
                raise ValueError("use profile_dir to select the Codex profile")
            if profile is not None:
                check_private(profile, directory=True)
            if os.name == "nt":
                binary = shutil.which(argv[0])
                if binary is None or Path(binary).suffix.lower() != ".exe":
                    raise ValueError("point command[0] at the native codex.exe")
                argv = [str(Path(binary).resolve()), "app-server"]
            profile_arg, profile_env = None, "CODEX_HOME"
        if "teammate_unrestricted" in row:
            session_teammate_unrestricted = row["teammate_unrestricted"]
        elif "teammate_unrestricted" in provider:
            session_teammate_unrestricted = provider["teammate_unrestricted"]
        else:
            session_teammate_unrestricted = host_teammate_unrestricted
        allow_bypass = row.get("allow_bypass", provider.get("allow_bypass", False))
        if type(allow_bypass) is not bool:
            raise ValueError("allow_bypass must be a boolean")
        profile_mode = None
        if kind == "claude":
            if len(argv) != 1 or argv[0].startswith("-") or args or provider.get("args"):
                raise ValueError("expected a single Claude CLI binary without extra arguments")
            if any(row.get(k) or provider.get(k) for k in ("additional_dirs", "additional_directories", "extra_dirs", "permissions")):
                raise ValueError("additional directories and permission overrides are refused for Claude Code")
            if any(k.upper() == "CLAUDE_CONFIG_DIR" for k in env) or any(
                k.upper() == "CLAUDE_CONFIG_DIR" for k in provider.get("env", {})
            ):
                raise ValueError("use profile_dir to select CLAUDE_CONFIG_DIR")
            if host_mode:
                if arg_set or env_set:
                    raise ValueError("Claude host mode does not accept profile_arg or profile_env")
                if session_teammate_policy in ("allow_all", "full_access") and not session_teammate_unrestricted:
                    raise ValueError(
                        "claude_host_teammate_policy: host mode requires teammate_policy of read_only, deny_all, or workspace_write unless teammate_unrestricted is true"
                    )
                profile_mode = "host"
                profile = None
                profile_arg, profile_env = None, None
            else:
                if (arg_set and profile_arg is not None) or (env_set and profile_env != "CLAUDE_CONFIG_DIR"):
                    raise ValueError("Claude profiles use CLAUDE_CONFIG_DIR via profile_dir")
                if profile is None:
                    raise ValueError("Claude Code requires profile_dir")
                profile = profile.resolve(strict=True)
                check_private(profile, directory=True)
                profile_arg, profile_env = None, "CLAUDE_CONFIG_DIR"
        quota_cmd = provider.get("quota_cmd")
        for field in ("version_cmd", "latest_cmd"):
            value = row.get(field, provider.get(field)) if field == "version_cmd" else provider.get(field)
            if value is not None and (not isinstance(value, list) or not value or
                                      not all(isinstance(arg, str) and arg and "\x00" not in arg for arg in value)):
                raise ValueError(field + " must be a nonempty argv list")
        if quota_cmd is not None and (not isinstance(quota_cmd, list) or not quota_cmd or
                                      not all(isinstance(arg, str) and arg and "\x00" not in arg for arg in quota_cmd)):
            raise ValueError("quota_cmd must be a nonempty argv list")
        if kind == "claude":
            if quota_cmd is not None:
                raise ValueError("Claude Code uses native idle get_usage polling; do not set quota_cmd")
            if "quota_interval_seconds" in provider:
                interval = provider["quota_interval_seconds"]
                if type(interval) is not int or interval < 300:
                    raise ValueError("Claude quota_interval_seconds must be an integer of at least 300")
            elif "quota_interval_seconds" in cfg:
                host_interval = cfg["quota_interval_seconds"]
                if type(host_interval) is not int or host_interval < 60:
                    raise ValueError("quota_interval_seconds must be an integer of at least 60")
                interval = max(300, host_interval)
            else:
                interval = 300
        else:
            interval = provider.get("quota_interval_seconds", cfg.get("quota_interval_seconds", 180))
            if type(interval) is not int or interval < 60:
                raise ValueError("quota_interval_seconds must be an integer of at least 60")
        if quota_cmd and profile and not (profile_arg or profile_env):
            raise ValueError("a profile-scoped quota_cmd requires profile_arg or profile_env")
        account_report = row.get("account_report", False)
        if type(account_report) is not bool:
            raise ValueError("account_report must be a per-session boolean")
        if session_auth == "api_key" and (account_report or provider.get("account_report") is True):
            raise ValueError("api_key sessions cannot enable account_report")
        capabilities = {k: row.get(k, cfg.get(k)) for k in ("images", "files") if k in row or k in cfg}
        if any(type(v) is not bool for v in capabilities.values()):
            raise ValueError("images and files must be booleans")
        show_program_names = row.get("show_program_names", cfg.get("show_program_names", DEFAULT_SHOW_PROGRAM_NAMES))
        if type(show_program_names) is not bool:
            raise ValueError("show_program_names must be a boolean")
        prov_lp = provider.get("local_pool")
        if prov_lp is not None and not isinstance(prov_lp, dict):
            raise ValueError("provider local_pool must be an object or null")
        if "local_pool" in row:
            row_lp = row["local_pool"]
            if row_lp is None:
                merged_lp = None
            elif isinstance(row_lp, dict):
                merged_lp = {**(prov_lp or {}), **row_lp}
            else:
                raise ValueError("session local_pool must be an object or null")
        else:
            merged_lp = dict(prov_lp) if prov_lp is not None else None
        if kind == "openai_local" and isinstance(merged_lp, dict) and merged_lp.get("probe_url") is None:
            merged_lp = {**merged_lp, "probe_url": openai_local_cfg["base_url"]}
        local_pool_cfg = validate_local_pool(merged_lp, default_provider=lyra_provider)
        prov_min_turns = _min_turns(provider.get("auto_compact_min_turns"))
        row_min_turns = _min_turns(row.get("auto_compact_min_turns"))
        if row_min_turns is not None:
            session_min_turns = row_min_turns
        elif prov_min_turns is not None:
            session_min_turns = prov_min_turns
        elif host_min_turns is not None:
            session_min_turns = host_min_turns
        else:
            session_min_turns = 1 if (local_pool_cfg or kind == "openai_local") else 10
        prov_max_turn = _max_turn_seconds(provider.get("max_turn_seconds"))
        row_max_turn = _max_turn_seconds(row.get("max_turn_seconds"))
        if "max_turn_seconds" in row:
            session_max_turn_seconds = row_max_turn
        elif "max_turn_seconds" in provider:
            session_max_turn_seconds = prov_max_turn
        else:
            session_max_turn_seconds = host_max_turn_seconds
        prov_guardrails = _guardrails_flag(provider.get("guardrails"))
        row_guardrails = _guardrails_flag(row.get("guardrails"))
        if row_guardrails is not None:
            session_guardrails = row_guardrails
        elif prov_guardrails is not None:
            session_guardrails = prov_guardrails
        elif host_guardrails is not None:
            session_guardrails = host_guardrails
        else:
            session_guardrails = bool(local_pool_cfg or kind == "openai_local")
        prov_triage = _watchdog_triage_flag(provider.get("watchdog_triage"))
        row_triage = _watchdog_triage_flag(row.get("watchdog_triage"))
        if "watchdog_triage" in row:
            session_watchdog_triage = row_triage
        elif "watchdog_triage" in provider:
            session_watchdog_triage = prov_triage
        else:
            session_watchdog_triage = host_watchdog_triage
        prov_triage_sec = _watchdog_triage_seconds(provider.get("watchdog_triage_seconds"))
        row_triage_sec = _watchdog_triage_seconds(row.get("watchdog_triage_seconds"))
        session_triage_seconds = (
            row_triage_sec if row_triage_sec is not None else
            prov_triage_sec if prov_triage_sec is not None else
            host_triage_seconds if host_triage_seconds is not None else 600
        )
        prov_triage_to = _watchdog_triage_timeout(provider.get("watchdog_triage_timeout_seconds"))
        row_triage_to = _watchdog_triage_timeout(row.get("watchdog_triage_timeout_seconds"))
        session_triage_timeout = (
            row_triage_to if row_triage_to is not None else
            prov_triage_to if prov_triage_to is not None else
            host_triage_timeout if host_triage_timeout is not None else 90
        )
        # Silence protection is independent of guardrails/local_pool and defaults on for every seat.
        # Presence of the key (including explicit false/null) stops inheritance; null disables this layer.
        session_silence = bool(
            row["watchdog_silence"] if "watchdog_silence" in row else
            provider["watchdog_silence"] if "watchdog_silence" in provider else
            cfg["watchdog_silence"] if "watchdog_silence" in cfg else True
        )
        session_silence_alert = (
            row["watchdog_silence_alert_seconds"] if "watchdog_silence_alert_seconds" in row else
            provider["watchdog_silence_alert_seconds"] if "watchdog_silence_alert_seconds" in provider else
            cfg["watchdog_silence_alert_seconds"] if "watchdog_silence_alert_seconds" in cfg else 900
        )
        session_silence_cancel = (
            row["watchdog_silence_cancel_seconds"] if "watchdog_silence_cancel_seconds" in row else
            provider["watchdog_silence_cancel_seconds"] if "watchdog_silence_cancel_seconds" in provider else
            cfg["watchdog_silence_cancel_seconds"] if "watchdog_silence_cancel_seconds" in cfg else 1800
        )
        if (session_silence_alert is not None and session_silence_cancel is not None
                and session_silence_cancel <= session_silence_alert):
            raise ValueError("watchdog_silence_cancel_seconds must be greater than watchdog_silence_alert_seconds")
        session_silence_tool = (
            row["watchdog_silence_tool_seconds"] if "watchdog_silence_tool_seconds" in row else
            provider["watchdog_silence_tool_seconds"] if "watchdog_silence_tool_seconds" in provider else
            cfg["watchdog_silence_tool_seconds"] if "watchdog_silence_tool_seconds" in cfg else DEFAULT_TOOL_SILENCE_SECONDS
        )
        prov_coalesce_limit = _coalesce_limit(provider.get("coalesce_limit"))
        row_coalesce_limit = _coalesce_limit(row.get("coalesce_limit"))
        session_coalesce_limit = (
            row_coalesce_limit if row_coalesce_limit is not None else
            prov_coalesce_limit if prov_coalesce_limit is not None else
            host_coalesce_limit if host_coalesce_limit is not None else 1
        )
        prov_local_activity = _report_local_activity(provider.get("report_local_activity"))
        row_local_activity = _report_local_activity(row.get("report_local_activity"))
        session_local_activity = (
            row_local_activity if row_local_activity is not None else
            prov_local_activity if prov_local_activity is not None else
            host_report_local_activity if host_report_local_activity is not None else False
        )
        session_sources[handle] = {
            "permission_policy": "session" if "permission_policy" in row else ("host" if "permission_policy" in cfg else "default"),
            "teammate_policy": "session" if "teammate_policy" in row else ("host" if "teammate_policy" in cfg else "default"),
            "guest_policy": "host" if "guest_policy" in cfg else "default",
            "allow_bypass": "session" if "allow_bypass" in row else ("provider" if "allow_bypass" in provider else "default"),
            "teammate_unrestricted": (
                "session" if "teammate_unrestricted" in row
                else ("provider" if "teammate_unrestricted" in provider
                      else ("host" if "teammate_unrestricted" in cfg else "default"))
            ),
            "shell_tool": (
                ("session" if "shell_tool" in row else ("provider" if "shell_tool" in provider else "default"))
                if kind == "openai_local" else "default"
            ),
            "full_access_senders": "session" if "full_access_senders" in row else ("host" if "full_access_senders" in cfg else "default"),
        }
        sessions[handle] = dict(kind=kind, auth_mode=session_auth, billing_mode=session_billing, handle=handle, drain_seconds=drain, provider=provider_key, lyra_provider=lyra_provider,
                                api_key_env=_validate_api_key_env(row, provider),
                                compact=allow_compact, compact_mode=compact_mode, auto_compact_pct=compact_pct,
                                auto_compact_revision=row.get("auto_compact_revision"),
                                auto_compact_min_turns=session_min_turns, compact_timeout_seconds=compact_timeout,
                                max_turn_seconds=session_max_turn_seconds, guardrails=session_guardrails,
                                watchdog_triage=session_watchdog_triage,
                                watchdog_triage_seconds=session_triage_seconds,
                                watchdog_triage_timeout_seconds=session_triage_timeout,
                                watchdog_silence=session_silence,
                                watchdog_silence_alert_seconds=session_silence_alert,
                                watchdog_silence_cancel_seconds=session_silence_cancel,
                                watchdog_silence_tool_seconds=session_silence_tool,
                                coalesce_limit=session_coalesce_limit,
                                report_local_activity=session_local_activity,
                                argv=argv + args, env=env, show_program_names=show_program_names,
                                version_cmd=row.get("version_cmd", provider.get("version_cmd")), latest_cmd=provider.get("latest_cmd"),
                                account_report=account_report, quota_cmd=quota_cmd, quota_interval_seconds=interval,
                                local_pool=local_pool_cfg,
                                workspace=workspace, enforces_read_permission=enforces_reads, **capabilities,
                                permission_policy=mode, teammate_policy=session_teammate_policy,
                                teammate_unrestricted=session_teammate_unrestricted,
                                guest_policy=guest_policy, full_access_senders=full_access_senders,
                                profile=profile_mode, shared_workspace=shared_workspace,
                                profile_dir=profile, profile_arg=profile_arg, profile_env=profile_env,
                                allow_bypass=allow_bypass,
                                server=server, ca_bundle=cfg.get("ca_bundle"),
                                **openai_local_cfg)
    for row in sessions.values():
        if row["kind"] == "claude" and row.get("profile") != "host":
            p = row["profile_dir"].resolve(strict=True)
            for d in disjoint_dirs:
                if p == d or p.is_relative_to(d) or d.is_relative_to(p):
                    raise ValueError("Claude profile_dir must be mutually disjoint from all workspaces and additional directories")
    if any(row["kind"] == "claude" and row.get("profile") == "host" for row in sessions.values()):
        try:
            raw_home = Path.home()
            home = raw_home.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ValueError("Claude host mode requires a valid existing home directory") from None
        if not home.is_dir():
            raise ValueError("Claude host mode requires a valid existing home directory")
        protected_candidates = []
        for base in (home, raw_home) if raw_home != home else (home,):
            for name in (".claude", ".claude.json"):
                cand = base / name
                protected_candidates.append(Path(os.path.normpath(str(cand.absolute()))))
                try:
                    protected_candidates.append(cand.resolve())
                except (OSError, RuntimeError):
                    raise ValueError("Claude host mode failed to inspect home Claude paths") from None
        case_ins = sys.platform in ("darwin", "win32")
        def _same_or_nested(a, b):
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                return True
            if case_ins and a.anchor.casefold() == b.anchor.casefold():
                ap = [part.casefold() for part in a.parts]
                bp = [part.casefold() for part in b.parts]
                n = min(len(ap), len(bp))
                return ap[:n] == bp[:n]
            return False
        for d in disjoint_dirs:
            try:
                resolved_d = d.resolve()
            except (OSError, RuntimeError):
                raise ValueError("Claude host mode failed to resolve workspace directory") from None
            if resolved_d == home or home.is_relative_to(resolved_d) or (
                case_ins and resolved_d.anchor.casefold() == home.anchor.casefold()
                and [p.casefold() for p in home.parts[:len(resolved_d.parts)]] == [p.casefold() for p in resolved_d.parts]
                and len(home.parts) >= len(resolved_d.parts)
            ):
                raise ValueError("Claude host mode workspaces must not equal or contain the user home directory")
            if any(_same_or_nested(resolved_d, p) or _same_or_nested(Path(os.path.normpath(str(d.absolute()))), p)
                   for p in protected_candidates):
                raise ValueError("Claude host mode workspaces must be mutually disjoint from ~/.claude and ~/.claude.json")
    if not sessions and not allow_empty:
        raise ValueError("no configured sessions")
    ws_counts = {}
    for s in sessions.values():
        ws = s["workspace"]
        ws_counts[ws] = ws_counts.get(ws, 0) + 1
    for handle, s in sessions.items():
        s["_host_config_meta"] = {
            "policy_sources": session_sources[handle],
            "host_shared_config": dict(host_shared_config),
            "auto_upgrade_enabled": bool(upgrade_cfg["enabled"]),
            "restart_mode": upgrade_cfg["restart_mode"],
            "workspace_shared": bool(s.get("shared_workspace")) or ws_counts[s["workspace"]] > 1,
            "loaded_at": loaded_ts,
            "config_file": config_file,
            "config_stat": config_stat,
        }
    return sessions


def load(*, migrate=False, allow_empty=False):
    from . import layout
    doc, path, st, loaded_at = read_host_with_stat()
    sessions = validate(doc, allow_empty=allow_empty, config_file=path, config_stat=st, loaded_at=loaded_at)
    state = private_directory(state_dir())
    layout.prepare(state, sessions, migrate=migrate)
    os.environ["LYRA_LINK_STATE_DIR"] = str(state / "sessions")
    for handle, row in sessions.items():
        directory = state / "sessions" / handle
        if directory.resolve() != directory:
            raise ValueError("session state directory must not be redirected")
        row["argv"] = expand_argv(row["argv"], directory)
    return state, sessions


def _secure_directory(path):
    # Grant inheritable owner rights on Windows, including to the local control token.
    script = """
$ErrorActionPreference='Stop'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl=New-Object Security.AccessControl.DirectorySecurity
$acl.SetOwner($sid)
$acl.SetAccessRuleProtection($true,$false)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
[IO.Directory]::SetAccessControl($env:LEGATUS_ACL_PATH,$acl)
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   stdin=subprocess.DEVNULL,
                   env={**os.environ, "LEGATUS_ACL_PATH": str(path)}, capture_output=True, check=True,
                   timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
