"""Per-user service definitions and read-only host diagnostics, using temporary state."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from legatuslib import health, service
import legatus
import test_legatus_host as common


class Operations(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve()
        self.root = self.home / "state"
        self.settings = self.home / "host.json"
        env = patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home),
                         "XDG_CONFIG_HOME": str(self.home / "cfg"), "LYRA_LEGATUS_STATE_DIR": str(self.root),
                         "LYRA_LEGATUS_CONFIG": str(self.settings)})
        env.start()
        self.addCleanup(env.stop)

    def test_native_formats_and_literal_arguments(self):
        argv = ["/opt/odd space/python", "-B", '/data/a%$"b/legatus.py', "run"]
        mac = plistlib.loads(service.definition("darwin", argv))
        self.assertEqual(mac["ProgramArguments"], argv)
        self.assertEqual(mac["ExitTimeOut"], 630)
        custom = plistlib.loads(service.definition("darwin", argv, drain_seconds=17))
        self.assertEqual(custom["ExitTimeOut"], 47)
        self.assertEqual(mac["KeepAlive"], {"SuccessfulExit": False})
        unit = service.definition("linux", argv).decode()
        self.assertIn('ExecStart="/opt/odd space/python" "-B" "/data/a%%$$\\"b/legatus.py" "run"', unit)
        self.assertIn("Restart=on-failure", unit)
        self.assertIn("TimeoutStopSec=630", unit)
        self.assertIn("KillMode=mixed", unit)
        self.assertIn("TimeoutStopSec=47", service.definition("linux", argv, drain_seconds=17).decode())
        self.assertIn("WantedBy=default.target", unit)
        sid = "S-1-5-21-125-1000"
        task = ET.fromstring(service.definition("win32", argv, sid))
        field = lambda name: task.find(".//{*}" + name).text
        self.assertEqual(field("Command"), argv[0])
        self.assertEqual(field("Arguments"), subprocess.list2cmdline(argv[1:]))
        self.assertEqual(field("LogonType"), "InteractiveToken")
        self.assertEqual([x.text for x in task.findall(".//{*}UserId")], [sid, sid])
        self.assertEqual(field("RunLevel"), "LeastPrivilege")
        self.assertEqual(field("Interval"), "PT1M")

    def test_linux_lifecycle_and_overrides(self):
        self.root.mkdir()
        (self.root / "legatus.py").touch()
        secret = "literal '$HELLO' %i\nsecond line"
        self.settings.write_text(json.dumps({"service": {"env": {"RESOLVER": secret}}}), encoding="utf-8")
        self.settings.chmod(0o600)
        active = subprocess.CompletedProcess([], 0, b"active", b"")
        with patch("sys.platform", "linux"), patch.object(service, "execute", return_value=active) as run, \
                patch.object(service.config, "check_private"), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(legatus.main(["service", "install"]), 0)
            unit = self.home / "cfg/systemd/user" / service.UNIT
            text = unit.read_text()
            self.assertNotIn(secret, text)
            self.assertIn("--service-paths", text)
            self.assertIn(service.LINGER, output.getvalue())
            self.assertIn(["systemctl", "--user", "restart", service.UNIT], [c.args[0] for c in run.call_args_list])
            self.assertFalse(any("enable-linger" in c.args[0] for c in run.call_args_list))
            self.assertEqual(legatus.main(["service", "status"]), 0)
            self.assertEqual(legatus.main(["service", "uninstall"]), 0)
            self.assertFalse(unit.exists())
            with patch.dict(os.environ), patch.object(os, "umask"):
                service.configure_run(self.root, self.settings)
                self.assertEqual(os.environ["RESOLVER"], secret)
        for invalid in ([], {"BAD=NAME": "val"}, {"": "x"}, {"K": "\0"}, {"K": 2}, {"LYRA_LINK_STATE_DIR": "wrong"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                service.environment({"service": {"env": invalid}})

    @patch("sys.platform", "linux")
    def test_system_unit_exact_ownership_and_invalid_names(self):
        name = "lyra-legatus-alt.service"
        with patch.object(service, "execute") as run:
            for state, pid, ok in (("active", "35", True), ("active", "36", False),
                                   ("active", "035", False), ("inactive", "35", False), ("active", "", False)):
                run.return_value = subprocess.CompletedProcess([], 0, f"MainPID={pid}\nActiveState={state}\n".encode())
                result = service.service_owns_pid(35, service_name=name, systemd_scope="system")
                self.assertEqual(result, (ok, name if ok else "service_pid_mismatch"))
                run.assert_called_with(["systemctl", "show", "--property=ActiveState,MainPID", "--", name],
                                       check=False, timeout=10)
            run.return_value = subprocess.CompletedProcess([], 1)
            self.assertEqual(service.service_owns_pid(35, systemd_scope="system"), (False, "service_inactive"))
            run.side_effect = FileNotFoundError()
            self.assertEqual(service.service_owns_pid(35, systemd_scope="system"), (False, "systemctl_unavailable"))
            run.reset_mock()
            for fn in (service.service_owns_pid, service.restart):
                for bad in ("--now", "-a", "two words", "unit\n", "/tmp/test", "bad;unit", "", 7):
                    with self.subTest(fn=fn.__name__, bad=bad), self.assertRaisesRegex(ValueError, "service name"):
                        fn(service_name=bad, systemd_scope="system")
                with self.assertRaisesRegex(ValueError, "systemd_scope"):
                    fn(systemd_scope="global")
            run.assert_not_called()

    @patch("sys.platform", "linux")
    def test_system_restart_only_elevates_the_exact_restart(self):
        name = "lyra-legatus-alt.service"
        with patch.object(service, "execute") as run, patch.object(os, "geteuid", create=True) as uid:
            for user, prefix in ((0, []), (1001, ["sudo", "-n"])):
                uid.return_value = user
                argv = prefix + ["systemctl", "restart", "--", name]
                run.return_value = subprocess.CompletedProcess([], 0)
                service.restart(service_name=name, systemd_scope="system")
                run.assert_called_with(argv, check=False, timeout=630)
                run.return_value = subprocess.CompletedProcess([], 1, stderr=b"private output")
                with self.assertRaisesRegex(ValueError, "restart failed") as err:
                    service.restart(service_name=name, systemd_scope="system")
                self.assertNotIn("private output", str(err.exception))
                run.assert_called_with(argv, check=False, timeout=630)
            self.assertEqual(run.call_count, 4)
            service.restart()
            run.assert_called_with(["systemctl", "--user", "restart", service.UNIT], timeout=630)

    @patch("sys.platform", "linux")
    def test_system_service_is_operator_managed(self):
        name = "lyra-legatus-alt.service"
        self.settings.write_text(json.dumps({"auto_upgrade": {"systemd_scope": "system", "service_name": name}}))
        with patch.object(service.config, "check_private"), patch.object(service, "execute") as run, \
                redirect_stdout(io.StringIO()):
            for action in ("install", "uninstall"):
                with self.assertRaisesRegex(ValueError, "operator-managed"):
                    service.manage(action)
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertEqual(legatus.main(["service", "status"]), 0)
            run.assert_called_once_with(["systemctl", "is-active", "--", name], check=False)
            self.assertFalse((self.home / "cfg/systemd").exists())

    def test_launchagent_reinstall_and_removal(self):
        self.root.mkdir()
        (self.root / "legatus.py").touch()
        self.settings.write_text("{}", encoding="utf-8")
        target = "gui/501/" + service.LABEL
        state = {"loaded": True, "running": True}
        calls = []

        def fake_execute(cmd, check=True, timeout=30):
            calls.append(cmd)
            if cmd[:2] == ["launchctl", "print"]:
                if not state["loaded"]:
                    return subprocess.CompletedProcess(cmd, 113, b"", b"Could not find service")
                if state["running"]:
                    return subprocess.CompletedProcess(cmd, 0, f"{target} = {{\n\tstate = running\n}}\n".encode())
                stopped = (f"{target} = {{\n\tresource coalition = {{\n\t\tstate = running\n\t}}\n"
                           "\tstate = not running\n}\n")
                return subprocess.CompletedProcess(cmd, 0, stopped.encode())
            if cmd[:2] == ["launchctl", "bootout"]:
                state["loaded"] = False
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd[:2] == ["launchctl", "bootstrap"]:
                state["loaded"] = True
                state["running"] = True
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            raise AssertionError(f"unexpected command: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "execute", side_effect=fake_execute), patch.object(service.config, "check_private"):
            self.assertEqual(service.manage("install"), 0)
            path = self.home / "Library/LaunchAgents" / (service.LABEL + ".plist")
            plist = plistlib.loads(path.read_bytes())
            self.assertIn(str(self.root / "legatus.py"), plist["ProgramArguments"])
            self.assertIn(["launchctl", "bootstrap", "gui/501", str(path)], calls)
            calls.clear()
            self.assertEqual(service.manage("install"), 0)
            inspect = ["launchctl", "print", target]
            self.assertEqual(calls, [inspect])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(service.manage("status"), 0)
            self.assertEqual(output.getvalue().strip(), "running")
            state["running"] = False
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(service.manage("status"), 1)
            self.assertEqual(output.getvalue().strip(), "stopped")
            calls.clear()
            self.assertEqual(service.manage("install"), 0)
            self.assertEqual(calls,
                             [inspect, inspect, ["launchctl", "bootout", target],
                              inspect, ["launchctl", "bootstrap", "gui/501", str(path)]])
            calls.clear()
            self.assertEqual(service.manage("uninstall"), 0)
            self.assertEqual(calls, [inspect, ["launchctl", "bootout", target]])
            self.assertFalse(path.exists())

    def test_darwin_restart_waits_for_bootout_teardown_before_bootstrap(self):
        target = "gui/501/" + service.LABEL
        plist = self.home / "Library/LaunchAgents" / (service.LABEL + ".plist")
        inspect = ["launchctl", "print", target]
        clock = [100.0]
        sleeps = []
        cmds = []
        polls_left = [0]
        loaded = [True]

        def fake_sleep(secs):
            sleeps.append(round(secs, 4))
            clock[0] += secs

        def fake_execute(cmd, check=True, timeout=30):
            cmds.append(cmd)
            if cmd == inspect:
                if loaded[0]:
                    if polls_left[0] > 0:
                        polls_left[0] -= 1
                        if polls_left[0] == 0:
                            loaded[0] = False
                    return subprocess.CompletedProcess(cmd, 0, b"", b"")
                return subprocess.CompletedProcess(cmd, 113, b"", b"Could not find service")
            if cmd == ["launchctl", "bootout", target]:
                polls_left[0] = 3
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd == ["launchctl", "bootstrap", "gui/501", str(plist)]:
                self.assertFalse(loaded[0])
                loaded[0] = True
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            raise AssertionError(f"unexpected command: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "stop_timeout", return_value=10.0), \
                patch.object(service, "execute", side_effect=fake_execute), \
                patch.object(service.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(service.time, "sleep", side_effect=fake_sleep):
            service.restart()
        self.assertEqual(cmds, [inspect, ["launchctl", "bootout", target], inspect, inspect, inspect, inspect,
                                ["launchctl", "bootstrap", "gui/501", str(plist)]])
        self.assertEqual(sleeps, [0.2, 0.2, 0.2])

    def test_darwin_restart_retries_transient_bootstrap_errors(self):
        target = "gui/501/" + service.LABEL
        plist = self.home / "Library/LaunchAgents" / (service.LABEL + ".plist")
        inspect = ["launchctl", "print", target]
        cases = (
            ("errno37", 37, b"37: Operation already in progress", [113]),
            ("errno5_late_reap", 5, b"Bootstrap failed: 5: Input/output error", [0, 113]),
        )
        for name, rc, err, retry_prints in cases:
            with self.subTest(case=name):
                clock = [200.0]
                sleeps = []
                boot_attempts = [0]
                loaded = [False]
                retry_iter = iter(retry_prints)

                def fake_sleep(secs):
                    sleeps.append(round(secs, 4))
                    clock[0] += secs

                def fake_execute(cmd, check=True, timeout=30):
                    if cmd == inspect:
                        code = 0 if loaded[0] else (next(retry_iter) if boot_attempts[0] else 113)
                        return subprocess.CompletedProcess(cmd, code, b"", b"")
                    if cmd == ["launchctl", "bootstrap", "gui/501", str(plist)]:
                        boot_attempts[0] += 1
                        if boot_attempts[0] == 1:
                            return subprocess.CompletedProcess(cmd, rc, b"", err)
                        loaded[0] = True
                        return subprocess.CompletedProcess(cmd, 0, b"", b"")
                    raise AssertionError(f"unexpected command: {cmd}")

                with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                        patch.object(service, "stop_timeout", return_value=10.0), \
                        patch.object(service, "execute", side_effect=fake_execute), \
                        patch.object(service.time, "monotonic", side_effect=lambda: clock[0]), \
                        patch.object(service.time, "sleep", side_effect=fake_sleep):
                    service.restart()
                self.assertEqual(boot_attempts[0], 2)
                self.assertTrue(loaded[0])
                self.assertGreater(len(sleeps), 0)

    def test_darwin_restart_teardown_timeout_and_non_transient_bootstrap_failure(self):
        target = "gui/501/" + service.LABEL
        plist = self.home / "Library/LaunchAgents" / (service.LABEL + ".plist")
        inspect = ["launchctl", "print", target]

        # Teardown timeout raises TimeoutError without invoking bootstrap.
        clock = [300.0]
        cmds = []

        def fake_sleep_a(secs):
            clock[0] += secs

        def stuck_execute(cmd, check=True, timeout=30):
            cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "stop_timeout", return_value=0.5), \
                patch.object(service, "execute", side_effect=stuck_execute), \
                patch.object(service.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(service.time, "sleep", side_effect=fake_sleep_a):
            with self.assertRaisesRegex(TimeoutError, "did not finish unloading"):
                service.restart()
        self.assertFalse(any(c[:2] == ["launchctl", "bootstrap"] for c in cmds))
        self.assertLess(clock[0] - 300.0, 1.0)

        # Non-transient bootstrap error fails immediately with zero retries.
        boot_calls = [0]
        sleeps = []

        def non_transient_execute(cmd, check=True, timeout=30):
            if cmd == inspect:
                return subprocess.CompletedProcess(cmd, 113, b"", b"")
            if cmd == ["launchctl", "bootstrap", "gui/501", str(plist)]:
                boot_calls[0] += 1
                return subprocess.CompletedProcess(cmd, 125, b"", b"Domain does not support specified action")
            raise AssertionError(f"unexpected command: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "stop_timeout", return_value=10.0), \
                patch.object(service, "execute", side_effect=non_transient_execute), \
                patch.object(service.time, "sleep", side_effect=lambda s: sleeps.append(s)):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:
                service.restart()
        self.assertEqual(ctx.exception.returncode, 125)
        self.assertEqual(boot_calls[0], 1)
        self.assertEqual(sleeps, [])

        # Exhausted transient errno 37 retries fail cleanly within bounded budget.
        clock_c = [400.0]
        boot_calls_c = [0]

        def fake_sleep_c(secs):
            clock_c[0] += secs

        def always_busy_execute(cmd, check=True, timeout=30):
            if cmd == inspect:
                return subprocess.CompletedProcess(cmd, 113, b"", b"")
            if cmd == ["launchctl", "bootstrap", "gui/501", str(plist)]:
                boot_calls_c[0] += 1
                return subprocess.CompletedProcess(cmd, 37, b"", b"Operation already in progress")
            raise AssertionError(f"unexpected command: {cmd}")

        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "stop_timeout", return_value=30.0), \
                patch.object(service, "execute", side_effect=always_busy_execute), \
                patch.object(service.time, "monotonic", side_effect=lambda: clock_c[0]), \
                patch.object(service.time, "sleep", side_effect=fake_sleep_c):
            with self.assertRaises(subprocess.CalledProcessError) as ctx_c:
                service.restart()
        self.assertEqual(ctx_c.exception.returncode, 37)
        self.assertGreater(boot_calls_c[0], 2)
        self.assertLessEqual(clock_c[0] - 400.0, 16.0)

    def test_darwin_wall_clock_deadlines_bound_subprocesses_and_block_overdue_steps(self):
        target = "gui/501/" + service.LABEL
        plist = self.home / "Library/LaunchAgents" / (service.LABEL + ".plist")
        inspect = ["launchctl", "print", target]
        boot_cmd = ["launchctl", "bootstrap", "gui/501", str(plist)]
        bootout_cmd = ["launchctl", "bootout", target]

        # (a1) Overdue bootstrap retry exhaustion stops right after backoff (no retry inspect/bootstrap).
        clock = [0.0]
        cmds = []

        def sleep_a1(secs):
            clock[0] += secs

        def exec_a1(cmd, check=True, timeout=30):
            cmds.append((cmd, round(timeout, 4)))
            if cmd == inspect:
                return subprocess.CompletedProcess(cmd, 113, b"", b"")
            if cmd == boot_cmd:
                clock[0] += 14.9
                return subprocess.CompletedProcess(cmd, 37, b"", b"Operation already in progress")
            raise AssertionError(f"unexpected command: {cmd}")

        with self.assertRaises(subprocess.CalledProcessError) as ctx_a1:
            service._darwin_bootout_wait_and_bootstrap(
                "gui/501", service.LABEL, plist, timeout=30.0,
                execute_fn=exec_a1, sleep_fn=sleep_a1, monotonic_fn=lambda: clock[0],
            )
        self.assertEqual(ctx_a1.exception.returncode, 37)
        self.assertAlmostEqual(clock[0], 15.0, places=6)
        self.assertEqual([c for c, _ in cmds], [inspect, boot_cmd])

        # (a2) Overdue retry inspect bounds its timeout and aborts before a second bootstrap.
        clock_a2 = [100.0]
        cmds_a2 = []

        def sleep_a2(secs):
            clock_a2[0] += secs

        def exec_a2(cmd, check=True, timeout=30):
            cmds_a2.append((cmd, round(timeout, 4)))
            if cmd == inspect:
                if len(cmds_a2) > 1:
                    clock_a2[0] += 9.0
                return subprocess.CompletedProcess(cmd, 113, b"", b"")
            if cmd == boot_cmd:
                clock_a2[0] += 14.7
                return subprocess.CompletedProcess(cmd, 37, b"", b"Operation already in progress")
            raise AssertionError(f"unexpected command: {cmd}")

        with self.assertRaises(subprocess.CalledProcessError) as ctx_a2:
            service._darwin_bootout_wait_and_bootstrap(
                "gui/501", service.LABEL, plist, timeout=30.0,
                execute_fn=exec_a2, sleep_fn=sleep_a2, monotonic_fn=lambda: clock_a2[0],
            )
        self.assertEqual(ctx_a2.exception.returncode, 37)
        self.assertEqual([c for c, _ in cmds_a2], [inspect, boot_cmd, inspect])
        self.assertGreater(cmds_a2[2][1], 0.0)
        self.assertLessEqual(cmds_a2[2][1], 0.1)

        # (b) Overdue teardown before before_bootstrap never writes plist or calls bootstrap.
        clock_b = [200.0]
        cmds_b = []
        before_calls = [0]

        def exec_b(cmd, check=True, timeout=30):
            cmds_b.append((cmd, round(timeout, 4)))
            if cmd == inspect:
                if len(cmds_b) == 1:
                    return subprocess.CompletedProcess(cmd, 0, b"", b"")
                clock_b[0] += 4.0
                return subprocess.CompletedProcess(cmd, 113, b"", b"")
            if cmd == bootout_cmd:
                clock_b[0] += 14.9
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            raise AssertionError(f"unexpected command: {cmd}")

        with self.assertRaisesRegex(TimeoutError, "exceeded 15s deadline"):
            service._darwin_bootout_wait_and_bootstrap(
                "gui/501", service.LABEL, plist, timeout=15.0,
                execute_fn=exec_b, sleep_fn=lambda s: clock_b.__setitem__(0, clock_b[0] + s),
                monotonic_fn=lambda: clock_b[0],
                before_bootstrap=lambda: before_calls.__setitem__(0, before_calls[0] + 1),
            )
        self.assertEqual([c for c, _ in cmds_b], [inspect, bootout_cmd, inspect])
        self.assertEqual(cmds_b[1][1], 15.0)
        self.assertGreater(cmds_b[2][1], 0.0)
        self.assertLessEqual(cmds_b[2][1], 0.1)
        self.assertEqual(before_calls[0], 0)

        # (c) Zero remaining budget fails before running any subprocess.
        cmds_c = []
        before_c = [0]
        with self.assertRaisesRegex(TimeoutError, "exceeded 0s deadline"):
            service._darwin_bootout_wait_and_bootstrap(
                "gui/501", service.LABEL, plist, timeout=0.0,
                execute_fn=lambda cmd, **_kw: cmds_c.append(cmd),
                before_bootstrap=lambda: before_c.__setitem__(0, before_c[0] + 1),
            )
        self.assertEqual(cmds_c, [])
        self.assertEqual(before_c[0], 0)

    def test_darwin_bootout_permanent_benign_and_transient_errors(self):
        target = "gui/501/" + service.LABEL
        plist = self.home / "Library/LaunchAgents" / (service.LABEL + ".plist")
        inspect = ["launchctl", "print", target]
        bootout_cmd = ["launchctl", "bootout", target]
        boot_cmd = ["launchctl", "bootstrap", "gui/501", str(plist)]

        # (a) Permanent bootout rc=125 while still loaded raises CalledProcessError immediately.
        clock_a = [10.0]
        sleeps_a = []
        cmds_a = []

        def exec_perm(cmd, check=True, timeout=30):
            cmds_a.append(cmd)
            if cmd == inspect:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if cmd == bootout_cmd:
                return subprocess.CompletedProcess(cmd, 125, b"", b"Invalid action")
            raise AssertionError(f"unexpected command: {cmd}")

        with self.assertRaises(subprocess.CalledProcessError) as ctx_a:
            service._darwin_bootout_wait_and_bootstrap(
                "gui/501", service.LABEL, plist, timeout=15.0,
                execute_fn=exec_perm, sleep_fn=lambda s: sleeps_a.append(s), monotonic_fn=lambda: clock_a[0],
            )
        self.assertEqual(ctx_a.exception.returncode, 125)
        self.assertEqual(ctx_a.exception.stderr, b"Invalid action")
        self.assertEqual(sleeps_a, [])
        self.assertEqual(cmds_a, [inspect, bootout_cmd, inspect])

        # (b) Non-zero bootout rc=3 where print confirms unloaded proceeds cleanly to bootstrap.
        clock_b = [20.0]
        sleeps_b = []
        print_b = [0]
        cmds_b = []

        def exec_benign(cmd, check=True, timeout=30):
            cmds_b.append(cmd)
            if cmd == inspect:
                print_b[0] += 1
                return subprocess.CompletedProcess(cmd, 0 if print_b[0] == 1 else 113, b"", b"")
            if cmd == bootout_cmd:
                return subprocess.CompletedProcess(cmd, 3, b"", b"No such process")
            if cmd == boot_cmd:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            raise AssertionError(f"unexpected command: {cmd}")

        service._darwin_bootout_wait_and_bootstrap(
            "gui/501", service.LABEL, plist, timeout=15.0,
            execute_fn=exec_benign, sleep_fn=lambda s: sleeps_b.append(s), monotonic_fn=lambda: clock_b[0],
        )
        self.assertEqual(sleeps_b, [])
        self.assertEqual(cmds_b, [inspect, bootout_cmd, inspect, boot_cmd])

        # (c) Transient bootout rc=37 and rc=36 while still loaded continue polling until unloaded.
        for rc, err in ((37, b"Operation already in progress"), (36, b"Operation now in progress")):
            with self.subTest(rc=rc):
                clock_c = [30.0]
                sleeps_c = []
                prints_left = [3]  # initial print=0 + 2 teardown polls returning 0 before 113
                cmds_c = []

                def sleep_c(secs):
                    sleeps_c.append(round(secs, 4))
                    clock_c[0] += secs

                def exec_transient(cmd, check=True, timeout=30):
                    cmds_c.append(cmd)
                    if cmd == inspect:
                        code = 0 if prints_left[0] > 0 else 113
                        if prints_left[0] > 0:
                            prints_left[0] -= 1
                        return subprocess.CompletedProcess(cmd, code, b"", b"")
                    if cmd == bootout_cmd:
                        return subprocess.CompletedProcess(cmd, rc, b"", err)
                    if cmd == boot_cmd:
                        return subprocess.CompletedProcess(cmd, 0, b"", b"")
                    raise AssertionError(f"unexpected command: {cmd}")

                service._darwin_bootout_wait_and_bootstrap(
                    "gui/501", service.LABEL, plist, timeout=15.0,
                    execute_fn=exec_transient, sleep_fn=sleep_c, monotonic_fn=lambda: clock_c[0],
                )
                self.assertEqual(sleeps_c, [0.2, 0.2])
                self.assertEqual(cmds_c[-1], boot_cmd)

    def test_windows_install_prints_only_user_task(self):
        self.root.mkdir()
        (self.root / "legatus.py").touch()
        (self.home / "pythonw.exe").touch()
        self.settings.write_text("{}", encoding="utf-8")
        sid = "S-1-5-21-1000"
        with patch("sys.platform", "win32"), patch("sys.executable", str(self.home / "python.exe")), \
                patch.object(service, "windows_name", return_value=("Lyra-Legatus-" + sid, sid)), \
                patch.object(service, "execute") as execute, patch.object(service.config, "check_private"), \
                patch("sys.stderr", new_callable=io.StringIO), redirect_stdout(io.StringIO()) as xml:
            self.assertEqual(legatus.main(["service", "install"]), 0)
            task = ET.fromstring(xml.getvalue())
            self.assertEqual(task.find(".//{*}Command").text, str(self.home / "pythonw.exe"))
            self.assertEqual(task.find(".//{*}LogonType").text, "InteractiveToken")
            execute.assert_not_called()

    def test_process_roles_are_handle_specific(self):
        commands = [["python", "-X", "utf8", "-B", "/bin/agent_lyra.py", "wait", "--handle", "deni"],
                    ["python.exe", r"C:\x y\agent_lyra.py", "daemon", "--handle=deni"],
                    ["python", "agent_lyra.py", "agy-bridge", "--handle", "deni"],
                    ["node", "/bin/feishu_bridge.js", "--bot", "deni"],
                    ["sh", "-c", "agent_lyra.py", "wait", "--handle", "other"],
                    ["python", "-m", "lyra_link", "stream", "deni"],
                    ["rg", "agent_lyra.py", "daemon", "other"],
                    ["python", "lyra_link.py", "history", "other"]]
        self.assertEqual(health.process_roles("deni", commands), {"legacy wait", "legacy daemon", "legacy agy-bridge", "legacy stream", "bridge"})
        self.assertFalse(health.process_roles("other", commands))

    def test_windows_process_scan_prefilters_before_owner_lookup(self):
        result = subprocess.CompletedProcess([], 0, b"[]", b"")
        with patch("sys.platform", "win32"), patch.object(service, "execute", return_value=result) as execute:
            self.assertEqual(health.process_commands(), [])
        script = execute.call_args.args[0][-1]
        self.assertEqual(script.count("Get-CimInstance"), 1)
        self.assertIn("Get-CimInstance Win32_Process -Property Name,ProcessId,CommandLine", script)
        prefilter, owner_check = script.split("Invoke-CimMethod")
        self.assertIn("$_.CommandLine -and", prefilter)
        self.assertIn("$_.Name -match", prefilter)
        pattern = re.search(r"\$_\.CommandLine -match '([^']+)'", prefilter).group(1)
        for command in ("lyra-link", "agent_lyra.py", "feishu", "lark", "BRIDGE", "waiter", "daemon", "stream", "wait"):
            self.assertRegex(command.lower(), pattern)
        self.assertNotRegex("python.exe unrelated.py", pattern)
        self.assertIn("GetOwnerSid", owner_check)
        self.assertIn("if ($owner.Sid -eq $sid) { $job.row.CommandLine }", owner_check)

    def test_read_only_doctor_on_unconfigured_machine(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(legatus.main(["doctor"]), 1)
        self.assertFalse(self.root.exists())
        self.assertFalse(self.settings.exists())
        self.assertIn("private host.json", output.getvalue())

    def test_doctor_uses_startup_session_validation_without_creating_state(self):
        raw = {"server": "http://127.0.0.1:8000", "workspaces": [str(self.home)],
               "providers": {"agy": {"command": []}}}
        session = {"handle": "alpha", "workspace": str(self.home), "provider": "agy"}
        cases = [({}, KeyError), ({"sessions": []}, ValueError), ({"sessions": [session]}, ValueError)]
        before = os.environ.get("LYRA_LINK_STATE_DIR")
        for fields, error in cases:
            with self.subTest(fields=fields), patch.object(health.config, "check_private"), \
                    patch.object(health, "release_pin", return_value="verified"), redirect_stdout(io.StringIO()) as report:
                self.settings.write_text(json.dumps({**raw, **fields}), encoding="utf-8")
                with self.assertRaises(error):
                    health.config.load()
                self.assertEqual(legatus.main(["doctor"]), 1)
                self.assertIn("FAIL\thost\tconfigured sessions", report.getvalue())
                self.assertFalse(self.root.exists())
                self.assertEqual(os.environ.get("LYRA_LINK_STATE_DIR"), before)

    def test_doctor_checks_success_and_reports_individual_failures(self):
        handle = "alpha"
        server = "http://127.0.0.1:8000"
        directory = self.root / "sessions" / handle
        cli = directory / "cli"
        (cli / handle).mkdir(parents=True)
        raw = {"server": server, "workspaces": [str(self.home)], "providers": {"agy": {"command": [sys.executable]}},
               "sessions": [{"handle": handle, "provider": "agy", "workspace": str(self.home)}]}
        creds = {"server": server, "principal_id": 4, "token": "do-not-print-this"}
        principal = {"id": 4, "handle": handle}
        chosen = {self.settings: raw, directory/"credentials.json": creds, cli/".legatus-owned": {"handle": handle},
                  cli/handle/"credentials.json": {"token": creds["token"], "principal": principal},
                  cli/handle/"config.json": {"server_url": server}}
        for path in (self.root, self.root/"sessions", directory, cli, cli/handle):
            path.chmod(0o700)
        for path, value in chosen.items():
            path.write_text(json.dumps(value), encoding="utf-8")
            path.chmod(0o600)
        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
                    for p in self.home.rglob("*") if p.is_file()}
        def run():
            with redirect_stdout(io.StringIO()) as report:
                rc = legatus.main(["doctor"])
            self.assertNotIn(creds["token"], report.getvalue())
            return rc, report.getvalue()
        board = {"principal": principal, "presence": {"online": True, "connector": "legatus", "runtime": "acp",
                                                       "instance_id": "legatus-alpha"}}
        live = {"attached": True, "verified_at": 12345, "profile": "", "provider": "agy"}
        with patch.object(health, "release_pin", return_value="tag (a, b)") as release, \
                patch.object(health, "running_release", return_value="activation and tree match"), \
                patch.object(health, "process_commands", return_value=[]) as commands, \
                patch.object(health, "inspect_session", return_value=live), \
                patch.object(health.Client, "request", return_value=board) as api:
            # Tests run in a temporary HOME. POSIX tests exercise the real mode check.
            if os.name == "nt":
                modes = patch.object(health.config, "check_private")
                modes.start()
                self.addCleanup(modes.stop)
            before = snapshot()
            rc, report = run()
            self.assertEqual(rc, 0, report)
            api.assert_called_once_with("GET", "/api/v1/me", retries=0)
            self.assertEqual(snapshot(), before)
            board["presence"]["online"] = False
            live["verified_at"] = None
            release.side_effect = ValueError("tree mismatch")
            chosen[cli/".legatus-owned"]["handle"] = "beta"
            (cli/".legatus-owned").write_text(json.dumps(chosen[cli/".legatus-owned"]), encoding="utf-8")
            commands.return_value = [["python", "agent_lyra.py", "wait", "--handle", handle],
                                     ["python", "feishu_bridge.py", "--bot", handle]]
            if os.name != "nt":
                (directory/"ledger.json").touch(mode=0o644)
                (directory/"ledger.json").chmod(0o644)
            before = snapshot()
            rc, report = run()
            self.assertEqual(rc, 1)
            for label in ("release trees", "CLI root and marker", "board presence", "provider sign-in", "old waiter/daemon"):
                self.assertRegex(report, r"FAIL\t(?:host|alpha)\t" + label)
            self.assertIn("secondary bridges\tobserved", report)
            if os.name != "nt":
                self.assertIn("FAIL\talpha\tsession file modes", report)
            self.assertEqual(snapshot(), before)

    def test_doctor_reports_info_for_uninstalled_source_checkout_and_fails_partial_install(self):
        handle = "alpha"
        server = "http://127.0.0.1:8740"
        directory = self.root / "sessions" / handle
        cli = directory / "cli"
        (cli / handle).mkdir(parents=True)
        raw = {"server": server, "workspaces": [str(self.home)], "providers": {"agy": {"command": [sys.executable]}},
               "sessions": [{"handle": handle, "provider": "agy", "workspace": str(self.home)}]}
        creds = {"server": server, "principal_id": 4, "token": "do-not-print-this"}
        principal = {"id": 4, "handle": handle}
        chosen = {self.settings: raw, directory / "credentials.json": creds, cli / ".legatus-owned": {"handle": handle},
                  cli / handle / "credentials.json": {"token": creds["token"], "principal": principal},
                  cli / handle / "config.json": {"server_url": server}}
        for path in (self.root, self.root / "sessions", directory, cli, cli / handle):
            path.chmod(0o700)
        for path, value in chosen.items():
            path.write_text(json.dumps(value), encoding="utf-8")
            path.chmod(0o600)
        board = {"principal": principal, "presence": {"online": True, "connector": "legatus", "runtime": "acp",
                                                       "instance_id": "legatus-alpha"}}
        live = {"attached": True, "verified_at": 12345, "profile": "", "provider": "agy"}
        with patch.object(health, "process_commands", return_value=[]), \
                patch.object(health, "inspect_session", return_value=live), \
                patch.object(health.Client, "request", return_value=board):
            if os.name == "nt":
                modes = patch.object(health.config, "check_private")
                modes.start()
                self.addCleanup(modes.stop)
            with redirect_stdout(io.StringIO()) as report:
                rc = legatus.main(["doctor"])
            self.assertEqual(rc, 0, report.getvalue())
            self.assertIn("INFO\thost\trelease trees\tsource checkout", report.getvalue())
            self.assertIn("INFO\thost\trunning release\tsource checkout", report.getvalue())
            self.assertNotIn("FAIL\t", report.getvalue())

            # Partial release state must still fail closed rather than looking like a source checkout.
            (self.root / "legatus.py").write_text("# incomplete\n", encoding="utf-8")
            with redirect_stdout(io.StringIO()) as broken:
                rc_broken = legatus.main(["doctor"])
            self.assertEqual(rc_broken, 1, broken.getvalue())
            self.assertIn("FAIL\thost\trelease trees\t", broken.getvalue())
            self.assertIn("FAIL\thost\trunning release\t", broken.getvalue())

            (self.root / "legatus.py").unlink()
            (self.root / "serving.json").write_text("{}\n", encoding="utf-8")
            with redirect_stdout(io.StringIO()) as broken_serving:
                rc_serving = legatus.main(["doctor"])
            self.assertEqual(rc_serving, 1, broken_serving.getvalue())
            self.assertIn("FAIL\thost\trelease trees\t", broken_serving.getvalue())
            self.assertIn("FAIL\thost\trunning release\t", broken_serving.getvalue())

    def test_status_includes_live_zero_context_and_uptime(self):
        data = {"ok": True, "phase": "idle", "model": "Gemini", "effort": "High", "uptime": 20, "context_pct": 0}
        with patch.object(health, "inspect_session", return_value=data), patch.object(health.store, "hdir", return_value=self.home), \
                redirect_stdout(io.StringIO()) as output:
            health.print_status({"alpha": {}, "beta": {}})
        columns, *rows = [line.split("\t") for line in output.getvalue().splitlines()]
        self.assertEqual([r[0] for r in rows], ["alpha", "beta"])
        self.assertEqual(dict(zip(columns, rows[0]))["CONTEXT"], "0%")
        self.assertEqual(dict(zip(columns, rows[1]))["UPTIME"], "20s")


class LegacyLayout(common.Isolated, unittest.TestCase):
    def test_doctor_reports_migration_or_collision_without_writing(self):
        from legatuslib import config, identity, layout

        handle = "alpha"
        self.definition["sessions"][0]["handle"] = handle
        self.save_config()
        server = self.definition["server"]
        old = config.private_directory(self.state / handle)
        cli = config.private_directory(self.state / "roots" / handle)
        config.private_directory(cli / handle)
        credentials = {"server": server, "principal_id": 7, "token": "test-token"}
        identity.private_json(old / "credentials.json", credentials)
        identity.private_json(old / "ledger.json", {"copy": "old"})
        identity.private_json(cli / health.store.LEGATUS_MARKER, {"handle": handle})
        identity.private_json(cli / handle / "credentials.json",
                              {"token": credentials["token"], "principal": {"handle": handle, "id": 7}})
        identity.private_json(cli / handle / "config.json", {"server_url": server})

        def snapshot():
            return {p.relative_to(self.state): (p.read_bytes() if p.is_file() else None,
                                                p.stat().st_mode, p.stat().st_mtime_ns)
                    for p in self.state.rglob("*")}

        def doctor(expected):
            before = snapshot()
            with redirect_stdout(io.StringIO()) as output:
                result = legatus.main(["doctor"])
            self.assertEqual(result, expected, output.getvalue())
            self.assertEqual(snapshot(), before)
            return output.getvalue()

        with patch.object(layout, "prepare", side_effect=AssertionError("doctor attempted migration")), \
                patch.object(health, "release_pin", return_value="verified"), \
                patch.object(health, "running_release", return_value="activation and tree match"), \
                patch.object(health, "presence_check", return_value="online"), \
                patch.object(health, "inspect_session", return_value={}), \
                patch.object(health, "profile_check", return_value="authenticated"), \
                patch.object(health, "process_commands", return_value=[]):
            note = doctor(0)
            self.assertIn(f"INFO\t{handle}\tsession layout\tmigration pending", note)
            self.assertIn(f"OK\t{handle}\tCLI root and marker", note)
            dest = config.private_directory(self.state / "sessions" / handle)
            identity.private_json(dest / "ledger.json", {"copy": "new"})
            identity.private_json(dest.parent / "ledger.json", {"copy": "legacy sessions handle"})
            failure = doctor(1)
            self.assertIn(f"FAIL\thost\tsession layout\tboth old and new state exist for {handle}", failure)

        before = snapshot()
        with self.assertRaisesRegex(ValueError, "both old and new state exist for " + handle):
            config.load(migrate=True)
        self.assertEqual(snapshot(), before)


class LiveOperator(common.Isolated, common.fixture.ServerCase):
    def install_test_release(self):
        staged = self.root / "staged"
        for component, entry, package in (("legatus", "legatus.py", "legatuslib"),
                                          ("lyra-link", "lyra_link.py", "lyralib")):
            src = common.SCRIPTS.parents[1] / component / "scripts"
            dest = staged / "connectors" / component / "scripts"
            (dest / package).mkdir(parents=True)
            shutil.copy2(src / entry, dest / entry)
            for module in (src / package).glob("*.py"):
                shutil.copy2(module, dest / package / module.name)
        protocol = common.SCRIPTS.parent / "RELEASE_PROTOCOL"
        if protocol.is_file():
            shutil.copyfile(protocol, staged / "connectors/legatus" / protocol.name)
        probe = Path("connectors/lyra-link/pin-probe.txt")
        (staged / probe).write_bytes(b"fixture\n")

        def git(*args):
            return subprocess.check_output(["git", "-C", str(staged), "-c", "user.name=Fixture",
                                            "-c", "user.email=fixture@lyra.invalid", *args], text=True,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).strip()

        git("init", "-q")
        git("add", "connectors")
        git("-c", "commit.gpgSign=false", "commit", "-qm", "Doctor pin fixture")
        git("-c", "tag.gpgSign=false", "tag", "pin-test")
        tree = git("rev-parse", "HEAD^{tree}")
        self.cli("install", "--from", str(staged), "--tag", "pin-test", "--tree", tree)
        return self.state / "release/pin-test" / probe

    def test_installed_doctor_checks_the_running_host_board_and_release_pin(self):
        probe = self.install_test_release()
        launcher = [sys.executable, "-B", str(self.state / "legatus.py")]
        user = self.owner()
        Path(self.definition["providers"]["agy"]["profile_dir"]).mkdir()
        handle = "agy-test"
        status, invite = user.call("POST", "/api/v1/admin/invites", {"handle": handle})
        self.assertEqual(status, 200)
        self.cli("join", handle, "--invite", "-", stdin=invite["code"] + "\n")
        proc = subprocess.Popen([*launcher, "run", "--service-paths", str(self.state), str(self.cfg)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            def wait_for(predicate):
                until = time.monotonic() + 22
                while time.monotonic() < until:
                    self.assertIsNone(proc.poll(), "fixture host exited")
                    value = predicate()
                    if value:
                        return value
                    time.sleep(0.1)
                self.fail("timed out waiting for local fixture")

            wait_for(lambda: health.inspect_session(self.state, handle).get("attached"))
            status, _ = user.call("POST", "/api/v1/messages", {"to": handle, "body": "operator smoke"})
            self.assertEqual(status, 200)
            wait_for(lambda: health.inspect_session(self.state, handle).get("verified_at"))
            live = health.inspect_session(self.state, handle)
            self.assertTrue(live["attached"])
            self.assertGreaterEqual(live["uptime"], 0)
            creds = common.store.read_json(common.store.creds_path(handle))
            self.assertEqual(health.presence_check(self.definition, creds, handle), "online")
            self.assertIn("authenticated provider turn", health.profile_check(
                self.definition["sessions"][0], self.definition, live))
            table = self.cli("status").stdout.strip().splitlines()
            data = dict(zip(table[0].split("\t"), table[1].split("\t")))
            self.assertRegex(data["UPTIME"], r"^\d+s$")
            # Use the installed modules and launcher. Only the unrelated,
            # machine-wide legacy process inventory is fixed for this fixture.
            doctor_runner = """
import runpy, sys
from unittest.mock import patch
sys.argv = sys.argv[1:]
with patch("legatuslib.health.process_commands", return_value=[]):
    runpy.run_path(sys.argv[0], run_name="__main__")
"""
            def doctor():
                return subprocess.run([sys.executable, "-B", "-c", doctor_runner, launcher[-1], "doctor"],
                                      cwd=self.state / "release/pin-test/connectors/legatus/scripts",
                                      capture_output=True, text=True, timeout=60,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

            healthy = doctor()
            self.assertEqual(healthy.returncode, 0, healthy.stdout + healthy.stderr)
            self.assertIn("OK\thost\trelease trees\tpin-test (", healthy.stdout)
            self.assertIn("OK\thost\trunning release\tactivation and tree match", healthy.stdout)
            pointer_path = self.state / "release/active.json"
            original = pointer_path.read_bytes()
            try:
                selected = json.loads(original)
                selected["activation"] += "-new"
                pointer_path.write_text(json.dumps(selected), encoding="utf-8")
                stale = doctor()
                self.assertEqual(stale.returncode, 1, stale.stdout + stale.stderr)
                failures = [line for line in stale.stdout.splitlines() if line.startswith("FAIL\t")]
                self.assertEqual(failures, ["FAIL\thost\trunning release\t"
                                            "running host activation differs from the selected activation"])
                selected = json.loads(original)
                selected["active"]["tree"] = "f" * 40
                pointer_path.write_text(json.dumps(selected), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "running host tree differs"):
                    health.running_release(self.state)
            finally:
                pointer_path.write_bytes(original)
            probe.chmod(0o600)
            probe.write_bytes(b"changed fixture\n")
            changed = doctor()
            self.assertEqual(changed.returncode, 1, changed.stdout + changed.stderr)
            failures = [line for line in changed.stdout.splitlines() if line.startswith("FAIL\t")]
            self.assertEqual(failures, ["FAIL\thost\trelease trees\tinstalled lyra-link tree mismatch"])
            probe.write_bytes(b"fixture\n")
            old = health.config.private_directory(self.state / handle)
            sessions = self.state / "sessions"
            common.store.write_json(old / "ledger.json", {"copy": "old"})
            common.store.write_json(sessions / "ledger.json", {"copy": "legacy sessions handle"})
            evidence = [old / "ledger.json", sessions / "ledger.json", sessions / handle / "credentials.json"]
            before = [path.read_bytes() for path in evidence]
            duplicate = doctor()
            self.assertEqual(duplicate.returncode, 1, duplicate.stdout + duplicate.stderr)
            self.assertIn(f"FAIL\thost\tsession layout\tboth old and new state exist for {handle}", duplicate.stdout)
            self.assertEqual([path.read_bytes() for path in evidence], before)
        finally:
            if proc.poll() is None:
                self.cli("stop", check=False)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
                raise
