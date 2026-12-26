#!/usr/bin/env python3
"""Read-only fleet connector health & single-root (~/.lyra/) layout migration audit helper.

Pure stdlib Python 3.9+ CLI. Strictly read-only: never creates, modifies, chmods,
or deletes files; never runs SSH or network calls; never reads credential contents.
"""

import argparse
from datetime import datetime, timezone
import errno
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time


SCHEMA_VERSION = 1
DEFAULT_STALE_LOCK_HOURS = 24.0
DEFAULT_MAX_DISK_MB = 256

CANONICAL_SUBDIRS = ("bin", "repo", "config", "state", "secrets", "logs")
_CONNECTOR_PREFIXES = ("connectors/legatus/", "connectors/lyra-link/")

_SECRET_EXACT_NAMES = frozenset({
    "credentials.json",
    "host.json",
    "legatus.toml",
    "account_secret",
    "git-credentials",
    ".git-credentials",
    ".env",
    "auth.json",
    "token",
    "id_rsa",
    "id_ecdsa",
    "id_ed25519",
})
_SECRET_SUFFIXES = (
    ".key", ".pem", ".token", ".secret", ".p12", ".pfx", ".env",
    "credentials.json", "-creds.json", "_creds.json",
)
_PRUNED_DIRS = (".git", "__pycache__", "node_modules", "release")
# Inherited settings that would point Git at another repository or make it write trace files.
_GIT_ENV_DROP = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
})

_SYNC_EXACT_PARTS = frozenset({
    "google drive",
    "icloud drive",
    "iclouddrive",
    "mobile documents",
    "cloudstorage",
    "box sync",
    "nextcloud",
    "owncloud",
    "syncthing",
    "pcloud",
    "mega",
    "my drive",
    "proton drive",
    "seafile",
    "synologydrive",
    "creative cloud files",
})
_SYNC_PREFIXES = ("dropbox", "onedrive", "googledrive")
_SYNC_MARKERS = (
    ".dropbox",
    ".dropbox.attr",
    ".stfolder",
    ".owncloudsync.log",
    ".sync_journal.db",
)
_WINDOWS_SYNC_ENV = ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")

_STATUSES = ("healthy", "warning", "critical")
_LAYOUTS = ("canonical", "legacy", "mixed", "uninitialized")
_DRIFTS = ("up_to_date", "ahead", "behind", "diverged", "unsupported", "unknown")
_MAX_COUNT = 2 ** 63 - 1


def _utc_now_iso(now_ts=None):
    ts = time.time() if now_ts is None else float(now_ts)
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _expand_path(raw, home):
    text = str(raw)
    if text == "~":
        return Path(home)
    if text.startswith("~/") or text.startswith("~\\"):
        return Path(home) / text[2:]
    return Path(text)


def _safe_resolve(path):
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError):  # RuntimeError: a link that points at itself, before Python 3.13.
        return Path(path).absolute()


def _is_subpath(child, parent):
    try:
        _safe_resolve(child).relative_to(_safe_resolve(parent))
        return True
    except ValueError:
        return False


def _display_path(path, home):
    p = Path(path)
    try:
        rel = p.relative_to(Path(home))
        return "~" if str(rel) == "." else "~/" + rel.as_posix()
    except ValueError:
        pass
    try:
        rel = _safe_resolve(p).relative_to(_safe_resolve(home))
        return "~" if str(rel) == "." else "~/" + rel.as_posix()
    except ValueError:
        return p.as_posix()


def _printable(text):
    """Escape control, bidi and half characters, so a snapshot cannot steer or fake terminal lines."""
    return "".join(
        ch if ch.isprintable() else ch.encode("unicode_escape", "backslashreplace").decode("ascii")
        for ch in str(text)
    )


def _emit(text, stream):
    """Print text even when the console encoding lacks some of its characters."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding), file=stream)


def _short_sha(value):
    if isinstance(value, str) and len(value) >= 12:
        return value[:12]
    return value or "-"


def _format_bytes(num_bytes):
    n = float(max(0, int(num_bytes or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{int(num_bytes)} B"


def _read_json_readonly(path):
    """Read a JSON object without creating, locking, or mutating any file."""
    p = Path(path)
    try:
        if not os.path.lexists(p) or p.is_symlink() or not p.is_file():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _run_git_readonly(source, args, *, timeout=15):
    env = {
        key: value for key, value in os.environ.items()
        if key.upper() not in _GIT_ENV_DROP and not key.upper().startswith("GIT_TRACE")
    }
    env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GCM_INTERACTIVE": "never",
        # A partial clone would otherwise download missing objects.
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "none",
    })
    # core.fsmonitor may name a command to run, or start a background daemon that writes into .git.
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(source), "-c", "core.fsmonitor=false", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=env,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _git_stdout(git_runner, source, args, *, timeout=15, strip=True):
    try:
        res = git_runner(source, args, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None, -1
    if res.returncode != 0:
        return None, res.returncode
    text = res.stdout.decode("utf-8", errors="replace")
    return (text.strip() if strip else text), 0


def _porcelain_path(line):
    if len(line) < 4:
        return ""
    body = line[3:].strip()
    if " -> " in body:
        body = body.split(" -> ", 1)[1].strip()
    return body.strip('"').replace("\\", "/")


def _infer_repo_root(git_runner, start_dir=None):
    probe = Path(__file__).resolve().parent if start_dir is None else Path(start_dir)
    top, rc = _git_stdout(git_runner, probe, ["rev-parse", "--show-toplevel"], timeout=10)
    # The surrounding repository may be someone's dotfiles, not a connector checkout.
    if rc == 0 and top and (Path(top) / "connectors" / "legatus").is_dir():
        return Path(top)
    # Fallback without git: check expected relative repo layout.
    candidate = Path(__file__).resolve().parents[3]
    if (candidate / "server" / "lyra_server" / "legatus_manifest.json").is_file():
        return candidate
    return None


def _load_manifest(manifest_path=None, repo_root=None):
    candidates = []
    if manifest_path is not None:
        candidates.append(Path(manifest_path))
    else:
        if repo_root is not None:
            candidates.append(Path(repo_root) / "server" / "lyra_server" / "legatus_manifest.json")
        script_repo = Path(__file__).resolve().parents[3]
        candidates.append(script_repo / "server" / "lyra_server" / "legatus_manifest.json")

    for path in candidates:
        data = _read_json_readonly(path)
        if data is not None:
            return data, path
    return None, (candidates[0] if candidates else None)


def _read_local_protocol(repo_root, git_runner):
    if repo_root is None:
        return None
    proto_file = Path(repo_root) / "connectors" / "legatus" / "RELEASE_PROTOCOL"
    try:
        if os.path.lexists(proto_file) and not proto_file.is_symlink() and proto_file.is_file():
            raw = proto_file.read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[0-9]+", raw):
                return int(raw)
    except OSError:
        pass
    blob, rc = _git_stdout(git_runner, repo_root, ["cat-file", "blob", "HEAD:connectors/legatus/RELEASE_PROTOCOL"], timeout=10)
    if rc == 0 and blob and re.fullmatch(r"[0-9]+", blob.strip()):
        return int(blob.strip())
    return None


def _audit_connector_git(repo_path, manifest, target_tag_override, git_runner, home):
    target_tag = target_tag_override or (manifest.get("target_tag") if isinstance(manifest, dict) else None)
    target_root_tree = manifest.get("root_tree") if isinstance(manifest, dict) else None
    target_legatus_tree = manifest.get("legatus_tree") if isinstance(manifest, dict) else None
    target_epoch = manifest.get("legatus_epoch") if isinstance(manifest, dict) and type(manifest.get("legatus_epoch")) is int else None
    min_protocol = manifest.get("min_protocol") if isinstance(manifest, dict) and type(manifest.get("min_protocol")) is int else None
    known_map = manifest.get("known") if isinstance(manifest, dict) and isinstance(manifest.get("known"), dict) else {}

    out = {
        "repo_path": _display_path(repo_path, home) if repo_path is not None else None,
        "present": False,
        "is_git_repo": False,
        "head_commit": None,
        "head_ref": None,
        "head_tags": [],
        "detached": False,
        "head_root_tree": None,
        "head_legatus_tree": None,
        "local_protocol": None,
        "dirty": None,
        "dirty_count": 0,
        "dirty_connectors": None,
        "dirty_connectors_count": 0,
        "manifest": {
            "loaded": manifest is not None,
            "target_tag": target_tag,
            "target_root_tree": target_root_tree,
            "target_legatus_tree": target_legatus_tree,
            "target_epoch": target_epoch,
            "min_protocol": min_protocol,
        },
        "known_epoch": None,
        "epoch_lag": None,
        "drift_status": "unknown",
        "drift_reason": None,
    }

    if repo_path is None or not Path(repo_path).is_dir():
        out["drift_reason"] = "repo_not_found"
        return out

    src = Path(repo_path)
    out["present"] = True
    git_dir, rc = _git_stdout(git_runner, src, ["rev-parse", "--git-dir"], timeout=10)
    if rc != 0 or not git_dir:
        out["drift_reason"] = "not_a_git_repo"
        return out

    out["is_git_repo"] = True
    head_commit, _ = _git_stdout(git_runner, src, ["rev-parse", "--verify", "--quiet", "HEAD"])
    head_ref, ref_rc = _git_stdout(git_runner, src, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    detached = bool(head_commit and (ref_rc != 0 or not head_ref))
    if detached:
        head_ref = "DETACHED"
    tags_raw, tags_rc = _git_stdout(git_runner, src, ["tag", "--points-at", "HEAD"])
    head_tags = [t.strip() for t in (tags_raw or "").splitlines() if t.strip()] if tags_rc == 0 else []
    head_root_tree, _ = _git_stdout(git_runner, src, ["rev-parse", "--verify", "--quiet", "HEAD^{tree}"])
    head_legatus_tree, _ = _git_stdout(git_runner, src, ["rev-parse", "--verify", "--quiet", "HEAD:connectors/legatus"])
    local_protocol = _read_local_protocol(src, git_runner)

    is_wt, wt_rc = _git_stdout(git_runner, src, ["rev-parse", "--is-inside-work-tree"])
    if wt_rc == 0 and is_wt == "true":
        status_raw, st_rc = _git_stdout(
            git_runner, src, ["status", "--porcelain", "--untracked-files=normal"], strip=False
        )
        if st_rc == 0:
            lines = [ln.rstrip("\r\n") for ln in (status_raw or "").splitlines() if ln.strip()]
            out["dirty_count"] = len(lines)
            out["dirty"] = len(lines) > 0
            conn_lines = [ln for ln in lines if _porcelain_path(ln).startswith(_CONNECTOR_PREFIXES)]
            out["dirty_connectors_count"] = len(conn_lines)
            out["dirty_connectors"] = len(conn_lines) > 0

    out["head_commit"] = head_commit
    out["head_ref"] = head_ref
    out["head_tags"] = head_tags
    out["detached"] = detached
    out["head_root_tree"] = head_root_tree
    out["head_legatus_tree"] = head_legatus_tree
    out["local_protocol"] = local_protocol

    if head_legatus_tree and head_legatus_tree in known_map:
        entry = known_map[head_legatus_tree]
        if isinstance(entry, dict) and type(entry.get("epoch")) is int:
            out["known_epoch"] = entry["epoch"]
            if target_epoch is not None:
                out["epoch_lag"] = target_epoch - entry["epoch"]

    # Evaluate drift status against manifest.
    if min_protocol is not None and local_protocol is not None and local_protocol < min_protocol:
        out["drift_status"] = "unsupported"
        out["drift_reason"] = f"protocol {local_protocol} < min_protocol {min_protocol}"
        return out

    if not target_tag and not target_legatus_tree:
        out["drift_status"] = "unknown"
        out["drift_reason"] = "manifest_unavailable"
        return out

    if target_tag and target_tag in head_tags:
        out["drift_status"] = "up_to_date"
        out["drift_reason"] = "exact_target_tag"
        return out

    if target_legatus_tree and head_legatus_tree and head_legatus_tree == target_legatus_tree:
        out["drift_status"] = "up_to_date"
        out["drift_reason"] = "legatus_tree_matches_manifest"
        return out

    if target_root_tree and head_root_tree and head_root_tree == target_root_tree:
        out["drift_status"] = "up_to_date"
        out["drift_reason"] = "root_tree_matches_manifest"
        return out

    unknown_reason = "target_tag_not_found_locally"
    if target_tag:
        ref = f"refs/tags/{target_tag}"
        target_commit, c_rc = _git_stdout(git_runner, src, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
        target_tag_leg, l_rc = _git_stdout(git_runner, src, ["rev-parse", "--verify", "--quiet", f"{ref}:connectors/legatus"])
        if l_rc == 0 and target_tag_leg and head_legatus_tree and head_legatus_tree == target_tag_leg:
            out["drift_status"] = "up_to_date"
            out["drift_reason"] = "legatus_tree_matches_target_tag"
            return out
        if c_rc == 0 and target_commit and head_commit:
            if head_commit == target_commit:
                out["drift_status"] = "up_to_date"
                out["drift_reason"] = "same_commit"
                return out
            _, behind_rc = _git_stdout(git_runner, src, ["merge-base", "--is-ancestor", head_commit, target_commit])
            if behind_rc == 0:
                out["drift_status"] = "behind"
                out["drift_reason"] = "ancestor_of_target_tag"
                return out
            _, ahead_rc = _git_stdout(git_runner, src, ["merge-base", "--is-ancestor", target_commit, head_commit])
            if ahead_rc == 0:
                out["drift_status"] = "ahead"
                out["drift_reason"] = "descendant_of_target_tag"
                return out
            if behind_rc == 1 and ahead_rc == 1:
                # A shallow clone lacks the history that would prove either direction.
                shallow, _ = _git_stdout(git_runner, src, ["rev-parse", "--is-shallow-repository"])
                if shallow != "true":
                    out["drift_status"] = "diverged"
                    out["drift_reason"] = "diverged_from_target_tag"
                    return out
                unknown_reason = "shallow_clone_history_incomplete"

    if out["known_epoch"] is not None and target_epoch is not None:
        if out["known_epoch"] == target_epoch:
            out["drift_status"] = "up_to_date"
            out["drift_reason"] = "known_epoch_matches_target"
        elif out["known_epoch"] < target_epoch:
            out["drift_status"] = "behind"
            out["drift_reason"] = f"known_epoch_{out['known_epoch']}_behind_{target_epoch}"
        else:
            out["drift_status"] = "ahead"
            out["drift_reason"] = f"known_epoch_{out['known_epoch']}_ahead_{target_epoch}"
        return out

    out["drift_status"] = "unknown"
    out["drift_reason"] = unknown_reason
    return out


def _detect_cloud_sync_reason(path, *, home, env):
    """Return a short reason if path lies inside a cloud-synced directory, else None."""
    p = _expand_path(path, home)
    real = _safe_resolve(p)
    resolved_home = _safe_resolve(home)

    for mac_root in (resolved_home / "Library" / "CloudStorage", resolved_home / "Library" / "Mobile Documents"):
        if _is_subpath(real, mac_root):
            return f"inside macOS cloud-sync root ({_display_path(mac_root, home)})"

    for key in _WINDOWS_SYNC_ENV:
        raw = env.get(key) or env.get(key.upper())  # Windows reports its names in capitals.
        if raw:
            base = _safe_resolve(_expand_path(raw, home))
            if _is_subpath(real, base):
                return f"inside {key} cloud-sync directory"

    for part in real.parts:
        low = part.lower()
        if low in _SYNC_EXACT_PARTS or low.startswith(_SYNC_PREFIXES) or "dropbox" in low:
            return f"path component {part!r} looks like a cloud-sync folder"

    probe = real
    while True:
        for marker in _SYNC_MARKERS:
            m = probe / marker
            try:
                if os.path.lexists(m):
                    # ~/.dropbox is the Dropbox app config dir in $HOME, not a synced folder.
                    if marker == ".dropbox" and probe == resolved_home and m.is_dir():
                        continue
                    return f"cloud-sync marker {marker!r} found in {_display_path(probe, home)}"
            except OSError:
                continue
        if probe.parent == probe:
            break
        probe = probe.parent
    return None


def _audit_layout(home, env, *, lyra_home=None, legatus_state=None, legatus_config=None, link_state=None):
    raw_home = lyra_home if lyra_home is not None else env.get("LYRA_HOME")
    canonical_root = _expand_path(raw_home, home) if raw_home else (Path(home) / ".lyra")
    canonical_subpaths = {name: canonical_root / name for name in CANONICAL_SUBDIRS}
    present_canonical = [
        name for name, sub in canonical_subpaths.items()
        if os.path.lexists(sub)
    ]
    canonical_root_exists = os.path.lexists(canonical_root)
    has_canonical = bool(present_canonical)

    # Candidate legacy locations (both env-overridden and default XDG/AppData).
    legacy_candidates = []

    def _add_candidate(role, raw_path, *, explicit=False):
        if not raw_path:
            return
        p = _expand_path(raw_path, home)
        # If an explicit override points to a file (like host.json), inspect its parent dir for layout grouping.
        check_path = p
        # Only a connector-owned parent: a host.json kept in $HOME must not turn all of $HOME into a legacy path.
        if role == "legatus_config" and p.name.endswith((".json", ".toml")):
            parent_name = p.parent.name.lower()
            if "lyra" in parent_name or "legatus" in parent_name or _is_subpath(p.parent, canonical_root):
                check_path = p.parent
        legacy_candidates.append((role, p, check_path, explicit))

    cfg_env = legatus_config if legatus_config is not None else env.get("LYRA_LEGATUS_CONFIG")
    lstate_env = legatus_state if legatus_state is not None else env.get("LYRA_LEGATUS_STATE_DIR")
    kstate_env = link_state if link_state is not None else env.get("LYRA_LINK_STATE_DIR")

    if cfg_env:
        _add_candidate("legatus_config", cfg_env, explicit=True)
    if lstate_env:
        _add_candidate("legatus_state", lstate_env, explicit=True)
    if kstate_env:
        _add_candidate("link_state", kstate_env, explicit=True)

    _add_candidate("legatus_config", Path(home) / ".config" / "lyra-legatus" / "host.json")
    _add_candidate("legatus_state", Path(home) / ".local" / "share" / "lyra-legatus")
    _add_candidate("link_state", Path(home) / ".local" / "share" / "lyra-link")
    _add_candidate("legatus_xdg_state", Path(home) / ".local" / "state" / "lyra-legatus")
    _add_candidate("link_xdg_state", Path(home) / ".local" / "state" / "lyra-link")

    for win_env in ("LOCALAPPDATA", "APPDATA"):
        base = env.get(win_env)
        if base:
            base_p = _expand_path(base, home)
            _add_candidate(f"{win_env.lower()}_legatus", base_p / "lyra-legatus")
            _add_candidate(f"{win_env.lower()}_link", base_p / "lyra-link")

    legacy_found = []
    seen_resolved = set()
    active_state_dirs = []
    active_config_paths = []
    seen_state_resolved = set()
    seen_config_resolved = set()

    for role, orig_path, dir_path, explicit in legacy_candidates:
        exists = os.path.lexists(orig_path) or (role == "legatus_config" and os.path.lexists(dir_path))
        in_canonical = _is_subpath(dir_path, canonical_root)
        if exists and not in_canonical:
            key = str(_safe_resolve(dir_path))
            if key not in seen_resolved:
                seen_resolved.add(key)
                legacy_found.append({
                    "role": role,
                    "path": _display_path(dir_path, home),
                    "_raw_path": dir_path,
                    "explicit": explicit,
                })
        if exists:
            if "config" in role:
                ck = str(_safe_resolve(orig_path))
                if ck not in seen_config_resolved:
                    seen_config_resolved.add(ck)
                    active_config_paths.append(orig_path if os.path.lexists(orig_path) else dir_path)
            else:
                sk = str(_safe_resolve(dir_path))
                if sk not in seen_state_resolved:
                    seen_state_resolved.add(sk)
                    active_state_dirs.append(dir_path)

    # Also include canonical state/config dirs if present.
    for sub_name in ("state", "logs"):
        sub_p = canonical_subpaths[sub_name]
        if os.path.lexists(sub_p):
            sk = str(_safe_resolve(sub_p))
            if sk not in seen_state_resolved:
                seen_state_resolved.add(sk)
                active_state_dirs.append(sub_p)
    if os.path.lexists(canonical_subpaths["config"]):
        ck = str(_safe_resolve(canonical_subpaths["config"]))
        if ck not in seen_config_resolved:
            seen_config_resolved.add(ck)
            active_config_paths.append(canonical_subpaths["config"])

    has_legacy = len(legacy_found) > 0
    if has_canonical and has_legacy:
        classification = "mixed"
    elif has_canonical:
        classification = "canonical"
    elif has_legacy:
        classification = "legacy"
    else:
        classification = "uninitialized"

    root_disp = _display_path(canonical_root, home)
    hints = []
    if classification == "legacy":
        hints.append(
            f"Create canonical single-root directories (0700): "
            f"mkdir -p {root_disp}/{{bin,repo,config,state/legatus,state/lyra-link,secrets,logs}} && chmod 700 {root_disp}"
        )
        hints.append(
            f"During an idle window, copy (do not move first) legacy config into {root_disp}/config and state into "
            f"{root_disp}/state. Each handle's credentials.json (mode 0600) stays in its state folder."
        )
        hints.append(
            f"Point LYRA_HOME={root_disp}, LYRA_LEGATUS_CONFIG, LYRA_LEGATUS_STATE_DIR, and LYRA_LINK_STATE_DIR "
            f"at {root_disp}. An installed service keeps its old paths until `legatus.py service install` runs again with "
            f"these variables set. Restart cleanly, check that the running process uses the new "
            f"paths, and verify with `fleet_health_audit.py --strict` before retiring legacy paths."
        )
    elif classification == "mixed":
        legacy_list = ", ".join(item["path"] for item in legacy_found)
        hints.append(
            f"Both canonical root ({root_disp}) and legacy paths ({legacy_list}) exist; verify which paths active daemons use."
        )
        hints.append(
            f"During an idle window, copy any active state/credentials missing from {root_disp}/state, "
            f"re-verify with `fleet_health_audit.py --strict`, and archive unused legacy directories."
        )

    return {
        "classification": classification,
        "lyra_home": root_disp,
        "lyra_home_env_set": bool(raw_home),
        "canonical_root_exists": canonical_root_exists,
        "canonical_subdirs_present": present_canonical,
        "canonical_subdirs_missing": [n for n in CANONICAL_SUBDIRS if n not in present_canonical],
        "legacy_paths": [
            {"role": item["role"], "path": item["path"], "explicit": item["explicit"]}
            for item in legacy_found
        ],
        "migration_hints": hints,
        "_canonical_root": canonical_root,
        "_canonical_subpaths": canonical_subpaths,
        "_legacy_raw_paths": [item["_raw_path"] for item in legacy_found],
        "_active_state_dirs": active_state_dirs,
        "_active_config_paths": active_config_paths,
    }


def _is_secret_filename(name):
    low = name.lower()
    if low in _SECRET_EXACT_NAMES:
        return True
    return any(low.endswith(suf) for suf in _SECRET_SUFFIXES)


def _is_link(path):
    """True for a symlink or a Windows junction."""
    try:
        st = Path(path).lstat()
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or (
        getattr(st, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    )


def _linked_paths(layout_info, home):
    """Return [(path, in_secrets)] for links in the private folders, including links behind linked folders.

    Outside secrets/ only the first levels are searched (component and per-handle folders).
    """
    subpaths = layout_info["_canonical_subpaths"]
    queue = [(Path(subpaths[name]), name == "secrets") for name in ("secrets", "config", "state", "logs")]
    queue.extend((Path(p), False) for p in layout_info["_legacy_raw_paths"])
    links = []
    seen = set()
    while queue:
        root, in_secrets = queue.pop(0)
        if _is_link(root):
            links.append((root, in_secrets))
        if not _is_scannable_dir(root, home):
            continue
        key = str(_safe_resolve(root))
        if key in seen:
            continue
        seen.add(key)
        for cur, dirs, files in os.walk(root, followlinks=False):
            cur_p = Path(cur)
            if not in_secrets:
                dirs[:] = [d for d in dirs if d not in _PRUNED_DIRS]
            found = [name for name in sorted(dirs + files) if _is_link(cur_p / name)]
            queue.extend((cur_p / name, in_secrets) for name in found)
            if not in_secrets and len(cur_p.relative_to(root).parts) >= 2:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if d not in found]
    return links


def _is_scannable_dir(path, home):
    """True for a folder that may be walked. A link to $HOME, or to a folder around the link, is not one."""
    p = Path(path)
    try:
        return p.is_dir() and not (_is_link(p) and (_is_subpath(home, p) or _is_subpath(p.parent, p)))
    except OSError:
        return False


def _audit_permissions(layout_info, *, home, platform):
    if platform == "win32":
        return {
            "checked": False,
            "reason": "posix_mode_check_skipped_on_windows",
            "issues": [],
            "critical_count": 0,
            "warning_count": 0,
        }

    issues = []
    seen_paths = set()
    canonical_root = layout_info["_canonical_root"]
    subpaths = layout_info["_canonical_subpaths"]
    secrets_dir = subpaths["secrets"]

    def _record(severity, code, path, mode_int=None, detail=None):
        issues.append({
            "severity": severity,
            "code": code,
            "path": _display_path(path, home),
            "mode": f"{mode_int:04o}" if mode_int is not None else None,
            "detail": detail,
        })

    def _inspect_dir(path, *, is_secrets_dir=False):
        p = Path(path)
        key = ("d", str(p))
        if key in seen_paths or not os.path.lexists(p):
            return
        seen_paths.add(key)
        try:
            st = p.lstat()
        except OSError:
            return
        if stat.S_ISLNK(st.st_mode):
            _record("warning", "symlink_in_private_path", p, detail="sensitive directory is a symlink")
            try:
                st = p.stat()  # A link only moves the problem: its target needs the same mode.
            except OSError:
                return
        if not stat.S_ISDIR(st.st_mode):
            return
        mode = stat.S_IMODE(st.st_mode)
        if is_secrets_dir and (mode & 0o007):
            _record("critical", "world_accessible_secrets_dir", p, mode, "secrets directory must be 0700")
        elif mode & 0o077:
            _record("warning", "permissive_dir_mode", p, mode, "directory should be owner-only (0700)")

    def _inspect_file(path):
        p = Path(path)
        key = ("f", str(p))
        if key in seen_paths or not os.path.lexists(p):
            return
        seen_paths.add(key)
        try:
            st = p.lstat()
        except OSError:
            return
        if stat.S_ISLNK(st.st_mode):
            _record("warning", "symlink_in_private_path", p, detail="sensitive file is a symlink")
            try:
                st = p.stat()
            except OSError:
                return
        if not stat.S_ISREG(st.st_mode):
            return
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o007:
            _record("critical", "world_accessible_secret", p, mode, "credential/config file is world-accessible (expected 0600)")
        elif mode & 0o070:
            _record("warning", "group_accessible_secret", p, mode, "credential/config file is group-accessible (expected 0600)")

    # Check canonical sensitive dirs.
    if os.path.lexists(canonical_root):
        _inspect_dir(canonical_root)
    for name in ("config", "state", "secrets", "logs"):
        _inspect_dir(subpaths[name], is_secrets_dir=(name == "secrets"))

    # Check legacy dirs.
    for lp in layout_info["_legacy_raw_paths"]:
        if Path(lp).is_dir():
            _inspect_dir(lp)
        else:
            _inspect_file(lp)

    def _walk_error(exc):
        if exc.filename:
            _record("warning", "unreadable_dir", exc.filename, detail="cannot be checked with this account")

    # Walk sensitive roots to inspect secret files & per-handle subdirs. Linked folders are roots of their own.
    links = _linked_paths(layout_info, home)
    seen_roots = set()
    for root_dir, in_secrets in (
        (secrets_dir, True),
        (subpaths["config"], False),
        (subpaths["state"], False),
        *((lp, False) for lp in layout_info["_legacy_raw_paths"]),
        *links,
    ):
        root_dir = Path(root_dir)
        if root_dir.is_symlink():
            if root_dir.is_dir():
                _inspect_dir(root_dir, is_secrets_dir=in_secrets)
            elif in_secrets or _is_secret_filename(root_dir.name):
                _inspect_file(root_dir)
        if not _is_scannable_dir(root_dir, home):
            continue
        resolved_key = str(_safe_resolve(root_dir))
        if resolved_key in seen_roots:
            continue
        seen_roots.add(resolved_key)
        for cur, dirs, files in os.walk(root_dir, followlinks=False, onerror=_walk_error):
            cur_p = Path(cur)
            rel_depth = len(cur_p.relative_to(root_dir).parts)
            if in_secrets:
                dirs.sort()
            else:
                # Prune non-connector VCS/immutable release trees for speed and bounded traversal.
                dirs[:] = sorted(d for d in dirs if d not in _PRUNED_DIRS) if rel_depth < 4 else []
            if cur_p != root_dir and (in_secrets or rel_depth <= 2):
                _inspect_dir(cur_p, is_secrets_dir=in_secrets)
            for fname in sorted(files):
                if in_secrets or _is_secret_filename(fname):
                    _inspect_file(cur_p / fname)

    crit = sum(1 for item in issues if item["severity"] == "critical")
    warn = sum(1 for item in issues if item["severity"] == "warning")
    return {
        "checked": True,
        "reason": None,
        "issues": issues,
        "critical_count": crit,
        "warning_count": warn,
    }


def _audit_cloud_sync(layout_info, *, home, env):
    checked = []
    flagged = []
    seen = set()

    candidates = []
    canonical_root = layout_info["_canonical_root"]
    if layout_info["canonical_root_exists"] or layout_info["lyra_home_env_set"]:
        candidates.append(("lyra_home", canonical_root))
    for name in ("config", "state", "secrets", "logs"):
        p = layout_info["_canonical_subpaths"][name]
        if os.path.lexists(p):
            candidates.append((f"canonical_{name}", p))
    for item in layout_info["_legacy_raw_paths"]:
        candidates.append(("legacy", item))
    for item, _in_secrets in _linked_paths(layout_info, home):
        candidates.append(("linked", item))

    for role, path in candidates:
        key = str(_safe_resolve(path))
        if key in seen:
            continue
        seen.add(key)
        disp = _display_path(path, home)
        checked.append({"role": role, "path": disp})
        reason = _detect_cloud_sync_reason(path, home=home, env=env)
        if reason:
            flagged.append({"role": role, "path": disp, "reason": reason})

    return {
        "checked_paths": checked,
        "flagged": flagged,
        "safe": len(flagged) == 0,
    }


def _default_pid_alive(pid):
    if not isinstance(pid, int) or not 0 < pid <= 0xFFFFFFFF:
        return False
    if os.name == "nt":
        import ctypes
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            WAIT_TIMEOUT = 0x00000102
            res = ctypes.windll.kernel32.WaitForSingleObject(handle, 0)
            return res == WAIT_TIMEOUT
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM


def _probe_lock_busy_readonly(lock_path):
    """Non-creating, non-writing OS lock probe. None means this account may not open the file."""
    p = Path(lock_path)
    if not os.path.lexists(p):
        return False
    try:
        info = p.lstat()
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return True
    if os.name == "nt":
        if info.st_size == 0:
            return False
        import msvcrt
        try:
            with p.open("r+b") as handle:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return True
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
                return False
        except OSError:
            return True
    import fcntl
    try:
        with p.open("rb") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            return False
    except PermissionError:
        return None
    except OSError:
        return True


def _read_small_pid(path):
    """Read an optional PID integer from a tiny lock/pid file (never reads large/secret files)."""
    try:
        st = Path(path).lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size == 0 or st.st_size > 1024:
            return None
        raw = Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if re.fullmatch(r"[1-9][0-9]{0,9}", raw):
        return int(raw)
    m = re.search(r'"pid"\s*:\s*([1-9][0-9]{0,9})(?![0-9])', raw)
    if m:
        return int(m.group(1))
    return None


def _is_log_path(path, logs_dir):
    p = Path(path)
    if logs_dir is not None and os.path.lexists(logs_dir) and _is_subpath(p, logs_dir):
        return True
    name = p.name.lower()
    return name.endswith(".log") or ".log." in name


def _audit_disk_and_locks(layout_info, *, home, now_ts, stale_lock_hours, max_disk_mb, pid_alive_fn):
    subpaths = layout_info["_canonical_subpaths"]
    logs_dir = subpaths["logs"]
    roots = []
    seen_roots = set()
    for candidate in (
        subpaths["logs"],
        subpaths["state"],
        *layout_info["_active_state_dirs"],
    ):
        p = Path(candidate)
        if not os.path.lexists(p) or p.is_symlink() or not p.is_dir():
            continue
        rkey = str(_safe_resolve(p))
        if rkey in seen_roots:
            continue
        # Skip if already contained in another scanned root.
        if any(_is_subpath(p, existing) for existing in roots):
            continue
        roots = [existing for existing in roots if not _is_subpath(existing, p)]
        seen_roots.add(rkey)
        roots.append(p)

    log_bytes = 0
    spool_bytes = 0
    log_files = 0
    spool_files = 0
    largest = []
    locks = []
    seen_files = set()

    stale_cutoff = max(0.0, float(stale_lock_hours)) * 3600.0
    for root_dir in roots:
        for cur, dirs, files in os.walk(root_dir, followlinks=False):
            cur_p = Path(cur)
            dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__"))
            for fname in sorted(files):
                fpath = cur_p / fname
                try:
                    st = fpath.lstat()
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    continue
                fkey = (st.st_dev, st.st_ino) if st.st_ino else str(fpath)
                if fkey in seen_files:
                    continue
                seen_files.add(fkey)

                size = int(st.st_size)
                if _is_log_path(fpath, logs_dir):
                    log_bytes += size
                    log_files += 1
                else:
                    spool_bytes += size
                    spool_files += 1
                largest.append((size, _display_path(fpath, home)))

                low = fname.lower()
                if low.endswith(".lock") or low.endswith(".pid"):
                    age_sec = max(0.0, now_ts - float(st.st_mtime))
                    pid = _read_small_pid(fpath)
                    if low.endswith(".lock"):
                        busy = _probe_lock_busy_readonly(fpath)
                        if busy is None:
                            state = "unknown"
                            reason = "not_readable"
                        elif busy:
                            state = "active"
                            reason = "os_lock_held"
                        elif pid is not None and not pid_alive_fn(pid):
                            state = "stale"
                            reason = f"dead_pid:{pid}"
                        elif size > 1 and age_sec >= stale_cutoff:
                            state = "stale"
                            reason = f"unlocked_older_than_{stale_lock_hours:g}h"
                        elif size <= 1:  # On Windows the connectors keep one byte in each lock file.
                            state = "idle"
                            reason = "unlocked_sentinel"
                        else:
                            state = "idle"
                            reason = "unlocked_recent"
                    else:
                        if pid is not None and pid_alive_fn(pid):
                            state = "active"
                            reason = f"pid_alive:{pid}"
                        elif pid is not None:
                            state = "stale"
                            reason = f"dead_pid:{pid}"
                        elif age_sec >= stale_cutoff:
                            state = "stale"
                            reason = f"unparseable_older_than_{stale_lock_hours:g}h"
                        else:
                            state = "idle"
                            reason = "recent_pid_file"
                    locks.append({
                        "path": _display_path(fpath, home),
                        "kind": "lock" if low.endswith(".lock") else "pid",
                        "state": state,
                        "reason": reason,
                        "pid": pid,
                        "age_hours": round(age_sec / 3600.0, 2),
                    })

    largest.sort(key=lambda item: (-item[0], item[1]))
    total_bytes = log_bytes + spool_bytes
    max_bytes = int(max(1, max_disk_mb) * 1024 * 1024)
    stale_locks = [lk for lk in locks if lk["state"] == "stale"]
    active_locks = [lk for lk in locks if lk["state"] == "active"]

    return {
        "disk": {
            "total_bytes": total_bytes,
            "log_bytes": log_bytes,
            "spool_bytes": spool_bytes,
            "file_count": log_files + spool_files,
            "log_file_count": log_files,
            "spool_file_count": spool_files,
            "threshold_bytes": max_bytes,
            "over_threshold": total_bytes > max_bytes,
            "largest_files": [{"path": p, "bytes": sz} for sz, p in largest[:5]],
        },
        "locks": {
            "total_count": len(locks),
            "active_count": len(active_locks),
            "stale_count": len(stale_locks),
            "stale_locks": stale_locks,
            "all_locks": locks,
        },
    }


def _audit_installed_releases(layout_info, manifest, home):
    """Read-only check of managed release active.json pointers if present."""
    pointers = []
    target_legatus = manifest.get("legatus_tree") if isinstance(manifest, dict) else None
    seen = set()
    candidates = [
        layout_info["_canonical_subpaths"]["state"] / "legatus",
        layout_info["_canonical_subpaths"]["state"],
        *layout_info["_active_state_dirs"],
    ]
    for base in candidates:
        active_file = Path(base) / "release" / "active.json"
        if not os.path.lexists(active_file):
            continue
        key = str(_safe_resolve(active_file))
        if key in seen:
            continue
        seen.add(key)
        data = _read_json_readonly(active_file)
        if not isinstance(data, dict):
            continue
        active = data.get("active") if isinstance(data.get("active"), dict) else {}
        tag = active.get("tag") if isinstance(active.get("tag"), str) else None
        leg_tree = active.get("legatus_tree") if isinstance(active.get("legatus_tree"), str) else None
        pointers.append({
            "path": _display_path(active_file, home),
            "active_tag": tag,
            "active_legatus_tree": leg_tree,
            "matches_manifest": (bool(leg_tree) and bool(target_legatus) and leg_tree == target_legatus) if target_legatus else None,
        })
    return pointers


def audit_local_host(*, host_label=None, home=None, env=None, platform=None,
                     lyra_home=None, repo=None, manifest_path=None, target_tag=None,
                     legatus_state=None, legatus_config=None, link_state=None,
                     stale_lock_hours=DEFAULT_STALE_LOCK_HOURS,
                     max_disk_mb=DEFAULT_MAX_DISK_MB,
                     git_runner=None, pid_alive_fn=None, now_ts=None):
    """Run a strictly read-only connector health & layout audit on the local host."""
    env_map = dict(os.environ) if env is None else dict(env)
    home_path = Path.home() if home is None else Path(home)
    plat = sys.platform if platform is None else str(platform)
    run_git = _run_git_readonly if git_runner is None else git_runner
    pid_alive = _default_pid_alive if pid_alive_fn is None else pid_alive_fn
    ts = time.time() if now_ts is None else float(now_ts)
    label = host_label or socket.gethostname() or "local"

    layout_full = _audit_layout(
        home_path,
        env_map,
        lyra_home=lyra_home,
        legatus_state=legatus_state,
        legatus_config=legatus_config,
        link_state=link_state,
    )

    # Resolve connector repo: explicit --repo > ~/.lyra/repo (if it is a checkout) > inferred repo.
    resolved_repo = None
    if repo is not None:
        resolved_repo = _expand_path(repo, home_path)
    else:
        canon_repo = layout_full["_canonical_subpaths"]["repo"]
        # An empty repo/ made by the migration steps must not hide the checkout really in use.
        if os.path.lexists(canon_repo / ".git"):
            resolved_repo = canon_repo
        else:
            resolved_repo = _infer_repo_root(run_git)

    manifest, manifest_file = _load_manifest(manifest_path=manifest_path, repo_root=resolved_repo)
    connector_info = _audit_connector_git(resolved_repo, manifest, target_tag, run_git, home_path)
    installed_releases = _audit_installed_releases(layout_full, manifest, home_path)
    perms_info = _audit_permissions(layout_full, home=home_path, platform=plat)
    sync_info = _audit_cloud_sync(layout_full, home=home_path, env=env_map)
    disk_locks = _audit_disk_and_locks(
        layout_full,
        home=home_path,
        now_ts=ts,
        stale_lock_hours=stale_lock_hours,
        max_disk_mb=max_disk_mb,
        pid_alive_fn=pid_alive,
    )

    critical_findings = []
    warnings = []

    # Cloud-sync critical findings.
    for item in sync_info["flagged"]:
        critical_findings.append(f"cloud_synced_path:{item['path']}:{item['reason']}")

    # Permission findings.
    for issue in perms_info["issues"]:
        tag = f"{issue['code']}:{issue['path']}"
        if issue.get("mode"):
            tag += f"({issue['mode']})"
        if issue["severity"] == "critical":
            critical_findings.append(tag)
        else:
            warnings.append(tag)

    # Manifest drift & repo hygiene findings.
    drift = connector_info["drift_status"]
    if drift == "unsupported":
        critical_findings.append(f"unsupported_manifest_drift:{connector_info['drift_reason'] or 'protocol'}")
    elif drift == "diverged":
        critical_findings.append(f"unsupported_manifest_drift:{connector_info['drift_reason'] or 'diverged'}")
    elif drift == "behind":
        warnings.append(f"connector_behind_manifest:{connector_info['drift_reason'] or 'behind'}")
    elif drift == "unknown" and manifest is not None:
        warnings.append(f"connector_drift_unknown:{connector_info['drift_reason'] or 'unknown'}")

    if connector_info.get("dirty_connectors"):
        warnings.append(f"dirty_connector_worktree:{connector_info['dirty_connectors_count']}")
    elif connector_info.get("dirty"):
        warnings.append(f"dirty_worktree:{connector_info['dirty_count']}")
    if connector_info.get("detached") and drift != "up_to_date":
        warnings.append("detached_head")

    for rel in installed_releases:
        if rel.get("matches_manifest") is False:
            warnings.append(f"installed_release_drift:{rel.get('active_tag') or 'unknown'}")

    # Layout migration warnings.
    if layout_full["classification"] == "legacy":
        warnings.append("legacy_connector_layout")
    elif layout_full["classification"] == "mixed":
        warnings.append("mixed_connector_layout")

    # Disk & stale lock warnings.
    if disk_locks["disk"]["over_threshold"]:
        warnings.append(
            f"high_disk_usage:{_format_bytes(disk_locks['disk']['total_bytes'])}"
            f">{_format_bytes(disk_locks['disk']['threshold_bytes'])}"
        )
    for lk in disk_locks["locks"]["stale_locks"]:
        warnings.append(f"stale_lock:{lk['path']}({lk['reason']})")

    if critical_findings:
        status = "critical"
    elif warnings:
        status = "warning"
    else:
        status = "healthy"

    layout_public = {
        k: v for k, v in layout_full.items() if not k.startswith("_")
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "host",
        "read_only": True,
        "generated_at": _utc_now_iso(ts),
        "host": label,
        "platform": plat,
        "status": status,
        "manifest_source": _display_path(manifest_file, home_path) if manifest_file is not None else None,
        "connector": connector_info,
        "installed_releases": installed_releases,
        "layout": layout_public,
        "permissions": perms_info,
        "cloud_sync": sync_info,
        "disk": disk_locks["disk"],
        "locks": disk_locks["locks"],
        "critical_findings": critical_findings,
        "warnings": warnings,
    }


def _check_host_snapshot(rep, label):
    """Refuse a snapshot this version did not write, instead of counting its host as healthy."""
    def _need(ok, what):
        if not ok:
            raise ValueError(f"{label}: invalid host snapshot ({what})")

    def _is_count(value):
        return type(value) is int and 0 <= value <= _MAX_COUNT

    def _is_text_list(value):
        return isinstance(value, list) and all(isinstance(item, str) for item in value)

    version = rep.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ValueError(f"{label}: unsupported schema_version {str(version)[:20]!r} (expected {SCHEMA_VERSION})")
    _need(isinstance(rep["host"], str) and rep["host"].strip(), "host")
    for name in ("connector", "layout", "permissions", "cloud_sync", "disk", "locks"):
        _need(isinstance(rep.get(name), dict), name)
    for name in ("critical_findings", "warnings"):
        _need(_is_text_list(rep.get(name)), name)

    conn, layout, perms = rep["connector"], rep["layout"], rep["permissions"]
    sync, disk, locks = rep["cloud_sync"], rep["disk"], rep["locks"]
    _need(conn.get("drift_status") in _DRIFTS, "connector.drift_status")
    _need(conn.get("head_commit") is None or isinstance(conn["head_commit"], str), "connector.head_commit")
    _need(layout.get("classification") in _LAYOUTS, "layout.classification")
    _need(_is_text_list(layout.get("migration_hints")), "layout.migration_hints")
    _need(isinstance(perms.get("checked"), bool), "permissions.checked")
    for name in ("critical_count", "warning_count"):
        _need(_is_count(perms.get(name)), f"permissions.{name}")
    _need(isinstance(sync.get("safe"), bool) and isinstance(sync.get("flagged"), list), "cloud_sync")
    _need(_is_count(disk.get("total_bytes")), "disk.total_bytes")
    for name in ("active_count", "stale_count"):
        _need(_is_count(locks.get(name)), f"locks.{name}")

    crits, warns = rep["critical_findings"], rep["warnings"]
    _need(rep.get("status") == ("critical" if crits else "warning" if warns else "healthy"), "status")
    section_is_critical = (
        perms["critical_count"] > 0 or not sync["safe"] or conn["drift_status"] in ("unsupported", "diverged")
    )
    _need(crits or not section_is_critical, "critical section without a critical finding")


def _extract_host_reports(payload, source_label, *, depth=0):
    if depth > 4:
        raise ValueError(f"{source_label}: snapshots are nested too deeply")
    if isinstance(payload, list):
        out = []
        for idx, item in enumerate(payload):
            out.extend(_extract_host_reports(item, f"{source_label}[{idx}]", depth=depth + 1))
        return out
    if not isinstance(payload, dict):
        raise ValueError(f"{source_label}: expected a JSON object or list of host snapshots")
    mode = payload.get("mode")
    if mode == "fleet" and isinstance(payload.get("hosts"), list):
        return _extract_host_reports(payload["hosts"], f"{source_label}.hosts", depth=depth + 1)
    if "host" not in payload or "layout" not in payload or "connector" not in payload:
        raise ValueError(f"{source_label}: missing required host snapshot keys ('host', 'layout', 'connector')")
    _check_host_snapshot(payload, source_label)
    return [payload]


def aggregate_host_reports(reports, *, now_ts=None):
    """Aggregate one or more local host JSON snapshots into a fleet report (zero SSH)."""
    normalized = []
    for idx, rep in enumerate(reports):
        normalized.extend(_extract_host_reports(rep, f"report[{idx}]"))

    if not normalized:
        raise ValueError("no host snapshots to aggregate")

    status_counts = dict.fromkeys(_STATUSES, 0)
    layout_counts = dict.fromkeys(_LAYOUTS, 0)
    drift_counts = dict.fromkeys(_DRIFTS, 0)
    host_counts = {}
    total_disk_bytes = 0
    critical_findings = []
    warnings = []
    migration_hints = {}

    for rep in normalized:
        host_name = rep["host"]
        host_counts[host_name] = host_counts.get(host_name, 0) + 1
        status_counts[rep["status"]] += 1
        layout_counts[rep["layout"]["classification"]] += 1
        drift_counts[rep["connector"]["drift_status"]] += 1
        total_disk_bytes += rep["disk"]["total_bytes"]
        critical_findings.extend(f"{host_name}: {f}" for f in rep["critical_findings"])
        warnings.extend(f"{host_name}: {w}" for w in rep["warnings"])
        if rep["layout"]["migration_hints"]:
            migration_hints[host_name] = list(rep["layout"]["migration_hints"])

    # Two snapshots with one label are either an old copy or two hosts that hide each other.
    warnings.extend(
        f"{name}: duplicate_host_label:{count} snapshots" for name, count in host_counts.items() if count > 1
    )
    total_critical = len(critical_findings)
    total_warnings = len(warnings)

    fleet_status = "critical" if total_critical > 0 else ("warning" if total_warnings > 0 else "healthy")
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "fleet",
        "read_only": True,
        "generated_at": _utc_now_iso(now_ts),
        "status": fleet_status,
        "host_count": len(normalized),
        "summary": {
            "status_counts": status_counts,
            "layout_counts": layout_counts,
            "drift_counts": drift_counts,
            "total_critical": total_critical,
            "total_warnings": total_warnings,
            "total_disk_bytes": total_disk_bytes,
        },
        "critical_findings": critical_findings,
        "warnings": warnings,
        "migration_hints": migration_hints,
        "hosts": normalized,
    }


def _host_row_cells(rep):
    conn = rep.get("connector") or {}
    layout = rep.get("layout") or {}
    perms = rep.get("permissions") or {}
    sync = rep.get("cloud_sync") or {}
    locks = rep.get("locks") or {}
    disk = rep.get("disk") or {}

    drift = str(conn.get("drift_status") or "unknown")
    flags = []
    if conn.get("dirty_connectors"):
        flags.append("dirty-conn")
    elif conn.get("dirty"):
        flags.append("dirty")
    if conn.get("detached"):
        flags.append("detached")
    drift_cell = drift if not flags else f"{drift}({','.join(flags)})"

    if perms.get("checked") is False:
        perm_cell = "n/a"
    elif perms.get("critical_count", 0) > 0:
        perm_cell = f"CRIT({perms['critical_count']})"
    elif perms.get("warning_count", 0) > 0:
        perm_cell = f"warn({perms['warning_count']})"
    else:
        perm_cell = "ok"

    sync_cell = "ok" if sync.get("safe", True) else f"SYNC({len(sync.get('flagged') or [])})"
    stale_n = int(locks.get("stale_count") or 0)
    active_n = int(locks.get("active_count") or 0)
    lock_cell = f"stale:{stale_n}" if stale_n > 0 else f"ok({active_n} act)"

    return [
        _printable(rep.get("host") or "-"),
        str(layout.get("classification") or "-"),
        drift_cell,
        _short_sha(conn.get("head_commit")),
        perm_cell,
        sync_cell,
        lock_cell,
        _format_bytes(disk.get("total_bytes") or 0),
        str(rep.get("status") or "-").upper(),
    ]


def format_human_report(report):
    """Render a compact, secret-free table plus findings & non-destructive migration hints."""
    hosts = report["hosts"] if report.get("mode") == "fleet" else [report]
    headers = ["HOST", "LAYOUT", "DRIFT", "COMMIT", "PERMS", "SYNC", "LOCKS", "DISK", "STATUS"]
    rows = [_host_row_cells(rep) for rep in hosts]
    widths = [
        max(len(headers[i]), max((len(r[i]) for r in rows), default=0))
        for i in range(len(headers))
    ]

    def _fmt_row(cells):
        return "  ".join(cells[i].ljust(widths[i]) for i in range(len(headers))).rstrip()

    lines = []
    if report.get("mode") == "fleet":
        s = report["summary"]
        lines.append(
            f"FLEET HEALTH: {report['status'].upper()} | hosts={report['host_count']} "
            f"critical={s['total_critical']} warnings={s['total_warnings']} "
            f"disk={_format_bytes(s['total_disk_bytes'])}"
        )
    else:
        conn = report.get("connector") or {}
        tgt = (conn.get("manifest") or {}).get("target_tag") or "-"
        lines.append(
            f"HOST HEALTH: {report['status'].upper()} | host={report['host']} "
            f"target={tgt} critical={len(report['critical_findings'])} warnings={len(report['warnings'])}"
        )

    lines.append(_fmt_row(headers))
    lines.append(_fmt_row(["-" * w for w in widths]))
    for r in rows:
        lines.append(_fmt_row(r))

    crits = report.get("critical_findings") or []
    warns = report.get("warnings") or []
    if crits:
        lines.append("")
        lines.append("Critical findings:")
        for item in crits:
            lines.append(f"  [CRIT] {item}")
    if warns:
        lines.append("")
        lines.append("Warnings:")
        for item in warns:
            lines.append(f"  [WARN] {item}")

    if report.get("mode") == "fleet":
        hint_map = report.get("migration_hints") or {}
        if hint_map:
            lines.append("")
            lines.append("Migration hints (non-destructive):")
            for host_name, hlist in hint_map.items():
                for hint in hlist:
                    lines.append(f"  [{host_name}] {hint}")
    else:
        hints = (report.get("layout") or {}).get("migration_hints") or []
        if hints:
            lines.append("")
            lines.append("Migration hints (non-destructive):")
            for hint in hints:
                lines.append(f"  - {hint}")

    return "\n".join(_printable(line) for line in lines)


def _finite_amount(raw):
    value = float(raw)
    if not math.isfinite(value) or not 0 <= value <= 1e9:
        raise argparse.ArgumentTypeError(f"expected a number from 0 to 1e9, not {raw!r}")
    return value


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Strictly read-only Lyra connector health and single-root (~/.lyra/) layout migration audit. "
            "Inspects the local host or aggregates multi-host JSON snapshots with --from-json (zero SSH)."
        )
    )
    parser.add_argument(
        "--from-json",
        nargs="+",
        metavar="FILE",
        help="aggregate one or more host snapshot JSON files (or '-' for stdin) without SSH or local probing",
    )
    parser.add_argument("--host-label", help="logical host label for this snapshot (defaults to local hostname)")
    parser.add_argument("--lyra-home", help="override canonical ~/.lyra root (defaults to $LYRA_HOME or ~/.lyra)")
    parser.add_argument("--repo", help="override local connector Git checkout path")
    parser.add_argument("--manifest", help="override path to server/lyra_server/legatus_manifest.json")
    parser.add_argument("--target-tag", help="override target release tag from manifest")
    parser.add_argument("--legatus-state", help="override Legatus state directory (read-only)")
    parser.add_argument("--legatus-config", help="override Legatus host.json path (read-only)")
    parser.add_argument("--link-state", help="override lyra-link state directory (read-only)")
    parser.add_argument(
        "--stale-lock-hours",
        type=_finite_amount,
        default=DEFAULT_STALE_LOCK_HOURS,
        help=f"hours before an unlocked lockfile is flagged stale (default: {DEFAULT_STALE_LOCK_HOURS:g})",
    )
    parser.add_argument(
        "--max-disk-mb",
        type=_finite_amount,
        default=DEFAULT_MAX_DISK_MB,
        help=f"log+spool disk warning threshold in MiB (default: {DEFAULT_MAX_DISK_MB})",
    )
    parser.add_argument("--json", dest="as_json", action="store_true", help="output machine-readable JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero (1) when critical hygiene findings are present",
    )
    return parser


def _refuse_constant(name):
    raise ValueError(f"{name} is not a JSON number")


def _load_json_inputs(paths):
    loaded = []
    for raw in paths:
        if raw == "-":
            data = getattr(sys.stdin, "buffer", sys.stdin).read()
        else:
            p = Path(raw)
            if not p.is_file():
                raise ValueError(f"snapshot file not found: {raw}")
            data = p.read_bytes()
        try:
            # Bytes let json recognize the UTF-16 or marked UTF-8 that a Windows `>` writes.
            if isinstance(data, str):
                data = data.encode("utf-8", "surrogatepass")
            loaded.append(json.loads(data, parse_constant=_refuse_constant))
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"{'stdin' if raw == '-' else raw}: not a readable JSON snapshot ({exc})") from exc
    return loaded


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.from_json:
            snapshots = _load_json_inputs(args.from_json)
            report = aggregate_host_reports(snapshots)
        else:
            report = audit_local_host(
                host_label=args.host_label,
                lyra_home=args.lyra_home,
                repo=args.repo,
                manifest_path=args.manifest,
                target_tag=args.target_tag,
                legatus_state=args.legatus_state,
                legatus_config=args.legatus_config,
                link_state=args.link_state,
                stale_lock_hours=args.stale_lock_hours,
                max_disk_mb=args.max_disk_mb,
            )
    except (OSError, ValueError) as exc:
        _emit(_printable(f"fleet_health_audit: {exc}"), sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _emit(format_human_report(report), sys.stdout)

    if args.strict and report.get("critical_findings"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
