"""Manifest-target-gated idle auto-upgrade with detached restart, probation, and rollback."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

from . import config, host, release, service
from .connector import store


log = logging.getLogger(__name__)

STATE_FILE = "auto-upgrade.json"
LIVE_TAG_RE = re.compile(r"^live-[0-9]{8}-[A-Za-z0-9._-]+$")
CLAIM_PAUSE_SAFETY_SECONDS = 30.0
CLAIM_INFLIGHT_WAIT_SECONDS = 5.0
MAX_CONSECUTIVE_FAILURES = 2


class _SwitchAborted(ValueError):
    """Raised when a detached switch loses host authorization before mutating pointers."""


def default_state():
    return {
        "version": 1,
        "max_activated_epoch": 0,
        "consecutive_failures": 0,
        "paused": False,
        "pause_reason": None,
        "last_target": None,
        "staged": None,
        "upgrade_attempt": None,
        "fetch_backoff": {"target": None, "failures": 0, "next_attempt_at": 0.0, "last_error": None},
        "blocked_targets": {},
        "last_upgrade": None,
    }


def _clean_state(raw):
    state = default_state()
    if not isinstance(raw, dict):
        return state
    for key in ("max_activated_epoch", "consecutive_failures"):
        val = raw.get(key)
        if type(val) is int and val >= 0:
            state[key] = val
    state["paused"] = raw.get("paused") is True
    if isinstance(raw.get("pause_reason"), str):
        state["pause_reason"] = raw["pause_reason"]
    for key in ("last_target", "staged", "upgrade_attempt", "last_upgrade"):
        if isinstance(raw.get(key), dict):
            state[key] = dict(raw[key])
    fb = raw.get("fetch_backoff")
    if isinstance(fb, dict):
        fails = fb.get("failures")
        nxt = fb.get("next_attempt_at")
        state["fetch_backoff"] = {
            "target": fb.get("target") if isinstance(fb.get("target"), str) else None,
            "failures": fails if type(fails) is int and fails >= 0 else 0,
            "next_attempt_at": float(nxt) if type(nxt) in (int, float) else 0.0,
            "last_error": fb.get("last_error") if isinstance(fb.get("last_error"), str) else None,
        }
    blocked = raw.get("blocked_targets")
    if isinstance(blocked, dict):
        state["blocked_targets"] = {str(k): dict(v) for k, v in blocked.items() if isinstance(v, dict)}
    if state["consecutive_failures"] >= MAX_CONSECUTIVE_FAILURES and not state["paused"]:
        state["paused"] = True
        state["pause_reason"] = state["pause_reason"] or "consecutive_failures"
    return state


def state_path(root):
    return root / STATE_FILE


def load_state(root):
    path = state_path(root)
    if not os.path.lexists(path):
        return default_state()
    config.check_private(path)
    return _clean_state(store.read_json(path))


def save_state(root, state):
    config.private_directory(root)
    store.atomic_write_bytes(
        state_path(root),
        (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        private_acl=True,
    )


def target_key(tag, root_tree):
    return f"{tag}:{root_tree}"


def record_blocked(root, tag, root_tree, *, reason, epoch=None, count_failure=True, now=None, attempt_id=None):
    now = time.time() if now is None else now
    state = load_state(root)
    key = target_key(tag, root_tree)
    state["blocked_targets"][key] = {
        "tag": tag,
        "root_tree": root_tree,
        "epoch": epoch if type(epoch) is int else None,
        "reason": str(reason),
        "at": float(now),
    }
    if count_failure:
        state["consecutive_failures"] = int(state.get("consecutive_failures") or 0) + 1
        if state["consecutive_failures"] >= MAX_CONSECUTIVE_FAILURES:
            state["paused"] = True
            state["pause_reason"] = "consecutive_failures"
    staged = state.get("staged")
    if isinstance(staged, dict) and staged.get("tag") == tag and staged.get("tree") == root_tree:
        state["staged"] = None
    attempt = state.get("upgrade_attempt")
    if (isinstance(attempt, dict)
            and attempt.get("tag") == tag
            and attempt.get("root_tree") == root_tree
            and (attempt_id is None or attempt.get("attempt_id") == attempt_id)):
        state["upgrade_attempt"] = None
    state["last_upgrade"] = {"tag": tag, "root_tree": root_tree, "outcome": str(reason), "at": float(now)}
    save_state(root, state)
    return state


def record_manual_rollback(root, tag, root_tree):
    state = load_state(root)
    key = target_key(tag, root_tree)
    if key in (state.get("blocked_targets") or {}):
        attempt = state.get("upgrade_attempt")
        if isinstance(attempt, dict) and attempt.get("tag") == tag and attempt.get("root_tree") == root_tree:
            state["upgrade_attempt"] = None
            save_state(root, state)
        return state
    return record_blocked(root, tag, root_tree, reason="manual_rollback", count_failure=False)


def record_manual_activation(root, tag, root_tree):
    if not os.path.lexists(state_path(root)):
        return None
    state = load_state(root)
    state["blocked_targets"].pop(target_key(tag, root_tree), None)
    state["consecutive_failures"] = 0
    state["paused"] = False
    state["pause_reason"] = None
    state["upgrade_attempt"] = None
    state["staged"] = None
    save_state(root, state)
    return state


def clear_blocked(root):
    config.private_directory(root)
    state = load_state(root)
    cleared = len(state.get("blocked_targets") or {})
    state["blocked_targets"] = {}
    state["consecutive_failures"] = 0
    state["paused"] = False
    state["pause_reason"] = None
    state["fetch_backoff"] = {"target": None, "failures": 0, "next_attempt_at": 0.0, "last_error": None}
    save_state(root, state)
    return cleared


def deterministic_jitter(host_id, tag, jitter_seconds):
    if jitter_seconds <= 0:
        return 0
    digest = hashlib.sha256(f"{host_id}:{tag}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % (jitter_seconds + 1)


def _active_pointer(root):
    path = root / "release" / "active.json"
    if not os.path.lexists(path):
        return None
    return release.read_pointers(root)


def evaluate_target(answer, running, active_pin, state):
    """Validate check-in target strictly against monotonic, pin, and circuit-breaker rules."""
    if not isinstance(answer, dict):
        return None, "no_checkin"
    features = answer.get("features")
    if not isinstance(features, dict) or type(features.get("legatus_release")) is not int or features["legatus_release"] != 1:
        return None, "feature_off"
    rel = answer.get("legatus_release")
    if not isinstance(rel, dict):
        return None, "not_advertised"
    if not isinstance(running, dict) or not isinstance(active_pin, dict):
        return None, "unmanaged_checkout"
    run_tree = running.get("legatus_tree")
    run_proto = running.get("protocol")
    if not isinstance(run_tree, str) or not release.HEX.fullmatch(run_tree) or type(run_proto) is not int or run_proto < 1:
        return None, "unmanaged_checkout"
    if rel.get("eligible") is not True:
        return None, str(rel.get("drift") or "not_eligible")
    tag = rel.get("target_tag")
    root_tree = rel.get("root_tree")
    legatus_tree = rel.get("legatus_tree")
    target_epoch = rel.get("legatus_epoch")
    seat_epoch = rel.get("seat_epoch")
    min_protocol = rel.get("min_protocol")
    try:
        release.valid_tag(tag)
    except ValueError:
        return None, "invalid_target"
    if not LIVE_TAG_RE.fullmatch(tag):
        return None, "invalid_target"
    if not isinstance(root_tree, str) or not release.HEX.fullmatch(root_tree):
        return None, "invalid_target"
    if not isinstance(legatus_tree, str) or not release.HEX.fullmatch(legatus_tree):
        return None, "invalid_target"
    if any(type(v) is not int for v in (target_epoch, seat_epoch, min_protocol)):
        return None, "invalid_target"
    if seat_epoch < 1 or target_epoch <= seat_epoch or min_protocol < 1:
        return None, "invalid_target"
    if legatus_tree == run_tree or (tag, root_tree) == (active_pin.get("tag"), active_pin.get("tree")):
        return None, "current"
    if target_epoch <= int(state.get("max_activated_epoch") or 0):
        return None, "high_water"
    if state.get("paused") is True:
        return None, "paused"
    if target_key(tag, root_tree) in (state.get("blocked_targets") or {}):
        return None, "blocked"
    return {
        "target_tag": tag,
        "root_tree": root_tree,
        "legatus_tree": legatus_tree,
        "legatus_epoch": target_epoch,
        "seat_epoch": seat_epoch,
        "min_protocol": min_protocol,
        "required": rel.get("required") is True,
        "drift": rel.get("drift"),
    }, None


def _run_git(source, args, *, timeout=60):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(source), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=config.noninteractive_git_env(),
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _tag_trees(source, tag, timeout=15):
    rev = _run_git(source, ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{tree}}"], timeout=timeout)
    if rev.returncode != 0:
        return None, None
    root_tree = rev.stdout.decode("utf-8", errors="replace").strip()
    leg = _run_git(source, ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}:connectors/legatus"], timeout=timeout)
    leg_tree = leg.stdout.decode("utf-8", errors="replace").strip() if leg.returncode == 0 else None
    return root_tree, leg_tree


def prepare_target(root, cfg, target, running):
    """Fetch exact pinned tag if needed, verify trees and protocol, and stage via release.stage()."""
    source_raw = cfg.get("source")
    if not source_raw:
        return "transient", "missing_source", None
    try:
        source = config.local_path(source_raw)
    except ValueError:
        return "blocked", "invalid_source", None
    if os.path.islink(source) or source.resolve() != source or not source.is_dir():
        return "transient", "source_unavailable", None

    tag = target["target_tag"]
    expected_root = target["root_tree"]
    expected_legatus = target["legatus_tree"]

    local_root, local_legatus = _tag_trees(source, tag)
    if local_root is not None:
        if local_root != expected_root or local_legatus != expected_legatus:
            return "blocked", "local_tag_tree_mismatch", None
    else:
        if not cfg["fetch"]:
            return "transient", "tag_not_local", None
        try:
            fetched = _run_git(
                source,
                ["fetch", "--no-tags", "--", cfg["remote"], f"refs/tags/{tag}:refs/tags/{tag}"],
                timeout=cfg["fetch_timeout_seconds"],
            )
        except subprocess.TimeoutExpired:
            return "transient", "fetch_timeout", None
        except OSError:
            return "transient", "fetch_failed", None
        if fetched.returncode != 0:
            return "transient", "fetch_failed", None
        local_root, local_legatus = _tag_trees(source, tag)
        if local_root != expected_root or local_legatus != expected_legatus:
            return "blocked", "fetched_tag_tree_mismatch", None

    try:
        release.check_source(source, tag, expected_root)
        actual_legatus = release.git(source, "rev-parse", "--verify", expected_root + ":connectors/legatus").decode("utf-8").strip()
        if actual_legatus != expected_legatus:
            return "blocked", "legatus_tree_mismatch", None
        proto_raw = release.git(source, "cat-file", "blob", expected_root + ":" + release.PROTOCOL_FILE)
        proto = int(proto_raw.strip())
        if proto < max(1, target["min_protocol"], running["protocol"]):
            return "blocked", "protocol_floor_mismatch", None
    except (ValueError, TypeError):
        return "blocked", "pin_or_protocol_mismatch", None

    try:
        with host.exclusive(root / "manage.lock"):
            if os.path.lexists(root / "legatus.py"):
                release.launcher_needs_update(root / "legatus.py")
            pin = release.stage(source, tag, expected_root, config.private_directory(root / "release"))
            if pin.get("tree") != expected_root or pin.get("legatus_tree") != expected_legatus:
                return "blocked", "staged_tree_mismatch", None
            release.verify_at(root / "release" / tag, pin)
    except ValueError as exc:
        if str(exc) == "another host operation already holds the lock":
            return "transient", "manage_lock_busy", None
        return "blocked", "stage_verification_failed", None
    except OSError:
        return "transient", "stage_io_error", None
    return "staged", "staged", pin


def _open_canary_exists(root):
    canaries = root / "canaries"
    if not canaries.is_dir():
        return False
    for path in canaries.iterdir():
        if path.suffix != ".json":
            continue
        try:
            data = store.read_json(path)
        except OSError:
            return True
        if isinstance(data, dict) and data.get("open") is True:
            return True
    return False


def _lock_busy(lock_path):
    if not os.path.lexists(lock_path):
        return False
    info = lock_path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return True
    try:
        with host.exclusive(lock_path):
            return False
    except ValueError:
        return True
    except OSError:
        return True


def host_idle_blocker(root, sessions, *, allow_claim_in_flight=False, ignore_manage_lock=False):
    """Return None only when every session, canary, and host lock is completely idle-clean."""
    for handle in sorted(sessions):
        worker = sessions[handle]
        fn = getattr(worker, "auto_upgrade_idle_blocker", None)
        if callable(fn):
            try:
                blocker = fn(allow_claim_in_flight=allow_claim_in_flight)
            except TypeError:
                blocker = fn()
            if blocker:
                return blocker
    if _open_canary_exists(root):
        return "canary_open"
    if _lock_busy(root / "canary.lock"):
        return "canary_lock_busy"
    if not ignore_manage_lock and _lock_busy(root / "manage.lock"):
        return "manage_lock_busy"
    return None


def _mac_helper_paths(service_name=None):
    label = (service_name or getattr(service, "LABEL", "org.lyra.legatus")) + ".upgrade"
    plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    return label, plist


def _win_helper_task_name(service_name=None):
    _, sid = service.windows_name()
    if service_name is None:
        return f"Lyra-Legatus-Upgrade-{sid}"
    suffix = hashlib.sha256(service_name.encode("utf-8")).hexdigest()[:12]
    return f"Lyra-Legatus-Upgrade-{sid}-{suffix}"


def cleanup_stale_helpers(root, *, service_name=None, force=False):
    """Remove only confirmed-stale detached helper LaunchAgent plists or Windows ScheduledTasks."""
    try:
        if _lock_busy(root / "manage.lock"):
            return False
        if os.path.lexists(root / "release" / "active.json"):
            try:
                pointers = _active_pointer(root)
            except (OSError, ValueError):
                return False
            if isinstance(pointers, dict) and "before_restart" in pointers:
                return False
        execute_fn = getattr(service, "execute", None)
        has_state = os.path.lexists(state_path(root))
        if sys.platform == "darwin":
            label, plist = _mac_helper_paths(service_name)
            plist_existed = os.path.lexists(plist) and not plist.is_symlink()
            if callable(execute_fn) and (plist_existed or force or has_state):
                domain = f"gui/{os.getuid()}"
                res = execute_fn(["launchctl", "print", domain + "/" + label], check=False, timeout=10)
                if res.returncode == 0:
                    fields_fn = getattr(service, "_launchctl_fields", None)
                    fields = fields_fn(res.stdout) if callable(fields_fn) else {}
                    if fields.get(b"state") == b"running":
                        return False
                    if plist_existed:
                        plist.unlink(missing_ok=True)
                    execute_fn(["launchctl", "bootout", domain + "/" + label], check=False, timeout=10)
                    return True
            if plist_existed:
                plist.unlink(missing_ok=True)
            return True
        elif sys.platform == "win32":
            win_fn = getattr(service, "windows_name", None)
            if callable(win_fn) and callable(execute_fn) and (force or has_state):
                task_name = _win_helper_task_name(service_name)
                q = execute_fn(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     f"$ErrorActionPreference='Stop'; (Get-ScheduledTask -TaskPath '\\' -TaskName '{task_name}').State.ToString()"],
                    check=False, timeout=15,
                )
                if q.returncode == 0:
                    if q.stdout.decode("utf-8", errors="replace").strip().casefold() == "running":
                        return False
                    execute_fn(["schtasks.exe", "/Delete", "/TN", task_name, "/F"],
                               check=False, timeout=15)
            return True
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError):
        return False
    return True


def spawn_detached_switcher(root, settings_path, cfg, target, *, service_name=None, systemd_scope=None,
                            expected_activation=None, switch_token=None):
    """Spawn a detached OS helper that runs `legatus _apply-auto-upgrade` across restart."""
    python = Path(sys.executable)
    if sys.platform == "win32":
        pyw = python.with_name("pythonw.exe")
        if pyw.is_file():
            python = pyw
        elif python.name.casefold().endswith(".exe") and python.name.casefold() != "pythonw.exe":
            return False, "pythonw_unavailable"
    argv = [
        str(python), "-B", str(root / "legatus.py"), "_apply-auto-upgrade",
        "--state-dir", str(root),
        "--config-path", str(settings_path),
        "--source", str(cfg["source"]),
        "--tag", target["target_tag"],
        "--tree", target["root_tree"],
        "--legatus-tree", target["legatus_tree"],
        "--epoch", str(target["legatus_epoch"]),
    ]
    if service_name is not None:
        argv.extend(["--service-name", service_name])
    if expected_activation is not None:
        argv.extend(["--expected-activation", expected_activation])
    if switch_token is not None:
        argv.extend(["--switch-token", switch_token])

    if sys.platform.startswith("linux"):
        scope = config.validate_systemd_scope(cfg.get("systemd_scope", "user") if systemd_scope is None else systemd_scope)
        argv.extend(["--systemd-scope", scope])
        if not shutil.which("systemd-run"):
            return False, "systemd_run_unavailable"
        unit = f"lyra-legatus-upgrade-{secrets.token_hex(6)}"
        # The helper must outlive the unit being restarted, without changing the service user's UID.
        manager = [] if scope == "system" and os.geteuid() == 0 else ["--user"]
        try:
            res = service.execute(["systemd-run", *manager, f"--unit={unit}", "--collect", "--", *argv],
                                  check=False, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return False, "systemd_run_failed"
        if res.returncode != 0:
            return False, "systemd_run_failed"
        return True, unit

    if sys.platform == "darwin":
        import plistlib
        domain = f"gui/{os.getuid()}"
        if service.execute(["launchctl", "print", domain], check=False, timeout=10).returncode != 0:
            return False, "launchd_domain_unavailable"
        label, plist = _mac_helper_paths(service_name)
        if plist.is_symlink():
            return False, "launchd_plist_symlink"
        content = plistlib.dumps({
            "Label": label,
            "ProgramArguments": argv,
            "RunAtLoad": True,
            "KeepAlive": False,
            "Umask": 0o077,
        })
        wrote_plist = False

        def _write_helper_plist():
            nonlocal wrote_plist
            plist.parent.mkdir(parents=True, exist_ok=True)
            store.atomic_write_bytes(plist, content, mode=0o600, private_acl=False)
            wrote_plist = True

        try:
            service._darwin_bootout_wait_and_bootstrap(
                domain, label, plist, timeout=15.0, before_bootstrap=_write_helper_plist
            )
        except (subprocess.SubprocessError, TimeoutError, OSError):
            if wrote_plist:
                try:
                    if os.path.lexists(plist) and not plist.is_symlink():
                        plist.unlink(missing_ok=True)
                except OSError:
                    pass
            return False, "launchd_bootstrap_failed"
        return True, label

    if sys.platform == "win32":
        _, sid = service.windows_name()
        task_name = _win_helper_task_name(service_name)
        drain = config.DEFAULT_DRAIN_SECONDS
        if Path(settings_path).exists():
            try:
                drain = config.drain_seconds(config.settings_json(Path(settings_path)))
            except (OSError, ValueError):
                drain = config.DEFAULT_DRAIN_SECONDS
        limit = max(300, 2 * (drain + 30) + 120)
        xml = service.windows_upgrade_task_xml(argv, sid, execution_limit_seconds=limit)
        with tempfile.NamedTemporaryFile(prefix="lyra-up-", suffix=".xml", delete=False) as tf:
            tf.write(xml)
            tmp_xml = Path(tf.name)
        try:
            create = service.execute(["schtasks.exe", "/Create", "/TN", task_name, "/XML", str(tmp_xml), "/F"],
                                     check=False, timeout=20)
            if create.returncode != 0:
                return False, "schtasks_create_failed"
            run = service.execute(["schtasks.exe", "/Run", "/TN", task_name], check=False, timeout=20)
            if run.returncode != 0:
                service.execute(["schtasks.exe", "/Delete", "/TN", task_name, "/F"], check=False, timeout=15)
                return False, "schtasks_run_failed"
            return True, task_name
        finally:
            tmp_xml.unlink(missing_ok=True)

    return False, "unsupported_platform"


def _verify_switch_authorization(root, tag, root_tree, expected_activation, switch_token, *, pointers=None):
    pointers = _active_pointer(root) if pointers is None else pointers
    if not isinstance(pointers, dict) or not isinstance(pointers.get("active"), dict):
        raise _SwitchAborted("missing active release pointer")
    if expected_activation is not None and pointers.get("activation") != expected_activation:
        raise _SwitchAborted("active release activation changed before switch")
    if expected_activation is None and switch_token is None:
        return pointers
    try:
        live = host.request(root, "auto-upgrade")
    except (OSError, ValueError) as exc:
        raise _SwitchAborted("host authorization unavailable") from exc
    if not isinstance(live, dict) or live.get("ok") is not True:
        raise _SwitchAborted("host authorization unavailable")
    if "switch_authorized" in live and live.get("switch_authorized") is not True:
        raise _SwitchAborted(f"host switch authorization denied ({live.get('switch_deny_reason') or 'stale'})")
    if live.get("status") != "switching" or live.get("claim_paused") is not True:
        raise _SwitchAborted("host switch window was cancelled")
    if live.get("switch_target") != target_key(tag, root_tree):
        raise _SwitchAborted("target superseded before switch")
    if live.get("idle_blocker") is not None:
        raise _SwitchAborted(f"host became busy ({live.get('idle_blocker')})")
    if expected_activation is not None and live.get("running_activation") != expected_activation:
        raise _SwitchAborted("running activation changed before switch")
    if switch_token is not None:
        live_tok = live.get("switch_token")
        if not isinstance(live_tok, str) or not hmac.compare_digest(live_tok, switch_token):
            raise _SwitchAborted("invalid host switch authorization token")
    return pointers


def _switch_failed_reason(exc):
    reason = f"switch_failed:{type(exc).__name__}"
    if isinstance(exc, subprocess.CalledProcessError):
        return f"{reason}:rc={exc.returncode}"
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, subprocess.CalledProcessError):
        return f"{reason}:rc={cause.returncode}"
    return reason


def apply_auto_upgrade(*, state_dir, config_path, source, tag, root_tree, legatus_tree, epoch,
                       service_name=None, systemd_scope="user", expected_activation=None, switch_token=None):
    """Executed inside the detached helper process to swap pointers, restart, and arm probation."""
    root = config.local_path(state_dir)
    settings_path = config.local_path(config_path)
    src = config.local_path(source)
    release.valid_tag(tag)
    if not LIVE_TAG_RE.fullmatch(tag):
        raise ValueError("invalid release tag")
    if not release.HEX.fullmatch(root_tree) or not release.HEX.fullmatch(legatus_tree):
        raise ValueError("invalid release tree hashes")
    if type(epoch) is not int or epoch < 1:
        raise ValueError("invalid release epoch")
    config.validate_systemd_scope(systemd_scope)
    service._valid_service_name(service_name)

    os.environ["LYRA_LEGATUS_STATE_DIR"] = str(root)
    os.environ["LYRA_LEGATUS_CONFIG"] = str(settings_path)
    config.private_directory(root)
    state = load_state(root)
    if state.get("paused") or target_key(tag, root_tree) in (state.get("blocked_targets") or {}):
        raise ValueError("target blocked by circuit breaker")
    if epoch <= int(state.get("max_activated_epoch") or 0):
        raise ValueError("target epoch is not newer than max_activated_epoch")

    # Verify protocol & tree on local staged source before acquiring locks / restarting.
    release.check_source(src, tag, root_tree)
    actual_leg = release.git(src, "rev-parse", "--verify", root_tree + ":connectors/legatus").decode("utf-8").strip()
    if actual_leg != legatus_tree:
        raise ValueError("source connectors/legatus tree mismatch")

    attempt_id = secrets.token_hex(16)
    armed_attempt_id = [None]

    def _authorize_and_arm(before_pointers):
        verified = _verify_switch_authorization(
            root, tag, root_tree, expected_activation, switch_token, pointers=before_pointers,
        )
        from_pin = verified.get("active") if isinstance(verified.get("active"), dict) else {}
        cur = load_state(root)
        cur["upgrade_attempt"] = {
            "attempt_id": attempt_id,
            "tag": tag,
            "root_tree": root_tree,
            "legatus_tree": legatus_tree,
            "epoch": epoch,
            "from_tag": from_pin.get("tag"),
            "from_tree": from_pin.get("tree"),
            "boot_count": 0,
            "started_at": None,
            "checked_in": False,
        }
        cur["fetch_backoff"] = {"target": None, "failures": 0, "next_attempt_at": 0.0, "last_error": None}
        save_state(root, cur)
        armed_attempt_id[0] = attempt_id

    try:
        release.change(
            root,
            upgrade=True,
            source=src,
            tag=tag,
            tree=root_tree,
            service_name=service_name,
            systemd_scope=systemd_scope,
            record_manual_rollback=False,
            expected_activation=expected_activation,
            before_switch=_authorize_and_arm,
        )
    except Exception as exc:
        cur_state = load_state(root)
        non_blocking_abort = isinstance(exc, _SwitchAborted) or (
            isinstance(exc, ValueError)
            and str(exc) in (
                "another host operation already holds the lock",
                "active release activation changed before switch",
                "active release restart already in progress",
            )
        )
        if non_blocking_abort:
            if armed_attempt_id[0] is not None:
                try:
                    with host.exclusive(root / "manage.lock"):
                        latest_state = load_state(root)
                        attempt = latest_state.get("upgrade_attempt")
                        if isinstance(attempt, dict) and attempt.get("attempt_id") == armed_attempt_id[0]:
                            latest_state["upgrade_attempt"] = None
                            save_state(root, latest_state)
                except (OSError, ValueError):
                    pass
            raise
        if armed_attempt_id[0] is None:
            existing_attempt = cur_state.get("upgrade_attempt")
            if (isinstance(existing_attempt, dict)
                    and existing_attempt.get("tag") == tag
                    and existing_attempt.get("root_tree") == root_tree
                    and existing_attempt.get("attempt_id")):
                raise
        # If LAUNCHER watchdog already recorded the failure, do not double-count.
        if target_key(tag, root_tree) not in (cur_state.get("blocked_targets") or {}):
            record_blocked(root, tag, root_tree, reason=_switch_failed_reason(exc),
                           epoch=epoch, count_failure=True, attempt_id=armed_attempt_id[0])
        raise
    else:
        if armed_attempt_id[0] is not None:
            with host.exclusive(root / "manage.lock"):
                cur_state = load_state(root)
                attempt = cur_state.get("upgrade_attempt")
                if isinstance(attempt, dict) and attempt.get("attempt_id") == armed_attempt_id[0]:
                    pointers = _active_pointer(root) or {}
                    attempt["activation"] = pointers.get("activation")
                    cur_state["staged"] = None
                    save_state(root, cur_state)
    finally:
        if sys.platform == "darwin":
            _, plist = _mac_helper_paths(service_name)
            if os.path.lexists(plist) and not plist.is_symlink():
                plist.unlink(missing_ok=True)
        elif sys.platform == "win32":
            try:
                task_name = _win_helper_task_name(service_name)
                service.execute(["schtasks.exe", "/Delete", "/TN", task_name, "/F"],
                                check=False, timeout=15)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass


def cli_apply(args):
    apply_auto_upgrade(
        state_dir=args.state_dir,
        config_path=args.config_path,
        source=args.source,
        tag=args.tag,
        root_tree=args.tree,
        legatus_tree=args.legatus_tree,
        epoch=args.epoch,
        service_name=args.service_name,
        systemd_scope=getattr(args, "systemd_scope", "user"),
        expected_activation=getattr(args, "expected_activation", None),
        switch_token=getattr(args, "switch_token", None),
    )
    return 0


def _make_writable(p):
    try:
        info = p.lstat()
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode):
        return
    if os.name == "nt":
        os.chmod(p, info.st_mode | stat.S_IWRITE | stat.S_IREAD)
    else:
        os.chmod(p, 0o700 if stat.S_ISDIR(info.st_mode) else 0o600)


def _rmtree_sealed(path):
    _make_writable(path)
    for root_dir, dirs, files in os.walk(path, topdown=True):
        _make_writable(Path(root_dir))
        for name in dirs:
            _make_writable(Path(root_dir) / name)
        for name in files:
            _make_writable(Path(root_dir) / name)

    def _on_error(func, target_path, _exc_info):
        _make_writable(Path(target_path))
        func(target_path)

    shutil.rmtree(path, onerror=_on_error)


def prune_old_releases(root, keep_tags):
    """Remove release directories outside active, previous, and currently running tags."""
    rel_dir = root / "release"
    if not rel_dir.is_dir():
        return []
    keep = {t for t in keep_tags if isinstance(t, str) and t}
    removed = []
    for entry in sorted(rel_dir.iterdir()):
        if entry.name == "active.json" or entry.name.startswith(".") or entry.name in keep:
            continue
        if not entry.is_dir() or entry.is_symlink():
            continue
        _rmtree_sealed(entry)
        removed.append(entry.name)
    return removed


def status_summary(root, cfg=None, live=None, *, diagnostics=False):
    """Return read-only status summary dict for `legatus upgrade --status` and diagnostics."""
    state = load_state(root) if os.path.lexists(state_path(root)) else default_state()
    pointers = None
    if os.path.lexists(root / "release" / "active.json"):
        try:
            pointers = release.read_pointers(root)
        except (OSError, ValueError):
            pointers = None
    active = pointers.get("active") if isinstance(pointers, dict) else None
    previous = pointers.get("previous") if isinstance(pointers, dict) else None
    out = {
        "enabled": bool(cfg.get("enabled")) if isinstance(cfg, dict) else None,
        "restart_mode": cfg.get("restart_mode") if isinstance(cfg, dict) else None,
        "active": {"tag": active.get("tag"), "tree": active.get("tree")} if isinstance(active, dict) else None,
        "previous": {"tag": previous.get("tag"), "tree": previous.get("tree")} if isinstance(previous, dict) else None,
        "max_activated_epoch": state.get("max_activated_epoch", 0),
        "consecutive_failures": state.get("consecutive_failures", 0),
        "paused": state.get("paused", False),
        "pause_reason": state.get("pause_reason"),
        "staged": state.get("staged"),
        "upgrade_attempt": state.get("upgrade_attempt"),
        "blocked_targets": state.get("blocked_targets", {}),
        "last_upgrade": state.get("last_upgrade"),
        "fetch_backoff": state.get("fetch_backoff"),
        "last_target": state.get("last_target"),
    }
    if isinstance(cfg, dict) and sys.platform.startswith("linux"):
        out["systemd_scope"] = cfg.get("systemd_scope", "user")
        # The live host also calls this function during switch authorization. Never block its loop on sudo.
        if diagnostics and out["enabled"]:
            out["warnings"] = service.systemd_warnings(cfg)
    if isinstance(live, dict) and live.get("ok"):
        out["live"] = {
            "status": live.get("status"),
            "blocker": live.get("blocker"),
            "idle_remaining_seconds": live.get("idle_remaining_seconds"),
            "probation_remaining_seconds": live.get("probation_remaining_seconds"),
            "service_managed": live.get("service_managed"),
        }
    return out


def doctor_check(root, raw):
    """Strictly read-only auto_upgrade verification for `legatus doctor`."""
    cfg = config.auto_upgrade_config(raw)
    if not cfg["enabled"]:
        return "info", "disabled", []
    source_str = cfg.get("source")
    source = config.local_path(source_str)
    if not source.exists():
        raise ValueError("auto_upgrade.source directory does not exist")
    if os.path.islink(source) or source.resolve() != source or not source.is_dir():
        raise ValueError("auto_upgrade.source must be a direct non-symlink directory")
    probe = _run_git(source, ["rev-parse", "--git-dir"], timeout=10)
    if probe.returncode != 0:
        raise ValueError("auto_upgrade.source is not a valid Git repository")
    state = load_state(root) if os.path.lexists(state_path(root)) else default_state()
    warnings = []
    if state.get("paused"):
        warnings.append(f"paused ({state.get('pause_reason') or 'circuit_breaker'})")
    blocked = state.get("blocked_targets") or {}
    if blocked:
        warnings.append(f"blocked={','.join(sorted(blocked))}")
    parts = [f"enabled ({cfg['restart_mode']}, fetch={'on' if cfg['fetch'] else 'off'})"]
    if sys.platform.startswith("linux"):
        parts.append(f"systemd_scope={cfg['systemd_scope']}")
    if cfg.get("service_name"):
        parts.append(f"service={cfg['service_name']}")
    staged = state.get("staged")
    if isinstance(staged, dict) and staged.get("tag"):
        parts.append(f"staged={staged['tag']}")
    attempt = state.get("upgrade_attempt")
    if isinstance(attempt, dict) and attempt.get("tag"):
        parts.append(f"probation={attempt['tag']}")
    warnings.extend(service.systemd_warnings(cfg))
    return "ok", "; ".join(parts), warnings


class AutoUpgradeCoordinator:
    """Host-wide idle upgrade scheduler ticked from host.run()."""

    def __init__(self, root, settings_path, cfg, sessions, running, *,
                 service_managed=False, claim_paused=None, stop_event=None,
                 clock=time.monotonic, wall_clock=time.time):
        self.root = Path(root)
        self.settings_path = Path(settings_path)
        self.cfg = dict(cfg or {})
        self.sessions = sessions
        self.running = running
        self.service_managed = bool(service_managed)
        self.claim_paused = claim_paused if claim_paused is not None else threading.Event()
        self.stop_event = stop_event
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = threading.Lock()
        self._latest_answer = None
        self._stage_future = None
        self._stage_target = None
        self._idle_since_mono = None
        self._idle_target_key = None
        self._claim_paused_at = None
        self._claim_paused_target = None
        self._switch_token = None
        self._switch_target = None
        self._switch_activation = None
        self._stale_cleanup_pending = False
        self._finalize_pending = False
        self._last_prepare_mono = None
        self._last_pid_check_mono = None
        self._last_pid_owns = None
        self._last_pid_reason = None
        self._serving = None
        self._status = "disabled" if not self.cfg.get("enabled") else "watching"
        self._blocker = None
        self._probation_started_mono = None
        self.rollback_exit_requested = False

        h = socket.gethostname()
        self._host_id = f"{h}:{self.root}"

    def on_checkin(self, answer):
        if not isinstance(answer, dict):
            return
        with self._lock:
            self._latest_answer = answer
        has_state = os.path.lexists(state_path(self.root))
        if not self.cfg.get("enabled") and not has_state:
            return
        state = load_state(self.root)
        attempt = state.get("upgrade_attempt")
        features = answer.get("features")
        rel = answer.get("legatus_release")
        running_tag = self.running.get("tag") if isinstance(self.running, dict) else None
        if isinstance(attempt, dict) and running_tag and attempt.get("tag") == running_tag:
            if not attempt.get("checked_in"):
                attempt["checked_in"] = True
                save_state(self.root, state)
        elif (attempt is None
              and isinstance(features, dict)
              and type(features.get("legatus_release")) is int
              and features["legatus_release"] == 1
              and isinstance(self.running, dict)
              and isinstance(rel, dict) and rel.get("drift") == "current"
              and type(rel.get("legatus_epoch")) is int):
            if rel["legatus_epoch"] > int(state.get("max_activated_epoch") or 0):
                state["max_activated_epoch"] = rel["legatus_epoch"]
                save_state(self.root, state)

    @staticmethod
    def _serving_matches_pointers(serving, pointers, running_tag=None):
        if not isinstance(serving, dict) or not isinstance(pointers, dict):
            return False
        active = pointers.get("active")
        activation = pointers.get("activation")
        if not isinstance(active, dict) or not activation:
            return False
        if (serving.get("activation") != activation
                or serving.get("tree") != active.get("tree")
                or serving.get("pid") != os.getpid()):
            return False
        if running_tag and active.get("tag") != running_tag:
            return False
        return True

    def _finalize_before_restart(self, serving):
        running_tag = self.running.get("tag") if isinstance(self.running, dict) else None
        path = self.root / "release" / "active.json"
        if not os.path.lexists(path) or path.is_symlink():
            self._finalize_pending = False
            return
        try:
            pre_pointers = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._finalize_pending = True
            return
        if not (
            isinstance(pre_pointers, dict)
            and "before_restart" in pre_pointers
            and self._serving_matches_pointers(serving, pre_pointers, running_tag=running_tag)
        ):
            self._finalize_pending = False
            return
        try:
            with host.exclusive(self.root / "manage.lock"):
                pointers = _active_pointer(self.root)
                if isinstance(pointers, dict) and "before_restart" in pointers and self._serving_matches_pointers(
                    serving, pointers, running_tag=running_tag,
                ):
                    if pointers.get("rolling_back") is True:
                        before = pointers.get("before_restart")
                        rolled_from = before.get("active") if isinstance(before, dict) else None
                        if not isinstance(rolled_from, dict):
                            rolled_from = pointers.get("previous")
                        if isinstance(rolled_from, dict) and rolled_from.get("tag") and rolled_from.get("tree"):
                            record_manual_rollback(self.root, rolled_from["tag"], rolled_from["tree"])
                    completed = {
                        "active": pointers["active"],
                        "previous": pointers.get("previous"),
                        "activation": pointers["activation"],
                    }
                    release.write_pointers(self.root, completed)
            self._finalize_pending = False
        except (OSError, ValueError):
            self._finalize_pending = True

    def _restore_previous_release(self, attempt):
        try:
            with host.exclusive(self.root / "manage.lock"):
                pointers = _active_pointer(self.root)
                if not isinstance(pointers, dict):
                    return "no_previous"
                active = pointers.get("active")
                if not isinstance(active, dict) or (active.get("tag"), active.get("tree")) != (
                    attempt.get("tag"), attempt.get("root_tree"),
                ):
                    return "already_restored"
                prev = pointers.get("previous")
                if not isinstance(prev, dict):
                    before = pointers.get("before_restart")
                    if isinstance(before, dict) and isinstance(before.get("active"), dict):
                        prev = before["active"]
                if not (
                    isinstance(prev, dict)
                    and isinstance(prev.get("tag"), str) and prev.get("tag")
                    and isinstance(prev.get("tree"), str) and prev.get("tree")
                    and (prev.get("tag"), prev.get("tree")) != (
                        attempt.get("tag"), attempt.get("root_tree"),
                    )
                ):
                    return "no_previous"
                from_tag = attempt.get("from_tag")
                from_tree = attempt.get("from_tree")
                if (from_tag is not None and prev.get("tag") != from_tag) or (
                    from_tree is not None and prev.get("tree") != from_tree
                ):
                    log.warning("Refusing probation rollback: previous release does not match recorded predecessor")
                    return "no_previous"
                try:
                    release_parent = self.root / "release"
                    if release_parent.resolve() != release_parent:
                        raise ValueError("redirected release directory")
                    verified_prev = release.verify_at(release_parent / release.valid_tag(prev["tag"]), prev)
                except (OSError, ValueError, KeyError, TypeError):
                    log.warning("Refusing probation rollback: previous release failed verification")
                    return "no_previous"
                release.write_pointers(self.root, {
                    "active": verified_prev,
                    "previous": None,
                    "activation": secrets.token_hex(16),
                })
                return "restored"
        except (OSError, ValueError):
            log.exception("Failed restoring previous release after probation crash loop")
            return "pending"

    def _record_probation_block_once(self, attempt, *, pause_reason=None):
        tag = attempt.get("tag")
        root_tree = attempt.get("root_tree")
        if not tag or not root_tree:
            return load_state(self.root)
        key = target_key(tag, root_tree)
        state = load_state(self.root)
        blocked = state.get("blocked_targets") or {}
        if key not in blocked:
            reason = str(attempt.get("rollback_reason") or "probation_crash_loop")
            state = record_blocked(
                self.root, tag, root_tree, reason=reason,
                epoch=attempt.get("epoch"), count_failure=True,
                now=self.wall_clock(), attempt_id=attempt.get("attempt_id"),
            )
        else:
            cur_attempt = state.get("upgrade_attempt")
            if isinstance(cur_attempt, dict) and cur_attempt.get("tag") == tag and cur_attempt.get("root_tree") == root_tree:
                if attempt.get("attempt_id") is None or cur_attempt.get("attempt_id") == attempt.get("attempt_id"):
                    state["upgrade_attempt"] = None
                    save_state(self.root, state)
        if pause_reason is not None and (not state.get("paused") or state.get("pause_reason") != pause_reason):
            if state.get("pause_reason") != "consecutive_failures":
                state["pause_reason"] = pause_reason
            state["paused"] = True
            save_state(self.root, state)
        return state

    def _execute_probation_rollback(self, state, attempt, *, boot_count=None):
        if boot_count is not None:
            attempt["boot_count"] = boot_count
        attempt["rollback_pending"] = True
        attempt["rollback_reason"] = attempt.get("rollback_reason") or "probation_crash_loop"
        save_state(self.root, state)
        outcome = self._restore_previous_release(attempt)
        if outcome == "pending":
            self._status = "probation_rollback_pending"
            self.rollback_exit_requested = True
            if self.stop_event is not None:
                self.stop_event.set()
            return state
        if outcome == "no_previous":
            state = self._record_probation_block_once(attempt, pause_reason="probation_rollback_unavailable")
            self._status = "probation_rollback_unavailable"
            self._blocker = "no_previous_release"
            self.rollback_exit_requested = False
            return state
        state = self._record_probation_block_once(attempt)
        self._status = "probation_rolled_back"
        self.rollback_exit_requested = True
        if self.stop_event is not None:
            self.stop_event.set()
        return state

    def on_serving(self, serving):
        self._serving = serving
        self._stale_cleanup_pending = bool(self.cfg.get("enabled") or os.path.lexists(state_path(self.root)))
        if not os.path.lexists(state_path(self.root)):
            self._finalize_before_restart(serving)
            return
        state = load_state(self.root)
        attempt = state.get("upgrade_attempt")
        if not isinstance(attempt, dict):
            self._finalize_before_restart(serving)
            return
        running_tag = self.running.get("tag") if isinstance(self.running, dict) else None
        serving_tree = serving.get("tree") if isinstance(serving, dict) else None
        if not running_tag or serving_tree != attempt.get("root_tree") or running_tag != attempt.get("tag"):
            # Finalize manual/startup pointers first (records manual_rollback if rolling_back=True), then record or clear attempt.
            self._finalize_before_restart(serving)
            state = load_state(self.root)
            attempt = state.get("upgrade_attempt")
            if isinstance(attempt, dict):
                if attempt.get("rollback_pending") is True:
                    self._record_probation_block_once(attempt)
                else:
                    state["upgrade_attempt"] = None
                    save_state(self.root, state)
            return

        if attempt.get("rollback_pending") is True:
            self._execute_probation_rollback(state, attempt)
            return

        # Finalize any interrupted before_restart pointer while keeping previous.
        self._finalize_before_restart(serving)

        boot_count = int(attempt.get("boot_count") or 0) + 1
        if boot_count >= 2:
            # Crashed after announce_serving during probation: persist rollback_pending before restoring previous.
            self._execute_probation_rollback(state, attempt, boot_count=boot_count)
            return

        attempt["boot_count"] = boot_count
        if attempt.get("started_at") is None:
            attempt["started_at"] = self.wall_clock()
        self._probation_started_mono = self.clock()
        save_state(self.root, state)
        self._status = "probation"

    def _probation_tick(self, state, now_mono):
        attempt = state.get("upgrade_attempt")
        if not isinstance(attempt, dict):
            self._probation_started_mono = None
            return state, False
        running_tag = self.running.get("tag") if isinstance(self.running, dict) else None
        serving_tree = self._serving.get("tree") if isinstance(self._serving, dict) else None
        if running_tag != attempt.get("tag") or serving_tree != attempt.get("root_tree"):
            if attempt.get("rollback_pending") is True:
                state = self._record_probation_block_once(attempt)
            return state, False
        if attempt.get("rollback_pending") is True:
            state = self._execute_probation_rollback(state, attempt)
            return state, True
        try:
            ptrs = _active_pointer(self.root)
        except (OSError, ValueError):
            ptrs = None
        if isinstance(ptrs, dict) and "before_restart" in ptrs:
            self._finalize_before_restart(self._serving)
        if self._probation_started_mono is None:
            self._probation_started_mono = now_mono
        self._status = "probation"
        elapsed = now_mono - self._probation_started_mono
        if elapsed < self.cfg["probation_seconds"]:
            return state, True
        any_checkin = bool(attempt.get("checked_in")) or any(
            getattr(s, "_checkin_seen", False) for s in self.sessions.values()
        )
        if not any_checkin:
            return state, True

        # Probation succeeded: promote high-water epoch, reset failure streak, prune older releases.
        epoch = attempt.get("epoch")
        if type(epoch) is int and epoch > int(state.get("max_activated_epoch") or 0):
            state["max_activated_epoch"] = epoch
        state["consecutive_failures"] = 0
        state["paused"] = False
        state["pause_reason"] = None
        state["upgrade_attempt"] = None
        state["last_upgrade"] = {
            "tag": attempt["tag"],
            "root_tree": attempt["root_tree"],
            "epoch": epoch,
            "outcome": "activated",
            "at": self.wall_clock(),
        }
        save_state(self.root, state)
        try:
            with host.exclusive(self.root / "manage.lock"):
                pointers = _active_pointer(self.root) or {}
                keep = {running_tag}
                for key in ("active", "previous"):
                    pin = pointers.get(key)
                    if isinstance(pin, dict) and pin.get("tag"):
                        keep.add(pin["tag"])
                before = pointers.get("before_restart")
                if isinstance(before, dict):
                    for key in ("active", "previous"):
                        pin = before.get(key)
                        if isinstance(pin, dict) and pin.get("tag"):
                            keep.add(pin["tag"])
                cur_state = load_state(self.root)
                cur_staged = cur_state.get("staged")
                if isinstance(cur_staged, dict) and cur_staged.get("tag"):
                    keep.add(cur_staged["tag"])
                prune_old_releases(self.root, keep)
        except (OSError, ValueError):
            pass
        self._status = "current"
        return state, False

    def _finish_stage_future(self, state, now_wall):
        fut = self._stage_future
        if fut is None or not fut.done():
            return state
        target = self._stage_target
        self._stage_future = None
        self._stage_target = None
        try:
            kind, reason, pin = fut.result()
        except Exception as exc:
            kind, reason, pin = "transient", type(exc).__name__, None
        tkey = target_key(target["target_tag"], target["root_tree"])
        if kind == "staged" and isinstance(pin, dict):
            state["staged"] = {
                "tag": pin["tag"],
                "tree": pin["tree"],
                "legatus_tree": pin["legatus_tree"],
                "epoch": target["legatus_epoch"],
                "staged_at": now_wall,
            }
            state["fetch_backoff"] = {"target": None, "failures": 0, "next_attempt_at": 0.0, "last_error": None}
            save_state(self.root, state)
            self._status = "staged"
            return state
        if kind == "blocked":
            state = record_blocked(self.root, target["target_tag"], target["root_tree"],
                                   reason=reason, epoch=target["legatus_epoch"],
                                   count_failure=True, now=now_wall)
            self._blocker = reason
            self._status = "paused" if state.get("paused") else "target_blocked"
            return state
        fb = state.get("fetch_backoff") or {}
        fails = (int(fb.get("failures") or 0) + 1) if fb.get("target") == tkey else 1
        delay = min(self.cfg["max_backoff_seconds"], self.cfg["check_interval_seconds"] * (2 ** (fails - 1)))
        state["fetch_backoff"] = {
            "target": tkey,
            "failures": fails,
            "next_attempt_at": now_wall + delay,
            "last_error": reason,
        }
        save_state(self.root, state)
        self._status = f"backoff:{reason}"
        return state

    def _release_claim_pause(self):
        self.claim_paused.clear()
        self._claim_paused_at = None
        self._claim_paused_target = None
        self._switch_token = None
        self._switch_target = None
        self._switch_activation = None
        self._idle_since_mono = None
        self._idle_target_key = None

    def _disarm_if_claimed_or_expired(self, now_mono):
        if not self.claim_paused.is_set():
            return False
        paused_age = now_mono - (now_mono if self._claim_paused_at is None else self._claim_paused_at)
        blocker = host_idle_blocker(
            self.root,
            self.sessions,
            allow_claim_in_flight=True,
            ignore_manage_lock=(self._status == "switching"),
        )
        if blocker:
            self._blocker = blocker
            self._status = f"waiting_idle:{blocker}"
            self._release_claim_pause()
            return False
        if any(getattr(s, "_claim_in_flight", False) for s in self.sessions.values()):
            if paused_age >= CLAIM_INFLIGHT_WAIT_SECONDS:
                self._blocker = "claim_poll_timeout"
                self._status = "waiting_idle:claim_poll_timeout"
                self._release_claim_pause()
                return False
            self._status = "draining_claim"
            return False
        if paused_age >= CLAIM_PAUSE_SAFETY_SECONDS:
            self._blocker = "safety_timeout"
            self._status = "watching"
            self._release_claim_pause()
            return False
        return True

    async def _spawn_switcher(self, target, tkey, pointers):
        expected_activation = (
            self._serving.get("activation")
            if isinstance(self._serving, dict) and self._serving.get("activation")
            else (pointers.get("activation") if isinstance(pointers, dict) else None)
        )
        switch_token = secrets.token_hex(16)
        self._switch_token = switch_token
        self._switch_target = tkey
        self._switch_activation = expected_activation
        self._status = "switching"
        self._blocker = None
        ok, detail = await asyncio.to_thread(
            spawn_detached_switcher,
            self.root,
            self.settings_path,
            self.cfg,
            target,
            service_name=self.cfg.get("service_name"),
            systemd_scope=self.cfg.get("systemd_scope", "user"),
            expected_activation=expected_activation,
            switch_token=switch_token,
        )
        if not ok:
            self._blocker = detail
            self._status = "staged"
            self._release_claim_pause()

    async def _check_service_owns_pid(self, now_mono, *, force=False):
        owns_fn = getattr(service, "service_owns_pid", None)
        if not callable(owns_fn):
            return True, None
        if (
            not force
            and self._last_pid_check_mono is not None
            and (now_mono - self._last_pid_check_mono) < 15.0
            and self._last_pid_owns is not None
        ):
            return self._last_pid_owns, self._last_pid_reason
        owns, reason = await asyncio.to_thread(
            owns_fn, os.getpid(), service_name=self.cfg.get("service_name"),
            systemd_scope=self.cfg.get("systemd_scope", "user"),
            root=self.root, settings=self.settings_path,
        )
        self._last_pid_check_mono = now_mono
        self._last_pid_owns = owns
        self._last_pid_reason = reason
        return owns, reason

    def _validate_switch_window(self, now_mono, *, state=None, pointers=None):
        if not self.cfg.get("enabled"):
            return False, "disabled"
        if not self.service_managed:
            return False, "unmanaged_runtime"
        if self.stop_event is not None and self.stop_event.is_set():
            return False, "stopping"
        if self._status != "switching" or not self.claim_paused.is_set() or not self._switch_token or not self._switch_target:
            return False, "window_closed"
        if self._claim_paused_at is None or (now_mono - self._claim_paused_at) >= CLAIM_PAUSE_SAFETY_SECONDS:
            return False, "safety_timeout"
        if pointers is None:
            try:
                pointers = _active_pointer(self.root)
            except (OSError, ValueError):
                return False, "missing_active_pointer"
        if not isinstance(pointers, dict) or not isinstance(pointers.get("active"), dict):
            return False, "missing_active_pointer"
        if "before_restart" in pointers:
            return False, "restart_in_progress"
        if self._switch_activation is not None:
            if pointers.get("activation") != self._switch_activation:
                return False, "activation_changed"
            running_act = self._serving.get("activation") if isinstance(self._serving, dict) else None
            if running_act is not None and running_act != self._switch_activation:
                return False, "activation_changed"
        if state is None:
            try:
                state = load_state(self.root)
            except (OSError, ValueError):
                return False, "state_unavailable"
        with self._lock:
            answer = self._latest_answer
        target_now, skip_now = evaluate_target(answer, self.running, pointers.get("active"), state)
        if target_now is None:
            return False, str(skip_now or "target_unavailable")
        if target_key(target_now["target_tag"], target_now["root_tree"]) != self._switch_target:
            return False, "target_superseded"
        blocker = host_idle_blocker(self.root, self.sessions, ignore_manage_lock=True)
        if blocker is not None:
            return False, blocker
        return True, None

    async def tick(self):
        """Run one coordinator step safely; returns without raising."""
        if self._finalize_pending and self._serving is not None:
            self._finalize_before_restart(self._serving)
        if not self.cfg.get("enabled"):
            if self._status != "probation_rollback_unavailable":
                self._status = "disabled"
            return
        if self.stop_event is not None and self.stop_event.is_set():
            self._release_claim_pause()
            return

        now_mono = self.clock()
        now_wall = self.wall_clock()
        if self.claim_paused.is_set():
            paused_age = now_mono - (now_mono if self._claim_paused_at is None else self._claim_paused_at)
            if paused_age >= CLAIM_PAUSE_SAFETY_SECONDS:
                self._release_claim_pause()
                self._blocker = "safety_timeout"
                self._status = "watching"
                return

        if self._stale_cleanup_pending and self._status != "switching":
            cleaned = await asyncio.to_thread(
                cleanup_stale_helpers,
                self.root,
                service_name=self.cfg.get("service_name"),
                force=True,
            )
            if cleaned:
                self._stale_cleanup_pending = False

        state = load_state(self.root)
        state = self._finish_stage_future(state, now_wall)
        state, in_probation = self._probation_tick(state, now_mono)
        if self.rollback_exit_requested or in_probation:
            self._release_claim_pause()
            return
        if (self._status == "probation_rollback_unavailable"
                and state.get("paused")
                and state.get("pause_reason") == "probation_rollback_unavailable"):
            self._release_claim_pause()
            return

        with self._lock:
            answer = self._latest_answer

        try:
            pointers = _active_pointer(self.root)
        except (OSError, ValueError):
            pointers = None
        active_pin = pointers.get("active") if isinstance(pointers, dict) else None
        before_in_pointers = isinstance(pointers, dict) and "before_restart" in pointers

        if self.claim_paused.is_set() and self._status == "switching":
            if before_in_pointers:
                return
            if not self._disarm_if_claimed_or_expired(now_mono):
                return
            target_now, skip_now = evaluate_target(answer, self.running, active_pin, state)
            if target_now is None or target_key(target_now["target_tag"], target_now["root_tree"]) != self._switch_target:
                self._release_claim_pause()
                if target_now is None:
                    self._blocker = None
                    self._status = skip_now
                    return
            else:
                return

        target, skip_reason = evaluate_target(answer, self.running, active_pin, state)
        if target is None:
            self._release_claim_pause()
            if not (skip_reason == "paused" and self._status == "probation_rollback_unavailable"):
                self._blocker = None
                self._status = skip_reason
            return

        tkey = target_key(target["target_tag"], target["root_tree"])
        if self.claim_paused.is_set() and self._claim_paused_target != tkey:
            self._release_claim_pause()

        state["last_target"] = {
            "tag": target["target_tag"],
            "root_tree": target["root_tree"],
            "epoch": target["legatus_epoch"],
            "required": target["required"],
        }

        staged = state.get("staged")
        is_staged = (
            isinstance(staged, dict)
            and staged.get("tag") == target["target_tag"]
            and staged.get("tree") == target["root_tree"]
            and staged.get("legatus_tree") == target["legatus_tree"]
        )
        if is_staged:
            dest = self.root / "release" / target["target_tag"]
            if not dest.is_dir():
                is_staged = False
                state["staged"] = None
                save_state(self.root, state)

        # Phase A: non-disruptive background fetch + pin verification + stage.
        if not is_staged:
            self._release_claim_pause()
            if self._stage_future is not None:
                self._status = "staging"
                return
            fb = state.get("fetch_backoff") or {}
            if fb.get("target") == tkey and now_wall < float(fb.get("next_attempt_at") or 0.0):
                self._status = f"backoff:{fb.get('last_error') or 'retry'}"
                return
            if self._last_prepare_mono is not None and (now_mono - self._last_prepare_mono) < 5.0:
                return
            self._last_prepare_mono = now_mono
            self._stage_target = dict(target)
            loop = asyncio.get_running_loop()
            self._stage_future = loop.run_in_executor(
                None, prepare_target, self.root, self.cfg, dict(target), dict(self.running)
            )
            self._status = "staging"
            return

        # Stop cleanly at staged when configured as stage_only or runtime is unmanaged/multi-service mismatch.
        if self.cfg["restart_mode"] == "stage_only":
            self._release_claim_pause()
            self._blocker = "stage_only"
            self._status = "staged"
            return
        if not self.service_managed:
            self._release_claim_pause()
            self._blocker = "unmanaged_runtime"
            self._status = "staged"
            return

        owns, own_reason = await self._check_service_owns_pid(now_mono)
        if not owns:
            self._release_claim_pause()
            self._blocker = own_reason
            self._status = "staged"
            return

        # Phase B: host-wide idle barrier -> claim_paused -> atomic recheck -> detached helper launch.
        if self.claim_paused.is_set():
            ready_to_spawn = self._disarm_if_claimed_or_expired(now_mono)
            if not ready_to_spawn:
                return
            owns, own_reason = await self._check_service_owns_pid(now_mono, force=True)
            if not owns:
                self._release_claim_pause()
                self._blocker = own_reason
                self._status = "staged"
                return
            blocker = host_idle_blocker(self.root, self.sessions)
            if blocker is not None:
                self._blocker = blocker
                self._status = f"waiting_idle:{blocker}"
                self._release_claim_pause()
                return
            await self._spawn_switcher(target, tkey, pointers)
            return

        # During quiet accumulation an idle claim(wait=2) long-poll is normal idle polling;
        # once claim_paused engages below, we drain any in-flight poll before spawning the helper.
        blocker = host_idle_blocker(self.root, self.sessions, allow_claim_in_flight=True)
        if blocker is not None:
            self._blocker = blocker
            self._idle_since_mono = None
            self._idle_target_key = None
            self._status = f"waiting_idle:{blocker}"
            return

        if self._idle_target_key != tkey or self._idle_since_mono is None:
            self._idle_target_key = tkey
            self._idle_since_mono = now_mono

        quiet_base = min(self.cfg["quiet_seconds"], 120) if target["required"] else self.cfg["quiet_seconds"]
        need = quiet_base + deterministic_jitter(self._host_id, target["target_tag"], self.cfg["jitter_seconds"])
        if (now_mono - self._idle_since_mono) < need:
            self._blocker = None
            self._status = "quiet_window"
            return

        owns, own_reason = await self._check_service_owns_pid(now_mono, force=True)
        if not owns:
            self._blocker = own_reason
            self._status = "staged"
            return

        # Engage claim_paused and wait on next tick for any in-flight poll to unwind before spawning helper.
        self.claim_paused.set()
        self._claim_paused_at = now_mono
        self._claim_paused_target = tkey
        if any(getattr(s, "_claim_in_flight", False) for s in self.sessions.values()):
            self._status = "draining_claim"
            return
        blocker = host_idle_blocker(self.root, self.sessions)
        if blocker is not None:
            self._blocker = blocker
            self._status = f"waiting_idle:{blocker}"
            self._release_claim_pause()
            return
        await self._spawn_switcher(target, tkey, pointers)

    def snapshot(self):
        now_mono = self.clock()
        quiet_rem = None
        if self._idle_since_mono is not None and self._status in ("quiet_window", "draining_claim"):
            target = (load_state(self.root) if os.path.lexists(state_path(self.root)) else {}).get("last_target") or {}
            quiet_base = min(self.cfg["quiet_seconds"], 120) if target.get("required") else self.cfg.get("quiet_seconds", 120)
            need = quiet_base + deterministic_jitter(self._host_id, target.get("tag") or "", self.cfg.get("jitter_seconds", 60))
            quiet_rem = max(0, int(round(need - (now_mono - self._idle_since_mono))))
        prob_rem = None
        if self._probation_started_mono is not None and self._status == "probation":
            prob_rem = max(0, int(round(self.cfg.get("probation_seconds", 180) - (now_mono - self._probation_started_mono))))
        switch_valid, switch_deny_reason = self._validate_switch_window(now_mono)
        return {
            "status": self._status,
            "blocker": self._blocker,
            "idle_remaining_seconds": quiet_rem,
            "probation_remaining_seconds": prob_rem,
            "service_managed": self.service_managed,
            "claim_paused": bool(self.claim_paused.is_set()),
            "switch_authorized": switch_valid,
            "switch_deny_reason": None if switch_valid else switch_deny_reason,
            "switch_token": self._switch_token if switch_valid else None,
            "switch_target": self._switch_target if switch_valid else None,
            "running_activation": self._serving.get("activation") if isinstance(self._serving, dict) else None,
            "idle_blocker": host_idle_blocker(self.root, self.sessions, ignore_manage_lock=True),
            **status_summary(self.root, self.cfg),
        }

    def close(self):
        self._release_claim_pause()
