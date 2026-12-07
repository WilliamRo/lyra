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

    def test_launchagent_reinstall_and_removal(self):
        self.root.mkdir()
        (self.root / "legatus.py").touch()
        self.settings.write_text("{}", encoding="utf-8")
        target = "gui/501/" + service.LABEL
        ok = subprocess.CompletedProcess([], 0, f"{target} = {{\n\tstate = running\n}}\n".encode())
        with patch("sys.platform", "darwin"), patch.object(os, "getuid", return_value=501, create=True), \
                patch.object(service, "execute", return_value=ok) as run, patch.object(service.config, "check_private"):
            self.assertEqual(service.manage("install"), 0)
            path = self.home / "Library/LaunchAgents" / (service.LABEL + ".plist")
            plist = plistlib.loads(path.read_bytes())
            self.assertIn(str(self.root / "legatus.py"), plist["ProgramArguments"])
            self.assertIn(["launchctl", "bootstrap", "gui/501", str(path)], [c.args[0] for c in run.call_args_list])
            run.reset_mock()
            self.assertEqual(service.manage("install"), 0)
            inspect = ["launchctl", "print", target]
            self.assertEqual([c.args[0] for c in run.call_args_list], [inspect])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(service.manage("status"), 0)
            self.assertEqual(output.getvalue().strip(), "running")
            stopped = (f"{target} = {{\n\tresource coalition = {{\n\t\tstate = running\n\t}}\n"
                       "\tstate = not running\n}\n")
            run.return_value = subprocess.CompletedProcess([], 0, stopped.encode())
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(service.manage("status"), 1)
            self.assertEqual(output.getvalue().strip(), "stopped")
            run.reset_mock()
            self.assertEqual(service.manage("install"), 0)
            self.assertEqual([c.args[0] for c in run.call_args_list],
                             [inspect, inspect, ["launchctl", "bootout", target],
                              ["launchctl", "bootstrap", "gui/501", str(path)]])
            run.reset_mock()
            self.assertEqual(service.manage("uninstall"), 0)
            self.assertEqual([c.args[0] for c in run.call_args_list], [inspect, ["launchctl", "bootout", target]])
            self.assertFalse(path.exists())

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
