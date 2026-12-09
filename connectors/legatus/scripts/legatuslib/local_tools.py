"""Minimal auditable v1 workspace tools and defense-in-depth policy enforcement."""
import fnmatch
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

from . import attachments, config, policy as policy_mod


READ_OUTPUT_CAP_BYTES = 32 * 1024
EXEC_OUTPUT_CAP_BYTES = 32 * 1024
GREP_MAX_FILE_BYTES = 1024 * 1024
WRITE_MAX_BYTES = 512 * 1024
BINARY_SNIFF_BYTES = 8192
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv"})

PERMISSION_OPTIONS = [
    {"kind": "allow_once", "optionId": "allow"},
    {"kind": "reject_once", "optionId": "deny"},
]

POLICY_KINDS = {
    "read_file": "read",
    "list_dir": "read",
    "grep": "read",
    "edit_file": "edit",
    "write_file": "edit",
    "run_command": "execute",
}

EVENT_KINDS = {
    "read_file": "read",
    "list_dir": "read",
    "grep": "read",
    "edit_file": "edit",
    "write_file": "edit",
    "run_command": "execute",
}

SYSTEM_PROMPT = (
    "You are a coding and research assistant operating inside a local workspace via tool calls.\n"
    "- Inspect before modifying: use list_dir, grep, and read_file to verify exact paths and contents.\n"
    "- Use edit_file for targeted exact-match changes (set old_string with unique context) and write_file only for new files or small full writes.\n"
    "- Keep arguments concise; never fabricate file paths, command results, or skipped checks.\n"
    "- If a tool call is denied by host policy, stop retrying it and answer without that step."
)


def _tool_def(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


TOOL_SCHEMAS = (
    _tool_def(
        "read_file",
        "Read UTF-8 text lines with 1-based line numbers.",
        {
            "path": {"type": "string", "description": "File path."},
            "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
            "end_line": {"type": "integer", "description": "1-based inclusive end line (optional; default reads up to 200 lines from start_line, max 400)."},
        },
        ["path"],
    ),
    _tool_def(
        "list_dir",
        "List files and directories under a directory.",
        {
            "path": {"type": "string", "description": "Directory path (default '.')."},
            "depth": {"type": "integer", "description": "Recursion depth 1..4 (default 2)."},
            "max_entries": {"type": "integer", "description": "Max entries 1..500 (default 200)."},
        },
        [],
    ),
    _tool_def(
        "grep",
        "Search UTF-8 workspace files with a regex pattern.",
        {
            "pattern": {"type": "string", "description": "Regular expression pattern."},
            "path": {"type": "string", "description": "Directory or file path (default '.')."},
            "glob": {"type": "string", "description": "Optional relative filename glob (e.g. '*.py')."},
            "max_matches": {"type": "integer", "description": "Max matches 1..200 (default 50)."},
        },
        ["pattern"],
    ),
    _tool_def(
        "edit_file",
        "Replace an exact string in an existing file.",
        {
            "path": {"type": "string", "description": "File path."},
            "old_string": {"type": "string", "description": "Exact existing text to replace."},
            "new_string": {"type": "string", "description": "Replacement text."},
            "replace_all": {"type": "boolean", "description": "Replace every occurrence (default false)."},
        },
        ["path", "old_string", "new_string"],
    ),
    _tool_def(
        "write_file",
        "Create or overwrite a UTF-8 file inside the workspace.",
        {
            "path": {"type": "string", "description": "File path."},
            "content": {"type": "string", "description": "Complete file contents."},
        },
        ["path", "content"],
    ),
    _tool_def(
        "run_command",
        "Execute a bounded non-interactive shell command.",
        {
            "command": {"type": "string", "description": "Shell command line."},
            "description": {"type": "string", "description": "Optional one-line intent for progress."},
            "cwd": {"type": "string", "description": "Optional working directory."},
            "timeout_seconds": {"type": "integer", "description": "Timeout 1..600s (default 60, capped by session command_timeout_seconds)."},
        },
        ["command"],
    ),
)

_SCHEMAS_BY_NAME = {item["function"]["name"]: item for item in TOOL_SCHEMAS}


def static_tools(*, shell_tool=True):
    """Return static OpenAI tool schemas for the session config (KV-cache stable across turns)."""
    names = (
        ("read_file", "list_dir", "grep", "edit_file", "write_file", "run_command")
        if shell_tool
        else ("read_file", "list_dir", "grep", "edit_file", "write_file")
    )
    return [_SCHEMAS_BY_NAME[name] for name in names]


def default_protected_dirs(workspace, session_dir=None):
    """Build protected Legatus config/state paths without bricking a sibling test workspace."""
    try:
        ws_root = Path(workspace).resolve()
    except (OSError, RuntimeError, ValueError):
        ws_root = Path(workspace)
    protected = []

    def _add(cand, *, skip_if_contains_ws=False):
        if cand is None:
            return
        try:
            resolved = Path(cand).resolve()
        except (OSError, RuntimeError, ValueError):
            resolved = Path(os.path.abspath(str(cand)))
        if skip_if_contains_ws and (ws_root == resolved or ws_root.is_relative_to(resolved)):
            return
        protected.append(Path(cand))

    for getter, is_config_file in ((config.state_dir, False), (config.config_path, True)):
        try:
            target = getter()
        except (OSError, ValueError, RuntimeError):
            continue
        if is_config_file:
            _add(target, skip_if_contains_ws=False)
            _add(target.parent, skip_if_contains_ws=True)
        else:
            _add(target, skip_if_contains_ws=True)
    if session_dir is not None:
        _add(session_dir, skip_if_contains_ws=True)
    return tuple(protected)


def _norm_protected_entries(protected_dirs):
    entries = []
    for p in protected_dirs or ():
        try:
            raw = Path(p)
            abs_p = raw if raw.is_absolute() else Path(os.path.abspath(str(raw)))
            entries.append(Path(os.path.normpath(str(abs_p))))
            entries.append(raw.parent.resolve() / raw.name)
            entries.append(raw.resolve())
        except (OSError, RuntimeError, ValueError):
            return None
    return entries


def _resolve_user_path(raw_path, ws_root):
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        return None, None
    # Never implicitly expand '~' (avoid HOME dependency and home traversal surprises).
    if raw_path.startswith("~"):
        return None, None
    try:
        cand = Path(raw_path)
        if not cand.is_absolute():
            lexical = Path(os.path.normpath(str(ws_root / cand)))
            resolved = (ws_root / cand).resolve()
        else:
            lexical = Path(os.path.normpath(str(cand)))
            resolved = cand.resolve()
        return lexical, resolved
    except (OSError, RuntimeError, ValueError):
        return None, None


def _matches_protected(raw_path, ws_root, protected_entries):
    if not protected_entries:
        return False
    lexical, resolved = _resolve_user_path(raw_path, ws_root)
    if lexical is None or resolved is None:
        return True
    case_ins = sys.platform in ("darwin", "win32")
    for cand in (lexical, resolved):
        if any(policy_mod._path_matches_entry(cand, entry, case_insensitive=case_ins) for entry in protected_entries):
            return True
    return False


def _resolved_in_roots(resolved, roots):
    case_ins = sys.platform in ("darwin", "win32")
    return any(policy_mod._path_matches_entry(resolved, r, case_insensitive=case_ins) for r in roots)


def _norm_attachments_roots(attachments_dir):
    return attachments.validated_root(attachments_dir)


def _in_attachments_dir(raw_path, ws_root, attachments_dir):
    return attachments.is_within_validated_root(
        raw_path,
        ws_root,
        attachments_dir,
        case_insensitive=sys.platform in ("darwin", "win32"),
    )


def _is_attachment_subpath(entry_path, att_roots):
    if att_roots is None:
        return False
    try:
        if attachments.redirected(entry_path):
            return False
        return _resolved_in_roots(entry_path, att_roots) and _resolved_in_roots(entry_path.resolve(), (att_roots[1],))
    except (OSError, RuntimeError, ValueError):
        return False


def _has_escaping_symlink_prefix(raw_path, ws_root):
    """Fail closed if any existing path component redirects outside ws_root."""
    cand = Path(raw_path)
    base = Path(cand.anchor) if cand.is_absolute() else ws_root
    parts = cand.parts[1:] if cand.is_absolute() else cand.parts
    cur = base
    try:
        if cand.is_absolute() and not _resolved_in_roots(base.resolve(), (ws_root,)):
            # For an absolute path outside ws_root (which is not allowed when confined), check parent chain via resolve.
            pass
        for part in parts:
            if not part or part == ".":
                continue
            cur = cur / part
            if os.path.lexists(cur):
                resolved_cur = cur.resolve()
                if not _resolved_in_roots(resolved_cur, (ws_root,)):
                    return True
    except (OSError, RuntimeError, ValueError):
        return True
    return False


def build_tool_descriptor(name, args):
    """Construct an ACP-compatible descriptor for policy.py and events.normalize."""
    raw = args if isinstance(args, dict) else {}
    event_kind = EVENT_KINDS.get(name, "other")
    policy_kind = POLICY_KINDS.get(name, "other")
    if name in ("read_file", "edit_file", "write_file"):
        path_val = raw.get("path")
        locs = [{"path": path_val}] if isinstance(path_val, str) else []
        raw_input = dict(raw)
        if locs:
            return event_kind, policy_kind, {"kind": event_kind, "title": name, "locations": locs, "rawInput": raw_input}
        return event_kind, policy_kind, {"kind": event_kind, "title": name, "rawInput": raw_input}
    if name in ("list_dir", "grep"):
        raw_path = raw.get("path") if "path" in raw and raw.get("path") is not None else "."
        locs = [{"path": raw_path}] if isinstance(raw_path, str) else []
        raw_input = {k: v for k, v in raw.items()}
        if "path" not in raw_input or raw_input.get("path") is None:
            raw_input["path"] = "."
        desc = {"kind": event_kind, "title": name, "locations": locs, "rawInput": raw_input}
        if name == "grep":
            desc["_meta"] = {"x.ai/tool": {"kind": "read", "name": "Grep"}}
        else:
            desc["_meta"] = {"x.ai/tool": {"kind": "read", "name": "List"}}
        return event_kind, policy_kind, desc
    if name == "run_command":
        raw_input = dict(raw)
        raw_input.pop("description", None)
        cwd_val = raw.get("cwd")
        locs = [{"path": cwd_val}] if isinstance(cwd_val, str) else []
        return event_kind, policy_kind, {"kind": event_kind, "title": name, "locations": locs, "rawInput": raw_input}
    return "other", "other", {"kind": "other", "title": str(name), "rawInput": dict(raw)}


def authorize_tool_call(
    name,
    args,
    *,
    policy,
    workspace,
    protected_dirs=(),
    attachments_dir=None,
    shell_tool=True,
    guest_turn=False,
):
    """Authorize one parsed local tool call using Legatus policy.py plus defense-in-depth."""
    event_kind, policy_kind, descriptor = build_tool_descriptor(name, args)
    if name not in POLICY_KINDS or not isinstance(args, dict):
        return False, policy_kind, descriptor, "denied: unknown or malformed tool"
    if policy == "deny_all":
        return False, policy_kind, descriptor, "denied by host policy"
    if name == "run_command" and not shell_tool:
        return False, policy_kind, descriptor, "denied: shell tool disabled"

    try:
        ws_root = Path(workspace).resolve()
    except (OSError, RuntimeError, ValueError):
        return False, policy_kind, descriptor, "denied by host policy"

    protected_entries = _norm_protected_entries(protected_dirs)
    if protected_entries is None:
        return False, policy_kind, descriptor, "denied by host policy"

    # Reject non-string/tilde/NUL paths cleanly before policy checks.
    if name in ("read_file", "edit_file", "write_file"):
        p = args.get("path")
        if not isinstance(p, str) or not p or "\x00" in p or p.startswith("~"):
            return False, policy_kind, descriptor, "denied: invalid or outside path"
        if _matches_protected(p, ws_root, protected_entries) and not (
            name == "read_file" and _in_attachments_dir(p, ws_root, attachments_dir)
        ):
            return False, policy_kind, descriptor, "denied: protected path"
    elif name in ("list_dir", "grep"):
        p = args.get("path", ".")
        if p is None:
            p = "."
        if not isinstance(p, str) or not p or "\x00" in p or p.startswith("~"):
            return False, policy_kind, descriptor, "denied: invalid or outside path"
        if _matches_protected(p, ws_root, protected_entries) and not _in_attachments_dir(
            p, ws_root, attachments_dir
        ):
            return False, policy_kind, descriptor, "denied: protected path"
        if name == "grep" and args.get("glob") is not None:
            if not policy_mod._is_safe_glob_pattern(args.get("glob")):
                return False, policy_kind, descriptor, "denied: unsafe glob pattern"
    elif name == "run_command":
        if not isinstance(args.get("command"), str) or not args.get("command").strip():
            return False, policy_kind, descriptor, "denied: command must be a nonempty string"
        cwd_val = args.get("cwd")
        if cwd_val is not None:
            if not isinstance(cwd_val, str) or not cwd_val or "\x00" in cwd_val or cwd_val.startswith("~"):
                return False, policy_kind, descriptor, "denied: invalid cwd"
            if _matches_protected(cwd_val, ws_root, protected_entries):
                return False, policy_kind, descriptor, "denied: protected cwd"
            _, cwd_res = _resolve_user_path(cwd_val, ws_root)
            if cwd_res is None:
                return False, policy_kind, descriptor, "denied: invalid cwd"
            if policy != "full_access" and not _resolved_in_roots(cwd_res, (ws_root,)):
                return False, policy_kind, descriptor, "denied: cwd outside workspace"

    read_roots = None
    if policy in ("read_only", "workspace_write") or guest_turn:
        roots = [ws_root]
        att_roots = _norm_attachments_roots(attachments_dir)
        if att_roots is not None:
            roots.append(att_roots[1])
        read_roots = tuple(roots)

    perm_descriptor = {
        **descriptor,
        # Force policy._allowed_read check on all read-only filesystem tools.
        "kind": "read" if name in ("read_file", "list_dir", "grep") else event_kind,
    }
    try:
        _, granted = policy_mod.permission_choice(
            perm_descriptor,
            list(PERMISSION_OPTIONS),
            policy=policy,
            workspace=ws_root,
            protected_dirs=protected_dirs,
            allowed_read_roots=read_roots,
            tool_name="Grep" if name == "grep" else name,
        )
    except ValueError:
        return False, policy_kind, descriptor, "denied by host policy"

    if not granted:
        return False, policy_kind, descriptor, "denied by host policy"

    # Guest mode enforces read_only ceiling even if permission_choice allowed read_roots.
    if guest_turn and policy_kind != "read":
        return False, policy_kind, descriptor, "denied by host policy"

    return True, policy_kind, descriptor, None


def _truncate_utf8_bytes(data, cap):
    if len(data) <= cap:
        return data.decode("utf-8", errors="replace"), False
    clipped = data[:cap]
    while clipped and (clipped[-1] & 0xC0) == 0x80:
        clipped = clipped[:-1]
    return clipped.decode("utf-8", errors="replace"), True


def _format_exec_output(data, cap=EXEC_OUTPUT_CAP_BYTES):
    if len(data) <= cap:
        return data.decode("utf-8", errors="replace"), False
    head_len = cap // 2
    tail_len = cap - head_len
    head = data[:head_len]
    while head and (head[-1] & 0xC0) == 0x80:
        head = head[:-1]
    tail = data[-tail_len:]
    while tail and (tail[0] & 0xC0) == 0x80:
        tail = tail[1:]
    omitted = len(data) - len(head) - len(tail)
    text = (
        head.decode("utf-8", errors="replace")
        + f"\n... ({omitted} bytes truncated) ...\n"
        + tail.decode("utf-8", errors="replace")
    )
    return text, True


def _verify_io_target(raw_path, ws_root, protected_entries, *, roots=None, is_write=False, attachments_dir=None):
    lexical, resolved = _resolve_user_path(raw_path, ws_root)
    if lexical is None or resolved is None:
        return None, "Error: invalid path"
    if _matches_protected(raw_path, ws_root, protected_entries) and not (
        not is_write and _in_attachments_dir(raw_path, ws_root, attachments_dir)
    ):
        return None, "Error: path targets protected directory"
    if roots is not None and not _resolved_in_roots(resolved, roots):
        return None, "Error: path escapes allowed workspace roots"
    if is_write:
        if resolved == ws_root:
            return None, "Error: cannot overwrite workspace root directory"
        if roots is not None and _has_escaping_symlink_prefix(raw_path, ws_root):
            return None, "Error: symlink redirects outside workspace"
    return resolved, None


def _read_roots(ws_root, attachments_dir, policy, guest_turn):
    if policy in ("read_only", "workspace_write") or guest_turn:
        roots = [ws_root]
        att_roots = _norm_attachments_roots(attachments_dir)
        if att_roots is not None:
            roots.append(att_roots[1])
        return tuple(roots)
    return None


def _write_roots(ws_root, policy, guest_turn):
    if policy in ("allow_all", "full_access") and not guest_turn:
        return None
    return (ws_root,)


def _clamp_int(val, default, lo, hi):
    if type(val) is int:
        return max(lo, min(hi, val))
    return default


def _exec_read_file(args, ws_root, protected_entries, roots, *, attachments_dir=None):
    raw_path = args.get("path")
    target, err = _verify_io_target(
        raw_path, ws_root, protected_entries, roots=roots, attachments_dir=attachments_dir
    )
    if err:
        return False, err
    if not target.exists():
        return False, f"Error: file not found: {raw_path}"
    if target.is_dir():
        return False, f"Error: path is a directory: {raw_path}"
    start_line = max(1, _clamp_int(args.get("start_line"), 1, 1, 10_000_000))
    raw_end = args.get("end_line")
    if type(raw_end) is int:
        if raw_end < 1:
            return False, f"Error: end_line must be >= 1: {raw_end}"
        if raw_end < start_line:
            return True, f"(no lines in range {start_line}..{raw_end})"
        max_lines = min(400, raw_end - start_line + 1)
    else:
        max_lines = 200
    try:
        with target.open("rb") as fh:
            head = fh.read(BINARY_SNIFF_BYTES)
            if b"\x00" in head:
                return False, f"Error: binary file refused: {raw_path}"
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            selected = []
            total_bytes = 0
            truncated_bytes = False
            truncated_lines = False
            lineno = 0
            for lineno, line in enumerate(fh, 1):
                if lineno < start_line:
                    continue
                if len(selected) >= max_lines:
                    truncated_lines = True
                    break
                text_line = line.rstrip("\r\n")
                formatted = f"{lineno}: {text_line}\n"
                encoded_len = len(formatted.encode("utf-8"))
                if total_bytes + encoded_len > READ_OUTPUT_CAP_BYTES:
                    if not selected:
                        clipped, _ = _truncate_utf8_bytes(formatted.encode("utf-8"), READ_OUTPUT_CAP_BYTES)
                        selected.append(clipped)
                    truncated_bytes = True
                    break
                selected.append(formatted)
                total_bytes += encoded_len
        if not selected:
            if start_line > max(1, lineno):
                return True, f"(no lines at or after line {start_line}; file has {lineno} lines)"
            return True, "(empty file)"
        out = "".join(selected).rstrip("\n")
        if truncated_bytes or truncated_lines:
            out += f"\n... (truncated; continue from line {start_line + len(selected)})"
        return True, out
    except OSError as exc:
        return False, f"Error reading {raw_path}: {type(exc).__name__}"


def _exec_list_dir(args, ws_root, protected_entries, roots, *, attachments_dir=None):
    raw_path = args.get("path", ".")
    if raw_path is None:
        raw_path = "."
    target, err = _verify_io_target(
        raw_path, ws_root, protected_entries, roots=roots, attachments_dir=attachments_dir
    )
    if err:
        return False, err
    if not target.exists():
        return False, f"Error: path not found: {raw_path}"
    if not target.is_dir():
        return False, f"Error: not a directory: {raw_path}"
    max_depth = _clamp_int(args.get("depth"), 2, 1, 4)
    max_entries = _clamp_int(args.get("max_entries"), 200, 1, 500)
    entries = []
    truncated = False
    case_ins = sys.platform in ("darwin", "win32")
    att_roots = _norm_attachments_roots(attachments_dir)
    is_att_search = _in_attachments_dir(raw_path, ws_root, attachments_dir)

    def walk(cur_dir, rel_prefix, cur_depth):
        nonlocal truncated
        if cur_depth > max_depth or len(entries) >= max_entries:
            return
        try:
            items = sorted(os.scandir(cur_dir), key=lambda e: e.name)
        except OSError:
            return
        dirs_to_recurse = []
        for entry in items:
            if len(entries) >= max_entries:
                truncated = True
                return
            name = entry.name
            entry_path = Path(entry.path)
            try:
                is_redir = attachments.redirected(entry_path)
            except OSError:
                continue
            if is_att_search:
                if is_redir or not _in_attachments_dir(str(entry_path), ws_root, attachments_dir):
                    continue
            else:
                is_att = not is_redir and _is_attachment_subpath(entry_path, att_roots)
                if not is_att and any(
                    policy_mod._path_matches_entry(entry_path, p, case_insensitive=case_ins)
                    for p in protected_entries
                ):
                    continue
            rel = f"{rel_prefix}{name}"
            if is_redir:
                entries.append(f"{rel} -> [symlink]")
                continue
            is_dir = False
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                is_dir = False
            if is_dir:
                if name in SKIP_DIRS:
                    entries.append(f"{rel}/ (skipped)")
                    continue
                entries.append(f"{rel}/")
                if cur_depth < max_depth:
                    dirs_to_recurse.append((entry_path, f"{rel}/"))
            else:
                entries.append(rel)
        for sub_path, sub_rel in dirs_to_recurse:
            if len(entries) >= max_entries:
                truncated = True
                return
            walk(sub_path, sub_rel, cur_depth + 1)

    walk(target, "", 1)
    if not entries:
        return True, "(empty directory)"
    out = "\n".join(entries)
    if truncated:
        out += f"\n... (truncated at {max_entries} entries)"
    return True, out


def _compile_glob_matcher(glob_pattern):
    if glob_pattern is None:
        return None
    expanded = policy_mod._expand_glob_braces(glob_pattern)
    if not expanded:
        return None
    return list(expanded)


def _match_glob(rel_posix, filename, patterns):
    if patterns is None:
        return True
    for pat in patterns:
        if "/" in pat:
            if fnmatch.fnmatch(rel_posix, pat) or (
                pat.startswith("**/") and fnmatch.fnmatch(rel_posix, pat[3:])
            ):
                return True
        elif fnmatch.fnmatch(filename, pat):
            return True
    return False


def _exec_grep(args, ws_root, protected_entries, roots, cancel_event, *, attachments_dir=None):
    pattern = args.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        return False, "Error: pattern must be a nonempty string"
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return False, f"Error: invalid regex: {exc}"
    raw_glob = args.get("glob")
    if raw_glob is not None:
        if not policy_mod._is_safe_glob_pattern(raw_glob):
            return False, "Error: unsafe glob pattern"
        glob_patterns = _compile_glob_matcher(raw_glob)
        if glob_patterns is None:
            return False, "Error: invalid glob pattern"
    else:
        glob_patterns = None

    raw_path = args.get("path", ".")
    if raw_path is None:
        raw_path = "."
    target, err = _verify_io_target(
        raw_path, ws_root, protected_entries, roots=roots, attachments_dir=attachments_dir
    )
    if err:
        return False, err
    if not target.exists():
        return False, f"Error: path not found: {raw_path}"

    max_matches = _clamp_int(args.get("max_matches"), 50, 1, 200)
    matches = []
    total_bytes = 0
    truncated = False
    case_ins = sys.platform in ("darwin", "win32")
    att_roots = _norm_attachments_roots(attachments_dir)
    is_att_search = _in_attachments_dir(raw_path, ws_root, attachments_dir)

    def search_file(file_path, display_path):
        nonlocal total_bytes, truncated
        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            is_redir = attachments.redirected(file_path)
            if is_att_search:
                if is_redir or not _in_attachments_dir(str(file_path), ws_root, attachments_dir):
                    return
            elif _matches_protected(str(file_path), ws_root, protected_entries):
                if is_redir or not _in_attachments_dir(str(file_path), ws_root, attachments_dir):
                    return
            elif is_redir:
                res = file_path.resolve()
                if any(
                    policy_mod._path_matches_entry(res, p, case_insensitive=case_ins)
                    for p in protected_entries
                ):
                    return
                if roots is not None and not _resolved_in_roots(res, roots):
                    return
            st = os.lstat(file_path)
            if not os.path.isfile(file_path) or st.st_size > GREP_MAX_FILE_BYTES:
                return
            with file_path.open("rb") as fh:
                head = fh.read(BINARY_SNIFF_BYTES)
                if b"\x00" in head:
                    return
            with file_path.open("r", encoding="utf-8", errors="replace") as fh:
                for lineno, line in enumerate(fh, 1):
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    text = line.rstrip("\r\n")
                    if regex.search(text):
                        if len(text) > 500:
                            text = text[:500] + "..."
                        hit = f"{display_path}:{lineno}: {text}\n"
                        hit_len = len(hit.encode("utf-8"))
                        if total_bytes + hit_len > READ_OUTPUT_CAP_BYTES:
                            truncated = True
                            return
                        matches.append(hit)
                        total_bytes += hit_len
                        if len(matches) >= max_matches:
                            truncated = True
                            return
        except OSError:
            return

    if target.is_file():
        try:
            disp = target.relative_to(ws_root).as_posix()
        except ValueError:
            disp = str(raw_path)
        search_file(target, disp)
    else:
        base = target
        for cur_root, dirs, files in os.walk(target, followlinks=False):
            if cancel_event is not None and cancel_event.is_set():
                return False, "Error: cancelled"
            cur_path = Path(cur_root)
            kept_dirs = []
            for d in sorted(dirs):
                if d in SKIP_DIRS:
                    continue
                dp = cur_path / d
                try:
                    if attachments.redirected(dp):
                        continue
                except OSError:
                    continue
                if is_att_search:
                    if not _in_attachments_dir(str(dp), ws_root, attachments_dir):
                        continue
                elif not _is_attachment_subpath(dp, att_roots) and any(
                    policy_mod._path_matches_entry(dp, p, case_insensitive=case_ins)
                    for p in protected_entries
                ):
                    continue
                kept_dirs.append(d)
            dirs[:] = kept_dirs
            for fname in sorted(files):
                if len(matches) >= max_matches or truncated:
                    break
                fp = cur_path / fname
                rel_posix = fp.relative_to(base).as_posix()
                if not _match_glob(rel_posix, fname, glob_patterns):
                    continue
                try:
                    disp = fp.relative_to(ws_root).as_posix()
                except ValueError:
                    disp = rel_posix
                search_file(fp, disp)
            if len(matches) >= max_matches or truncated:
                break

    if cancel_event is not None and cancel_event.is_set():
        return False, "Error: cancelled"
    if not matches:
        return True, "(no matches)"
    out = "".join(matches).rstrip("\n")
    if truncated:
        out += f"\n... (truncated at {len(matches)} matches)"
    return True, out


def _atomic_write_utf8(target, content, *, mode=None):
    data = content.encode("utf-8")
    if len(data) > WRITE_MAX_BYTES:
        return False, f"Error: content exceeds {WRITE_MAX_BYTES} byte limit"
    parent = target.parent
    fd, tmp_name = tempfile.mkstemp(prefix=".legatus-write-", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        stream = os.fdopen(fd, "wb")
        fd = None
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None and os.name != "nt":
            os.chmod(tmp_path, mode & 0o7777)
        os.replace(tmp_path, target)
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        tmp_path.unlink(missing_ok=True)
        raise
    return True, None


def _exec_edit_file(args, ws_root, protected_entries, roots):
    raw_path = args.get("path")
    target, err = _verify_io_target(raw_path, ws_root, protected_entries, roots=roots, is_write=True)
    if err:
        return False, err
    if not target.exists():
        return False, f"Error: file not found: {raw_path}"
    if target.is_dir():
        return False, f"Error: path is a directory: {raw_path}"
    old_string = args.get("old_string")
    new_string = args.get("new_string")
    replace_all = bool(args.get("replace_all", False))
    if not isinstance(old_string, str) or not old_string:
        return False, "Error: old_string must be a nonempty string"
    if not isinstance(new_string, str):
        return False, "Error: new_string must be a string"
    try:
        st = os.lstat(target)
        raw_bytes = target.read_bytes()
        if b"\x00" in raw_bytes[:BINARY_SNIFF_BYTES]:
            return False, f"Error: binary file refused: {raw_path}"
        original = raw_bytes.decode("utf-8")
        count = original.count(old_string)
        if count == 0:
            return False, f"Error: old_string not found in {raw_path}"
        if count > 1 and not replace_all:
            return False, f"Error: old_string matched {count} times in {raw_path}; supply more context or set replace_all=true"
        updated = original.replace(old_string, new_string) if replace_all else original.replace(old_string, new_string, 1)
        # Re-verify target right before write.
        _, err2 = _verify_io_target(raw_path, ws_root, protected_entries, roots=roots, is_write=True)
        if err2:
            return False, err2
        ok, werr = _atomic_write_utf8(target, updated, mode=st.st_mode)
        if not ok:
            return False, werr
        replaced = count if replace_all else 1
        return True, f"Updated {raw_path} ({replaced} replacement{'s' if replaced != 1 else ''})"
    except UnicodeDecodeError:
        return False, f"Error: non-UTF-8 file refused: {raw_path}"
    except OSError as exc:
        return False, f"Error editing {raw_path}: {type(exc).__name__}"


def _ensure_safe_parent_dirs(target_parent, ws_root, protected_entries, roots):
    if roots is not None and not _resolved_in_roots(target_parent, roots) and target_parent.exists():
        return "Error: parent escapes workspace"
    # Build existing/missing path segments step-by-step from root.
    if roots is not None:
        base = ws_root
        try:
            rel = Path(os.path.normpath(str(target_parent))).relative_to(ws_root)
        except ValueError:
            return "Error: parent outside workspace"
        cur = base
        for part in rel.parts:
            cur = cur / part
            if os.path.lexists(cur):
                if cur.is_symlink():
                    if not _resolved_in_roots(cur.resolve(), roots):
                        return "Error: symlink redirects outside workspace"
                elif not cur.is_dir():
                    return "Error: parent component is not a directory"
            else:
                if any(policy_mod._path_matches_entry(cur, p, case_insensitive=sys.platform in ("darwin", "win32"))
                       for p in protected_entries):
                    return "Error: parent targets protected directory"
                cur.mkdir(mode=0o755)
            if any(policy_mod._path_matches_entry(cur.resolve(), p, case_insensitive=sys.platform in ("darwin", "win32"))
                   for p in protected_entries):
                return "Error: parent targets protected directory"
    else:
        target_parent.mkdir(parents=True, exist_ok=True)
    return None


def _exec_write_file(args, ws_root, protected_entries, roots):
    raw_path = args.get("path")
    content = args.get("content")
    if not isinstance(content, str):
        return False, "Error: content must be a string"
    if len(content.encode("utf-8")) > WRITE_MAX_BYTES:
        return False, f"Error: content exceeds {WRITE_MAX_BYTES} byte limit"
    lexical, resolved = _resolve_user_path(raw_path, ws_root)
    if lexical is None or resolved is None:
        return False, "Error: invalid path"
    if _matches_protected(raw_path, ws_root, protected_entries):
        return False, "Error: path targets protected directory"
    if roots is not None:
        # Check non-escaping relative path before creating parents.
        if not _resolved_in_roots(lexical, roots) or not _resolved_in_roots(resolved, roots):
            return False, "Error: path escapes workspace"
        if lexical == ws_root or resolved == ws_root:
            return False, "Error: cannot overwrite workspace root directory"
        if _has_escaping_symlink_prefix(raw_path, ws_root):
            return False, "Error: symlink redirects outside workspace"
        perr = _ensure_safe_parent_dirs(lexical.parent, ws_root, protected_entries, roots)
        if perr:
            return False, perr
    else:
        perr = _ensure_safe_parent_dirs(resolved.parent, ws_root, protected_entries, None)
        if perr:
            return False, perr

    target, err = _verify_io_target(raw_path, ws_root, protected_entries, roots=roots, is_write=True)
    if err:
        return False, err
    if target.is_dir():
        return False, f"Error: path is a directory: {raw_path}"
    try:
        mode = os.lstat(target).st_mode if os.path.lexists(target) else None
        if os.path.lexists(target) and target.is_symlink():
            if not _resolved_in_roots(target.resolve(), roots or (target.resolve(),)):
                return False, "Error: symlink redirects outside workspace"
        ok, werr = _atomic_write_utf8(target, content, mode=mode)
        if not ok:
            return False, werr
        byte_count = len(content.encode("utf-8"))
        return True, f"Wrote {raw_path} ({byte_count} bytes)"
    except OSError as exc:
        return False, f"Error writing {raw_path}: {type(exc).__name__}"


def _sanitized_command_env(env, api_key=None, api_key_env=None):
    merged = config.noninteractive_git_env(env, override=True)
    strip_exact = {
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
    }
    strip_env_name = api_key_env.strip() if isinstance(api_key_env, str) and api_key_env.strip() else None
    secrets = []
    for cand in (
        api_key,
        merged.get(strip_env_name) if strip_env_name else None,
        os.environ.get(strip_env_name) if strip_env_name else None,
    ):
        if isinstance(cand, str) and len(cand.strip()) >= 4:
            secrets.append(cand.strip())
    out = {}
    for k, v in merged.items():
        ku = k.upper()
        if ku.startswith("LYRA_LEGATUS_") or ku in strip_exact:
            continue
        if strip_env_name and (k == strip_env_name or ku == strip_env_name.upper()):
            continue
        if isinstance(v, str) and any(v == sec for sec in secrets):
            continue
        out[k] = v
    return out


def _wait_pgid_gone(pgid, timeout=1.0):
    if pgid is None:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except OSError:
            return
        time.sleep(0.02)


def _exec_run_command(
    args,
    ws_root,
    protected_entries,
    *,
    policy,
    env,
    api_key,
    api_key_env,
    command_timeout_seconds,
    cancel_event,
    register_terminator,
):
    cmd = args.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return False, "Error: command must be a nonempty string"
    max_to = max(1, min(600, int(command_timeout_seconds or 60)))
    timeout_s = _clamp_int(args.get("timeout_seconds"), max_to, 1, max_to)
    cwd_arg = args.get("cwd")
    if cwd_arg is None:
        cwd = ws_root
    else:
        cwd_roots = None if policy == "full_access" else (ws_root,)
        cwd, err = _verify_io_target(cwd_arg, ws_root, protected_entries, roots=cwd_roots)
        if err:
            return False, err
    if not cwd.is_dir():
        return False, f"Error: cwd is not a directory: {cwd}"

    cmd_env = _sanitized_command_env(env, api_key=api_key, api_key_env=api_key_env)
    child = None
    pgid = None
    job = None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    captured = bytearray()
    lock = threading.Lock()
    killed = False

    def terminate_tree():
        nonlocal killed
        with lock:
            if killed:
                return
            killed = True
        if job is not None:
            try:
                job.terminate()
            except OSError:
                pass
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except OSError:
                pass
            _wait_pgid_gone(pgid, 0.3)
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
            _wait_pgid_gone(pgid, 0.5)
        if child is not None and child.poll() is None:
            try:
                child.kill()
            except OSError:
                pass

    try:
        if os.name == "nt":
            flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                from lyralib.switch_runner import Job
                from .windows_job import CREATE_SUSPENDED, resume_primary_thread
                job = Job.create(None)
                job.kill_on_close()
                flags |= CREATE_SUSPENDED
            except ImportError:
                job = None
        child = subprocess.Popen(
            cmd,
            shell=True,
            cwd=str(cwd),
            env=cmd_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
            creationflags=flags,
        )
        if os.name != "nt":
            pgid = child.pid
        if job is not None:
            job.assign(child)
            resume_primary_thread(child.pid)
        if register_terminator is not None:
            register_terminator(terminate_tree)

        def drain():
            try:
                while True:
                    chunk = child.stdout.read(8192)
                    if not chunk:
                        return
                    if len(captured) <= EXEC_OUTPUT_CAP_BYTES * 4:
                        captured.extend(chunk)
            except (OSError, ValueError):
                return

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout_s
        timed_out = False
        cancelled = False
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                terminate_tree()
                break
            code = child.poll()
            if code is not None:
                break
            if time.monotonic() >= deadline:
                timed_out = True
                terminate_tree()
                break
            time.sleep(0.05)

        try:
            child.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            terminate_tree()
            try:
                child.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
        reader.join(timeout=0.5)
        if reader.is_alive():
            terminate_tree()
            reader.join(timeout=1.0)
        if child.stdout is not None:
            try:
                child.stdout.close()
            except OSError:
                pass

        output, _ = _format_exec_output(bytes(captured))
        if cancelled:
            return False, "Error: command cancelled"
        if timed_out:
            body = output.rstrip()
            suffix = f"Command timed out after {timeout_s}s."
            return False, (f"{body}\n{suffix}" if body else suffix)
        rc = child.returncode
        header = f"Exit code: {rc}\n" if rc != 0 else ""
        text = (header + output).strip() or f"(exit code {rc}, no output)"
        return (rc == 0), text
    except OSError as exc:
        return False, f"Error running command: {type(exc).__name__}"
    finally:
        if register_terminator is not None:
            register_terminator(None)
        if job is not None:
            try:
                job.close()
            except OSError:
                pass


def execute_tool(
    name,
    args,
    *,
    policy,
    workspace,
    protected_dirs=(),
    attachments_dir=None,
    shell_tool=True,
    guest_turn=False,
    env=None,
    api_key=None,
    api_key_env=None,
    command_timeout_seconds=60,
    cancel_event=None,
    register_terminator=None,
):
    """Execute a pre-authorized tool call inside a worker thread. Returns (ok, output_text)."""
    try:
        ws_root = Path(workspace).resolve()
    except (OSError, RuntimeError, ValueError):
        return False, "Error: invalid workspace"
    protected_entries = _norm_protected_entries(protected_dirs)
    if protected_entries is None:
        return False, "Error: invalid protected directory config"
    read_roots = _read_roots(ws_root, attachments_dir, policy, guest_turn)
    write_roots = _write_roots(ws_root, policy, guest_turn)

    if name == "read_file":
        return _exec_read_file(args, ws_root, protected_entries, read_roots, attachments_dir=attachments_dir)
    if name == "list_dir":
        return _exec_list_dir(args, ws_root, protected_entries, read_roots, attachments_dir=attachments_dir)
    if name == "grep":
        return _exec_grep(args, ws_root, protected_entries, read_roots, cancel_event, attachments_dir=attachments_dir)
    if name == "edit_file":
        return _exec_edit_file(args, ws_root, protected_entries, write_roots)
    if name == "write_file":
        return _exec_write_file(args, ws_root, protected_entries, write_roots)
    if name == "run_command":
        if not shell_tool or policy not in ("allow_all", "full_access") or guest_turn:
            return False, "Error: denied by host policy"
        return _exec_run_command(
            args,
            ws_root,
            protected_entries,
            policy=policy,
            env=env,
            api_key=api_key,
            api_key_env=api_key_env,
            command_timeout_seconds=command_timeout_seconds,
            cancel_event=cancel_event,
            register_terminator=register_terminator,
        )
    return False, f"Error: unknown tool '{name}'"
