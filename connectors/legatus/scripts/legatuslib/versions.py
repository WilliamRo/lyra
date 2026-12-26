"""Provider version tokens, private durable state and incompatibility latches."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading

from . import config
from .connector import store
from .jsonrpc import TransportError

TOKEN = re.compile(r"\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.+-]*)?", re.ASCII)
LAUNCHERS = {"node", "bun", "deno", "npx", "python", "python3", "py", "uv", "uvx"}


class Incompatible(TransportError):
    """A stable refusal, never a transient transport failure."""


def token(output):
    if isinstance(output, bytes):
        output = output[:4096].decode("utf-8", "replace")
    match = TOKEN.search(output[:4096]) if isinstance(output, str) else None
    return match.group() if match else "unknown"


def version_command(cfg):
    if cfg.get("version_cmd"):
        return cfg["version_cmd"]
    if cfg.get("kind") == "openai_local" or not cfg.get("argv"):
        return None
    binary = Path(cfg["argv"][0]).name.lower()
    binary = re.sub(r"\.(exe|cmd|bat)$", "", binary)
    if binary in LAUNCHERS or re.fullmatch(r"python\d+(?:\.\d+)*", binary):
        return None
    return [cfg["argv"][0], "--version"]


def command_token(argv, cfg, timeout=10, *, output_fingerprint=False):
    """Bound both time and captured output; drain the rest without retaining it."""
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, str) and a and "\x00" not in a for a in argv):
        return "unknown"
    captured = bytearray()
    output_digest = hashlib.sha256()
    child = None
    reader = None
    try:
        child = subprocess.Popen(argv, cwd=cfg["workspace"], env=config.provider_environment(cfg),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        def drain():
            while True:
                data = child.stdout.read(4096)
                if not data:
                    return
                output_digest.update(data)
                captured.extend(data[:max(0, 4096 - len(captured))])
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            return "unknown"
        reader.join(timeout=1)
        return output_digest.hexdigest() if output_fingerprint and code == 0 else token(bytes(captured)) if code == 0 else "unknown"
    except (OSError, ValueError):
        return "unknown"
    finally:
        if child is not None and child.stdout and (reader is None or not reader.is_alive()):
            child.stdout.close()


def installed(cfg, adapter=None):
    if cfg.get("kind") == "openai_local":
        ver = getattr(adapter, "version", None)
        if isinstance(ver, str) and ver.strip() and ver.strip() != "unknown":
            return ver.strip(), "http_props"
        return "openai-local-1", "native"
    version = token(getattr(adapter, "version", None))
    if version != "unknown":
        return version, "userAgent" if cfg.get("kind") == "codex" else "agentInfo"
    if cfg.get("package"):
        try:
            version = token(importlib.metadata.version(cfg["package"]))
        except importlib.metadata.PackageNotFoundError:
            version = "unknown"
        if version != "unknown":
            return version, "package"
    version = command_token(version_command(cfg), cfg)
    return version, "version_cmd" if version != "unknown" else "unknown"


def current(root, cfg):
    """Use a handshake observation only while the installed binary still matches it."""
    status = store.read_json(root / "sessions" / cfg.get("handle", "_") / "status.json") or {}
    if status.get("provider_version") not in (None, "unknown") and status.get("provider_fingerprint") == fingerprint(cfg):
        return status["provider_version"], status["version_source"]
    return installed(cfg)


def sdk_check(package, supported_major):
    """SDK adapters call this before opening; acceptance never bypasses it."""
    try:
        version = token(importlib.metadata.version(package))
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    major = int(version.split(".")[0]) if version != "unknown" else None
    if major != supported_major:
        raise Incompatible("sdk_major:" + (str(major) if major is not None else "unknown"))
    return version


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("invalid provider name")
    return value


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n").encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def write(path, value):
    config.private_directory(path.parent.resolve())
    store.atomic_write_bytes(path, canonical(value), private_acl=True)
    if os.name != "nt":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def accepted(root, provider):
    return store.read_json(root / "versions" / (name(provider) + ".json")) or {}


def warnings(installed_version, accepted_version):
    result = []
    if installed_version == "unknown":
        result.append("installed version unknown")
    if not accepted_version:
        result.append("no accepted version: run legatus probe <provider>")
    elif installed_version != accepted_version:
        result.append("installed differs from accepted")
    return result


def fingerprint(cfg):
    if cfg.get("kind") == "openai_local":
        return digest(["openai_local", cfg.get("base_url"), cfg.get("model"), "openai-local-http"])
    records = []
    for index, arg in enumerate(cfg["argv"]):
        resolved = shutil.which(arg, path=config.provider_environment(cfg).get("PATH")) if index == 0 else arg
        path = Path(resolved or arg).expanduser()
        if not path.is_absolute():
            path = Path(cfg["workspace"]) / path
        if path.is_file():
            path = path.resolve()
            stat = path.stat()
            h = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(block)
            records.append([str(path), stat.st_size, stat.st_mtime_ns, h.hexdigest()])
        elif index == 0:
            records.append([str(path), None])
    # Only a parsed token is retained; arbitrary banners never reach disk.
    fields = [records, command_token(version_command(cfg), cfg, output_fingerprint=True)]
    if cfg.get("auth_mode") == "api_key":
        fields.append("api_key")
    return digest(fields)


class Refusal:
    def __init__(self, path, cfg, clock):
        self.path, self.cfg, self.clock = path, cfg, clock
        self.next_check = 0
        self.state = store.read_json(path) or {}

    def block(self, error):
        if error == "api_key_requires_unpooled_handle":
            self.state = {"error": error}
            self.next_check = self.clock() + 60
            return
        self.state = {"error": error, "fingerprint": fingerprint(self.cfg)}
        write(self.path, self.state)
        self.next_check = self.clock() + 600

    def ready(self, explicit=False):
        if not self.state:
            return True
        if self.state.get("error") == "api_key_requires_unpooled_handle":
            if explicit or self.cfg.get("auth_mode") != "api_key" or self.clock() >= self.next_check:
                self.clear()
                return True
            return False
        if explicit:
            self.clear()
            return True
        if self.clock() < self.next_check:
            return False
        self.next_check = self.clock() + 600
        if fingerprint(self.cfg) == self.state["fingerprint"]:
            return False
        self.clear()
        return True

    def clear(self):
        self.state = {}
        self.path.unlink(missing_ok=True)
