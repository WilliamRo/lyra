"""Keep board attachments inside the workspace and out of Git."""
import hashlib
import math
import os
import re
import stat
import subprocess
import tempfile
import time
import unicodedata
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request

from . import config, policy
from .connector import LyraError, store


EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
MAX_AGE = 7 * 24 * 3600


def redirected(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def validated_root(attachments_dir):
    """Return (lexical_path, resolved_path) for an existing, non-redirected attachments root, or None."""
    if attachments_dir is None:
        return None
    try:
        raw = Path(attachments_dir)
        if not os.path.lexists(raw) or redirected(raw) or not raw.is_dir():
            return None
        parent = raw.parent
        if not os.path.lexists(parent) or redirected(parent) or not parent.is_dir():
            return None
        abs_p = raw if raw.is_absolute() else Path(os.path.abspath(str(raw)))
        lex = Path(os.path.normpath(str(abs_p)))
        res = raw.resolve(strict=True)
        parent_res = parent.resolve(strict=True)
        if res != parent_res / raw.name:
            return None
        return (lex, res)
    except (OSError, RuntimeError, ValueError):
        return None


def is_within_validated_root(raw_path, ws_root, attachments_dir, *, case_insensitive=False):
    """Verify raw_path stays inside a live, non-redirected attachments_dir with no symlink/reparse segments."""
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path or raw_path.startswith("~"):
        return False
    att_roots = validated_root(attachments_dir)
    if att_roots is None:
        return False
    att_lex, att_res = att_roots
    try:
        cand = Path(raw_path)
        if not cand.is_absolute():
            if ws_root is None:
                return False
            lexical = Path(os.path.normpath(str(ws_root / cand)))
            resolved = (ws_root / cand).resolve()
        else:
            lexical = Path(os.path.normpath(str(cand)))
            resolved = cand.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if not (
        policy._path_matches_entry(lexical, att_lex, case_insensitive=case_insensitive)
        or policy._path_matches_entry(lexical, att_res, case_insensitive=case_insensitive)
    ):
        return False
    if not policy._path_matches_entry(resolved, att_res, case_insensitive=case_insensitive):
        return False
    rel = policy._relative_parts(lexical, att_res, case_insensitive=case_insensitive)
    if rel is None:
        rel = policy._relative_parts(lexical, att_lex, case_insensitive=case_insensitive)
    if rel is None:
        return False
    cur = att_res
    try:
        for part in rel:
            cur = cur / part
            if os.path.lexists(cur) and redirected(cur):
                return False
    except OSError:
        return False
    return True


def _ensure_private_dir(path, *, create):
    if create:
        if os.path.lexists(path):
            if redirected(path) or not path.is_dir():
                raise ValueError("invalid attachment directory")
            config.check_private(path, directory=True)
        else:
            path.mkdir(mode=0o700)
            if os.name == "nt":
                config._secure_directory(path)
            else:
                path.chmod(0o700)
            config.check_private(path, directory=True)
    else:
        if redirected(path) or not path.is_dir():
            raise ValueError("invalid attachment directory")
        config.check_private(path, directory=True)


def directory(workspace, handle, mid=None, *, create=False, state_dir=None):
    if state_dir is not None:
        base = Path(state_dir)
        if redirected(base) or not base.is_dir():
            raise ValueError("invalid attachment directory")
        base = base.resolve()
        config.check_private(base, directory=True)
        parts = ["attachments"]
        if mid is not None:
            if type(mid) is not int or mid <= 0:
                raise ValueError("invalid message ID")
            parts.append(str(mid))
        path = base
        for name in parts:
            path = path / name
            _ensure_private_dir(path, create=create)
        return path
    parts = [".lyra", "attachments", store.memory_handle(handle)]
    if mid is not None:
        if type(mid) is not int or mid <= 0:
            raise ValueError("invalid message ID")
        parts.append(str(mid))
    path = workspace
    for name in parts:
        path = path / name
        if create:
            path.mkdir(exist_ok=True, mode=0o700)
        if redirected(path) or not path.is_dir():
            raise ValueError("invalid attachment directory")
    return path


def _prune_attachments_root(root):
    cutoff = time.time() - MAX_AGE
    for folder in root.iterdir():
        if not folder.name.isdecimal() or redirected(folder) or not folder.is_dir():
            continue
        for path in folder.iterdir():
            if re.fullmatch(r"[0-9]+\.[a-z0-9]{1,12}|\.part-[\w-]+", path.name):
                try:
                    if not redirected(path) and path.is_file() and path.stat().st_mtime < cutoff:
                        path.unlink()
                except FileNotFoundError:
                    pass
        try:
            folder.rmdir()
        except OSError:
            pass  # Another session may still have attachments here.


def exclude_from_git(workspace):
    """Exclude .lyra/ in Git when workspace belongs to a real repository."""
    workspace = Path(workspace)
    if not any(os.path.lexists(parent / ".git") for parent in (workspace, *workspace.parents)):
        return
    result = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="surrogateescape",
        env={**config.noninteractive_git_env(), "LC_ALL": "C"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        stderr = result.stderr or ""
        # Tolerate non-repo search exhaustion (including across mount points),
        # but keep explicit broken .git gitdir links and other Git errors failing closed.
        if stderr.startswith((
            "fatal: not a git repository (or any of the parent directories)",
            "fatal: not a git repository (or any parent up to mount point",
        )):
            return
        result.check_returncode()
    info = Path(result.stdout.strip()) / "info"
    info.mkdir(exist_ok=True)
    exclude = info / "exclude"
    if redirected(info) or (os.path.lexists(exclude) and (redirected(exclude) or not exclude.is_file())):
        raise ValueError("invalid Git exclude path")
    with exclude.open("a+b") as f:
        f.seek(0)
        if b".lyra/" not in f.read().splitlines():
            f.write(b"\n.lyra/\n")


def prepare_workspace(workspace, handle, *, state_dir=None):
    if state_dir is not None:
        try:
            root = directory(workspace, handle, state_dir=state_dir)
        except FileNotFoundError:
            return
        _prune_attachments_root(root)
        return
    exclude_from_git(workspace)
    try:
        root = directory(workspace, handle)
    except FileNotFoundError:
        return
    _prune_attachments_root(root)


def download_verified_attachment(client, attachment, dest_path, *, cancelled=None):
    """Publish only the payload matching the size and digest admitted by the server."""
    aid, expected = attachment["id"], attachment["size_bytes"]
    if type(aid) is not int or aid <= 0 or type(expected) is not int or expected <= 0:
        raise ValueError("invalid attachment metadata")
    request = Request(f"{client.base}/api/v1/attachments/{aid}")
    request.add_unredirected_header("Authorization", f"Bearer {client.token}")
    digest = hashlib.sha256()
    written = 0
    with client.opener.open(request, timeout=client.timeout) as response:
        fd, tmp = tempfile.mkstemp(dir=dest_path.parent, prefix=".part-")
        try:
            with os.fdopen(fd, "wb") as out:
                if os.name == "nt":
                    store._private_windows_file(tmp)
                while chunk := response.read(min(65536, expected - written + 1)):
                    if cancelled is not None and cancelled.is_set():
                        return
                    written += len(chunk)
                    if written > expected:
                        raise ValueError("attachment exceeds admitted size")
                    digest.update(chunk)
                    out.write(chunk)
                if written != expected or digest.hexdigest() != attachment.get("sha256"):
                    raise ValueError("attachment verification failed")
            if cancelled is None or not cancelled.is_set():
                os.replace(tmp, dest_path)
        finally:
            Path(tmp).unlink(missing_ok=True)


_MAX_PLACEHOLDER_NAME = 80
_UNSAFE_FILENAME_CHARS = frozenset('[]"\\/')
_WHITESPACE_CTRL = frozenset("\r\n\t\x0b\x0c\x85\u2028\u2029")
_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")
_FILE_MIME_TYPES = frozenset(("application/x-git-bundle", "text/x-patch", "text/plain"))


def _attachment_kind(item):
    raw_kind = item.get("kind")
    if raw_kind is None or raw_kind == "":
        kind_cls = None
    elif isinstance(raw_kind, str) and raw_kind in ("file", "image"):
        kind_cls = raw_kind
    else:
        return None

    raw_mime = item.get("mime_type")
    if raw_mime is None:
        mime_cls = None
    elif isinstance(raw_mime, str):
        stripped = raw_mime.strip()
        mime = stripped.split(";", 1)[0].strip().lower()
        if not stripped:
            mime_cls = None
        elif mime in EXTENSIONS:
            mime_cls = "image"
        elif mime in _FILE_MIME_TYPES:
            mime_cls = "file"
        else:
            return None
    else:
        return None

    if kind_cls is not None and mime_cls is not None:
        return kind_cls if kind_cls == mime_cls else None
    return kind_cls if kind_cls is not None else mime_cls


def _is_supported(kind, capabilities):
    if capabilities is None:
        return True
    cap_key = "files" if kind == "file" else "images"
    return isinstance(capabilities, dict) and capabilities.get(cap_key) is True


def _sanitize_filename(filename, kind):
    raw = filename if isinstance(filename, str) else ""
    chars = []
    for ch in raw:
        if ch in _WHITESPACE_CTRL:
            chars.append(" ")
        elif ch in _UNSAFE_FILENAME_CHARS:
            continue
        elif unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            continue
        else:
            chars.append(ch)
    cleaned = re.sub(r"\s+", " ", "".join(chars)).strip()[:_MAX_PLACEHOLDER_NAME].strip()
    if cleaned:
        return cleaned
    return "pasted image" if kind == "image" else "attachment"


def _format_size(size_bytes):
    if type(size_bytes) is not int or size_bytes < 0:
        return None
    if size_bytes < 1024:
        return f"{size_bytes} B"
    try:
        val = float(size_bytes)
    except OverflowError:
        return None
    if not math.isfinite(val):
        return None
    idx = 0
    while val >= 1024 and idx < len(_SIZE_UNITS) - 1:
        val /= 1024.0
        idx += 1
    if val >= 10:
        rounded = round(val)
        if rounded >= 1024 and idx < len(_SIZE_UNITS) - 1:
            val = rounded / 1024.0
            idx += 1
        else:
            return f"{rounded} {_SIZE_UNITS[idx]}"
    num = f"{val:.1f}".rstrip("0").rstrip(".")
    return f"{num} {_SIZE_UNITS[idx]}"


def _unsupported_placeholder(item, kind):
    aid = item["id"]
    safe_name = _sanitize_filename(item.get("filename"), kind)
    size_label = _format_size(item.get("size_bytes"))
    meta = f"{kind}, {size_label}" if size_label is not None else kind
    plural = "files" if kind == "file" else "images"
    return (
        f'[Attachment #{aid}: "{safe_name}" ({meta}) was not loaded: '
        f'this seat cannot open {plural}. Do not guess its contents; '
        f'ask the sender to paste the relevant text if needed.]'
    )


def receive(client, workspace, handle, msg, *, cancelled=None, state_dir=None, capabilities=None):
    paths = []
    raw_items = msg.get("attachments") if isinstance(msg, dict) else None
    if not isinstance(raw_items, (list, tuple)) or not raw_items:
        return paths
    items = raw_items
    limits = None
    for item in items:
        if cancelled is not None and cancelled.is_set():
            break
        try:
            if not isinstance(item, dict):
                raise ValueError("invalid attachment metadata")
            aid = item["id"]
            if type(aid) is not int or aid <= 0:
                raise ValueError("invalid attachment ID")
            kind = _attachment_kind(item)
            if capabilities is not None:
                if kind is None:
                    paths.append("attachment unavailable")
                    continue
                if not _is_supported(kind, capabilities):
                    paths.append(_unsupported_placeholder(item, kind))
                    continue
            if limits is None:
                try:
                    limits = client.request("GET", "/api/v1/attachments/limits")
                except LyraError as exc:
                    if exc.status in (404, 405):
                        limits = {}  # Older boards expose only the admitted byte count on the message.
                    else:
                        limits = False
                except (OSError, HTTPException):
                    limits = False
            if limits is False:
                paths.append("attachment unavailable")
                continue
            key = "max_file_attachment_bytes" if (kind == "file" or (kind is None and item.get("kind") == "file")) else "max_attachment_bytes"
            if key in limits and item["size_bytes"] > limits[key]:
                raise ValueError("attachment exceeds the server limit")
            ext = EXTENSIONS.get(item.get("mime_type"))
            if ext is None:
                suffix = Path(item.get("filename") or "").suffix.lower().lstrip(".")
                ext = suffix if re.fullmatch(r"[a-z0-9]{1,12}", suffix) else "bin"
            path = directory(workspace, handle, msg["id"], create=True, state_dir=state_dir) / f"{aid}.{ext}"
            download_verified_attachment(client, item, path, cancelled=cancelled)
            if cancelled is not None and cancelled.is_set():
                break
            paths.append(str(path.resolve()) if state_dir is not None else path.relative_to(workspace).as_posix())
        except (KeyError, TypeError, ValueError, OSError, HTTPException):
            paths.append("attachment unavailable")
    return paths
