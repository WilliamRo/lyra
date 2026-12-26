"""Unit tests for Windows silent-job console-flash regression guard."""
from contextlib import redirect_stdout
import ctypes
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import legatus  # noqa: E402
from legatuslib import auto_upgrade, service, windows_silent_guard as guard  # noqa: E402


TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def _make_task_xml(*, logon_type="InteractiveToken", command=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                   arguments="-NoProfile -WindowStyle Hidden -File C:\\jobs\\sync.ps1",
                   hidden=None, principal_id="Author", actions_context=None, extra_principals="",
                   omit_logon=False, use_group_id=False):
    hidden_xml = f"<Hidden>{'true' if hidden else 'false'}</Hidden>" if hidden is not None else ""
    identity_xml = "<GroupId>S-1-5-32-545</GroupId>" if use_group_id else "<UserId>S-1-5-21-1000</UserId>"
    logon_xml = "" if omit_logon else f"<LogonType>{logon_type}</LogonType>"
    ctx_attr = f' Context="{actions_context}"' if actions_context else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{TASK_NS}">
  <Principals>
    <Principal id="{principal_id}">
      {identity_xml}
      {logon_xml}
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
    {extra_principals}
  </Principals>
  <Settings>
    {hidden_xml}
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
  </Settings>
  <Actions{ctx_attr}>
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


class FakeProcessTable:
    def __init__(self, snapshots):
        self._snapshots = list(snapshots)
        self._idx = 0

    def snapshot(self):
        if not self._snapshots:
            return []
        snap = self._snapshots[min(self._idx, len(self._snapshots) - 1)]
        self._idx += 1
        return list(snap)


class FakeEventMonitor:
    def __init__(self, events):
        self._events = list(events)
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        return list(self._events)


class FakeProc:
    def __init__(self, pid, polls=(None, 0), returncode=0):
        self.pid = pid
        self._polls = list(polls)
        self._returncode = returncode
        self.killed = False

    def poll(self):
        if self._polls:
            return self._polls.pop(0)
        return self._returncode

    def wait(self, timeout=None):
        return self._returncode

    def kill(self):
        self.killed = True


class StaticXmlAndCommandAuditTests(unittest.TestCase):
    def test_interactive_powershell_windowstyle_hidden_flagged_even_with_hidden_checkbox(self):
        for args in (
            "-NoProfile -WindowStyle Hidden -Command Write-Host hi",
            "-w hidden -File C:\\jobs\\run.ps1",
            "-Win:1 -File C:\\jobs\\run.ps1",
            "--windowstyle=hid -c 1",
        ):
            with self.subTest(args=args):
                xml = _make_task_xml(logon_type="InteractiveToken", arguments=args, hidden=True)
                report = guard.audit_task_xml(xml)
                self.assertFalse(report["ok"])
                self.assertTrue(report["task_hidden_checkbox"])
                codes = {f["code"] for f in report["findings"]}
                self.assertIn("interactive_powershell_windowstyle_hidden", codes)
                self.assertIn("interactive_console_binary", codes)
                self.assertIn("hidden_checkbox_ineffective", codes)
                self.assertTrue(report["actions"][0]["powershell_windowstyle_hidden"])
                self.assertFalse(report["actions"][0]["safe"])

    def test_interactive_console_binaries_flagged(self):
        for cmd in (
            r"C:\Windows\System32\cmd.exe",
            r"C:\Python311\python.exe",
            r"C:\Python39\python3.9.exe",
            "py.exe",
            "pwsh.exe",
            "%COMSPEC%",
            r"C:\jobs\runner.bat",
            r"C:\jobs\runner.cmd",
        ):
            with self.subTest(cmd=cmd):
                report = guard.audit_task_xml(_make_task_xml(command=cmd, arguments="/c echo hi"))
                self.assertFalse(report["ok"])
                self.assertIn("interactive_console_binary", {f["code"] for f in report["findings"]})

    def test_s4u_logon_is_safe_for_console_binaries_and_distinguished_from_hidden_checkbox(self):
        xml = _make_task_xml(
            logon_type="S4U",
            command=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            arguments="-NoProfile -WindowStyle Hidden -File C:\\jobs\\sync.ps1",
            hidden=False,
        )
        report = guard.audit_task_xml(xml)
        self.assertTrue(report["ok"])
        self.assertEqual(report["actions"][0]["suppression_mechanism"], "s4u_logon")
        self.assertEqual(report["actions"][0]["logon_type"], "S4U")
        self.assertIn("redundant_windowstyle_hidden_under_s4u", {f["code"] for f in report["findings"]})
        self.assertFalse(any(f["severity"] == "error" for f in report["findings"]))

    def test_interactive_pythonw_and_legatus_service_xml_pass(self):
        xml = _make_task_xml(
            logon_type="InteractiveToken",
            command=r"C:\Python311\pythonw.exe",
            arguments="-B C:\\lyra\\legatus.py run",
            hidden=True,
        )
        report = guard.audit_task_xml(xml)
        self.assertTrue(report["ok"])
        self.assertEqual(report["actions"][0]["suppression_mechanism"], "windowless_binary")
        self.assertIn("hidden_checkbox_ui_only", {f["code"] for f in report["findings"]})

        # Verify Legatus's own generated Windows Scheduled Task XML builders pass with pythonw.exe.
        sid = "S-1-5-21-1000"
        svc_xml = service.definition("win32", [r"C:\Python311\pythonw.exe", "-B", r"C:\state\legatus.py", "run"], sid)
        up_xml = service.windows_upgrade_task_xml([r"C:\Python311\pythonw.exe", "-B", r"C:\state\legatus.py", "_apply-auto-upgrade"], sid)
        self.assertTrue(guard.audit_task_xml(svc_xml)["ok"])
        self.assertTrue(guard.audit_task_xml(up_xml)["ok"])

    def test_utf16_bom_xml_and_multi_principal_context_resolution(self):
        extra = """
        <Principal id="Background">
          <UserId>S-1-5-21-1000</UserId>
          <LogonType>S4U</LogonType>
        </Principal>
        """
        xml = _make_task_xml(
            logon_type="InteractiveToken",
            principal_id="Interactive",
            extra_principals=extra,
            actions_context="Background",
            command="powershell.exe",
            arguments="-NoProfile -Command Get-Date",
        )
        utf16_bytes = xml.encode("utf-16")
        report = guard.audit_task_xml(utf16_bytes, source="task.xml")
        self.assertTrue(report["ok"])
        self.assertEqual(report["actions"][0]["principal_id"], "Background")
        self.assertEqual(report["actions"][0]["suppression_mechanism"], "s4u_logon")

    def test_omitted_logon_type_defaults_to_interactive_for_user_id(self):
        xml = _make_task_xml(omit_logon=True, command="python.exe", arguments="worker.py")
        report = guard.audit_task_xml(xml)
        self.assertFalse(report["ok"])
        self.assertEqual(report["principals"][0]["logon_type"], "InteractiveToken")
        self.assertFalse(report["principals"][0]["explicit_logon_type"])

    def test_group_logon_type_handled_explicitly_without_unknown_warning(self):
        xml_bad = _make_task_xml(
            omit_logon=True,
            use_group_id=True,
            command="powershell.exe",
            arguments="-NoProfile -WindowStyle Hidden -Command 1",
        )
        rep_bad = guard.audit_task_xml(xml_bad)
        self.assertFalse(rep_bad["ok"])
        self.assertEqual(rep_bad["principals"][0]["logon_type"], "Group")
        bad_codes = {f["code"] for f in rep_bad["findings"]}
        self.assertIn("interactive_console_binary", bad_codes)
        self.assertIn("interactive_powershell_windowstyle_hidden", bad_codes)
        self.assertNotIn("unknown_logon_type", bad_codes)

        xml_ok = _make_task_xml(
            logon_type="Group",
            use_group_id=True,
            command=r"C:\Python311\pythonw.exe",
            arguments="-B worker.py",
        )
        rep_ok = guard.audit_task_xml(xml_ok)
        self.assertTrue(rep_ok["ok"])
        self.assertEqual(rep_ok["actions"][0]["suppression_mechanism"], "windowless_binary")
        self.assertNotIn("unknown_logon_type", {f["code"] for f in rep_ok["findings"]})

    def test_unknown_binary_emits_warning_not_error(self):
        xml = _make_task_xml(logon_type="InteractiveToken", command=r"C:\Tools\custom_helper.exe", arguments="--sync")
        report = guard.audit_task_xml(xml)
        self.assertTrue(report["ok"])
        self.assertIn("interactive_unknown_subsystem", {f["code"] for f in report["findings"]})

    def test_malformed_and_empty_xml_fail_cleanly(self):
        self.assertEqual(guard.audit_task_xml("")["findings"][0]["code"], "empty_xml")
        bad = guard.audit_task_xml("<Task><Broken>")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["findings"][0]["code"], "invalid_xml")

    def test_audit_command_direct_spawn_vs_scheduled_task(self):
        fail_direct = guard.audit_command(
            ["powershell.exe", "-WindowStyle", "Hidden", "-Command", "1"],
            creationflags=0,
        )
        self.assertFalse(fail_direct["ok"])
        self.assertIn("missing_create_no_window", {f["code"] for f in fail_direct["findings"]})
        self.assertIn("interactive_powershell_windowstyle_hidden", {f["code"] for f in fail_direct["findings"]})

        ok_direct = guard.audit_command(
            ["powershell.exe", "-NoProfile", "-Command", "1"],
            creationflags=guard.CREATE_NO_WINDOW_FLAG,
        )
        self.assertTrue(ok_direct["ok"])
        self.assertEqual(ok_direct["action"]["suppression_mechanism"], "create_no_window")

        ok_str_s4u = guard.audit_command(
            r'"C:\Program Files\Python311\python.exe" -B worker.py',
            logon_type="S4U",
        )
        self.assertTrue(ok_str_s4u["ok"])
        self.assertEqual(ok_str_s4u["action"]["suppression_mechanism"], "s4u_logon")


class SourceSubprocessAuditTests(unittest.TestCase):
    def test_production_legatus_scripts_pass_source_audit(self):
        report = guard.audit_subprocess_sources(SCRIPTS)
        self.assertTrue(report["ok"], report["findings"])
        self.assertGreaterEqual(report["calls_checked"], 15)
        self.assertEqual(report["findings"], [])

    def test_source_audit_catches_missing_flags_zero_flags_and_windowstyle_hidden(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "bad_spawn.py").write_text(
                "import subprocess, sys\n"
                "def a():\n"
                "    subprocess.run(['powershell.exe', '-WindowStyle', 'Hidden', '-Command', '1'])\n"
                "def b():\n"
                "    subprocess.Popen(['cmd.exe', '/c', 'echo'], creationflags=0)\n"
                "def c():\n"
                "    subprocess.Popen(['cmd.exe', '/c', 'echo'], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)\n"
                "def mac_ok():\n"
                "    if sys.platform == 'darwin':\n"
                "        subprocess.run(['/bin/ls', '-la'])\n"
                "def win_ok():\n"
                "    subprocess.run(['git', 'status'], creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))\n",
                encoding="utf-8",
            )
            report = guard.audit_subprocess_sources(root)
            self.assertFalse(report["ok"])
            codes = [f["code"] for f in report["findings"]]
            self.assertIn("subprocess_missing_create_no_window", codes)
            self.assertIn("source_powershell_windowstyle_hidden", codes)
            self.assertIn("subprocess_zero_creationflags", codes)
            self.assertIn("subprocess_creationflags_missing_create_no_window", codes)
            self.assertEqual(len(report["findings"]), 4)

    def test_auto_upgrade_windows_refuses_console_python_fallback_on_nt(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            state = tmp / "state"
            cfg_path = tmp / "host.json"
            state.mkdir()
            cfg_path.write_text("{}", encoding="utf-8")
            fake_py = tmp / "python.exe"
            fake_py.touch()
            cfg = {"source": str(tmp), "systemd_scope": "user"}
            target = {
                "target_tag": "live-20261226-494-1",
                "root_tree": "a" * 40,
                "legatus_tree": "b" * 40,
                "legatus_epoch": 92,
            }
            with patch("sys.platform", "win32"), patch("sys.executable", str(fake_py)):
                ok, reason = auto_upgrade.spawn_detached_switcher(state, cfg_path, cfg, target)
                self.assertEqual((ok, reason), (False, "pythonw_unavailable"))

            # Once sibling pythonw.exe exists, it selects pythonw.exe and registers cleanly.
            fake_pyw = tmp / "pythonw.exe"
            fake_pyw.touch()
            with patch("sys.platform", "win32"), \
                 patch("sys.executable", str(fake_py)), \
                 patch.object(service, "windows_name", return_value=("Lyra-Legatus-S-1-5-21-9", "S-1-5-21-9")), \
                 patch.object(service, "windows_upgrade_task_xml", wraps=service.windows_upgrade_task_xml) as xml_spy, \
                 patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0, b"", b"")):
                ok, task_name = auto_upgrade.spawn_detached_switcher(state, cfg_path, cfg, target)
                self.assertTrue(ok)
                self.assertEqual(task_name, "Lyra-Legatus-Upgrade-S-1-5-21-9")
                self.assertEqual(xml_spy.call_args.args[0][0], str(fake_pyw))


class RuntimeAttributionTests(unittest.TestCase):
    def test_unrelated_user_windows_and_consoles_never_false_fail(self):
        table = FakeProcessTable([
            [
                guard.ProcessInfo(100, 1, "pythonw.exe"),
                guard.ProcessInfo(101, 100, "git.exe"),
                guard.ProcessInfo(9000, 500, "explorer.exe"),
                guard.ProcessInfo(9001, 9000, "powershell.exe"),
                guard.ProcessInfo(9002, 9001, "conhost.exe"),
                guard.ProcessInfo(9100, 9000, "WindowsTerminal.exe"),
                guard.ProcessInfo(9200, 9000, "chrome.exe"),
            ],
        ])
        events = [
            guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x1001, 9002, "ConsoleWindowClass", "User PowerShell", True, process_name="conhost.exe"),
            guard.WindowEvent(guard.EVENT_SYSTEM_FOREGROUND, 0x1001, 9001, "ConsoleWindowClass", "User PowerShell", True, process_name="powershell.exe"),
            guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x1002, 9100, "CASCADIA_HOSTING_WINDOW_CLASS", "User Terminal", True, process_name="WindowsTerminal.exe"),
            guard.WindowEvent(guard.EVENT_SYSTEM_FOREGROUND, 0x1003, 9200, "Chrome_WidgetWin_1", "Browser", True, process_name="chrome.exe"),
        ]
        monitor = FakeEventMonitor(events)
        report = guard.verify_runtime_job([100], duration_seconds=0.0, process_table=table, event_monitor=monitor)
        self.assertTrue(report["ok"])
        self.assertEqual(report["violations"], [])
        self.assertEqual(report["ignored_unrelated_events"], 4)
        self.assertEqual(report["job_pids_seen"], [100, 101])
        self.assertTrue(monitor.started and monitor.stopped)

    def test_attributed_console_flash_through_short_lived_intermediate_child(self):
        # Snapshot 1 sees root -> cmd.exe -> conhost.exe; Snapshot 2 sees cmd.exe already exited.
        table = FakeProcessTable([
            [
                guard.ProcessInfo(200, 1, "python.exe"),
                guard.ProcessInfo(201, 200, "cmd.exe"),
                guard.ProcessInfo(202, 201, "conhost.exe"),
            ],
            [
                guard.ProcessInfo(200, 1, "python.exe"),
                guard.ProcessInfo(202, 201, "conhost.exe"),
            ],
        ])
        events = [
            guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x2001, 202, "ConsoleWindowClass", "cmd", True),
        ]
        monitor = FakeEventMonitor(events)
        clock_val = [0.0]

        def fake_sleep(dt):
            clock_val[0] += max(0.05, dt)

        report = guard.verify_runtime_job(
            [200], duration_seconds=0.1, poll_interval=0.05,
            process_table=table, event_monitor=monitor,
            clock=lambda: clock_val[0], sleep_fn=fake_sleep,
        )
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["violations"]), 1)
        v = report["violations"][0]
        self.assertEqual(v["code"], "attributed_console_window")
        self.assertEqual(v["pid"], 202)
        self.assertEqual([node["pid"] for node in v["lineage"]], [202, 201, 200])

    def test_windows_terminal_cascadia_attributed_only_when_job_spawns_openconsole(self):
        table = FakeProcessTable([
            [
                guard.ProcessInfo(300, 1, "powershell.exe"),
                guard.ProcessInfo(301, 300, "OpenConsole.exe"),
                guard.ProcessInfo(8888, 500, "WindowsTerminal.exe"),
            ],
        ])
        events = [
            guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x3001, 8888, "CASCADIA_HOSTING_WINDOW_CLASS", "Terminal", True),
        ]
        report = guard.verify_runtime_job([300], duration_seconds=0.0, process_table=table, event_monitor=FakeEventMonitor(events))
        self.assertFalse(report["ok"])
        self.assertEqual(report["violations"][0]["code"], "attributed_terminal_console_window")
        self.assertEqual(report["violations"][0]["job_console_host_pids"], [301])

    def test_sub_millisecond_job_conhost_caught_without_winevent_while_headless_allowed(self):
        table_bad = FakeProcessTable([[
            guard.ProcessInfo(400, 1, "python.exe"),
            guard.ProcessInfo(401, 400, "conhost.exe", command_line=r"\??\C:\Windows\system32\conhost.exe 0x4"),
        ]])
        rep_bad = guard.verify_runtime_job([400], duration_seconds=0.0, process_table=table_bad, event_monitor=FakeEventMonitor([]))
        self.assertFalse(rep_bad["ok"])
        self.assertEqual(rep_bad["violations"][0]["code"], "job_tree_console_host")

        table_headless = FakeProcessTable([[
            guard.ProcessInfo(410, 1, "pythonw.exe"),
            guard.ProcessInfo(411, 410, "conhost.exe", command_line="conhost.exe --headless"),
        ]])
        rep_ok = guard.verify_runtime_job([410], duration_seconds=0.0, process_table=table_headless, event_monitor=FakeEventMonitor([]))
        self.assertTrue(rep_ok["ok"])
        self.assertEqual(rep_ok["job_console_hosts"][0]["headless"], True)

    def test_invisible_events_ignored_and_job_foreground_steal_caught(self):
        table = FakeProcessTable([[guard.ProcessInfo(500, 1, "pythonw.exe")]])
        events = [
            guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x5001, 500, "ConsoleWindowClass", "", visible=False),
            guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x5002, 500, "ConsoleWindowClass", "", visible=True, object_id=-4),
            guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x5003, 500, "ConsoleWindowClass", "", visible=True, child_id=1),
        ]
        rep_ok = guard.verify_runtime_job([500], duration_seconds=0.0, process_table=table, event_monitor=FakeEventMonitor(events))
        self.assertTrue(rep_ok["ok"])
        self.assertEqual(rep_ok["ignored_non_visible_events"], 3)

        fg_events = [
            guard.WindowEvent(guard.EVENT_SYSTEM_FOREGROUND, 0x5004, 500, "SomeDialogClass", "Popup", visible=True),
        ]
        rep_fg = guard.verify_runtime_job([500], duration_seconds=0.0, process_table=table, event_monitor=FakeEventMonitor(fg_events))
        self.assertFalse(rep_fg["ok"])
        self.assertEqual(rep_fg["violations"][0]["code"], "attributed_foreground_steal")

    def test_verify_runtime_command_with_injected_backends_and_non_windows_fallback(self):
        table = FakeProcessTable([[
            guard.ProcessInfo(600, 1, "powershell.exe"),
            guard.ProcessInfo(601, 600, "conhost.exe"),
        ]])
        events = [guard.WindowEvent(guard.EVENT_OBJECT_SHOW, 0x6001, 601, "ConsoleWindowClass", "PS", True)]
        clock_val = [0.0]

        def fake_sleep(dt):
            clock_val[0] += max(0.1, dt)

        rep = guard.verify_runtime_command(
            ["powershell.exe", "-WindowStyle", "Hidden", "-Command", "1"],
            creationflags=0,
            settle_seconds=0.0,
            process_table=table,
            event_monitor=FakeEventMonitor(events),
            launcher=lambda argv, flags: FakeProc(600),
            clock=lambda: clock_val[0],
            sleep_fn=fake_sleep,
        )
        self.assertFalse(rep["ok"])
        self.assertFalse(rep["static"]["ok"])
        self.assertEqual(rep["exit_code"], 0)
        self.assertEqual(rep["violations"][0]["code"], "attributed_console_window")

        # Non-Windows without injected monitor fails cleanly with structured JSON.
        with patch("sys.platform", "darwin"):
            unsupported = guard.verify_runtime_command(["python3", "-c", "pass"])
            self.assertFalse(unsupported["ok"])
            self.assertFalse(unsupported["supported"])
            self.assertEqual(unsupported["error"], "windows_runtime_monitor_requires_windows")

    def test_win32_process_table_populates_command_line_only_for_console_hosts_and_enables_headless_exemption(self):
        queried_pids = []

        def fake_cmd_reader(pid):
            queried_pids.append(pid)
            if pid == 701:
                return r"C:\Windows\system32\conhost.exe --headless"
            if pid == 702:
                raise OSError("access denied")
            return ""

        table_headless = guard.Win32ProcessTable(
            raw_snapshot_fn=lambda: [
                (700, 1, "pythonw.exe"),
                (701, 700, "conhost.exe"),
                (999, 1, "chrome.exe"),
            ],
            command_line_reader=fake_cmd_reader,
        )
        rep_ok = guard.verify_runtime_job([700], duration_seconds=0.0, process_table=table_headless, event_monitor=FakeEventMonitor([]))
        self.assertTrue(rep_ok["ok"])
        self.assertEqual(rep_ok["job_console_hosts"][0]["headless"], True)
        # Only console-host PID 701 was queried; unrelated processes were skipped.
        self.assertEqual(set(queried_pids), {701})

        # Fallback to "" on read error still flags non-headless console host in job tree.
        table_err = guard.Win32ProcessTable(
            raw_snapshot_fn=lambda: [
                (710, 1, "python.exe"),
                (702, 710, "OpenConsole.exe"),
            ],
            command_line_reader=fake_cmd_reader,
        )
        rep_err = guard.verify_runtime_job([710], duration_seconds=0.0, process_table=table_err, event_monitor=FakeEventMonitor([]))
        self.assertFalse(rep_err["ok"])
        self.assertEqual(rep_err["violations"][0]["code"], "job_tree_console_host")

    def test_query_win32_process_command_line_decodes_unicode_string_and_retries_resize(self):
        closed_handles = []
        psize = ctypes.sizeof(ctypes.c_void_p)
        header_size = psize * 2
        ptr_fmt = "<Q" if psize == 8 else "<I"
        cmdline_text = r"C:\Windows\System32\conhost.exe --headless --width 80"
        encoded = cmdline_text.encode("utf-16-le")
        needed = header_size + len(encoded) + 2

        class FakeKernel32:
            def __init__(self, handle_val):
                self._h = handle_val

            def OpenProcess(self, access, inherit, pid):
                self.last_open = (access, inherit, pid)
                return self._h

            def CloseHandle(self, handle):
                closed_handles.append(handle)
                return 1

        class FakeNtDll:
            def __init__(self, force_resize=False, bad_ptr=False):
                self.calls = 0
                self.force_resize = force_resize
                self.bad_ptr = bad_ptr

            def NtQueryInformationProcess(self, handle, info_class, buf, buf_size, ret_len_ptr):
                self.calls += 1
                self.last_class = info_class
                if self.force_resize and self.calls == 1:
                    ret_len_ptr._obj.value = buf_size + 512
                    return guard.STATUS_INFO_LENGTH_MISMATCH
                base_addr = ctypes.addressof(buf)
                raw = bytearray(buf_size)
                struct.pack_into("<HH", raw, 0, len(encoded), len(encoded) + 2)
                target_ptr = (base_addr - 64) if self.bad_ptr else (base_addr + header_size)
                struct.pack_into(ptr_fmt, raw, psize, target_ptr)
                raw[header_size:header_size + len(encoded)] = encoded
                ctypes.memmove(buf, bytes(raw), needed)
                ret_len_ptr._obj.value = needed
                return 0

        k32 = FakeKernel32(0xCAFE)
        nt = FakeNtDll(force_resize=True)
        got = guard._query_win32_process_command_line(1234, kernel32=k32, ntdll=nt)
        self.assertEqual(got, cmdline_text)
        self.assertEqual(k32.last_open, (guard.PROCESS_QUERY_LIMITED_INFORMATION, 0, 1234))
        self.assertEqual(nt.last_class, guard.PROCESS_COMMAND_LINE_INFORMATION)
        self.assertEqual(nt.calls, 2)
        self.assertEqual(closed_handles, [0xCAFE])

        # Access denied (OpenProcess returns 0) fails soft to "".
        self.assertEqual(guard._query_win32_process_command_line(1234, kernel32=FakeKernel32(0), ntdll=FakeNtDll()), "")
        # Out-of-bounds UNICODE_STRING pointer is rejected safely without reading arbitrary memory.
        self.assertEqual(guard._query_win32_process_command_line(1234, kernel32=FakeKernel32(0xBEEF), ntdll=FakeNtDll(bad_ptr=True)), "")


class VerifySilentJobCliTests(unittest.TestCase):
    def test_cli_xml_command_and_source_audit_never_touch_state_dir(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            missing_state = tmp / "never-created-state"
            missing_cfg = tmp / "missing-host.json"
            bad_xml = tmp / "bad.xml"
            good_xml = tmp / "good.xml"
            bad_xml.write_text(_make_task_xml(logon_type="InteractiveToken", hidden=True), encoding="utf-8")
            good_xml.write_text(_make_task_xml(logon_type="S4U", command="powershell.exe", arguments="-Command 1"), encoding="utf-8")

            with patch.dict(os.environ, {"LYRA_LEGATUS_STATE_DIR": str(missing_state), "LYRA_LEGATUS_CONFIG": str(missing_cfg)}):
                out_bad = io.StringIO()
                with redirect_stdout(out_bad):
                    rc_bad = legatus.main(["verify-silent-job", "--xml", str(bad_xml)])
                self.assertEqual(rc_bad, 1)
                self.assertFalse(json.loads(out_bad.getvalue())["ok"])

                out_good = io.StringIO()
                with redirect_stdout(out_good):
                    rc_good = legatus.main(["verify-silent-job", "--xml", str(good_xml)])
                self.assertEqual(rc_good, 0)
                self.assertTrue(json.loads(out_good.getvalue())["ok"])

                out_cmd = io.StringIO()
                with redirect_stdout(out_cmd):
                    rc_cmd = legatus.main([
                        "verify-silent-job",
                        "--command-json", '["powershell.exe", "-NoProfile", "-Command", "1"]',
                        "--creationflags", "0x08000000",
                    ])
                self.assertEqual(rc_cmd, 0)
                self.assertEqual(json.loads(out_cmd.getvalue())["action"]["suppression_mechanism"], "create_no_window")

                out_src = io.StringIO()
                with redirect_stdout(out_src):
                    rc_src = legatus.main(["verify-silent-job", "--audit-sources"])
                self.assertEqual(rc_src, 0)
                self.assertTrue(json.loads(out_src.getvalue())["ok"])

                # --xml - reads UTF-16LE XML from stdin cleanly.
                stdin_xml = _make_task_xml(logon_type="InteractiveToken", command="pythonw.exe", arguments="-B job.py").encode("utf-16")
                fake_stdin = io.TextIOWrapper(io.BytesIO(stdin_xml), encoding="utf-8")
                out_stdin = io.StringIO()
                with patch("sys.stdin", fake_stdin), redirect_stdout(out_stdin):
                    rc_stdin = legatus.main(["verify-silent-job", "--xml", "-"])
                self.assertEqual(rc_stdin, 0)
                self.assertEqual(json.loads(out_stdin.getvalue())["source"], "<stdin>")

                # --task-name queries schtasks read-only on Windows.
                schtasks_xml = _make_task_xml(logon_type="InteractiveToken", hidden=True).encode("utf-16")
                out_tn = io.StringIO()
                with patch("sys.platform", "win32"), \
                     patch.object(service, "execute", return_value=subprocess.CompletedProcess([], 0, schtasks_xml, b"")) as ex, \
                     redirect_stdout(out_tn):
                    rc_tn = legatus.main(["verify-silent-job", "--task-name", r"\Example-Job"])
                self.assertEqual(rc_tn, 1)
                self.assertEqual(ex.call_args.args[0], ["schtasks.exe", "/Query", "/TN", r"\Example-Job", "/XML"])
                self.assertIn("interactive_powershell_windowstyle_hidden", {f["code"] for f in json.loads(out_tn.getvalue())["findings"]})

                # Invalid mode combination exits nonzero cleanly.
                with patch("sys.stderr", new_callable=io.StringIO):
                    self.assertEqual(legatus.main(["verify-silent-job"]), 1)

            self.assertFalse(missing_state.exists())


if __name__ == "__main__":
    unittest.main()
