"""Manage the single user service. Windows registration stays with the operator."""
import csv
import io
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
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


def restart():
    if sys.platform == "win32":
        name, _ = windows_name()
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
        path = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
        if execute(["launchctl", "print", domain + "/" + LABEL], check=False).returncode == 0:
            execute(["launchctl", "bootout", domain + "/" + LABEL], timeout=stop_timeout())
        execute(["launchctl", "bootstrap", domain, str(path)])
    elif sys.platform.startswith("linux"):
        execute(["systemctl", "--user", "restart", UNIT], timeout=stop_timeout())
    else:
        raise ValueError("unsupported per-user service platform")


def running(platform, result):
    if result.returncode or platform != "darwin":
        return result.returncode == 0
    # launchctl print also succeeds for stopped jobs. Inspect the job's own
    # state, ignoring the states of nested objects such as resource coalitions.
    depth = 0
    for line in result.stdout.splitlines():
        field = line.strip()
        if depth == 1 and field.startswith(b"state = "):
            return field == b"state = running"
        if field.endswith(b" = {"):
            depth += 1
        elif field == b"}":
            depth -= 1
    return False


def manage(action):
    root, settings = paths()
    platform = sys.platform
    python = Path(sys.executable)
    if action == "install":
        raw = settings_json(settings)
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
