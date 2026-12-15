"""Manage per-user services and restart operator-managed Linux system units."""
import csv
import io
import json
import ntpath
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time
from xml.etree import ElementTree as ET

from . import config
from .config import settings_json
from .connector import store


LABEL = "org.lyra.legatus"
UNIT = "lyra-legatus.service"
DESCRIPTION = "Lyra Legatus per-user host"
LINGER = "The user service stops at logout unless the host owner enables lingering (loginctl enable-linger)."
ROUTING_KEYS = {"LYRA_LEGATUS_CONFIG", "LYRA_LEGATUS_STATE_DIR", "LYRA_LINK_STATE_DIR"}


def paths():
    root = config.local_path(os.environ.get("LYRA_LEGATUS_STATE_DIR", "~/.local/share/lyra-legatus"))
    settings = config.local_path(os.environ.get("LYRA_LEGATUS_CONFIG", "~/.config/lyra-legatus/host.json"))
    return root, settings


def environment(raw):
    service = raw.get("service", {})
    env = service.get("env", {}) if isinstance(service, dict) else None
    if not isinstance(env, dict) or not all(isinstance(k, str) and k and "=" not in k and isinstance(v, str)
                                            and "\0" not in k + v for k, v in env.items()):
        raise ValueError("service.env requires environment variable names and string values")
    if any(k.upper() in ROUTING_KEYS for k in env):
        raise ValueError("service.env cannot redirect the configured Legatus or CLI state")
    return env


def configure_run(root, settings):
    os.environ["LYRA_LEGATUS_STATE_DIR"] = str(root)
    os.environ["LYRA_LEGATUS_CONFIG"] = str(settings)
    os.environ.update(environment(settings_json(settings)))
    os.umask(0o077)


def unit_quote(value):
    value = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return '"' + value.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + '"'


def definition(platform, argv, sid=None, *, drain_seconds=config.DEFAULT_DRAIN_SECONDS):
    stop_timeout = drain_seconds + 30
    if platform == "darwin":
        return plistlib.dumps({"Label": LABEL, "ProgramArguments": argv, "RunAtLoad": True,
                               "ExitTimeOut": stop_timeout,
                               "KeepAlive": {"SuccessfulExit": False}, "Umask": 0o077})
    if platform == "linux":
        line = " ".join(unit_quote(arg) for arg in argv)
        return (f"[Unit]\nDescription={DESCRIPTION}\n\n[Service]\nType=simple\nExecStart={line}\n"
                f"KillMode=mixed\nTimeoutStopSec={stop_timeout}\n"
                "Restart=on-failure\nRestartSec=5s\nUMask=0077\n\n[Install]\nWantedBy=default.target\n").encode()
    if platform != "win32" or not sid:
        raise ValueError("unsupported per-user service platform or missing user SID")
    task = ET.Element("Task", version="1.2", xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task")
    node = ET.SubElement
    node(node(task, "RegistrationInfo"), "Description").text = DESCRIPTION
    trigger = node(node(task, "Triggers"), "LogonTrigger")
    node(trigger, "Enabled").text = "true"
    node(trigger, "UserId").text = sid
    principal = node(node(task, "Principals"), "Principal", id="User")
    node(principal, "UserId").text = sid
    node(principal, "LogonType").text = "InteractiveToken"
    node(principal, "RunLevel").text = "LeastPrivilege"
    settings = node(task, "Settings")
    node(settings, "MultipleInstancesPolicy").text = "IgnoreNew"
    node(settings, "DisallowStartIfOnBatteries").text = "false"
    node(settings, "StopIfGoingOnBatteries").text = "false"
    node(settings, "ExecutionTimeLimit").text = "PT0S"
    restart = node(settings, "RestartOnFailure")
    node(restart, "Interval").text = "PT1M"
    node(restart, "Count").text = "999"
    command = node(node(task, "Actions", Context="User"), "Exec")
    node(command, "Command").text = argv[0]
    node(command, "Arguments").text = subprocess.list2cmdline(argv[1:])
    ET.indent(task)
    return ET.tostring(task, encoding="utf-8")


def execute(argv, *, check=True, timeout=30):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, check=check, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def windows_name():
    row = next(csv.reader(io.StringIO(execute(["whoami", "/user", "/fo", "csv", "/nh"]).stdout.decode(
        errors="replace"))), [])
    if not row or not re.fullmatch(r"S-1-[0-9-]+", row[-1]):
        raise ValueError("could not determine the current user's SID")
    return "Lyra-Legatus-" + row[-1], row[-1]


def stop_timeout():
    _, settings = paths()
    return config.drain_seconds(settings_json(settings) if settings.exists() else {}) + 30


def _valid_service_name(service_name):
    if service_name is None:
        return None
    if not isinstance(service_name, str) or not config._SERVICE_NAME_RE.fullmatch(service_name):
        raise ValueError("invalid service name")
    return service_name


def _system_restart_command(service_name):
    return ["systemctl", "restart", "--", _valid_service_name(service_name) or UNIT]


def systemd_warnings(cfg):
    """Check Linux upgrade prerequisites without running a restart or prompting."""
    if not sys.platform.startswith("linux"):
        return []
    system = cfg.get("systemd_scope", "user") == "system"
    restarting = cfg["restart_mode"] == "service"
    warnings = []
    if (system or restarting) and not shutil.which("systemd-run"):
        warnings.append("systemd-run unavailable; restarts degrade to staged")
    if not system:
        return warnings
    if not shutil.which("systemctl"):
        warnings.append("systemctl unavailable; cannot check or restart the system unit")
    elif restarting and os.geteuid() != 0:
        # List authorization for this exact command. Never run it or rely on a cached login.
        command = _system_restart_command(cfg.get("service_name"))
        try:
            result = execute(["sudo", "-n", "-k", "-l", "--", *command], check=False, timeout=10)
        except (OSError, subprocess.SubprocessError):
            warnings.append("non-interactive sudo policy check unavailable for system unit restart")
        else:
            if result.returncode:
                warnings.append("non-interactive sudo policy check failed for system unit restart")
    return warnings


def _split_windows_cmdline(text):
    """Parse a Windows command line following Win32 CommandLineToArgvW quoting rules."""
    if not isinstance(text, str) or not text:
        return []
    args = []
    buf = []
    in_arg = False
    in_quotes = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t" and not in_quotes:
            if in_arg:
                args.append("".join(buf))
                buf = []
                in_arg = False
            i += 1
            continue
        in_arg = True
        if ch == "\\":
            slashes = 0
            while i < n and text[i] == "\\":
                slashes += 1
                i += 1
            if i < n and text[i] == '"':
                buf.append("\\" * (slashes // 2))
                if slashes % 2 == 1:
                    buf.append('"')
                    i += 1
                continue
            buf.append("\\" * slashes)
            continue
        if ch == '"':
            if in_quotes and i + 1 < n and text[i + 1] == '"':
                buf.append('"')
                i += 2
            else:
                in_quotes = not in_quotes
                i += 1
            continue
        buf.append(ch)
        i += 1
    if in_arg:
        args.append("".join(buf))
    return args


def _norm_win_path(value):
    return ntpath.normpath(str(value)).casefold()


def _extract_service_paths(tokens):
    found = None
    i = 0
    while i < len(tokens):
        low = tokens[i].casefold()
        if low.startswith("--service-paths="):
            return None
        if low == "--service-paths":
            if i + 2 >= len(tokens):
                return None
            pair = (_norm_win_path(tokens[i + 1]), _norm_win_path(tokens[i + 2]))
            if found is not None and found != pair:
                return None
            found = pair
            i += 3
            continue
        i += 1
    return found


def windows_upgrade_task_xml(argv, sid, *, execution_limit_seconds=None):
    """Build a one-shot Scheduled Task XML descriptor for detached auto-upgrade."""
    if not sid or not re.fullmatch(r"S-1-[0-9-]+", sid):
        raise ValueError("valid Windows SID is required")
    limit = max(300, int(execution_limit_seconds)) if execution_limit_seconds is not None else max(300, 2 * stop_timeout() + 120)
    task = ET.Element("Task", version="1.2", xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task")
    node = ET.SubElement
    node(node(task, "RegistrationInfo"), "Description").text = "Lyra Legatus one-shot auto-upgrade helper"
    node(task, "Triggers")
    principal = node(node(task, "Principals"), "Principal", id="User")
    node(principal, "UserId").text = sid
    node(principal, "LogonType").text = "InteractiveToken"
    node(principal, "RunLevel").text = "LeastPrivilege"
    settings = node(task, "Settings")
    node(settings, "MultipleInstancesPolicy").text = "IgnoreNew"
    node(settings, "DisallowStartIfOnBatteries").text = "false"
    node(settings, "StopIfGoingOnBatteries").text = "false"
    node(settings, "ExecutionTimeLimit").text = f"PT{limit}S"
    command = node(node(task, "Actions", Context="User"), "Exec")
    node(command, "Command").text = argv[0]
    node(command, "Arguments").text = subprocess.list2cmdline(argv[1:])
    ET.indent(task)
    return ET.tostring(task, encoding="utf-8")


def _launchctl_fields(stdout):
    # Inspect only the job's own top-level properties (depth == 1), ignoring nested resource coalitions.
    fields = {}
    depth = 0
    for line in stdout.splitlines():
        field = line.strip()
        if depth == 1 and b" = " in field:
            key, val = field.split(b" = ", 1)
            fields[key] = val
        if field.endswith(b" = {"):
            depth += 1
        elif field == b"}":
            depth -= 1
    return fields


def service_owns_pid(pid=None, *, service_name=None, systemd_scope="user", root=None, settings=None):
    """Return (True, target_name) iff the targeted OS service owns this host process."""
    target_pid = os.getpid() if pid is None else int(pid)
    if target_pid <= 0:
        return False, "invalid_pid"
    custom = _valid_service_name(service_name)
    if sys.platform.startswith("linux"):
        unit = custom or UNIT
        system = config.validate_systemd_scope(systemd_scope) == "system"
        cmd = ["systemctl", "show", "--property=ActiveState,MainPID", "--", unit] if system else [
            "systemctl", "--user", "show", "--property=ActiveState,MainPID", unit]
        try:
            result = execute(cmd, check=False, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False, "systemctl_unavailable"
        if result.returncode:
            return False, "service_inactive"
        props = {}
        for line in result.stdout.decode("utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k.strip()] = v.strip()
        pid_raw = props.get("MainPID", "")
        if props.get("ActiveState") != "active" or pid_raw != str(target_pid):
            return False, "service_pid_mismatch"
        return True, unit
    if sys.platform == "darwin":
        label = custom or LABEL
        domain = f"gui/{os.getuid()}"
        result = execute(["launchctl", "print", domain + "/" + label], check=False, timeout=10)
        if result.returncode:
            return False, "service_inactive"
        fields = _launchctl_fields(result.stdout)
        if fields.get(b"state") != b"running" or fields.get(b"pid") != str(target_pid).encode("ascii"):
            return False, "service_pid_mismatch"
        return True, label
    if sys.platform == "win32":
        _, sid = windows_name()
        name = custom or f"Lyra-Legatus-{sid}"
        if root is None or settings is None:
            def_root, def_settings = paths()
            root = root or def_root
            settings = settings or def_settings
        task_q = (
            f"$ErrorActionPreference='Stop'; "
            f"$t=Get-ScheduledTask -TaskPath '\\' -TaskName '{name}'; "
            f"$a=$t.Actions | Select-Object -First 1; "
            f"$p=Get-CimInstance Win32_Process -Filter \"ProcessId={target_pid}\"; "
            f"$o=Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid; "
            f"$svc=Get-CimInstance Win32_Service -Filter \"Name='Schedule'\"; "
            f"$pp=if ($p.ParentProcessId) {{ Get-CimInstance Win32_Process -Filter \"ProcessId=$($p.ParentProcessId)\" }} else {{ $null }}; "
            f"@{{state=$t.State.ToString(); user_id=[string]$t.Principal.UserId; "
            f"task_exe=[string]$a.Execute; task_args=[string]$a.Arguments; "
            f"proc_cmd=[string]$p.CommandLine; owner_sid=[string]$o.Sid; "
            f"sched_pid=[int]$svc.ProcessId; parent_pid=[int]$p.ParentProcessId; "
            f"parent_name=if ($pp) {{ [string]$pp.Name }} else {{ '' }}; "
            f"grandparent_pid=if ($pp) {{ [int]$pp.ParentProcessId }} else {{ 0 }} }} | "
            f"ConvertTo-Json -Compress"
        )
        result = execute(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", task_q],
                         check=False, timeout=15)
        if result.returncode:
            return False, "service_inactive"
        try:
            info = json.loads(result.stdout.decode("utf-8", errors="replace").strip() or "{}")
        except ValueError:
            return False, "service_inactive"
        if not isinstance(info, dict) or info.get("state") != "Running":
            return False, "service_inactive"
        user_id = str(info.get("user_id") or "").strip()
        if not user_id or (user_id.upper().startswith("S-1-") and user_id != sid):
            return False, "service_pid_mismatch"
        if str(info.get("owner_sid") or "").strip() != sid:
            return False, "service_pid_mismatch"
        sched_pid = info.get("sched_pid")
        parent_pid = info.get("parent_pid")
        grandparent_pid = info.get("grandparent_pid")
        parent_name = str(info.get("parent_name") or "").strip().casefold()
        if any(type(v) is not int for v in (sched_pid, parent_pid, grandparent_pid)) or sched_pid <= 0:
            return False, "service_pid_mismatch"
        parent_ok = parent_pid == sched_pid or (
            grandparent_pid == sched_pid
            and bool(re.fullmatch(r"(?:py|pyw|python|pythonw)(?:[0-9.]*)(?:\.exe)?", parent_name))
        )
        if not parent_ok:
            return False, "service_pid_mismatch"
        expected_paths = (_norm_win_path(root), _norm_win_path(settings))
        expected_script = _norm_win_path(ntpath.join(str(root), "legatus.py"))
        task_exe = str(info.get("task_exe") or "").strip()
        task_tokens = _split_windows_cmdline(str(info.get("task_args") or ""))
        if (not task_exe
                or "run" not in task_tokens
                or expected_script not in [_norm_win_path(tok) for tok in task_tokens]
                or _extract_service_paths(task_tokens) != expected_paths):
            return False, "service_path_mismatch"
        proc_tokens = _split_windows_cmdline(str(info.get("proc_cmd") or ""))
        if (not proc_tokens
                or "run" not in proc_tokens
                or expected_script not in [_norm_win_path(tok) for tok in proc_tokens]
                or _extract_service_paths(proc_tokens) != expected_paths):
            return False, "service_pid_mismatch"
        return True, name
    return False, "unsupported_platform"


_DARWIN_POLL_SECONDS = 0.2
_DARWIN_BOOTSTRAP_RETRY_CAP = 15.0
_DARWIN_PRINT_TIMEOUT = 10.0
_DARWIN_BOOTSTRAP_TIMEOUT = 30.0
_DARWIN_TRANSIENT_BOOTOUT_RCS = (36, 37)
_DARWIN_TRANSIENT_BOOTOUT_HINTS = (b"operation already in progress", b"operation now in progress")
_DARWIN_TRANSIENT_RCS = (37, 5)
_DARWIN_TRANSIENT_HINTS = (b"operation already in progress", b"input/output error")


def _as_bytes(value):
    if value is None:
        return b""
    return value if isinstance(value, (bytes, bytearray)) else str(value).encode("utf-8", errors="replace")


def _is_darwin_transient_bootout(returncode, stdout=b"", stderr=b""):
    if returncode in _DARWIN_TRANSIENT_BOOTOUT_RCS:
        return True
    detail = (_as_bytes(stderr) + b"\n" + _as_bytes(stdout)).lower()
    return any(hint in detail for hint in _DARWIN_TRANSIENT_BOOTOUT_HINTS)


def _is_darwin_transient_bootstrap(returncode, stdout=b"", stderr=b""):
    if returncode in _DARWIN_TRANSIENT_RCS:
        return True
    detail = (_as_bytes(stderr) + b"\n" + _as_bytes(stdout)).lower()
    return any(hint in detail for hint in _DARWIN_TRANSIENT_HINTS)


def _darwin_bootout_wait_and_bootstrap(domain, label, plist, *, timeout,
                                       execute_fn=None, sleep_fn=None,
                                       monotonic_fn=None, before_bootstrap=None):
    """Unload an existing launchd job, wait until launchd drops it, then bootstrap."""
    run = execute if execute_fn is None else execute_fn
    pause = time.sleep if sleep_fn is None else sleep_fn
    now = time.monotonic if monotonic_fn is None else monotonic_fn
    timeout = max(0.0, float(timeout))
    deadline = now() + timeout
    target = domain + "/" + label
    inspect = ["launchctl", "print", target]
    bootout_cmd = ["launchctl", "bootout", target]
    boot_cmd = ["launchctl", "bootstrap", domain, str(plist)]

    rem = deadline - now()
    if rem <= 0:
        raise TimeoutError(f"launchd service {target} exceeded {timeout:g}s deadline")
    if run(inspect, check=False, timeout=min(_DARWIN_PRINT_TIMEOUT, rem)).returncode == 0:
        rem = deadline - now()
        if rem <= 0:
            raise TimeoutError(f"launchd service {target} did not finish unloading within {timeout:g}s")
        bootout_err = None
        try:
            bootout = run(bootout_cmd, check=False, timeout=rem)
        except subprocess.CalledProcessError as exc:
            bootout_err = exc
        else:
            if bootout.returncode != 0:
                bootout_err = subprocess.CalledProcessError(
                    bootout.returncode, bootout_cmd, output=bootout.stdout, stderr=bootout.stderr
                )
        bootout_permanent = bootout_err is not None and not _is_darwin_transient_bootout(
            bootout_err.returncode, bootout_err.output, bootout_err.stderr
        )
        while True:
            rem = deadline - now()
            if rem <= 0:
                if bootout_permanent:
                    raise bootout_err
                raise TimeoutError(f"launchd service {target} did not finish unloading within {timeout:g}s")
            if run(inspect, check=False, timeout=min(_DARWIN_PRINT_TIMEOUT, rem)).returncode != 0:
                break
            if bootout_permanent:
                raise bootout_err
            rem = deadline - now()
            if rem <= 0:
                raise TimeoutError(f"launchd service {target} did not finish unloading within {timeout:g}s")
            pause(min(_DARWIN_POLL_SECONDS, rem))

    if deadline - now() <= 0:
        raise TimeoutError(f"launchd service {target} exceeded {timeout:g}s deadline")
    if before_bootstrap is not None:
        before_bootstrap()
    if deadline - now() <= 0:
        raise TimeoutError(f"launchd service {target} exceeded {timeout:g}s deadline")

    retry_deadline = min(deadline, now() + _DARWIN_BOOTSTRAP_RETRY_CAP)
    delay = _DARWIN_POLL_SECONDS
    last_exc = None
    while True:
        attempt_limit = deadline if last_exc is None else retry_deadline
        rem = attempt_limit - now()
        if rem <= 0:
            if last_exc is not None:
                raise last_exc
            raise TimeoutError(f"launchd service {target} exceeded {timeout:g}s deadline")
        try:
            boot = run(boot_cmd, check=False, timeout=min(_DARWIN_BOOTSTRAP_TIMEOUT, rem))
        except subprocess.CalledProcessError as exc:
            if not _is_darwin_transient_bootstrap(exc.returncode, exc.output, exc.stderr):
                raise
            last_exc = exc
        else:
            if boot.returncode == 0:
                return boot
            last_exc = subprocess.CalledProcessError(
                boot.returncode, boot_cmd, output=boot.stdout, stderr=boot.stderr
            )
            if not _is_darwin_transient_bootstrap(boot.returncode, boot.stdout, boot.stderr):
                raise last_exc
        rem = retry_deadline - now()
        if rem <= 0:
            raise last_exc
        pause(min(delay, rem))
        delay = min(0.5, delay + 0.1)
        while True:
            rem = retry_deadline - now()
            if rem <= 0:
                raise last_exc
            if run(inspect, check=False, timeout=min(_DARWIN_PRINT_TIMEOUT, rem)).returncode != 0:
                break
            rem = retry_deadline - now()
            if rem <= 0:
                raise last_exc
            pause(min(_DARWIN_POLL_SECONDS, rem))
        if retry_deadline - now() <= 0:
            raise last_exc


def restart(*, service_name=None, systemd_scope="user"):
    custom = _valid_service_name(service_name)
    if sys.platform == "win32":
        name = custom or windows_name()[0]
        from . import host
        root, _ = paths()
        task = f"Get-ScheduledTask -TaskPath '\\' -TaskName '{name}'"
        shell = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
        state = execute(shell + [f"$ErrorActionPreference='Stop'; ({task}).State.ToString()"]).stdout.strip()
        if state == b"Running":
            if not host.request(root, "stop").get("ok"):
                raise ValueError("running Legatus host did not accept the stop request")
            execute(shell + [f"$ErrorActionPreference='Stop'; while (({task}).State -eq 'Running') "
                             "{ Start-Sleep -Milliseconds 200 }"], timeout=stop_timeout())
        execute(shell + [f"$ErrorActionPreference='Stop'; Start-ScheduledTask -TaskPath '\\' -TaskName '{name}'"])
    elif sys.platform == "darwin":
        domain = f"gui/{os.getuid()}"
        label = custom or LABEL
        path = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        _darwin_bootout_wait_and_bootstrap(domain, label, path, timeout=stop_timeout())
    elif sys.platform.startswith("linux"):
        unit = custom or UNIT
        if config.validate_systemd_scope(systemd_scope) == "system":
            command = _system_restart_command(unit)
            if os.geteuid() != 0:
                command = ["sudo", "-n", *command]
            result = execute(command, check=False, timeout=stop_timeout())
            if result.returncode:
                raise ValueError(f"system unit restart failed for {unit} (exit {result.returncode})")
        else:
            execute(["systemctl", "--user", "restart", unit], timeout=stop_timeout())
    else:
        raise ValueError("unsupported per-user service platform")


def running(platform, result):
    if result.returncode or platform != "darwin":
        return result.returncode == 0
    return _launchctl_fields(result.stdout).get(b"state") == b"running"


def manage(action, *, systemd_scope="user", service_name=None):
    root, settings = paths()
    platform = sys.platform
    python = Path(sys.executable)
    if platform.startswith("linux"):
        raw = settings_json(settings) if settings.exists() else {}
        cfg = config.auto_upgrade_config(raw)
        if config.validate_systemd_scope(systemd_scope) == "system" or cfg["systemd_scope"] == "system":
            if action != "status":
                raise ValueError("system units are operator-managed; install and uninstall are unavailable")
            unit = _valid_service_name(service_name if service_name is not None else cfg["service_name"]) or UNIT
            result = execute(["systemctl", "is-active", "--", unit], check=False)
            print("inactive or unavailable" if result.returncode else "running")
            return int(result.returncode != 0)
    if action == "install":
        if not platform.startswith("linux"):
            raw = settings_json(settings)
        elif not settings.exists():
            raise ValueError("host.json is required to install the user service")
        environment(raw)
        seconds = config.drain_seconds(raw)
        if not (root / "legatus.py").is_file():
            raise ValueError("install a verified Legatus release before installing the service")
    if platform == "win32":
        name, sid = windows_name()
        if action == "status":
            result = execute(["schtasks.exe", "/Query", "/TN", name, "/FO", "LIST"], check=False)
            print((result.stdout or result.stderr).decode("oem", errors="replace").strip())
            return int(result.returncode != 0)
        if action == "uninstall":
            print(f'schtasks.exe /Delete /TN "{name}" /F')
            return 0
        python = python.with_name("pythonw.exe")
        if not python.is_file():
            raise ValueError("pythonw.exe is required to run the log-on task without a console")
    argv = [str(python), "-B", str(root / "legatus.py"), "run",
            "--service-paths", str(root), str(settings)]
    if platform == "win32":
        print(definition(platform, argv, sid, drain_seconds=seconds).decode())
        print(f'Save the XML as legatus.xml and register it with schtasks.exe /Create /TN "{name}" /XML legatus.xml',
              file=sys.stderr)
        return 0
    if platform == "darwin":
        path = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
        domain = f"gui/{os.getuid()}"
        inspect = ["launchctl", "print", domain + "/" + LABEL]
    elif platform.startswith("linux"):
        platform = "linux"
        path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user" / UNIT
        inspect = ["systemctl", "--user", "is-active", UNIT]
    else:
        raise ValueError("unsupported per-user service platform")
    if action == "status":
        result = execute(inspect, check=False)
        if running(platform, result):
            print("running")
            return 0
        print("stopped" if platform == "darwin" and result.returncode == 0 else "inactive or unavailable")
        return 1
    if path.is_symlink():
        raise ValueError("service definition path is a symbolic link")
    if path.exists():
        existing = path.read_bytes()
        if platform == "darwin":
            try:
                managed = plistlib.loads(existing).get("Label") == LABEL
            except (plistlib.InvalidFileException, ValueError, AttributeError):
                managed = False
        else:
            managed = f"Description={DESCRIPTION}".encode() in existing.splitlines()
        if not managed:
            raise ValueError("another service definition occupies the target path")
    if action == "uninstall":
        if path.exists():
            if platform == "darwin":
                if execute(inspect, check=False).returncode == 0:
                    execute(["launchctl", "bootout", domain + "/" + LABEL], timeout=stop_timeout())
            else:
                execute(["systemctl", "--user", "disable", "--now", UNIT], timeout=stop_timeout())
            path.unlink()
            if platform == "linux":
                execute(["systemctl", "--user", "daemon-reload"])
        return 0
    content = definition(platform, argv, drain_seconds=seconds)
    changed = not path.exists() or path.read_bytes() != content
    if changed:
        store.atomic_write_bytes(path, content)
    if platform == "linux":
        print(LINGER)
        execute(["systemctl", "--user", "daemon-reload"])
        execute(["systemctl", "--user", "enable", UNIT])
    if changed or not running(platform, execute(inspect, check=False)):
        restart()
    return 0
