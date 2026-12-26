"""Strictly read-only multi-host manual connector upgrade readiness audit helper."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from . import auto_upgrade, config, health, host, release, service


GUI_TERM_PROGRAMS = frozenset({
    "Apple_Terminal",
    "iTerm.app",
    "WezTerm",
    "ghostty",
    "WarpTerminal",
    "vscode",
    "Alacritty",
    "kitty",
    "Hyper",
})

_RECOGNIZED_TERM_PROGRAMS = GUI_TERM_PROGRAMS | frozenset({"tmux", "screen"})

_BUSY_PHASES = frozenset({
    "busy",
    "running",
    "working",
    "draining",
    "compacting",
    "switching",
    "starting",
})

_CONNECTOR_PREFIXES = ("connectors/legatus/", "connectors/lyra-link/")


def _run_git_readonly(source, args, *, timeout=15):
    env = {**config.noninteractive_git_env(), "GIT_OPTIONAL_LOCKS": "0"}
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(source), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=env,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _read_json_readonly(path):
    """Read a JSON object without creating, locking, or mutating any file."""
    try:
        if not os.path.lexists(path) or path.is_symlink() or not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _probe_lock_busy_readonly(lock_path):
    """Non-creating, non-writing lock-contention probe."""
    if not os.path.lexists(lock_path):
        return False
    try:
        info = lock_path.lstat()
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return True
    if os.name == "nt":
        if info.st_size == 0:
            return False
        import msvcrt
        try:
            with lock_path.open("r+b") as handle:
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
        with lock_path.open("rb") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            return False
    except OSError:
        return True


def _infer_repo_source(git_runner):
    here = Path(__file__).resolve().parent
    try:
        res = git_runner(here, ["rev-parse", "--show-toplevel"], timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    top = res.stdout.decode("utf-8", errors="replace").strip()
    return Path(top) if top else None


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


def _audit_git_source(source, target_tag, git_runner):
    if source is None:
        return {
            "present": False,
            "is_git_repo": False,
            "checked_out": None,
            "target": {"tag": target_tag, "found_locally": False} if target_tag else None,
            "comparison": None,
        }
    src_path = Path(source)
    if not src_path.is_dir():
        return {
            "present": False,
            "is_git_repo": False,
            "checked_out": None,
            "target": {"tag": target_tag, "found_locally": False} if target_tag else None,
            "comparison": None,
        }
    git_dir, rc = _git_stdout(git_runner, src_path, ["rev-parse", "--git-dir"], timeout=10)
    if rc != 0 or not git_dir:
        return {
            "present": True,
            "is_git_repo": False,
            "checked_out": None,
            "target": {"tag": target_tag, "found_locally": False} if target_tag else None,
            "comparison": None,
        }

    head_commit, _ = _git_stdout(git_runner, src_path, ["rev-parse", "--verify", "--quiet", "HEAD"])
    head_ref, ref_rc = _git_stdout(git_runner, src_path, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if ref_rc != 0 or not head_ref:
        head_ref = "DETACHED" if head_commit else None
    head_root_tree, _ = _git_stdout(git_runner, src_path, ["rev-parse", "--verify", "--quiet", "HEAD^{tree}"])
    head_legatus_tree, _ = _git_stdout(git_runner, src_path, ["rev-parse", "--verify", "--quiet", "HEAD:connectors/legatus"])

    is_worktree, wt_rc = _git_stdout(git_runner, src_path, ["rev-parse", "--is-inside-work-tree"])
    dirty = None
    dirty_count = 0
    dirty_connectors = None
    dirty_connectors_count = 0
    if wt_rc == 0 and is_worktree == "true":
        status_raw, st_rc = _git_stdout(
            git_runner, src_path, ["status", "--porcelain", "--untracked-files=normal"], strip=False
        )
        if st_rc == 0:
            lines = [ln.rstrip("\r\n") for ln in (status_raw or "").splitlines() if ln.strip()]
            dirty_count = len(lines)
            dirty = dirty_count > 0
            conn_lines = [
                ln for ln in lines
                if _porcelain_path(ln).startswith(_CONNECTOR_PREFIXES)
            ]
            dirty_connectors_count = len(conn_lines)
            dirty_connectors = dirty_connectors_count > 0

    checked_out = {
        "head_commit": head_commit,
        "head_ref": head_ref,
        "root_tree": head_root_tree,
        "legatus_tree": head_legatus_tree,
        "dirty": dirty,
        "dirty_count": dirty_count,
        "dirty_connectors": dirty_connectors,
        "dirty_connectors_count": dirty_connectors_count,
    }

    target_info = None
    comparison = None
    if target_tag:
        ref_base = f"refs/tags/{target_tag}"
        target_commit, c_rc = _git_stdout(git_runner, src_path, ["rev-parse", "--verify", "--quiet", f"{ref_base}^{{commit}}"])
        target_root_tree, t_rc = _git_stdout(git_runner, src_path, ["rev-parse", "--verify", "--quiet", f"{ref_base}^{{tree}}"])
        target_legatus_tree, l_rc = _git_stdout(git_runner, src_path, ["rev-parse", "--verify", "--quiet", f"{ref_base}:connectors/legatus"])
        proto_text, p_rc = _git_stdout(git_runner, src_path, ["cat-file", "blob", f"{ref_base}:{release.PROTOCOL_FILE}"])
        protocol = None
        if p_rc == 0 and proto_text and re.fullmatch(r"[0-9]+", proto_text.strip()):
            protocol = int(proto_text.strip())
        found = (c_rc == 0 and bool(target_commit)) or (t_rc == 0 and bool(target_root_tree))
        target_info = {
            "tag": target_tag,
            "found_locally": found,
            "commit": target_commit if found else None,
            "root_tree": target_root_tree if found else None,
            "legatus_tree": target_legatus_tree if (found and l_rc == 0) else None,
            "protocol": protocol if found else None,
        }
        if found:
            ancestry = "unknown"
            if head_commit and target_commit:
                if head_commit == target_commit:
                    ancestry = "same_commit"
                else:
                    _, behind_rc = _git_stdout(git_runner, src_path, ["merge-base", "--is-ancestor", head_commit, target_commit])
                    if behind_rc == 0:
                        ancestry = "behind"
                    else:
                        _, ahead_rc = _git_stdout(git_runner, src_path, ["merge-base", "--is-ancestor", target_commit, head_commit])
                        if ahead_rc == 0:
                            ancestry = "ahead"
                        elif behind_rc == 1 and ahead_rc == 1:
                            ancestry = "diverged"
            checkout_matches = (
                bool(head_legatus_tree)
                and bool(target_info["legatus_tree"])
                and head_legatus_tree == target_info["legatus_tree"]
            )
            comparison = {
                "checkout_legatus_matches_target": checkout_matches,
                "ancestry": ancestry,
            }

    return {
        "present": True,
        "is_git_repo": True,
        "checked_out": checked_out,
        "target": target_info,
        "comparison": comparison,
    }


def _audit_installed_release(root, live_identify):
    pointers = _read_json_readonly(root / "release" / "active.json")
    serving = _read_json_readonly(root / "serving.json")
    has_managed_markers = any(os.path.lexists(root / name) for name in ("release", "legatus.py", "serving.json"))
    if pointers is None:
        mode = "source_checkout" if not has_managed_markers else "uninitialized"
        return {
            "mode": mode,
            "active_tag": None,
            "active_root_tree": None,
            "active_legatus_tree": None,
            "previous_tag": None,
            "previous_root_tree": None,
            "before_restart_present": False,
            "serving_pid": serving.get("pid") if isinstance(serving, dict) and type(serving.get("pid")) is int else None,
            "serving_matches_active": None,
        }
    active = pointers.get("active") if isinstance(pointers.get("active"), dict) else {}
    previous = pointers.get("previous") if isinstance(pointers.get("previous"), dict) else {}
    active_tag = active.get("tag") if isinstance(active.get("tag"), str) else None
    active_tree = active.get("tree") if isinstance(active.get("tree"), str) else None
    active_legatus = active.get("legatus_tree") if isinstance(active.get("legatus_tree"), str) else None
    if not active_legatus and active_tag:
        try:
            pin = _read_json_readonly(root / "release" / release.valid_tag(active_tag) / "pin.json")
        except ValueError:
            pin = None
        if isinstance(pin, dict) and isinstance(pin.get("legatus_tree"), str):
            active_legatus = pin["legatus_tree"]

    serving_pid = None
    if isinstance(live_identify, dict) and live_identify.get("ok") is True and type(live_identify.get("pid")) is int:
        serving_pid = live_identify["pid"]
    elif isinstance(serving, dict) and type(serving.get("pid")) is int:
        serving_pid = serving["pid"]

    serving_matches = None
    activation = pointers.get("activation")
    if isinstance(live_identify, dict) and live_identify.get("ok") is True:
        serving_matches = bool(
            activation
            and live_identify.get("activation") == activation
            and active_tree
            and live_identify.get("tree") == active_tree
        )
    elif isinstance(serving, dict) and activation and active_tree:
        serving_matches = (serving.get("activation") == activation and serving.get("tree") == active_tree)

    return {
        "mode": "managed_release",
        "active_tag": active_tag,
        "active_root_tree": active_tree,
        "active_legatus_tree": active_legatus,
        "previous_tag": previous.get("tag") if isinstance(previous.get("tag"), str) else None,
        "previous_root_tree": previous.get("tree") if isinstance(previous.get("tree"), str) else None,
        "before_restart_present": "before_restart" in pointers,
        "serving_pid": serving_pid,
        "serving_matches_active": serving_matches,
    }


def _list_staging_dirs(root):
    rel_dir = root / "release"
    if not rel_dir.is_dir() or rel_dir.is_symlink():
        return []
    names = []
    try:
        for entry in sorted(rel_dir.iterdir()):
            if entry.name == "active.json" or entry.name.startswith("."):
                continue
            if entry.is_dir() and not entry.is_symlink():
                names.append(entry.name)
    except OSError:
        return []
    return names


def _audit_auto_upgrade(root, raw_host, au_cfg, target_info, live_au, platform):
    state_exists = os.path.lexists(auto_upgrade.state_path(root))
    raw_state = _read_json_readonly(auto_upgrade.state_path(root)) if state_exists else None
    state = auto_upgrade._clean_state(raw_state) if raw_state is not None else auto_upgrade.default_state()

    blocked_out = []
    for key, val in sorted((state.get("blocked_targets") or {}).items()):
        if isinstance(val, dict):
            blocked_out.append({
                "key": key,
                "tag": val.get("tag"),
                "reason": val.get("reason"),
            })

    staged_raw = state.get("staged")
    staged_out = None
    if isinstance(staged_raw, dict) and staged_raw.get("tag"):
        stag = str(staged_raw["tag"])
        try:
            valid_stag = release.valid_tag(stag)
            dir_exists = (root / "release" / valid_stag).is_dir()
        except ValueError:
            dir_exists = False
        matches_target = None
        if isinstance(target_info, dict) and target_info.get("found_locally"):
            matches_target = (
                stag == target_info.get("tag")
                and staged_raw.get("legatus_tree") == target_info.get("legatus_tree")
            )
        staged_out = {
            "tag": stag,
            "tree": staged_raw.get("tree"),
            "legatus_tree": staged_raw.get("legatus_tree"),
            "epoch": staged_raw.get("epoch") if type(staged_raw.get("epoch")) is int else None,
            "dir_exists": dir_exists,
            "matches_target": matches_target,
        }

    attempt = state.get("upgrade_attempt")
    probation_rem = None
    if isinstance(live_au, dict) and live_au.get("ok") is True:
        rem = live_au.get("probation_remaining_seconds")
        if type(rem) in (int, float):
            probation_rem = int(rem)
    probation = {
        "active": isinstance(attempt, dict) and bool(attempt.get("tag")),
        "tag": attempt.get("tag") if isinstance(attempt, dict) else None,
        "root_tree": attempt.get("root_tree") if isinstance(attempt, dict) else None,
        "epoch": attempt.get("epoch") if isinstance(attempt, dict) and type(attempt.get("epoch")) is int else None,
        "boot_count": attempt.get("boot_count") if isinstance(attempt, dict) and type(attempt.get("boot_count")) is int else None,
        "checked_in": bool(attempt.get("checked_in")) if isinstance(attempt, dict) else False,
        "rollback_pending": bool(attempt.get("rollback_pending")) if isinstance(attempt, dict) else False,
        "remaining_seconds": probation_rem,
    }

    out = {
        "configured": raw_host is not None,
        "enabled": bool(au_cfg["enabled"]) if isinstance(au_cfg, dict) else False,
        "restart_mode": au_cfg.get("restart_mode") if isinstance(au_cfg, dict) else None,
        "fetch": au_cfg.get("fetch") if isinstance(au_cfg, dict) else None,
        "service_name": au_cfg.get("service_name") if isinstance(au_cfg, dict) else None,
        "systemd_scope": au_cfg.get("systemd_scope") if (isinstance(au_cfg, dict) and platform.startswith("linux")) else None,
        "state_present": state_exists,
        "paused": bool(state.get("paused")),
        "pause_reason": state.get("pause_reason"),
        "consecutive_failures": int(state.get("consecutive_failures") or 0),
        "max_activated_epoch": int(state.get("max_activated_epoch") or 0),
        "blocked_targets": blocked_out,
        "staged": staged_out,
        "staging_dirs": _list_staging_dirs(root),
        "probation": probation,
    }
    return out


def _open_canaries_readonly(root):
    canaries = root / "canaries"
    if not canaries.is_dir() or canaries.is_symlink():
        return []
    opened = []
    try:
        for path in sorted(canaries.iterdir()):
            if path.suffix != ".json":
                continue
            data = _read_json_readonly(path)
            if data is None:
                opened.append(path.stem)
            elif data.get("open") is True:
                opened.append(path.stem)
    except OSError:
        return []
    return opened


def _busy_session_handles_readonly(root, raw_host):
    handles = set()
    if isinstance(raw_host, dict) and isinstance(raw_host.get("sessions"), list):
        for row in raw_host["sessions"]:
            if isinstance(row, dict) and isinstance(row.get("handle"), str) and row["handle"]:
                handles.add(row["handle"])
    sessions_dir = root / "sessions"
    if sessions_dir.is_dir() and not sessions_dir.is_symlink():
        try:
            for entry in sessions_dir.iterdir():
                if entry.is_dir() and not entry.is_symlink():
                    handles.add(entry.name)
        except OSError:
            pass
    busy = []
    for handle in sorted(handles):
        st = _read_json_readonly(sessions_dir / handle / "status.json")
        if not isinstance(st, dict):
            continue
        phase = str(st.get("phase") or "").strip().lower()
        if phase in _BUSY_PHASES:
            busy.append({"handle": handle, "phase": phase})
    return busy


def _audit_idle_blocker(root, raw_host, live_au):
    open_canaries = _open_canaries_readonly(root)
    locks_busy = {
        "host_lock": _probe_lock_busy_readonly(root / "host.lock"),
        "manage_lock": _probe_lock_busy_readonly(root / "manage.lock"),
        "canary_lock": _probe_lock_busy_readonly(root / "canary.lock"),
    }
    busy_sessions = _busy_session_handles_readonly(root, raw_host)

    live_reachable = isinstance(live_au, dict) and live_au.get("ok") is True
    live_status = live_au.get("status") if live_reachable and isinstance(live_au.get("status"), str) else None
    live_blocker = live_au.get("blocker") if live_reachable and isinstance(live_au.get("blocker"), str) else None
    live_idle_blocker = live_au.get("idle_blocker") if live_reachable and isinstance(live_au.get("idle_blocker"), str) else None
    claim_paused = bool(live_au.get("claim_paused")) if live_reachable and "claim_paused" in live_au else None
    service_managed = live_au.get("service_managed") if live_reachable and type(live_au.get("service_managed")) is bool else None

    if live_reachable:
        active_blocker = live_idle_blocker
        if active_blocker is None and open_canaries:
            active_blocker = "canary_open"
        elif active_blocker is None and locks_busy["canary_lock"]:
            active_blocker = "canary_lock_busy"
        elif active_blocker is None and locks_busy["manage_lock"]:
            active_blocker = "manage_lock_busy"
    else:
        if open_canaries:
            active_blocker = "canary_open"
        elif locks_busy["canary_lock"]:
            active_blocker = "canary_lock_busy"
        elif locks_busy["manage_lock"]:
            active_blocker = "manage_lock_busy"
        elif busy_sessions:
            active_blocker = "session_busy:" + ",".join(item["handle"] for item in busy_sessions)
        else:
            active_blocker = None

    return {
        "live_reachable": live_reachable,
        "live_status": live_status,
        "live_blocker": live_blocker,
        "active_idle_blocker": active_blocker,
        "claim_paused": claim_paused,
        "service_managed": service_managed,
        "open_canaries": open_canaries,
        "locks_busy": locks_busy,
        "busy_sessions": busy_sessions,
    }


def _detect_gui_tmux_safety(platform, env, idle_info, installed_info, au_cfg, *,
                            process_commands_fn=None, service_owns_pid_fn=None,
                            root=None, config_path=None):
    in_tmux = bool(env.get("TMUX") or env.get("TMUX_PANE"))
    raw_term = str(env.get("TERM_PROGRAM") or "").strip()
    term_program = raw_term if raw_term in _RECOGNIZED_TERM_PROGRAMS else ("other" if raw_term else None)
    gui_terminal = term_program in GUI_TERM_PROGRAMS

    xpc_raw = str(env.get("XPC_SERVICE_NAME") or "").strip()
    launchd_service_env = (
        platform == "darwin"
        and bool(xpc_raw)
        and xpc_raw != "0"
        and not xpc_raw.startswith("application.")
    )

    tmux_running = False
    legatus_unmanaged_process = False
    process_scan_ok = False
    if process_commands_fn is not None:
        try:
            commands = process_commands_fn()
        except (OSError, ValueError, subprocess.SubprocessError):
            commands = None
    elif platform == sys.platform and (platform in ("darwin", "win32") or platform.startswith("linux")):
        try:
            commands = health.process_commands()
        except (OSError, ValueError, subprocess.SubprocessError):
            commands = None
    else:
        commands = None

    if isinstance(commands, list):
        process_scan_ok = True
        for words in commands:
            if not words:
                continue
            names = [re.split(r"[/\\]", str(w))[-1].casefold() for w in words]
            if names[0] == "tmux":
                tmux_running = True
            has_legatus = any(n == "legatus.py" for n in names)
            if has_legatus and "run" in words and "--service-paths" not in words:
                legatus_unmanaged_process = True

    service_owns_serving = None
    service_owns_reason = None
    serving_pid = installed_info.get("serving_pid")
    if serving_pid is not None and service_owns_pid_fn is not None:
        try:
            owns, reason = service_owns_pid_fn(
                serving_pid,
                service_name=au_cfg.get("service_name") if isinstance(au_cfg, dict) else None,
                systemd_scope=au_cfg.get("systemd_scope", "user") if isinstance(au_cfg, dict) else "user",
                root=root,
                settings=config_path,
            )
            service_owns_serving = bool(owns)
            service_owns_reason = str(reason) if reason is not None else None
        except (OSError, ValueError, subprocess.SubprocessError):
            service_owns_serving = None

    reasons = []
    if platform == "darwin":
        if in_tmux:
            reasons.append("macos_gui_tmux_session")
        if gui_terminal:
            reasons.append("macos_gui_terminal_session")
        if tmux_running and (legatus_unmanaged_process or idle_info.get("service_managed") is False):
            reasons.append("macos_tmux_unmanaged_legatus")
        if not launchd_service_env and idle_info.get("live_reachable") and idle_info.get("service_managed") is False:
            reasons.append("macos_unmanaged_live_host")
    else:
        if in_tmux and (idle_info.get("service_managed") is False or legatus_unmanaged_process):
            reasons.append("tmux_interactive_unmanaged_seat")

    if idle_info.get("live_reachable") and idle_info.get("service_managed") is False:
        if "unmanaged_live_host" not in reasons and "macos_unmanaged_live_host" not in reasons:
            reasons.append("unmanaged_live_host")
    if legatus_unmanaged_process and "unmanaged_legatus_process" not in reasons:
        reasons.append("unmanaged_legatus_process")
    if service_owns_serving is False:
        reasons.append("host_pid_not_owned_by_service")

    self_restart_forbidden = len(reasons) > 0
    if self_restart_forbidden:
        strategy = "operator_or_isolated_service_seat"
        recommended_steps = [
            "Do NOT self-restart Legatus or kill tmux from inside an active GUI-tmux or interactive agent seat.",
            "Perform the connector upgrade from an external operator shell or an isolated service-managed seat after all sessions are idle.",
            "Install an isolated per-user OS service (`legatus.py service install`) before enabling automated service restarts.",
        ]
    elif isinstance(au_cfg, dict) and au_cfg.get("enabled") and au_cfg.get("restart_mode") == "service":
        strategy = "auto_upgrade_service_managed"
        recommended_steps = [
            "Host is service-managed with auto_upgrade enabled; let the idle auto-upgrade coordinator stage and switch, or run manual upgrade when idle.",
        ]
    else:
        strategy = "manual_service_upgrade"
        recommended_steps = [
            "Run `legatus.py upgrade --from <repo> --tag <tag> --tree <root_tree>` from an operator shell once the host is idle.",
        ]

    return {
        "platform": platform,
        "in_tmux": in_tmux,
        "term_program": term_program,
        "gui_terminal": gui_terminal,
        "launchd_service_env": launchd_service_env,
        "tmux_running": tmux_running,
        "legatus_unmanaged_process": legatus_unmanaged_process,
        "process_scan_ok": process_scan_ok,
        "service_owns_serving_pid": service_owns_serving,
        "service_owns_reason": service_owns_reason,
        "self_restart_forbidden": self_restart_forbidden,
        "reasons": reasons,
        "recommended_strategy": strategy,
        "recommended_steps": recommended_steps,
    }


def audit_upgrade_readiness(*, root=None, config_path=None, target_tag=None, source=None,
                            platform=None, env=None, git_runner=None,
                            live_request_fn=None, process_commands_fn=None,
                            service_owns_pid_fn=None):
    """Inspect local Legatus upgrade readiness strictly read-only (zero mutations or daemon signals)."""
    if target_tag is not None:
        target_tag = release.valid_tag(target_tag)

    plat = sys.platform if platform is None else str(platform)
    env_map = os.environ if env is None else env
    run_git = _run_git_readonly if git_runner is None else git_runner

    default_root, default_cfg = service.paths()
    root_path = default_root if root is None else config.local_path(str(root))
    cfg_path = default_cfg if config_path is None else config.local_path(str(config_path))

    raw_host = _read_json_readonly(cfg_path)
    config_error = None
    au_cfg = None
    if raw_host is not None:
        try:
            au_cfg = config.auto_upgrade_config(raw_host)
        except ValueError as exc:
            config_error = str(exc)
            au_cfg = config.auto_upgrade_config({})
    else:
        au_cfg = config.auto_upgrade_config({})

    resolved_source = None
    if source is not None:
        resolved_source = config.local_path(str(source))
    elif isinstance(au_cfg, dict) and au_cfg.get("source"):
        resolved_source = config.local_path(au_cfg["source"])
    else:
        resolved_source = _infer_repo_source(run_git)

    req_fn = host.request if live_request_fn is None else live_request_fn
    live_au = None
    live_identify = None
    if os.path.lexists(root_path / ("control.json" if os.name == "nt" else "control.sock")) or live_request_fn is not None:
        try:
            res_au = req_fn(root_path, "auto-upgrade")
            if isinstance(res_au, dict):
                live_au = res_au
        except (OSError, ValueError, EOFError):
            live_au = None
        try:
            res_id = req_fn(root_path, "identify")
            if isinstance(res_id, dict):
                live_identify = res_id
        except (OSError, ValueError, EOFError):
            live_identify = None

    git_info = _audit_git_source(resolved_source, target_tag, run_git)
    installed_info = _audit_installed_release(root_path, live_identify)
    target_info = git_info.get("target")
    au_info = _audit_auto_upgrade(root_path, raw_host, au_cfg, target_info, live_au, plat)
    idle_info = _audit_idle_blocker(root_path, raw_host, live_au)

    if (service_owns_pid_fn is None
            and installed_info.get("serving_pid") is not None
            and plat == sys.platform
            and (plat == "darwin" or plat.startswith("linux"))):
        # Strictly read-only ownership probe (`launchctl print` / `systemctl show`).
        service_owns_pid_fn = service.service_owns_pid

    gui_safety = _detect_gui_tmux_safety(
        plat, env_map, idle_info, installed_info, au_cfg,
        process_commands_fn=process_commands_fn,
        service_owns_pid_fn=service_owns_pid_fn,
        root=root_path,
        config_path=cfg_path,
    )

    comparison = git_info.get("comparison")
    if isinstance(comparison, dict) and isinstance(target_info, dict) and target_info.get("found_locally"):
        active_leg = installed_info.get("active_legatus_tree")
        target_leg = target_info.get("legatus_tree")
        installed_matches = (bool(active_leg) and bool(target_leg) and active_leg == target_leg) if active_leg else None
        comparison["installed_legatus_matches_target"] = installed_matches
        if installed_info["mode"] == "managed_release" and installed_matches is not None:
            comparison["upgrade_needed"] = not installed_matches
        else:
            comparison["upgrade_needed"] = (
                not comparison["checkout_legatus_matches_target"]
                and comparison["ancestry"] != "ahead"
            )

    blockers = []
    warnings = []
    if config_error:
        blockers.append(f"invalid_auto_upgrade_config:{config_error}")
    if target_tag:
        if not git_info["is_git_repo"]:
            blockers.append("source_repo_unavailable")
        elif not target_info or not target_info.get("found_locally"):
            blockers.append("target_tag_not_found_locally")
    checked_out = git_info.get("checked_out") or {}
    if checked_out.get("dirty_connectors") is True:
        blockers.append("dirty_connector_worktree")
    elif checked_out.get("dirty") is True:
        warnings.append("dirty_worktree_outside_connectors")
    if installed_info.get("before_restart_present"):
        blockers.append("restart_in_progress")
    if installed_info.get("serving_matches_active") is False:
        blockers.append("serving_release_mismatch")
    if au_info["probation"]["active"]:
        blockers.append("probation_active")
    if idle_info["active_idle_blocker"]:
        blockers.append(f"host_idle_blocker:{idle_info['active_idle_blocker']}")
    if isinstance(comparison, dict):
        if comparison.get("ancestry") == "diverged":
            blockers.append("ancestry_diverged")
        elif comparison.get("ancestry") == "ahead":
            warnings.append("checkout_ahead_of_target")
    target_blocked = bool(
        target_tag
        and any(item.get("tag") == target_tag for item in au_info.get("blocked_targets") or ())
    )
    if target_blocked:
        warnings.append("target_blocked_in_auto_upgrade")
    if au_info["paused"]:
        warnings.append(f"auto_upgrade_paused:{au_info['pause_reason'] or 'circuit_breaker'}")
    if not au_info["enabled"]:
        warnings.append("auto_upgrade_disabled")
    if gui_safety["self_restart_forbidden"]:
        warnings.append("self_restart_forbidden_gui_tmux")

    upgrade_needed = comparison.get("upgrade_needed") if isinstance(comparison, dict) else None
    if blockers:
        status = "blocked"
    elif upgrade_needed is False:
        status = "up_to_date"
    elif (au_info["enabled"]
          and au_info["restart_mode"] == "service"
          and not au_info["paused"]
          and not target_blocked
          and not gui_safety["self_restart_forbidden"]):
        status = "ready_auto"
    else:
        status = "ready_manual"

    return {
        "read_only": True,
        "status": status,
        "self_restart_forbidden": gui_safety["self_restart_forbidden"],
        "ready_for_manual_upgrade": len(blockers) == 0 and upgrade_needed is not False,
        "blockers": blockers,
        "warnings": warnings,
        "recommended_actions": list(gui_safety["recommended_steps"]),
        "source_repo": {
            "present": git_info["present"],
            "is_git_repo": git_info["is_git_repo"],
            "checked_out": git_info["checked_out"],
        },
        "target": target_info,
        "comparison": comparison,
        "installed_release": installed_info,
        "auto_upgrade": au_info,
        "host_idle_blocker": idle_info,
        "gui_tmux_safety": gui_safety,
    }


def _short_sha(value):
    return value[:12] if isinstance(value, str) and len(value) >= 12 else (value or "-")


def format_text_summary(report):
    """Format a concise, operator-ready, secret-free text report."""
    lines = [
        f"STATUS: {report['status']}  |  self_restart_forbidden={str(report['self_restart_forbidden']).lower()}  |  ready_for_manual_upgrade={str(report['ready_for_manual_upgrade']).lower()}",
    ]
    co = (report.get("source_repo") or {}).get("checked_out") or {}
    tgt = report.get("target") or {}
    cmp_info = report.get("comparison") or {}
    inst = report.get("installed_release") or {}
    au = report.get("auto_upgrade") or {}
    idle = report.get("host_idle_blocker") or {}
    gui = report.get("gui_tmux_safety") or {}

    if co:
        dirty_label = (
            "dirty-connectors" if co.get("dirty_connectors")
            else ("dirty" if co.get("dirty") else "clean")
        )
        lines.append(
            f"Checkout: ref={co.get('head_ref') or '-'} commit={_short_sha(co.get('head_commit'))} "
            f"legatus_tree={_short_sha(co.get('legatus_tree'))} worktree={dirty_label} ({co.get('dirty_count', 0)} changes)"
        )
    else:
        lines.append("Checkout: unavailable")

    if tgt:
        lines.append(
            f"Target:   tag={tgt.get('tag')} found={tgt.get('found_locally')} "
            f"commit={_short_sha(tgt.get('commit'))} legatus_tree={_short_sha(tgt.get('legatus_tree'))} "
            f"ancestry={cmp_info.get('ancestry') or '-'} checkout_match={cmp_info.get('checkout_legatus_matches_target')}"
        )

    serving_label = (
        "match" if inst.get("serving_matches_active") is True
        else ("mismatch" if inst.get("serving_matches_active") is False else "unknown")
    )
    lines.append(
        f"Installed: mode={inst.get('mode')} active_tag={inst.get('active_tag') or '-'} "
        f"active_legatus_tree={_short_sha(inst.get('active_legatus_tree'))} "
        f"serving={serving_label} before_restart={bool(inst.get('before_restart_present'))}"
    )

    staged = au.get("staged") or {}
    prob = au.get("probation") or {}
    lines.append(
        f"Auto-upgrade: enabled={au.get('enabled')} mode={au.get('restart_mode') or '-'} "
        f"paused={au.get('paused')} staged={staged.get('tag') or '-'} "
        f"probation={'active:' + str(prob.get('tag')) if prob.get('active') else 'none'} "
        f"staging_dirs={len(au.get('staging_dirs') or [])}"
    )

    lines.append(
        f"Idle blocker: active={idle.get('active_idle_blocker') or 'none'} "
        f"live_reachable={idle.get('live_reachable')} live_status={idle.get('live_status') or '-'} "
        f"service_managed={idle.get('service_managed')}"
    )

    lines.append(
        f"GUI/tmux safety: platform={gui.get('platform')} in_tmux={gui.get('in_tmux')} "
        f"gui_terminal={gui.get('gui_terminal')} self_restart_forbidden={gui.get('self_restart_forbidden')} "
        f"strategy={gui.get('recommended_strategy')}"
    )

    if report.get("blockers"):
        lines.append("Blockers: " + ", ".join(report["blockers"]))
    if report.get("warnings"):
        lines.append("Warnings: " + ", ".join(report["warnings"]))
    if report.get("recommended_actions"):
        lines.append("Recommended:")
        for step in report["recommended_actions"]:
            lines.append(f"  - {step}")
    return "\n".join(lines)


def cli_main(args):
    """CLI handler for `legatus.py upgrade-audit` (strictly read-only)."""
    report = audit_upgrade_readiness(
        root=args.state_dir,
        config_path=args.config_path,
        target_tag=args.tag,
        source=args.source,
    )
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_text_summary(report))
    if args.strict and report["blockers"]:
        return 1
    return 0
