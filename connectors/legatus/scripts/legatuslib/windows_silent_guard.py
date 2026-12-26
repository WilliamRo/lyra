"""Windows silent-job console-flash regression guard (static XML/source audit + runtime monitor)."""
import ast
import ctypes
from dataclasses import dataclass
import json
import ntpath
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import threading
import time
from xml.etree import ElementTree as ET

from . import service


CREATE_NO_WINDOW_FLAG = 0x08000000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_COMMAND_LINE_INFORMATION = 60
STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
STATUS_BUFFER_TOO_SMALL = 0xC0000023
STATUS_BUFFER_OVERFLOW = 0x80000005

# Win32 SetWinEventHook / accessibility event constants.
EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_SHOW = 0x8002
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
CHILDID_SELF = 0

EVENT_NAMES = {
    EVENT_SYSTEM_FOREGROUND: "EVENT_SYSTEM_FOREGROUND",
    EVENT_OBJECT_SHOW: "EVENT_OBJECT_SHOW",
}

CONSOLE_WINDOW_CLASSES = frozenset({
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
})
_CONSOLE_WINDOW_CLASSES_LOWER = frozenset(name.casefold() for name in CONSOLE_WINDOW_CLASSES)

CONSOLE_HOST_PROCESSES = frozenset({
    "conhost.exe",
    "openconsole.exe",
})

TERMINAL_HOST_PROCESSES = frozenset({
    "windowsterminal.exe",
    "openconsole.exe",
    "conhost.exe",
})

INTERACTIVE_LOGON_TYPES = frozenset({
    "interactivetoken",
    "interactivetokenorpassword",
    # Task Scheduler Group logon (TASK_LOGON_GROUP) runs in logged-on group members' interactive sessions.
    "group",
})

NON_INTERACTIVE_LOGON_TYPES = frozenset({
    "s4u",
    "password",
    "serviceaccount",
})

_LOGON_CANONICAL = {
    "interactivetoken": "InteractiveToken",
    "interactivetokenorpassword": "InteractiveTokenOrPassword",
    "s4u": "S4U",
    "password": "Password",
    "serviceaccount": "ServiceAccount",
    "group": "Group",
    "none": "None",
}

POWERSHELL_BINARIES = frozenset({
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
})

WINDOWLESS_BINARIES = frozenset({
    "pythonw",
    "pythonw.exe",
    "pythonw3",
    "pythonw3.exe",
    "pyw",
    "pyw.exe",
    "wscript",
    "wscript.exe",
})

CONSOLE_BINARIES = frozenset({
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "cmd",
    "cmd.exe",
    "python",
    "python.exe",
    "python3",
    "python3.exe",
    "py",
    "py.exe",
    "cscript",
    "cscript.exe",
    "bash",
    "bash.exe",
    "sh",
    "sh.exe",
    "wsl",
    "wsl.exe",
    "wt",
    "wt.exe",
    "conhost",
    "conhost.exe",
    "openconsole",
    "openconsole.exe",
    "node",
    "node.exe",
    "git",
    "git.exe",
    "schtasks",
    "schtasks.exe",
    "robocopy",
    "robocopy.exe",
    "xcopy",
    "xcopy.exe",
    "curl",
    "curl.exe",
    "%comspec%",
})

_PYTHON_VERSIONED_RE = re.compile(r"^python\d+(?:\.\d+)*(?:\.exe)?$", re.ASCII)
_PYTHONW_VERSIONED_RE = re.compile(r"^pythonw\d+(?:\.\d+)*(?:\.exe)?$", re.ASCII)
_PS_WINDOWSTYLE_FLAG_RE = re.compile(r"^-{1,2}(?:w|wi|win|wind|windo|window|windows|windowst|windowsty|windowstyl|windowstyle)$", re.ASCII)
_PS_WINDOWSTYLE_INLINE_RE = re.compile(
    r"^-{1,2}(?:w|wi|win|wind|windo|window|windows|windowst|windowsty|windowstyl|windowstyle)[:=](.+)$",
    re.ASCII,
)
_PS_HIDDEN_VALUE_RE = re.compile(r"^(?:h|hi|hid|hidd|hidde|hidden|1)$", re.ASCII)
_PS_WINDOWSTYLE_TEXT_RE = re.compile(
    r"(?i)(?:^|\s)-{1,2}(?:w|win|window|windowstyle)(?:\s+|[:=])(?:h|hid|hidden|1)(?:\s|$)"
)


def _basename_lower(command):
    if not isinstance(command, str):
        return ""
    cleaned = command.strip().strip('"').strip("'")
    if not cleaned:
        return ""
    return ntpath.basename(cleaned.replace("/", "\\")).casefold()


def classify_binary(command):
    """Classify a Windows command executable as windowless, console, or unknown."""
    base = _basename_lower(command)
    if not base:
        return "unknown", ""
    if base in WINDOWLESS_BINARIES or _PYTHONW_VERSIONED_RE.fullmatch(base):
        return "windowless", base
    if base in CONSOLE_BINARIES or _PYTHON_VERSIONED_RE.fullmatch(base) or base.endswith((".bat", ".cmd")):
        return "console", base
    return "unknown", base


def is_powershell_binary(command):
    return _basename_lower(command) in POWERSHELL_BINARIES


def has_powershell_windowstyle_hidden(arguments):
    """Detect PowerShell `-WindowStyle Hidden` / `-w hidden` / `-w 1` flags."""
    if isinstance(arguments, str):
        tokens = service._split_windows_cmdline(arguments)
        raw_match = bool(_PS_WINDOWSTYLE_TEXT_RE.search(arguments))
    elif isinstance(arguments, (list, tuple)):
        tokens = [str(tok) for tok in arguments]
        raw_match = False
    else:
        return False
    for idx, tok in enumerate(tokens):
        low = tok.strip().casefold()
        inline = _PS_WINDOWSTYLE_INLINE_RE.fullmatch(low)
        if inline:
            val = inline.group(1).strip().strip('"').strip("'")
            if _PS_HIDDEN_VALUE_RE.fullmatch(val):
                return True
            continue
        if _PS_WINDOWSTYLE_FLAG_RE.fullmatch(low) and idx + 1 < len(tokens):
            nxt = tokens[idx + 1].strip().strip('"').strip("'").casefold()
            if _PS_HIDDEN_VALUE_RE.fullmatch(nxt):
                return True
    return raw_match


def normalize_logon_type(value, *, has_group_id=False):
    if value is None or not str(value).strip():
        return "Group" if has_group_id else "InteractiveToken"
    low = str(value).strip().casefold()
    return _LOGON_CANONICAL.get(low, str(value).strip())


def _finding(code, severity, message, **extra):
    out = {"code": code, "severity": severity, "message": message}
    for k, v in extra.items():
        if v is not None:
            out[k] = v
    return out


def _audit_action(command, arguments, *, logon_type, hidden_checkbox=False, creationflags=None, action_index=0):
    kind, base = classify_binary(command)
    ps_hidden = is_powershell_binary(command) and has_powershell_windowstyle_hidden(arguments)
    logon_canon = normalize_logon_type(logon_type)
    logon_low = logon_canon.casefold()
    interactive = logon_low in INTERACTIVE_LOGON_TYPES
    non_interactive = logon_low in NON_INTERACTIVE_LOGON_TYPES
    findings = []
    suppression = None

    if creationflags is not None:
        if type(creationflags) is not int or creationflags < 0:
            raise ValueError("creationflags must be a non-negative integer")
        if creationflags & CREATE_NO_WINDOW_FLAG:
            suppression = "create_no_window"
            if ps_hidden:
                findings.append(_finding(
                    "redundant_windowstyle_hidden_with_create_no_window",
                    "info",
                    "CREATE_NO_WINDOW already prevents console creation; -WindowStyle Hidden is unnecessary.",
                    action_index=action_index,
                    binary=base,
                ))
        elif kind == "windowless":
            suppression = "windowless_binary"
        elif kind == "console":
            if ps_hidden:
                findings.append(_finding(
                    "interactive_powershell_windowstyle_hidden",
                    "error",
                    "powershell.exe -WindowStyle Hidden without CREATE_NO_WINDOW allocates and flashes a visible console before hiding it.",
                    action_index=action_index,
                    binary=base,
                    remediation="Pass creationflags=subprocess.CREATE_NO_WINDOW (0x08000000) or use a windowless launcher / S4U scheduled task.",
                ))
            findings.append(_finding(
                "missing_create_no_window",
                "error",
                f"Direct spawn of console binary '{base}' without CREATE_NO_WINDOW flashes a console in interactive Windows sessions.",
                action_index=action_index,
                binary=base,
                remediation="Pass creationflags=subprocess.CREATE_NO_WINDOW (0x08000000).",
            ))
        else:
            findings.append(_finding(
                "unknown_subsystem_without_create_no_window",
                "warning",
                f"Direct spawn of '{base or command}' without CREATE_NO_WINDOW cannot be statically guaranteed console-free.",
                action_index=action_index,
                binary=base,
            ))
        return {
            "action_index": action_index,
            "binary": base,
            "binary_kind": kind,
            "logon_type": logon_canon,
            "creationflags": creationflags,
            "powershell_windowstyle_hidden": ps_hidden,
            "task_hidden_checkbox": bool(hidden_checkbox),
            "suppression_mechanism": suppression,
            "safe": not any(f["severity"] == "error" for f in findings),
        }, findings

    # Scheduled task / command-definition context (Task Scheduler cannot pass CREATE_NO_WINDOW).
    if non_interactive:
        suppression = "s4u_logon" if logon_low == "s4u" else "non_interactive_logon"
        if ps_hidden:
            findings.append(_finding(
                "redundant_windowstyle_hidden_under_s4u",
                "info",
                f"LogonType={logon_canon} already runs non-interactively without a desktop console; -WindowStyle Hidden is redundant.",
                action_index=action_index,
                binary=base,
            ))
    elif interactive:
        if kind == "windowless":
            suppression = "windowless_binary"
            if hidden_checkbox:
                findings.append(_finding(
                    "hidden_checkbox_ui_only",
                    "info",
                    "Settings/Hidden=true hides the task in Task Scheduler UI only; console silence here comes from the windowless binary.",
                    action_index=action_index,
                    binary=base,
                ))
        elif kind == "console":
            if ps_hidden:
                findings.append(_finding(
                    "interactive_powershell_windowstyle_hidden",
                    "error",
                    "InteractiveToken with powershell.exe -WindowStyle Hidden flashes a console window before PowerShell hides it.",
                    action_index=action_index,
                    binary=base,
                    logon_type=logon_canon,
                    hidden_checkbox_ineffective=bool(hidden_checkbox),
                    remediation="Switch Principal/LogonType to S4U (non-interactive) or launch via pythonw.exe with CREATE_NO_WINDOW.",
                ))
            findings.append(_finding(
                "interactive_console_binary",
                "error",
                f"Interactive logon ({logon_canon}) launching console binary '{base}' allocates a visible console window.",
                action_index=action_index,
                binary=base,
                logon_type=logon_canon,
                hidden_checkbox_ineffective=bool(hidden_checkbox),
                remediation="Use Principal/LogonType=S4U for non-interactive jobs, or use pythonw.exe / wscript.exe.",
            ))
            if hidden_checkbox:
                findings.append(_finding(
                    "hidden_checkbox_ineffective",
                    "warning",
                    "Settings/Hidden=true only hides the task in Task Scheduler UI; it does NOT suppress console creation under InteractiveToken.",
                    action_index=action_index,
                    binary=base,
                    logon_type=logon_canon,
                ))
        else:
            findings.append(_finding(
                "interactive_unknown_subsystem",
                "warning",
                f"Interactive logon ({logon_canon}) launches '{base or command}' whose PE subsystem is unknown statically; verify at runtime.",
                action_index=action_index,
                binary=base,
                logon_type=logon_canon,
            ))
    else:
        findings.append(_finding(
            "unknown_logon_type",
            "warning",
            f"Unrecognized Task Scheduler LogonType '{logon_canon}'; verify console behavior at runtime.",
            action_index=action_index,
            binary=base,
            logon_type=logon_canon,
        ))

    return {
        "action_index": action_index,
        "binary": base,
        "binary_kind": kind,
        "logon_type": logon_canon,
        "powershell_windowstyle_hidden": ps_hidden,
        "task_hidden_checkbox": bool(hidden_checkbox),
        "suppression_mechanism": suppression,
        "safe": not any(f["severity"] == "error" for f in findings),
    }, findings


def audit_command(argv, *, logon_type="InteractiveToken", creationflags=None, hidden_checkbox=False):
    """Audit a single command definition (argv list or Windows command-line string)."""
    if isinstance(argv, str):
        tokens = service._split_windows_cmdline(argv)
    elif isinstance(argv, (list, tuple)) and all(isinstance(a, str) for a in argv):
        tokens = list(argv)
    else:
        raise ValueError("argv must be a command string or list of strings")
    if not tokens or not tokens[0].strip():
        raise ValueError("command argv must be nonempty")
    action_summary, findings = _audit_action(
        tokens[0],
        tokens[1:],
        logon_type=logon_type,
        hidden_checkbox=hidden_checkbox,
        creationflags=creationflags,
        action_index=0,
    )
    return {
        "mode": "command",
        "ok": not any(f["severity"] == "error" for f in findings),
        "action": action_summary,
        "findings": findings,
    }


def _decode_xml_payload(xml_input):
    if isinstance(xml_input, str):
        return xml_input
    if isinstance(xml_input, (bytes, bytearray)):
        raw = bytes(xml_input)
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16")
        if raw.startswith(b"\xef\xbb\xbf"):
            return raw.decode("utf-8-sig")
        if b"\x00" in raw[:64]:
            try:
                return raw.decode("utf-16")
            except UnicodeDecodeError:
                pass
        return raw.decode("utf-8", errors="replace")
    raise TypeError("xml_input must be str or bytes")


def _local_tag(tag):
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _child_text(elem, name):
    for child in elem:
        if _local_tag(child.tag) == name:
            return (child.text or "").strip()
    return None


def audit_task_xml(xml_input, *, source=None):
    """Audit Windows Task Scheduler XML for interactive console-flash hazards."""
    text = _decode_xml_payload(xml_input).strip()
    if not text:
        return {
            "mode": "xml",
            "ok": False,
            "source": source,
            "task_hidden_checkbox": False,
            "principals": [],
            "actions": [],
            "findings": [_finding("empty_xml", "error", "Task Scheduler XML input is empty.")],
        }
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return {
            "mode": "xml",
            "ok": False,
            "source": source,
            "task_hidden_checkbox": False,
            "principals": [],
            "actions": [],
            "findings": [_finding("invalid_xml", "error", f"Malformed Task Scheduler XML: {exc}")],
        }

    hidden_checkbox = False
    settings_el = next((el for el in root if _local_tag(el.tag) == "Settings"), None)
    if settings_el is not None:
        hidden_raw = _child_text(settings_el, "Hidden")
        hidden_checkbox = (hidden_raw or "").casefold() == "true"

    principals = []
    principal_by_id = {}
    principals_el = next((el for el in root if _local_tag(el.tag) == "Principals"), None)
    if principals_el is not None:
        for p_el in principals_el:
            if _local_tag(p_el.tag) != "Principal":
                continue
            pid = (p_el.attrib.get("id") or "").strip()
            user_id = _child_text(p_el, "UserId")
            group_id = _child_text(p_el, "GroupId")
            raw_logon = _child_text(p_el, "LogonType")
            logon_type = normalize_logon_type(raw_logon, has_group_id=bool(group_id and not user_id))
            run_level = _child_text(p_el, "RunLevel")
            info = {
                "id": pid or None,
                "logon_type": logon_type,
                "explicit_logon_type": raw_logon is not None,
                "run_level": run_level,
                "has_user_id": bool(user_id),
                "has_group_id": bool(group_id),
            }
            principals.append(info)
            if pid:
                principal_by_id[pid] = info

    default_principal = principals[0] if principals else {"id": None, "logon_type": "InteractiveToken"}
    action_summaries = []
    findings = []
    action_idx = 0

    for actions_el in root:
        if _local_tag(actions_el.tag) != "Actions":
            continue
        ctx = (actions_el.attrib.get("Context") or "").strip()
        principal = principal_by_id.get(ctx, default_principal)
        for child in actions_el:
            if _local_tag(child.tag) != "Exec":
                continue
            cmd = _child_text(child, "Command") or ""
            args = _child_text(child, "Arguments") or ""
            if not cmd:
                findings.append(_finding(
                    "empty_exec_command",
                    "error",
                    "Task Scheduler <Exec> action has an empty <Command> element.",
                    action_index=action_idx,
                ))
                action_idx += 1
                continue
            summary, act_findings = _audit_action(
                cmd,
                args,
                logon_type=principal["logon_type"],
                hidden_checkbox=hidden_checkbox,
                creationflags=None,
                action_index=action_idx,
            )
            summary["principal_id"] = principal.get("id")
            action_summaries.append(summary)
            findings.extend(act_findings)
            action_idx += 1

    if action_idx == 0:
        findings.append(_finding("no_exec_actions", "warning", "Task Scheduler XML contains no <Exec> actions."))

    return {
        "mode": "xml",
        "ok": not any(f["severity"] == "error" for f in findings),
        "source": source,
        "task_hidden_checkbox": hidden_checkbox,
        "principals": principals,
        "actions": action_summaries,
        "findings": findings,
    }


_SUBPROCESS_ATTRS = frozenset({
    "run",
    "Popen",
    "call",
    "check_call",
    "check_output",
    "create_subprocess_exec",
    "create_subprocess_shell",
})

_POSIX_ONLY_BINARIES = frozenset({
    "/bin/ls",
    "defaults",
    "launchctl",
    "systemctl",
    "systemd-run",
    "ps",
    "sudo",
})


def _call_qualname(node):
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        return f"{node.func.value.id}.{node.func.attr}"
    return None


def _is_posix_only_guard(test):
    """Recognize simple `sys.platform == 'darwin'`, `sys.platform.startswith('linux')`, `os.name != 'nt'`."""
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        left = test.left
        op = test.ops[0]
        right = test.comparators[0]
        if isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name):
            if left.value.id == "sys" and left.attr == "platform" and isinstance(op, ast.Eq):
                if isinstance(right, ast.Constant) and right.value in ("darwin", "linux"):
                    return True
            if left.value.id == "os" and left.attr == "name" and isinstance(op, ast.NotEq):
                if isinstance(right, ast.Constant) and right.value == "nt":
                    return True
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute):
        if (isinstance(test.func.value, ast.Attribute) and isinstance(test.func.value.value, ast.Name)
                and test.func.value.value.id == "sys" and test.func.value.attr == "platform"
                and test.func.attr == "startswith" and test.args
                and isinstance(test.args[0], ast.Constant) and test.args[0].value == "linux"):
            return True
    return False


def _first_argv_constant(call_node):
    if not call_node.args:
        return None
    first = call_node.args[0]
    if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
        elt = first.elts[0]
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            return elt.value
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


def _list_constant_strings(node):
    if isinstance(node, (ast.List, ast.Tuple)):
        return [elt.value for elt in node.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)]
    return []


def _node_mentions_name(node, target_name):
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr == target_name:
            return True
        if isinstance(sub, ast.Constant) and sub.value == target_name:
            return True
        if isinstance(sub, ast.Name) and sub.id == target_name:
            return True
    return False


def audit_subprocess_sources(scripts_dir=None):
    """AST-audit production Legatus scripts for Windows console-flash regressions."""
    base_dir = Path(__file__).resolve().parent.parent if scripts_dir is None else Path(scripts_dir)
    files = sorted(
        p for p in base_dir.rglob("*.py")
        if "__pycache__" not in p.parts
        and not p.name.startswith("test_")
        and not p.name.startswith("fake_")
    )
    findings = []
    calls_checked = 0

    for path in files:
        rel = str(path.relative_to(base_dir)).replace("\\", "/")
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)

        class _Visitor(ast.NodeVisitor):
            def __init__(self):
                self.fn_stack = []
                self.posix_depth = 0

            def visit_FunctionDef(self, node):
                self.fn_stack.append(node)
                is_macos_helper = "macos" in node.name.lower() or "darwin" in node.name.lower()
                if is_macos_helper:
                    self.posix_depth += 1
                try:
                    self.generic_visit(node)
                finally:
                    if is_macos_helper:
                        self.posix_depth -= 1
                    self.fn_stack.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_If(self, node):
                if _is_posix_only_guard(node.test):
                    self.posix_depth += 1
                    for stmt in node.body:
                        self.visit(stmt)
                    self.posix_depth -= 1
                    for stmt in node.orelse:
                        self.visit(stmt)
                    return
                self.generic_visit(node)

            def visit_Call(self, node):
                nonlocal calls_checked
                qual = _call_qualname(node)
                if qual in {
                    "subprocess.run",
                    "subprocess.Popen",
                    "subprocess.call",
                    "subprocess.check_call",
                    "subprocess.check_output",
                    "asyncio.create_subprocess_exec",
                    "asyncio.create_subprocess_shell",
                }:
                    calls_checked += 1
                    enclosing = self.fn_stack[-1] if self.fn_stack else tree
                    first_arg = _first_argv_constant(node)
                    posix_only = self.posix_depth > 0 or (first_arg in _POSIX_ONLY_BINARIES)
                    kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
                    has_star_kwargs = any(kw.arg is None for kw in node.keywords)
                    flags_node = kw_map.get("creationflags")
                    explicit_zero_flags = (
                        isinstance(flags_node, ast.Constant)
                        and type(flags_node.value) is int
                        and flags_node.value == 0
                    )
                    enclosing_mentions_no_window = (
                        _node_mentions_name(enclosing, "CREATE_NO_WINDOW")
                        or _node_mentions_name(enclosing, "CREATE_NO_WINDOW_FLAG")
                    )
                    flags_has_no_window = (
                        flags_node is not None
                        and not explicit_zero_flags
                        and (
                            _node_mentions_name(flags_node, "CREATE_NO_WINDOW")
                            or _node_mentions_name(flags_node, "CREATE_NO_WINDOW_FLAG")
                            or (isinstance(flags_node, ast.Name) and enclosing_mentions_no_window)
                        )
                    )
                    has_flags = flags_has_no_window or (has_star_kwargs and enclosing_mentions_no_window)
                    if not posix_only and not has_flags:
                        if explicit_zero_flags:
                            code = "subprocess_zero_creationflags"
                        elif flags_node is not None:
                            code = "subprocess_creationflags_missing_create_no_window"
                        else:
                            code = "subprocess_missing_create_no_window"
                        findings.append(_finding(
                            code,
                            "error",
                            f"{rel}:{node.lineno} calls {qual} without CREATE_NO_WINDOW.",
                            file=rel,
                            line=node.lineno,
                            call=qual,
                        ))
                    if node.args:
                        argv_strs = _list_constant_strings(node.args[0])
                        if argv_strs and is_powershell_binary(argv_strs[0]) and has_powershell_windowstyle_hidden(argv_strs[1:]):
                            findings.append(_finding(
                                "source_powershell_windowstyle_hidden",
                                "error",
                                f"{rel}:{node.lineno} spawns PowerShell with -WindowStyle Hidden.",
                                file=rel,
                                line=node.lineno,
                                call=qual,
                            ))
                self.generic_visit(node)

        _Visitor().visit(tree)

    return {
        "mode": "source_audit",
        "ok": not any(f["severity"] == "error" for f in findings),
        "files_scanned": len(files),
        "calls_checked": calls_checked,
        "findings": findings,
    }


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    name: str
    command_line: str = ""


@dataclass(frozen=True)
class WindowEvent:
    event_id: int
    hwnd: int
    pid: int
    class_name: str
    title: str = ""
    visible: bool = True
    object_id: int = OBJID_WINDOW
    child_id: int = CHILDID_SELF
    timestamp: float = 0.0
    process_name: str = ""


class ProcessTreeTracker:
    """Cumulative job PID-tree tracker resilient to short-lived intermediate children."""

    def __init__(self, root_pids):
        self.root_pids = {int(pid) for pid in root_pids if type(pid) is int and pid > 0}
        self.known_job_pids = set(self.root_pids)
        self.processes = {}
        self.parent_of = {}
        self.job_console_hosts = {}
        self.non_headless_console_hosts = {}

    def add_root_pid(self, pid):
        if type(pid) is int and pid > 0:
            self.root_pids.add(pid)
            self.known_job_pids.add(pid)

    def ingest_snapshot(self, snapshot):
        items = list(snapshot or ())
        for proc in items:
            if proc.pid <= 0:
                continue
            self.processes[proc.pid] = proc
            if proc.ppid >= 0:
                self.parent_of[proc.pid] = proc.ppid
        changed = True
        while changed:
            changed = False
            for proc in items:
                if proc.pid > 0 and proc.pid not in self.known_job_pids and proc.ppid in self.known_job_pids:
                    self.known_job_pids.add(proc.pid)
                    changed = True
        for pid in list(self.known_job_pids):
            proc = self.processes.get(pid)
            if proc is None:
                continue
            if proc.name.casefold() in CONSOLE_HOST_PROCESSES:
                self.job_console_hosts[pid] = proc
                if "--headless" not in (proc.command_line or "").casefold():
                    self.non_headless_console_hosts[pid] = proc

    def owns_pid(self, pid):
        if type(pid) is not int or pid <= 0:
            return False
        if pid in self.known_job_pids:
            return True
        cur = pid
        seen = set()
        for _ in range(64):
            if cur in seen:
                return False
            seen.add(cur)
            parent = self.parent_of.get(cur)
            if parent is None or parent <= 0:
                return False
            if parent in self.known_job_pids:
                self.known_job_pids.add(pid)
                return True
            cur = parent
        return False

    def lineage(self, pid):
        chain = []
        cur = pid
        seen = set()
        for _ in range(32):
            if type(cur) is not int or cur <= 0 or cur in seen:
                break
            seen.add(cur)
            proc = self.processes.get(cur)
            chain.append({
                "pid": cur,
                "ppid": proc.ppid if proc is not None else self.parent_of.get(cur),
                "name": proc.name if proc is not None else "",
            })
            if cur in self.root_pids:
                break
            nxt = self.parent_of.get(cur)
            if nxt is None or nxt <= 0:
                break
            cur = nxt
        return chain


def evaluate_runtime_events(tracker, events, *, detect_foreground_steal=True):
    """Evaluate captured WinEvent records using strict job-PID-tree attribution."""
    violations = []
    reported_console_pids = set()
    ignored_unrelated = 0
    ignored_non_visible = 0
    ignored_non_console_job = 0
    event_list = list(events or ())

    for ev in event_list:
        if ev.event_id not in (EVENT_OBJECT_SHOW, EVENT_SYSTEM_FOREGROUND):
            continue
        if ev.object_id != OBJID_WINDOW or ev.child_id != CHILDID_SELF or not ev.visible:
            ignored_non_visible += 1
            continue

        owned = tracker.owns_pid(ev.pid)
        cls_low = (ev.class_name or "").casefold()
        is_console_cls = cls_low in _CONSOLE_WINDOW_CLASSES_LOWER
        proc_info = tracker.processes.get(ev.pid)
        proc_name = (ev.process_name or (proc_info.name if proc_info else "")).strip()
        proc_low = proc_name.casefold()
        is_console_host = proc_low in CONSOLE_HOST_PROCESSES

        if owned and (is_console_cls or is_console_host):
            reported_console_pids.add(ev.pid)
            violations.append({
                "code": "attributed_console_window",
                "event": EVENT_NAMES.get(ev.event_id, hex(ev.event_id)),
                "hwnd": ev.hwnd,
                "pid": ev.pid,
                "process_name": proc_name,
                "class_name": ev.class_name,
                "lineage": tracker.lineage(ev.pid),
            })
        elif owned and detect_foreground_steal and ev.event_id == EVENT_SYSTEM_FOREGROUND:
            violations.append({
                "code": "attributed_foreground_steal",
                "event": EVENT_NAMES.get(ev.event_id, hex(ev.event_id)),
                "hwnd": ev.hwnd,
                "pid": ev.pid,
                "process_name": proc_name,
                "class_name": ev.class_name,
                "lineage": tracker.lineage(ev.pid),
            })
        elif (not owned and is_console_cls
              and proc_low in TERMINAL_HOST_PROCESSES
              and tracker.non_headless_console_hosts):
            # Windows Terminal can host a visible CASCADIA window for a job-tree OpenConsole.exe.
            host_pids = sorted(tracker.non_headless_console_hosts)
            reported_console_pids.update(host_pids)
            violations.append({
                "code": "attributed_terminal_console_window",
                "event": EVENT_NAMES.get(ev.event_id, hex(ev.event_id)),
                "hwnd": ev.hwnd,
                "pid": ev.pid,
                "process_name": proc_name,
                "class_name": ev.class_name,
                "job_console_host_pids": host_pids,
            })
        elif not owned:
            ignored_unrelated += 1
        else:
            ignored_non_console_job += 1

    for pid, proc in sorted(tracker.non_headless_console_hosts.items()):
        if pid in reported_console_pids:
            continue
        violations.append({
            "code": "job_tree_console_host",
            "pid": pid,
            "ppid": proc.ppid,
            "process_name": proc.name,
            "lineage": tracker.lineage(pid),
        })

    return {
        "ok": len(violations) == 0,
        "root_pids": sorted(tracker.root_pids),
        "job_pids_seen": sorted(tracker.known_job_pids),
        "job_console_hosts": [
            {"pid": p.pid, "ppid": p.ppid, "name": p.name, "headless": "--headless" in (p.command_line or "").casefold()}
            for _, p in sorted(tracker.job_console_hosts.items())
        ],
        "violations": violations,
        "events_observed": len(event_list),
        "ignored_unrelated_events": ignored_unrelated,
        "ignored_non_visible_events": ignored_non_visible,
        "ignored_non_console_job_events": ignored_non_console_job,
    }


def _parse_unicode_string_buffer(buf_bytes, buf_addr, *, ptr_size=None):
    """Safely decode a Win32 self-relative UNICODE_STRING returned by NtQueryInformationProcess."""
    if not isinstance(buf_bytes, (bytes, bytearray)):
        return ""
    psize = ctypes.sizeof(ctypes.c_void_p) if ptr_size is None else int(ptr_size)
    if psize not in (4, 8):
        return ""
    header_size = psize * 2
    if len(buf_bytes) < header_size:
        return ""
    length, _max_len = struct.unpack_from("<HH", buf_bytes, 0)
    if length <= 0 or length % 2 != 0:
        return ""
    ptr_fmt = "<Q" if psize == 8 else "<I"
    buf_ptr = struct.unpack_from(ptr_fmt, buf_bytes, psize)[0]
    offset = buf_ptr - int(buf_addr)
    if offset < header_size or offset + length > len(buf_bytes):
        return ""
    return bytes(buf_bytes[offset:offset + length]).decode("utf-16-le", errors="replace").rstrip("\x00")


def _query_win32_process_command_line(pid, *, kernel32=None, ntdll=None):
    """Read a Windows process command line via NtQueryInformationProcess(60); fail-soft to ''."""
    if type(pid) is not int or pid <= 0:
        return ""
    if kernel32 is None or ntdll is None:
        if sys.platform != "win32":
            return ""
        kernel32 = kernel32 or ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ntdll or ctypes.WinDLL("ntdll", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        ntdll.NtQueryInformationProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        ntdll.NtQueryInformationProcess.restype = ctypes.c_uint32

    try:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    except (OSError, ValueError, AttributeError):
        return ""
    if not handle:
        return ""
    try:
        buf_size = 4096
        for _ in range(2):
            buf = ctypes.create_string_buffer(buf_size)
            ret_len = ctypes.c_uint32(0)
            status = int(ntdll.NtQueryInformationProcess(
                handle,
                PROCESS_COMMAND_LINE_INFORMATION,
                buf,
                buf_size,
                ctypes.byref(ret_len),
            )) & 0xFFFFFFFF
            if status == 0:
                return _parse_unicode_string_buffer(buf.raw, ctypes.addressof(buf))
            if (status in (STATUS_INFO_LENGTH_MISMATCH, STATUS_BUFFER_TOO_SMALL, STATUS_BUFFER_OVERFLOW)
                    and ret_len.value > buf_size):
                buf_size = min(65536, int(ret_len.value) + 16)
                continue
            return ""
        return ""
    except (OSError, ValueError, AttributeError):
        return ""
    finally:
        try:
            kernel32.CloseHandle(handle)
        except (OSError, ValueError, AttributeError):
            pass


class Win32ProcessTable:
    """Windows CreateToolhelp32Snapshot process-table provider (zero subprocess spawn)."""

    TH32CS_SNAPPROCESS = 0x00000002

    def __init__(self, *, command_line_reader=None, raw_snapshot_fn=None):
        self._command_line_reader = command_line_reader
        self._raw_snapshot_fn = raw_snapshot_fn

    def _read_command_line(self, pid):
        reader = _query_win32_process_command_line if self._command_line_reader is None else self._command_line_reader
        try:
            raw = reader(pid)
        except (OSError, ValueError, RuntimeError):
            return ""
        return raw if isinstance(raw, str) else ""

    def _snapshot_entries(self):
        if self._raw_snapshot_fn is not None:
            return list(self._raw_snapshot_fn())
        if sys.platform != "win32":
            raise RuntimeError("Win32ProcessTable is only supported on Windows")
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        snap = k32.CreateToolhelp32Snapshot(self.TH32CS_SNAPPROCESS, 0)
        if snap == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        entries = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                entries.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), str(entry.szExeFile)))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        return entries

    def snapshot(self):
        rows = []
        for pid, ppid, name in self._snapshot_entries():
            cmdline = ""
            if isinstance(name, str) and name.casefold() in CONSOLE_HOST_PROCESSES:
                cmdline = self._read_command_line(int(pid))
            rows.append(ProcessInfo(
                pid=int(pid),
                ppid=int(ppid),
                name=str(name),
                command_line=cmdline,
            ))
        return rows


class Win32WinEventMonitor:
    """Windows SetWinEventHook (WINEVENT_OUTOFCONTEXT) monitor for show/foreground events."""

    WM_QUIT = 0x0012

    def __init__(self):
        self._events = []
        self._lock = threading.Lock()
        self._thread = None
        self._thread_id = None
        self._ready = threading.Event()
        self._start_error = None

    def start(self):
        if sys.platform != "win32":
            raise RuntimeError("Win32WinEventMonitor is only supported on Windows")
        self._events = []
        self._ready.clear()
        self._start_error = None
        self._thread = threading.Thread(target=self._run, name="legatus-winevent", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)
        if self._start_error is not None:
            raise self._start_error

    def _run(self):
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        WinEventProcType = ctypes.WINFUNCTYPE(
            None,
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.HWND,
            wintypes.LONG,
            wintypes.LONG,
            wintypes.DWORD,
            wintypes.DWORD,
        )

        user32.SetWinEventHook.argtypes = [
            wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, WinEventProcType,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ]
        user32.SetWinEventHook.restype = wintypes.HANDLE
        user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
        user32.UnhookWinEvent.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
        user32.PeekMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        def _callback(_hook, event_id, hwnd, id_object, id_child, _event_thread, _event_time):
            if not hwnd or id_object != OBJID_WINDOW or id_child != CHILDID_SELF:
                return
            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, 256)
            title_buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title_buf, 256)
            visible = bool(user32.IsWindowVisible(hwnd))
            ev = WindowEvent(
                event_id=int(event_id),
                hwnd=int(hwnd),
                pid=int(pid_val.value),
                class_name=cls_buf.value,
                title=title_buf.value,
                visible=visible,
                object_id=int(id_object),
                child_id=int(id_child),
                timestamp=time.monotonic(),
            )
            with self._lock:
                self._events.append(ev)

        cb = WinEventProcType(_callback)
        self._thread_id = int(kernel32.GetCurrentThreadId())
        # Force creation of this thread's message queue before signaling ready.
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
        hooks = []
        try:
            for ev_const in (EVENT_OBJECT_SHOW, EVENT_SYSTEM_FOREGROUND):
                h = user32.SetWinEventHook(ev_const, ev_const, 0, cb, 0, 0, flags)
                if not h:
                    raise ctypes.WinError(ctypes.get_last_error())
                hooks.append(h)
        except Exception as exc:
            self._start_error = exc
            for h in hooks:
                user32.UnhookWinEvent(h)
            self._ready.set()
            return

        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for h in hooks:
                user32.UnhookWinEvent(h)

    def stop(self):
        if self._thread is not None and self._thread.is_alive() and self._thread_id:
            if sys.platform == "win32":
                import ctypes
                from ctypes import wintypes
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                user32.PostThreadMessageW(self._thread_id, self.WM_QUIT, 0, 0)
            self._thread.join(timeout=3.0)
        with self._lock:
            return list(self._events)


def verify_runtime_job(root_pids, *, duration_seconds=1.0, poll_interval=0.05, wait_fn=None,
                       process_table=None, event_monitor=None, detect_foreground_steal=True,
                       clock=time.monotonic, sleep_fn=time.sleep):
    """Run the runtime console-flash monitor against root_pids with injectable OS backends."""
    if process_table is None or event_monitor is None:
        if sys.platform != "win32":
            return {
                "mode": "runtime",
                "ok": False,
                "supported": False,
                "error": "windows_runtime_monitor_requires_windows",
                "violations": [],
            }
        process_table = process_table or Win32ProcessTable()
        event_monitor = event_monitor or Win32WinEventMonitor()

    tracker = ProcessTreeTracker(root_pids)
    event_monitor.start()
    try:
        tracker.ingest_snapshot(process_table.snapshot())
        if wait_fn is not None:
            wait_fn(tracker, process_table)
        else:
            deadline = clock() + max(0.0, float(duration_seconds))
            while clock() < deadline:
                tracker.ingest_snapshot(process_table.snapshot())
                sleep_fn(max(0.0, min(poll_interval, deadline - clock())))
        tracker.ingest_snapshot(process_table.snapshot())
    finally:
        events = event_monitor.stop()

    report = evaluate_runtime_events(tracker, events, detect_foreground_steal=detect_foreground_steal)
    return {"mode": "runtime", "supported": True, **report}


def verify_runtime_command(argv, *, timeout_seconds=10.0, settle_seconds=0.3, poll_interval=0.05,
                           creationflags=None, process_table=None, event_monitor=None,
                           launcher=None, detect_foreground_steal=True,
                           clock=time.monotonic, sleep_fn=time.sleep):
    """Launch argv under the runtime console-flash monitor and return static + runtime results."""
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ValueError("argv must be a nonempty list of strings")
    if creationflags is None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW_FLAG) if sys.platform == "win32" else 0
    if process_table is None or event_monitor is None:
        if sys.platform != "win32":
            return {
                "mode": "runtime_command",
                "ok": False,
                "supported": False,
                "error": "windows_runtime_monitor_requires_windows",
                "static": audit_command(list(argv), creationflags=creationflags),
                "violations": [],
            }
        process_table = process_table or Win32ProcessTable()
        event_monitor = event_monitor or Win32WinEventMonitor()

    static_report = audit_command(list(argv), creationflags=creationflags)
    tracker = ProcessTreeTracker([])
    exit_code = None
    timed_out = False

    event_monitor.start()
    try:
        if launcher is not None:
            proc = launcher(list(argv), creationflags)
        else:
            proc = subprocess.Popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        tracker.add_root_pid(proc.pid)
        tracker.ingest_snapshot(process_table.snapshot())

        deadline = clock() + max(0.1, float(timeout_seconds))
        while proc.poll() is None:
            tracker.ingest_snapshot(process_table.snapshot())
            if clock() >= deadline:
                timed_out = True
                try:
                    proc.kill()
                except OSError:
                    pass
                break
            sleep_fn(poll_interval)
        try:
            exit_code = proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            exit_code = None

        settle_end = clock() + max(0.0, float(settle_seconds))
        while clock() < settle_end:
            tracker.ingest_snapshot(process_table.snapshot())
            sleep_fn(min(poll_interval, max(0.0, settle_end - clock())))
        tracker.ingest_snapshot(process_table.snapshot())
    finally:
        events = event_monitor.stop()

    runtime_report = evaluate_runtime_events(tracker, events, detect_foreground_steal=detect_foreground_steal)
    return {
        "mode": "runtime_command",
        "supported": True,
        "ok": runtime_report["ok"] and not timed_out,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "static": static_report,
        **{k: v for k, v in runtime_report.items() if k != "ok"},
    }


def query_windows_task_xml(task_name):
    """Read-only fetch of a registered Windows Scheduled Task XML via schtasks.exe."""
    if sys.platform != "win32":
        raise ValueError("--task-name queries Windows Task Scheduler and requires Windows")
    if not isinstance(task_name, str) or not task_name.strip() or "\x00" in task_name:
        raise ValueError("invalid Windows task name")
    res = service.execute(["schtasks.exe", "/Query", "/TN", task_name.strip(), "/XML"], check=False, timeout=15)
    if res.returncode != 0:
        raise ValueError(f"schtasks query failed for '{task_name.strip()}' (exit {res.returncode})")
    return res.stdout


def _parse_int_flag(raw):
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(text, 0)
    except ValueError:
        raise ValueError("creationflags must be an integer (decimal or 0x hex)") from None
    if val < 0:
        raise ValueError("creationflags must be non-negative")
    return val


def cli_main(args):
    """CLI handler for `legatus.py verify-silent-job`."""
    modes = sum(bool(x) for x in (args.xml, args.task_name, args.command_json, args.run_command_json, args.audit_sources))
    if modes != 1:
        raise ValueError("specify exactly one of --xml, --task-name, --command-json, --run-command-json, or --audit-sources")

    if args.xml:
        if args.xml == "-":
            raw = sys.stdin.buffer.read()
            source = "<stdin>"
        else:
            raw = Path(args.xml).read_bytes()
            source = str(args.xml)
        report = audit_task_xml(raw, source=source)
    elif args.task_name:
        raw = query_windows_task_xml(args.task_name)
        report = audit_task_xml(raw, source=args.task_name)
    elif args.command_json:
        argv = json.loads(args.command_json)
        flags = _parse_int_flag(args.creationflags)
        report = audit_command(
            argv,
            logon_type=args.logon_type,
            creationflags=flags,
            hidden_checkbox=bool(args.hidden_checkbox),
        )
    elif args.run_command_json:
        argv = json.loads(args.run_command_json)
        flags = _parse_int_flag(args.creationflags)
        report = verify_runtime_command(
            argv,
            timeout_seconds=args.timeout,
            settle_seconds=args.settle,
            creationflags=flags,
        )
    else:
        scripts_dir = Path(args.scripts_dir) if args.scripts_dir else None
        report = audit_subprocess_sources(scripts_dir=scripts_dir)

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("ok") is True else 1
